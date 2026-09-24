"""What the verification model is actually shown.

The evidence packet is the model's whole universe. These tests pin what
reaches it - and, just as importantly, what does not.
"""

from datetime import date
from pathlib import Path

import pytest

from daily_digest.models.enums import StoryStatus
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.verification import MatchReason, VerificationRunResult
from daily_digest.verification.context import build_input, load_instructions
from tests.factories import make_candidate, make_milestone, make_story, make_verified
from tests.factories_extraction import make_event_types
from tests.factories_verification import make_materiality, make_packet


def render(**packet_kwargs: object) -> str:
    return build_input(
        make_packet(**packet_kwargs),  # type: ignore[arg-type]
        event_types=make_event_types(
            extra=[
                {
                    "id": "SERVICE_LAUNCH_DESCRIBED",
                    "label": "Service Launch",
                    "domain": "OCEAN_CARRIERS",
                    "description": "A carrier introduces a new service.",
                }
            ]
        ),
        guidance=make_materiality(),
        domain_label="Shipping & Maritime",
    )


class TestCandidateRendering:
    def test_the_candidate_and_its_dates_are_shown_separately(self) -> None:
        candidate = make_candidate(
            publication_date=date(2026, 2, 25), possible_event_date=date(2026, 2, 24)
        )

        text = render(candidate=candidate)

        assert "Publication date of the coverage: 2026-02-25" in text
        assert "Extractor's possible event date: 2026-02-24" in text

    def test_unknown_dates_are_shown_as_unknown(self) -> None:
        candidate = make_candidate(publication_date=None, possible_event_date=None)

        text = render(candidate=candidate)

        assert "Publication date of the coverage: unknown" in text
        assert "Extractor's possible event date: unknown" in text

    def test_the_event_type_definition_is_supplied_from_configuration(self) -> None:
        # The taxonomy remains the source of truth for event semantics
        # (Milestone 3.1), extended to this stage.
        candidate = make_candidate(event_type="SERVICE_LAUNCH_DESCRIBED")

        text = render(candidate=candidate)

        assert "A carrier introduces a new service." in text

    def test_an_unconfigured_event_type_degrades_gracefully(self) -> None:
        candidate = make_candidate(event_type="NOT_IN_THE_TAXONOMY")

        text = render(candidate=candidate)

        assert "NOT_IN_THE_TAXONOMY" in text

    def test_the_candidate_sources_are_listed_with_their_tier(self) -> None:
        text = render()

        assert "tier TIER_2" in text


class TestShortlistRendering:
    def test_a_shortlisted_story_is_summarised_with_its_reasons(self) -> None:
        story = make_story(canonical_title="An already tracked development")

        text = render(shortlist=(story,), reasons=(MatchReason.SHARED_ENTITY,))

        assert story.event_id in text
        assert "An already tracked development" in text
        assert "shortlisted_because: SHARED_ENTITY" in text

    def test_an_empty_shortlist_says_so_plainly(self) -> None:
        text = render()

        assert "no previously tracked story was plausibly related" in text

    def test_the_model_is_told_it_may_not_invent_an_id(self) -> None:
        text = render(shortlist=(make_story(),))

        assert "only story ids you may use" in text

    def test_an_undated_story_renders_its_date_as_unknown(self) -> None:
        story = make_story(event_date=None, current_status=StoryStatus.MONITORING)

        text = render(shortlist=(story,))

        assert "event_date: unknown" in text

    def test_only_recent_milestones_are_included(self) -> None:
        # Enough to recognise the development, not its whole history.
        story = make_story(
            milestones=tuple(make_milestone(description=f"Milestone {index}") for index in range(5))
        )

        text = render(shortlist=(story,))

        assert "Milestone 4" in text
        assert "Milestone 0" not in text

    def test_a_story_with_no_milestones_renders_cleanly(self) -> None:
        text = render(shortlist=(make_story(milestones=()),))

        assert "recent_milestones: none recorded" in text


class TestScope:
    def test_materiality_guidance_is_supplied(self) -> None:
        text = render()

        assert "Normally reportable:" in text
        assert "Normally worth tracking:" in text
        assert "Normally below the intelligence threshold:" in text

    def test_no_verification_evidence_says_so_rather_than_being_absent(self) -> None:
        text = render()

        assert "no additional evidence was retrieved" in text


class TestInstructions:
    def test_the_shipped_prompt_loads(self, repo_root: Path) -> None:
        text = load_instructions(repo_root / "prompts")

        # One shared prompt for every monitoring domain (Milestone 5).
        assert text.startswith("# Candidate verification")
        assert "Shipping" not in text

    def test_the_prompt_separates_reporting_from_tracking(self, repo_root: Path) -> None:
        text = load_instructions(repo_root / "prompts")

        assert "report_eligible" in text
        assert "should_track" in text

    def test_the_prompt_forbids_inventing_identifiers(self, repo_root: Path) -> None:
        text = load_instructions(repo_root / "prompts").lower()

        assert "never invent an identifier" in text

    @pytest.mark.parametrize(
        "decision", ["NEW", "UPDATE", "DUPLICATE", "STALE", "MONITOR", "REJECT"]
    )
    def test_every_decision_is_defined_in_the_prompt(self, repo_root: Path, decision: str) -> None:
        assert f"**{decision}**" in load_instructions(repo_root / "prompts")


def test_run_result_indexes_verdicts_by_candidate() -> None:
    run_id = "run_01a0ccd9-db83-7071-8105-654bf717eb96"
    event = make_verified()
    result = VerificationRunResult(
        run_id=run_id,
        verified=(event,),
        usage=ProviderUsage(run_id=run_id, provider="openai", stage="verification"),
    )

    assert result.decisions_by_id[event.candidate.candidate_id] is event
