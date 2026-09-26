"""Contracts for the Weekly Executive Digest (Milestone 7, ADR-0027).

The Daily Digest says what materially changed today. The Weekly Digest says
how the most important stories evolved across the week. It is built the same
way, one level up:

    the week's verified developments (and any earlier verified run supplied
    for carry-forward) + a read-only Story Ledger snapshot
        -> WeeklyDigestInput  (deterministic, Python: one bundle per story)
        -> writer draft       (the model: selection and wording only)
        -> WeeklyDigest       (validated, composed by Python)
        -> Markdown           (deterministic rendering)

It is **not** an aggregation of Daily Digests. It never reads Daily Digest
prose or Daily Digest selection: a report-eligible development the Daily
Digest had no room for is as available to the week as one it published.

The unit is the **story**. A story that gained a MONITOR on Monday and two
UPDATEs later in the week is one ``WeeklyStoryBundle`` and at most one body
item. Where a story stands at the end of the week is read from its latest
verified milestone, never from ``StoryStatus``: verification does not move a
story's status, so a confirmed or collapsed developing story can still say
MONITORING (ADR-0026).
"""

from datetime import date, timedelta
from enum import StrEnum
from typing import Final

from pydantic import Field, model_validator

from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.digest import (
    DigestDevelopment,
    DigestSource,
    DigestStatus,
    ExcludedDevelopment,
    ItemProvenance,
    ItemSource,
    ReleaseComparisonView,
    ReleaseFigureView,
    ReportingWindow,
)
from daily_digest.models.enums import IntelligenceDomain, ReleaseKind, VerificationDecision
from daily_digest.models.identifiers import CandidateId, DigestId, MilestoneId, StoryEventId
from daily_digest.models.operations import DigestRecord, ProviderUsage


class WeeklySection(StrEnum):
    """Where a weekly body item appears. Decided by Python, never by the writer."""

    NEW_DEVELOPMENTS = "NEW_DEVELOPMENTS"
    STORY_PROGRESSION = "STORY_PROGRESSION"
    MACRO_TRADE_PULSE = "MACRO_TRADE_PULSE"
    WATCH_AHEAD = "WATCH_AHEAD"


WEEKLY_SECTION_ORDER: Final[tuple[WeeklySection, ...]] = tuple(WeeklySection)
"""The order sections are rendered in."""

WEEKLY_SECTION_TITLES: Final[dict[WeeklySection, str]] = {
    WeeklySection.NEW_DEVELOPMENTS: "New Developments",
    WeeklySection.STORY_PROGRESSION: "Story Progression",
    WeeklySection.MACRO_TRADE_PULSE: "Macro & Trade Weekly Pulse",
    WeeklySection.WATCH_AHEAD: "Watch Ahead",
}

WEEKLY_LOW_NEWS_TEXT: Final = (
    "No material verified developments were identified during the reporting period."
)


class StoryLifecycle(StrEnum):
    """Where a story stands at the end of the window, from its latest verified
    milestone - never from ``StoryStatus``."""

    DEVELOPING = "DEVELOPING"
    """The latest verified milestone is a MONITOR: not yet established."""

    ESTABLISHED = "ESTABLISHED"
    """The latest verified milestone is NEW or UPDATE. An UPDATE may be a
    confirmation, progress, a delay, a cancellation or a collapse: established
    says the latest state is verified, not that the outcome was positive."""

    @classmethod
    def of(cls, decision: VerificationDecision) -> "StoryLifecycle":
        if decision is VerificationDecision.MONITOR:
            return cls.DEVELOPING
        if decision in (VerificationDecision.NEW, VerificationDecision.UPDATE):
            return cls.ESTABLISHED
        raise ValueError(f"a {decision} verdict never sets a story's state")


class WeeklyStoryExclusion(StrEnum):
    """Why a story with activity in the week is not a writer candidate."""

    NO_REPORTABLE_DEVELOPMENT = "NO_REPORTABLE_DEVELOPMENT"
    """Its verified developments this week were tracked but none was judged
    report-eligible. It stays in the ledger; it never reaches the report."""


def period_of(window: ReportingWindow) -> tuple[date, date]:
    """The first and last local day a window covers: a window from Sunday
    00:00 to the next Sunday 00:00 covers Sunday to Saturday."""
    first = window.local(window.start).date()
    last = window.local(window.end - timedelta(microseconds=1)).date()
    return first, last


# ---------------------------------------------------------------------------
# What the writer is given
# ---------------------------------------------------------------------------


class TimelineMilestone(DomainModel):
    """One verified step of a story, as the weekly bundle shows it."""

    milestone_id: MilestoneId | None = None
    """The ledger milestone. ``None`` only for a verified development whose
    plan the ledger snapshot does not hold."""

    recorded_on: date
    """The local date verification recorded it."""

    occurred_on: date | None = None
    decision: VerificationDecision
    description: str = Field(min_length=1)
    in_window: bool
    reportable: bool
    """Produced by a development offered in this bundle as report-eligible.
    Anything else is context only and never a body item of its own."""

    development_id: CandidateId | None = None
    """The verified development that produced it, where one was supplied."""

    @model_validator(mode="after")
    def _coherent(self) -> "TimelineMilestone":
        if self.decision not in (
            VerificationDecision.NEW,
            VerificationDecision.UPDATE,
            VerificationDecision.MONITOR,
        ):
            raise ValueError(f"a {self.decision} verdict never adds a milestone")
        if self.reportable and self.development_id is None:
            raise ValueError("a reportable milestone names the development that produced it")
        if self.milestone_id is None and self.development_id is None:
            raise ValueError("a timeline point is a ledger milestone or a verified development")
        return self


class ExpectationView(DomainModel):
    """One institution's forecasts for one measure, from ``ledger.releases``:
    its first forecast before any outturn and its latest one."""

    measure: str
    label: str
    unit: str
    issuer_name: str
    original_value: float
    original_recorded_on: date
    latest_value: float
    latest_recorded_on: date


class WeeklyReleaseStage(DomainModel):
    """One stage of a release story, marked by whether it came this week."""

    kind: ReleaseKind
    issuer_id: str
    issuer_name: str
    recorded_on: date
    occurred_on: date | None = None
    in_window: bool
    figures: tuple[ReleaseFigureView, ...] = ()


class WeeklyReleaseContext(DomainModel):
    """A release story read back through ``daily_digest.ledger.releases`` at
    the end of the window. One indicator for one reference period: another
    period is another story, and is never folded in here."""

    indicator_id: str
    indicator_name: str
    geography: str
    reference_period: str
    stages: tuple[WeeklyReleaseStage, ...] = Field(min_length=1)
    """Every stage on record by the window's end, oldest first."""

    expectations: tuple[ExpectationView, ...] = ()
    """Each institution's original and latest forecast before any outturn."""

    comparisons: tuple[ReleaseComparisonView, ...] = ()
    """The latest outturn against each latest forecast - present only when
    that outturn came this week."""


class WeeklyStoryBundle(DomainModel):
    """One underlying story offered to the weekly writer.

    However many milestones the story gained this week, it is one bundle and
    can be at most one body item.
    """

    ref: str = Field(pattern=r"^E\d{2}$")
    section: WeeklySection
    story_id: StoryEventId | None = None
    """``None`` for a development verification judged reportable but not
    worth tracking: it is its own one-development bundle."""

    title: str = Field(min_length=1)
    intelligence_domain: IntelligenceDomain
    monitoring_area: str = Field(min_length=1)
    entities: tuple[str, ...] = ()
    geographies: tuple[str, ...] = ()
    first_seen_on: date
    tracked_before_window: bool
    """Whether the story existed before the window opened."""

    carry_forward: bool = False
    """A report-eligible developing signal from before the week, still the
    story's open state at its end, with nothing reportable this week."""

    open_signal: bool
    """Whether a report-eligible MONITOR remains open at the window's end: no
    NEW or UPDATE has been verified after it."""

    lifecycle: StoryLifecycle
    latest: TimelineMilestone
    """The latest verified milestone at the window's end."""

    last_material_change_on: date
    prior_milestones: tuple[TimelineMilestone, ...] = ()
    """Before the window, bounded, oldest first: the origin and where the
    story stood when the week began (the last one)."""

    omitted_prior_milestones: int = Field(default=0, ge=0)
    week_milestones: tuple[TimelineMilestone, ...] = ()
    """Inside the window, bounded, oldest first: the first, the last and every
    change of state are always kept."""

    omitted_week_milestones: int = Field(default=0, ge=0)
    developments: tuple[DigestDevelopment, ...] = Field(min_length=1)
    """The report-eligible developments this bundle rests on - this week's,
    or for a carry-forward the earlier signal still open."""

    release: WeeklyReleaseContext | None = None
    sources: tuple[DigestSource, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _coherent(self) -> "WeeklyStoryBundle":
        if any(m.in_window for m in self.prior_milestones):
            raise ValueError("a prior milestone lies inside the window")
        if not all(m.in_window for m in self.week_milestones):
            raise ValueError("a week milestone lies outside the window")
        if self.lifecycle is not StoryLifecycle.of(self.latest.decision):
            raise ValueError("the lifecycle must follow the latest verified milestone")
        if self.open_signal and self.lifecycle is not StoryLifecycle.DEVELOPING:
            raise ValueError("an open developing signal needs a developing latest state")
        if self.section is WeeklySection.WATCH_AHEAD and not self.open_signal:
            raise ValueError("Watch Ahead holds only stories with an open developing signal")
        if self.carry_forward:
            if self.section is not WeeklySection.WATCH_AHEAD:
                raise ValueError("a carry-forward belongs only in Watch Ahead")
            if not self.tracked_before_window or self.story_id is None:
                raise ValueError("a carry-forward is a story tracked before the window")
        if self.story_id is None and self.tracked_before_window:
            raise ValueError("an untracked development cannot predate the window")
        return self

    @property
    def development_ids(self) -> tuple[str, ...]:
        return tuple(d.development_id for d in self.developments)

    @property
    def source_refs(self) -> tuple[str, ...]:
        return tuple(s.ref for s in self.sources)

    @property
    def state_at_start(self) -> TimelineMilestone | None:
        """Where the story stood when the week began, if it existed."""
        return self.prior_milestones[-1] if self.prior_milestones else None

    @property
    def milestone_ids(self) -> tuple[str, ...]:
        """Every ledger milestone the bundle shows, oldest first."""
        return tuple(
            m.milestone_id
            for m in (*self.prior_milestones, *self.week_milestones)
            if m.milestone_id is not None
        )

    @property
    def evidence_conflicts(self) -> tuple[str, ...]:
        """Source conflicts verification recorded on this bundle's developments."""
        return tuple(dict.fromkeys(c for d in self.developments for c in d.evidence_conflicts))


class ExcludedStory(DomainModel):
    """A story with activity in the week that never reached the writer."""

    story_id: StoryEventId
    title: str
    latest_decision: VerificationDecision
    reason: WeeklyStoryExclusion
    development_ids: tuple[CandidateId, ...]


class WeeklyDigestInput(DomainModel):
    """The deterministic packet a Weekly Digest is written from.

    ``bundles`` is the writer's whole universe. ``excluded`` and
    ``excluded_stories`` are recorded for the audit trail and never sent.
    """

    window: ReportingWindow
    verified_count: int = Field(ge=0)
    """Verified developments supplied, before any filtering."""

    in_window_count: int = Field(ge=0)
    bundles: tuple[WeeklyStoryBundle, ...] = ()
    excluded: tuple[ExcludedDevelopment, ...] = ()
    excluded_stories: tuple[ExcludedStory, ...] = ()

    @property
    def digest_date(self) -> date:
        return self.window.digest_date

    @property
    def period(self) -> tuple[date, date]:
        return period_of(self.window)

    @property
    def reportable_count(self) -> int:
        return sum(len(b.developments) for b in self.bundles)

    def bundle(self, ref: str) -> WeeklyStoryBundle | None:
        return next((b for b in self.bundles if b.ref == ref), None)


# ---------------------------------------------------------------------------
# What the digest is
# ---------------------------------------------------------------------------


class WeeklyDigestItem(DomainModel):
    """One body story of a published Weekly Digest."""

    entry_ref: str
    section: WeeklySection
    story_id: StoryEventId | None = None
    headline: str = Field(min_length=1)
    what_changed: str = Field(min_length=1)
    why_it_matters: str = Field(min_length=1)
    figures: tuple[str, ...] = ()
    """Deterministic release lines, rendered from verified facts."""

    sources: tuple[ItemSource, ...] = Field(min_length=1)
    provenance: tuple[ItemProvenance, ...] = Field(min_length=1)
    """The report-eligible developments the item rests on."""

    milestone_ids: tuple[MilestoneId, ...] = ()
    """Every ledger milestone the writer was shown for this story, context
    included."""

    lifecycle: StoryLifecycle
    carry_forward: bool = False
    last_material_change_on: date
    selection_rationale: str = ""


class WeeklySummaryBullet(DomainModel):
    """One Executive Summary bullet and the body stories it rests on."""

    text: str = Field(min_length=1)
    entry_refs: tuple[str, ...] = Field(min_length=1)
    story_ids: tuple[StoryEventId, ...] = ()


class WeeklyOmittedEntry(DomainModel):
    """A candidate story the writer left out, and its stated reason."""

    entry_ref: str
    story_id: StoryEventId | None = None
    development_ids: tuple[str, ...]
    reason: str


class WeeklyDigest(DomainModel):
    """A validated Weekly Executive Digest and its provenance."""

    digest_id: DigestId
    window: ReportingWindow
    period_start: date
    period_end: date
    generated_at: UtcDatetime
    status: DigestStatus
    executive_summary: tuple[WeeklySummaryBullet, ...] = ()
    items: tuple[WeeklyDigestItem, ...] = ()
    """Body items in rendered order: by section, then the writer's order."""

    omitted: tuple[WeeklyOmittedEntry, ...] = ()
    writer_model: str | None = None
    writer_usage: ProviderUsage | None = None
    record: DigestRecord

    def items_in(self, section: WeeklySection) -> tuple[WeeklyDigestItem, ...]:
        return tuple(item for item in self.items if item.section is section)
