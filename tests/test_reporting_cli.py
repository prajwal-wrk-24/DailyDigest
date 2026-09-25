"""The Daily Digest developer command and the evaluation harness, offline."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.config import Settings, load_app_config
from daily_digest.config.schema import AppConfig
from daily_digest.ledger import STORY_LEDGER_FILENAME, StoryLedger
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.reporting import daily, evaluate
from daily_digest.reporting.evaluation import assemble_scenario
from daily_digest.verification.artifacts import RESULTS_FILENAME
from tests.factories_openai import API_SECRET, openai_output_text, openai_response
from tests.factories_reporting import (
    CONFIG_DIR,
    FIXTURE,
    domains,
    draft_for,
    event_types,
    indicators,
    limits,
    scenario,
)
from tests.factories_search import json_response

WINDOW_END = "2026-09-25T06:00:00+04:00"


def _one_item_answer() -> httpx.Response:
    packet = assemble_scenario(
        scenario("one_item"),
        event_types=event_types(),
        domains=domains(),
        indicators=indicators(),
        limits=limits(),
    )
    draft = draft_for(packet)
    return json_response(
        openai_response(output=[openai_output_text(json.loads(draft.model_dump_json()))])
    )


def _patch_provider(
    monkeypatch: pytest.MonkeyPatch, module: Any, *responses: httpx.Response
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def factory(api_key: object, **kwargs: Any) -> OpenAIProvider:
        return OpenAIProvider(
            API_SECRET,
            model=str(kwargs["model"]),
            reasoning_effort=kwargs.get("reasoning_effort"),
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=lambda _seconds: None,
        )

    monkeypatch.setattr(module, "OpenAIProvider", factory)
    return requests


def _app_config(tmp_path: Path) -> Callable[[object], AppConfig]:
    real = load_app_config(CONFIG_DIR)
    paths = real.paths.model_copy(update={"digests_dir": tmp_path / "digests"})
    return lambda _dir: real.model_copy(update={"paths": paths})


@pytest.fixture
def run_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo_root: Path
) -> tuple[Path, Path]:
    """A verified run directory and a scratch ledger for the one-item scenario."""
    monkeypatch.chdir(repo_root)
    monkeypatch.setattr(daily, "load_app_config", _app_config(tmp_path))
    s = scenario("one_item")
    run_dir = tmp_path / "runs" / "run_x"
    run_dir.mkdir(parents=True)
    (run_dir / RESULTS_FILENAME).write_text(
        "".join(event.model_dump_json() + "\n" for event in s.verified) + "\n", encoding="utf-8"
    )
    ledger_dir = tmp_path / "ledger"
    ledger = StoryLedger(ledger_dir / STORY_LEDGER_FILENAME)
    for story in s.stories:
        ledger.create_story(story)
    return run_dir, ledger_dir


class TestDailyCommand:
    def test_writes_a_validated_digest(
        self,
        run_setup: tuple[Path, Path],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = run_setup
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests = _patch_provider(monkeypatch, daily, _one_item_answer())

        code = daily.main(
            ["--run-dir", str(run_dir), "--ledger-dir", str(ledger_dir), "--window-end", WINDOW_END]
        )

        out = capsys.readouterr().out
        assert code == 0, out
        assert len(requests) == 1
        assert "verified developments: 3, eligible: 1" in out
        assert "excluded (DECISION_NOT_REPORTABLE)" in out
        assert "# Daily Executive Digest" in out
        written = list((tmp_path / "digests" / "daily" / "2026-09-25").iterdir())
        assert len(written) == 1
        directory = written[0]
        assert {p.name for p in directory.iterdir()} == {
            "digest_input.json",
            "daily_digest.json",
            "daily_digest.md",
        }
        digest = json.loads((directory / "daily_digest.json").read_text())
        assert digest["status"] == "PUBLISHED"
        assert digest["items"][0]["provenance"][0]["story_id"].startswith("evt_")

    def test_an_explicit_window_start_is_used(
        self,
        run_setup: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = run_setup
        code = daily.main(
            [
                "--run-dir",
                str(run_dir),
                "--ledger-dir",
                str(ledger_dir),
                "--window-start",
                "2026-09-25T00:00:00+04:00",
                "--window-end",
                WINDOW_END,
            ]
        )
        out = capsys.readouterr().out
        # Nothing was verified in those six hours: a quiet day, no model.
        assert code == 0
        assert "No material verified developments" in out

    def test_input_only_never_calls_the_model(
        self,
        run_setup: tuple[Path, Path],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = run_setup
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests = _patch_provider(monkeypatch, daily, httpx.Response(500))
        code = daily.main(
            [
                "--run-dir",
                str(run_dir),
                "--ledger-dir",
                str(ledger_dir),
                "--window-end",
                WINDOW_END,
                "--input-only",
            ]
        )
        assert code == 0
        assert requests == []
        assert (tmp_path / "digests" / "daily" / "2026-09-25" / "digest_input.json").exists()
        assert "input packet written" in capsys.readouterr().out

    def test_a_missing_api_key_exits_cleanly(
        self,
        run_setup: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = run_setup
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(daily, "Settings", lambda: Settings(_env_file=None))
        code = daily.main(
            ["--run-dir", str(run_dir), "--ledger-dir", str(ledger_dir), "--window-end", WINDOW_END]
        )
        assert code == 2
        assert "OPENAI_API_KEY" in capsys.readouterr().err

    def test_a_refused_draft_publishes_nothing(
        self,
        run_setup: tuple[Path, Path],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = run_setup
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        empty = json_response(
            openai_response(
                output=[
                    openai_output_text(
                        {"body_items": [], "executive_summary": [], "omitted_entries": []}
                    )
                ]
            )
        )
        _patch_provider(monkeypatch, daily, empty)
        code = daily.main(
            ["--run-dir", str(run_dir), "--ledger-dir", str(ledger_dir), "--window-end", WINDOW_END]
        )
        assert code == 1
        assert "nothing was published" in capsys.readouterr().err
        assert not (tmp_path / "digests").exists()

    def test_a_provider_failure_publishes_nothing(
        self,
        run_setup: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = run_setup
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        _patch_provider(monkeypatch, daily, httpx.Response(401, text="{}"))
        code = daily.main(
            ["--run-dir", str(run_dir), "--ledger-dir", str(ledger_dir), "--window-end", WINDOW_END]
        )
        assert code == 1
        assert "the writer call failed" in capsys.readouterr().err

    def test_a_missing_run_fails(
        self,
        run_setup: tuple[Path, Path],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        code = daily.main(["--run-dir", str(tmp_path / "nowhere"), "--window-end", WINDOW_END])
        assert code == 1
        assert "a verified run?" in capsys.readouterr().err

    def test_an_unknown_story_fails_loudly(
        self,
        run_setup: tuple[Path, Path],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, _ = run_setup
        # An empty ledger: the UPDATEs in the run name stories it does not hold.
        s = scenario("update_cases")
        (run_dir / RESULTS_FILENAME).write_text(
            "".join(e.model_dump_json() + "\n" for e in s.verified), encoding="utf-8"
        )
        code = daily.main(
            [
                "--run-dir",
                str(run_dir),
                "--ledger-dir",
                str(tmp_path / "empty"),
                "--window-end",
                WINDOW_END,
            ]
        )
        assert code == 1
        assert "does not hold" in capsys.readouterr().err

    def test_a_naive_window_is_refused(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit):
            daily.main(["--run-dir", "x", "--window-end", "2026-09-25T06:00:00"])
        assert "needs a UTC offset" in capsys.readouterr().err


class TestEvaluateCommand:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def _fixture(self, tmp_path: Path, *ids: str) -> Path:
        lines = [
            line
            for line in FIXTURE.read_text(encoding="utf-8").splitlines()
            if json.loads(line)["id"] in ids
        ]
        path = tmp_path / "fixture.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_scores_and_writes_results(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests = _patch_provider(monkeypatch, evaluate, _one_item_answer())
        fixture = self._fixture(tmp_path, "one_item", "empty_day")

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert len(requests) == 1  # the empty day never calls the model
        assert "=== one_item (PUBLISHED) ===" in out
        assert "=== empty_day (LOW_NEWS) ===" in out
        payload = json.loads(next(tmp_path.glob("daily_digest_*.json")).read_text())
        assert payload["model"] == "gpt-6-sol"
        assert payload["failures"] == []
        assert {row["scenario"] for row in payload["scenarios"]} == {"one_item", "empty_day"}
        assert payload["passed"] is True
        assert code == 0

    def test_a_missed_key_fact_fails_the_gate_and_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        packet = assemble_scenario(
            scenario("one_item"),
            event_types=event_types(),
            domains=domains(),
            indicators=indicators(),
            limits=limits(),
        )
        draft = draft_for(packet)
        vague = draft.model_copy(
            update={
                "body_items": (
                    draft.body_items[0].model_copy(
                        update={"development": "The UAE issued a new customs law."}
                    ),
                )
            }
        )
        _patch_provider(
            monkeypatch,
            evaluate,
            json_response(
                openai_response(output=[openai_output_text(json.loads(vague.model_dump_json()))])
            ),
        )
        code = evaluate.main(
            ["--fixture", str(self._fixture(tmp_path, "one_item")), "--results-dir", str(tmp_path)]
        )
        out = capsys.readouterr().out
        assert code == 1
        assert "key numbers missed: ['G1-uae-federal-customs-law: 48']" in out
        assert "FAIL  key_number_fidelity" in out

    def test_a_refused_draft_is_a_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        empty = json_response(
            openai_response(
                output=[
                    openai_output_text(
                        {"body_items": [], "executive_summary": [], "omitted_entries": []}
                    )
                ]
            )
        )
        _patch_provider(monkeypatch, evaluate, empty)
        fixture = self._fixture(tmp_path, "one_item")

        code = evaluate.main(
            ["--fixture", str(fixture), "--results-dir", str(tmp_path), "--scenario", "one_item"]
        )

        assert code == 1
        assert "FAILED - DraftValidationError" in capsys.readouterr().out

    def test_a_missing_api_key_exits_cleanly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(evaluate, "Settings", lambda: Settings(_env_file=None))
        code = evaluate.main(["--fixture", str(FIXTURE), "--results-dir", str(tmp_path)])
        assert code == 2
        assert "OPENAI_API_KEY" in capsys.readouterr().err
