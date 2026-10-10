"""Importing a Git/file shadow state into an empty PostgreSQL runtime database (ADR-0031 s.16).

The SQL around ``importer`` (which reads and validates the source, purely). Explicit and
operator-driven: nothing here runs inside a Daily or a Weekly.

**One transaction, all or nothing.** After the checks, every row is inserted, the version row is
set, the ``imports`` row is written and the result is *reconciled against the source from
inside the same transaction*; the commit happens only if the database now holds exactly the
logical state the source did. Any failure rolls the whole import back and leaves the database
as it was.

**Reconciliation is row by row.** Beyond the logical comparison (the runtime store's own reading
of the database against the source) and the row counts, every row built from the source is
compared with the row stored, column by column, for every table: so wrong provenance
(``applied_milestone_id``, ``created_run_id``), a wrong plan column, a wrong domain-run number or
a wrong artefact checksum fails the import even when every count matches. Only what PostgreSQL
generates or the import time sets is outside it (identity ids, ``created_at`` / ``updated_at``,
the cache's ``decided_at``).

**A dry run is the same code path.** ``dry_run=True`` does everything ``import_state`` does,
inside the transaction, including the lock, the emptiness check, every insert and the full
reconciliation, and then rolls back instead of committing. There is no separate validation
that could be weaker. The one thing a rollback does not undo is the ``imports`` table's identity
sequence, which advances (a sequence is never rolled back); the table itself stays empty.

**Roles.** The importer needs only what the runtime role already has: ``INSERT`` on every table
and ``UPDATE`` on ``runtime_state`` (migration 0001 grants both), so it runs as
``dailydigest_app`` with the runtime DSN and needs no owner privilege. It never deletes,
truncates or overwrites: a target that holds anything is refused, not cleared.

**Empty-target rule.** The target must be at the current migration, hold no runs, attempts,
domain runs, stories, milestones, sources, verdicts, digests, artefacts, decisions, cached
adjudications, earlier imports or provider calls, and its version row must be untouched
(``version = 0``, ``ledger_version = 0``, no ``last_run_id``). It takes the runtime advisory lock
while it works, so no Daily or Weekly can run beside it.
"""

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from daily_digest.db import MigrationError, connect, status
from daily_digest.db.connection import Connection
from daily_digest.models.digest import DailyDigest
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.verification import DuplicateAdjudication
from daily_digest.models.weekly import WeeklyDigest
from daily_digest.shadow.equivalence import (
    CACHE_KEY,
    InputComparison,
    InputConfig,
    Mismatch,
    StateView,
    compare,
    compare_inputs,
)
from daily_digest.shadow.importer import (
    IMPORT_STATUS,
    SOURCE_KIND_DIRECTORY,
    SOURCE_KIND_GIT,
    GitSource,
    ImportRows,
    SourceBundle,
    prepare,
    provenance_checksums,
    source_counts,
    view_of_bundle,
)
from daily_digest.shadow.postgres import _SNAPSHOT, ADVISORY_LOCK_KEY, PostgresRuntimeStore
from daily_digest.shadow.records import completed_dailies

APPLICATION_NAME: Final = "daily-digest-import"

INSERT_ORDER: Final = (
    "runs",
    "run_attempts",
    "domain_runs",
    "stories",
    "story_milestones",
    "story_sources",
    "digests",
    "verified_developments",
    "artifacts",
    "collision_decisions",
    "duplicate_adjudications",
)
"""Every table the import fills, parents first, so no foreign key needs deferring."""

MUST_BE_EMPTY: Final = (*INSERT_ORDER, "imports", "provider_calls")


class ImportRefusedError(Exception):
    """The import was not performed (the target is not importable, or the result did not
    reconcile). Nothing was written."""


class ImportBusyError(ImportRefusedError):
    """Another state-changing command holds the runtime lock."""


@dataclass(frozen=True)
class ImportReport:
    """What an import did (or, for a dry run, would do: nothing was committed)."""

    import_id: int | None
    """The ``imports`` row's id; ``None`` for a dry run, which commits no row."""

    source: str
    fingerprint: str
    counts: dict[str, Any]
    version: int
    ledger_version: int
    dry_run: bool = False
    commit: str | None = None
    tree: str | None = None
    inputs: InputComparison | None = None
    """What the Daily and Weekly input comparison covered (``None`` without a config)."""


def describe_target(dsn: str) -> str:
    """``user@host:port/database`` for a DSN, for a person to check which database is meant.
    Never the password, nor anything else in the DSN."""
    try:
        info = conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:
        return "(an unparseable connection string)"
    user = info.get("user") or "(default user)"
    host = info.get("host") or "(local socket)"
    port = info.get("port") or "5432"
    database = info.get("dbname") or "(default database)"
    return f"{user}@{host}:{port}/{database}"


def _insert(table: str, row: Mapping[str, Any]) -> sql.Composed:
    columns = list(row)
    return sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.SQL("dailydigest.") + sql.Identifier(table),
        sql.SQL(", ").join(sql.Identifier(c) for c in columns),
        sql.SQL(", ").join(sql.Placeholder(c) for c in columns),
    )


def table_counts(conn: Connection, tables: Sequence[str] = INSERT_ORDER) -> dict[str, int]:
    """Row counts, by table."""
    counts: dict[str, int] = {}
    for table in tables:
        query = sql.SQL("SELECT count(*) FROM {}").format(
            sql.SQL("dailydigest.") + sql.Identifier(table)
        )
        row = conn.execute(query).fetchone()
        assert row is not None
        counts[table] = int(row[0])
    return counts


# ---------------------------------------------------------------------------
# The import
# ---------------------------------------------------------------------------


def import_state(
    dsn: str,
    root: Path,
    *,
    config: InputConfig | None = None,
    allow_plain: bool = False,
    dry_run: bool = False,
) -> ImportReport:
    """Import the state directory ``root`` into the database ``dsn`` names.

    Args:
        config: when given, the Daily and Weekly inputs assembled from the source and from the
            database are also compared before the commit.
        allow_plain: accept a directory that is not a Git checkout (otherwise it is refused).
        dry_run: do everything, in the same transaction and with the same checks, then roll
            back instead of committing. The database is left as it was.

    Raises:
        SourceStateError: the source is not a clean checkout, or cannot be imported faithfully.
        ImportRefusedError: the target is not an empty, migrated, idle runtime database, or the
            imported state did not reconcile with the source.
        psycopg.Error: the database failed; the transaction rolled back.
    """
    started = datetime.now(UTC)
    prepared = prepare(root, allow_plain=allow_plain)
    bundle, source, rows = prepared.bundle, prepared.source, prepared.rows
    conn = connect(dsn, application_name=APPLICATION_NAME)
    try:
        _take_the_lock(conn)
        try:
            with conn.transaction():
                _require_importable(conn)
                _write(conn, bundle, rows)
                import_id = _record_import(conn, bundle, rows, source, started)
                inputs = _reconcile(conn, bundle, rows, source, config)
                if dry_run:
                    raise psycopg.Rollback()  # ends the block, rolling everything back
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
    finally:
        conn.close()
    return ImportReport(
        import_id=None if dry_run else import_id,
        source=_source_label(bundle.root, source),
        fingerprint=bundle.fingerprint,
        counts=source_counts(bundle, rows),
        version=bundle.versions.version,
        ledger_version=bundle.versions.ledger_version,
        dry_run=dry_run,
        commit=source.commit if source else None,
        tree=source.tree if source else None,
        inputs=inputs,
    )


def _take_the_lock(conn: Connection) -> None:
    try:
        pending = status(conn).pending
    except (psycopg.Error, MigrationError) as exc:
        raise ImportRefusedError(f"the migration state cannot be read: {exc}") from exc
    if pending:
        raise ImportRefusedError(
            f"the database is {len(pending)} migration(s) behind this code; run "
            "`python -m daily_digest.db migrate` with the migration role first"
        )
    row = conn.execute("SELECT pg_try_advisory_lock(%s)", (ADVISORY_LOCK_KEY,)).fetchone()
    if row is None or not row[0]:
        raise ImportBusyError(
            "runtime busy: another state-changing command holds the runtime lock; nothing was "
            "imported"
        )


def _require_importable(conn: Connection) -> None:
    held = {table: n for table, n in table_counts(conn, MUST_BE_EMPTY).items() if n}
    if held:
        raise ImportRefusedError(
            "the target is not empty (" + ", ".join(f"{t}: {n}" for t, n in held.items()) + "): "
            "the importer only fills an empty runtime database and never clears one"
        )
    row = conn.execute(
        "SELECT version, ledger_version, last_run_id FROM dailydigest.runtime_state WHERE id = 1"
    ).fetchone()
    if row is None or tuple(row) != (0, 0, None):
        raise ImportRefusedError(f"the runtime version row is not untouched ({row})")


def _write(conn: Connection, bundle: SourceBundle, rows: ImportRows) -> None:
    with conn.cursor() as cursor:
        for table in INSERT_ORDER:
            table_rows = getattr(rows, table)
            if table_rows:
                cursor.executemany(_insert(table, table_rows[0]), table_rows)
    versions = bundle.versions
    updated = conn.execute(
        "UPDATE dailydigest.runtime_state SET version = %s, ledger_version = %s, "
        "last_run_id = %s, updated_at = now() "
        "WHERE id = 1 AND version = 0 AND ledger_version = 0 AND last_run_id IS NULL",
        (versions.version, versions.ledger_version, versions.last_run_id),
    )
    if updated.rowcount != 1:
        raise ImportRefusedError("the runtime version moved while the import was running")


def _source_label(root: Path, source: GitSource | None) -> str:
    return f"shadow-state@{source.commit}" if source else f"directory:{root}"


def _record_import(
    conn: Connection,
    bundle: SourceBundle,
    rows: ImportRows,
    source: GitSource | None,
    started: datetime,
) -> int:
    row = conn.execute(
        "INSERT INTO dailydigest.imports "
        "(source, source_kind, started_at, finished_at, counts, checksums, status) "
        "VALUES (%s, %s, %s, now(), %s, %s, %s) RETURNING import_id",
        (
            _source_label(bundle.root, source),
            SOURCE_KIND_GIT if source else SOURCE_KIND_DIRECTORY,
            started,
            Jsonb(source_counts(bundle, rows)),
            Jsonb(provenance_checksums(bundle, source, bundle.root)),
            IMPORT_STATUS,
        ),
    ).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


def _reconcile(
    conn: Connection,
    bundle: SourceBundle,
    rows: ImportRows,
    source: GitSource | None,
    config: InputConfig | None,
) -> InputComparison | None:
    """Refuse (so roll back) unless the database now holds exactly the source's logical state."""
    result = reconciliation(conn, bundle, rows, source, config, exact_versions=True)
    if result.problems:
        raise ImportRefusedError(
            "the imported state does not reconcile with the source; nothing was imported:\n  "
            + "\n  ".join(str(p) for p in result.problems[:20])
        )
    return result.inputs


@dataclass(frozen=True)
class Reconciliation:
    """How the database compares with the source."""

    problems: list[Mismatch]
    inputs: InputComparison | None


def reconciliation(
    conn: Connection,
    bundle: SourceBundle,
    rows: ImportRows,
    source: GitSource | None,
    config: InputConfig | None,
    *,
    exact_versions: bool,
) -> Reconciliation:
    """Every way the database differs from the source's logical state, and what was compared.

    Four independent layers, so no single blind spot passes: the logical state (read the way the
    runtime reads it), the Daily and Weekly inputs, every built row against the stored row, and
    the provenance row and version row.
    """
    source_view, stored_view = view_of_bundle(bundle), view_of_postgres(conn)
    found = compare(source_view, stored_view)
    inputs: InputComparison | None = None
    if config is not None:
        inputs = compare_inputs(source_view, stored_view, config)
        found += inputs.mismatches
    counts, expected = table_counts(conn), rows.counts()
    found += [
        Mismatch("row counts", f"{table}: the database has {counts[table]}, the source {n}")
        for table, n in expected.items()
        if counts[table] != n
    ]
    found += row_mismatches(conn, rows)
    found += _import_mismatches(conn, bundle, rows, source)
    found += _version_mismatches(conn, bundle, exact=exact_versions)
    return Reconciliation(found, inputs)


# What identifies a row of each table: the columns two rows are matched on. Every other column
# the built row has is compared; those it does not have (identity ids, ``created_at``,
# ``updated_at``, the cache's ``decided_at`` and ``first_run_id``) are the database's own.
ROW_KEYS: Final = {
    "runs": ("run_id",),
    "run_attempts": ("run_id", "number"),
    "domain_runs": ("run_id", "attempt_number", "position"),
    "stories": ("event_id",),
    "story_milestones": ("event_id", "seq"),
    "story_sources": ("event_id", "seq"),
    "digests": ("digest_id",),
    "verified_developments": ("research_run_id", "ordinal"),
    "artifacts": ("relative_path",),
    "collision_decisions": ("fingerprint",),
    "duplicate_adjudications": ("fingerprint", "model", "prompt_sha256"),
}
MAX_ROW_REPORTS: Final = 5


def _plain(value: Any) -> Any:
    """A value as PostgreSQL gives it back: JSON through a round trip, sequences as lists."""
    if isinstance(value, Jsonb):
        return _json(value.obj)
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


def _json(value: Any) -> Any:
    return json.loads(json.dumps(value))


def row_mismatches(conn: Connection, rows: ImportRows) -> list[Mismatch]:
    """Compare every row built from the source with the row stored, column by column.

    A row is matched by :data:`ROW_KEYS`; one missing, extra or differing in any column the
    import wrote is named. This is what makes wrong provenance fail when the counts still match.
    """
    found: list[Mismatch] = []
    for table in INSERT_ORDER:
        keys = ROW_KEYS[table]
        built: Sequence[dict[str, Any]] = getattr(rows, table)
        columns = list(built[0]) if built else list(keys)
        query = sql.SQL("SELECT {} FROM {}").format(
            sql.SQL(", ").join(sql.Identifier(c) for c in columns),
            sql.SQL("dailydigest.") + sql.Identifier(table),
        )
        with conn.cursor(row_factory=dict_row) as cursor:
            stored = {tuple(r[k] for k in keys): r for r in cursor.execute(query).fetchall()}
        expected = {tuple(row[k] for k in keys): row for row in built}
        problems: list[str] = []
        for key in sorted(set(expected) - set(stored), key=str):
            problems.append(f"{_key_text(key)} is in the source and missing from the database")
        for key in sorted(set(stored) - set(expected), key=str):
            problems.append(f"{_key_text(key)} is in the database and not in the source")
        for key in sorted(set(expected) & set(stored), key=str):
            differing = [c for c in columns if _plain(expected[key][c]) != _plain(stored[key][c])]
            if differing:
                problems.append(f"{_key_text(key)} differs in {', '.join(differing[:4])}")
        found += [Mismatch(table, text) for text in problems[:MAX_ROW_REPORTS]]
        if len(problems) > MAX_ROW_REPORTS:
            found.append(Mismatch(table, f"... and {len(problems) - MAX_ROW_REPORTS} more"))
    return found


def _key_text(key: Iterable[Any]) -> str:
    return "/".join(str(part) for part in key)


def _import_mismatches(
    conn: Connection, bundle: SourceBundle, rows: ImportRows, source: GitSource | None
) -> list[Mismatch]:
    """The provenance row for exactly this source records what this source holds.

    Compared: the source kind (and, for a Git checkout, its label), every count, and the
    fingerprint, file count, ledger checksum, commit, tree and per-run Git tokens. Not compared:
    the path the source was read from (a source can be moved), the gap list (words), and times.
    """
    found = conn.execute(
        "SELECT source, source_kind, counts, checksums FROM dailydigest.imports "
        "WHERE status = %s AND checksums->>'fingerprint' = %s ORDER BY import_id",
        (IMPORT_STATUS, bundle.fingerprint),
    ).fetchall()
    if not found:
        return [
            Mismatch(
                "provenance", f"no completed import has the source fingerprint {bundle.fingerprint}"
            )
        ]
    label, kind, counts, checksums = found[0]
    expected_checksums = provenance_checksums(bundle, source, bundle.root)
    problems: list[str] = []
    if kind != (SOURCE_KIND_GIT if source else SOURCE_KIND_DIRECTORY):
        problems.append("source_kind")
    if source and label != _source_label(bundle.root, source):
        problems.append("source")
    if counts != _json(source_counts(bundle, rows)):
        problems.append("counts")
    problems += [
        f"checksums.{name}"
        for name in (
            "fingerprint",
            "fingerprint_files",
            "ledger_sha256",
            "source_commit",
            "source_tree",
            "run_tokens",
        )
        if _json(expected_checksums[name]) != checksums.get(name)
    ]
    if problems:
        return [Mismatch("provenance", f"the imports row differs in {', '.join(problems)}")]
    return []


def _version_mismatches(conn: Connection, bundle: SourceBundle, *, exact: bool) -> list[Mismatch]:
    row = conn.execute(
        "SELECT version, ledger_version, last_run_id FROM dailydigest.runtime_state WHERE id = 1"
    ).fetchone()
    assert row is not None
    version, ledger_version, last_run_id = row
    expected = bundle.versions
    found: list[Mismatch] = []
    if exact:
        if (version, ledger_version, last_run_id) != (
            expected.version,
            expected.ledger_version,
            expected.last_run_id,
        ):
            found.append(
                Mismatch(
                    "runtime version",
                    f"({version}, {ledger_version}, {last_run_id}) but the import set "
                    f"({expected.version}, {expected.ledger_version}, {expected.last_run_id})",
                )
            )
    elif version < expected.version or ledger_version < expected.ledger_version:
        found.append(Mismatch("runtime version", "the database is behind the import"))
    return found


def view_of_postgres(conn: Connection) -> StateView:
    """The database's logical state, read the way the runtime store reads it."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = {name: cursor.execute(query).fetchall() for name, query in _SNAPSHOT.items()}
        snapshot = PostgresRuntimeStore._snapshot_of(rows)
        done = [r.run_id for r in completed_dailies(snapshot.records)]
        verdict_rows = cursor.execute(_VERDICTS, {"run_ids": done}).fetchall()
        digest_rows = cursor.execute(_DIGESTS).fetchall()
        cache_rows = cursor.execute(_CACHE).fetchall()
    verdicts: dict[str, list[VerifiedEvent]] = {run_id: [] for run_id in done}
    for row in verdict_rows:
        verdicts[row["run_id"]].append(VerifiedEvent.model_validate(row["payload"]))
    digests: dict[str, tuple[dict[str, Any], str]] = {}
    for row in digest_rows:
        model = (DailyDigest if row["digest_type"] == "DAILY" else WeeklyDigest).model_validate(
            row["digest"]
        )
        digests[row["run_id"]] = (json.loads(model.model_dump_json()), row["markdown_sha256"])
    cache: dict[CACHE_KEY, DuplicateAdjudication] = {}
    for row in cache_rows:
        item = DuplicateAdjudication.model_validate(row)
        cache[(item.fingerprint, item.model, item.prompt_sha256)] = item
    return StateView(
        stories=tuple(story for _, story in sorted(snapshot.stories.items())),
        records=snapshot.records,
        decisions=snapshot.decisions,
        verdicts={run_id: tuple(events) for run_id, events in verdicts.items()},
        digests=digests,
        adjudications=cache,
    )


_VERDICTS: Final = """
SELECT wanted.run_id, v.payload
FROM unnest(%(run_ids)s::text[]) WITH ORDINALITY AS wanted(run_id, n)
JOIN dailydigest.verified_developments v ON v.run_id = wanted.run_id
JOIN dailydigest.domain_runs d
  ON d.research_run_id = v.research_run_id AND d.run_id = v.run_id
ORDER BY wanted.n, d.attempt_number, d.position, v.ordinal
"""
_DIGESTS: Final = "SELECT run_id, digest_type, digest, markdown_sha256 FROM dailydigest.digests"
_CACHE: Final = """
SELECT fingerprint, verdict, reason, model, prompt_sha256, group_ids, headlines, urls,
       signals, input_tokens, output_tokens
FROM dailydigest.duplicate_adjudications
"""


# ---------------------------------------------------------------------------
# Verifying an import later
# ---------------------------------------------------------------------------


def verify_import(
    dsn: str, root: Path, *, config: InputConfig | None = None, allow_plain: bool = False
) -> list[Mismatch]:
    """Compare a database with the source state it was imported from, changing nothing.

    A read: it takes no lock and runs in one read-only snapshot, so it can run beside a Daily.
    The source is validated exactly as for an import. It also requires an ``imports`` row for
    exactly this source (same fingerprint) whose recorded counts and checksums are the
    source's. Versions only have to have reached the imported ones, since later commands
    legitimately move them (which is also why this is meant to be run straight after an import).

    Raises:
        SourceStateError: the source is not a clean checkout, or cannot be read.
    """
    prepared = prepare(root, allow_plain=allow_plain)
    conn = connect(dsn, application_name=APPLICATION_NAME)
    try:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            result = reconciliation(
                conn,
                prepared.bundle,
                prepared.rows,
                prepared.source,
                config,
                exact_versions=False,
            )
    finally:
        conn.close()
    return result.problems
