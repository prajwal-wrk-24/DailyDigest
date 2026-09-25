"""Contracts for the Daily Executive Digest (Milestone 6, ADR-0025).

The reporting layer sits downstream of the intelligence pipeline and cannot
bypass it:

    verified developments + bounded Story Ledger context
        -> DailyDigestInput   (deterministic, Python)
        -> writer draft       (the model: selection and wording only)
        -> DailyDigest        (validated, composed by Python)
        -> Markdown           (deterministic rendering)

``DailyDigestInput`` is everything the writer may use, and nothing it may not:
only developments that verification judged report-eligible and that are not
REJECT, STALE or DUPLICATE, grouped so that one underlying story is one entry.
What was excluded, and why, is recorded beside it for the audit trail and is
never sent to the model.

``DailyDigest`` is the validated product. Its items keep machine-readable
provenance back to the story, milestone, verification decision and evidence
URLs, even though the rendered report hides internal ids.
"""

from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator

from daily_digest.models.common import DomainModel, DPWorldRelevance, UtcDatetime
from daily_digest.models.enums import (
    BusinessLine,
    IntelligenceDomain,
    ReleaseKind,
    SourceTier,
    SourceType,
    StoryStatus,
    VerificationDecision,
)
from daily_digest.models.identifiers import CandidateId, DigestId, MilestoneId, StoryEventId
from daily_digest.models.operations import DigestRecord, ProviderUsage
from daily_digest.models.release import IndicatorRelease


class DigestSection(StrEnum):
    """Where a body item appears. Decided by Python, never by the writer."""

    NEW_DEVELOPMENTS = "NEW_DEVELOPMENTS"
    UPDATES = "UPDATES"
    MACRO_TRADE_PULSE = "MACRO_TRADE_PULSE"
    WATCHLIST = "WATCHLIST"


SECTION_ORDER: Final[tuple[DigestSection, ...]] = tuple(DigestSection)
"""The order sections are rendered in."""

SECTION_TITLES: Final[dict[DigestSection, str]] = {
    DigestSection.NEW_DEVELOPMENTS: "New Developments",
    DigestSection.UPDATES: "Updates to Tracked Developments",
    DigestSection.MACRO_TRADE_PULSE: "Macro & Trade Pulse",
    DigestSection.WATCHLIST: "Watchlist",
}


class ExclusionReason(StrEnum):
    """Why a verified development never reached the writer."""

    OUTSIDE_WINDOW = "OUTSIDE_WINDOW"
    """Verified outside the reporting window: another day's digest."""

    DECISION_NOT_REPORTABLE = "DECISION_NOT_REPORTABLE"
    """REJECT, STALE or DUPLICATE: nothing new to report, whatever the flag says."""

    NOT_REPORT_ELIGIBLE = "NOT_REPORT_ELIGIBLE"
    """Verification judged it not eligible for a report. ``should_track`` alone
    is never permission to report."""


class DigestStatus(StrEnum):
    """Whether a digest carries developments or is the deterministic quiet-day text."""

    PUBLISHED = "PUBLISHED"
    LOW_NEWS = "LOW_NEWS"


NOT_REPORTABLE_DECISIONS: Final = frozenset(
    {VerificationDecision.REJECT, VerificationDecision.STALE, VerificationDecision.DUPLICATE}
)
"""Decisions that never reach a report, whatever ``report_eligible`` says."""

LOW_NEWS_TEXT: Final = "No material verified developments were identified for the reporting period."


class ReportingWindow(DomainModel):
    """The explicit period a digest reports on.

    Nothing in the reporting layer reads the clock: a development belongs to
    a digest when it was *verified* inside ``[start, end)``. The timezone is
    the operational one the window and the digest date are read in.
    """

    start: UtcDatetime
    end: UtcDatetime
    timezone: str

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @model_validator(mode="after")
    def _ordered(self) -> "ReportingWindow":
        if self.start >= self.end:
            raise ValueError("the reporting window must start before it ends")
        return self

    @classmethod
    def ending(cls, end: datetime, *, timezone: str, hours: int = 24) -> "ReportingWindow":
        """The ``hours`` before ``end`` - the ordinary daily window."""
        return cls(start=end - timedelta(hours=hours), end=end, timezone=timezone)

    def contains(self, moment: datetime) -> bool:
        return self.start <= moment < self.end

    @property
    def digest_date(self) -> date:
        """The digest's date: the local date at the end of the window, i.e.
        the day the digest is published."""
        return self.end.astimezone(ZoneInfo(self.timezone)).date()

    def local(self, moment: datetime) -> datetime:
        return moment.astimezone(ZoneInfo(self.timezone))


# ---------------------------------------------------------------------------
# What the writer is given
# ---------------------------------------------------------------------------


class DigestSource(DomainModel):
    """An approved source the writer may cite, by ``ref`` only.

    Approved means verification saw it: the sources the verifier cited, or
    failing those the candidate's own. The URL never reaches the model; the
    renderer turns the reference into a link.
    """

    ref: str = Field(pattern=r"^E\d{2}-S\d+$")
    url: str = Field(min_length=1)
    publisher: str = Field(min_length=1)
    title: str = Field(min_length=1)
    publication_date: date | None = None
    tier: SourceTier
    source_type: SourceType


class DigestDevelopment(DomainModel):
    """One verified, report-eligible development, with its provenance."""

    development_id: CandidateId
    """The verified candidate - the representative of its within-run group."""

    decision: VerificationDecision
    report_eligible: bool
    """Always true: an ineligible development cannot be constructed here, so
    it cannot reach the writer however a packet is built."""

    verified_at: UtcDatetime

    story_id: StoryEventId | None = None
    """The tracked story, where there is one. ``None`` for a development
    verification judged reportable but not worth tracking."""

    milestone_id: MilestoneId | None = None
    """The milestone this verdict added to the story, where it was applied."""

    intelligence_domain: IntelligenceDomain
    monitoring_area: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    event_type_label: str = Field(min_length=1)

    headline: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    previous_state: str | None = None
    new_state: str | None = None
    event_date: date | None = None
    """The verifier's confirmed occurrence date, never a publication date."""

    entities: tuple[str, ...] = ()
    geographies: tuple[str, ...] = ()
    corridors: tuple[str, ...] = ()
    business_lines: tuple[BusinessLine, ...] = ()
    dpworld_relevance: DPWorldRelevance | None = None
    reporting_rationale: str = ""
    evidence_conflicts: tuple[str, ...] = ()
    release: IndicatorRelease | None = None
    source_urls: tuple[str, ...] = Field(min_length=1)
    """Every approved source URL for this development."""

    @model_validator(mode="after")
    def _reportable(self) -> "DigestDevelopment":
        if self.decision in NOT_REPORTABLE_DECISIONS:
            raise ValueError(f"a {self.decision} development is never reportable")
        if not self.report_eligible:
            raise ValueError("verification did not judge this development report-eligible")
        return self


class PriorMilestone(DomainModel):
    """One earlier step of a tracked story, shown as context."""

    milestone_id: MilestoneId
    occurred_on: date | None = None
    recorded_on: date
    description: str = Field(min_length=1)
    decision: VerificationDecision


class StoryContext(DomainModel):
    """A bounded view of the tracked story an entry belongs to."""

    story_id: StoryEventId
    title: str = Field(min_length=1)
    status: StoryStatus
    first_seen_on: date
    event_date: date | None = None
    tracked_before_window: bool
    """Whether the story existed before this reporting window opened."""

    prior_milestones: tuple[PriorMilestone, ...] = ()
    """The original milestone and the most recent ones before today's, oldest
    first. Never the whole history."""

    omitted_prior_milestones: int = Field(default=0, ge=0)


class ReleaseFigureView(DomainModel):
    """One stated figure, with its configured label and unit."""

    measure: str
    label: str
    unit: str
    value: float
    previous_value: float | None = None
    previous_period: str | None = None


class ReleaseStageView(DomainModel):
    """One stage of a release story, as the digest describes it."""

    kind: ReleaseKind
    issuer_id: str
    issuer_name: str
    recorded_on: date
    occurred_on: date | None = None
    reported_today: bool
    """Whether this stage is one of the entry's own developments."""

    figures: tuple[ReleaseFigureView, ...] = ()


class ReleaseComparisonView(DomainModel):
    """``ledger.releases``' exact comparison of the latest outturn with one
    issuer's latest earlier forecast, for one shared measure."""

    measure: str
    label: str
    unit: str
    outturn_kind: ReleaseKind
    outturn_value: float
    forecast_issuer_name: str
    forecast_value: float
    result: str


class ReleaseContext(DomainModel):
    """A release story read back through ``daily_digest.ledger.releases``."""

    indicator_id: str
    indicator_name: str
    geography: str
    reference_period: str
    latest_kind: ReleaseKind
    """The stage reported today."""

    stages: tuple[ReleaseStageView, ...] = Field(min_length=1)
    """Every release stage on record up to the end of the window, oldest first."""

    comparisons: tuple[ReleaseComparisonView, ...] = ()
    """Present only when today's stage is the latest outturn."""


class DigestEntry(DomainModel):
    """One underlying development offered to the writer.

    Developments of one story reported in the same window are one entry, so a
    story can never appear twice in the body.
    """

    ref: str = Field(pattern=r"^E\d{2}$")
    section: DigestSection
    developments: tuple[DigestDevelopment, ...] = Field(min_length=1)
    story: StoryContext | None = None
    release: ReleaseContext | None = None
    sources: tuple[DigestSource, ...] = Field(min_length=1)
    """The approved sources offered, strongest first, bounded."""

    @property
    def development_ids(self) -> tuple[str, ...]:
        return tuple(d.development_id for d in self.developments)

    @property
    def source_refs(self) -> tuple[str, ...]:
        return tuple(s.ref for s in self.sources)


class ExcludedDevelopment(DomainModel):
    """A verified development that did not reach the writer, and why."""

    development_id: CandidateId
    decision: VerificationDecision
    report_eligible: bool
    verified_at: UtcDatetime
    reason: ExclusionReason
    headline: str


class DailyDigestInput(DomainModel):
    """The deterministic packet a Daily Digest is written from.

    ``entries`` is the writer's whole universe. ``excluded`` is recorded for
    the audit trail and is never sent to the model.
    """

    digest_date: date
    window: ReportingWindow
    verified_count: int = Field(ge=0)
    """Verified developments supplied, before any filtering."""

    entries: tuple[DigestEntry, ...] = ()
    excluded: tuple[ExcludedDevelopment, ...] = ()

    @property
    def eligible_count(self) -> int:
        return sum(len(entry.developments) for entry in self.entries)

    def entry(self, ref: str) -> DigestEntry | None:
        return next((entry for entry in self.entries if entry.ref == ref), None)


# ---------------------------------------------------------------------------
# What the digest is
# ---------------------------------------------------------------------------


class ItemSource(DomainModel):
    """A cited source, resolved from its reference by Python."""

    ref: str
    url: str
    publisher: str
    title: str


class ItemProvenance(DomainModel):
    """Where one body item's content came from."""

    development_id: CandidateId
    story_id: StoryEventId | None = None
    milestone_id: MilestoneId | None = None
    decision: VerificationDecision
    verified_at: UtcDatetime
    source_urls: tuple[str, ...]


class DigestItem(DomainModel):
    """One body item of a published digest."""

    entry_ref: str
    section: DigestSection
    headline: str = Field(min_length=1)
    development: str = Field(min_length=1)
    why_it_matters: str = Field(min_length=1)
    figures: tuple[str, ...] = ()
    """Deterministic figure lines for a release, rendered from verified facts."""

    sources: tuple[ItemSource, ...] = Field(min_length=1)
    provenance: tuple[ItemProvenance, ...] = Field(min_length=1)
    selection_rationale: str = ""


class SummaryBullet(DomainModel):
    """One Executive Summary bullet and the body items it rests on."""

    text: str = Field(min_length=1)
    entry_refs: tuple[str, ...] = Field(min_length=1)


class OmittedEntry(DomainModel):
    """An eligible entry the writer left out, and its stated reason."""

    entry_ref: str
    development_ids: tuple[str, ...]
    reason: str


class DailyDigest(DomainModel):
    """A validated Daily Executive Digest and its provenance."""

    digest_id: DigestId
    digest_date: date
    window: ReportingWindow
    generated_at: UtcDatetime
    status: DigestStatus
    executive_summary: tuple[SummaryBullet, ...] = ()
    items: tuple[DigestItem, ...] = ()
    """Body items in rendered order: by section, then the writer's order."""

    omitted: tuple[OmittedEntry, ...] = ()
    writer_model: str | None = None
    writer_usage: ProviderUsage | None = None
    record: DigestRecord

    def items_in(self, section: DigestSection) -> tuple[DigestItem, ...]:
        return tuple(item for item in self.items if item.section is section)
