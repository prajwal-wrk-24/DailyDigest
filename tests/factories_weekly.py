"""Builders for Weekly Digest tests: the frozen fixture, windows, verdicts, drafts."""

from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

from daily_digest.config import load_app_config
from daily_digest.config.schema import WeeklyDigestLimits
from daily_digest.models import StoryEvent, VerifiedEvent
from daily_digest.models.digest import ReportingWindow
from daily_digest.models.weekly import WeeklyDigestInput, WeeklySection
from daily_digest.reporting.weekly_assembler import assemble_weekly_input
from daily_digest.reporting.weekly_evaluation import (
    WeeklyScenario,
    assemble_weekly_scenario,
    bundle_for,
    load_weekly_scenarios,
)
from daily_digest.reporting.weekly_schema import (
    WeeklyDigestDraft,
    WeeklyDraftBullet,
    WeeklyDraftItem,
    WeeklyDraftOmission,
)
from tests.factories_reporting import CONFIG_DIR, domains, event_types, indicators

WEEKLY_FIXTURE = (
    Path(__file__).resolve().parent.parent / "evals" / "cases" / "weekly_digest_v1.jsonl"
)

WEEK_START = datetime(2026, 9, 19, 20, 0, tzinfo=UTC)  # Sunday 20 September, 00:00 Dubai
WEEK_END = datetime(2026, 9, 26, 20, 0, tzinfo=UTC)  # Sunday 27 September, 00:00 Dubai
MIDWEEK = datetime(2026, 9, 23, 8, 0, tzinfo=UTC)
LAST_WEEK = datetime(2026, 9, 15, 8, 0, tzinfo=UTC)
LONG_AGO = datetime(2026, 3, 1, 8, 0, tzinfo=UTC)


def week() -> ReportingWindow:
    return ReportingWindow(start=WEEK_START, end=WEEK_END, timezone="Asia/Dubai")


def day(n: int, hour: int = 8) -> datetime:
    """A moment on day ``n`` of the week (0 = Sunday), in UTC."""
    return WEEK_START + timedelta(days=n, hours=hour)


@cache
def weekly_limits() -> WeeklyDigestLimits:
    return load_app_config(CONFIG_DIR).reporting.weekly


@cache
def weekly_scenarios() -> tuple[WeeklyScenario, ...]:
    return load_weekly_scenarios(WEEKLY_FIXTURE)


def weekly_scenario(scenario_id: str) -> WeeklyScenario:
    return next(s for s in weekly_scenarios() if s.id == scenario_id)


def weekly_packet(scenario_id: str = "full_week", **overrides: Any) -> WeeklyDigestInput:
    kwargs: dict[str, Any] = {
        "event_types": event_types(),
        "domains": domains(),
        "indicators": indicators(),
        "limits": weekly_limits(),
    } | overrides
    return assemble_weekly_scenario(weekly_scenario(scenario_id), **kwargs)


def assemble_week(
    verified: list[VerifiedEvent] | tuple[VerifiedEvent, ...],
    stories: list[StoryEvent] | tuple[StoryEvent, ...] = (),
    **overrides: Any,
) -> WeeklyDigestInput:
    kwargs: dict[str, Any] = {
        "stories": stories,
        "window": week(),
        "event_types": event_types(),
        "domains": domains(),
        "indicators": indicators(),
        "limits": weekly_limits(),
    } | overrides
    return assemble_weekly_input(verified, **kwargs)


def label_key_ref(scenario_id: str, key: str) -> str:
    """The packet ref of a labelled story in a fixture scenario."""
    s = weekly_scenario(scenario_id)
    label = next(label for label in s.story_labels if label.key == key)
    bundle = bundle_for(s, weekly_packet(scenario_id), label)
    assert bundle is not None
    return bundle.ref


def weekly_draft_for(
    packet: WeeklyDigestInput, refs: list[str] | None = None, **overrides: Any
) -> WeeklyDigestDraft:
    """A valid draft selecting ``refs`` (default: every story up to the caps),
    worded only from each bundle's own facts."""
    limits = weekly_limits()
    if refs is None:
        refs, watch = [], 0
        for candidate in packet.bundles:
            if len(refs) == limits.max_body_items:
                break
            if candidate.section is WeeklySection.WATCH_AHEAD:
                if watch == limits.max_watch_ahead_items:
                    continue
                watch += 1
            refs.append(candidate.ref)
    items = []
    for ref in refs:
        bundle = packet.bundle(ref)
        assert bundle is not None
        last = bundle.developments[-1]
        items.append(
            WeeklyDraftItem(
                entry_ref=ref,
                headline=last.headline,
                what_changed=last.summary,
                why_it_matters=(
                    last.dpworld_relevance.rationale
                    if last.dpworld_relevance is not None
                    else "It bears on the region's trade."
                ),
                source_refs=(bundle.sources[0].ref,),
                selection_rationale="Material to DP World GCC this week.",
            )
        )
    bullets = tuple(
        WeeklyDraftBullet(text=item.headline, entry_refs=(item.entry_ref,))
        for item in items[: min(limits.min_summary_bullets, len(items))]
    )
    fields: dict[str, Any] = {
        "body_items": tuple(items),
        "executive_summary": bullets,
        "omitted_entries": tuple(
            WeeklyDraftOmission(entry_ref=b.ref, reason="Lower priority this week.")
            for b in packet.bundles
            if b.ref not in refs
        ),
    }
    return WeeklyDigestDraft(**(fields | overrides))
