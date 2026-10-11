"""The migration mechanism against real PostgreSQL.

Run with a test database:

    export DAILYDIGEST_TEST_DATABASE_URL=postgresql://dailydigest_migrate@127.0.0.1/dailydigest_test
    pytest -m postgres

Every test starts by dropping the ``dailydigest`` schema, and does so only on
``dailydigest_test`` (``tests/postgres_support.py``).
"""

import hashlib
from collections.abc import Iterator

import psycopg
import pytest

from daily_digest.db import (
    Migration,
    MigrationError,
    connect,
    discover,
    migrate,
    status,
)
from daily_digest.db.connection import Connection
from tests.postgres_support import assert_connected_to_test_database, reset_schema

pytestmark = pytest.mark.postgres

SHIPPED = discover()


def extra(version: int, name: str, sql: str) -> Migration:
    text = sql + "\n"
    return Migration(f"{version:04d}", name, text, hashlib.sha256(text.encode()).hexdigest())


def create_table(version: int, name: str, *, then: str = "") -> Migration:
    """A migration that creates ``dailydigest.<name>``, then runs ``then``."""
    return extra(version, name, f"CREATE TABLE dailydigest.{name} (id int); {then}")


@pytest.fixture
def db(test_dsn: str) -> Iterator[Connection]:
    """A migration-role connection to an empty ``dailydigest`` schema."""
    conn = connect(test_dsn, application_name="daily-digest-test")
    try:
        assert_connected_to_test_database(conn)
        reset_schema(conn)
        yield conn
    finally:
        conn.close()


def recorded(conn: Connection) -> list[tuple[str, str, str]]:
    return conn.execute(
        "SELECT version, name, checksum FROM dailydigest.schema_migrations ORDER BY version"
    ).fetchall()


def table_exists(conn: Connection, name: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"dailydigest.{name}",)).fetchone()
    return bool(row and row[0])


class TestFromEmpty:
    def test_an_empty_database_gets_every_migration_and_each_is_recorded(
        self, db: Connection
    ) -> None:
        assert not table_exists(db, "schema_migrations")

        applied = migrate(db)

        assert applied == SHIPPED
        assert recorded(db) == [(m.version, m.name, m.checksum) for m in SHIPPED]
        assert table_exists(db, "stories") and table_exists(db, "runs")

    def test_a_second_run_applies_nothing_and_changes_nothing(self, db: Connection) -> None:
        migrate(db)
        before = db.execute(
            "SELECT version, applied_at FROM dailydigest.schema_migrations ORDER BY version"
        ).fetchall()

        assert migrate(db) == ()

        after = db.execute(
            "SELECT version, applied_at FROM dailydigest.schema_migrations ORDER BY version"
        ).fetchall()
        assert after == before
        assert status(db).up_to_date

    def test_status_reports_an_untouched_database_without_creating_anything(
        self, db: Connection
    ) -> None:
        state = status(db)

        assert state.applied == () and state.pending == SHIPPED
        assert not table_exists(db, "schema_migrations")
        schema = db.execute(
            "SELECT count(*) FROM pg_namespace WHERE nspname = 'dailydigest'"
        ).fetchone()
        assert schema == (0,)

    def test_the_applied_state_can_be_inspected(self, db: Connection) -> None:
        migrate(db)

        state = status(db)

        assert state.up_to_date
        assert [(a.version, a.name, a.checksum) for a in state.applied] == [
            (m.version, m.name, m.checksum) for m in SHIPPED
        ]
        assert all(a.applied_at is not None for a in state.applied)


class TestTheTelemetryMigrationIsAdditive:
    def test_a_database_at_0001_gains_only_0002_and_keeps_its_data(self, db: Connection) -> None:
        assert [m.version for m in SHIPPED] == ["0001", "0002"]
        assert migrate(db, SHIPPED[:1]) == SHIPPED[:1]
        db.execute(
            "INSERT INTO dailydigest.runs (run_id, kind, mode, timezone, run_date, window_start, "
            "window_end, status, config_fingerprint) VALUES ('shadow-daily-2026-10-01-asia-dubai',"
            " 'daily', 'shadow', 'Asia/Dubai', '2026-10-01', '2026-09-30 00:00+04', "
            "'2026-10-01 00:00+04', 'FAILED', 'f')"
        )
        before = db.execute("SELECT version, ledger_version FROM dailydigest.runtime_state")
        state = before.fetchall()
        assert not table_exists(db, "provider_calls")

        applied = migrate(db)

        assert applied == (SHIPPED[1],)  # 0001 is not applied again
        assert table_exists(db, "provider_calls")
        assert recorded(db) == [(m.version, m.name, m.checksum) for m in SHIPPED]
        assert db.execute("SELECT count(*) FROM dailydigest.runs").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM dailydigest.provider_calls").fetchone() == (0,)
        assert (
            db.execute("SELECT version, ledger_version FROM dailydigest.runtime_state").fetchall()
            == state
        )
        assert migrate(db) == () and status(db).up_to_date

    def test_the_first_migration_is_recorded_with_the_checksum_it_was_applied_with(
        self, db: Connection
    ) -> None:
        migrate(db)
        (checksum,) = db.execute(
            "SELECT checksum FROM dailydigest.schema_migrations WHERE version = '0001'"
        ).fetchone()  # type: ignore[misc]
        assert checksum == "e1cc3ba5432dc9f6cf624c8d939fe4ab77da8e0b596cea313c8d96f7e24c9d10"


class TestAtomicity:
    def test_a_failed_migration_is_rolled_back_whole_and_not_recorded(self, db: Connection) -> None:
        bad = extra(
            len(SHIPPED) + 1,
            "half_done",
            "CREATE TABLE dailydigest.half_done (id int); SELECT 1 / 0;",
        )

        with pytest.raises(MigrationError, match=r"half_done failed and was rolled back"):
            migrate(db, (*SHIPPED, bad))

        assert not table_exists(db, "half_done")  # the statement before the error is undone
        assert [v for v, _, _ in recorded(db)] == [m.version for m in SHIPPED]
        assert status(db, SHIPPED).up_to_date

    def test_a_failed_migration_can_be_fixed_and_applied(self, db: Connection) -> None:
        bad = extra(
            len(SHIPPED) + 1, "fixme", "CREATE TABLE dailydigest.fixme (id int); SELECT 1/0;"
        )
        with pytest.raises(MigrationError):
            migrate(db, (*SHIPPED, bad))

        fixed = extra(len(SHIPPED) + 1, "fixme", "CREATE TABLE dailydigest.fixme (id int);")

        assert migrate(db, (*SHIPPED, fixed)) == (fixed,)
        assert table_exists(db, "fixme")

    def test_an_error_in_the_middle_leaves_earlier_migrations_applied(self, db: Connection) -> None:
        n = len(SHIPPED)
        first = extra(n + 1, "first_ok", "CREATE TABLE dailydigest.first_ok (id int);")
        second = extra(
            n + 2, "second_bad", "CREATE TABLE dailydigest.second_bad (id int); SELECT 1/0;"
        )
        third = extra(n + 3, "third", "CREATE TABLE dailydigest.third (id int);")

        with pytest.raises(MigrationError):
            migrate(db, (*SHIPPED, first, second, third))

        assert table_exists(db, "first_ok")
        assert not table_exists(db, "second_bad") and not table_exists(db, "third")
        assert [v for v, _, _ in recorded(db)] == [m.version for m in (*SHIPPED, first)]


class TestOrderAndImmutability:
    def test_migrations_are_applied_and_recorded_in_number_order(self, db: Connection) -> None:
        n = len(SHIPPED)
        steps = tuple(
            extra(n + i, f"step_{i}", f"CREATE TABLE dailydigest.step_{i} (id int);")
            for i in (1, 2, 3)
        )

        migrate(db, (*SHIPPED, *steps))

        by_time = db.execute(
            "SELECT version FROM dailydigest.schema_migrations ORDER BY applied_at, version"
        ).fetchall()
        assert [v for (v,) in by_time] == [m.version for m in (*SHIPPED, *steps)]

    def test_an_applied_migration_that_was_edited_is_refused_and_nothing_runs(
        self, db: Connection
    ) -> None:
        migrate(db)
        edited = Migration(
            SHIPPED[0].version, SHIPPED[0].name, SHIPPED[0].sql + "\n-- edited\n", "0" * 64
        )
        marker = extra(
            len(SHIPPED) + 1, "must_not_run", "CREATE TABLE dailydigest.must_not_run (id int);"
        )

        with pytest.raises(MigrationError, match="changed after it was applied"):
            migrate(db, (edited, *SHIPPED[1:], marker))

        assert not table_exists(db, "must_not_run")

    def test_a_database_ahead_of_the_code_is_refused(self, db: Connection) -> None:
        n = len(SHIPPED)
        newer = extra(n + 1, "newer", "CREATE TABLE dailydigest.newer (id int);")
        migrate(db, (*SHIPPED, newer))

        with pytest.raises(MigrationError, match="ahead of the code"):
            status(db, SHIPPED)

    def test_the_packaged_files_are_the_ones_recorded(self, db: Connection) -> None:
        migrate(db)

        for version, _, checksum in recorded(db):
            (file,) = (m for m in discover() if m.version == version)
            assert hashlib.sha256(file.sql.encode()).hexdigest() == checksum


class TestTheConnectionIsOneTheRunnerCanOwn:
    def schema_exists(self, conn: Connection) -> bool:
        row = conn.execute("SELECT count(*) FROM pg_namespace WHERE nspname = 'dailydigest'")
        return row.fetchone() != (0,)

    def test_a_connection_that_is_not_autocommit_is_refused_and_nothing_is_created(
        self, test_dsn: str, db: Connection
    ) -> None:
        with psycopg.connect(test_dsn) as borrowed:  # psycopg's default: not autocommit
            assert not borrowed.autocommit
            with pytest.raises(MigrationError, match="needs an autocommit connection"):
                migrate(borrowed)
            with pytest.raises(MigrationError, match="needs an autocommit connection"):
                status(borrowed)
            # It was refused before a single statement: nothing is open on it.
            assert borrowed.info.transaction_status is psycopg.pq.TransactionStatus.IDLE

        assert not self.schema_exists(db)

    def test_a_transaction_the_caller_has_open_is_refused_not_joined(
        self, test_dsn: str, db: Connection
    ) -> None:
        with connect(test_dsn) as conn, conn.transaction():
            with pytest.raises(MigrationError, match="inside a transaction"):
                migrate(conn)
            assert transaction_status(conn) is psycopg.pq.TransactionStatus.INTRANS

        assert not self.schema_exists(db)  # and the caller's own rollback took nothing with it


class TestTheBootstrapTableKeepsItsShape:
    """The table the runner creates for itself, as it exists in a real database."""

    def test_schema_migrations_is_what_the_bootstrap_says(self, db: Connection) -> None:
        migrate(db)

        columns = db.execute(
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns "
            "WHERE table_schema = 'dailydigest' AND table_name = 'schema_migrations' "
            "ORDER BY ordinal_position"
        ).fetchall()
        constraints = db.execute(
            "SELECT contype, count(*) FROM pg_constraint "
            "WHERE conrelid = 'dailydigest.schema_migrations'::regclass "
            "GROUP BY contype ORDER BY contype"
        ).fetchall()
        key = db.execute(
            "SELECT a.attname FROM pg_constraint c JOIN pg_attribute a "
            "ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey) "
            "WHERE c.conrelid = 'dailydigest.schema_migrations'::regclass AND c.contype = 'p'"
        ).fetchall()

        assert columns == [
            ("version", "text", "NO", None),
            ("name", "text", "NO", None),
            ("checksum", "text", "NO", None),
            ("applied_at", "timestamp with time zone", "NO", "now()"),
        ]
        assert constraints == [("c", 3), ("p", 1)]
        assert key == [("version",)]


def transaction_status(conn: Connection) -> psycopg.pq.TransactionStatus:
    return conn.info.transaction_status


def test_the_connection_helper_opens_an_autocommit_session(test_dsn: str) -> None:
    idle, in_transaction = psycopg.pq.TransactionStatus.IDLE, psycopg.pq.TransactionStatus.INTRANS
    with connect(test_dsn) as conn:
        assert conn.autocommit
        assert transaction_status(conn) is idle
        conn.execute("SELECT 1")
        assert transaction_status(conn) is idle  # a statement does not leave a transaction open
        with conn.transaction():
            assert transaction_status(conn) is in_transaction
        assert transaction_status(conn) is idle
