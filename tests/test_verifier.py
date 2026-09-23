"""The verification stage end to end, without touching the network.

Covers each of the six decisions, the single bounded repair attempt, and the
failure handling that keeps one bad candidate from taking down a batch.
"""

from datetime import date
from pathlib import Path

import httpx
import pytest

from daily_digest.models.enums import StoryStatus, VerificationDecision
from daily_digest.models.verification import MutationAction
from daily_digest.verification.verifier import (
    CandidateVerifier,
    SemanticValidationError,
    parse_confirmed_date,
)
from tests.factories import make_candidate, make_story
from tests.factories_openai import openai_output_text, openai_response
from tests.factories_search import json_response
from tests.factories_verification import (
    make_packet,
    make_verifier,
    mock_sol_provider,
    verification_outcome,
)


@pytest.fixture(autouse=True)
def _in_repo_root(repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(repo_root)


def sol_reply(**overrides: object) -> httpx.Response:
    return json_response(
        openai_response(output=[openai_output_text(verification_outcome(**overrides))])
    )


def verifier_for(*responses: httpx.Response, repo_root: Path) -> CandidateVerifier:
    provider, _ = mock_sol_provider(*responses)
    return make_verifier(provider, prompts_dir=repo_root / "prompts")


class TestParseConfirmedDate:
    def test_valid_iso_date(self) -> None:
        assert parse_confirmed_date("2026-03-15") == date(2026, 3, 15)

    @pytest.mark.parametrize("text", [None, "", "not a date", "15/03/2026"])
    def test_unusable_text_is_unknown_not_an_error(self, text: str | None) -> None:
        assert parse_confirmed_date(text) is None


class TestDecisions:
    def test_new(self, repo_root: Path) -> None:
        verifier = verifier_for(sol_reply(), repo_root=repo_root)

        event, _usage = verifier.verify_one(make_packet())

        assert event.decision is VerificationDecision.NEW
        assert event.canonical_event_id is None
        assert event.report_eligible is True
        assert event.should_track is True

    def test_update(self, repo_root: Path) -> None:
        story = make_story()
        verifier = verifier_for(
            sol_reply(
                decision="UPDATE",
                matched_story_id=story.event_id,
                material_change=True,
                previous_state="Announced only.",
                new_state="Start date confirmed.",
            ),
            repo_root=repo_root,
        )

        event, _usage = verifier.verify_one(make_packet(shortlist=(story,)))

        assert event.decision is VerificationDecision.UPDATE
        assert event.canonical_event_id == story.event_id
        assert event.material_change is True
        assert event.new_state == "Start date confirmed."

    def test_duplicate(self, repo_root: Path) -> None:
        story = make_story()
        verifier = verifier_for(
            sol_reply(
                decision="DUPLICATE",
                matched_story_id=story.event_id,
                material_change=False,
                report_eligible=False,
                should_track=False,
            ),
            repo_root=repo_root,
        )

        event, _usage = verifier.verify_one(make_packet(shortlist=(story,)))

        assert event.decision is VerificationDecision.DUPLICATE
        assert event.report_eligible is False

    def test_stale(self, repo_root: Path) -> None:
        verifier = verifier_for(
            sol_reply(decision="STALE", report_eligible=False, should_track=False),
            repo_root=repo_root,
        )

        event, _usage = verifier.verify_one(make_packet())

        assert event.decision is VerificationDecision.STALE
        assert event.report_eligible is False

    def test_monitor_can_be_tracked_without_being_reportable(self, repo_root: Path) -> None:
        verifier = verifier_for(
            sol_reply(
                decision="MONITOR",
                report_eligible=False,
                should_track=True,
                confirmed_event_date=None,
                tracking_rationale="A credible proposal awaiting confirmation.",
            ),
            repo_root=repo_root,
        )

        event, _usage = verifier.verify_one(make_packet())

        assert event.decision is VerificationDecision.MONITOR
        assert event.report_eligible is False
        assert event.should_track is True

    def test_reject(self, repo_root: Path) -> None:
        verifier = verifier_for(
            sol_reply(decision="REJECT", report_eligible=False, should_track=False),
            repo_root=repo_root,
        )

        event, _usage = verifier.verify_one(make_packet())

        assert event.decision is VerificationDecision.REJECT
        assert event.should_track is False


class TestAssembly:
    def test_an_unknown_date_stays_unknown(self, repo_root: Path) -> None:
        verifier = verifier_for(sol_reply(confirmed_event_date=None), repo_root=repo_root)

        event, _usage = verifier.verify_one(make_packet())

        assert event.confirmed_event_date is None

    def test_an_unparseable_date_is_not_guessed(self, repo_root: Path) -> None:
        verifier = verifier_for(
            sol_reply(confirmed_event_date="sometime in March"), repo_root=repo_root
        )

        event, _usage = verifier.verify_one(make_packet())

        assert event.confirmed_event_date is None

    def test_only_supplied_sources_can_be_cited(self, repo_root: Path) -> None:
        # A verdict cannot cite provenance that was never in the packet.
        verifier = verifier_for(
            sol_reply(verified_source_urls=["https://www.invented-source.example/story"]),
            repo_root=repo_root,
        )

        event, _usage = verifier.verify_one(make_packet())

        assert event.verified_sources == ()

    def test_a_cited_candidate_source_is_resolved(self, repo_root: Path) -> None:
        candidate = make_candidate()
        url = str(candidate.sources[0].url)
        verifier = verifier_for(sol_reply(verified_source_urls=[url]), repo_root=repo_root)

        event, _usage = verifier.verify_one(make_packet(candidate=candidate))

        assert len(event.verified_sources) == 1
        assert str(event.verified_sources[0].url) == url

    def test_usage_records_the_reasoning_telemetry(self, repo_root: Path) -> None:
        provider, _ = mock_sol_provider(
            json_response(
                openai_response(
                    output=[openai_output_text(verification_outcome())],
                    usage={
                        "input_tokens": 900,
                        "output_tokens": 300,
                        "input_tokens_details": {"cached_tokens": 100},
                        "output_tokens_details": {"reasoning_tokens": 220},
                    },
                )
            )
        )
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        _event, usage = verifier.verify_one(make_packet())

        assert usage.input_tokens == 900
        assert usage.cached_tokens == 100
        assert usage.reasoning_tokens == 220
        assert usage.reasoning_effort == "high"
        assert usage.stage == "verification"


class TestRepairAttempt:
    def test_an_inconsistent_answer_is_repaired_once(self, repo_root: Path) -> None:
        provider, requests = mock_sol_provider(
            sol_reply(decision="DUPLICATE", matched_story_id=None, report_eligible=True),
            sol_reply(decision="NEW", report_eligible=True),
        )
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        event, usage = verifier.verify_one(make_packet())

        assert event.decision is VerificationDecision.NEW
        assert len(requests) == 2
        assert usage.model_calls == 2

    def test_the_repair_states_the_broken_rules(self, repo_root: Path) -> None:
        provider, requests = mock_sol_provider(
            sol_reply(decision="REJECT", report_eligible=True, should_track=True),
            sol_reply(decision="REJECT", report_eligible=False, should_track=False),
        )
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        verifier.verify_one(make_packet())

        repair_body = requests[1].content.decode()
        assert "Correction required" in repair_body
        assert "cannot be report_eligible" in repair_body

    def test_a_still_inconsistent_answer_fails_explicitly(self, repo_root: Path) -> None:
        # Never coerced into looking valid.
        verifier = verifier_for(
            sol_reply(decision="REJECT", report_eligible=True, should_track=True),
            repo_root=repo_root,
        )

        with pytest.raises(SemanticValidationError) as caught:
            verifier.verify_one(make_packet())

        assert any("cannot be report_eligible" in c for c in caught.value.conflicts)

    def test_a_tracked_duplicate_is_repaired_not_coerced(self, repo_root: Path) -> None:
        story = make_story()
        provider, requests = mock_sol_provider(
            sol_reply(
                decision="DUPLICATE",
                matched_story_id=story.event_id,
                report_eligible=False,
                should_track=True,
            ),
            sol_reply(
                decision="DUPLICATE",
                matched_story_id=story.event_id,
                report_eligible=False,
                should_track=False,
            ),
        )
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        event, usage = verifier.verify_one(make_packet(shortlist=(story,)))

        assert "DUPLICATE cannot be tracked" in requests[1].content.decode()
        assert event.should_track is False
        assert usage.model_calls == 2

    def test_a_still_tracked_stale_fails_explicitly(self, repo_root: Path) -> None:
        verifier = verifier_for(
            sol_reply(decision="STALE", report_eligible=False, should_track=True),
            repo_root=repo_root,
        )

        with pytest.raises(SemanticValidationError) as caught:
            verifier.verify_one(make_packet())

        assert caught.value.conflicts == (
            "STALE cannot be tracked, so should_track must be false.",
        )

    def test_a_coherent_answer_is_not_retried(self, repo_root: Path) -> None:
        provider, requests = mock_sol_provider(sol_reply())
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        verifier.verify_one(make_packet())

        assert len(requests) == 1


class TestSchemaConstraint:
    def test_the_request_offers_only_shortlisted_ids(self, repo_root: Path) -> None:
        story = make_story()
        provider, requests = mock_sol_provider(
            sol_reply(decision="UPDATE", matched_story_id=story.event_id, material_change=True)
        )
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        verifier.verify_one(make_packet(shortlist=(story,)))

        body = requests[0].content.decode()
        assert story.event_id in body

    def test_reasoning_effort_reaches_the_request(self, repo_root: Path) -> None:
        provider, requests = mock_sol_provider(sol_reply())
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        verifier.verify_one(make_packet())

        import json

        assert json.loads(requests[0].content)["reasoning"] == {"effort": "high"}

    def test_the_full_ledger_is_never_sent(self, repo_root: Path) -> None:
        # Only the shortlist reaches the model; the other stories do not.
        shortlisted = make_story(canonical_title="Shortlisted development")
        withheld = make_story(canonical_title="Some unrelated tracked development")
        provider, requests = mock_sol_provider(sol_reply())
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        verifier.verify_one(make_packet(shortlist=(shortlisted,)))

        body = requests[0].content.decode()
        assert "Shortlisted development" in body
        assert withheld.event_id not in body


class TestVerifyAll:
    def test_produces_a_plan_per_verdict(self, repo_root: Path) -> None:
        verifier = verifier_for(sol_reply(), repo_root=repo_root)

        result = verifier.verify_all((make_packet(), make_packet(candidate=make_candidate())))

        assert len(result.verified) == 2
        assert result.applied_actions == (MutationAction.CREATE, MutationAction.CREATE)

    def test_a_provider_failure_is_recorded_and_the_batch_continues(self, repo_root: Path) -> None:
        provider, _ = mock_sol_provider(httpx.Response(401, text="{}"), max_attempts=1)
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        result = verifier.verify_all((make_packet(),))

        assert result.verified == ()
        assert result.errors[0].error_type == "ProviderAuthError"
        assert result.plans == ()

    def test_an_inconsistent_answer_is_recorded_with_its_conflicts(self, repo_root: Path) -> None:
        verifier = verifier_for(
            sol_reply(decision="REJECT", report_eligible=True, should_track=True),
            repo_root=repo_root,
        )

        result = verifier.verify_all((make_packet(),))

        error = result.errors[0]
        assert error.error_type == "SemanticValidationError"
        assert error.semantic_conflicts
        # No plan: an answer we could not validate never proposes a write.
        assert result.plans == ()

    def test_usage_is_aggregated_across_candidates(self, repo_root: Path) -> None:
        payload = json_response(
            openai_response(
                output=[openai_output_text(verification_outcome())],
                usage={
                    "input_tokens": 100,
                    "output_tokens": 40,
                    "input_tokens_details": {"cached_tokens": 10},
                    "output_tokens_details": {"reasoning_tokens": 25},
                },
            )
        )
        provider, _ = mock_sol_provider(payload)
        verifier = make_verifier(provider, prompts_dir=repo_root / "prompts")

        result = verifier.verify_all((make_packet(), make_packet(candidate=make_candidate())))

        assert result.usage.input_tokens == 200
        assert result.usage.reasoning_tokens == 50
        assert result.usage.model_calls == 2
        assert result.usage.model == "gpt-6-sol"
        assert result.usage.reasoning_effort == "high"

    def test_a_monitor_verdict_plans_a_monitoring_story(self, repo_root: Path) -> None:
        verifier = verifier_for(
            sol_reply(decision="MONITOR", report_eligible=False, should_track=True),
            repo_root=repo_root,
        )

        result = verifier.verify_all((make_packet(),))

        assert result.plans[0].new_status is StoryStatus.MONITORING
