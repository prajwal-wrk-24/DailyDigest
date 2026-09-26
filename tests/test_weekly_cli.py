"""The Weekly Digest developer command and evaluation harness, offline."""

import json
from pathlib import Path

import httpx
import pytest

from daily_digest.config import Settings
from daily_digest.ledger import STORY_LEDGER_FILENAME, StoryLedger
from daily_digest.reporting import weekly, weekly_evaluate
from daily_digest.verification.artifacts import RESULTS_FILENAME
from tests.factories_openai import openai_output_text, openai_response
from tests.factories_search import json_response
from tests.factories_weekly import (
    WEEKLY_FIXTURE,
    weekly_draft_for,
    weekly_packet,
    weekly_scenario,
)
from tests.test_reporting_cli import _app_config, _patch_provider

WINDOW_END = "2026-09-27T00:00:00+04:00"


def _answer(scenario_id: str) -> httpx.Response:
    draft = weekly_draft_for(weekly_packet(scenario_id))
    return json_response(
        openai_response(output=[openai_output_text(json.loads(draft.model_dump_json()))])
    )


def _refusal() -> httpx.Response:
    return json_response(
        openai_response(
            output=[
                openai_output_text(
                    {"body_items": [], "executive_summary": [], "omitted_entries": []}
                )
            ]
        )
    )


@pytest.fixture
def week_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo_root: Path
) -> tuple[Path, Path]:
    """The full week's verified runs and a scratch copy of its ledger snapshot."""
    monkeypatch.chdir(repo_root)
    monkeypatch.setattr(weekly, "load_app_config", _app_config(tmp_path))
    s = weekly_scenario("full_week")
    run_dir = tmp_path / "runs" / "run_week"
    run_dir.mkdir(parents=True)
    (run_dir / RESULTS_FILENAME).write_text(
        "".join(event.model_dump_json() + "\n" for event in s.verified), encoding="utf-8"
    )
    ledger_dir = tmp_path / "ledger"
    ledger = StoryLedger(ledger_dir / STORY_LEDGER_FILENAME)
    for story in s.stories:
        ledger.create_story(story)
    return run_dir, ledger_dir


def _args(run_dir: Path, ledger_dir: Path, *extra: str) -> list[str]:
    return [
        "--run-dir",
        str(run_dir),
        "--ledger-dir",
        str(ledger_dir),
        "--window-end",
        WINDOW_END,
        *extra,
    ]


class TestWeeklyCommand:
    def test_writes_a_validated_weekly_digest(
        self,
        week_setup: tuple[Path, Path],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = week_setup
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests = _patch_provider(monkeypatch, weekly, _answer("full_week"))

        code = weekly.main(_args(run_dir, ledger_dir))

        out = capsys.readouterr().out
        assert code == 0, out
        assert len(requests) == 1
        assert "verified developments: 41, in the window: 34, reportable: 29" in out
        assert "stories offered to the writer: 23" in out
        assert "story excluded (NO_REPORTABLE_DEVELOPMENT)" in out
        assert "# Weekly Executive Digest" in out
        (directory,) = list((tmp_path / "digests" / "weekly" / "2026-09-27").iterdir())
        digest = json.loads((directory / "weekly_digest.json").read_text())
        assert digest["status"] == "PUBLISHED"
        assert digest["record"]["digest_type"] == "WEEKLY"
        # The canonical ledger is never touched: only the scratch copy was read.
        assert (ledger_dir / STORY_LEDGER_FILENAME).exists()

    def test_an_empty_week_needs_no_model(
        self,
        week_setup: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = week_setup
        requests = _patch_provider(monkeypatch, weekly, httpx.Response(500))
        code = weekly.main(
            [
                "--run-dir",
                str(run_dir),
                "--ledger-dir",
                str(ledger_dir),
                "--window-end",
                "2026-08-01T00:00:00+04:00",
            ]
        )
        assert code == 0
        assert requests == []
        assert "No material verified developments were identified" in capsys.readouterr().out

    def test_an_explicit_start_narrows_the_window(
        self,
        week_setup: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = week_setup
        code = weekly.main(
            _args(
                run_dir, ledger_dir, "--window-start", "2026-09-26T00:00:00+04:00", "--input-only"
            )
        )
        assert code == 0
        assert "in the window: 1," in capsys.readouterr().out

    def test_input_only_never_calls_the_model(
        self,
        week_setup: tuple[Path, Path],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = week_setup
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests = _patch_provider(monkeypatch, weekly, httpx.Response(500))
        code = weekly.main(_args(run_dir, ledger_dir, "--input-only"))
        assert code == 0
        assert requests == []
        path = tmp_path / "digests" / "weekly" / "2026-09-27" / "weekly_input.json"
        assert json.loads(path.read_text())["bundles"]
        assert "input packet written" in capsys.readouterr().out

    def test_a_missing_api_key_exits_cleanly(
        self,
        week_setup: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = week_setup
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(weekly, "Settings", lambda: Settings(_env_file=None))
        assert weekly.main(_args(run_dir, ledger_dir)) == 2
        assert "OPENAI_API_KEY" in capsys.readouterr().err

    def test_a_refused_draft_publishes_nothing(
        self,
        week_setup: tuple[Path, Path],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = week_setup
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        _patch_provider(monkeypatch, weekly, _refusal())
        assert weekly.main(_args(run_dir, ledger_dir)) == 1
        assert "nothing was published" in capsys.readouterr().err
        assert not (tmp_path / "digests").exists()

    def test_a_provider_failure_publishes_nothing(
        self,
        week_setup: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, ledger_dir = week_setup
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        _patch_provider(monkeypatch, weekly, httpx.Response(401, text="{}"))
        assert weekly.main(_args(run_dir, ledger_dir)) == 1
        assert "the writer call failed" in capsys.readouterr().err

    def test_a_ledger_without_the_weeks_stories_fails_loudly(
        self,
        week_setup: tuple[Path, Path],
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        run_dir, _ = week_setup
        assert weekly.main(_args(run_dir, tmp_path / "empty")) == 1
        assert "does not hold" in capsys.readouterr().err

    def test_a_missing_run_fails(
        self, week_setup: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert (
            weekly.main(["--run-dir", str(tmp_path / "nowhere"), "--window-end", WINDOW_END]) == 1
        )
        assert "a verified run?" in capsys.readouterr().err

    def test_a_naive_window_is_refused(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit):
            weekly.main(["--run-dir", "x", "--window-end", "2026-09-27T00:00:00"])
        assert "needs a UTC offset" in capsys.readouterr().err


class TestWeeklyEvaluateCommand:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def _fixture(self, tmp_path: Path, *ids: str) -> Path:
        lines = [
            line
            for line in WEEKLY_FIXTURE.read_text(encoding="utf-8").splitlines()
            if json.loads(line)["id"] in ids
        ]
        path = tmp_path / "fixture.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_scores_and_writes_results(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests = _patch_provider(monkeypatch, weekly_evaluate, _answer("quiet_week"))
        fixture = self._fixture(tmp_path, "quiet_week", "empty_week")

        code = weekly_evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert len(requests) == 1  # the empty week never calls the model
        assert "=== quiet_week (PUBLISHED) ===" in out
        assert "=== empty_week (LOW_NEWS) ===" in out
        payload = json.loads(next(tmp_path.glob("weekly_digest_*.json")).read_text())
        assert payload["model"] == "gpt-6-sol"
        assert payload["failures"] == []
        assert {row["scenario"] for row in payload["scenarios"]} == {"quiet_week", "empty_week"}
        # Two scenarios cannot measure every ratio gate, so the run does not pass.
        assert "NOT_MEASURABLE" in out
        assert code == 1

    def test_a_scored_problem_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        packet = weekly_packet("quiet_week")
        draft = weekly_draft_for(packet)
        vague = draft.model_copy(
            update={
                "body_items": (
                    draft.body_items[0],
                    draft.body_items[1].model_copy(
                        update={"headline": "UAE PMI rises", "what_changed": "The PMI rose."}
                    ),
                )
            }
        )
        _patch_provider(
            monkeypatch,
            weekly_evaluate,
            json_response(
                openai_response(output=[openai_output_text(json.loads(vague.model_dump_json()))])
            ),
        )
        code = weekly_evaluate.main(
            [
                "--fixture",
                str(self._fixture(tmp_path, "quiet_week")),
                "--results-dir",
                str(tmp_path),
                "--scenario",
                "quiet_week",
            ]
        )
        out = capsys.readouterr().out
        assert code == 1
        assert "key numbers missed: ['uae-pmi-aug: 54.2']" in out
        assert "FAIL  key_number_fidelity" in out

    def test_a_refused_draft_is_a_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        _patch_provider(monkeypatch, weekly_evaluate, _refusal())
        code = weekly_evaluate.main(
            [
                "--fixture",
                str(self._fixture(tmp_path, "quiet_week")),
                "--results-dir",
                str(tmp_path),
            ]
        )
        assert code == 1
        assert "FAILED - DraftValidationError" in capsys.readouterr().out

    def test_a_missing_api_key_exits_cleanly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(weekly_evaluate, "Settings", lambda: Settings(_env_file=None))
        code = weekly_evaluate.main(
            ["--fixture", str(WEEKLY_FIXTURE), "--results-dir", str(tmp_path)]
        )
        assert code == 2
        assert "OPENAI_API_KEY" in capsys.readouterr().err
