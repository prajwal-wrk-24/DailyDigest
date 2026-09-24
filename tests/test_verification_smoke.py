"""The end-to-end smoke command, driven without touching the network.

Running it for real needs both API keys and spends on two models plus two
search stages; these tests cover the plumbing so a mistake surfaces here
instead. The most important thing they establish is that the command cannot
write to canonical state.
"""

from pathlib import Path

import httpx
import pytest

from daily_digest.config import Settings
from daily_digest.ledger.store import STORY_LEDGER_FILENAME, StoryLedger
from daily_digest.verification import smoke
from tests.factories import make_story
from tests.factories_openai import API_SECRET, openai_output_text, openai_response
from tests.factories_search import brave_payload, brave_result, json_response
from tests.factories_verification import verification_outcome

_CANDIDATE_OUTCOME: dict[str, object] = {
    "is_candidate": True,
    "headline": "Maersk adds a second weekly Jebel Ali call",
    "summary": "The carrier will double its Jebel Ali frequency from March.",
    "possible_event_date": "2026-03-15",
    "entities": ["Maersk"],
    "countries": ["United Arab Emirates"],
    "business_lines": ["PORTS"],
    "event_type": "SERVICE_LAUNCH",
    "corridors": [],
    "reason_for_candidate": "A concrete change to Jebel Ali service frequency.",
}


class TestSmoke:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.setenv("OPENAI_API_KEY", "x")

    def _patch_providers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from daily_digest.providers.brave import BraveSearchProvider
        from daily_digest.providers.openai import OpenAIProvider

        def brave_handler(request: httpx.Request) -> httpx.Response:
            return json_response(brave_payload(brave_result()))

        def brave_factory(api_key: object, **kwargs: object) -> BraveSearchProvider:
            return BraveSearchProvider(
                API_SECRET,
                client=httpx.Client(transport=httpx.MockTransport(brave_handler)),
                sleep=lambda _seconds: None,
            )

        def openai_handler(request: httpx.Request) -> httpx.Response:
            body = request.content.decode()
            # The two stages are told apart by what they were asked for.
            payload = (
                verification_outcome() if "VerificationOutcome" in body else _CANDIDATE_OUTCOME
            )
            return json_response(openai_response(output=[openai_output_text(payload)]))

        def openai_factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model=str(kwargs.get("model", "gpt-6-luna")),
                client=httpx.Client(transport=httpx.MockTransport(openai_handler)),
                reasoning_effort=kwargs.get("reasoning_effort"),  # type: ignore[arg-type]
                sleep=lambda _seconds: None,
            )

        monkeypatch.setattr(smoke, "BraveSearchProvider", brave_factory)
        monkeypatch.setattr(smoke, "OpenAIProvider", openai_factory)

    def test_runs_the_whole_pipeline(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        self._patch_providers(monkeypatch)
        monkeypatch.setattr(smoke, "write_run_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_extraction_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_verification_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_consolidation_artifacts", lambda *a, **k: tmp_path)

        code = smoke.main(["--max-candidates", "1"])

        out = capsys.readouterr().out
        assert code == 0
        assert "=== COLLECTED" in out
        assert "=== EVIDENCE PACKETS" in out
        assert "=== VERIFICATION DECISIONS" in out
        assert "=== MUTATION PLANS" in out
        assert "=== USAGE" in out

    def test_plans_are_not_applied_by_default(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        self._patch_providers(monkeypatch)
        monkeypatch.setattr(smoke, "write_run_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_extraction_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_verification_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_consolidation_artifacts", lambda *a, **k: tmp_path)

        smoke.main(["--max-candidates", "1"])

        assert "Plans were not applied" in capsys.readouterr().out

    def test_applying_writes_only_to_the_named_scratch_ledger(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        self._patch_providers(monkeypatch)
        monkeypatch.setattr(smoke, "write_run_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_extraction_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_verification_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_consolidation_artifacts", lambda *a, **k: tmp_path)
        scratch = tmp_path / "scratch"
        scratch.mkdir()

        smoke.main(["--max-candidates", "1", "--apply-to", str(scratch)])

        out = capsys.readouterr().out
        assert "Applied" in out
        assert len(StoryLedger(scratch / STORY_LEDGER_FILENAME)) == 1

    def test_it_refuses_to_apply_to_canonical_state(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The guard that keeps a convenience flag from becoming an accident.
        self._patch_providers(monkeypatch)

        code = smoke.main(["--apply-to", "state"])

        assert code == 2
        assert "refusing to apply mutations to the canonical state directory" in (
            capsys.readouterr().err
        )

    def test_it_shortlists_against_existing_stories(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        self._patch_providers(monkeypatch)
        monkeypatch.setattr(smoke, "write_run_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_extraction_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_verification_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_consolidation_artifacts", lambda *a, **k: tmp_path)
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        StoryLedger(scratch / STORY_LEDGER_FILENAME).create_story(make_story(entities=("Maersk",)))

        smoke.main(["--max-candidates", "1", "--apply-to", str(scratch)])

        assert "Shortlisting against 1 tracked stories" in capsys.readouterr().out

    def test_missing_credentials_exit_cleanly(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
        monkeypatch.setattr(smoke, "Settings", lambda: Settings(_env_file=None))

        code = smoke.main([])

        assert code == 2
        assert "error:" in capsys.readouterr().err

    def test_no_candidates_ends_without_verifying(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from daily_digest.providers.brave import BraveSearchProvider
        from daily_digest.providers.openai import OpenAIProvider

        no_candidate: dict[str, object] = {
            "is_candidate": False,
            "headline": None,
            "summary": None,
            "possible_event_date": None,
            "entities": [],
            "countries": [],
            "business_lines": [],
            "event_type": None,
            "corridors": [],
            "reason_for_candidate": None,
        }

        def brave_factory(api_key: object, **kwargs: object) -> BraveSearchProvider:
            return BraveSearchProvider(
                API_SECRET,
                client=httpx.Client(
                    transport=httpx.MockTransport(
                        lambda r: json_response(brave_payload(brave_result()))
                    )
                ),
                sleep=lambda _seconds: None,
            )

        def openai_factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model=str(kwargs.get("model", "gpt-6-luna")),
                client=httpx.Client(
                    transport=httpx.MockTransport(
                        lambda r: json_response(
                            openai_response(output=[openai_output_text(no_candidate)])
                        )
                    )
                ),
                sleep=lambda _seconds: None,
            )

        monkeypatch.setattr(smoke, "BraveSearchProvider", brave_factory)
        monkeypatch.setattr(smoke, "OpenAIProvider", openai_factory)

        code = smoke.main([])

        assert code == 0
        assert "nothing to verify" in capsys.readouterr().out


def test_the_canonical_ledger_is_untouched(repo_root: Path) -> None:
    assert (repo_root / "state" / STORY_LEDGER_FILENAME).read_text(encoding="utf-8") == ""


class TestSmokeReporting:
    """The report has to show the awkward cases, not just the clean ones."""

    def test_evidence_conflicts_are_printed(self, capsys: pytest.CaptureFixture[str]) -> None:
        from daily_digest.models.operations import ProviderUsage
        from daily_digest.models.verification import VerificationRunResult
        from tests.factories import make_verified

        run_id = "run_01a0ccd9-db83-7071-8105-654bf717eb96"
        event = make_verified(
            evidence_conflicts=("One outlet says March, another says April.",),
            reporting_rationale="Material to Gulf volumes.",
            tracking_rationale="Further milestones expected.",
        )

        smoke._report_verification(
            VerificationRunResult(
                run_id=run_id,
                verified=(event,),
                usage=ProviderUsage(run_id=run_id, provider="openai", stage="verification"),
            )
        )

        out = capsys.readouterr().out
        assert "conflicts:" in out
        assert "One outlet says March" in out
        assert "reporting: Material to Gulf volumes." in out
        assert "tracking : Further milestones expected." in out

    def test_verification_errors_are_printed(self, capsys: pytest.CaptureFixture[str]) -> None:
        from daily_digest.models.operations import ProviderUsage
        from daily_digest.models.verification import VerificationError, VerificationRunResult

        run_id = "run_01a0ccd9-db83-7071-8105-654bf717eb96"

        smoke._report_verification(
            VerificationRunResult(
                run_id=run_id,
                errors=(
                    VerificationError(
                        candidate_id="cnd_01a0cd23-b1c9-73fb-b5ba-687b15a9e60f",
                        error_type="SemanticValidationError",
                        message="REJECT cannot be tracked.",
                    ),
                ),
                usage=ProviderUsage(run_id=run_id, provider="openai", stage="verification"),
            )
        )

        out = capsys.readouterr().out
        assert "VERIFICATION ERRORS" in out
        assert "REJECT cannot be tracked." in out
