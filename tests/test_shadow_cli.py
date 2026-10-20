"""The ``python -m daily_digest.shadow`` command (Milestone 9A), network-free."""

import inspect
import json
import shutil
from collections.abc import Callable
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from types import TracebackType
from typing import Any, ClassVar

import httpx
import psycopg
import pytest
from pydantic import SecretStr

from daily_digest.config import Settings
from daily_digest.config.schema import PricingConfig
from daily_digest.providers.brave import BraveSearchProvider
from daily_digest.providers.errors import ProviderAuthError
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.shadow import __main__ as cli
from daily_digest.shadow.equivalence import InputComparison, Mismatch
from daily_digest.shadow.gitstate import (
    MARKER_FILENAME,
    LocalStateStore,
    PersistenceOutcomeUncertainError,
    RuntimeBusyError,
    StatePersistenceError,
)
from daily_digest.shadow.import_postgres import (
    ImportBusyError,
    ImportRefusedError,
    ImportReport,
)
from daily_digest.shadow.importer import SourceStateError
from daily_digest.shadow.orchestrator import RunResult, _uncertain_message
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.records import EXIT_CODES, Outcome, load_records
from daily_digest.telemetry.client import TelemetryClient
from tests.factories_shadow import World, capture_packets, git
from tests.factories_telemetry import STANDARD_PRICING, RecordingSink
from tests.test_shadow_orchestrator import msc_service, world_with

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _in_repo_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(REPO)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "brave-secret-value-1")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret-value-2")


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


def _init_local(tmp_path: Path) -> Path:
    state = tmp_path / "shadow"
    assert cli.main(["init", "--state-dir", str(state), "--local-only"]) == 0
    return state


class TestInit:
    def test_local_init_writes_the_layout(self, tmp_path: Path) -> None:
        state = _init_local(tmp_path)
        assert (state / MARKER_FILENAME).exists()
        assert (state / "state" / "story_ledger.jsonl").exists()
        assert ".staging/" in (state / ".gitignore").read_text("utf-8")

    def test_git_init_pushes_the_branch_once(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        remote = tmp_path / "remote.git"
        git("init", "--bare", "--quiet", str(remote))
        state = tmp_path / "shadow-state"
        git("init", "--quiet", "-b", "shadow-state", str(state))
        git("remote", "add", "origin", str(remote), cwd=state)

        assert cli.main(["init", "--state-dir", str(state)]) == 0
        assert "initialised" in capsys.readouterr().out
        assert git("ls-remote", str(remote), "shadow-state")
        assert cli.main(["init", "--state-dir", str(state)]) == 7


class TestDaily:
    def test_a_local_daily_run_completes_and_reruns_as_a_no_op(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        state = _init_local(tmp_path)
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        monkeypatch.setattr(cli, "live_providers", lambda _s, _r: world.providers)
        summary = tmp_path / "summary.md"
        outputs = tmp_path / "outputs"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
        monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))

        assert cli.main(["daily", "--state-dir", str(state), "--local-only"]) == 0
        assert cli.main(["daily", "--state-dir", str(state), "--local-only"]) == 0

        out = capsys.readouterr().out
        assert "**COMPLETED**" in out
        assert "**ALREADY_COMPLETED**" in out
        assert "- record: `shadow_runs/" in out
        assert "domains_run" in summary.read_text("utf-8")
        assert "outcome=ALREADY_COMPLETED" in outputs.read_text("utf-8")
        assert [r.status for r in load_records(state).values()] == ["COMPLETED"]

        assert cli.main(["status", "--state-dir", str(state), "--local-only"]) == 0
        assert "COMPLETED" in capsys.readouterr().out

    def test_missing_secrets_fail_the_preflight_without_printing_values(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        state = _init_local(tmp_path)
        monkeypatch.setattr(cli, "Settings", lambda: Settings(_env_file=None))
        monkeypatch.delenv("BRAVE_SEARCH_API_KEY")
        monkeypatch.delenv("OPENAI_API_KEY")

        assert cli.main(["daily", "--state-dir", str(state), "--local-only"]) == 2
        assert cli.main(["weekly", "--state-dir", str(state), "--local-only"]) == 2
        out = capsys.readouterr().out
        assert "BRAVE_SEARCH_API_KEY is not set" in out
        assert "OPENAI_API_KEY is not set" in out
        assert "secret-value" not in out

    def test_a_broken_config_directory_is_a_config_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "nowhere"))
        assert cli.main(["daily", "--state-dir", str(tmp_path), "--local-only"]) == 2

    def test_an_uninitialised_state_directory_is_refused(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        world = World(registries=registries)
        monkeypatch.setattr(cli, "live_providers", lambda _s, _r: world.providers)
        assert cli.main(["daily", "--state-dir", str(tmp_path), "--local-only"]) == 7
        assert cli.main(["daily", "--state-dir", str(tmp_path)]) == 7


class TestWeeklyAndResolve:
    def test_an_empty_past_week_completes_without_a_writer(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = _init_local(tmp_path)
        world = World(registries=registries)
        monkeypatch.setattr(cli, "live_providers", lambda _s, _r: world.providers)
        args = ["weekly", "--state-dir", str(state), "--local-only", "--week-ending", "2026-09-20"]

        assert cli.main(args) == 8  # WAITING_ON_DAILY: none of its seven days has run
        for day in range(14, 21):
            resolve = ["resolve", "--state-dir", str(state), "--local-only", "--abandon"]
            run_id = f"shadow-daily-2026-09-{day}-asia-dubai"
            assert cli.main([*resolve, "--run", run_id, "--reason", "before M9B"]) == 0
        assert cli.main(args) == 0
        assert world.writer_calls == 0
        assert cli.main(args) == 0  # already completed
        assert cli.main(["status", "--state-dir", str(state), "--local-only"]) == 0

    def test_allow_distinct_needs_a_blocked_run(self, tmp_path: Path) -> None:
        state = _init_local(tmp_path)
        args = ["allow-distinct", "--state-dir", str(state), "--local-only", "--run", "x"]
        extra = ["--fingerprint", "cfp_" + "0" * 32, "--reviewer", "me", "--reason", "r"]
        assert cli.main([*args, *extra]) == 2

    def test_resolve_needs_a_blocked_run(self, tmp_path: Path) -> None:
        state = _init_local(tmp_path)
        args = ["resolve", "--state-dir", str(state), "--local-only", "--run", "x"]
        assert cli.main([*args, "--abandon", "--reason", "reviewed"]) == 2


class TestPreflightAndProviders:
    def test_preflight_reports_each_gap(
        self, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("BRAVE_SEARCH_API_KEY")
        settings = Settings(_env_file=None, openai_api_key=SecretStr(""))
        bad_app = registries.app.model_copy(
            update={
                "collection": registries.app.collection.model_copy(
                    update={"search_provider": "exa"}
                ),
                "paths": registries.app.paths.model_copy(update={"prompts_dir": Path("nowhere")}),
            }
        )
        stages = dict(registries.models.stages)
        stages.pop("weekly_writer")
        stages["daily_writer"] = stages["daily_writer"].model_copy(update={"provider": "anthropic"})
        bad = Registries(
            **{
                **registries.__dict__,
                "app": bad_app,
                "models": registries.models.model_copy(update={"stages": stages}),
            }
        )

        problems = cli.preflight("daily", settings, bad)

        text = "\n".join(problems)
        assert "BRAVE_SEARCH_API_KEY" in text and "OPENAI_API_KEY" in text
        assert "production default, brave" in text
        assert "no 'weekly_writer' stage" in text
        assert "not served by openai" in text
        assert "is missing" in text
        assert (
            cli.preflight(
                "weekly", Settings(_env_file=None, openai_api_key=SecretStr("k")), registries
            )
            == []
        )

    def test_live_providers_are_the_configured_ones(self, registries: Registries) -> None:
        settings = Settings(
            _env_file=None, brave_search_api_key=SecretStr("b"), openai_api_key=SecretStr("o")
        )
        providers = cli.live_providers(settings, registries)()
        assert isinstance(providers.search, BraveSearchProvider)
        for model in (
            providers.extraction,
            providers.verification,
            providers.daily_writer,
            providers.weekly_writer,
        ):
            assert isinstance(model, OpenAIProvider)
        # Sol reasons at high effort: every Sol stage gets the writers' 300 s, and verification,
        # which ships on Flex, gets Flex's longer allowance.
        for sol in (providers.daily_writer, providers.weekly_writer):
            assert sol._client.timeout.read == cli.SOL_TIMEOUT_SECONDS  # type: ignore[union-attr]
        verification_timeout = providers.verification._client.timeout.read  # type: ignore[union-attr]
        assert verification_timeout == cli.FLEX_SOL_TIMEOUT_SECONDS
        assert providers.extraction._client.timeout.read == 30.0  # type: ignore[union-attr]

    def test_without_a_telemetry_sink_the_providers_are_exactly_todays(
        self, registries: Registries
    ) -> None:
        settings = Settings(
            _env_file=None, brave_search_api_key=SecretStr("b"), openai_api_key=SecretStr("o")
        )
        providers = cli.live_providers(settings, registries)()
        for provider in vars(providers).values():
            assert type(provider._client) is httpx.Client  # no telemetry client anywhere

    def test_with_a_sink_each_provider_reports_its_requests_with_the_same_timeouts(
        self, registries: Registries
    ) -> None:
        settings = Settings(
            _env_file=None, brave_search_api_key=SecretStr("b"), openai_api_key=SecretStr("o")
        )
        plain = cli.live_providers(settings, registries)()
        with ExitStack() as stack:
            watched = cli.live_providers(
                settings, registries, RecordingSink(), STANDARD_PRICING, stack=stack
            )()
            clients = [getattr(watched, name)._client for name in vars(watched)]
            assert all(isinstance(c, TelemetryClient) and not c.is_closed for c in clients)

        for name in (
            "search",
            "extraction",
            "adjudication",
            "verification",
            "daily_writer",
            "weekly_writer",
        ):
            before, after = getattr(plain, name), getattr(watched, name)
            assert type(before) is type(after)
            assert isinstance(after._client, TelemetryClient)
            assert after._client.timeout == before._client.timeout, name
            assert after._max_attempts == before._max_attempts, name
            if name != "search":
                assert (after._model, after._reasoning_effort) == (
                    before._model,
                    before._reasoning_effort,
                )
        assert watched.verification._client.timeout.read == cli.FLEX_SOL_TIMEOUT_SECONDS  # type: ignore[union-attr]
        assert watched.search._client.timeout.read == (  # type: ignore[union-attr]
            registries.app.collection.request_timeout_seconds
        )
        # The caller's stack owns the telemetry clients: closed when it unwinds, once each.
        assert all(c.is_closed for c in clients)

    def test_a_sink_without_prices_or_prices_without_a_sink_is_refused_up_front(
        self, registries: Registries
    ) -> None:
        settings = Settings(
            _env_file=None, brave_search_api_key=SecretStr("b"), openai_api_key=SecretStr("o")
        )
        with pytest.raises(ValueError, match="both a sink and a pricing configuration"):
            cli.live_providers(settings, registries, RecordingSink())
        with pytest.raises(ValueError, match="both a sink and a pricing configuration"):
            cli.live_providers(settings, registries, pricing=STANDARD_PRICING)
        with pytest.raises(ValueError, match="ExitStack"):
            cli.live_providers(settings, registries, RecordingSink(), STANDARD_PRICING)

    def test_the_stated_model_timeout_is_the_providers_own_default(self) -> None:
        default = inspect.signature(OpenAIProvider.__init__).parameters["timeout_seconds"].default
        assert default == cli.MODEL_TIMEOUT_SECONDS

    def test_the_summary_names_outcome_exit_code_and_counts(self) -> None:
        text = cli.summary_markdown(
            RunResult(Outcome.WAITING_ON_BLOCKED, "shadow-daily-x", "waits", summary={"retries": 0})
        )
        assert "**WAITING_ON_BLOCKED** (exit 4)" in text
        assert "- retries: 0" in text
        assert json.dumps(0) in text


# ---------------------------------------------------------------------------
# Choosing the runtime (ADR-0031): the CLI wiring, without a server
# ---------------------------------------------------------------------------

DSN = "postgresql://runtime_role:s3cret-pw@db.invalid:5432/runtime_db"
ENV = cli.RUNTIME_DSN_ENV


class StandIn(LocalStateStore):
    """A directory store behind ``PostgresRuntimeStore``'s constructor and context manager, so
    the CLI's PostgreSQL wiring runs end to end here. The real store is tested against a
    server in ``test_postgres_cli.py``."""

    created: ClassVar[list["StandIn"]] = []
    busy = False
    uncertain = False
    unreadable = False

    def __init__(self, dsn: str, root: Path) -> None:
        super().__init__(root)
        self.dsn, self.entered, self.closed, self.verified = dsn, 0, 0, 0
        StandIn.created.append(self)

    def __enter__(self) -> "StandIn":
        self.entered += 1
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.closed += 1
        EVENTS.append("store")

    def verify(self) -> str | None:
        self.verified += 1
        if StandIn.busy:
            raise RuntimeBusyError("another state-changing command holds the runtime lock")
        return super().verify()

    def persist(self, message: str, *, base: str | None, outcome: Any = None) -> str | None:
        if StandIn.uncertain:
            raise PersistenceOutcomeUncertainError("the connection failed while committing")
        return super().persist(message, base=base, outcome=outcome)

    def records(self) -> dict[str, Any]:
        if StandIn.unreadable:
            raise StatePersistenceError("the runtime database is unreachable")
        return super().records()


EVENTS: list[str] = []


class WatchedSink(RecordingSink):
    """A recording sink with the context-manager protocol, standing in for the real
    ``PostgresTelemetrySink`` (which never connects until a request is recorded)."""

    created: ClassVar[list["WatchedSink"]] = []

    def __init__(self, dsn: str) -> None:
        super().__init__()
        self.dsn = dsn
        WatchedSink.created.append(self)

    def __enter__(self) -> "WatchedSink":
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()
        EVENTS.append("sink")


class Built:
    """What the CLI handed ``live_providers`` for a PostgreSQL command."""

    def __init__(self) -> None:
        self.calls = 0
        self.telemetry: Any = None
        self.pricing: PricingConfig | None = None
        self.stack: ExitStack | None = None
        self.world: World | None = None


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch, registries: Registries) -> Built:
    """The CLI with its PostgreSQL pieces replaced by stand-ins, and a fake ``live_providers``
    that records what it was given and registers its 'clients' on the caller's stack."""
    StandIn.created, WatchedSink.created = [], []
    StandIn.busy = StandIn.uncertain = StandIn.unreadable = False
    EVENTS.clear()
    built = Built()
    world = built.world = World(registries=registries)
    capture_packets(monkeypatch, world)

    def fake(
        settings: Settings,
        regs: Registries,
        telemetry: Any = None,
        pricing: PricingConfig | None = None,
        *,
        stack: ExitStack | None = None,
    ) -> Callable[[], Any]:
        built.telemetry, built.pricing, built.stack = telemetry, pricing, stack

        def factory() -> Any:
            built.calls += 1
            if stack is not None:
                stack.callback(EVENTS.append, "clients")
            return world.providers()

        return factory

    monkeypatch.setattr(cli, "PostgresRuntimeStore", StandIn)
    monkeypatch.setattr(cli, "PostgresTelemetrySink", WatchedSink)
    monkeypatch.setattr(cli, "live_providers", fake)
    monkeypatch.setenv(ENV, DSN)
    return built


def postgres(command: str, state: Path, *extra: str) -> list[str]:
    return [command, "--state-dir", str(state), "--runtime", "postgres", *extra]


class TestRuntimeSelection:
    def test_the_default_is_git_and_never_touches_postgresql(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        def forbidden(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("the git runtime reached PostgreSQL")

        monkeypatch.setattr(cli, "PostgresRuntimeStore", forbidden)
        monkeypatch.setattr(cli, "PostgresTelemetrySink", forbidden)
        monkeypatch.setattr("psycopg.connect", forbidden)
        monkeypatch.setenv(ENV, DSN)  # even with a runtime DSN in the environment
        state = _init_local(tmp_path)
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        seen: list[tuple[Any, ...]] = []

        def live(*args: Any, **kwargs: Any) -> Callable[[], Any]:
            seen.append((args, kwargs))
            return world.providers

        monkeypatch.setattr(cli, "live_providers", live)

        assert cli.main(["daily", "--state-dir", str(state), "--local-only"]) == 0
        assert cli.main(["status", "--state-dir", str(state), "--local-only"]) == 0

        # Exactly today's call: two arguments, no sink, no prices, no stack.
        assert [len(args) for args, _ in seen] == [2] and seen[0][1] == {}
        assert "COMPLETED" in capsys.readouterr().out

    def test_the_git_runtime_needs_no_valid_pricing_file(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = tmp_path / "config"
        shutil.copytree(REPO / "config", config)
        (config / "pricing.yaml").write_text("prices: [not, a, price]\n", encoding="utf-8")
        monkeypatch.setenv("CONFIG_DIR", str(config))
        state = _init_local(tmp_path)
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        monkeypatch.setattr(cli, "live_providers", lambda _s, _r: world.providers)

        assert cli.main(["daily", "--state-dir", str(state), "--local-only"]) == 0

    def test_an_unknown_runtime_is_a_cli_error(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as stopped:
            cli.main(["status", "--state-dir", str(tmp_path), "--runtime", "oracle"])
        assert stopped.value.code == 2
        assert "invalid choice: 'oracle'" in capsys.readouterr().err

    def test_postgres_is_chosen_explicitly_and_builds_the_postgresql_store(
        self, tmp_path: Path, wired: Built, capsys: pytest.CaptureFixture[str]
    ) -> None:
        state = _init_local(tmp_path)

        assert cli.main(postgres("status", state)) == 0

        (store,) = StandIn.created
        assert (store.dsn, store.root) == (DSN, state)
        assert store.entered == 1 and store.closed == 1
        assert WatchedSink.created == [] and wired.calls == 0  # status builds no telemetry
        assert "s3cret-pw" not in capsys.readouterr().out

    def test_postgres_without_a_runtime_dsn_is_a_config_error_that_does_not_echo_anything(
        self,
        tmp_path: Path,
        wired: Built,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.delenv(ENV)

        assert cli.main(postgres("daily", tmp_path)) == 2

        out = capsys.readouterr().out
        assert ENV in out and "~/.pgpass" in out
        assert StandIn.created == [] and WatchedSink.created == []

    def test_postgres_cannot_be_combined_with_local_only_or_init(
        self, tmp_path: Path, wired: Built, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(postgres("daily", tmp_path, "--local-only")) == 2
        assert cli.main(postgres("init", tmp_path)) == 2
        out = capsys.readouterr().out
        assert "--local-only is for the git runtime" in out
        assert "python -m daily_digest.db migrate" in out
        assert StandIn.created == []

    def test_a_status_the_database_cannot_serve_is_a_persistence_failure(
        self, tmp_path: Path, wired: Built, capsys: pytest.CaptureFixture[str]
    ) -> None:
        StandIn.unreadable = True

        assert cli.main(postgres("status", _init_local(tmp_path))) == 7
        assert "unreachable" in capsys.readouterr().out
        assert StandIn.created[0].closed == 1


class TestAPostgresCommandsLifecycle:
    def test_daily_enables_telemetry_loads_pricing_and_closes_in_reverse_order(
        self, tmp_path: Path, wired: Built, capsys: pytest.CaptureFixture[str]
    ) -> None:
        state = _init_local(tmp_path)

        assert cli.main(postgres("daily", state)) == 0

        (store,), (sink,) = StandIn.created, WatchedSink.created
        assert sink.dsn == DSN and sink.closed
        assert wired.telemetry is sink
        assert isinstance(wired.pricing, PricingConfig) and wired.pricing.prices
        assert isinstance(wired.stack, ExitStack)
        assert wired.calls == 1
        # Provider clients first, then the telemetry sink, then the store (the lock).
        assert EVENTS == ["clients", "sink", "store"]
        assert store.entered == 1 and store.closed == 1
        assert "**COMPLETED**" in capsys.readouterr().out

    def test_a_completed_window_builds_no_providers_but_still_closes_everything(
        self, tmp_path: Path, wired: Built
    ) -> None:
        state = _init_local(tmp_path)
        assert cli.main(postgres("daily", state)) == 0
        EVENTS.clear()

        assert cli.main(postgres("daily", state)) == 0

        assert wired.calls == 1  # the first run's; the rerun built nothing
        assert EVENTS == ["sink", "store"]
        assert WatchedSink.created[-1].records == []

    def test_malformed_pricing_stops_a_telemetry_command_before_any_provider(
        self, tmp_path: Path, wired: Built, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:  # fmt: skip
        config = tmp_path / "config"
        shutil.copytree(REPO / "config", config)
        (config / "pricing.yaml").write_text("prices: [not, a, price]\n", encoding="utf-8")
        monkeypatch.setenv("CONFIG_DIR", str(config))

        assert cli.main(postgres("daily", _init_local(tmp_path))) == 2

        assert "pricing configuration" in capsys.readouterr().out
        assert wired.calls == 0 and WatchedSink.created == []
        assert StandIn.created[0].verified == 0 and StandIn.created[0].closed == 1

    def test_a_missing_secret_fails_the_preflight_before_anything_is_built(
        self, tmp_path: Path, wired: Built, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cli, "Settings", lambda: Settings(_env_file=None))
        monkeypatch.delenv("OPENAI_API_KEY")

        assert cli.main(postgres("daily", _init_local(tmp_path))) == 2
        assert wired.calls == 0 and WatchedSink.created == []

    def test_a_busy_runtime_is_reported_distinctly_and_builds_nothing(
        self, tmp_path: Path, wired: Built, capsys: pytest.CaptureFixture[str]
    ) -> None:
        StandIn.busy = True
        state = _init_local(tmp_path)

        assert cli.main(postgres("daily", state)) == 9 == EXIT_CODES[Outcome.RUNTIME_BUSY]
        assert cli.main(postgres("weekly", state, "--week-ending", "2026-09-20")) == 9
        resolve = postgres("resolve", state, "--abandon", "--reason", "r")
        assert cli.main([*resolve, "--run", "shadow-daily-2026-09-20-asia-dubai"]) == 9

        out = capsys.readouterr().out
        assert "**RUNTIME_BUSY** (exit 9)" in out and "runtime busy" in out
        assert "another DailyDigest command is running" in out
        assert wired.calls == 0 and not any(s.records for s in WatchedSink.created)
        assert all(store.closed == 1 for store in StandIn.created)
        assert load_records(state) == {}

    def test_status_does_not_need_the_runtime_lock(self, tmp_path: Path, wired: Built) -> None:
        StandIn.busy = True  # a held lock refuses verify(); status never calls it

        assert cli.main(postgres("status", _init_local(tmp_path))) == 0
        assert StandIn.created[0].verified == 0

    def test_a_persistence_outcome_the_client_cannot_know_is_reported_as_uncertain(
        self, tmp_path: Path, wired: Built, capsys: pytest.CaptureFixture[str]
    ) -> None:
        StandIn.uncertain = True

        assert cli.main(postgres("daily", _init_local(tmp_path))) == 7

        out = capsys.readouterr().out
        assert "Persistence outcome is UNCERTAIN" in out
        assert "completed run may already be durable" in out
        assert "Re-run the same command" in out
        assert "ALREADY_COMPLETED without provider spend" in out
        assert "could not be made durable" not in out  # not described as a definite failure
        assert EVENTS == ["clients", "sink", "store"]


class TestTheUncertainMessageFollowsWhatWasBeingCommitted:
    """What a rerun does depends on the outcome, so the advice is not one-size-fits-all."""

    def uncertain(self, outcome: Outcome) -> str:
        result = RunResult(outcome, "shadow-daily-2026-10-01-asia-dubai", "m")
        return _uncertain_message(result, PersistenceOutcomeUncertainError("connection lost"))

    def test_through_the_command_a_failed_attempt_and_a_control_change_get_their_own_advice(
        self,
        tmp_path: Path,
        wired: Built,
        registries: Registries,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        state = _init_local(tmp_path)
        StandIn.uncertain = True

        resolve = postgres("resolve", state, "--abandon", "--reason", "closed")
        assert cli.main([*resolve, "--run", "shadow-daily-2026-09-20-asia-dubai"]) == 7
        control = capsys.readouterr().out
        assert "control change may already be durable" in control
        assert "ALREADY_COMPLETED" not in control

        assert wired.world is not None
        wired.world.pages = world_with(registries, SHIPPING_MARITIME=[msc_service()]).pages
        wired.world.model_failures["extraction"] = ProviderAuthError("401")
        assert cli.main(postgres("daily", state)) == 7  # FAILED_PROVIDER, then an unknown commit
        attempt = capsys.readouterr().out
        assert "attempt may already be durable" in attempt
        assert "ALREADY_COMPLETED" not in attempt

    def test_a_completed_run_may_be_rerun_and_costs_nothing_if_it_committed(self) -> None:
        text = self.uncertain(Outcome.COMPLETED)
        assert "Persistence outcome is UNCERTAIN" in text
        assert "completed run may already be durable" in text
        assert "ALREADY_COMPLETED without provider spend" in text

    @pytest.mark.parametrize(
        "outcome",
        [Outcome.BLOCKED_COLLISION, Outcome.FAILED_PROVIDER, Outcome.FAILED_PIPELINE],
    )
    def test_a_failed_or_blocked_attempt_is_not_promised_a_free_rerun(
        self, outcome: Outcome
    ) -> None:
        text = self.uncertain(outcome)
        assert "attempt may already be durable" in text
        assert "Inspect status before rerunning" in text
        assert "provider and model work again" in text
        assert "ALREADY_COMPLETED" not in text and "without provider spend" not in text

    @pytest.mark.parametrize("outcome", [Outcome.DECISION_RECORDED, Outcome.ABANDONED])
    def test_a_control_change_says_to_inspect_status_not_to_expect_already_completed(
        self, outcome: Outcome
    ) -> None:
        text = self.uncertain(outcome)
        assert "control change may already be durable" in text
        assert "Inspect status before repeating the command" in text
        assert "ALREADY_COMPLETED" not in text and "spend" not in text


# ---------------------------------------------------------------------------
# import-state and verify-import: explicit, operator-driven, never part of a run
# ---------------------------------------------------------------------------


class TestImportCommands:
    @pytest.fixture
    def calls(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Path, dict[str, Any]]]:
        monkeypatch.setenv(ENV, DSN)
        seen: list[tuple[str, Path, dict[str, Any]]] = []

        def fake_import(
            dsn: str,
            root: Path,
            *,
            config: Any = None,
            allow_plain: bool = False,
            dry_run: bool = False,
        ) -> Any:
            assert dsn == DSN and config is not None
            seen.append(("import", root, {"allow_plain": allow_plain, "dry_run": dry_run}))
            return ImportReport(
                import_id=None if dry_run else 7,
                source="shadow-state@" + "a" * 40,
                fingerprint="f" * 64,
                counts={"runs": 3},
                version=3,
                ledger_version=2,
                dry_run=dry_run,
                commit="a" * 40,
                tree="b" * 40,
                inputs=InputComparison([], 3, (date(2026, 10, 4),), ()),
            )

        def fake_verify(
            dsn: str, root: Path, *, config: Any = None, allow_plain: bool = False
        ) -> list[Mismatch]:
            seen.append(("verify", root, {"allow_plain": allow_plain}))
            return []

        monkeypatch.setattr(cli, "import_state", fake_import)
        monkeypatch.setattr(cli, "verify_import", fake_verify)
        return seen

    def test_import_reads_a_named_source_and_prints_what_it_did(
        self,
        tmp_path: Path,
        calls: list[tuple[str, Path, dict[str, Any]]],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert cli.main(["import-state", "--source-dir", str(tmp_path)]) == 0

        out = capsys.readouterr().out
        assert calls == [("import", tmp_path, {"allow_plain": False, "dry_run": False})]
        assert "import-state: EXECUTE" in out
        assert f"source: {tmp_path.resolve()}" in out
        assert "target: runtime_role@db.invalid:5432/runtime_db" in out
        assert f"imported shadow-state@{'a' * 40} as import 7 (version 3, ledger_version 2)" in out
        assert f"commit {'a' * 40}, tree {'b' * 40}" in out and f"fingerprint: {'f' * 64}" in out
        assert "Daily input of 3 completed day(s) and the Weekly input of 1 week(s)" in out
        assert '"runs": 3' in out and "s3cret-pw" not in out

    def test_a_dry_run_says_it_would_import_and_that_nothing_was_committed(
        self,
        tmp_path: Path,
        calls: list[tuple[str, Path, dict[str, Any]]],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert cli.main(["import-state", "--source-dir", str(tmp_path), "--dry-run"]) == 0

        out = capsys.readouterr().out
        assert calls == [("import", tmp_path, {"allow_plain": False, "dry_run": True})]
        assert "DRY RUN (nothing will be committed)" in out
        assert "WOULD import" in out and "nothing was committed" in out
        assert "imported shadow-state" not in out and "as import" not in out
        assert "s3cret-pw" not in out

    def test_a_plain_directory_is_allowed_only_by_the_flag_and_the_flag_is_passed(
        self,
        tmp_path: Path,
        calls: list[tuple[str, Path, dict[str, Any]]],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert cli.main(["import-state", "--source-dir", str(tmp_path)]) == 0
        assert (
            cli.main(["import-state", "--source-dir", str(tmp_path), "--allow-plain-directory"])
            == 0
        )
        assert (
            cli.main(["verify-import", "--source-dir", str(tmp_path), "--allow-plain-directory"])
            == 0
        )

        assert [c[2].get("allow_plain") for c in calls] == [False, True, True]

    def test_an_import_without_a_git_checkout_prints_that(
        self,
        tmp_path: Path,
        calls: list[tuple[str, Path, dict[str, Any]]],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr(
            cli,
            "import_state",
            lambda *a, **k: ImportReport(
                import_id=1,
                source="directory:/x",
                fingerprint="f" * 64,
                counts={},
                version=0,
                ledger_version=0,
            ),
        )
        assert (
            cli.main(["import-state", "--source-dir", str(tmp_path), "--allow-plain-directory"])
            == 0
        )
        out = capsys.readouterr().out
        assert "not a Git checkout" in out and "compared the Daily" not in out

    def test_verify_changes_nothing_and_says_so(
        self,
        tmp_path: Path,
        calls: list[tuple[str, Path, dict[str, Any]]],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert cli.main(["verify-import", "--source-dir", str(tmp_path)]) == 0
        out = capsys.readouterr().out
        assert calls == [("verify", tmp_path, {"allow_plain": False})]
        assert "verify-import: read only" in out and "target: runtime_role@db.invalid" in out
        assert "holds exactly the source's logical state" in out

    def test_verify_lists_every_difference_and_fails(
        self,
        tmp_path: Path,
        calls: list[tuple[str, Path, dict[str, Any]]],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr(
            cli, "verify_import", lambda *a, **k: [Mismatch("stories", "evt_x differs (title)")]
        )
        assert cli.main(["verify-import", "--source-dir", str(tmp_path)]) == 7
        out = capsys.readouterr().out
        assert "1 difference(s)" in out and "stories: evt_x differs (title)" in out

    @pytest.mark.parametrize(
        ("error", "code", "text"),
        [
            (SourceStateError("a milestone has no verdict"), 2, "the source: a milestone has no"),
            (ImportRefusedError("the target is not empty"), 2, "the target is not empty"),
            (ImportBusyError("runtime busy: another command"), 9, "runtime busy"),
            (psycopg.OperationalError("connection refused"), 7, "run verify-import to see"),
        ],
        ids=["source", "target", "busy", "database"],
    )
    def test_each_failure_has_its_own_clear_exit(
        self,
        error: Exception,
        code: int,
        text: str,
        tmp_path: Path,
        calls: list[tuple[str, Path, dict[str, Any]]],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        def fail(*args: Any, **kwargs: Any) -> Any:
            raise error

        monkeypatch.setattr(cli, "import_state", fail)

        assert cli.main(["import-state", "--source-dir", str(tmp_path)]) == code
        out = capsys.readouterr().out
        assert text in out and "s3cret-pw" not in out

    def test_a_dry_run_that_loses_the_connection_does_not_suggest_it_might_have_landed(
        self,
        tmp_path: Path,
        calls: list[tuple[str, Path, dict[str, Any]]],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        def fail(*args: Any, **kwargs: Any) -> Any:
            raise psycopg.OperationalError("connection refused")

        monkeypatch.setattr(cli, "import_state", fail)

        assert cli.main(["import-state", "--source-dir", str(tmp_path), "--dry-run"]) == 7
        out = capsys.readouterr().out
        assert "OperationalError" in out and "verify-import" not in out

    def test_the_command_needs_the_runtime_dsn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv(ENV, raising=False)
        assert cli.main(["import-state", "--source-dir", str(tmp_path)]) == 2
        assert ENV in capsys.readouterr().out
