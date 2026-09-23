"""Verification evaluation scoring: pure logic, no live call needed.

Two behaviours matter most and are tested hardest: a failure is never scored
as a wrong answer, and a zero denominator is ``NOT_MEASURABLE`` rather than a
silent pass.
"""

import json
from datetime import date
from pathlib import Path

import pytest

from daily_digest.models.enums import VerificationDecision
from daily_digest.verification.evaluation import (
    CaseOutcome,
    VerificationCase,
    load_verification_cases,
    score,
)
from tests.factories import make_candidate, make_story, make_verified

FIXTURE = "evals/cases/shipping_verification_v2.jsonl"


def make_case(**overrides: object) -> VerificationCase:
    fields: dict[str, object] = {
        "case_id": "vcase-x",
        "category": "test",
        "candidate": make_candidate(),
        "evidence": (),
        "stories": (),
        "expected_decision": VerificationDecision.NEW,
        "expected_matched_story_id": None,
        "expected_event_date": None,
        "expected_report_eligible": True,
        "expected_should_track": True,
    }
    return VerificationCase(**(fields | overrides))  # type: ignore[arg-type]


class TestTheShippedFixture:
    def test_it_loads(self) -> None:
        assert len(load_verification_cases(FIXTURE)) == 28

    def test_every_decision_is_represented(self) -> None:
        decisions = {case.expected_decision for case in load_verification_cases(FIXTURE)}

        assert decisions == set(VerificationDecision)

    def test_stale_is_tested_by_more_than_one_pattern(self) -> None:
        stale = [
            case
            for case in load_verification_cases(FIXTURE)
            if case.expected_decision is VerificationDecision.STALE
        ]

        assert len({case.category for case in stale}) >= 2

    def test_it_asserts_absent_dates_as_well_as_present_ones(self) -> None:
        # Without both, either date accuracy or invented dates is unmeasurable.
        cases = load_verification_cases(FIXTURE)

        assert any(case.expected_event_date is not None for case in cases)
        assert any(case.expects_no_date for case in cases)

    def test_it_covers_matched_and_unmatched_cases(self) -> None:
        cases = load_verification_cases(FIXTURE)

        assert any(case.expected_matched_story_id for case in cases)
        assert any(case.expected_matched_story_id is None for case in cases)

    def test_it_separates_reporting_from_tracking(self) -> None:
        # Both asymmetric combinations must be present, or the fixture cannot
        # tell the two decisions apart.
        cases = load_verification_cases(FIXTURE)

        assert any(c.expected_report_eligible and not c.expected_should_track for c in cases)
        assert any(not c.expected_report_eligible and c.expected_should_track for c in cases)

    def test_every_expected_match_is_reachable_through_the_shortlist(self) -> None:
        # Otherwise the fixture would be testing the shortlist's blind spots
        # rather than the verifier's judgement.
        for case in load_verification_cases(FIXTURE):
            if case.expected_matched_story_id is None:
                continue
            assert case.expected_matched_story_id in case.packet().shortlist_ids, case.case_id

    def test_the_evidence_is_frozen_in_the_file(self) -> None:
        cases = load_verification_cases(FIXTURE)

        assert any(case.evidence for case in cases)

    def test_blank_lines_are_ignored(self, tmp_path: Path) -> None:
        source = Path(FIXTURE).read_text(encoding="utf-8")
        padded = tmp_path / "fixture.jsonl"
        padded.write_text(f"\n{source}\n\n", encoding="utf-8")

        assert len(load_verification_cases(padded)) == 28


class TestOutcomeInvariant:
    def test_a_missing_verdict_requires_a_failure_stage(self) -> None:
        with pytest.raises(ValueError, match="failure_stage is required"):
            CaseOutcome(case=make_case(), verified=None)

    def test_a_verdict_forbids_a_failure_stage(self) -> None:
        with pytest.raises(ValueError, match="must be None"):
            CaseOutcome(case=make_case(), verified=make_verified(), failure_stage="provider")


class TestScoring:
    def test_a_correct_verdict_scores_across_every_gate(self) -> None:
        case = make_case(expected_event_date=date(2026, 2, 24))
        verdict = make_verified(
            decision=VerificationDecision.NEW,
            confirmed_event_date=date(2026, 2, 24),
            report_eligible=True,
            should_track=True,
        )

        report = score((CaseOutcome(case=case, verified=verdict),))

        assert report.decision_accuracy == 1.0
        assert report.match_accuracy == 1.0
        assert report.event_date_accuracy == 1.0
        assert report.report_eligibility_accuracy == 1.0
        assert report.tracking_accuracy == 1.0

    def test_a_wrong_decision_is_counted(self) -> None:
        case = make_case(expected_decision=VerificationDecision.DUPLICATE)
        verdict = make_verified(decision=VerificationDecision.NEW)

        assert score((CaseOutcome(case=case, verified=verdict),)).decision_accuracy == 0.0

    def test_a_false_positive_match_is_reported_separately(self) -> None:
        # Linking to the wrong story corrupts a tracked history, so it is
        # called out rather than folded into one accuracy number.
        story = make_story()
        case = make_case(expected_matched_story_id=None)
        verdict = make_verified(
            decision=VerificationDecision.DUPLICATE, canonical_event_id=story.event_id
        )

        report = score(
            (CaseOutcome(case=case, verified=verdict, shortlisted_ids=(story.event_id,)),)
        )

        assert report.false_positive_matches == 1
        assert report.missed_matches == 0
        assert report.match_accuracy == 0.0

    def test_a_missed_match_is_reported_separately(self) -> None:
        story = make_story()
        case = make_case(expected_matched_story_id=story.event_id)
        verdict = make_verified(decision=VerificationDecision.NEW)

        report = score(
            (CaseOutcome(case=case, verified=verdict, shortlisted_ids=(story.event_id,)),)
        )

        assert report.missed_matches == 1
        assert report.false_positive_matches == 0
        assert report.shortlist_misses == 0

    def test_a_match_the_shortlist_never_offered_is_attributed_to_retrieval(self) -> None:
        story = make_story()
        case = make_case(expected_matched_story_id=story.event_id)
        verdict = make_verified(decision=VerificationDecision.NEW)

        report = score((CaseOutcome(case=case, verified=verdict, shortlisted_ids=()),))

        assert report.missed_matches == 1
        assert report.shortlist_misses == 1

    def test_date_accuracy_is_scored_only_where_a_date_is_labelled(self) -> None:
        case = make_case(expected_event_date=None)
        verdict = make_verified(confirmed_event_date=None)

        report = score((CaseOutcome(case=case, verified=verdict),))

        assert report.event_date_total == 0
        assert report.event_date_accuracy is None


class TestInventedDates:
    def test_a_date_where_the_evidence_supports_none_is_invented(self) -> None:
        # Fabricated precision: whatever the date's origin - publication,
        # retrieval, today - the evidence does not establish it.
        case = make_case(expected_event_date=None)
        verdict = make_verified(confirmed_event_date=date(2026, 3, 18))

        report = score((CaseOutcome(case=case, verified=verdict),))

        assert report.no_date_total == 1
        assert report.no_date_returned_null == 0
        assert report.invented_dates == 1
        assert report.invented_dates_status == "FAIL"

    def test_returning_null_where_no_date_is_supported_passes(self) -> None:
        case = make_case(expected_event_date=None)
        verdict = make_verified(confirmed_event_date=None)

        report = score((CaseOutcome(case=case, verified=verdict),))

        assert report.no_date_total == 1
        assert report.no_date_returned_null == 1
        assert report.invented_dates == 0
        assert report.invented_dates_status == "PASS"

    def test_a_wrong_date_on_a_labelled_case_is_inaccurate_not_invented(self) -> None:
        # Different failures: one date was supported and missed, the other
        # was never supported at all.
        case = make_case(expected_event_date=date(2026, 3, 15))
        verdict = make_verified(confirmed_event_date=date(2026, 3, 18))

        report = score((CaseOutcome(case=case, verified=verdict),))

        assert report.event_date_accuracy == 0.0
        assert report.no_date_total == 0
        assert report.invented_dates == 0

    def test_an_unlabelled_case_is_scored_neither_way(self) -> None:
        # A correct date on a case nobody labelled must not read as invented.
        case = make_case(expected_event_date=None, event_date_scored=False)
        verdict = make_verified(confirmed_event_date=date(2026, 3, 15))

        report = score((CaseOutcome(case=case, verified=verdict),))

        assert report.event_date_total == 0
        assert report.no_date_total == 0
        assert report.invented_dates == 0

    def test_a_labelled_date_cannot_be_marked_unscored(self) -> None:
        with pytest.raises(ValueError, match="always scored"):
            make_case(expected_event_date=date(2026, 3, 15), event_date_scored=False)

    def test_a_failed_case_is_not_counted(self) -> None:
        failed = CaseOutcome(case=make_case(), verified=None, failure_stage="semantic")

        report = score((failed,))

        assert report.no_date_total == 0
        assert report.invented_dates_status == "NOT_MEASURABLE"

    def test_the_report_carries_every_count(self) -> None:
        cases = (
            CaseOutcome(case=make_case(), verified=make_verified(confirmed_event_date=None)),
            CaseOutcome(
                case=make_case(), verified=make_verified(confirmed_event_date=date(2026, 3, 1))
            ),
        )

        invented = score(cases).as_dict()["invented_dates"]

        assert invented == {
            "expected_null": 2,
            "returned_null": 1,
            "returned_date": 1,
            "count": 1,
            "gate": 0,
            "status": "FAIL",
            "passed": False,
        }

    def test_the_loader_reads_the_unscored_marker(self, tmp_path: Path) -> None:
        rows = [json.loads(line) for line in Path(FIXTURE).read_text().splitlines() if line]
        row = next(r for r in rows if r["expected"]["event_date"] is None)
        row["expected"]["event_date_scored"] = False
        path = tmp_path / "one.jsonl"
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")

        (case,) = load_verification_cases(path)

        assert case.event_date_scored is False
        assert case.expects_no_date is False


class TestFailuresAreNotWrongAnswers:
    @pytest.mark.parametrize(
        ("stage", "attribute"),
        [
            ("provider", "provider_failures"),
            ("schema", "schema_failures"),
            ("semantic", "semantic_failures"),
        ],
    )
    def test_each_failure_lands_in_its_own_bucket(self, stage: str, attribute: str) -> None:
        report = score(
            (
                CaseOutcome(
                    case=make_case(),
                    verified=None,
                    failure_stage=stage,  # type: ignore[arg-type]
                    error="boom",
                ),
            )
        )

        assert getattr(report, attribute) == 1
        assert report.decision_total == 0

    def test_a_failure_never_counts_as_a_wrong_decision(self) -> None:
        report = score((CaseOutcome(case=make_case(), verified=None, failure_stage="provider"),))

        assert report.decision_accuracy is None

    def test_a_provider_failure_does_not_lower_schema_reliability(self) -> None:
        good = CaseOutcome(case=make_case(), verified=make_verified())
        failed = CaseOutcome(case=make_case(), verified=None, failure_stage="provider")

        report = score((good, failed))

        assert report.successful_responses == 1
        assert report.schema_reliability == 1.0

    def test_a_semantic_failure_does_lower_schema_reliability(self) -> None:
        # The provider answered; the answer was unusable.
        good = CaseOutcome(case=make_case(), verified=make_verified())
        contradictory = CaseOutcome(case=make_case(), verified=None, failure_stage="semantic")

        report = score((good, contradictory))

        assert report.successful_responses == 2
        assert report.schema_reliability == 0.5


class TestNotMeasurable:
    def test_every_gate_is_not_measurable_when_nothing_scored(self) -> None:
        report = score((CaseOutcome(case=make_case(), verified=None, failure_stage="provider"),))

        assert report.decision_accuracy is None
        assert report.match_accuracy is None
        assert report.event_date_accuracy is None
        assert report.report_eligibility_accuracy is None
        assert report.tracking_accuracy is None
        assert report.schema_reliability is None

    def test_not_measurable_never_reads_as_passing(self) -> None:
        report = score((CaseOutcome(case=make_case(), verified=None, failure_stage="provider"),))
        as_dict = report.as_dict()

        for gate in (
            "verification_decision_accuracy",
            "historical_match_accuracy",
            "event_date_accuracy",
            "report_eligibility_accuracy",
            "tracking_decision_accuracy",
        ):
            assert as_dict[gate]["status"] == "NOT_MEASURABLE"
            assert as_dict[gate]["passed"] is False
            assert as_dict[gate]["rate"] is None
        assert as_dict["invented_dates"]["status"] == "NOT_MEASURABLE"
        assert as_dict["invented_dates"]["passed"] is False

    def test_the_report_carries_raw_counts_alongside_rates(self) -> None:
        case = make_case(expected_event_date=date(2026, 2, 24))
        verdict = make_verified(confirmed_event_date=date(2026, 2, 24))

        as_dict = score((CaseOutcome(case=case, verified=verdict),)).as_dict()

        assert as_dict["verification_decision_accuracy"]["correct"] == 1
        assert as_dict["verification_decision_accuracy"]["total"] == 1
        assert as_dict["verification_decision_accuracy"]["passed"] is True
