"""The PostgreSQL runtime store (ADR-0031): the same unit of work, durable in a database.

The orchestrator decides what a run does; this is where its state lives when that is
PostgreSQL instead of a Git branch. It satisfies the same ``RuntimeStore`` contract, so
the orchestrator cannot tell the two apart.

**One unit of work** is one state-changing command, and it goes:

1. :meth:`~PostgresRuntimeStore.verify` takes the **global advisory lock**, then reads the
   committed runtime version, stories, run records and reviewed decisions in one short
   ``REPEATABLE READ`` read-only transaction, and closes it.
2. The pipeline runs: Brave, Luna, Sol and all Python logic, against **in-memory** state.
   The stories are a snapshot in a ``MemoryLedgerBackend``; saved records, decisions and the
   promoted stories are held, not written. **No SQL transaction is open** while the lock is
   held: the connection is autocommit and idle.
3. :meth:`~PostgresRuntimeStore.persist` opens **one short transaction**: it compares the
   current ``runtime_state.version`` with the base ``verify`` returned (zero rows updated is a
   lost race: roll back, write nothing, raise), advances the version, and writes the whole
   logical outcome (``shadow.rows.plan_persist`` decided what) before it commits.

Failure semantics follow from that: a FAILED or BLOCKED attempt writes its run, attempt,
domain runs and collision pairs and moves ``version``; it writes no story, no canonical
verdict and no digest, and ``ledger_version`` stays. A completed window is refused by the
orchestrator before any provider exists, so it writes nothing at all.

The one exception to "nothing is written before the final transaction" is the duplicate
adjudication cache: a decision is kept as soon as it is made, in a single autocommit insert
(``ON CONFLICT DO NOTHING``), because it is a cache and costs a model call to lose.

Nothing here reads a run's files to decide anything. Artefacts stay on disk and are indexed
for the humans and the sweep; the database is sufficient authority.
"""

import hashlib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Any, Final, Self

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from daily_digest.config.schema import EventTypesConfig
from daily_digest.db import MigrationError, connect, status
from daily_digest.db.connection import Connection
from daily_digest.db.stories import story_from_rows
from daily_digest.ledger.backend import MemoryLedgerBackend
from daily_digest.ledger.store import StoryLedger
from daily_digest.logging_setup import get_logger
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import DuplicateAdjudication
from daily_digest.shadow.gitstate import (
    PersistenceOutcomeUncertainError,
    RuntimeBusyError,
    StatePersistenceError,
)
from daily_digest.shadow.outcome import ArtifactRef, RunOutcome
from daily_digest.shadow.records import CollisionDecision, RunRecord
from daily_digest.shadow.rows import (
    PersistPlan,
    ReviewFile,
    decision_from_row,
    plan_persist,
    records_from_rows,
    version_number,
)
from daily_digest.verification.adjudication import AdjudicationCache

logger = get_logger(__name__)

ADVISORY_LOCK_KEY: Final = int.from_bytes(b"DDRuntim", "big")
"""The one advisory lock key every state-changing command takes (a bigint, ``DDRuntim``).
Advisory locks are per database, so each mode's database has its own."""

APPLICATION_NAME: Final = "daily-digest-runtime"

REVIEWS_DIRNAME: Final = "shadow_runs"
"""Review packets are written under ``<root>/shadow_runs/<run_id>/attempt-NN/review.md``:
one per attempt. A committed attempt's packet is never touched again (its path is
indexed, and unique). A persist that fails leaves the attempt number unconsumed, so the
retry writes the same path afresh and the index records that packet's checksum."""

VERDICTS_IN_ORDER: Final = """\
SELECT v.candidate_id, v.payload
FROM unnest(%(run_ids)s::text[]) WITH ORDINALITY AS wanted(run_id, n)
JOIN dailydigest.verified_developments v ON v.run_id = wanted.run_id
JOIN dailydigest.domain_runs d
  ON d.research_run_id = v.research_run_id AND d.run_id = v.run_id
ORDER BY wanted.n, d.attempt_number, d.position, v.ordinal"""
"""Verdicts in the order the file layout reads them: the caller's run order, then the
domains in the order they ran, then verification order - never the domain name, a
timestamp or an enum. Documented in ``docs/operations/database.md``."""


class StateConflictError(StatePersistenceError):
    """The runtime state moved while this run worked; nothing was written."""


# ---------------------------------------------------------------------------
# SQL (schema-qualified: nothing relies on search_path)
# ---------------------------------------------------------------------------

_SNAPSHOT: Final = {
    "state": "SELECT version, ledger_version FROM dailydigest.runtime_state WHERE id = 1",
    "stories": "SELECT * FROM dailydigest.stories ORDER BY event_id",
    "milestones": "SELECT * FROM dailydigest.story_milestones ORDER BY event_id, seq",
    "sources": "SELECT * FROM dailydigest.story_sources ORDER BY event_id, seq",
    "runs": "SELECT * FROM dailydigest.runs ORDER BY run_id",
    "attempts": "SELECT * FROM dailydigest.run_attempts ORDER BY run_id, number",
    "domain_runs": (
        "SELECT * FROM dailydigest.domain_runs ORDER BY run_id, attempt_number, position"
    ),
    "digest_files": (
        "SELECT run_id, relative_path FROM dailydigest.artifacts "
        "WHERE digest_id IS NOT NULL ORDER BY relative_path"
    ),
    "decisions": "SELECT * FROM dailydigest.collision_decisions ORDER BY fingerprint",
}

_LOCK: Final = "SELECT pg_try_advisory_lock(%s)"
_UNLOCK: Final = "SELECT pg_advisory_unlock(%s)"
_READ_ONLY_SNAPSHOT: Final = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"

_SWAP: Final = """
UPDATE dailydigest.runtime_state
SET version = version + 1,
    ledger_version = CASE WHEN %(ledger_changed)s THEN version + 1 ELSE ledger_version END,
    updated_at = now()
WHERE id = 1 AND version = %(base)s
RETURNING version, ledger_version
"""
_CURRENT_VERSION: Final = "SELECT version FROM dailydigest.runtime_state WHERE id = 1"
_LAST_RUN: Final = "UPDATE dailydigest.runtime_state SET last_run_id = %s WHERE id = 1"

_UPSERT_RUN_TAIL: Final = """
ON CONFLICT (run_id) DO UPDATE SET
    status = EXCLUDED.status,
    code_version = EXCLUDED.code_version,
    config_fingerprint = EXCLUDED.config_fingerprint,
    ledger_version_before = EXCLUDED.ledger_version_before,
    ledger_version_after = EXCLUDED.ledger_version_after,
    summary = EXCLUDED.summary,
    resolution = EXCLUDED.resolution,
    resolved_at = EXCLUDED.resolved_at,
    updated_at = now()
"""
_UPDATE_STORY: Final = """
UPDATE dailydigest.stories SET
    canonical_title = %(canonical_title)s,
    event_date = %(event_date)s,
    last_material_update = %(last_material_update)s,
    current_status = %(current_status)s,
    event_type = %(event_type)s,
    current_summary = %(current_summary)s,
    entities = %(entities)s,
    geographies = %(geographies)s,
    business_lines = %(business_lines)s,
    intelligence_domains = %(intelligence_domains)s,
    corridors = %(corridors)s,
    dpworld_relevance = %(dpworld_relevance)s,
    digest_appearances = %(digest_appearances)s,
    last_run_id = %(last_run_id)s
WHERE event_id = %(event_id)s
"""

_CACHE_GET: Final = """
SELECT fingerprint, verdict, reason, model, prompt_sha256, group_ids, headlines, urls,
       signals, input_tokens, output_tokens
FROM dailydigest.duplicate_adjudications
WHERE fingerprint = %s AND model = %s AND prompt_sha256 = %s
"""
_CACHE_PUT: Final = """
INSERT INTO dailydigest.duplicate_adjudications
    (fingerprint, verdict, reason, model, prompt_sha256, group_ids, headlines, urls,
     signals, input_tokens, output_tokens)
VALUES (%(fingerprint)s, %(verdict)s, %(reason)s, %(model)s, %(prompt_sha256)s,
        %(group_ids)s, %(headlines)s, %(urls)s, %(signals)s, %(input_tokens)s,
        %(output_tokens)s)
ON CONFLICT DO NOTHING
"""


def _insert(table: str, row: Mapping[str, Any], tail: str = "") -> sql.Composed:
    columns = list(row)
    return sql.SQL("INSERT INTO {} ({}) VALUES ({}) {}").format(
        sql.SQL("dailydigest.") + sql.Identifier(table),
        sql.SQL(", ").join(sql.Identifier(c) for c in columns),
        sql.SQL(", ").join(sql.Placeholder(c) for c in columns),
        sql.SQL(tail),
    )


def _connection_failure(exc: BaseException) -> bool:
    """Whether ``exc`` is the client losing its connection rather than the server refusing a
    statement: libpq connection errors carry no SQLSTATE, SQL errors always do."""
    return isinstance(exc, psycopg.OperationalError | psycopg.InterfaceError) and (
        getattr(exc, "sqlstate", None) is None
    )


@contextmanager
def _failing_as_persistence(action: str, *, commit: bool = False) -> Iterator[None]:
    """A database failure is a ``StatePersistenceError``, which the orchestrator reports as
    ``FAILED_STATE_PERSISTENCE`` instead of crashing.

    With ``commit``, the block is the final transaction: a *connection* failure there may
    have struck after the server committed, so it is reported as
    :class:`PersistenceOutcomeUncertainError`, never as a definite failure.
    """
    try:
        yield
    except StatePersistenceError:
        raise
    except (psycopg.Error, MigrationError) as exc:
        if commit and _connection_failure(exc):
            raise PersistenceOutcomeUncertainError(
                f"the connection failed while committing ({exc}); the outcome may or may not "
                "be durable"
            ) from exc
        raise StatePersistenceError(f"could not {action}: {exc}") from exc


@dataclass(frozen=True)
class Snapshot:
    """The committed state one unit of work started from."""

    version: int
    ledger_version: int
    stories: dict[str, StoryEvent]
    records: dict[str, RunRecord]
    decisions: dict[str, CollisionDecision]
    attempts: dict[str, int]
    """The highest attempt number stored for each run."""


class PostgresRuntimeStore:
    """The runtime state in PostgreSQL, one unit of work per instance.

    A store holds one autocommit connection (no pool). Use it as a context manager, or
    call :meth:`close`: closing the connection releases the advisory lock, and so does
    losing it.
    """

    wants_outcome = True

    def __init__(self, dsn: str, root: Path, *, application_name: str = APPLICATION_NAME) -> None:
        self.root = root
        self._dsn = dsn
        self._application_name = application_name
        self._conn: Connection | None = None
        self._locked = False
        self._snapshot: Snapshot | None = None
        self._reset_unit()

    # -- connection and lock ---------------------------------------------

    @property
    def connection(self) -> Connection:
        """The store's connection, opened on first use. It is autocommit, and between
        statements it is idle: no transaction stays open across provider work."""
        if self._conn is not None and not self._conn.closed:
            return self._conn
        if self._locked:
            raise StatePersistenceError(
                "the connection holding the runtime lock was lost; this unit of work is void"
            )
        with _failing_as_persistence("connect to the runtime database"):
            conn = connect(self._dsn, application_name=self._application_name)
            try:
                pending = status(conn).pending
            except BaseException:
                conn.close()
                raise
        if pending:
            conn.close()
            raise StatePersistenceError(
                f"the database is {len(pending)} migration(s) behind this code; run "
                "`python -m daily_digest.db migrate` with the migration role"
            )
        self._conn = conn
        return conn

    @property
    def locked(self) -> bool:
        """Whether this store holds the runtime lock."""
        return self._locked

    def close(self) -> None:
        """Release the lock and the connection. Safe to call twice."""
        conn, self._conn = self._conn, None
        was_locked, self._locked = self._locked, False
        if conn is None or conn.closed:
            return
        if was_locked:
            try:
                conn.execute(_UNLOCK, (ADVISORY_LOCK_KEY,))
            except psycopg.Error:
                logger.warning("could not release the runtime lock; closing the connection")
        conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    def _lock(self) -> None:
        if self._locked:
            return  # advisory locks stack: taking it twice would need two releases
        with _failing_as_persistence("take the runtime lock"):
            row = self.connection.execute(_LOCK, (ADVISORY_LOCK_KEY,)).fetchone()
        if row is None or not row[0]:
            raise RuntimeBusyError(
                "another state-changing command holds the runtime lock for this database; "
                "nothing was run"
            )
        self._locked = True

    # -- reading ----------------------------------------------------------

    def _load(self) -> Snapshot:
        """Read the committed state in one short read-only transaction, then close it."""
        conn = self.connection
        with _failing_as_persistence("read the runtime state"), conn.transaction():
            conn.execute(_READ_ONLY_SNAPSHOT)
            with conn.cursor(row_factory=dict_row) as cursor:
                rows = {name: cursor.execute(query).fetchall() for name, query in _SNAPSHOT.items()}
        try:
            return self._snapshot_of(rows)
        except ValueError as exc:  # pydantic's ValidationError is one
            raise StatePersistenceError(
                f"the runtime database holds state this code cannot read: {exc}"
            ) from exc

    @staticmethod
    def _snapshot_of(rows: Mapping[str, list[dict[str, Any]]]) -> Snapshot:
        (state,) = rows["state"]
        milestones: dict[str, list[dict[str, Any]]] = {}
        for row in rows["milestones"]:
            milestones.setdefault(row["event_id"], []).append(row)
        sources: dict[str, list[dict[str, Any]]] = {}
        for row in rows["sources"]:
            sources.setdefault(row["event_id"], []).append(row)
        stories = {
            row["event_id"]: story_from_rows(
                row, milestones.get(row["event_id"], []), sources.get(row["event_id"], [])
            )
            for row in rows["stories"]
        }
        digest_dirs: dict[str, str] = {}
        for row in rows["digest_files"]:
            digest_dirs.setdefault(
                row["run_id"], PurePosixPath(row["relative_path"]).parent.as_posix()
            )
        attempts: dict[str, int] = {}
        for row in rows["attempts"]:
            attempts[row["run_id"]] = max(attempts.get(row["run_id"], 0), row["number"])
        return Snapshot(
            version=state["version"],
            ledger_version=state["ledger_version"],
            stories=stories,
            records=records_from_rows(
                rows["runs"], rows["attempts"], rows["domain_runs"], digest_dirs
            ),
            decisions={d["fingerprint"]: decision_from_row(d) for d in rows["decisions"]},
            attempts=attempts,
        )

    def _committed(self) -> Snapshot:
        """The committed state: loaded once per unit of work, so every read agrees."""
        if self._snapshot is None:
            self._snapshot = self._load()
        return self._snapshot

    # -- the unit of work --------------------------------------------------

    def _reset_unit(self) -> None:
        self._records: dict[str, RunRecord] = {}
        self._decisions: dict[str, CollisionDecision] = {}
        self._staged: MemoryLedgerBackend | None = None
        self._promoted: dict[str, StoryEvent] | None = None
        self._reviews: dict[tuple[str, int], ReviewFile] = {}

    def verify(self) -> str:
        """Take the runtime lock, then read the committed state; return its version.

        Raises:
            RuntimeBusyError: another command holds the lock.
            StatePersistenceError: the database is unreachable, behind this code, or the
                connection that held the lock is gone.
        """
        self._lock()
        self._snapshot = self._load()
        self._reset_unit()
        return str(self._snapshot.version)

    def persist(
        self, message: str, *, base: str | None, outcome: RunOutcome | None = None
    ) -> str | None:
        """Write everything saved since ``verify`` in one transaction, only on top of
        ``base``; return the new version. ``message`` is not stored: the run and its
        status are the audit trail.

        Raises:
            StateConflictError: another commit moved the version; nothing was written.
            StatePersistenceError: the unit of work contradicts itself (see ``plan_persist``),
                or the database failed; nothing was written.
        """
        if not self._locked:
            raise StatePersistenceError("persist needs verify: the runtime lock is not held")
        snapshot = self._committed()
        if version_number(base, "base version") != snapshot.version:
            raise StatePersistenceError(
                f"persist is on top of {base!r}, but verify returned {snapshot.version}"
            )
        plan = plan_persist(
            records=self._records,
            decisions=self._decisions,
            stored_attempts=snapshot.attempts,
            committed=snapshot.stories,
            promoted=self._promoted,
            outcome=outcome,
            reviews=tuple(self._reviews.values()),
        )
        if plan.empty:
            return base
        conn = self.connection
        with _failing_as_persistence("make the outcome durable", commit=True), conn.transaction():
            new_version = self._swap(conn, snapshot.version, plan)
            self._apply(conn, plan)
        logger.info("runtime state committed", extra={"version": new_version, "run": message})
        self._reset_unit()
        try:
            self._snapshot = self._load()
        except StatePersistenceError:  # committed; the next read loads afresh
            self._snapshot = None
        return str(new_version)

    def _swap(self, conn: Connection, base: int, plan: PersistPlan) -> int:
        """Compare-and-swap the version: exactly one row, or nothing is written."""
        row = conn.execute(_SWAP, {"base": base, "ledger_changed": plan.ledger_changed}).fetchone()
        if row is None:
            current = conn.execute(_CURRENT_VERSION).fetchone()
            raise StateConflictError(
                f"the runtime state moved from version {base} to "
                f"{current[0] if current else '?'} while this run was working; nothing was "
                "written, and the other commit stands"
            )
        return int(row[0])

    def _apply(self, conn: Connection, plan: PersistPlan) -> None:
        """Parents first, so no foreign key needs deferring."""
        with conn.cursor() as cursor:
            for row in plan.runs:
                cursor.execute(_insert("runs", row, _UPSERT_RUN_TAIL), row)
            for table, rows in (
                ("run_attempts", plan.attempts),
                ("domain_runs", plan.domain_runs),
                ("stories", plan.stories_created),
            ):
                for row in rows:
                    cursor.execute(_insert(table, row), row)
            for row in plan.stories_updated:
                cursor.execute(_UPDATE_STORY, row)
                if cursor.rowcount != 1:
                    raise StatePersistenceError(f"story {row['event_id']} is no longer stored")
            for table, rows in (
                ("story_milestones", plan.milestones),
                ("story_sources", plan.sources),
                ("verified_developments", plan.verdicts),
                ("digests", plan.digests),
                ("artifacts", plan.artifacts),
                ("collision_decisions", plan.decisions),
            ):
                for row in rows:
                    cursor.execute(_insert(table, row), row)
            if plan.last_run_id is not None:
                cursor.execute(_LAST_RUN, (plan.last_run_id,))

    # -- run control ------------------------------------------------------

    def records(self) -> dict[str, RunRecord]:
        return {**self._committed().records, **self._records}

    def decisions(self) -> dict[str, CollisionDecision]:
        return {**self._committed().decisions, **self._decisions}

    def save_record(self, record: RunRecord, *, review: str | None = None) -> None:
        """Hold a run's record for ``persist``. Its review packet, a human-readable copy, is
        written now - before the transaction, to an attempt-scoped path - and indexed with
        the attempt's rows."""
        if review is not None:
            if not record.attempts:
                raise StatePersistenceError(f"{record.run_id} has no attempt to review")
            self._write_review(record.run_id, record.attempts[-1].number, review)
        self._records[record.run_id] = record

    def _write_review(self, run_id: str, attempt: int, review: str) -> None:
        path = self.root / REVIEWS_DIRNAME / run_id / f"attempt-{attempt:02d}" / "review.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = review.encode("utf-8")
        path.write_bytes(data)
        self._reviews[(run_id, attempt)] = ReviewFile(
            run_id=run_id,
            attempt_number=attempt,
            artifact=ArtifactRef(
                kind="review",
                relative_path=path.resolve().relative_to(self.root.resolve()).as_posix(),
                sha256=hashlib.sha256(data).hexdigest(),
                bytes=len(data),
                retention_class="standard",
            ),
        )

    def save_decision(self, decision: CollisionDecision) -> None:
        self._decisions[decision.fingerprint] = decision

    def adjudication_cache(self) -> AdjudicationCache:
        return PostgresAdjudicationCache(self)

    # -- the Story Ledger -------------------------------------------------

    def ledger_version(self) -> str | None:
        """The committed ledger version as text; once the run has promoted stories that
        differ from the committed ones, the version the commit will give it."""
        snapshot = self._committed()
        if self._promoted is not None and self._promoted != snapshot.stories:
            return str(snapshot.version + 1)
        return str(snapshot.ledger_version)

    def stories(self) -> tuple[StoryEvent, ...]:
        stories = self._promoted if self._promoted is not None else self._committed().stories
        return tuple(story for _, story in sorted(stories.items()))

    def stage_ledger(self) -> None:
        """Begin an in-memory working copy of the stories as this store now holds them (the
        promoted ones, once there are some, else the committed ones), dropping any earlier
        copy. PostgreSQL is not touched: the run mutates the copy."""
        current = self._promoted if self._promoted is not None else self._committed().stories
        self._staged = MemoryLedgerBackend(current)

    def open_staged_ledger(self, event_types: EventTypesConfig) -> StoryLedger:
        if self._staged is None:
            raise StatePersistenceError("stage the ledger before opening it")
        return StoryLedger(self._staged, event_types=event_types)

    def promote_staged_ledger(self) -> None:
        """Mark the working copy as the stories the final commit will write. Nothing is
        written: durability is ``persist``'s."""
        if self._staged is not None:
            self._promoted = self._staged.load()

    def discard_staged_ledger(self) -> None:
        self._staged = None

    # -- reporting inputs -------------------------------------------------

    def verified_developments(self, records: Sequence[RunRecord]) -> tuple[VerifiedEvent, ...]:
        """The verdicts of the given runs: caller's run order, then domain position, then
        verification order (``VERDICTS_IN_ORDER``). A read; whether a run may be reported is
        for the caller to decide first."""
        run_ids = [record.run_id for record in records]
        if not run_ids:
            return ()
        conn = self.connection
        with _failing_as_persistence("read verified developments"):
            rows = conn.execute(VERDICTS_IN_ORDER, {"run_ids": run_ids}).fetchall()
        return tuple(VerifiedEvent.model_validate(payload) for _, payload in rows)


class PostgresAdjudicationCache:
    """The duplicate-adjudication cache in PostgreSQL, keyed (fingerprint, model, prompt).

    Insert-only: a decision is never updated, and a decision made under another model or
    prompt is another row. Each call is a single autocommit statement on the store's
    connection, so a decision is kept the moment it is made - the deliberate exception to
    writing only in the final transaction - and no transaction is left open.
    """

    def __init__(self, store: PostgresRuntimeStore) -> None:
        self._store = store

    def get(self, fingerprint: str, model: str, prompt_sha256: str) -> DuplicateAdjudication | None:
        conn = self._store.connection
        with (
            _failing_as_persistence("read the adjudication cache"),
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            row = cursor.execute(_CACHE_GET, (fingerprint, model, prompt_sha256)).fetchone()
        return DuplicateAdjudication.model_validate(row) if row is not None else None

    def put(self, adjudication: DuplicateAdjudication) -> None:
        if adjudication.error is not None:
            return  # an error is never cached: it is asked again next time
        conn = self._store.connection
        with _failing_as_persistence("write the adjudication cache"):
            conn.execute(
                _CACHE_PUT,
                {
                    "fingerprint": adjudication.fingerprint,
                    "verdict": str(adjudication.verdict),
                    "reason": adjudication.reason,
                    "model": adjudication.model,
                    "prompt_sha256": adjudication.prompt_sha256,
                    "group_ids": list(adjudication.group_ids),
                    "headlines": Jsonb(list(adjudication.headlines)),
                    "urls": Jsonb([list(side) for side in adjudication.urls]),
                    "signals": list(adjudication.signals),
                    "input_tokens": adjudication.input_tokens,
                    "output_tokens": adjudication.output_tokens,
                },
            )
