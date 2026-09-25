"""Builders for Daily Digest tests: configuration, windows, verdicts, drafts."""

from datetime import UTC, date, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

from daily_digest.config import (
    load_app_config,
    load_economic_indicators_config,
    load_event_types_config,
    load_monitoring_domains_config,
)
from daily_digest.config.schema import (
    DailyDigestLimits,
    EconomicIndicatorsConfig,
    EventTypesConfig,
    MonitoringDomainsConfig,
)
from daily_digest.models import (
    IntelligenceDomain,
    StoryEvent,
    StoryMilestone,
    StoryStatus,
    VerificationDecision,
    VerifiedEvent,
    new_milestone_id,
    new_story_event_id,
)
from daily_digest.models.digest import DailyDigestInput, ReportingWindow
from daily_digest.models.events import CandidateEvent
from daily_digest.models.release import IndicatorFigure, IndicatorRelease, ReleaseIdentity
from daily_digest.reporting.assembler import assemble_daily_input
from daily_digest.reporting.evaluation import DigestScenario, load_scenarios
from daily_digest.reporting.schema import (
    DailyDigestDraft,
    DraftBodyItem,
    DraftOmission,
    DraftSummaryBullet,
)
from tests.factories import make_candidate, make_source, make_verified

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
FIXTURE = Path(__file__).resolve().parent.parent / "evals" / "cases" / "daily_digest_v1.jsonl"

WINDOW_START = datetime(2026, 9, 24, 2, 0, tzinfo=UTC)
WINDOW_END = datetime(2026, 9, 25, 2, 0, tzinfo=UTC)
IN_WINDOW = datetime(2026, 9, 24, 20, 0, tzinfo=UTC)
BEFORE_WINDOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


def window() -> ReportingWindow:
    return ReportingWindow(start=WINDOW_START, end=WINDOW_END, timezone="Asia/Dubai")


@cache
def event_types() -> EventTypesConfig:
    return load_event_types_config(CONFIG_DIR)


@cache
def domains() -> MonitoringDomainsConfig:
    return load_monitoring_domains_config(CONFIG_DIR)


@cache
def indicators() -> EconomicIndicatorsConfig:
    return load_economic_indicators_config(CONFIG_DIR)


@cache
def limits() -> DailyDigestLimits:
    return load_app_config(CONFIG_DIR).reporting.daily


@cache
def scenarios() -> tuple[DigestScenario, ...]:
    return load_scenarios(FIXTURE)


def scenario(scenario_id: str) -> DigestScenario:
    return next(s for s in scenarios() if s.id == scenario_id)


def assemble(
    verified: list[VerifiedEvent] | tuple[VerifiedEvent, ...],
    stories: list[StoryEvent] | tuple[StoryEvent, ...] = (),
    **overrides: Any,
) -> DailyDigestInput:
    kwargs: dict[str, Any] = {
        "stories": stories,
        "window": window(),
        "event_types": event_types(),
        "domains": domains(),
        "indicators": indicators(),
        "limits": limits(),
    } | overrides
    return assemble_daily_input(verified, **kwargs)


_offset = {"n": 0}


def in_window() -> datetime:
    """A distinct moment inside the window, so verdicts never share one."""
    _offset["n"] += 1
    return IN_WINDOW + timedelta(seconds=_offset["n"])


def verdict(
    *,
    decision: VerificationDecision = VerificationDecision.NEW,
    report_eligible: bool = True,
    should_track: bool = True,
    story_id: str | None = None,
    verified_at: datetime | None = None,
    candidate: CandidateEvent | None = None,
    **candidate_overrides: Any,
) -> VerifiedEvent:
    """A verdict in the window, eligible by default."""
    return make_verified(
        candidate=candidate or make_candidate(**candidate_overrides),
        decision=decision,
        canonical_event_id=story_id,
        report_eligible=report_eligible,
        should_track=should_track,
        verified_at=verified_at or in_window(),
    )


def story(
    *,
    title: str = "A tracked development",
    milestones: tuple[StoryMilestone, ...] = (),
    first_seen: datetime = BEFORE_WINDOW,
    identity: ReleaseIdentity | None = None,
    domain: IntelligenceDomain = IntelligenceDomain.OCEAN_CARRIERS,
    status: StoryStatus = StoryStatus.ACTIVE,
) -> StoryEvent:
    last = max([first_seen, *(m.recorded_at for m in milestones)])
    return StoryEvent(
        event_id=new_story_event_id(),
        canonical_title=title,
        first_seen=first_seen,
        last_material_update=last,
        current_status=status,
        intelligence_domains=(domain,),
        event_type="SERVICE_LAUNCH" if identity is None else "INDICATOR_ACTUAL",
        current_summary="What is known so far.",
        milestones=milestones,
        sources=(make_source(),),
        release_identity=identity,
    )


def milestone(
    recorded_at: datetime,
    description: str = "An earlier step.",
    *,
    decision: VerificationDecision = VerificationDecision.UPDATE,
    release: IndicatorRelease | None = None,
    occurred_on: date | None = None,
) -> StoryMilestone:
    return StoryMilestone(
        milestone_id=new_milestone_id(),
        occurred_on=occurred_on,
        recorded_at=recorded_at,
        description=description,
        decision=decision,
        release=release,
    )


def release(
    kind: str,
    value: float,
    *,
    issuer: str = "fcsc",
    indicator: str = "uae-gdp",
    period: str = "2025",
    previous: float | None = None,
    previous_period: str | None = None,
) -> IndicatorRelease:
    return IndicatorRelease(
        indicator_id=indicator,
        reference_period=period,
        kind=kind,
        issuer_id=issuer,
        figures=(
            IndicatorFigure(
                measure="real-growth-yoy-pct",
                value=value,
                previous_value=previous,
                previous_period=previous_period,
            ),
        ),
    )


def draft_for(
    packet: DailyDigestInput, refs: list[str] | None = None, **overrides: Any
) -> DailyDigestDraft:
    """A valid draft selecting ``refs`` (default: every entry up to the caps),
    worded only from the entries' own facts."""
    chosen = (
        refs if refs is not None else [e.ref for e in packet.entries][: limits().max_body_items]
    )
    items = []
    for ref in chosen:
        entry = packet.entry(ref)
        assert entry is not None
        first = entry.developments[0]
        items.append(
            DraftBodyItem(
                entry_ref=ref,
                headline=first.headline,
                development=" ".join(filter(None, (first.summary, first.previous_state))),
                why_it_matters=(
                    first.dpworld_relevance.rationale
                    if first.dpworld_relevance is not None
                    else "It bears on the region's trade."
                ),
                source_refs=(entry.sources[0].ref,),
                selection_rationale="Material to DP World GCC.",
            )
        )
    fields: dict[str, Any] = {
        "body_items": tuple(items),
        "executive_summary": (
            DraftSummaryBullet(
                text=items[0].headline if items else "Nothing.",
                entry_refs=(items[0].entry_ref,) if items else (),
            ),
        )
        if items
        else (),
        "omitted_entries": tuple(
            DraftOmission(entry_ref=e.ref, reason="Lower priority today.")
            for e in packet.entries
            if e.ref not in chosen
        ),
    }
    return DailyDigestDraft(**(fields | overrides))
