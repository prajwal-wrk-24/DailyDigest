"""Assemble the Daily Digest input packet from verified developments.

Pure Python, no model and no clock (ADR-0025). Given one reporting window's
verified developments and a read-only view of the Story Ledger, this decides
everything that does not need language judgement:

* **Eligibility.** A development reaches the writer only when it was verified
  inside the window, is not REJECT, STALE or DUPLICATE, and verification
  judged it ``report_eligible``. ``should_track`` alone is never enough. The
  writer cannot override any of this, because it never sees what was excluded.
* **Grouping.** Developments of one tracked story in the same window become
  one entry, so one story can appear only once in the body.
* **Section routing.** A macro release goes to Macro & Trade Pulse; any other
  NEW to New Developments; any other UPDATE to Updates; a MONITOR to the
  Watchlist.
* **Context.** A bounded slice of the story's earlier history, and for a
  release story the stage-by-stage view :mod:`daily_digest.ledger.releases`
  derives - never a reconstruction from prose.

The current run says what changed; the ledger only says what came before.
Nothing here writes to the ledger, and a development that names a story the
ledger does not hold fails loudly rather than being reported without it.
"""

from collections.abc import Sequence
from datetime import date, datetime

from daily_digest.config.schema import (
    DailyDigestLimits,
    EconomicIndicatorsConfig,
    EventTypesConfig,
    MonitoringDomainsConfig,
)
from daily_digest.ledger.releases import release_history
from daily_digest.models.digest import (
    NOT_REPORTABLE_DECISIONS,
    SECTION_ORDER,
    DailyDigestInput,
    DigestDevelopment,
    DigestEntry,
    DigestSection,
    DigestSource,
    ExcludedDevelopment,
    ExclusionReason,
    PriorMilestone,
    ReleaseComparisonView,
    ReleaseContext,
    ReleaseFigureView,
    ReleaseStageView,
    ReportingWindow,
    StoryContext,
)
from daily_digest.models.enums import (
    IntelligenceDomain,
    SourceTier,
    SourceType,
    VerificationDecision,
)
from daily_digest.models.events import Source, VerifiedEvent
from daily_digest.models.release import IndicatorRelease
from daily_digest.models.story import StoryEvent, StoryMilestone

NOT_REPORTABLE = NOT_REPORTABLE_DECISIONS
"""Decisions that never reach a report, whatever ``report_eligible`` says."""

_SOURCE_TYPE_RANK: dict[SourceType, int] = {
    SourceType.GOVERNMENT: 0,
    SourceType.COMPANY_NEWSROOM: 0,
    SourceType.CARRIER_ADVISORY: 0,
    SourceType.INDUSTRY_BODY: 1,
    SourceType.NEWS_MEDIA: 2,
    SourceType.TRADE_PRESS: 3,
    SourceType.MARKET_DATA: 4,
    SourceType.OTHER: 5,
}
"""First-party and official sources first, then wire and business media, then
trade press (brief section 21's preference order), within each tier."""

_TIER_RANK: dict[SourceTier, int] = {
    SourceTier.TIER_1: 0,
    SourceTier.TIER_2: 1,
    SourceTier.TIER_3: 2,
}


class DigestInputError(Exception):
    """The verified developments cannot be assembled into a trustworthy packet.

    Raised rather than degrading: a digest built on a story the ledger does
    not hold, or on one development supplied twice, would publish something
    the audit trail cannot support.
    """


def exclusion_reason(event: VerifiedEvent, window: ReportingWindow) -> ExclusionReason | None:
    """Why ``event`` cannot reach today's writer, or ``None`` if it can."""
    if not window.contains(event.verified_at):
        return ExclusionReason.OUTSIDE_WINDOW
    if event.decision in NOT_REPORTABLE:
        return ExclusionReason.DECISION_NOT_REPORTABLE
    if not event.report_eligible:
        return ExclusionReason.NOT_REPORT_ELIGIBLE
    return None


def route_section(developments: Sequence[DigestDevelopment]) -> DigestSection:
    """The one section an entry belongs to.

    A macro release that is NEW or UPDATE is Macro & Trade Pulse, so an
    official figure that updates an earlier forecast never also appears under
    Updates. Otherwise a story first reported in this window is New, a story
    that already existed is Updates, and only an entry made of MONITOR
    developments is Watchlist.
    """
    decisions = {d.decision for d in developments}
    macro = any(
        d.intelligence_domain is IntelligenceDomain.MACROECONOMICS_TRADE for d in developments
    )
    if macro and decisions & {VerificationDecision.NEW, VerificationDecision.UPDATE}:
        return DigestSection.MACRO_TRADE_PULSE
    if VerificationDecision.NEW in decisions:
        return DigestSection.NEW_DEVELOPMENTS
    if VerificationDecision.UPDATE in decisions:
        return DigestSection.UPDATES
    return DigestSection.WATCHLIST


def approved_sources(event: VerifiedEvent) -> tuple[Source, ...]:
    """The sources verification approved: those the verifier cited, or,
    where it cited none, the candidate's own sources it was shown."""
    return event.verified_sources or event.candidate.sources


def source_rank(source: Source) -> tuple[int, int]:
    return (_TIER_RANK[source.tier], _SOURCE_TYPE_RANK[source.source_type])


def produced_milestone(story: StoryEvent, event: VerifiedEvent) -> StoryMilestone | None:
    """The milestone this verdict added to ``story``, if it was applied.

    ``verification.mutations`` records a verdict's milestone at exactly the
    verdict's ``verified_at`` with its decision, so the link is an exact match
    on both, never a similarity.
    """
    matches = [
        m
        for m in story.milestones
        if m.recorded_at == event.verified_at and m.decision is event.decision
    ]
    if len(matches) > 1:
        raise DigestInputError(
            f"story {story.event_id} has {len(matches)} milestones recorded by one verdict "
            f"({event.candidate.candidate_id})"
        )
    return matches[0] if matches else None


def _created_story(stories: Sequence[StoryEvent], event: VerifiedEvent) -> StoryEvent | None:
    """The story a NEW or MONITOR verdict opened, if its plan was applied.

    A created story's ``first_seen`` is the verdict's ``verified_at``, its
    title the candidate's headline, and its first milestone carries the
    verdict's decision - all three must hold.
    """
    matches = [
        story
        for story in stories
        if story.first_seen == event.verified_at
        and story.canonical_title == event.candidate.headline
        and produced_milestone(story, event) is not None
    ]
    if len(matches) > 1:
        raise DigestInputError(
            f"{len(matches)} stories were opened by one verdict ({event.candidate.candidate_id})"
        )
    return matches[0] if matches else None


def story_for(event: VerifiedEvent, stories: Sequence[StoryEvent]) -> StoryEvent | None:
    if event.canonical_event_id is not None:
        story = next((s for s in stories if s.event_id == event.canonical_event_id), None)
        if story is None:
            raise DigestInputError(
                f"development {event.candidate.candidate_id} ({event.decision}) references "
                f"story {event.canonical_event_id}, which the Story Ledger does not hold"
            )
        return story
    return _created_story(stories, event)


class Labels:
    """Display labels, read from configuration rather than duplicated here."""

    def __init__(self, event_types: EventTypesConfig, domains: MonitoringDomainsConfig) -> None:
        self._event_types = event_types
        self._domains = domains

    def event_type(self, event_type: str) -> str:
        definition = self._event_types.get(event_type)
        return definition.label if definition is not None else event_type

    def area(self, domain: IntelligenceDomain) -> str:
        for profile in self._domains.domains.values():
            if domain in profile.intelligence_domains:
                return profile.label
        return domain.value.replace("_", " ").title()


def digest_development(
    event: VerifiedEvent, story: StoryEvent | None, labels: Labels
) -> DigestDevelopment:
    candidate = event.candidate
    milestone = produced_milestone(story, event) if story is not None else None
    return DigestDevelopment(
        development_id=candidate.candidate_id,
        decision=event.decision,
        report_eligible=event.report_eligible,
        verified_at=event.verified_at,
        story_id=story.event_id if story is not None else None,
        milestone_id=milestone.milestone_id if milestone is not None else None,
        intelligence_domain=candidate.intelligence_domain,
        monitoring_area=labels.area(candidate.intelligence_domain),
        event_type=candidate.event_type,
        event_type_label=labels.event_type(candidate.event_type),
        headline=candidate.headline,
        summary=candidate.summary,
        previous_state=event.previous_state,
        new_state=event.new_state,
        event_date=event.confirmed_event_date,
        entities=candidate.entities,
        geographies=candidate.countries,
        corridors=candidate.corridors,
        business_lines=candidate.business_lines,
        dpworld_relevance=event.dpworld_relevance,
        reporting_rationale=event.reporting_rationale,
        evidence_conflicts=event.evidence_conflicts,
        release=candidate.release,
        source_urls=tuple(str(s.url) for s in approved_sources(event)),
    )


def _story_context(
    story: StoryEvent,
    today: set[str],
    window: ReportingWindow,
    limits: DailyDigestLimits,
) -> StoryContext:
    """The story as it stood, bounded: the original milestone plus the most
    recent earlier ones. Milestones this entry itself added are today's news,
    not context, and anything recorded after the window never leaks in."""
    earlier = [
        m for m in story.milestones if m.milestone_id not in today and m.recorded_at < window.end
    ]
    kept: list[StoryMilestone] = []
    if earlier and limits.max_prior_milestones > 0:
        recent = earlier[-limits.max_prior_milestones :]
        kept = recent if earlier[0] in recent else [earlier[0], *recent[1:]]
    return StoryContext(
        story_id=story.event_id,
        title=story.canonical_title,
        status=story.current_status,
        first_seen_on=window.local(story.first_seen).date(),
        event_date=story.event_date,
        tracked_before_window=story.first_seen < window.start,
        prior_milestones=tuple(
            PriorMilestone(
                milestone_id=m.milestone_id,
                occurred_on=m.occurred_on,
                recorded_on=window.local(m.recorded_at).date(),
                description=m.description,
                decision=m.decision,
            )
            for m in kept
        ),
        omitted_prior_milestones=len(earlier) - len(kept),
    )


def release_figures(
    release: IndicatorRelease, indicators: EconomicIndicatorsConfig
) -> tuple[ReleaseFigureView, ...]:
    indicator = indicators.get(release.indicator_id)
    measures = {m.id: m for m in indicator.measures} if indicator is not None else {}
    views = []
    for figure in release.figures:
        measure = measures.get(figure.measure)
        views.append(
            ReleaseFigureView(
                measure=figure.measure,
                label=measure.label if measure is not None else figure.measure,
                unit=measure.unit if measure is not None else "",
                value=figure.value,
                previous_value=figure.previous_value,
                previous_period=figure.previous_period,
            )
        )
    return tuple(views)


def issuer_name(issuer_id: str, indicators: EconomicIndicatorsConfig) -> str:
    issuer = indicators.issuer(issuer_id)
    return issuer.name if issuer is not None else issuer_id


def _release_context(
    developments: Sequence[DigestDevelopment],
    story: StoryEvent | None,
    window: ReportingWindow,
    indicators: EconomicIndicatorsConfig,
) -> ReleaseContext | None:
    """A release story through ``ledger.releases.release_history``.

    The stages are those on record by the end of the window. A stage the
    ledger does not hold - a plan that was never applied, or a release judged
    reportable but not worth tracking - is the development's own release,
    placed last as today's. Comparisons are ``release_history``'s own, and are
    shown only when today's stage is the latest outturn it compared.
    """
    today = [d for d in developments if d.release is not None]
    if not today:
        return None
    today_ids = {d.milestone_id for d in today if d.milestone_id is not None}
    milestones = (
        tuple(m for m in story.milestones if m.recorded_at < window.end)
        if story is not None
        else ()
    )

    stages: list[ReleaseStageView] = []
    for milestone in milestones:
        if milestone.release is not None:
            stages.append(
                _stage_view(
                    milestone.release,
                    recorded_at=milestone.recorded_at,
                    occurred_on=milestone.occurred_on,
                    reported_today=milestone.milestone_id in today_ids,
                    window=window,
                    indicators=indicators,
                )
            )
    for development in today:
        if development.milestone_id is None and development.release is not None:
            stages.append(
                _stage_view(
                    development.release,
                    recorded_at=development.verified_at,
                    occurred_on=development.event_date,
                    reported_today=True,
                    window=window,
                    indicators=indicators,
                )
            )

    comparisons: tuple[ReleaseComparisonView, ...] = ()
    if story is not None and story.release_identity is not None:
        history = release_history(story.model_copy(update={"milestones": milestones}))
        assert history is not None  # a release story always has a history
        latest = history.latest_outturn
        if latest is not None and latest.milestone_id in today_ids:
            labels = {f.measure: f for stage in stages for f in stage.figures}
            comparisons = tuple(
                ReleaseComparisonView(
                    measure=c.measure,
                    label=labels[c.measure].label,
                    unit=labels[c.measure].unit,
                    outturn_kind=c.outturn_kind,
                    outturn_value=c.outturn_value,
                    forecast_issuer_name=issuer_name(c.forecast_issuer_id, indicators),
                    forecast_value=c.forecast_value,
                    result=str(c.result),
                )
                for c in history.comparisons
            )

    first = today[0].release
    assert first is not None
    indicator = indicators.get(first.indicator_id)
    reported = [stage.kind for stage in stages if stage.reported_today]
    return ReleaseContext(
        indicator_id=first.indicator_id,
        indicator_name=indicator.name if indicator is not None else first.indicator_id,
        geography=indicator.geography if indicator is not None else "",
        reference_period=first.reference_period,
        latest_kind=reported[-1] if reported else first.kind,
        stages=tuple(stages),
        comparisons=comparisons,
    )


def _stage_view(
    release: IndicatorRelease,
    *,
    recorded_at: datetime,
    occurred_on: date | None,
    reported_today: bool,
    window: ReportingWindow,
    indicators: EconomicIndicatorsConfig,
) -> ReleaseStageView:
    return ReleaseStageView(
        kind=release.kind,
        issuer_id=release.issuer_id,
        issuer_name=issuer_name(release.issuer_id, indicators),
        recorded_on=window.local(recorded_at).date(),
        occurred_on=occurred_on,
        reported_today=reported_today,
        figures=release_figures(release, indicators),
    )


def _entry_sources(
    ref: str, events: Sequence[VerifiedEvent], limits: DailyDigestLimits
) -> tuple[DigestSource, ...]:
    seen: dict[str, Source] = {}
    for event in events:
        for source in approved_sources(event):
            seen.setdefault(source.dedupe_key, source)
    ranked = sorted(seen.values(), key=source_rank)[: limits.max_sources_offered]
    return tuple(
        DigestSource(
            ref=f"{ref}-S{index}",
            url=str(source.url),
            publisher=source.publisher,
            title=source.title,
            publication_date=source.publication_date,
            tier=source.tier,
            source_type=source.source_type,
        )
        for index, source in enumerate(ranked, start=1)
    )


def assemble_daily_input(
    verified: Sequence[VerifiedEvent],
    *,
    stories: Sequence[StoryEvent],
    window: ReportingWindow,
    event_types: EventTypesConfig,
    domains: MonitoringDomainsConfig,
    indicators: EconomicIndicatorsConfig,
    limits: DailyDigestLimits,
) -> DailyDigestInput:
    """Build the one packet a Daily Digest may be written from.

    Args:
        verified: every verified development of the window's runs, eligible
            or not. Validated verdicts only - the verifier's own failures never
            became a ``VerifiedEvent``.
        stories: a read-only snapshot of the Story Ledger.

    Raises:
        DigestInputError: a development is supplied twice, names a story the
            ledger does not hold, or is linked to the ledger ambiguously.
    """
    ids = [event.candidate.candidate_id for event in verified]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise DigestInputError(f"development(s) supplied more than once: {', '.join(repeated)}")

    labels = Labels(event_types, domains)
    excluded: list[ExcludedDevelopment] = []
    grouped: dict[str, list[tuple[VerifiedEvent, DigestDevelopment, StoryEvent | None]]] = {}
    for event in verified:
        reason = exclusion_reason(event, window)
        if reason is not None:
            excluded.append(
                ExcludedDevelopment(
                    development_id=event.candidate.candidate_id,
                    decision=event.decision,
                    report_eligible=event.report_eligible,
                    verified_at=event.verified_at,
                    reason=reason,
                    headline=event.candidate.headline,
                )
            )
            continue
        story = story_for(event, stories)
        development = digest_development(event, story, labels)
        key = story.event_id if story is not None else development.development_id
        grouped.setdefault(key, []).append((event, development, story))

    drafts = []
    for members in grouped.values():
        members.sort(key=lambda m: (m[0].verified_at, m[0].candidate.candidate_id))
        developments = tuple(m[1] for m in members)
        drafts.append((route_section(developments), members, developments))
    drafts.sort(
        key=lambda d: (SECTION_ORDER.index(d[0]), d[2][0].verified_at, d[2][0].development_id)
    )

    entries = []
    for index, (section, members, developments) in enumerate(drafts, start=1):
        ref = f"E{index:02d}"
        story = members[0][2]
        today = {d.milestone_id for d in developments if d.milestone_id is not None}
        entries.append(
            DigestEntry(
                ref=ref,
                section=section,
                developments=developments,
                story=_story_context(story, today, window, limits) if story is not None else None,
                release=_release_context(developments, story, window, indicators),
                sources=_entry_sources(ref, [m[0] for m in members], limits),
            )
        )

    return DailyDigestInput(
        digest_date=window.digest_date,
        window=window,
        verified_count=len(verified),
        entries=tuple(entries),
        excluded=tuple(excluded),
    )
