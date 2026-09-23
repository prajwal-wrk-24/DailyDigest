"""Evaluation scoring: pure logic, fully testable without a live model call."""

import json
from datetime import date
from pathlib import Path

from daily_digest.extraction.evaluation import CaseOutcome, LabelledCase, load_cases, score
from daily_digest.models.extraction import ExtractionDecision
from tests.factories import make_candidate
from tests.factories_extraction import make_search_result


def make_case(**overrides: object) -> LabelledCase:
    fields: dict[str, object] = {
        "case_id": "case-x",
        "category": "test",
        "search_result": make_search_result(),
        "expected_is_candidate": True,
        "expected_event_type": "SERVICE_LAUNCH",
        "expected_entities": ("Maersk",),
        "expected_event_date": date(2026, 2, 24),
    }
    return LabelledCase(**(fields | overrides))  # type: ignore[arg-type]


class TestLoadCases:
    def test_loads_the_real_shipped_fixture(self) -> None:
        cases = load_cases("evals/cases/shipping_extraction_v1.jsonl")

        assert len(cases) == 26
        assert all(case.case_id for case in cases)

    def test_expected_event_date_parses_when_present(self) -> None:
        cases = load_cases("evals/cases/shipping_extraction_v1.jsonl")
        service_launch = next(c for c in cases if c.case_id == "case-01-service-launch")

        assert service_launch.expected_event_date == date(2026, 3, 15)

    def test_expected_event_date_is_none_when_absent(self) -> None:
        cases = load_cases("evals/cases/shipping_extraction_v1.jsonl")
        no_date_case = next(c for c in cases if c.case_id == "case-04-port-call-removal")

        assert no_date_case.expected_event_date is None

    def test_every_shipped_case_has_a_category(self) -> None:
        cases = load_cases("evals/cases/shipping_extraction_v1.jsonl")

        assert all(case.category for case in cases)

    def test_relevant_and_irrelevant_cases_are_both_present(self) -> None:
        cases = load_cases("evals/cases/shipping_extraction_v1.jsonl")

        assert any(c.expected_is_candidate for c in cases)
        assert any(not c.expected_is_candidate for c in cases)

    def test_blank_lines_are_ignored(self, tmp_path: Path) -> None:
        row = {
            "id": "c1",
            "category": "test",
            "search_result": {
                "title": "t",
                "url": "https://e.com/a",
                "retrieved_at": "2026-03-01T09:00:00Z",
                "provider": "brave",
                "query_id": "q",
            },
            "expected": {"is_candidate": True},
        }
        path = tmp_path / "fixture.jsonl"
        path.write_text(f"\n{json.dumps(row)}\n\n\n", encoding="utf-8")

        cases = load_cases(path)

        assert len(cases) == 1


class TestScoreRecall:
    def test_a_matched_candidate_counts_as_recalled(self) -> None:
        case = make_case(expected_is_candidate=True)
        decision = ExtractionDecision(
            query_id="q", is_candidate=True, candidate=make_candidate(event_type="SERVICE_LAUNCH")
        )

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.recall == 1.0
        assert report.recalled_relevant == 1

    def test_a_missed_relevant_case_is_not_recalled(self) -> None:
        case = make_case(expected_is_candidate=True)
        decision = ExtractionDecision(query_id="q", is_candidate=False)

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.recall == 0.0

    def test_a_failed_call_on_a_relevant_case_is_not_recalled(self) -> None:
        case = make_case(expected_is_candidate=True)

        report = score((CaseOutcome(case=case, decision=None, error="boom"),))

        assert report.recall == 0.0
        assert report.schema_failures == 1

    def test_recall_with_no_relevant_cases_is_reported_as_perfect(self) -> None:
        case = make_case(expected_is_candidate=False)
        decision = ExtractionDecision(query_id="q", is_candidate=False)

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.recall == 1.0
        assert report.expected_relevant == 0


class TestScorePrecision:
    def test_a_correct_candidate_counts_toward_precision(self) -> None:
        case = make_case(expected_is_candidate=True)
        decision = ExtractionDecision(query_id="q", is_candidate=True, candidate=make_candidate())

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.precision == 1.0

    def test_a_false_positive_lowers_precision(self) -> None:
        irrelevant_case = make_case(expected_is_candidate=False)
        false_positive = ExtractionDecision(
            query_id="q", is_candidate=True, candidate=make_candidate()
        )

        report = score((CaseOutcome(case=irrelevant_case, decision=false_positive),))

        assert report.precision == 0.0
        assert report.emitted_candidates == 1

    def test_precision_with_no_emitted_candidates_is_reported_as_perfect(self) -> None:
        case = make_case(expected_is_candidate=True)
        decision = ExtractionDecision(query_id="q", is_candidate=False)

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.precision == 1.0
        assert report.emitted_candidates == 0


class TestScoreEventTypeAccuracy:
    def test_correct_event_type_counts(self) -> None:
        case = make_case(expected_is_candidate=True, expected_event_type="SERVICE_LAUNCH")
        decision = ExtractionDecision(
            query_id="q", is_candidate=True, candidate=make_candidate(event_type="SERVICE_LAUNCH")
        )

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.event_type_accuracy == 1.0
        assert report.event_type_checkable == 1

    def test_wrong_event_type_is_counted_but_not_correct(self) -> None:
        case = make_case(expected_is_candidate=True, expected_event_type="SERVICE_LAUNCH")
        decision = ExtractionDecision(
            query_id="q", is_candidate=True, candidate=make_candidate(event_type="BLANK_SAILING")
        )

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.event_type_accuracy == 0.0
        assert report.event_type_checkable == 1

    def test_cases_with_no_expected_event_type_are_not_checkable(self) -> None:
        case = make_case(expected_is_candidate=False, expected_event_type=None)
        decision = ExtractionDecision(query_id="q", is_candidate=False)

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.event_type_checkable == 0
        assert report.event_type_accuracy == 1.0


class TestInventedDates:
    def test_a_date_where_none_was_expected_is_flagged(self) -> None:
        case = make_case(expected_is_candidate=True, expected_event_date=None)
        decision = ExtractionDecision(
            query_id="q",
            is_candidate=True,
            candidate=make_candidate(possible_event_date=date(2026, 5, 1)),
        )

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.invented_dates == 1

    def test_no_date_when_none_was_expected_is_not_flagged(self) -> None:
        case = make_case(expected_is_candidate=True, expected_event_date=None)
        decision = ExtractionDecision(
            query_id="q", is_candidate=True, candidate=make_candidate(possible_event_date=None)
        )

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.invented_dates == 0

    def test_a_date_matching_expectation_is_not_flagged(self) -> None:
        case = make_case(expected_is_candidate=True, expected_event_date=date(2026, 2, 24))
        decision = ExtractionDecision(
            query_id="q",
            is_candidate=True,
            candidate=make_candidate(possible_event_date=date(2026, 2, 24)),
        )

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.invented_dates == 0


class TestSchemaReliability:
    def test_is_perfect_by_construction(self) -> None:
        # A decision only ever carries a candidate once CandidateEvent
        # validation has already succeeded - invalid_accepted_candidates is
        # structurally always zero.
        case = make_case()
        decision = ExtractionDecision(query_id="q", is_candidate=True, candidate=make_candidate())

        report = score((CaseOutcome(case=case, decision=decision),))

        assert report.schema_reliability == 1.0
        assert report.invalid_accepted_candidates == 0

    def test_reported_as_dict_carries_all_gates(self) -> None:
        case = make_case()
        decision = ExtractionDecision(query_id="q", is_candidate=True, candidate=make_candidate())

        report = score((CaseOutcome(case=case, decision=decision),))
        as_dict = report.as_dict()

        assert "relevant_event_recall" in as_dict
        assert "candidate_precision" in as_dict
        assert "event_type_accuracy" in as_dict
        assert as_dict["relevant_event_recall"]["gate"] == 0.90
