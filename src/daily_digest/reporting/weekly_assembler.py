"""Assemble the Weekly Digest input packet: one bundle per story.

Pure Python, no model and no clock (ADR-0027). The inputs are the week's
verified developments - the validated verdicts the week's runs wrote, eligible
or not - and a read-only Story Ledger snapshot. **Never Daily Digest output**:
a report-eligible development the Daily Digest had no room for is exactly as
available here as one it published, because nothing here knows what any Daily
Digest selected.

What it decides:

* **Windowing.** A development belongs to the week when it was *verified*
  inside ``[start, end)``. Ledger history recorded after the window never
  leaks in.
* **Aggregation.** Every development of one story in the week is one bundle,
  linked to the ledger by the mutation layer's exact provenance (the M6 rules
  in :mod:`daily_digest.reporting.assembler`). A story is a writer candidate
  when at least one of its developments this week is report-eligible and not
  REJECT, STALE or DUPLICATE. Its other verified milestones are context only.
* **State at the end of the week.** From the latest verified milestone, never
  from ``StoryStatus`` (ADR-0026): MONITOR is still developing; NEW or UPDATE
  is established, whether the UPDATE confirmed, delayed or ended the story.
* **Bounded history.** The origin and where the story stood when the week
  began; inside the week at most ``max_week_milestones``, always keeping the
  first, the last and every change of state.
* **Carry-forward.** A report-eligible MONITOR verified before the week, from
  a run the caller supplied, whose story's latest milestone at the week's end
  is still that open signal and which gained nothing reportable this week,
  is offered to Watch Ahead, marked as carried forward with the date it last
  changed. Eligibility comes from the verdict, never from a Daily Digest.
* **Section routing** (:func:`route_weekly_section`).
* **Release context** from :func:`daily_digest.ledger.releases.release_history`.

Nothing here writes to the ledger.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from daily_digest.config.schema import (
    EconomicIndicatorsConfig,
    EventTypesConfig,
    MonitoringDomainsConfig,
    WeeklyDigestLimits,
)
from daily_digest.ledger.releases import release_history
from daily_digest.models.digest import (
    NOT_REPORTABLE_DECISIONS,
    DigestDevelopment,
    DigestSource,
    ExcludedDevelopment,
    ExclusionReason,
    ReleaseComparisonView,
    ReportingWindow,
)
from daily_digest.models.enums import IntelligenceDomain, VerificationDecision
from daily_digest.models.events import Source, VerifiedEvent
from daily_digest.models.release import IndicatorRelease
from daily_digest.models.story import StoryEvent
from daily_digest.models.weekly import (
    WEEKLY_SECTION_ORDER,
    ExcludedStory,
    ExpectationView,
    StoryLifecycle,
    TimelineMilestone,
    WeeklyDigestInput,
    WeeklyReleaseContext,
    WeeklyReleaseStage,
    WeeklySection,
    WeeklyStoryBundle,
    WeeklyStoryExclusion,
)
from daily_digest.reporting.assembler import (
    DigestInputError,
    Labels,
    approved_sources,
    digest_development,
    exclusion_reason,
    issuer_name,
    produced_milestone,
    release_figures,
    source_rank,
    story_for,
)

_ESTABLISHED = frozenset({VerificationDecision.NEW, VerificationDecision.UPDATE})


def is_macro(developments: Sequence[DigestDevelopment]) -> bool:
    """Whether a story's reportable developments are macro and trade releases."""
    return any(
        d.intelligence_domain is IntelligenceDomain.MACROECONOMICS_TRADE for d in developments
    )


def route_weekly_section(
    *,
    open_signal: bool,
    carry_forward: bool,
    macro: bool,
    tracked_before_window: bool,
) -> WeeklySection:
    """The one section a story belongs to.

    1. A report-eligible developing signal still open at the week's end -
       this week's, or carried forward - is Watch Ahead.
    2. Otherwise a macro release story is Macro & Trade Weekly Pulse.
    3. Otherwise a story first seen this week is New Developments, including
       one that was first a MONITOR and was confirmed before the week ended.
    4. Otherwise it existed before the week, and is Story Progression.
    """
    if open_signal or carry_forward:
        return WeeklySection.WATCH_AHEAD
    if macro:
        return WeeklySection.MACRO_TRADE_PULSE
    if not tracked_before_window:
        return WeeklySection.NEW_DEVELOPMENTS
    return WeeklySection.STORY_PROGRESSION


@dataclass(frozen=True)
class _Point:
    """One verified step before it is bounded and dated for the writer."""

    at: datetime
    view: TimelineMilestone


def _points(
    story: StoryEvent,
    linked: dict[str, tuple[VerifiedEvent, bool]],
    unapplied: Sequence[tuple[VerifiedEvent, bool]],
    window: ReportingWindow,
) -> list[_Point]:
    """The story's verified steps up to the window's end, oldest first.

    ``linked`` maps a milestone id to the verdict that produced it and whether
    that verdict is offered as reportable; ``unapplied`` are this week's
    verdicts on the story whose plans the snapshot does not hold."""
    points = []
    for milestone in story.milestones:
        if milestone.recorded_at >= window.end:
            continue
        event, reportable = linked.get(milestone.milestone_id, (None, False))
        points.append(
            _Point(
                milestone.recorded_at,
                TimelineMilestone(
                    milestone_id=milestone.milestone_id,
                    recorded_on=window.local(milestone.recorded_at).date(),
                    occurred_on=milestone.occurred_on,
                    decision=milestone.decision,
                    description=milestone.description,
                    in_window=window.contains(milestone.recorded_at),
                    reportable=reportable,
                    development_id=event.candidate.candidate_id if event is not None else None,
                ),
            )
        )
    for event, reportable in unapplied:
        points.append(_unapplied_point(event, reportable, window))
    points.sort(key=lambda p: p.at)
    return points


def _unapplied_point(event: VerifiedEvent, reportable: bool, window: ReportingWindow) -> _Point:
    return _Point(
        event.verified_at,
        TimelineMilestone(
            recorded_on=window.local(event.verified_at).date(),
            occurred_on=event.confirmed_event_date,
            decision=event.decision,
            description=event.new_state or event.candidate.headline,
            in_window=window.contains(event.verified_at),
            reportable=reportable,
            development_id=event.candidate.candidate_id,
        ),
    )


def _bound_prior(points: list[_Point], limit: int) -> list[_Point]:
    """The origin plus the most recent steps before the week."""
    if len(points) <= limit:
        return points
    recent = points[-limit:]
    return recent if points[0] in recent else [points[0], *recent[1:]]


def _bound_week(points: list[_Point], limit: int) -> list[_Point]:
    """At most ``limit`` of the week's steps. Kept first: the first and the
    last (the start and end of the week's progression), then every change of
    decision (the transitions), then reportable steps, then the rest, each
    group oldest first. Returned in chronological order."""
    if len(points) <= limit:
        return points
    first, last = 0, len(points) - 1
    transitions = [
        i for i in range(1, len(points)) if points[i].view.decision != points[i - 1].view.decision
    ]
    reportable = [i for i, p in enumerate(points) if p.view.reportable]
    order = list(dict.fromkeys([first, last, *transitions, *reportable, *range(len(points))]))
    return [points[i] for i in sorted(order[:limit])]


def _open_signal(points: Sequence[_Point]) -> bool:
    """Whether a reportable MONITOR follows the last established step."""
    established = [i for i, p in enumerate(points) if p.view.decision in _ESTABLISHED]
    after = points[established[-1] + 1 :] if established else points
    return any(p.view.reportable and p.view.decision is VerificationDecision.MONITOR for p in after)


def _bundle_sources(
    ref: str, events: Sequence[VerifiedEvent], limits: WeeklyDigestLimits
) -> tuple[DigestSource, ...]:
    """Approved sources of the reportable developments: strongest first, and
    within one rank the most recent verdict's first, since the end of the
    week's progression is what an item most needs to evidence."""
    seen: dict[str, tuple[Source, datetime]] = {}
    for event in sorted(events, key=lambda e: e.verified_at, reverse=True):
        for source in approved_sources(event):
            seen.setdefault(source.dedupe_key, (source, event.verified_at))
    ranked = sorted(
        seen.values(), key=lambda s: (*source_rank(s[0]), -s[1].timestamp(), s[0].dedupe_key)
    )[: limits.max_sources_offered]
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
        for index, (source, _) in enumerate(ranked, start=1)
    )


def _stage(
    release: IndicatorRelease,
    *,
    recorded_at: datetime,
    occurred_on: date | None,
    window: ReportingWindow,
    indicators: EconomicIndicatorsConfig,
) -> WeeklyReleaseStage:
    return WeeklyReleaseStage(
        kind=release.kind,
        issuer_id=release.issuer_id,
        issuer_name=issuer_name(release.issuer_id, indicators),
        recorded_on=window.local(recorded_at).date(),
        occurred_on=occurred_on,
        in_window=window.contains(recorded_at),
        figures=release_figures(release, indicators),
    )


def _release_context(
    story: StoryEvent | None,
    unapplied: Sequence[VerifiedEvent],
    window: ReportingWindow,
    indicators: EconomicIndicatorsConfig,
) -> WeeklyReleaseContext | None:
    """The release story as it stood at the window's end.

    Stages the ledger holds come from its milestones; a reportable verdict
    whose plan the snapshot does not hold is its own stage. Expectations and
    the comparison are ``release_history``'s, never recomputed here, and the
    comparison is shown only when the latest outturn came this week."""
    milestones = (
        tuple(m for m in story.milestones if m.recorded_at < window.end)
        if story is not None
        else ()
    )
    staged = [(m.release, m.recorded_at, m.occurred_on) for m in milestones if m.release]
    staged += [
        (e.candidate.release, e.verified_at, e.confirmed_event_date)
        for e in unapplied
        if e.candidate.release is not None
    ]
    if not staged:
        return None
    staged.sort(key=lambda s: s[1])
    stages = tuple(
        _stage(r, recorded_at=at, occurred_on=on, window=window, indicators=indicators)
        for r, at, on in staged
    )
    first = staged[0][0]
    indicator = indicators.get(first.indicator_id)
    labels = {f.measure: f for stage in stages for f in stage.figures}

    expectations: tuple[ExpectationView, ...] = ()
    comparisons: tuple[ReleaseComparisonView, ...] = ()
    if story is not None and story.release_identity is not None:
        history = release_history(story.model_copy(update={"milestones": milestones}))
        assert history is not None  # a release story always has a history
        originals = {s.release.issuer_id: s for s in history.original_expectations}
        views = []
        for latest in history.latest_expectations:
            original = originals[latest.release.issuer_id]
            for figure in latest.release.figures:
                earliest = original.release.figure(figure.measure)
                if earliest is None:
                    continue
                views.append(
                    ExpectationView(
                        measure=figure.measure,
                        label=labels[figure.measure].label,
                        unit=labels[figure.measure].unit,
                        issuer_name=issuer_name(latest.release.issuer_id, indicators),
                        original_value=earliest.value,
                        original_recorded_on=window.local(original.recorded_at).date(),
                        latest_value=figure.value,
                        latest_recorded_on=window.local(latest.recorded_at).date(),
                    )
                )
        expectations = tuple(views)
        latest_outturn = history.latest_outturn
        if latest_outturn is not None and window.contains(latest_outturn.recorded_at):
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
    return WeeklyReleaseContext(
        indicator_id=first.indicator_id,
        indicator_name=indicator.name if indicator is not None else first.indicator_id,
        geography=indicator.geography if indicator is not None else "",
        reference_period=first.reference_period,
        stages=stages,
        expectations=expectations,
        comparisons=comparisons,
    )


@dataclass
class _Group:
    """One story's verdicts, before it becomes a bundle."""

    story: StoryEvent | None
    events: list[tuple[VerifiedEvent, bool]]
    """Each verdict and whether it is offered as reportable."""

    carry_forward: bool = False


def _build(
    group: _Group,
    *,
    window: ReportingWindow,
    labels: Labels,
    indicators: EconomicIndicatorsConfig,
    limits: WeeklyDigestLimits,
) -> tuple[WeeklySection, WeeklyStoryBundle]:
    """The bundle for one story, with a placeholder ref."""
    story = group.story
    reportable = [e for e, ok in group.events if ok]
    reportable.sort(key=lambda e: (e.verified_at, e.candidate.candidate_id))
    developments = tuple(digest_development(e, story, labels) for e in reportable)

    if story is not None:
        linked: dict[str, tuple[VerifiedEvent, bool]] = {}
        unapplied: list[tuple[VerifiedEvent, bool]] = []
        for event, ok in group.events:
            milestone = produced_milestone(story, event)
            if milestone is not None:
                linked[milestone.milestone_id] = (event, ok)
            elif window.contains(event.verified_at):
                unapplied.append((event, ok))
        points = _points(story, linked, unapplied, window)
        title, domain = story.canonical_title, story.intelligence_domains[0]
        entities, geographies = story.entities, story.geographies
        first_seen, tracked_before = story.first_seen, story.first_seen < window.start
    else:
        event = reportable[0]
        points = [_unapplied_point(event, True, window)]
        unapplied = [(event, True)]
        title, domain = event.candidate.headline, event.candidate.intelligence_domain
        entities, geographies = event.candidate.entities, event.candidate.countries
        first_seen, tracked_before = event.verified_at, False

    prior = [p for p in points if p.at < window.start]
    week = [p for p in points if window.contains(p.at)]
    kept_prior = _bound_prior(prior, limits.max_prior_milestones)
    kept_week = _bound_week(week, limits.max_week_milestones)
    latest = points[-1].view
    open_signal = _open_signal(points)
    section = route_weekly_section(
        open_signal=open_signal,
        carry_forward=group.carry_forward,
        macro=is_macro(developments),
        tracked_before_window=tracked_before,
    )
    bundle = WeeklyStoryBundle(
        ref="E00",
        section=section,
        story_id=story.event_id if story is not None else None,
        title=title,
        intelligence_domain=domain,
        monitoring_area=labels.area(domain),
        entities=entities,
        geographies=geographies,
        first_seen_on=window.local(first_seen).date(),
        tracked_before_window=tracked_before,
        carry_forward=group.carry_forward,
        open_signal=open_signal,
        lifecycle=StoryLifecycle.of(latest.decision),
        latest=latest,
        last_material_change_on=latest.recorded_on,
        prior_milestones=tuple(p.view for p in kept_prior),
        omitted_prior_milestones=len(prior) - len(kept_prior),
        week_milestones=tuple(p.view for p in kept_week),
        omitted_week_milestones=len(week) - len(kept_week),
        developments=developments,
        release=_release_context(story, [e for e, ok in unapplied if ok], window, indicators),
        sources=_bundle_sources("E00", reportable, limits),
    )
    return section, bundle


def _carry_forward_event(
    story: StoryEvent, candidates: Sequence[VerifiedEvent], window: ReportingWindow
) -> VerifiedEvent | None:
    """The latest supplied report-eligible MONITOR on ``story`` that is still
    the story's open state at the window's end, if there is one.

    It must have produced a milestone (exact provenance), the story's latest
    milestone at the window's end must be a MONITOR, and no NEW or UPDATE may
    have been verified after it."""
    history = [m for m in story.milestones if m.recorded_at < window.end]
    if not history or history[-1].decision is not VerificationDecision.MONITOR:
        return None
    established = [m.recorded_at for m in history if m.decision in _ESTABLISHED]
    since = established[-1] if established else None
    open_events = [
        e
        for e in candidates
        if produced_milestone(story, e) is not None and (since is None or e.verified_at > since)
    ]
    return max(open_events, key=lambda e: e.verified_at, default=None)


def assemble_weekly_input(
    verified: Sequence[VerifiedEvent],
    *,
    stories: Sequence[StoryEvent],
    window: ReportingWindow,
    event_types: EventTypesConfig,
    domains: MonitoringDomainsConfig,
    indicators: EconomicIndicatorsConfig,
    limits: WeeklyDigestLimits,
) -> WeeklyDigestInput:
    """Build the one packet a Weekly Digest may be written from.

    Args:
        verified: every verified development of the week's runs, eligible or
            not, plus any earlier runs supplied so that a still-open
            report-eligible signal can be carried forward. Validated verdicts
            only.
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
    excluded: dict[str, ExcludedDevelopment] = {}
    groups: dict[str, _Group] = {}
    lookback: dict[str, list[VerifiedEvent]] = {}

    def _exclude(event: VerifiedEvent, reason: ExclusionReason) -> None:
        excluded[event.candidate.candidate_id] = ExcludedDevelopment(
            development_id=event.candidate.candidate_id,
            decision=event.decision,
            report_eligible=event.report_eligible,
            verified_at=event.verified_at,
            reason=reason,
            headline=event.candidate.headline,
        )

    for event in verified:
        reason = exclusion_reason(event, window)
        if reason is ExclusionReason.OUTSIDE_WINDOW:
            _exclude(event, reason)
            if (
                event.verified_at < window.start
                and event.decision is VerificationDecision.MONITOR
                and event.report_eligible
            ):
                story = story_for(event, stories)
                if story is not None:
                    lookback.setdefault(story.event_id, []).append(event)
            continue
        if reason is not None:
            _exclude(event, reason)
        if event.decision in NOT_REPORTABLE_DECISIONS:
            continue  # never a milestone, so never even context
        story = story_for(event, stories)
        key = story.event_id if story is not None else event.candidate.candidate_id
        groups.setdefault(key, _Group(story, [])).events.append((event, reason is None))

    by_id = {story.event_id: story for story in stories}
    for story_id, candidates in lookback.items():
        group = groups.get(story_id)
        if group is not None and any(ok for _, ok in group.events):
            continue  # reportable this week: the earlier signal is context
        chosen = _carry_forward_event(by_id[story_id], candidates, window)
        if chosen is None:
            continue
        del excluded[chosen.candidate.candidate_id]
        if group is None:
            group = groups.setdefault(story_id, _Group(by_id[story_id], []))
        group.events.append((chosen, True))
        group.carry_forward = True

    built: list[tuple[WeeklySection, WeeklyStoryBundle]] = []
    excluded_stories: list[ExcludedStory] = []
    for group in groups.values():
        if not any(ok for _, ok in group.events):
            if group.story is not None:
                latest = max(group.events, key=lambda pair: pair[0].verified_at)[0]
                excluded_stories.append(
                    ExcludedStory(
                        story_id=group.story.event_id,
                        title=group.story.canonical_title,
                        latest_decision=latest.decision,
                        reason=WeeklyStoryExclusion.NO_REPORTABLE_DEVELOPMENT,
                        development_ids=tuple(e.candidate.candidate_id for e, _ in group.events),
                    )
                )
            continue
        built.append(
            _build(group, window=window, labels=labels, indicators=indicators, limits=limits)
        )

    built.sort(
        key=lambda b: (
            WEEKLY_SECTION_ORDER.index(b[0]),
            b[1].carry_forward,
            b[1].developments[0].verified_at,
            b[1].developments[0].development_id,
        )
    )
    bundles = []
    for index, (_, bundle) in enumerate(built, start=1):
        ref = f"E{index:02d}"
        bundles.append(
            bundle.model_copy(
                update={
                    "ref": ref,
                    "sources": tuple(
                        s.model_copy(update={"ref": f"{ref}-S{n}"})
                        for n, s in enumerate(bundle.sources, start=1)
                    ),
                }
            )
        )

    return WeeklyDigestInput(
        window=window,
        verified_count=len(verified),
        in_window_count=sum(1 for e in verified if window.contains(e.verified_at)),
        bundles=tuple(bundles),
        excluded=tuple(excluded.values()),
        excluded_stories=tuple(excluded_stories),
    )
