"""The migration runner's logic, without a database.

Discovery and validation are pure. The apply loop is driven through
``FakeDb``, which models just what the runner relies on: one transaction that
either commits everything it did or restores everything, and the
``schema_migrations`` rows. ``test_postgres_schema`` proves the same behaviour
against real PostgreSQL.
"""

import hashlib
import random
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import Any, cast

import psycopg
import pytest

from daily_digest.db import runner
from daily_digest.db.connection import Connection
from daily_digest.db.runner import (
    AppliedMigration,
    Migration,
    MigrationError,
    check,
    discover,
    migrate,
    status,
)

SHIPPED = discover()


def migration(version: int, name: str = "step", sql: str = "SELECT 1;") -> Migration:
    text = f"-- {version}\n{sql}\n"
    return Migration(
        version=f"{version:04d}",
        name=name,
        sql=text,
        checksum=hashlib.sha256(text.encode()).hexdigest(),
    )


def record(m: Migration, **changes: str) -> AppliedMigration:
    fields: dict[str, Any] = {
        "version": m.version,
        "name": m.name,
        "checksum": m.checksum,
        "applied_at": datetime(2026, 10, 1, tzinfo=UTC),
    }
    return AppliedMigration(**(fields | changes))


class FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class FakeDb:
    """The runner's view of a database: a transaction, and ``schema_migrations``."""

    def __init__(self) -> None:
        self.has_table = False
        self.applied: list[tuple[str, str, str, datetime]] = []
        self.executed: list[str] = []
        self.locks = 0
        self.on_lock: Callable[[FakeDb], None] | None = None
        self.autocommit = True
        self.info = SimpleNamespace(transaction_status=psycopg.pq.TransactionStatus.IDLE)

    def __enter__(self) -> "FakeDb":
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        return None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        saved = (self.has_table, list(self.applied), list(self.executed))
        try:
            yield
        except BaseException:
            self.has_table, applied, executed = saved
            self.applied[:] = applied
            self.executed[:] = executed
            raise

    def execute(self, query: object, params: tuple[str, str, str] | None = None) -> FakeCursor:
        if query == runner._BOOTSTRAP:
            self.has_table = True
        elif query == runner._TABLE_EXISTS:
            return FakeCursor([(self.has_table,)])
        elif query == runner._APPLIED:
            return FakeCursor(sorted(self.applied))
        elif query == runner._APPLIED_VERSIONS:
            return FakeCursor([(row[0],) for row in self.applied])
        elif query == runner._LOCK:
            self.locks += 1
            if self.on_lock is not None:
                self.on_lock(self)
        elif query == runner._RECORD:
            assert params is not None
            self.applied.append((*params, datetime(2026, 10, 1, tzinfo=UTC)))
        else:
            assert isinstance(query, str)
            if "FAIL_NOW" in query:
                raise psycopg.errors.SyntaxError("syntax error at or near FAIL_NOW")
            if "CRASH_NOW" in query:
                raise RuntimeError("not a database error")
            self.executed.append(query)
        return FakeCursor([])


def as_connection(db: FakeDb) -> Connection:
    return cast(Connection, db)


class TestDiscovery:
    def test_the_shipped_migrations_are_numbered_from_0001_without_gaps(self) -> None:
        assert [m.version for m in SHIPPED] == [f"{n:04d}" for n in range(1, len(SHIPPED) + 1)]
        assert SHIPPED[0].identifier == "0001_initial_schema"

    def test_a_checksum_is_the_sha256_of_the_files_bytes(self) -> None:
        for m in SHIPPED:
            assert m.checksum == hashlib.sha256(m.sql.encode()).hexdigest()
        assert len({m.checksum for m in SHIPPED}) == len(SHIPPED)

    def test_discovery_is_deterministic(self) -> None:
        assert discover() == discover() == SHIPPED

    def test_the_order_is_the_number_not_the_directory_listing(self, tmp_path: Path) -> None:
        names = [f"{n:04d}_step_{n}.sql" for n in range(1, 8)]
        random.Random(7).shuffle(names)
        for name in names:
            (tmp_path / name).write_text("SELECT 1;\n", encoding="utf-8")

        assert [m.version for m in discover(tmp_path)] == [f"{n:04d}" for n in range(1, 8)]

    def test_other_files_and_folders_are_ignored(self, tmp_path: Path) -> None:
        (tmp_path / "0001_first.sql").write_text("SELECT 1;\n", encoding="utf-8")
        (tmp_path / "README.md").write_text("notes", encoding="utf-8")
        (tmp_path / "__pycache__").mkdir()
        (tmp_path / "0002_dir.sql").mkdir()

        assert [m.identifier for m in discover(tmp_path)] == ["0001_first"]

    def test_no_migrations_is_an_empty_list(self, tmp_path: Path) -> None:
        assert discover(tmp_path) == ()

    @pytest.mark.parametrize(
        "name", ["1_first.sql", "0001-first.sql", "0001_First.sql", "0001_.sql", "0001.sql"]
    )
    def test_a_misnamed_file_is_refused(self, tmp_path: Path, name: str) -> None:
        (tmp_path / name).write_text("SELECT 1;\n", encoding="utf-8")

        with pytest.raises(MigrationError, match=r"NNNN_short_name\.sql"):
            discover(tmp_path)

    def test_two_files_with_one_number_are_refused(self, tmp_path: Path) -> None:
        (tmp_path / "0001_first.sql").write_text("SELECT 1;\n", encoding="utf-8")
        (tmp_path / "0001_other.sql").write_text("SELECT 2;\n", encoding="utf-8")

        with pytest.raises(MigrationError, match="share number 0001"):
            discover(tmp_path)

    def test_a_gap_is_refused(self, tmp_path: Path) -> None:
        (tmp_path / "0001_first.sql").write_text("SELECT 1;\n", encoding="utf-8")
        (tmp_path / "0003_third.sql").write_text("SELECT 3;\n", encoding="utf-8")

        with pytest.raises(MigrationError, match="expected 0002, found 0003_third"):
            discover(tmp_path)

    def test_numbering_must_start_at_0001(self, tmp_path: Path) -> None:
        (tmp_path / "0002_second.sql").write_text("SELECT 2;\n", encoding="utf-8")

        with pytest.raises(MigrationError, match="expected 0001, found 0002_second"):
            discover(tmp_path)

    def test_an_empty_file_is_refused(self, tmp_path: Path) -> None:
        (tmp_path / "0001_first.sql").write_text(" \n\n", encoding="utf-8")

        with pytest.raises(MigrationError, match="is empty"):
            discover(tmp_path)

    def test_a_file_that_is_not_utf8_is_refused(self, tmp_path: Path) -> None:
        (tmp_path / "0001_first.sql").write_bytes(b"SELECT '\xff';")

        with pytest.raises(MigrationError, match="not valid UTF-8"):
            discover(tmp_path)


class TestTheShippedSqlKeepsToTheRules:
    """Cheap static guards on what the runner executes as written."""

    @pytest.fixture(params=SHIPPED, ids=lambda m: m.identifier)
    def sql(self, request: pytest.FixtureRequest) -> str:
        return cast(str, request.param.sql)

    def code(self, sql: str) -> str:
        return "\n".join(line.split("--")[0] for line in sql.splitlines())

    def test_every_created_object_names_its_schema(self, sql: str) -> None:
        code = self.code(sql)
        for statement in re.findall(r"CREATE (?:UNIQUE )?TABLE\s+(\S+)", code):
            assert statement.startswith("dailydigest."), statement
        for statement in re.findall(r"CREATE (?:UNIQUE )?INDEX\s+(\S+)", code):
            assert statement.startswith("dailydigest.") or "." not in statement, statement
        for target in re.findall(r"\bON\s+(dailydigest\.\w+|\w+)\s*\(", code):
            assert target.startswith("dailydigest."), target

    def test_it_can_run_inside_a_transaction(self, sql: str) -> None:
        code = self.code(sql).upper()
        assert "CONCURRENTLY" not in code
        assert not re.search(r"\b(BEGIN|COMMIT|ROLLBACK)\b\s*;", code)

    def test_it_never_grants_broadly(self, sql: str) -> None:
        code = self.code(sql).upper()
        assert "ALL PRIVILEGES" not in code
        assert not re.search(r"\bPUBLIC\b", code)
        assert "DEFAULT PRIVILEGES" not in code
        assert "WITH GRANT OPTION" not in code
        for grantee in re.findall(r"\bTO\s+(\w+)\s*;", code):
            assert grantee == "DAILYDIGEST_APP"

    def test_it_never_drops_or_deletes(self, sql: str) -> None:
        code = self.code(sql).upper()
        assert not re.search(r"\b(DROP|TRUNCATE|DELETE)\b", code)

    def test_it_has_unix_line_endings_so_its_checksum_is_the_same_on_every_checkout(
        self, sql: str
    ) -> None:
        assert "\r" not in sql


class TestMigration0001IsFrozenAndMigration0002IsAdditive:
    FIRST_CHECKSUM = "e1cc3ba5432dc9f6cf624c8d939fe4ab77da8e0b596cea313c8d96f7e24c9d10"
    """The sha256 of ``0001_initial_schema.sql`` as committed. An applied migration is
    immutable: this changes only if someone edits it, which must never happen."""

    def statements(self, sql: str) -> list[str]:
        code = "\n".join(line.split("--")[0] for line in sql.splitlines())
        return [s.strip() for s in re.split(r";\s*(?:\n|$)", code) if s.strip()]

    def test_the_first_migration_is_byte_for_byte_what_was_applied(self) -> None:
        assert SHIPPED[0].identifier == "0001_initial_schema"
        assert SHIPPED[0].checksum == self.FIRST_CHECKSUM

    def test_telemetry_is_the_second_migration(self) -> None:
        assert SHIPPED[1].identifier == "0002_provider_call_telemetry"

    def test_it_only_adds_the_provider_calls_table_its_indexes_comments_and_one_grant(self) -> None:
        kinds = [" ".join(s.split()[:3]).upper() for s in self.statements(SHIPPED[1].sql)]
        assert kinds[0] == "CREATE TABLE DAILYDIGEST.PROVIDER_CALLS"
        assert {k for k in kinds[1:]} <= {
            "CREATE INDEX PROVIDER_CALLS_RUN_IDX",
            "CREATE INDEX PROVIDER_CALLS_STARTED_IDX",
            "COMMENT ON TABLE",
            "COMMENT ON COLUMN",
            "GRANT SELECT, INSERT",
        }
        assert kinds.count("GRANT SELECT, INSERT") == 1

    def test_it_touches_no_existing_object_and_has_no_foreign_key(self) -> None:
        # Comments are prose about the table, so only the DDL statements are examined.
        ddl = "\n".join(
            s for s in self.statements(SHIPPED[1].sql) if not s.upper().startswith("COMMENT")
        ).upper()
        assert "ALTER " not in ddl and "REFERENCES" not in ddl and "INSERT INTO" not in ddl
        assert "FOREIGN KEY" not in ddl
        grant = next(s for s in self.statements(SHIPPED[1].sql) if s.upper().startswith("GRANT"))
        assert grant.split() == [
            "GRANT",
            "SELECT,",
            "INSERT",
            "ON",
            "dailydigest.provider_calls",
            "TO",
            "dailydigest_app",
        ]


def test_git_keeps_sql_files_on_unix_line_endings(repo_root: Path) -> None:
    # The checksum is over the file's raw bytes; a Windows checkout must not change them.
    attributes = (repo_root / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "*.sql text eol=lf" in attributes


class TestTheBootstrapIsFrozen:
    """``schema_migrations`` is created by the runner, outside the numbered migrations,
    with ``IF NOT EXISTS``. Editing the text would not change a database that already
    has the table, so a change here is never a casual edit."""

    PINNED_SHA256 = "61f99dc682d1179527133328e19aa7ff2c1d04d238ce13498b48f3cf27d06607"

    def test_the_text_is_pinned(self) -> None:
        assert hashlib.sha256(runner._BOOTSTRAP.encode()).hexdigest() == self.PINNED_SHA256, (
            "the bootstrap SQL changed: it is frozen (see its docstring in runner.py). If "
            "the change is deliberate, it needs a plan for databases that already have "
            "the table, and this pin updated with it"
        )

    def test_it_only_creates_what_the_runner_reads_and_writes(self) -> None:
        code = runner._BOOTSTRAP.upper()
        assert code.count("CREATE ") == 2  # the schema and the table, nothing else
        assert "IF NOT EXISTS" in code
        assert not re.search(r"\b(DROP|TRUNCATE|DELETE|GRANT)\b", code)
        for column in ("version", "name", "checksum", "applied_at"):
            assert column in runner._BOOTSTRAP


class TestCheck:
    def test_with_nothing_applied_everything_is_pending(self) -> None:
        ms = (migration(1), migration(2))
        assert check((), ms) == ms

    def test_what_is_applied_is_not_pending(self) -> None:
        ms = (migration(1), migration(2), migration(3))
        assert check((record(ms[0]), record(ms[1])), ms) == (ms[2],)
        assert check(tuple(record(m) for m in ms), ms) == ()

    def test_an_applied_migration_this_code_does_not_have_is_refused(self) -> None:
        ms = (migration(1),)
        ahead = record(migration(2, "later"))

        with pytest.raises(MigrationError, match="ahead of the code"):
            check((record(ms[0]), ahead), ms)

    def test_a_changed_file_is_refused(self) -> None:
        original = migration(1)
        edited = Migration(original.version, original.name, "SELECT 2;", "0" * 64)

        with pytest.raises(MigrationError, match="changed after it was applied"):
            check((record(original),), (edited,))

    def test_a_renamed_file_is_refused(self) -> None:
        original = migration(1, "first")

        with pytest.raises(MigrationError, match="now named 'renamed'"):
            check((record(original),), (migration(1, "renamed"),))

    def test_a_migration_older_than_an_applied_one_is_refused(self) -> None:
        ms = (migration(1), migration(2), migration(3))

        with pytest.raises(MigrationError, match="0001_step is older than migration 0003"):
            check((record(ms[1]), record(ms[2])), ms)


class TestMigrate:
    def test_a_fresh_database_gets_every_migration_in_order_and_records_each(self) -> None:
        db, ms = FakeDb(), (migration(1), migration(2), migration(3))

        applied = migrate(as_connection(db), ms)

        assert applied == ms
        assert db.executed == [m.sql for m in ms]
        recorded = [(v, n, c) for v, n, c, _ in db.applied]
        assert recorded == [(m.version, m.name, m.checksum) for m in ms]
        assert db.has_table and db.locks == 3

    def test_an_up_to_date_database_is_a_no_op(self) -> None:
        db, ms = FakeDb(), (migration(1), migration(2))
        migrate(as_connection(db), ms)
        before = (list(db.applied), list(db.executed), db.locks)

        assert migrate(as_connection(db), ms) == ()

        assert (db.applied, db.executed, db.locks) == before

    def test_only_what_is_pending_is_applied(self) -> None:
        db, ms = FakeDb(), (migration(1), migration(2))
        migrate(as_connection(db), ms[:1])

        assert migrate(as_connection(db), ms) == (ms[1],)
        assert db.executed == [ms[0].sql, ms[1].sql]

    def test_the_packaged_migrations_are_the_default(self) -> None:
        db = FakeDb()

        assert migrate(as_connection(db)) == SHIPPED
        assert [row[0] for row in db.applied] == [m.version for m in SHIPPED]

    def test_a_failed_migration_is_rolled_back_and_not_recorded(self) -> None:
        db = FakeDb()
        good, bad = migration(1), migration(2, "broken", "CREATE TABLE dailydigest.x (); FAIL_NOW;")
        later = migration(3)

        with pytest.raises(MigrationError, match="0002_broken failed and was rolled back"):
            migrate(as_connection(db), (good, bad, later))

        assert [row[0] for row in db.applied] == ["0001"]  # earlier ones stay applied
        assert db.executed == [good.sql]  # nothing of the failed one, and nothing after it

    def test_a_failed_migration_can_be_retried_once_fixed(self) -> None:
        db = FakeDb()
        good, bad = migration(1), migration(2, "broken", "FAIL_NOW;")
        with pytest.raises(MigrationError):
            migrate(as_connection(db), (good, bad))

        fixed = migration(2, "broken")
        assert migrate(as_connection(db), (good, fixed)) == (fixed,)
        assert [row[0] for row in db.applied] == ["0001", "0002"]

    def test_an_error_that_is_not_the_databases_is_not_hidden_and_still_rolls_back(self) -> None:
        db = FakeDb()
        crash = migration(1, "crash", "CRASH_NOW;")

        with pytest.raises(RuntimeError, match="not a database error"):
            migrate(as_connection(db), (crash,))

        assert db.applied == []

    def test_a_migration_applied_by_another_runner_while_waiting_is_skipped(self) -> None:
        db, ms = FakeDb(), (migration(1), migration(2))

        def other_runner_wins(state: FakeDb) -> None:
            if not state.applied:
                state.applied.append((ms[0].version, ms[0].name, ms[0].checksum, datetime.now(UTC)))

        db.on_lock = other_runner_wins

        assert migrate(as_connection(db), ms) == (ms[1],)
        assert db.executed == [ms[1].sql]  # the first was never run twice
        assert [row[0] for row in db.applied] == ["0001", "0002"]

    def test_inconsistent_migrations_are_refused_before_anything_runs(self) -> None:
        db, ms = FakeDb(), (migration(1), migration(2))
        migrate(as_connection(db), ms)
        edited = (Migration("0001", "step", "SELECT 99;", "f" * 64), ms[1])

        with pytest.raises(MigrationError, match="changed after it was applied"):
            migrate(as_connection(db), edited)

        assert db.executed == [m.sql for m in ms]


class TestTheConnectionIsOneTheRunnerCanOwn:
    @pytest.fixture
    def borrowed(self) -> FakeDb:
        db = FakeDb()
        db.autocommit = False
        return db

    def test_migrate_refuses_a_connection_that_is_not_autocommit_before_doing_anything(
        self, borrowed: FakeDb
    ) -> None:
        with pytest.raises(MigrationError, match="needs an autocommit connection"):
            migrate(as_connection(borrowed), (migration(1),))

        assert not borrowed.has_table and borrowed.executed == [] and borrowed.locks == 0

    def test_status_refuses_it_too(self, borrowed: FakeDb) -> None:
        with pytest.raises(MigrationError, match="needs an autocommit connection"):
            status(as_connection(borrowed), (migration(1),))

    @pytest.mark.parametrize(
        "state", [psycopg.pq.TransactionStatus.INTRANS, psycopg.pq.TransactionStatus.INERROR]
    )
    def test_a_transaction_the_caller_has_open_is_refused_and_left_alone(
        self, state: psycopg.pq.TransactionStatus
    ) -> None:
        db = FakeDb()
        db.info.transaction_status = state

        with pytest.raises(MigrationError, match="inside a transaction"):
            migrate(as_connection(db), (migration(1),))
        with pytest.raises(MigrationError, match="inside a transaction"):
            status(as_connection(db), (migration(1),))

        assert not db.has_table and db.executed == [] and db.applied == []

    def test_an_idle_autocommit_connection_is_accepted(self) -> None:
        db = FakeDb()

        assert migrate(as_connection(db), (migration(1),)) == (migration(1),)


class TestStatus:
    def test_a_database_no_migration_has_touched_is_entirely_pending_and_stays_untouched(
        self,
    ) -> None:
        db, ms = FakeDb(), (migration(1), migration(2))

        state = status(as_connection(db), ms)

        assert state.applied == () and state.pending == ms and not state.up_to_date
        assert not db.has_table  # status reads; it creates nothing

    def test_it_reports_applied_and_pending(self) -> None:
        db, ms = FakeDb(), (migration(1), migration(2))
        migrate(as_connection(db), ms[:1])

        state = status(as_connection(db), ms)

        assert [a.version for a in state.applied] == ["0001"]
        assert state.applied[0].checksum == ms[0].checksum
        assert state.pending == (ms[1],)

    def test_an_up_to_date_database_says_so(self) -> None:
        db = FakeDb()
        migrate(as_connection(db))

        assert status(as_connection(db)).up_to_date

    def test_it_refuses_a_database_that_does_not_match_the_code(self) -> None:
        db, ms = FakeDb(), (migration(1), migration(2))
        migrate(as_connection(db), ms)

        with pytest.raises(MigrationError, match="ahead of the code"):
            status(as_connection(db), ms[:1])
