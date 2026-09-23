"""Domain contracts: construction, validation, enums, dates, immutability."""

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from daily_digest.models import (
    BusinessLine,
    DigestRecord,
    DigestType,
    IntelligenceDomain,
    MarketObservation,
    ProviderUsage,
    RelevanceLevel,
    ResearchRun,
    RunStatus,
    SourceCheckStatus,
    SourceCoverage,
    SourceTier,
    SourceType,
    StoryStatus,
    VerificationDecision,
    new_research_run_id,
    new_story_event_id,
)
from tests.factories import (
    FIXED_EVENT_DATE,
    FIXED_NOW,
    make_candidate,
    make_digest_appearance,
    make_milestone,
    make_source,
    make_story,
    make_verified,
)


class TestEnumVocabularies:
    def test_verification_decisions_are_the_six_from_the_brief(self) -> None:
        assert {member.value for member in VerificationDecision} == {
            "NEW",
            "UPDATE",
            "DUPLICATE",
            "STALE",
            "MONITOR",
            "REJECT",
        }

    def test_story_status_is_a_separate_narrower_vocabulary(self) -> None:
        # A story is never "rejected" or "duplicate" - those describe evidence.
        assert {member.value for member in StoryStatus} == {"ACTIVE", "MONITORING", "CLOSED"}
        assert not {m.value for m in StoryStatus} & {"DUPLICATE", "REJECT", "STALE"}

    def test_ten_intelligence_domains(self) -> None:
        assert len(IntelligenceDomain) == 10

    def test_five_business_lines(self) -> None:
        assert len(BusinessLine) == 5

    def test_source_check_statuses_match_the_brief_plus_the_scoped_run_addition(self) -> None:
        # The four from brief section 8, plus NOT_ATTEMPTED for deliberately
        # scoped runs (ADR-0009).
        assert {m.value for m in SourceCheckStatus} == {
            "CHECKED",
            "NO_NEW_CONTENT",
            "SOURCE_FAILED",
            "SOURCE_UNAVAILABLE",
            "NOT_ATTEMPTED",
        }

    def test_invalid_enum_member_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make_story(current_status="ARCHIVED")

    def test_invalid_domain_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make_candidate(intelligence_domain="SPACE_LOGISTICS")


class TestSource:
    def test_valid_construction(self) -> None:
        source = make_source()

        assert source.publisher == "Example Shipping News"
        assert source.tier is SourceTier.TIER_2
        assert source.source_type is SourceType.TRADE_PRESS

    def test_publication_date_may_be_absent(self) -> None:
        # Not every source exposes one; the brief only asks that it be
        # retained where available.
        assert make_source(publication_date=None).publication_date is None

    def test_invalid_url_rejected(self) -> None:
        with pytest.raises(ValidationError, match="url"):
            make_source(url="not-a-url")

    def test_blank_title_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make_source(title="")

    def test_naive_retrieval_timestamp_rejected(self) -> None:
        with pytest.raises(ValidationError, match="timezone-aware"):
            make_source(retrieved_at=datetime(2026, 3, 1, 9, 0))

    def test_non_utc_timestamp_normalised_to_utc(self) -> None:
        gulf = timezone(timedelta(hours=4))
        source = make_source(retrieved_at=datetime(2026, 3, 1, 13, 0, tzinfo=gulf))

        assert source.retrieved_at == datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
        assert source.retrieved_at.tzinfo is UTC

    @pytest.mark.parametrize(
        ("left", "right", "same"),
        [
            ("https://e.com/a", "https://e.com/a/", True),
            ("https://e.com/a", "https://e.com/a#section", True),
            ("https://e.com/a", "https://e.com/a?id=2", False),
            ("https://e.com/a", "https://e.com/b", False),
        ],
    )
    def test_dedupe_key_normalisation(self, left: str, right: str, same: bool) -> None:
        assert (make_source(url=left).dedupe_key == make_source(url=right).dedupe_key) is same


class TestCandidateEvent:
    def test_valid_construction(self) -> None:
        candidate = make_candidate()

        assert candidate.event_type == "SERVICE_LAUNCH"
        assert candidate.sources

    def test_publication_and_event_dates_are_separate_fields(self) -> None:
        # The distinction the brief's section 6 depends on: recycled coverage
        # of an old event has a recent publication date and an old event date.
        candidate = make_candidate(
            publication_date=date(2026, 3, 1), possible_event_date=date(2025, 8, 14)
        )

        assert candidate.publication_date != candidate.possible_event_date

    def test_event_date_may_be_unknown(self) -> None:
        assert make_candidate(possible_event_date=None).possible_event_date is None

    def test_publication_date_may_be_unknown(self) -> None:
        # A search provider frequently does not expose one; extraction must
        # not be forced to invent a date or drop the result to satisfy the
        # schema.
        assert make_candidate(publication_date=None).publication_date is None

    def test_at_least_one_source_required(self) -> None:
        with pytest.raises(ValidationError, match="sources"):
            make_candidate(sources=())

    def test_blank_headline_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make_candidate(headline="")

    def test_unknown_field_rejected(self) -> None:
        with pytest.raises(ValidationError, match="sentiment"):
            make_candidate(sentiment="positive")

    def test_lowercase_event_type_rejected_by_shape(self) -> None:
        with pytest.raises(ValidationError, match="event_type"):
            make_candidate(event_type="service_launch")

    def test_future_event_date_allowed(self) -> None:
        # Announcements of future milestones are legitimate intelligence.
        assert make_candidate(possible_event_date=date(2030, 1, 1)).possible_event_date


class TestVerifiedEvent:
    def test_composes_the_candidate_verbatim(self) -> None:
        candidate = make_candidate()
        verified = make_verified(candidate=candidate)

        assert verified.candidate == candidate

    def test_update_requires_a_canonical_event_id(self) -> None:
        with pytest.raises(ValidationError, match="requires a canonical_event_id"):
            make_verified(decision=VerificationDecision.UPDATE, canonical_event_id=None)

    def test_duplicate_requires_a_canonical_event_id(self) -> None:
        with pytest.raises(ValidationError, match="requires a canonical_event_id"):
            make_verified(decision=VerificationDecision.DUPLICATE, canonical_event_id=None)

    def test_new_must_not_carry_a_canonical_event_id(self) -> None:
        with pytest.raises(ValidationError, match="must not carry"):
            make_verified(
                decision=VerificationDecision.NEW, canonical_event_id=new_story_event_id()
            )

    def test_update_with_canonical_id_accepted(self) -> None:
        event_id = new_story_event_id()
        verified = make_verified(decision=VerificationDecision.UPDATE, canonical_event_id=event_id)

        assert verified.canonical_event_id == event_id

    @pytest.mark.parametrize("decision", [VerificationDecision.REJECT, VerificationDecision.STALE])
    def test_reject_and_stale_need_no_canonical_id(self, decision: VerificationDecision) -> None:
        assert make_verified(decision=decision).canonical_event_id is None

    @pytest.mark.parametrize("confidence", [-0.1, 1.1])
    def test_confidence_outside_zero_to_one_rejected(self, confidence: float) -> None:
        with pytest.raises(ValidationError, match="confidence"):
            make_verified(confidence=confidence)

    def test_previous_and_new_state_are_free_text(self) -> None:
        verified = make_verified(previous_state="Announced only", new_state="Now operating")

        assert verified.previous_state == "Announced only"


class TestStoryEvent:
    def test_valid_construction(self) -> None:
        story = make_story()

        assert story.current_status is StoryStatus.ACTIVE
        assert story.milestones == ()

    def test_at_least_one_intelligence_domain_required(self) -> None:
        with pytest.raises(ValidationError, match="intelligence_domains"):
            make_story(intelligence_domains=())

    def test_last_material_update_cannot_precede_first_seen(self) -> None:
        with pytest.raises(ValidationError, match="cannot precede first_seen"):
            make_story(first_seen=FIXED_NOW, last_material_update=FIXED_NOW - timedelta(days=1))

    def test_blank_summary_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make_story(current_summary="")

    def test_is_frozen(self) -> None:
        story = make_story()

        with pytest.raises(ValidationError):
            story.current_summary = "changed"  # type: ignore[misc]

    def test_history_collections_are_tuples_not_lists(self) -> None:
        # Guards the real risk: story.milestones.append(...) mutating history
        # in memory without ever persisting it.
        story = make_story(milestones=(make_milestone(),))

        assert isinstance(story.milestones, tuple)
        assert isinstance(story.sources, tuple)
        assert isinstance(story.digest_appearances, tuple)
        assert not hasattr(story.milestones, "append")

    def test_round_trips_through_json(self) -> None:
        story = make_story(
            milestones=(make_milestone(),), digest_appearances=(make_digest_appearance(),)
        )

        assert type(story).model_validate_json(story.model_dump_json()) == story


class TestStoryMilestone:
    def test_occurrence_and_recording_times_are_separate(self) -> None:
        milestone = make_milestone(
            occurred_on=date(2025, 11, 1), recorded_at=datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
        )

        assert milestone.occurred_on == date(2025, 11, 1)
        assert milestone.recorded_at.date() == date(2026, 3, 1)

    def test_carries_the_decision_that_produced_it(self) -> None:
        milestone = make_milestone(decision=VerificationDecision.UPDATE)

        assert milestone.decision is VerificationDecision.UPDATE

    def test_blank_description_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make_milestone(description="")


class TestOperationalModels:
    def test_research_run(self) -> None:
        run = ResearchRun(
            run_id=new_research_run_id(), started_at=FIXED_NOW, status=RunStatus.RUNNING
        )

        assert run.completed_at is None

    def test_source_coverage_records_failure_explicitly(self) -> None:
        # A failed check must never be indistinguishable from success.
        coverage = SourceCoverage(
            run_id=new_research_run_id(),
            source_name="WAM",
            status=SourceCheckStatus.SOURCE_FAILED,
            checked_at=FIXED_NOW,
            failure_reason="connection timed out",
        )

        assert coverage.status is SourceCheckStatus.SOURCE_FAILED
        assert coverage.failure_reason == "connection timed out"
        assert coverage.items_found == 0

    def test_negative_items_found_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SourceCoverage(
                run_id=new_research_run_id(),
                source_name="WAM",
                status=SourceCheckStatus.CHECKED,
                checked_at=FIXED_NOW,
                items_found=-1,
            )

    def test_market_observation(self) -> None:
        observation = MarketObservation(
            indicator="SCFI",
            observation_date=FIXED_EVENT_DATE,
            current_value=1180.5,
            previous_value=1150.0,
            movement=30.5,
            unit="index",
            source=make_source(),
            retrieved_at=FIXED_NOW,
        )

        assert observation.previous_value == 1150.0

    def test_digest_record(self) -> None:
        record = DigestRecord(
            digest_id=make_digest_appearance().digest_id,
            digest_type=DigestType.WEEKLY,
            digest_date=date(2026, 3, 1),
            generated_at=FIXED_NOW,
            story_ids=(new_story_event_id(),),
        )

        assert record.digest_type is DigestType.WEEKLY

    def test_provider_usage_model_is_optional_for_search_providers(self) -> None:
        # A search provider has no model; a placeholder would pollute cost
        # reporting.
        usage = ProviderUsage(
            run_id=new_research_run_id(),
            provider="brave",
            stage="collection",
            search_requests=3,
        )

        assert usage.model is None

    def test_provider_usage_carries_every_field_the_brief_requires(self) -> None:
        usage = ProviderUsage(
            run_id=new_research_run_id(),
            provider="anthropic",
            model="placeholder-verification-model",
            stage="verification",
            input_tokens=1200,
            output_tokens=340,
            search_requests=0,
            retry_count=1,
            estimated_cost_usd=0.012,
            duration_seconds=2.4,
        )

        assert usage.input_tokens == 1200
        assert usage.retry_count == 1

    def test_negative_cost_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ProviderUsage(
                run_id=new_research_run_id(),
                provider="anthropic",
                model="m",
                stage="verification",
                estimated_cost_usd=-1.0,
            )

    def test_cached_tokens_and_model_calls_default_to_zero(self) -> None:
        usage = ProviderUsage(run_id=new_research_run_id(), provider="openai", stage="x")

        assert usage.cached_tokens == 0
        assert usage.model_calls == 0

    def test_cached_tokens_and_model_calls_are_independent_of_search_requests(self) -> None:
        # search_requests is collection's counter; a model-calling stage uses
        # model_calls instead, so the two must not be conflated.
        usage = ProviderUsage(
            run_id=new_research_run_id(),
            provider="openai",
            stage="candidate_extraction",
            model_calls=5,
            cached_tokens=120,
        )

        assert usage.model_calls == 5
        assert usage.cached_tokens == 120
        assert usage.search_requests == 0

    def test_negative_cached_tokens_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ProviderUsage(
                run_id=new_research_run_id(), provider="openai", stage="x", cached_tokens=-1
            )

    def test_negative_model_calls_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ProviderUsage(
                run_id=new_research_run_id(), provider="openai", stage="x", model_calls=-1
            )


class TestRelevance:
    def test_levels(self) -> None:
        assert {m.value for m in RelevanceLevel} == {"DIRECT", "INDIRECT", "CONTEXTUAL"}

    def test_rationale_required(self) -> None:
        from daily_digest.models import DPWorldRelevance

        with pytest.raises(ValidationError):
            DPWorldRelevance(level=RelevanceLevel.DIRECT, rationale="")
