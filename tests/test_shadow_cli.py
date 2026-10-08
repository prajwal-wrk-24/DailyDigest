"""The ``python -m daily_digest.shadow`` command (Milestone 9A), network-free."""

import inspect
import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from daily_digest.config import Settings
from daily_digest.providers.brave import BraveSearchProvider
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.shadow import __main__ as cli
from daily_digest.shadow.gitstate import MARKER_FILENAME
from daily_digest.shadow.orchestrator import RunResult
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.records import Outcome, load_records
from daily_digest.telemetry.client import TelemetryClient
from tests.factories_shadow import World, capture_packets, git
from tests.factories_telemetry import STANDARD_PRICING, RecordingSink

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
        # Sol reasons at high effort: every Sol stage gets the writers' 300 s.
        for sol in (providers.verification, providers.daily_writer, providers.weekly_writer):
            assert sol._client.timeout.read == cli.SOL_TIMEOUT_SECONDS  # type: ignore[union-attr]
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
        watched = cli.live_providers(settings, registries, RecordingSink(), STANDARD_PRICING)()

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
        assert watched.verification._client.timeout.read == cli.SOL_TIMEOUT_SECONDS  # type: ignore[union-attr]
        assert watched.search._client.timeout.read == (  # type: ignore[union-attr]
            registries.app.collection.request_timeout_seconds
        )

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
