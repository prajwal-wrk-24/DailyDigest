"""Load a labelled extraction fixture and score a run.

Deliberately outside pytest: this calls a real model
(``python -m daily_digest.extraction.evaluate``). Everything here is pure
scoring logic over already-collected results, so it is directly unit-testable
without a live call - only the harness command itself needs one.
"""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from daily_digest.models.events import CandidateEvent
from daily_digest.models.extraction import ExtractionDecision
from daily_digest.models.search import SearchResult

FailureStage = Literal["provider", "schema"]
"""Where a failed case broke down. ``"provider"``: the request never
returned a usable response (auth, rate limit, network/transient failure) -
purely an execution/connectivity signal, never a model-quality one.
``"schema"``: the provider *did* respond, but the content failed structured-
output or application (``CandidateEvent``) validation."""


@dataclass(frozen=True)
class ExpectedRelease:
    """The release facts a Macroeconomic & Trade Releases case is labelled with
    (Milestone 5.7). The stage is the case's ``event_type``."""

    indicator: str
    reference_period: str
    issuer: str | None = None
    """Scored only where labelled."""

    previous_stated: bool = False
    """Whether the result itself states any previous comparable value. Where
    it does not, any previous value returned is an invention."""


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
    expected_release: ExpectedRelease | None = None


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
                expected_release=(
                    ExpectedRelease(**expected["release"]) if expected.get("release") else None
                ),
            )
        )
    return tuple(cases)


@dataclass(frozen=True)
class CaseOutcome:
    """One case's labelled expectation alongside what extraction produced."""

    case: LabelledCase
    decision: ExtractionDecision | None
    """``None`` when the call itself failed - see ``failure_stage`` for why."""

    error: str | None = None
    failure_stage: FailureStage | None = None
    """Required (non-``None``) exactly when ``decision`` is ``None``."""

    def __post_init__(self) -> None:
        if self.decision is None and self.failure_stage is None:
            raise ValueError("failure_stage is required when decision is None")
        if self.decision is not None and self.failure_stage is not None:
            raise ValueError("failure_stage must be None when a decision was produced")


def case_rows(outcomes: tuple[CaseOutcome, ...]) -> list[dict[str, Any]]:
    """Each case's expectation beside what extraction produced, for the results file.

    Kept so a miss can be diagnosed from the run that produced it, rather than
    from a second, differently sampled run.
    """
    rows: list[dict[str, Any]] = []
    for outcome in outcomes:
        case, decision = outcome.case, outcome.decision
        candidate = decision.candidate if decision is not None else None
        rows.append(
            {
                "case_id": case.case_id,
                "category": case.category,
                "expected_is_candidate": case.expected_is_candidate,
                "expected_event_type": case.expected_event_type,
                "expected_event_date": (
                    case.expected_event_date.isoformat() if case.expected_event_date else None
                ),
                "is_candidate": decision.is_candidate if decision is not None else None,
                "event_type": candidate.event_type if candidate is not None else None,
                "event_date": (
                    candidate.possible_event_date.isoformat()
                    if candidate is not None and candidate.possible_event_date
                    else None
                ),
                "corridors": list(candidate.corridors) if candidate is not None else [],
                "error": outcome.error,
            }
        )
        # Release cases only, so every other domain's results file is unchanged.
        if case.expected_release is not None:
            release = candidate.release if candidate is not None else None
            rows[-1]["expected_release"] = {
                "indicator": case.expected_release.indicator,
                "reference_period": case.expected_release.reference_period,
                "issuer": case.expected_release.issuer,
                "previous_stated": case.expected_release.previous_stated,
            }
            rows[-1]["release"] = release.model_dump(mode="json") if release is not None else None
    return rows


def _rate_status(rate: float | None, *, gate: float) -> str:
    if rate is None:
        return "NOT_MEASURABLE"
    return "PASS" if rate >= gate else "FAIL"


@dataclass(frozen=True)
class EvaluationReport:
    """Raw counts and derived percentages for the four Milestone 3 gates.

    Every rate is ``float | None`` - ``None`` means ``NOT_MEASURABLE``: the
    denominator was zero, most commonly because the provider could not be
    reached at all. A ``NOT_MEASURABLE`` gate is never reported as passing;
    it is a distinct third state, not a silent 100%.
    """

    total_cases: int
    provider_failures: int
    """Connectivity/auth/rate-limit exhaustion - the request never returned
    a usable response. Not a model-quality signal."""
    schema_failures: int
    """The provider responded, but the content failed structured-output or
    ``CandidateEvent`` validation."""

    expected_relevant: int
    recalled_relevant: int

    emitted_candidates: int
    correct_candidates: int

    event_type_checkable: int
    event_type_correct: int

    invented_dates: int

    release_checkable: int = 0
    """Emitted candidates on cases labelled with release facts (Milestone 5.7).
    Zero for every other domain, whose report then carries no release section."""
    release_kind_correct: int = 0
    indicator_correct: int = 0
    period_correct: int = 0
    issuer_checkable: int = 0
    issuer_correct: int = 0
    invented_previous: int = 0
    """Figures carrying a previous value on a case whose result states none."""

    @property
    def successful_responses(self) -> int:
        """Cases where the provider executed the request and returned
        something to evaluate, whether or not it was schema-valid."""
        return self.total_cases - self.provider_failures

    @property
    def schema_valid_responses(self) -> int:
        """The population the quality gates are computed over: provider
        executed *and* the response validated end to end."""
        return self.successful_responses - self.schema_failures

    @property
    def schema_reliability(self) -> float | None:
        if self.successful_responses == 0:
            return None
        return self.schema_valid_responses / self.successful_responses

    @property
    def recall(self) -> float | None:
        if self.expected_relevant == 0:
            return None
        return self.recalled_relevant / self.expected_relevant

    @property
    def precision(self) -> float | None:
        if self.emitted_candidates == 0:
            return None
        return self.correct_candidates / self.emitted_candidates

    @property
    def event_type_accuracy(self) -> float | None:
        if self.event_type_checkable == 0:
            return None
        return self.event_type_correct / self.event_type_checkable

    @property
    def release_kind_accuracy(self) -> float | None:
        return (
            self.release_kind_correct / self.release_checkable if self.release_checkable else None
        )

    @property
    def indicator_accuracy(self) -> float | None:
        return self.indicator_correct / self.release_checkable if self.release_checkable else None

    @property
    def period_accuracy(self) -> float | None:
        return self.period_correct / self.release_checkable if self.release_checkable else None

    @property
    def issuer_accuracy(self) -> float | None:
        return self.issuer_correct / self.issuer_checkable if self.issuer_checkable else None

    def release_gates(self) -> dict[str, tuple[float | None, float]]:
        """The Milestone 5.7 release gates: name -> (rate, gate). Empty when the
        fixture labels no release."""
        if not self.release_checkable:
            return {}
        return {
            "release_kind_accuracy": (self.release_kind_accuracy, RELEASE_GATE),
            "indicator_accuracy": (self.indicator_accuracy, RELEASE_GATE),
            "reference_period_accuracy": (self.period_accuracy, RELEASE_GATE),
        }

    def release_gates_passed(self) -> bool:
        """Every release gate at or above its threshold, and no invented
        previous value. True when the fixture labels no release."""
        return self.invented_previous == 0 and all(
            rate is not None and rate >= gate for rate, gate in self.release_gates().values()
        )

    def as_dict(self) -> dict[str, Any]:
        payload = self._core_dict()
        if self.release_checkable:
            payload["release"] = {
                name: {"rate": rate, "gate": gate, "status": _rate_status(rate, gate=gate)}
                for name, (rate, gate) in self.release_gates().items()
            } | {
                "checkable": self.release_checkable,
                "issuer_accuracy": {
                    "checkable": self.issuer_checkable,
                    "correct": self.issuer_correct,
                    "rate": self.issuer_accuracy,
                },
                "invented_previous": self.invented_previous,
            }
        return payload

    def _core_dict(self) -> dict[str, Any]:
        return {
            "total_cases": self.total_cases,
            "provider_failures": self.provider_failures,
            "schema_failures": self.schema_failures,
            "successful_responses": self.successful_responses,
            "schema_valid_responses": self.schema_valid_responses,
            "schema_reliability": {
                "successful_responses": self.successful_responses,
                "schema_valid_responses": self.schema_valid_responses,
                "rate": self.schema_reliability,
                "status": _rate_status(self.schema_reliability, gate=1.0),
            },
            "relevant_event_recall": {
                "expected_relevant": self.expected_relevant,
                "recalled": self.recalled_relevant,
                "rate": self.recall,
                "gate": 0.90,
                "status": _rate_status(self.recall, gate=0.90),
                "passed": self.recall is not None and self.recall >= 0.90,
            },
            "candidate_precision": {
                "emitted_candidates": self.emitted_candidates,
                "correct": self.correct_candidates,
                "rate": self.precision,
                "gate": 0.80,
                "status": _rate_status(self.precision, gate=0.80),
                "passed": self.precision is not None and self.precision >= 0.80,
            },
            "event_type_accuracy": {
                "checkable": self.event_type_checkable,
                "correct": self.event_type_correct,
                "rate": self.event_type_accuracy,
                "gate": 0.85,
                "status": _rate_status(self.event_type_accuracy, gate=0.85),
                "passed": self.event_type_accuracy is not None and self.event_type_accuracy >= 0.85,
            },
            "invented_dates": self.invented_dates,
        }


RELEASE_GATE = 0.90
"""Release kind, indicator and reference-period accuracy gates (Milestone 5.7),
fixed before the first live run."""


def score(outcomes: tuple[CaseOutcome, ...]) -> EvaluationReport:
    """Compute raw counts for every gate from a batch of case outcomes.

    Quality-gate counters (``expected_relevant``, ``emitted_candidates``,
    ``event_type_checkable``, ...) are accumulated only over cases with an
    actual decision. A provider or schema failure means we genuinely do not
    know what the model would have judged for that case, so it is counted in
    ``provider_failures``/``schema_failures`` instead of silently becoming a
    false negative - that is what keeps "the provider could not be reached"
    from masquerading as "the model judged badly".
    """
    provider_failures = schema_failures = 0
    expected_relevant = recalled_relevant = 0
    emitted_candidates = correct_candidates = 0
    event_type_checkable = event_type_correct = 0
    invented_dates = 0
    release = {
        "checkable": 0,
        "kind": 0,
        "indicator": 0,
        "period": 0,
        "issuer_checkable": 0,
        "issuer": 0,
        "invented_previous": 0,
    }

    for outcome in outcomes:
        case = outcome.case

        if outcome.decision is None:
            if outcome.failure_stage == "provider":
                provider_failures += 1
            else:
                schema_failures += 1
            continue

        if case.expected_is_candidate:
            expected_relevant += 1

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

            if case.expected_is_candidate and case.expected_release is not None:
                _score_release(case, candidate, release)

    return EvaluationReport(
        total_cases=len(outcomes),
        provider_failures=provider_failures,
        schema_failures=schema_failures,
        expected_relevant=expected_relevant,
        recalled_relevant=recalled_relevant,
        emitted_candidates=emitted_candidates,
        correct_candidates=correct_candidates,
        event_type_checkable=event_type_checkable,
        event_type_correct=event_type_correct,
        invented_dates=invented_dates,
        release_checkable=release["checkable"],
        release_kind_correct=release["kind"],
        indicator_correct=release["indicator"],
        period_correct=release["period"],
        issuer_checkable=release["issuer_checkable"],
        issuer_correct=release["issuer"],
        invented_previous=release["invented_previous"],
    )


def _score_release(case: LabelledCase, candidate: CandidateEvent, counts: dict[str, int]) -> None:
    """Add one emitted release candidate's facts to the release counters. A
    candidate with no release facts is wrong on every one of them."""
    expected = case.expected_release
    assert expected is not None
    counts["checkable"] += 1
    if candidate.event_type == case.expected_event_type:
        counts["kind"] += 1
    if expected.issuer is not None:
        counts["issuer_checkable"] += 1
    actual = candidate.release
    if actual is None:
        return
    counts["indicator"] += int(actual.indicator_id == expected.indicator)
    counts["period"] += int(actual.reference_period == expected.reference_period)
    if expected.issuer is not None:
        counts["issuer"] += int(actual.issuer_id == expected.issuer)
    if not expected.previous_stated:
        counts["invented_previous"] += sum(
            1 for figure in actual.figures if figure.previous_value is not None
        )
