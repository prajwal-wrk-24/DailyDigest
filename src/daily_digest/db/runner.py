"""Ordered SQL migrations, run by a small project-owned runner (ADR-0031).

A migration is one file, ``NNNN_short_name.sql``, in ``daily_digest/db/migrations``.
Numbers run from ``0001`` without gaps, and the order is the number. The runner:

* applies each migration, in order, in **its own transaction** together with the
  row that records it in ``dailydigest.schema_migrations``, so a migration is
  either fully applied and recorded or not applied at all;
* records the file's sha256, and refuses to continue if an applied migration's
  file has since changed, was renamed, or is missing: **applied migrations are
  immutable** - a change is a new migration;
* refuses a migration older than one already applied (out of order);
* takes an ``EXCLUSIVE`` lock on ``schema_migrations`` for each migration, so two
  runners cannot apply the same one twice; the second waits, finds it recorded,
  and skips it;
* does nothing when the database is already up to date.

The runner needs an **autocommit** connection with no transaction open
(``daily_digest.db.connect`` gives one). It owns its transactions, one per migration,
and would otherwise either join a caller's transaction as a savepoint (so its
migrations are not durable until the caller commits, or can be rolled back with it)
or leave one open. Both are refused up front with a ``MigrationError``; the runner
never commits a transaction it did not start.

There are no down-migrations (no accepted ADR asks for them): a mistake is fixed
by a later migration, or by restoring a backup.

Migration SQL must be able to run in a transaction (no ``CREATE INDEX
CONCURRENTLY``), must name objects with their schema (``dailydigest.stories``),
and is repository-owned text: it is executed as written, never built from input.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from importlib.resources import files
from importlib.resources.abc import Traversable
from itertools import pairwise
from typing import Any, Final

import psycopg

from daily_digest.db.connection import Connection

SCHEMA: Final = "dailydigest"
"""The one schema holding every object. Created by the runner, owned by the migration
role; the runtime role gets only the privileges the migrations grant it."""

_FILENAME: Final = re.compile(r"^(?P<version>\d{4})_(?P<name>[a-z0-9]+(?:_[a-z0-9]+)*)\.sql$")

_BOOTSTRAP: Final = """
CREATE SCHEMA IF NOT EXISTS dailydigest;
CREATE TABLE IF NOT EXISTS dailydigest.schema_migrations (
    version    text PRIMARY KEY CHECK (version ~ '^[0-9]{4}$'),
    name       text NOT NULL CHECK (name ~ '^[a-z0-9]+(_[a-z0-9]+)*$'),
    checksum   text NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);
"""
"""The bootstrap, which lives outside the numbered migrations because it creates the
table that records them. It is ``IF NOT EXISTS``, so editing it would not change an
existing database: **its exact text is frozen**, pinned by a regression test
(``tests/test_db_runner.py``). Changing the shape of ``schema_migrations`` needs a
deliberate plan, not an edit here."""
_TABLE_EXISTS: Final = "SELECT to_regclass('dailydigest.schema_migrations') IS NOT NULL"
_APPLIED: Final = (
    "SELECT version, name, checksum, applied_at FROM dailydigest.schema_migrations ORDER BY version"
)
_APPLIED_VERSIONS: Final = "SELECT version FROM dailydigest.schema_migrations"
_LOCK: Final = "LOCK TABLE dailydigest.schema_migrations IN EXCLUSIVE MODE"
_RECORD: Final = (
    "INSERT INTO dailydigest.schema_migrations (version, name, checksum) VALUES (%s, %s, %s)"
)


class MigrationError(Exception):
    """The migrations on disk, or in the database, cannot be applied safely."""


def _require_autocommit(conn: Connection) -> None:
    """Refuse a connection the runner cannot own the transactions of."""
    if not conn.autocommit:
        raise MigrationError(
            "the migration runner needs an autocommit connection (daily_digest.db.connect): "
            "it runs each migration in its own transaction and must not commit one it "
            "did not start"
        )
    if conn.info.transaction_status is not psycopg.pq.TransactionStatus.IDLE:
        raise MigrationError(
            "the connection is inside a transaction, which the migration runner would "
            "join rather than own: finish it (or use a fresh connection) first"
        )


@dataclass(frozen=True)
class Migration:
    """One migration file."""

    version: str
    """``0001``: the order, and the immutable identity."""

    name: str
    sql: str
    checksum: str
    """sha256 of the file's bytes."""

    @property
    def identifier(self) -> str:
        return f"{self.version}_{self.name}"


@dataclass(frozen=True)
class AppliedMigration:
    """One row of ``schema_migrations``."""

    version: str
    name: str
    checksum: str
    applied_at: datetime


@dataclass(frozen=True)
class MigrationStatus:
    """Where a database stands against the migrations this code has."""

    applied: tuple[AppliedMigration, ...]
    pending: tuple[Migration, ...]

    @property
    def up_to_date(self) -> bool:
        return not self.pending


def discover(directory: Traversable | None = None) -> tuple[Migration, ...]:
    """Every migration in ``directory`` (default: the packaged ones), in order.

    Raises:
        MigrationError: a ``.sql`` file is misnamed or empty, two files share a
            number, or the numbers are not ``0001``, ``0002``, ... without gaps.
    """
    source = directory if directory is not None else files("daily_digest.db") / "migrations"
    found: list[Migration] = []
    for entry in source.iterdir():
        if not entry.is_file() or not entry.name.endswith(".sql"):
            continue
        match = _FILENAME.match(entry.name)
        if match is None:
            raise MigrationError(f"{entry.name}: a migration file is named NNNN_short_name.sql")
        data = entry.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MigrationError(f"{entry.name}: not valid UTF-8: {exc}") from exc
        if not text.strip():
            raise MigrationError(f"{entry.name}: the migration is empty")
        found.append(
            Migration(
                version=match["version"],
                name=match["name"],
                sql=text,
                checksum=hashlib.sha256(data).hexdigest(),
            )
        )
    found.sort(key=lambda m: (m.version, m.name))
    for earlier, later in pairwise(found):
        if earlier.version == later.version:
            raise MigrationError(
                f"two migrations share number {earlier.version}: "
                f"{earlier.identifier}.sql and {later.identifier}.sql"
            )
    for position, migration in enumerate(found, start=1):
        if migration.version != f"{position:04d}":
            raise MigrationError(
                f"migrations must be numbered 0001, 0002, ... without gaps: expected "
                f"{position:04d}, found {migration.identifier}.sql"
            )
    return tuple(found)


def check(
    applied: tuple[AppliedMigration, ...], migrations: tuple[Migration, ...]
) -> tuple[Migration, ...]:
    """The migrations still to apply, after proving the recorded ones are intact.

    Pure: no database. Raises ``MigrationError`` for an applied migration this
    code does not have, one whose name or file has changed since it was applied,
    or a pending migration numbered below one already applied.
    """
    known = {m.version: m for m in migrations}
    for record in applied:
        migration = known.get(record.version)
        if migration is None:
            raise MigrationError(
                f"the database has migration {record.version}_{record.name} applied, which "
                "this code does not have: the database is ahead of the code, or a "
                "migration file is missing"
            )
        if record.name != migration.name:
            raise MigrationError(
                f"migration {record.version} was applied as {record.name!r} but is now "
                f"named {migration.name!r}: applied migrations are immutable"
            )
        if record.checksum != migration.checksum:
            raise MigrationError(
                f"migration {migration.identifier} was changed after it was applied: "
                "applied migrations are immutable, add a new migration instead"
            )
    done = {record.version for record in applied}
    pending = tuple(m for m in migrations if m.version not in done)
    if pending and done and pending[0].version < max(done):
        raise MigrationError(
            f"migration {pending[0].identifier} is older than migration {max(done)}, which "
            "is already applied: migrations must be applied in order"
        )
    return pending


def _read_applied(conn: Connection) -> tuple[AppliedMigration, ...]:
    exists = conn.execute(_TABLE_EXISTS).fetchone()
    if exists is None or not exists[0]:
        return ()
    return tuple(AppliedMigration(*row) for row in conn.execute(_APPLIED).fetchall())


def status(conn: Connection, migrations: tuple[Migration, ...] | None = None) -> MigrationStatus:
    """Which migrations the database has applied, and which are pending.

    Read-only: it creates nothing, so a runtime role with ``SELECT`` on
    ``schema_migrations`` can use it. A database no migration has touched is
    simply entirely pending.

    Raises:
        MigrationError: the connection is not a plain autocommit one, or see
            :func:`check`.
    """
    _require_autocommit(conn)
    available = discover() if migrations is None else migrations
    applied = _read_applied(conn)
    return MigrationStatus(applied=applied, pending=check(applied, available))


def migrate(
    conn: Connection, migrations: tuple[Migration, ...] | None = None
) -> tuple[Migration, ...]:
    """Apply every pending migration, in order; return the ones applied now.

    Needs the migration role: it creates the schema and ``schema_migrations`` when
    absent. Safe to run again - an up-to-date database applies nothing.

    Raises:
        MigrationError: the connection is not a plain autocommit one, the migrations
            are inconsistent (see :func:`check`), or one failed. A failed migration is
            rolled back and not recorded; earlier ones stay applied.
    """
    _require_autocommit(conn)
    available = discover() if migrations is None else migrations
    with conn.transaction():
        conn.execute(_BOOTSTRAP)
    pending = check(_read_applied(conn), available)

    applied_now: list[Migration] = []
    for migration in pending:
        with conn.transaction():
            conn.execute(_LOCK)
            rows: list[tuple[Any, ...]] = conn.execute(_APPLIED_VERSIONS).fetchall()
            if migration.version in {row[0] for row in rows}:
                continue  # another runner applied it while this one waited for the lock
            try:
                # Repository-owned SQL, executed as written (see the module docstring).
                conn.execute(migration.sql)
            except psycopg.Error as exc:
                raise MigrationError(
                    f"migration {migration.identifier} failed and was rolled back: {exc}"
                ) from exc
            conn.execute(_RECORD, (migration.version, migration.name, migration.checksum))
        applied_now.append(migration)
    return tuple(applied_now)
