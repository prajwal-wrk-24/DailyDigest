"""The PostgreSQL tests' safety rails, proven without a database.

If these fail, the destructive tests must not be trusted to leave other databases alone.
"""

from contextlib import AbstractContextManager, nullcontext
from typing import Any, cast

import pytest

from daily_digest.db.connection import Connection
from tests.postgres_support import (
    APP_ROLE,
    TEST_DATABASE,
    UnsafeTestDatabase,
    app_dsn,
    assert_connected_to_test_database,
    assert_test_dsn,
    clear_runtime_data,
    reset_schema,
)


class FakeConnection:
    def __init__(self, database: str | None) -> None:
        self.database = database
        self.statements: list[str] = []

    def execute(self, query: object) -> "FakeConnection":
        self.statements.append(str(query))
        return self

    def transaction(self) -> AbstractContextManager[None]:
        return nullcontext()

    def fetchone(self) -> tuple[Any, ...] | None:
        return None if self.database is None else (self.database,)


def connection(database: str | None) -> FakeConnection:
    return FakeConnection(database)


class TestTheDsnAllowlist:
    @pytest.mark.parametrize(
        "dsn",
        [
            f"postgresql://dailydigest_migrate@127.0.0.1:5432/{TEST_DATABASE}",
            f"postgresql://u:p@h/{TEST_DATABASE}?sslmode=prefer",
            f"host=h port=5432 dbname={TEST_DATABASE} user=u",
        ],
    )
    def test_the_test_database_is_accepted(self, dsn: str) -> None:
        assert assert_test_dsn(dsn)["dbname"] == TEST_DATABASE

    @pytest.mark.parametrize(
        "dsn",
        [
            "postgresql://dailydigest_migrate@127.0.0.1:5432/dailydigest_dev",
            "postgresql://dailydigest_migrate@127.0.0.1:5432/dailydigest_shadow",
            "postgresql://dailydigest_migrate@127.0.0.1:5432/dailydigest_production",
            "postgresql://dailydigest_migrate@127.0.0.1:5432/postgres",
            "postgresql://dailydigest_migrate@127.0.0.1:5432/dailydigest_test2",
            "postgresql://dailydigest_migrate@127.0.0.1:5432/Dailydigest_test",
            "host=h dbname=dailydigest_dev",
        ],
    )
    def test_any_other_database_is_refused(self, dsn: str) -> None:
        with pytest.raises(UnsafeTestDatabase, match="refusing"):
            assert_test_dsn(dsn)

    @pytest.mark.parametrize("dsn", ["", "postgresql://u@h:5432/", "host=h user=u"])
    def test_a_dsn_that_names_no_database_is_refused(self, dsn: str) -> None:
        with pytest.raises(UnsafeTestDatabase, match="None"):
            assert_test_dsn(dsn)


class TestTheLiveConnectionIsCheckedToo:
    def test_the_test_database_passes(self) -> None:
        assert_connected_to_test_database(cast(Connection, connection(TEST_DATABASE)))

    @pytest.mark.parametrize("database", ["dailydigest_dev", "postgres", None])
    def test_another_database_is_refused_whatever_the_dsn_said(self, database: str | None) -> None:
        with pytest.raises(UnsafeTestDatabase, match="not 'dailydigest_test'"):
            assert_connected_to_test_database(cast(Connection, connection(database)))

    def test_the_reset_drops_the_schema_on_the_test_database_only(self) -> None:
        test_db = connection(TEST_DATABASE)
        reset_schema(cast(Connection, test_db))
        assert any(
            "DROP SCHEMA IF EXISTS" in s and "dailydigest" in s for s in test_db.statements[1:]
        )

        for database in ("dailydigest_dev", "dailydigest_shadow", "dailydigest_production"):
            other = connection(database)
            with pytest.raises(UnsafeTestDatabase):
                reset_schema(cast(Connection, other))
            assert not any("DROP" in s for s in other.statements)


class TestEmptyingTheRuntimeTables:
    def test_the_test_database_has_its_runtime_data_cleared_and_its_version_row_restored(
        self,
    ) -> None:
        test_db = connection(TEST_DATABASE)

        clear_runtime_data(cast(Connection, test_db))

        truncate, seed = test_db.statements[1:]
        assert "TRUNCATE" in truncate and "RESTART IDENTITY" in truncate
        assert "Identifier('dailydigest', 'stories')" in truncate
        assert "schema_migrations" not in truncate
        assert "runtime_state" in seed and "VALUES (1, 0, 0)" in seed

    @pytest.mark.parametrize(
        "database", ["dailydigest_dev", "dailydigest_shadow", "dailydigest_production"]
    )
    def test_no_other_database_is_ever_truncated(self, database: str) -> None:
        other = connection(database)

        with pytest.raises(UnsafeTestDatabase):
            clear_runtime_data(cast(Connection, other))

        assert not any("TRUNCATE" in s for s in other.statements)


class TestTheRuntimeRoleDsn:
    def test_it_is_the_same_database_as_the_runtime_role_without_a_password(self) -> None:
        dsn = app_dsn(f"postgresql://dailydigest_migrate:secret@127.0.0.1:5432/{TEST_DATABASE}")

        assert f"dbname={TEST_DATABASE}" in dsn and f"user={APP_ROLE}" in dsn
        assert "secret" not in dsn and "password" not in dsn
        assert "host=127.0.0.1" in dsn and "port=5432" in dsn

    def test_it_cannot_be_made_for_another_database(self) -> None:
        with pytest.raises(UnsafeTestDatabase):
            app_dsn("postgresql://dailydigest_migrate@127.0.0.1:5432/dailydigest_dev")
