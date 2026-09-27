"""The frozen end-to-end scenario: what is replayed, and what must result.

A scenario is a sequence of runs on one simulated timeline. Each run is one
monitoring domain's pass at a fixed moment, and freezes only what would cross
the network:

* the search results collection returned;
* each result's extraction answer (a candidate, or not);
* per development, the verification evidence search returned and the
  verifier's answer, whose matched story is a **story key** - the harness
  resolves it to the id the mutation layer minted earlier in the same run, so
  a story the historical shortlist failed to offer fails verification exactly
  as it would in production.

Everything else - canonical-URL dedup, candidate assembly, consolidation, the
shortlist, evidence packets, the verifier's validation, mutation plans, the
CREATE-collision preflight, the Story Ledger and both digests - is the real
code, run on one scratch ledger across the whole timeline (Milestone 8,
ADR-0028).

The expectations beside the frozen inputs are objective only: story identity,
lifecycle, routing, eligibility, windows, state and provenance. Nothing here
scores editorial choice.
"""

import json
from datetime import date
from pathlib import Path
from typing import Final

from pydantic import Field, model_validator

from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.digest import DigestSection, DigestStatus, ExclusionReason
from daily_digest.models.enums import (
    BusinessLine,
    IntelligenceDomain,
    MonitoringDomain,
    ReleaseKind,
    StoryStatus,
    VerificationDecision,
)
from daily_digest.models.search import canonical_url
from daily_digest.models.verification import MutationAction
from daily_digest.models.weekly import StoryLifecycle, WeeklySection
from daily_digest.verification.schema import VerificationOutcome

DEFAULT_SCENARIO: Final = Path("evals/cases/e2e_week_v1.json")


class FrozenFigure(DomainModel):
    measure: str
    value: float
    previous_value: float | None = None
    previous_period: str | None = None


class FrozenRelease(DomainModel):
    indicator: str
    issuer: str
    reference_period: str
    figures: tuple[FrozenFigure, ...] = ()


class FrozenExtraction(DomainModel):
    """The extraction model's answer for one result that is a candidate."""

    headline: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    possible_event_date: date | None = None
    entities: tuple[str, ...] = ()
    countries: tuple[str, ...] = ()
    business_lines: tuple[BusinessLine, ...] = ()
    event_type: str = Field(min_length=1)
    corridors: tuple[str, ...] = ()
    reason_for_candidate: str = "A concrete development in this domain's scope."
    release: FrozenRelease | None = None

    def outcome(self, *, with_release: bool) -> dict[str, object]:
        """The model's structured answer, as the provider would parse it."""
        payload: dict[str, object] = {
            "is_candidate": True,
            "headline": self.headline,
            "summary": self.summary,
            "possible_event_date": (
                self.possible_event_date.isoformat() if self.possible_event_date else None
            ),
            "entities": list(self.entities),
            "countries": list(self.countries),
            "business_lines": [str(b) for b in self.business_lines],
            "event_type": self.event_type,
            "corridors": list(self.corridors),
            "reason_for_candidate": self.reason_for_candidate,
        }
        if with_release:
            payload["release"] = (
                json.loads(self.release.model_dump_json()) if self.release is not None else None
            )
        return payload


def not_a_candidate(*, with_release: bool) -> dict[str, object]:
    """A complete, valid "not a candidate" answer."""
    payload: dict[str, object] = {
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
    if with_release:
        payload["release"] = None
    return payload


class FrozenResult(DomainModel):
    """One search result collection returned, and what extraction answered."""

    key: str = Field(min_length=1)
    query_id: str = Field(min_length=1)
    url: str = Field(min_length=1)
    title: str = Field(min_length=1)
    publisher: str = Field(min_length=1)
    snippet: str = ""
    publication_date: date | None = None
    extraction: FrozenExtraction | None = None
    """``None`` means the extraction model answered "not a candidate"."""


class FrozenEvidence(DomainModel):
    """One verification-search result for a development."""

    url: str = Field(min_length=1)
    title: str = Field(min_length=1)
    publisher: str = Field(min_length=1)
    snippet: str = ""
    publication_date: date | None = None


class FrozenVerdict(DomainModel):
    """The verifier's answer, with the matched story named by key."""

    decision: VerificationDecision
    matches: str | None = None
    """The expected story's key; resolved to its minted id at run time."""

    confirmed_event_date: date | None = None
    confidence: float = 0.9
    material_change: bool | None = None
    """Defaults to true for UPDATE and for a MONITOR on a matched story."""

    previous_state: str | None = None
    new_state: str | None = None
    report_eligible: bool
    should_track: bool
    reporting_rationale: str = ""
    tracking_rationale: str = ""
    verified_source_urls: tuple[str, ...] = ()
    verification_notes: str = ""
    evidence_conflicts: tuple[str, ...] = ()

    def outcome(self, matched_story_id: str | None) -> VerificationOutcome:
        material = self.material_change
        if material is None:
            material = self.decision is VerificationDecision.UPDATE or (
                self.decision is VerificationDecision.MONITOR and self.matches is not None
            )
        return VerificationOutcome(
            decision=self.decision,
            matched_story_id=matched_story_id,
            confirmed_event_date=(
                self.confirmed_event_date.isoformat() if self.confirmed_event_date else None
            ),
            confidence=self.confidence,
            material_change=material,
            previous_state=self.previous_state,
            new_state=self.new_state,
            report_eligible=self.report_eligible,
            should_track=self.should_track,
            reporting_rationale=self.reporting_rationale or None,
            tracking_rationale=self.tracking_rationale or None,
            verified_source_urls=self.verified_source_urls,
            verification_notes=self.verification_notes or None,
            evidence_conflicts=self.evidence_conflicts,
        )


class DevelopmentExpectation(DomainModel):
    """What must happen to one development, independent of the replayed verdict."""

    plan: MutationAction
    story: str | None = None
    """The story key the development opens or extends; ``None`` when it
    touches no story. A DUPLICATE names the story it duplicates."""

    new_status: StoryStatus | None = None
    """For a CREATE, the status the story opens in."""


class FrozenDevelopment(DomainModel):
    """One underlying development in a run: the results that report it (the
    consolidation group), its evidence, the verdict and the expectation."""

    key: str = Field(min_length=1)
    results: tuple[str, ...] = Field(min_length=1)
    """The result keys expected to be consolidated into this one group."""

    evidence: tuple[FrozenEvidence, ...] = ()
    verdict: FrozenVerdict
    expect: DevelopmentExpectation


class FrozenRun(DomainModel):
    """One monitoring domain's run at one fixed moment."""

    id: str = Field(min_length=1)
    day: str = Field(min_length=1)
    at: UtcDatetime
    domain: MonitoringDomain
    results: tuple[FrozenResult, ...] = Field(min_length=1)
    developments: tuple[FrozenDevelopment, ...] = ()
    blocked: bool = False
    """The CREATE-collision preflight is expected to refuse this run's batch."""

    rerun_of: str | None = None
    """The run whose identical inputs this one repeats (idempotency)."""

    note: str = ""

    @property
    def candidate_results(self) -> tuple[FrozenResult, ...]:
        """The results extraction turns into candidates: the first result for
        each canonical URL whose frozen answer is a candidate. A repeat of an
        already extracted page is never extracted again (ADR-0019)."""
        seen: set[str] = set()
        found = []
        for result in self.results:
            key = canonical_url(result.url)
            if key in seen:
                continue
            seen.add(key)
            if result.extraction is not None:
                found.append(result)
        return tuple(found)


class DailyCase(DomainModel):
    """One Daily Digest, and what its packet and output must be."""

    id: str = Field(min_length=1)
    end: UtcDatetime
    runs: tuple[str, ...]
    """The run ids whose verdicts are reported. A run the preflight refused
    is never listed: it waits for review, and the reader refuses it."""

    omit: tuple[str, ...] = ()
    """Development keys the replayed writer leaves out for space."""

    status: DigestStatus
    sections: dict[str, DigestSection] = Field(default_factory=dict)
    """Every eligible development key and the section of its entry."""

    excluded: dict[str, ExclusionReason] = Field(default_factory=dict)
    """Every in-window development key excluded, and why. Developments from
    earlier runs that are supplied are excluded as outside the window."""


class WeeklyBundleExpectation(DomainModel):
    section: WeeklySection
    lifecycle: StoryLifecycle
    carry_forward: bool = False
    developments: tuple[str, ...] = Field(min_length=1)
    """The report-eligible development keys the bundle rests on."""

    start: str | None = None
    """The development whose milestone is the story's state when the week
    began; ``None`` for a story first seen in the week."""

    latest: str
    """The development whose milestone is the latest at the week's end."""


class WeeklyCase(DomainModel):
    id: str = Field(min_length=1)
    start: UtcDatetime
    end: UtcDatetime
    runs: tuple[str, ...]
    status: DigestStatus
    bundles: dict[str, WeeklyBundleExpectation] = Field(default_factory=dict)
    """Keyed by story key, or by development key for an untracked one."""

    excluded_stories: tuple[str, ...] = ()
    """Story keys with activity in the week and nothing reportable."""

    never_seen: tuple[str, ...] = ()
    """Development keys that must not appear anywhere in the packet, not even
    as context: verified after the window's end."""


class ReleaseStageExpectation(DomainModel):
    kind: ReleaseKind
    issuer: str
    measure: str
    value: float
    previous_value: float | None = None


class StoryExpectation(DomainModel):
    """A story at the end of the timeline."""

    key: str = Field(min_length=1)
    domain: IntelligenceDomain
    status: StoryStatus
    milestones: tuple[str, ...] = Field(min_length=1)
    """Development keys, in the order their milestones were recorded."""

    event_date: date | None = None
    release: tuple[ReleaseStageExpectation, ...] = ()
    source_urls: tuple[str, ...] = ()
    """URLs the story's sources must include."""


class AliasProbe(DomainModel):
    """An entity string and the configured identity it must, or must not, take."""

    name: str = Field(min_length=1)
    same_as: str | None = None
    not_same_as: tuple[str, ...] = ()


class LedgerCount(DomainModel):
    stories: int = Field(ge=0)
    milestones: int = Field(ge=0)


class Scenario(DomainModel):
    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    timezone: str = "Asia/Dubai"
    runs: tuple[FrozenRun, ...] = Field(min_length=1)
    dailies: tuple[DailyCase, ...] = ()
    weeklies: tuple[WeeklyCase, ...] = ()
    stories: tuple[StoryExpectation, ...] = ()
    untracked: tuple[str, ...] = ()
    """Development keys judged reportable and not worth tracking: no story."""

    alias_probes: tuple[AliasProbe, ...] = ()
    ledger_after: dict[str, LedgerCount] = Field(default_factory=dict)
    """Story and milestone counts after each run id."""

    @model_validator(mode="after")
    def _references_resolve(self) -> "Scenario":
        problems: list[str] = []
        run_ids = [r.id for r in self.runs]
        if len(set(run_ids)) != len(run_ids):
            problems.append("run ids repeat")
        times = [r.at for r in self.runs]
        if times != sorted(times):
            problems.append("runs are not in time order")
        developments: dict[str, FrozenDevelopment] = {}
        story_keys = {s.key for s in self.stories}
        for run in self.runs:
            results = {r.key for r in run.results}
            candidates = {r.key for r in run.candidate_results}
            grouped: list[str] = []
            for dev in run.developments:
                if dev.key in developments:
                    problems.append(f"development {dev.key} repeats")
                developments[dev.key] = dev
                grouped += dev.results
                if unknown := set(dev.results) - candidates:
                    problems.append(f"{dev.key}: results {sorted(unknown)} are not candidates")
                for ref in (dev.verdict.matches, dev.expect.story):
                    if ref is not None and ref not in story_keys:
                        problems.append(f"{dev.key}: unknown story {ref}")
            if sorted(grouped) != sorted(candidates):
                problems.append(f"run {run.id}: candidates and developments differ")
            if len(results) != len(run.results):
                problems.append(f"run {run.id}: result keys repeat")
            if run.rerun_of is not None and run.rerun_of not in run_ids:
                problems.append(f"run {run.id}: unknown rerun_of {run.rerun_of}")
        cases: list[DailyCase | WeeklyCase] = [*self.dailies, *self.weeklies]
        for case in cases:
            if unknown := set(case.runs) - set(run_ids):
                problems.append(f"{case.id}: unknown runs {sorted(unknown)}")
        for daily in self.dailies:
            keys = (*daily.omit, *daily.sections, *daily.excluded)
            problems += [
                f"{daily.id}: unknown development {k}" for k in keys if k not in developments
            ]
        for weekly in self.weeklies:
            for key, bundle in weekly.bundles.items():
                if key not in story_keys and key not in self.untracked:
                    problems.append(f"{weekly.id}: unknown bundle key {key}")
                refs = (*bundle.developments, bundle.latest, bundle.start)
                problems += [
                    f"{weekly.id}: unknown development {r}"
                    for r in refs
                    if r is not None and r not in developments
                ]
            problems += [
                f"{weekly.id}: unknown story {k}"
                for k in weekly.excluded_stories
                if k not in story_keys
            ]
        for story in self.stories:
            problems += [
                f"story {story.key}: unknown development {k}"
                for k in story.milestones
                if k not in developments
            ]
        problems += [f"unknown untracked {k}" for k in self.untracked if k not in developments]
        problems += [
            f"ledger_after: unknown run {k}" for k in self.ledger_after if k not in run_ids
        ]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def run(self, run_id: str) -> FrozenRun:
        return next(r for r in self.runs if r.id == run_id)

    @property
    def developments(self) -> dict[str, FrozenDevelopment]:
        return {d.key: d for run in self.runs for d in run.developments}

    def development_run(self, key: str) -> FrozenRun:
        return next(r for r in self.runs if any(d.key == key for d in r.developments))

    def story(self, key: str) -> StoryExpectation:
        return next(s for s in self.stories if s.key == key)


def load_scenario(path: Path | str = DEFAULT_SCENARIO) -> Scenario:
    """Read and validate a frozen scenario.

    Raises:
        pydantic.ValidationError: the file is malformed or its references do
            not resolve.
    """
    return Scenario.model_validate_json(Path(path).read_text(encoding="utf-8"))
