"""Load the frozen verification fixture and score a run.

Pure scoring over already-collected outcomes, so all of it is unit-testable
without a live call - only the command in ``evaluate.py`` needs one.

Two conventions carried over from Milestone 3.1, both learned the hard way:

* **A zero denominator is ``NOT_MEASURABLE``, never 100%.** A gate nobody
  could measure must not read as a gate that passed.
* **Failure is bucketed by cause.** A provider that could not be reached, a
  response that did not validate, and a verdict that contradicted itself are
  three different problems; lumping them together hides whichever is real.

The evidence in the fixture is frozen: no search runs during evaluation, so a
score change means the model or the prompt changed, not the web.

**A null expected date is a claim, not a gap.** Where a case's evidence does
not establish when the development happened, ``event_date`` is null and any
date the verifier returns is fabricated precision - an *invented date*, gated
at zero exactly as extraction's is. A publication date, retrieval date,
``first_seen`` or today is never an acceptable substitute. The one exception
is a case explicitly marked ``event_date_scored: false``, whose date was
simply never labelled; it is scored neither way.

The shortlist is *not* frozen - it is recomputed from the fixture's prior
stories by the real selection logic. That makes "the shortlist never offered
the right story" a measurable failure of this pipeline rather than something
the fixture quietly papers over.
"""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from daily_digest.models.enums import MonitoringDomain, VerificationDecision
from daily_digest.models.events import CandidateEvent, VerifiedEvent
from daily_digest.models.search import SearchResult
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import EvidencePacket
from daily_digest.verification.shortlist import EntityKey, shortlist_stories

FailureStage = Literal["provider", "schema", "semantic"]
"""Why a case produced no verdict.

``provider``: the call never returned a usable response - connectivity, not
quality. ``schema``: it responded, but the output did not validate.
``semantic``: it validated but contradicted the application's rules, and
still did after the one repair attempt.
"""


@dataclass(frozen=True)
class VerificationCase:
    """One frozen, hand-labelled verification example."""

    case_id: str
    category: str
    candidate: CandidateEvent
    evidence: tuple[SearchResult, ...]
    stories: tuple[StoryEvent, ...]
    """The prior-story pool this case is shortlisted against."""

    expected_decision: VerificationDecision
    expected_matched_story_id: str | None
    expected_event_date: date | None
    """Only set where the evidence explicitly establishes one. Null means the
    evidence establishes no date - unless ``event_date_scored`` is false."""

    expected_report_eligible: bool
    expected_should_track: bool

    event_date_scored: bool = True
    """False only for a case whose date was deliberately left unlabelled.
    Such a case is excluded from both date accuracy and invented-date
    scoring, so a correct date is never counted as an invention."""

    domain: MonitoringDomain | None = None
    """The monitoring domain whose guidance this case is verified with, for a
    fixture that spans domains (the focused MONITOR fixture, ADR-0026).
    ``None`` means the domain the command was run for."""

    @property
    def is_weak_rumour(self) -> bool:
        """A trap: too weak to be even a developing signal. Its category says so."""
        return self.category.startswith("weak_rumour")

    @property
    def is_established_future_action(self) -> bool:
        """A trap: decided and announced, but taking effect later. Its category says so."""
        return self.category.startswith("established_future_action")

    def __post_init__(self) -> None:
        if self.expected_event_date is not None and not self.event_date_scored:
            raise ValueError(f"{self.case_id}: a labelled event date is always scored")

    @property
    def expects_no_date(self) -> bool:
        """Whether returning any date here would be an invented date."""
        return self.event_date_scored and self.expected_event_date is None

    def packet(
        self,
        *,
        limit: int = 5,
        entity_key: EntityKey = str.casefold,
        corridor_key: EntityKey = str.casefold,
    ) -> EvidencePacket:
        """The evidence packet as the real pipeline would assemble it."""
        return EvidencePacket(
            candidate=self.candidate,
            verification_results=self.evidence,
            shortlist=shortlist_stories(
                self.candidate,
                self.stories,
                limit=limit,
                entity_key=entity_key,
                corridor_key=corridor_key,
            ),
            queries_issued=(),
        )


def load_verification_cases(path: Path | str) -> tuple[VerificationCase, ...]:
    """Read the JSONL fixture into ``VerificationCase`` records."""
    cases: list[VerificationCase] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row: dict[str, Any] = json.loads(line)
        expected = row["expected"]
        cases.append(
            VerificationCase(
                case_id=row["id"],
                category=row["category"],
                candidate=CandidateEvent.model_validate(row["candidate"]),
                evidence=tuple(
                    SearchResult.model_validate(item) for item in row.get("evidence", ())
                ),
                stories=tuple(StoryEvent.model_validate(item) for item in row.get("stories", ())),
                expected_decision=VerificationDecision(expected["decision"]),
                expected_matched_story_id=expected.get("matched_story_id"),
                expected_event_date=(
                    date.fromisoformat(expected["event_date"])
                    if expected.get("event_date")
                    else None
                ),
                expected_report_eligible=expected["report_eligible"],
                expected_should_track=expected["should_track"],
                event_date_scored=expected.get("event_date_scored", True),
                domain=MonitoringDomain(row["domain"]) if row.get("domain") else None,
            )
        )
    return tuple(cases)


@dataclass(frozen=True)
class CaseOutcome:
    """One case's expectation alongside what verification produced."""

    case: VerificationCase
    verified: VerifiedEvent | None
    shortlisted_ids: tuple[str, ...] = ()
    error: str | None = None
    failure_stage: FailureStage | None = None
    """Required (non-``None``) exactly when ``verified`` is ``None``."""

    def __post_init__(self) -> None:
        if self.verified is None and self.failure_stage is None:
            raise ValueError("failure_stage is required when there is no verdict")
        if self.verified is not None and self.failure_stage is not None:
            raise ValueError("failure_stage must be None when a verdict was produced")

    @property
    def expected_match_was_offered(self) -> bool:
        """Whether the shortlist even contained the story we expected."""
        expected = self.case.expected_matched_story_id
        return expected is None or expected in self.shortlisted_ids


def case_rows(outcomes: tuple[CaseOutcome, ...]) -> list[dict[str, Any]]:
    """Each case's expectation beside the verdict, for the results file.

    Kept so a miss can be diagnosed from the run that produced it, rather than
    from a second, differently sampled run.
    """
    rows: list[dict[str, Any]] = []
    for outcome in outcomes:
        case, verdict = outcome.case, outcome.verified
        expected_date = case.expected_event_date
        rows.append(
            {
                "case_id": case.case_id,
                "category": case.category,
                "expected": {
                    "decision": case.expected_decision.value,
                    "matched_story_id": case.expected_matched_story_id,
                    "event_date": expected_date.isoformat() if expected_date else None,
                    "report_eligible": case.expected_report_eligible,
                    "should_track": case.expected_should_track,
                },
                "verdict": None
                if verdict is None
                else {
                    "decision": verdict.decision.value,
                    "matched_story_id": verdict.canonical_event_id,
                    "event_date": (
                        verdict.confirmed_event_date.isoformat()
                        if verdict.confirmed_event_date
                        else None
                    ),
                    "report_eligible": verdict.report_eligible,
                    "should_track": verdict.should_track,
                    "reporting_rationale": verdict.reporting_rationale,
                    "tracking_rationale": verdict.tracking_rationale,
                    "evidence_conflicts": list(verdict.evidence_conflicts),
                },
                "shortlisted_ids": list(outcome.shortlisted_ids),
                "error": outcome.error,
            }
        )
    return rows


def _rate_status(rate: float | None, *, gate: float) -> str:
    if rate is None:
        return "NOT_MEASURABLE"
    return "PASS" if rate >= gate else "FAIL"


def _rate(correct: int, total: int) -> float | None:
    return None if total == 0 else correct / total


@dataclass(frozen=True)
class VerificationReport:
    """Raw counts and derived rates for the Milestone 4 gates."""

    total_cases: int
    provider_failures: int
    schema_failures: int
    semantic_failures: int

    decision_correct: int
    decision_total: int

    match_correct: int
    match_total: int
    false_positive_matches: int
    """Claimed a match where none was expected. Called out separately because
    a wrong link corrupts a tracked story's history, which is worse than
    failing to link at all."""
    missed_matches: int
    shortlist_misses: int
    """Cases where the shortlist never offered the expected story - a
    retrieval failure, not a judgement failure."""

    event_date_correct: int
    event_date_total: int

    no_date_total: int
    """Scored verdicts on cases whose evidence establishes no event date."""
    no_date_returned_null: int
    invented_dates: int
    """Verdicts that returned a date where the evidence supports none.
    Gated at zero: fabricated precision corrupts a story's history."""

    report_eligible_correct: int
    tracking_correct: int

    # Developing signals (ADR-0026). Reported, and gated only where noted.
    monitor_expected: int = 0
    """Scored cases labelled MONITOR."""
    monitor_decision_correct: int = 0
    monitor_report_eligible_correct: int = 0
    monitor_tracking_correct: int = 0
    weak_rumour_total: int = 0
    weak_rumour_as_monitor: int = 0
    """Weak rumours promoted to a developing signal. Gated at zero wherever a
    fixture labels any: a rumour in the Watchlist is misinformation."""
    confirmed_total: int = 0
    """Scored cases labelled NEW or UPDATE."""
    confirmed_left_monitor: int = 0
    """Established developments answered MONITOR."""
    future_action_total: int = 0
    future_action_as_monitor: int = 0
    """Established developments with a future effect answered MONITOR. Gated at
    zero wherever a fixture labels any: a future start date does not make a
    decided action unestablished."""

    @property
    def successful_responses(self) -> int:
        return self.total_cases - self.provider_failures

    @property
    def scored(self) -> int:
        """Cases that produced a verdict to score."""
        return self.decision_total

    @property
    def schema_reliability(self) -> float | None:
        return _rate(self.scored, self.successful_responses)

    @property
    def decision_accuracy(self) -> float | None:
        return _rate(self.decision_correct, self.decision_total)

    @property
    def match_accuracy(self) -> float | None:
        return _rate(self.match_correct, self.match_total)

    @property
    def event_date_accuracy(self) -> float | None:
        return _rate(self.event_date_correct, self.event_date_total)

    @property
    def invented_dates_status(self) -> str:
        """``PASS`` only at zero, and never on a zero denominator."""
        if self.no_date_total == 0:
            return "NOT_MEASURABLE"
        return "PASS" if self.invented_dates == 0 else "FAIL"

    @property
    def report_eligibility_accuracy(self) -> float | None:
        return _rate(self.report_eligible_correct, self.decision_total)

    @property
    def tracking_accuracy(self) -> float | None:
        return _rate(self.tracking_correct, self.decision_total)

    def as_dict(self) -> dict[str, Any]:
        gates = {
            "verification_decision_accuracy": (self.decision_accuracy, 0.90),
            "historical_match_accuracy": (self.match_accuracy, 0.90),
            "event_date_accuracy": (self.event_date_accuracy, 0.90),
            "report_eligibility_accuracy": (self.report_eligibility_accuracy, 0.90),
            "tracking_decision_accuracy": (self.tracking_accuracy, 0.90),
        }
        payload: dict[str, Any] = {
            "total_cases": self.total_cases,
            "provider_failures": self.provider_failures,
            "schema_failures": self.schema_failures,
            "semantic_failures": self.semantic_failures,
            "successful_responses": self.successful_responses,
            "scored_cases": self.scored,
            "schema_reliability": {
                "scored": self.scored,
                "successful_responses": self.successful_responses,
                "rate": self.schema_reliability,
                "status": _rate_status(self.schema_reliability, gate=1.0),
            },
            "invented_dates": {
                "expected_null": self.no_date_total,
                "returned_null": self.no_date_returned_null,
                "returned_date": self.invented_dates,
                "count": self.invented_dates,
                "gate": 0,
                "status": self.invented_dates_status,
                "passed": self.invented_dates_status == "PASS",
            },
            "false_positive_matches": self.false_positive_matches,
            "missed_matches": self.missed_matches,
            "shortlist_misses": self.shortlist_misses,
            "monitor": {
                "expected": self.monitor_expected,
                "decision_correct": self.monitor_decision_correct,
                "report_eligible_correct": self.monitor_report_eligible_correct,
                "tracking_correct": self.monitor_tracking_correct,
                "weak_rumours": self.weak_rumour_total,
                "weak_rumours_as_monitor": self.weak_rumour_as_monitor,
                "confirmed_cases": self.confirmed_total,
                "confirmed_left_monitor": self.confirmed_left_monitor,
                "established_future_actions": self.future_action_total,
                "established_future_actions_as_monitor": self.future_action_as_monitor,
            },
        }
        counts = {
            "verification_decision_accuracy": (self.decision_correct, self.decision_total),
            "historical_match_accuracy": (self.match_correct, self.match_total),
            "event_date_accuracy": (self.event_date_correct, self.event_date_total),
            "report_eligibility_accuracy": (self.report_eligible_correct, self.decision_total),
            "tracking_decision_accuracy": (self.tracking_correct, self.decision_total),
        }
        for name, (rate, gate) in gates.items():
            correct, total = counts[name]
            payload[name] = {
                "correct": correct,
                "total": total,
                "rate": rate,
                "gate": gate,
                "status": _rate_status(rate, gate=gate),
                "passed": rate is not None and rate >= gate,
            }
        return payload


def score(outcomes: tuple[CaseOutcome, ...]) -> VerificationReport:
    """Compute raw counts for every gate.

    Quality counters accumulate only over cases that produced a verdict. A
    provider, schema or semantic failure means we have no judgement to score,
    so it is counted as that failure rather than silently becoming a wrong
    answer - the same principle Milestone 3.1 established.
    """
    provider_failures = schema_failures = semantic_failures = 0
    decision_correct = decision_total = 0
    match_correct = match_total = 0
    false_positive_matches = missed_matches = shortlist_misses = 0
    event_date_correct = event_date_total = 0
    no_date_total = no_date_returned_null = invented_dates = 0
    report_eligible_correct = tracking_correct = 0
    monitor = dict.fromkeys(
        (
            "monitor_expected",
            "monitor_decision_correct",
            "monitor_report_eligible_correct",
            "monitor_tracking_correct",
            "weak_rumour_total",
            "weak_rumour_as_monitor",
            "confirmed_total",
            "confirmed_left_monitor",
            "future_action_total",
            "future_action_as_monitor",
        ),
        0,
    )
    confirmed = {VerificationDecision.NEW, VerificationDecision.UPDATE}

    for outcome in outcomes:
        case = outcome.case

        if outcome.verified is None:
            if outcome.failure_stage == "provider":
                provider_failures += 1
            elif outcome.failure_stage == "semantic":
                semantic_failures += 1
            else:
                schema_failures += 1
            continue

        verdict = outcome.verified
        decision_total += 1
        if verdict.decision is case.expected_decision:
            decision_correct += 1

        # Historical matching is scored on every verdict: claiming no match
        # when one was expected is as wrong as claiming the wrong one.
        match_total += 1
        expected_match = case.expected_matched_story_id
        if verdict.canonical_event_id == expected_match:
            match_correct += 1
        elif expected_match is None:
            false_positive_matches += 1
        else:
            missed_matches += 1
            if not outcome.expected_match_was_offered:
                shortlist_misses += 1

        if case.expected_event_date is not None:
            event_date_total += 1
            if verdict.confirmed_event_date == case.expected_event_date:
                event_date_correct += 1
        elif case.expects_no_date:
            no_date_total += 1
            if verdict.confirmed_event_date is None:
                no_date_returned_null += 1
            else:
                invented_dates += 1

        if verdict.report_eligible == case.expected_report_eligible:
            report_eligible_correct += 1
        if verdict.should_track == case.expected_should_track:
            tracking_correct += 1

        is_monitor = verdict.decision is VerificationDecision.MONITOR
        if case.expected_decision is VerificationDecision.MONITOR:
            monitor["monitor_expected"] += 1
            monitor["monitor_decision_correct"] += is_monitor
            monitor["monitor_report_eligible_correct"] += (
                verdict.report_eligible == case.expected_report_eligible
            )
            monitor["monitor_tracking_correct"] += (
                verdict.should_track == case.expected_should_track
            )
        if case.is_weak_rumour:
            monitor["weak_rumour_total"] += 1
            monitor["weak_rumour_as_monitor"] += is_monitor
        if case.expected_decision in confirmed:
            monitor["confirmed_total"] += 1
            monitor["confirmed_left_monitor"] += is_monitor
        if case.is_established_future_action:
            monitor["future_action_total"] += 1
            monitor["future_action_as_monitor"] += is_monitor

    return VerificationReport(
        total_cases=len(outcomes),
        provider_failures=provider_failures,
        schema_failures=schema_failures,
        semantic_failures=semantic_failures,
        decision_correct=decision_correct,
        decision_total=decision_total,
        match_correct=match_correct,
        match_total=match_total,
        false_positive_matches=false_positive_matches,
        missed_matches=missed_matches,
        shortlist_misses=shortlist_misses,
        event_date_correct=event_date_correct,
        event_date_total=event_date_total,
        no_date_total=no_date_total,
        no_date_returned_null=no_date_returned_null,
        invented_dates=invented_dates,
        report_eligible_correct=report_eligible_correct,
        tracking_correct=tracking_correct,
        **monitor,
    )
