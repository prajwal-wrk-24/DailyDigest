"""The PostgreSQL runtime and provider telemetry, through the real command (ADR-0031, ADR-0032).

Every test drives ``python -m daily_digest.shadow`` (``cli.main``) with ``--runtime postgres``
and ``DAILYDIGEST_RUNTIME_DATABASE_URL`` naming the test database as the runtime role. What
the command builds is the real thing: ``PostgresRuntimeStore``, ``PostgresTelemetrySink``,
the pricing configuration and the stack that closes them. Only ``live_providers`` is replaced,
by a function with the same signature that sends each scripted provider call over a
``TelemetryClient`` built from the sink and prices the command handed it (the real
``live_providers`` is tested in ``test_shadow_cli.py``), so no network is touched.

Tests that need a server are marked ``postgres`` and run only against ``dailydigest_test``.
"""

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg
import pytest

from daily_digest.config import Settings
from daily_digest.config.schema import PricingConfig
from daily_digest.db import discover
from daily_digest.db.connection import Connection, connect
from daily_digest.db.telemetry import TELEMETRY_APPLICATION_NAME, PostgresTelemetrySink
from daily_digest.providers.errors import ProviderAuthError
from daily_digest.shadow import __main__ as cli
from daily_digest.shadow.gitstate import StatePersistenceError
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.postgres import APPLICATION_NAME, PostgresRuntimeStore
from daily_digest.shadow.records import daily_run_id
from daily_digest.telemetry.client import TelemetryClient
from tests.factories_import import Source, commit_state, days_with_updates
from tests.factories_shadow import Clock, World, capture_packets, dubai
from tests.factories_telemetry import SpentCalls, route_scripted_through, telemetry_client
from tests.postgres_rows import scalar
from tests.postgres_support import app_dsn
from tests.test_collision_decisions import _blocked
from tests.test_postgres_runtime_store import (
    ctx,
    held_locks,
    make_pairs_waivable,
    short_week,
    three_stories,
)
from tests.test_shadow_orchestrator import DAY1, settle_week

pytestmark = pytest.mark.postgres

REPO = Path(__file__).resolve().parent.parent
RUN_ID = daily_run_id(DAY1, timezone="Asia/Dubai")
DAILY_DATE = ["--date", DAY1.isoformat()]
WEEK_ENDING = ["--week-ending", "2026-10-04"]
OLD_DAY = "shadow-daily-2026-09-20-asia-dubai"
RUNTIME_APP = APPLICATION_NAME
TELEMETRY_APP = TELEMETRY_APPLICATION_NAME


# ---------------------------------------------------------------------------
# The command, wired as in production except for the providers
# ---------------------------------------------------------------------------


@dataclass
class Wiring:
    """What the command built, so a test can look at it afterwards."""

    world: World
    registries: Registries
    stores: list[PostgresRuntimeStore] = field(default_factory=list)
    sinks: list[PostgresTelemetrySink] = field(default_factory=list)
    clients: list[TelemetryClient] = field(default_factory=list)
    spent: list[SpentCalls] = field(default_factory=list)
    factory_calls: int = 0
    arguments: list[tuple[Any, PricingConfig | None]] = field(default_factory=list)
    during: Callable[[], None] | None = None
    """Called as each scripted request is answered, i.e. while a command is running."""

    @property
    def requests(self) -> int:
        return sum(len(s.openai_requests) + len(s.brave_requests) for s in self.spent)

    def use(self, world: World, monkeypatch: pytest.MonkeyPatch) -> World:
        self.world = world
        capture_packets(monkeypatch, world)
        return world


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture(autouse=True)
def database(clean_database: Connection) -> Connection:
    """Every test starts with empty runtime tables."""
    return clean_database


@pytest.fixture
def artifacts(tmp_path: Path) -> Path:
    return tmp_path / "artifacts"


@pytest.fixture
def canonical(tmp_path: Path) -> Path:
    """A scratch canonical ledger, for the direct runs that settle a week before the CLI's."""
    path = tmp_path / "canonical" / "state" / "story_ledger.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture
def wiring(
    monkeypatch: pytest.MonkeyPatch, registries: Registries, test_dsn: str, database: Connection
) -> Iterator[Wiring]:
    monkeypatch.chdir(REPO)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "brave-secret-value-1")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret-value-2")
    monkeypatch.setenv(cli.RUNTIME_DSN_ENV, app_dsn(test_dsn))
    wired = Wiring(world=World(registries=registries), registries=registries)

    class RecordedStore(PostgresRuntimeStore):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            wired.stores.append(self)

    class RecordedSink(PostgresTelemetrySink):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            wired.sinks.append(self)

    def live_providers(
        settings: Settings,
        regs: Registries,
        telemetry: Any = None,
        pricing: PricingConfig | None = None,
        *,
        stack: Any = None,
    ) -> Callable[[], Any]:
        # What the command handed over: a sink, the prices, and the stack that closes clients.
        assert telemetry is not None and pricing is not None and stack is not None
        wired.arguments.append((telemetry, pricing))

        def build() -> Any:
            wired.factory_calls += 1
            spent = SpentCalls(telemetry, during=lambda: wired.during and wired.during())
            brave = stack.enter_context(
                telemetry_client(telemetry, spent.brave, brave=True, config=pricing)
            )
            openai = stack.enter_context(telemetry_client(telemetry, spent.openai, config=pricing))
            wired.clients += [brave, openai]
            wired.spent.append(spent)
            route_scripted_through(monkeypatch, brave, openai)
            return wired.world.providers()

        return build

    monkeypatch.setattr(cli, "PostgresRuntimeStore", RecordedStore)
    monkeypatch.setattr(cli, "PostgresTelemetrySink", RecordedSink)
    monkeypatch.setattr(cli, "live_providers", live_providers)
    yield wired


def command(name: str, artifacts: Path, *extra: str) -> list[str]:
    return [name, "--state-dir", str(artifacts), "--runtime", "postgres", *extra]


def daily(artifacts: Path) -> list[str]:
    return command("daily", artifacts, *DAILY_DATE)


def weekly(artifacts: Path) -> list[str]:
    return command("weekly", artifacts, *WEEK_ENDING)


# ---------------------------------------------------------------------------
# Looking at the database
# ---------------------------------------------------------------------------


def count(db: Connection, table: str, where: str = "true") -> int:
    return int(scalar(db, f"SELECT count(*) FROM dailydigest.{table} WHERE {where}"))


def versions(db: Connection) -> tuple[int, int]:
    row = db.execute("SELECT version, ledger_version FROM dailydigest.runtime_state").fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def last_run(db: Connection) -> str | None:
    value = scalar(db, "SELECT last_run_id FROM dailydigest.runtime_state")
    return None if value is None else str(value)


def sessions(db: Connection, application: str) -> list[int]:
    rows = db.execute(
        "SELECT pid FROM pg_stat_activity WHERE application_name = %s "
        "AND datname = current_database()",
        (application,),
    ).fetchall()
    return [int(r[0]) for r in rows]


def advisory_lock_holders(db: Connection) -> list[int]:
    rows = db.execute("SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted").fetchall()
    return [int(r[0]) for r in rows]


def wait_until(condition: Callable[[], bool], seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def assert_everything_released(wired: Wiring, db: Connection) -> None:
    """After a command: every resource it opened is closed and no session or lock is left."""
    assert wired.stores
    for store in wired.stores:
        assert store._conn is None and not store.locked
    for sink in wired.sinks:
        assert sink._closed and sink._conn is None
    assert all(client.is_closed for client in wired.clients)
    assert wait_until(lambda: not sessions(db, RUNTIME_APP) and not sessions(db, TELEMETRY_APP))
    assert advisory_lock_holders(db) == []


def completed_daily(
    wired: Wiring, artifacts: Path, monkeypatch: pytest.MonkeyPatch, registries: Registries
) -> None:
    wired.use(three_stories(registries), monkeypatch)
    assert cli.main(daily(artifacts)) == 0


# ---------------------------------------------------------------------------
# Daily and Weekly
# ---------------------------------------------------------------------------


class TestADailyThroughTheCommand:
    def test_the_whole_outcome_is_stored_telemetry_rides_its_own_session_and_all_is_closed(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        wiring.use(three_stories(registries), monkeypatch)
        seen: dict[str, Any] = {}

        def inspect_sessions() -> None:
            if "runtime" in seen or not sessions(database, TELEMETRY_APP):
                return
            (lock_pid,) = advisory_lock_holders(database)
            seen["lock"] = lock_pid
            seen["runtime"] = sessions(database, RUNTIME_APP)
            seen["telemetry"] = sessions(database, TELEMETRY_APP)
            seen["database"] = scalar(
                database, "SELECT datname FROM pg_stat_activity WHERE pid = %s", (lock_pid,)
            )

        wiring.during = inspect_sessions

        assert cli.main(daily(artifacts)) == 0

        out = capsys.readouterr().out
        assert "**COMPLETED**" in out and RUN_ID in out
        # The lock session is the runtime's own, on the test database; telemetry is another.
        assert seen["database"] == "dailydigest_test"
        assert seen["lock"] in seen["runtime"]
        assert seen["telemetry"] and seen["lock"] not in seen["telemetry"]
        # The command's runtime unit of work: one version, one attempt, the whole outcome.
        assert versions(database) == (1, 1) and last_run(database) == RUN_ID
        assert count(database, "runs") == 1 and count(database, "run_attempts") == 1
        assert count(database, "domain_runs") == 7 and count(database, "stories") == 3
        assert count(database, "verified_developments") >= 3
        assert count(database, "digests") == 1
        assert scalar(database, "SELECT status FROM dailydigest.runs") == "COMPLETED"
        # Telemetry: one row per scripted request, all labelled, none unscoped, one invocation.
        assert wiring.requests > 20 and count(database, "provider_calls") == wiring.requests
        assert count(database, "provider_calls", "stage = 'unscoped'") == 0
        assert count(database, "provider_calls", f"run_id <> '{RUN_ID}'") == 0
        assert (
            scalar(database, "SELECT count(DISTINCT invocation_id) FROM dailydigest.provider_calls")
            == 1
        )
        assert count(database, "provider_calls", "estimated_cost_usd IS NULL") == 0
        (sink,) = wiring.sinks
        assert wiring.factory_calls == 1 and wiring.arguments[0][0] is sink
        assert sink.dropped == 0 and not sink.disabled
        assert_everything_released(wiring, database)

    def test_a_provider_failure_keeps_its_spend_and_releases_everything(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = wiring.use(three_stories(registries), monkeypatch)
        world.model_failures["extraction"] = ProviderAuthError("401")

        assert cli.main(daily(artifacts)) == 5  # FAILED_PROVIDER

        assert scalar(database, "SELECT status FROM dailydigest.runs") == "FAILED"
        assert count(database, "stories") == 0 and count(database, "digests") == 0
        assert versions(database) == (1, 0)
        assert count(database, "provider_calls") == wiring.requests > 0
        assert_everything_released(wiring, database)

    def test_a_telemetry_session_killed_mid_run_cannot_fail_the_daily_or_lose_the_lock(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        test_dsn: str,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        wiring.use(three_stories(registries), monkeypatch)
        killed: list[int] = []
        lock_held: list[bool] = []

        def kill_telemetry_once() -> None:
            (store,) = wiring.stores
            if not killed and count(database, "provider_calls") >= 5:
                (pid,) = sessions(database, TELEMETRY_APP)
                with connect(app_dsn(test_dsn)) as killer:  # same role: allowed to signal it
                    killer.execute("SELECT pg_terminate_backend(%s)", (pid,))
                killed.append(pid)
            if killed and store._conn is not None:
                lock_held.append(bool(held_locks(database, store._conn.info.backend_pid)))

        wiring.during = kill_telemetry_once

        with caplog.at_level("WARNING"):
            assert cli.main(daily(artifacts)) == 0

        (sink,) = wiring.sinks
        assert killed and sink.disabled and sink.dropped > 0
        assert 5 <= count(database, "provider_calls") < wiring.requests  # only observability lost
        assert lock_held and set(lock_held) == {True}  # the runtime's lock session never moved
        assert scalar(database, "SELECT status FROM dailydigest.runs") == "COMPLETED"
        assert count(database, "stories") == 3 and count(database, "digests") == 1
        assert versions(database) == (1, 1)
        assert any("telemetry disabled" in r.getMessage() for r in caplog.records)
        assert_everything_released(wiring, database)

    def test_a_state_persistence_failure_is_reported_and_releases_everything(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        wiring.use(three_stories(registries), monkeypatch)

        def refuse(self: PostgresRuntimeStore, *args: Any, **kwargs: Any) -> str:
            raise StatePersistenceError("the database refused the write")

        monkeypatch.setattr(PostgresRuntimeStore, "persist", refuse)

        assert cli.main(daily(artifacts)) == 7

        assert "could not be made durable" in capsys.readouterr().out
        assert count(database, "runs") == 0 and versions(database) == (0, 0)
        assert count(database, "provider_calls") == wiring.requests > 0  # the spend stands
        assert_everything_released(wiring, database)


class TestAWeeklyThroughTheCommand:
    def test_the_weekly_is_stored_with_writer_telemetry_and_leaves_the_stories_alone(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        test_dsn: str,
        tmp_path: Path,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clock = Clock(dubai(DAY1))
        world, pages = short_week(registries, clock)
        wiring.use(world, monkeypatch)
        with PostgresRuntimeStore(app_dsn(test_dsn), tmp_path / "week") as week:
            settle_week(ctx(registries, week, clock, canonical), world, clock, pages=pages)
        before = versions(database)
        stories = count(database, "stories")
        assert before == (7, 3) and stories == 2 and count(database, "provider_calls") == 0
        world.pages = {}
        writers = world.writer_calls

        assert cli.main(weekly(artifacts)) == 0

        weekly_id = scalar(database, "SELECT run_id FROM dailydigest.runs WHERE kind = 'weekly'")
        assert versions(database) == (before[0] + 1, before[1])  # the ledger version did not move
        assert (
            count(database, "stories") == stories
            and count(database, "run_attempts", f"run_id = '{weekly_id}'") == 1
        )
        assert count(database, "domain_runs", f"run_id = '{weekly_id}'") == 0
        assert database.execute(
            "SELECT digest_type, status FROM dailydigest.digests WHERE run_id = %s", (weekly_id,)
        ).fetchall() == [("WEEKLY", "PUBLISHED")]
        # Only the writer ran, and its call is a weekly, domain-less, labelled row.
        assert world.writer_calls == writers + 1
        rows = database.execute(
            "SELECT stage, run_kind, domain, run_id, attempt_number FROM dailydigest.provider_calls"
        ).fetchall()
        assert rows == [("weekly_writer", "weekly", None, weekly_id, 1)] * len(rows) and rows
        assert count(database, "provider_calls", "stage = 'unscoped'") == 0
        assert wiring.factory_calls == 1
        assert_everything_released(wiring, database)

    def test_a_completed_weekly_builds_no_providers_and_opens_no_telemetry_session(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        test_dsn: str,
        tmp_path: Path,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clock = Clock(dubai(DAY1))
        world, pages = short_week(registries, clock)
        wiring.use(world, monkeypatch)
        with PostgresRuntimeStore(app_dsn(test_dsn), tmp_path / "week") as week:
            settle_week(ctx(registries, week, clock, canonical), world, clock, pages=pages)
        world.pages = {}
        assert cli.main(weekly(artifacts)) == 0
        calls, rows, state = (
            wiring.factory_calls,
            count(database, "provider_calls"),
            versions(database),
        )
        assert wait_until(lambda: not sessions(database, TELEMETRY_APP))

        assert cli.main(weekly(artifacts)) == 0

        assert wiring.factory_calls == calls
        assert count(database, "provider_calls") == rows and versions(database) == state
        assert wiring.sinks[-1]._conn is None
        assert sessions(database, TELEMETRY_APP) == []
        assert_everything_released(wiring, database)


# ---------------------------------------------------------------------------
# A completed window, a busy runtime, an unmigrated database
# ---------------------------------------------------------------------------


class TestAlreadyCompleted:
    def test_the_same_window_again_builds_nothing_opens_nothing_and_writes_nothing(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        completed_daily(wiring, artifacts, monkeypatch, registries)
        assert wait_until(lambda: not sessions(database, TELEMETRY_APP))
        state = (
            versions(database),
            count(database, "run_attempts"),
            count(database, "provider_calls"),
        )
        requests, built = wiring.requests, wiring.factory_calls
        capsys.readouterr()

        assert cli.main(daily(artifacts)) == 0

        assert "**ALREADY_COMPLETED**" in capsys.readouterr().out
        assert wiring.factory_calls == built == 1  # no provider factory ran
        assert wiring.requests == requests  # no provider call
        sink = wiring.sinks[-1]
        assert sink._conn is None and sink.dropped == 0 and not sink.disabled
        assert sessions(database, TELEMETRY_APP) == []  # no telemetry session was opened
        assert (
            versions(database),
            count(database, "run_attempts"),
            count(database, "provider_calls"),
        ) == state
        assert_everything_released(wiring, database)


class TestABusyRuntime:
    def test_a_command_running_makes_a_second_one_busy_while_status_still_reads(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        wiring.use(three_stories(registries), monkeypatch)
        during: dict[str, int] = {}

        def while_the_first_is_running() -> None:
            if during:
                return
            during["status"] = cli.main(command("status", artifacts))
            during["resolve"] = cli.main(
                command("resolve", artifacts, "--run", OLD_DAY, "--abandon", "--reason", "r")
            )
            during["second"] = cli.main(daily(artifacts))
            during["built"] = wiring.factory_calls

        wiring.during = while_the_first_is_running

        assert cli.main(daily(artifacts)) == 0

        assert during["status"] == 0  # a read: it waits for no lock
        assert during["resolve"] == 9 and during["second"] == 9  # RUNTIME_BUSY
        assert during["built"] == 1  # the second command built no provider
        out = capsys.readouterr().out
        assert "**RUNTIME_BUSY** (exit 9)" in out and "runtime busy" in out
        assert "another DailyDigest command is running" in out
        # Nothing the busy commands tried to do reached the database.
        assert versions(database) == (1, 1) and count(database, "run_attempts") == 1
        assert count(database, "runs") == 1
        assert [s._conn for s in wiring.sinks[1:]] == [None] * (len(wiring.sinks) - 1)
        assert_everything_released(wiring, database)

    def test_a_held_lock_refuses_before_any_provider_or_telemetry_and_status_reads_on(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        test_dsn: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        completed_daily(wiring, artifacts, monkeypatch, registries)
        state = (versions(database), count(database, "provider_calls"), wiring.requests)
        built = wiring.factory_calls
        capsys.readouterr()

        with PostgresRuntimeStore(app_dsn(test_dsn), tmp_path / "holder") as holder:
            holder.verify()
            assert cli.main(daily(artifacts)) == 9
            assert cli.main(weekly(artifacts)) == 9
            assert cli.main(command("status", artifacts)) == 0
            out = capsys.readouterr().out
            assert out.count("RUNTIME_BUSY") >= 2
            assert RUN_ID in out and "COMPLETED" in out  # status read the committed state
            assert (versions(database), count(database, "provider_calls")) == state[:2]
            assert wiring.factory_calls == built and wiring.requests == state[2]
            assert all(s._conn is None for s in wiring.sinks[1:])

        # The lock is free again: the same window is simply a no-op.
        assert cli.main(daily(artifacts)) == 0
        assert "ALREADY_COMPLETED" in capsys.readouterr().out
        assert_everything_released(wiring, database)


class TestAnUnmigratedDatabase:
    def test_a_database_missing_a_migration_is_refused_before_any_provider_or_telemetry(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        wiring.use(three_stories(registries), monkeypatch)
        latest = discover()[-1]
        row = database.execute(
            "SELECT version, name, checksum FROM dailydigest.schema_migrations WHERE version = %s",
            (latest.version,),
        ).fetchone()
        assert row is not None
        database.execute(
            "DELETE FROM dailydigest.schema_migrations WHERE version = %s", (latest.version,)
        )
        try:
            assert cli.main(daily(artifacts)) == 7
            assert cli.main(command("status", artifacts)) == 7
        finally:  # leave the shared test database as it was found
            database.execute(
                "INSERT INTO dailydigest.schema_migrations (version, name, checksum) "
                "VALUES (%s, %s, %s)",
                row,
            )

        out = capsys.readouterr().out
        assert "migration(s) behind" in out and "python -m daily_digest.db migrate" in out
        assert wiring.factory_calls == 0 and wiring.requests == 0
        assert all(s._conn is None for s in wiring.sinks)
        assert versions(database) == (0, 0) and count(database, "runs") == 0
        assert_everything_released(wiring, database)


# ---------------------------------------------------------------------------
# An outcome the client cannot know
# ---------------------------------------------------------------------------


class TestACommitTheClientNeverHeardAbout:
    def test_the_first_command_says_uncertain_and_the_second_finds_it_completed(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        wiring.use(three_stories(registries), monkeypatch)
        armed: list[bool] = []
        real_apply, real_exit = PostgresRuntimeStore._apply, psycopg.Transaction.__exit__

        def apply_then_arm(self: PostgresRuntimeStore, *args: Any, **kwargs: Any) -> None:
            real_apply(self, *args, **kwargs)
            armed.append(True)

        def commit_then_lose_the_answer(self: Any, *args: Any) -> Any:
            committed = real_exit(self, *args)  # the transaction really commits
            if armed and args[0] is None:
                armed.clear()
                raise psycopg.OperationalError("server closed the connection unexpectedly")
            return committed

        with monkeypatch.context() as patched:
            patched.setattr(PostgresRuntimeStore, "_apply", apply_then_arm)
            patched.setattr(psycopg.Transaction, "__exit__", commit_then_lose_the_answer)
            first_code = cli.main(daily(artifacts))
        first = capsys.readouterr().out

        assert first_code == 7
        assert "Persistence outcome is UNCERTAIN" in first
        assert (
            "completed run may already be durable" in first and "Re-run the same command" in first
        )
        assert "ALREADY_COMPLETED without provider spend" in first
        assert "could not be made durable" not in first  # not described as a known failure
        # ...yet everything is durable.
        assert scalar(database, "SELECT status FROM dailydigest.runs") == "COMPLETED"
        assert versions(database) == (1, 1) and count(database, "run_attempts") == 1
        spend = (wiring.requests, count(database, "provider_calls"))
        assert_everything_released(wiring, database)

        assert cli.main(daily(artifacts)) == 0

        assert "**ALREADY_COMPLETED**" in capsys.readouterr().out
        assert wiring.factory_calls == 1  # no provider construction on the rerun
        assert (wiring.requests, count(database, "provider_calls")) == spend
        assert versions(database) == (1, 1) and count(database, "run_attempts") == 1
        assert_everything_released(wiring, database)


# ---------------------------------------------------------------------------
# Control commands
# ---------------------------------------------------------------------------


def _blocked_pair(db: Connection) -> str:
    row = db.execute(
        "SELECT collisions->0->>'fingerprint' FROM dailydigest.domain_runs "
        "WHERE jsonb_array_length(collisions) > 0"
    ).fetchone()
    assert row is not None
    return str(row[0])


class TestControlCommands:
    def test_abandon_persists_control_state_with_no_provider_and_no_telemetry(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        completed_daily(wiring, artifacts, monkeypatch, registries)
        assert wait_until(lambda: not sessions(database, TELEMETRY_APP))
        version, last = versions(database), last_run(database)
        built, rows = wiring.factory_calls, count(database, "provider_calls")

        resolve = command("resolve", artifacts, "--run", OLD_DAY, "--abandon", "--reason", "closed")
        assert cli.main(resolve) == 0

        assert versions(database) == (version[0] + 1, version[1])
        assert last_run(database) == last == RUN_ID  # no attempt was added
        assert (
            scalar(database, "SELECT status FROM dailydigest.runs WHERE run_id = %s", (OLD_DAY,))
            == "ABANDONED"
        )
        assert wiring.factory_calls == built and count(database, "provider_calls") == rows
        assert wiring.sinks[-1]._conn is None and sessions(database, TELEMETRY_APP) == []
        assert_everything_released(wiring, database)

    def test_a_release_identity_pair_cannot_be_allowed_and_nothing_is_written(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        wiring.use(_blocked(registries), monkeypatch)
        assert cli.main(daily(artifacts)) == 3  # BLOCKED_COLLISION
        fingerprint = _blocked_pair(database)
        assert wait_until(lambda: not sessions(database, TELEMETRY_APP))
        state, built = versions(database), wiring.factory_calls
        capsys.readouterr()

        decide = command(
            "allow-distinct",
            artifacts,
            *("--run", RUN_ID, "--fingerprint", fingerprint),
            *("--reviewer", "operator", "--reason", "reviewed"),
        )
        assert cli.main(decide) == 2

        out = capsys.readouterr().out
        assert "hard release-identity collision" in out and "resolve --run" in out
        assert count(database, "collision_decisions") == 0 and versions(database) == state
        assert wiring.factory_calls == built and wiring.sinks[-1]._conn is None
        assert scalar(database, "SELECT status FROM dailydigest.runs") == "BLOCKED"
        assert_everything_released(wiring, database)

    def test_a_waivable_pair_is_recorded_with_no_provider_and_no_telemetry(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        wiring.use(_blocked(registries), monkeypatch)
        assert cli.main(daily(artifacts)) == 3
        fingerprint = _blocked_pair(database)
        # A pair an earlier policy could refuse that is not a release collision (the shadow
        # policy no longer produces one): rewrite how the run recorded its reasons.
        make_pairs_waivable(database)
        assert wait_until(lambda: not sessions(database, TELEMETRY_APP))
        version, built = versions(database), wiring.factory_calls
        capsys.readouterr()

        decide = command(
            "allow-distinct",
            artifacts,
            *("--run", RUN_ID, "--fingerprint", fingerprint),
            *("--reviewer", "operator", "--reason", "two distinct developments"),
        )
        assert cli.main(decide) == 0

        assert "DECISION_RECORDED" in capsys.readouterr().out
        assert database.execute(
            "SELECT fingerprint, run_id, reviewer FROM dailydigest.collision_decisions"
        ).fetchall() == [(fingerprint, RUN_ID, "operator")]
        assert versions(database) == (version[0] + 1, version[1])
        assert scalar(database, "SELECT status FROM dailydigest.runs") == "BLOCKED"
        assert wiring.factory_calls == built and wiring.sinks[-1]._conn is None
        assert sessions(database, TELEMETRY_APP) == []
        assert_everything_released(wiring, database)


# ---------------------------------------------------------------------------
# What the command does not do
# ---------------------------------------------------------------------------


class TestWhatItDoesNotDo:
    def test_the_runtime_database_is_named_only_by_its_own_variable(
        self,
        wiring: Wiring,
        artifacts: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        test_dsn: str,
    ) -> None:
        # The migration role's and the tests' variables are not the runtime's.
        monkeypatch.delenv(cli.RUNTIME_DSN_ENV)
        monkeypatch.setenv("DAILYDIGEST_DATABASE_URL", test_dsn)
        monkeypatch.setenv("DAILYDIGEST_TEST_DATABASE_URL", test_dsn)

        assert cli.main(daily(artifacts)) == 2

        assert cli.RUNTIME_DSN_ENV in capsys.readouterr().out
        assert wiring.stores == [] and wiring.sinks == []

    def test_no_service_tier_is_ever_requested_and_prices_are_looked_up_by_the_reported_tier(
        self,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        wiring.use(three_stories(registries), monkeypatch)
        assert cli.main(daily(artifacts)) == 0

        sent = [r for s in wiring.spent for r in s.openai_requests]
        assert sent and all(b"service_tier" not in r.content for r in sent)
        # The first live run must read what the provider reports before this is revisited.
        assert (
            count(database, "provider_calls", "provider = 'openai' AND service_tier IS NULL") == 0
        )


# ---------------------------------------------------------------------------
# import-state and verify-import, through the command
# ---------------------------------------------------------------------------


class TestImportingThroughTheCommand:
    @pytest.fixture
    def source(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        wiring: Wiring,
    ) -> Source:
        source = days_with_updates(tmp_path, registries, monkeypatch)
        commit_state(source.root)  # a prepared snapshot is a clean checkout of one commit
        return source

    def test_import_then_verify_then_the_imported_days_are_settled(
        self,
        source: Source,
        wiring: Wiring,
        database: Connection,
        artifacts: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert cli.main(["import-state", "--source-dir", str(source.root)]) == 0
        out = capsys.readouterr().out
        assert "imported shadow-state@" in out and "version 3, ledger_version 2" in out
        assert "target: dailydigest_app@" in out and "/dailydigest_test" in out
        assert "compared the Daily input of 3 completed day(s)" in out
        assert versions(database) == (3, 2) and last_run(database) == (
            "shadow-daily-2026-10-03-asia-dubai"
        )

        assert cli.main(["verify-import", "--source-dir", str(source.root)]) == 0
        assert "holds exactly the source's logical state" in capsys.readouterr().out

        # the imported database is an ordinary runtime: status reads it, a settled day is a no-op
        assert cli.main(command("status", artifacts)) == 0
        listing = capsys.readouterr().out
        assert listing.count(" COMPLETED  attempts=1") == 3
        assert cli.main(daily(artifacts)) == 0  # 2026-10-01: already completed
        assert "ALREADY_COMPLETED" in capsys.readouterr().out
        assert wiring.factory_calls == 0 and wiring.requests == 0
        assert versions(database) == (3, 2)
        assert count(database, "provider_calls") == 0
        assert_everything_released(wiring, database)

    def test_a_second_import_is_refused_and_a_held_lock_is_busy(
        self,
        source: Source,
        wiring: Wiring,
        database: Connection,
        test_dsn: str,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert cli.main(["import-state", "--source-dir", str(source.root)]) == 0
        state = (versions(database), count(database, "runs"))
        capsys.readouterr()

        assert cli.main(["import-state", "--source-dir", str(source.root)]) == 2
        assert "the target is not empty" in capsys.readouterr().out

        with PostgresRuntimeStore(app_dsn(test_dsn), tmp_path / "holder") as holder:
            holder.verify()
            assert cli.main(["import-state", "--source-dir", str(source.root)]) == 9
            assert "runtime busy" in capsys.readouterr().out
        assert (versions(database), count(database, "runs")) == state

    def test_a_tampered_database_fails_verification_with_what_differs(
        self,
        source: Source,
        wiring: Wiring,
        database: Connection,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert cli.main(["import-state", "--source-dir", str(source.root)]) == 0
        database.execute(
            "UPDATE dailydigest.stories SET canonical_title = 'tampered' "
            "WHERE event_id = (SELECT min(event_id) FROM dailydigest.stories)"
        )
        capsys.readouterr()

        assert cli.main(["verify-import", "--source-dir", str(source.root)]) == 7

        out = capsys.readouterr().out
        assert "stories:" in out and "canonical_title" in out

    def test_a_source_that_is_not_shadow_state_is_refused_and_nothing_is_written(
        self,
        wiring: Wiring,
        database: Connection,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        args = ["import-state", "--source-dir", str(tmp_path), "--allow-plain-directory"]
        assert cli.main(args) == 2

        assert "is not shadow state" in capsys.readouterr().out
        assert count(database, "runs") == 0 and versions(database) == (0, 0)

    def test_a_dry_run_reports_what_it_would_import_and_changes_nothing(
        self,
        source: Source,
        wiring: Wiring,
        database: Connection,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert cli.main(["import-state", "--source-dir", str(source.root), "--dry-run"]) == 0

        out = capsys.readouterr().out
        assert "DRY RUN (nothing will be committed)" in out and "WOULD import" in out
        assert "as import" not in out
        assert count(database, "runs") == 0 and count(database, "stories") == 0
        assert count(database, "imports") == 0 and versions(database) == (0, 0)
        assert wiring.sinks == [] and wiring.factory_calls == 0

        # and the real import then does what the dry run said
        assert cli.main(["import-state", "--source-dir", str(source.root)]) == 0
        assert count(database, "runs") == 3 and versions(database) == (3, 2)

    def test_a_plain_directory_is_refused_unless_it_is_allowed_deliberately(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        wiring: Wiring,
        database: Connection,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        plain = days_with_updates(tmp_path, registries, monkeypatch)

        assert cli.main(["import-state", "--source-dir", str(plain.root)]) == 2
        assert "--allow-plain-directory" in capsys.readouterr().out
        assert count(database, "runs") == 0

        args = ["import-state", "--source-dir", str(plain.root), "--allow-plain-directory"]
        assert cli.main(args) == 0
        assert "imported directory:" in capsys.readouterr().out
        assert count(database, "runs") == 3

    def test_a_dirty_checkout_is_refused_and_nothing_is_written(
        self,
        source: Source,
        wiring: Wiring,
        database: Connection,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (source.root / "runs" / "stray.json").write_text("{}", encoding="utf-8")

        assert cli.main(["import-state", "--source-dir", str(source.root), "--dry-run"]) == 2

        assert "uncommitted changes" in capsys.readouterr().out
        assert count(database, "runs") == 0

    def test_an_import_opens_no_telemetry_and_builds_no_provider(
        self, source: Source, wiring: Wiring, database: Connection
    ) -> None:
        assert cli.main(["import-state", "--source-dir", str(source.root)]) == 0

        assert wiring.sinks == [] and wiring.stores == [] and wiring.factory_calls == 0
        assert wait_until(lambda: not sessions(database, "daily-digest-import"))
        assert advisory_lock_holders(database) == []
