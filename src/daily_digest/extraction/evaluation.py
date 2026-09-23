"""Load the labelled Shipping & Maritime extraction fixture and score a run.

Deliberately outside pytest: this calls a real model
(``python -m daily_digest.extraction.evaluate``). Everything here is pure
scoring logic over already-collected results, so it is directly unit-testable
without a live call - only the harness command itself needs one.
"""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from daily_digest.models.extraction import ExtractionDecision
from daily_digest.models.search import SearchResult


@dataclass(frozen=True)
class LabelledCase:
    """One hand-labelled evaluation example."""

    case_id: str
    category: str
    search_result: SearchResult
    expected_is_candidate: bool
    expected_event_type: str | None
    expected_entities: tuple[str, ...]
    expected_event_date: date | None


def load_cases(path: Path | str) -> tuple[LabelledCase, ...]:
    """Read the JSONL fixture into ``LabelledCase`` records."""
    cases: list[LabelledCase] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row: dict[str, Any] = json.loads(line)
        expected = row["expected"]
        cases.append(
            LabelledCase(
                case_id=row["id"],
                category=row["category"],
                search_result=SearchResult.model_validate(row["search_result"]),
                expected_is_candidate=expected["is_candidate"],
                expected_event_type=expected.get("event_type"),
                expected_entities=tuple(expected.get("entities", ())),
                expected_event_date=(
                    date.fromisoformat(expected["event_date"])
                    if expected.get("event_date")
                    else None
                ),
            )
        )
    return tuple(cases)


@dataclass(frozen=True)
class CaseOutcome:
    """One case's labelled expectation alongside what extraction produced."""

    case: LabelledCase
    decision: ExtractionDecision | None
    """``None`` when the call itself failed (a provider or schema error)."""

    error: str | None = None


@dataclass(frozen=True)
class EvaluationReport:
    """Raw counts and derived percentages for the four Milestone 3 gates."""

    total_cases: int
    schema_failures: int
    invalid_accepted_candidates: int

    expected_relevant: int
    recalled_relevant: int

    emitted_candidates: int
    correct_candidates: int

    event_type_checkable: int
    event_type_correct: int

    invented_dates: int

    @property
    def schema_reliability(self) -> float:
        accepted = self.emitted_candidates
        if accepted == 0:
            return 1.0
        return (accepted - self.invalid_accepted_candidates) / accepted

    @property
    def recall(self) -> float:
        if self.expected_relevant == 0:
            return 1.0
        return self.recalled_relevant / self.expected_relevant

    @property
    def precision(self) -> float:
        if self.emitted_candidates == 0:
            return 1.0
        return self.correct_candidates / self.emitted_candidates

    @property
    def event_type_accuracy(self) -> float:
        if self.event_type_checkable == 0:
            return 1.0
        return self.event_type_correct / self.event_type_checkable

    def as_dict(self) -> dict[str, Any]:
        return {
            "total_cases": self.total_cases,
            "schema_failures": self.schema_failures,
            "schema_reliability": {
                "accepted_candidates": self.emitted_candidates,
                "invalid_among_accepted": self.invalid_accepted_candidates,
                "rate": self.schema_reliability,
            },
            "relevant_event_recall": {
                "expected_relevant": self.expected_relevant,
                "recalled": self.recalled_relevant,
                "rate": self.recall,
                "gate": 0.90,
                "passed": self.recall >= 0.90,
            },
            "candidate_precision": {
                "emitted_candidates": self.emitted_candidates,
                "correct": self.correct_candidates,
                "rate": self.precision,
                "gate": 0.80,
                "passed": self.precision >= 0.80,
            },
            "event_type_accuracy": {
                "checkable": self.event_type_checkable,
                "correct": self.event_type_correct,
                "rate": self.event_type_accuracy,
                "gate": 0.85,
                "passed": self.event_type_accuracy >= 0.85,
            },
            "invented_dates": self.invented_dates,
        }


def score(outcomes: tuple[CaseOutcome, ...]) -> EvaluationReport:
    """Compute raw counts for every gate from a batch of case outcomes."""
    schema_failures = 0
    # Structurally always zero: a decision only carries a candidate once
    # CandidateEvent validation has already succeeded (see
    # ShippingExtractor._assemble_candidate). A validation failure produces no
    # decision at all - it is counted in schema_failures instead. Kept as an
    # explicit field rather than a bare constant so the report states the
    # guarantee plainly, instead of a percentage nobody can see how it holds.
    invalid_accepted = 0
    expected_relevant = recalled_relevant = 0
    emitted_candidates = correct_candidates = 0
    event_type_checkable = event_type_correct = 0
    invented_dates = 0

    for outcome in outcomes:
        case = outcome.case
        if case.expected_is_candidate:
            expected_relevant += 1

        if outcome.decision is None:
            # The call itself failed - a schema/provider failure, not a
            # relevance judgement. Counted separately, never as a false
            # negative dressed up as one.
            schema_failures += 1
            continue

        decision = outcome.decision
        if decision.is_candidate:
            emitted_candidates += 1
            if case.expected_is_candidate:
                correct_candidates += 1
                recalled_relevant += 1

            candidate = decision.candidate
            assert candidate is not None  # is_candidate=True guarantees this

            if case.expected_event_type is not None:
                event_type_checkable += 1
                if candidate.event_type == case.expected_event_type:
                    event_type_correct += 1

            if case.expected_event_date is None and candidate.possible_event_date is not None:
                invented_dates += 1

    return EvaluationReport(
        total_cases=len(outcomes),
        schema_failures=schema_failures,
        invalid_accepted_candidates=invalid_accepted,
        expected_relevant=expected_relevant,
        recalled_relevant=recalled_relevant,
        emitted_candidates=emitted_candidates,
        correct_candidates=correct_candidates,
        event_type_checkable=event_type_checkable,
        event_type_correct=event_type_correct,
        invented_dates=invented_dates,
    )
