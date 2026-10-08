"""The connection helper and the migration command, without a database."""

import inspect
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from daily_digest.db import __main__ as cli
from daily_digest.db.connection import APPLICATION_NAME, CONNECT_TIMEOUT_SECONDS, connect
from daily_digest.db.runner import discover
from tests.test_db_runner import FakeDb

DSN = "postgresql://someone@db.example:5432/anything"


class TestConnect:
    def test_it_opens_an_autocommit_connection_to_the_dsn_it_is_given(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}
        sentinel = object()

        def fake_connect(*args: Any, **kwargs: Any) -> object:
            seen["args"], seen["kwargs"] = args, kwargs
            return sentinel

        monkeypatch.setattr(psycopg, "connect", fake_connect)

        assert connect(DSN) is sentinel
        assert seen["args"] == (DSN,)  # exactly the caller's string: nothing is added to it
        assert seen["kwargs"] == {
            "autocommit": True,
            "application_name": APPLICATION_NAME,
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
        }

    def test_a_caller_can_tighten_the_timeouts_and_set_session_options(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}
        monkeypatch.setattr(psycopg, "connect", lambda *a, **kw: seen.update(kw) or object())

        connect(DSN, connect_timeout=3, options="-c statement_timeout=2000")

        assert seen["connect_timeout"] == 3
        assert seen["options"] == "-c statement_timeout=2000"
        assert seen["autocommit"] is True  # tightening never changes the autocommit rule

    def test_the_session_can_be_named(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: dict[str, Any] = {}
        monkeypatch.setattr(psycopg, "connect", lambda *a, **kw: seen.update(kw) or object())

        connect(DSN, application_name="daily-digest-migrate")

        assert seen["application_name"] == "daily-digest-migrate"

    def test_a_caller_must_supply_the_connection(self) -> None:
        # No default host, database, role or password lives in this module.
        parameters = inspect.signature(connect).parameters

        assert parameters["dsn"].default is inspect.Parameter.empty
        # Session tuning only (name, timeouts): never a host, database, role or password.
        assert set(parameters) == {"dsn", "application_name", "connect_timeout", "options"}


@pytest.fixture
def fake_db(monkeypatch: pytest.MonkeyPatch) -> FakeDb:
    db = FakeDb()
    monkeypatch.setattr(cli, "connect", lambda dsn: db)
    monkeypatch.delenv(cli.DSN_ENV, raising=False)
    return db


class TestCommand:
    def test_without_a_dsn_it_refuses_and_says_how_to_give_one(
        self, fake_db: FakeDb, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["status"]) == 2

        assert cli.DSN_ENV in capsys.readouterr().err
        assert not fake_db.has_table

    def test_status_of_an_untouched_database_lists_everything_pending_and_changes_nothing(
        self, fake_db: FakeDb, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["status", "--dsn", DSN]) == 0

        out = capsys.readouterr().out
        assert "0001_initial_schema  PENDING" in out
        assert f"{len(discover())} pending" in out
        assert not fake_db.has_table

    def test_migrate_applies_everything_and_a_second_run_applies_nothing(
        self, fake_db: FakeDb, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["migrate", "--dsn", DSN]) == 0
        first = capsys.readouterr().out
        assert "applied 0001_initial_schema" in first
        assert first.rstrip().endswith("up to date")

        assert cli.main(["migrate", "--dsn", DSN]) == 0
        second = capsys.readouterr().out
        assert "applied 0001" not in second.replace("  applied", "")
        assert "up to date" in second
        assert len(fake_db.applied) == len(discover())

    def test_the_dsn_comes_from_the_environment_when_not_given(
        self, fake_db: FakeDb, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        used: list[str] = []

        def recording_connect(dsn: str) -> FakeDb:
            used.append(dsn)
            return fake_db

        monkeypatch.setattr(cli, "connect", recording_connect)
        monkeypatch.setenv(cli.DSN_ENV, "from-env")

        assert cli.main(["status"]) == 0
        assert cli.main(["status", "--dsn", "from-flag"]) == 0

        assert used == ["from-env", "from-flag"]

    def test_a_failed_connection_is_reported_without_the_dsn(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def refuse(dsn: str) -> FakeDb:
            raise psycopg.OperationalError("connection refused")

        monkeypatch.setattr(cli, "connect", refuse)

        assert cli.main(["migrate", "--dsn", "postgresql://user:hunter2@db.example/x"]) == 1

        captured = capsys.readouterr()
        assert "connection refused" in captured.err
        assert "hunter2" not in captured.out + captured.err

    def test_inconsistent_migrations_are_reported_and_fail(
        self, fake_db: FakeDb, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake_db.has_table = True
        fake_db.applied.append(("0099", "from_the_future", "0" * 64, datetime.now(UTC)))

        assert cli.main(["status", "--dsn", DSN]) == 1

        assert "ahead of the code" in capsys.readouterr().err
