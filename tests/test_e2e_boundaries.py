"""Reporting-window boundaries and future-ledger leakage (Milestone 8).

The contract is ``[start, end)`` on the verification time, read in
Asia/Dubai: a development verified one microsecond before the end belongs to
the window, one verified at the end belongs to the next. Timestamps are built
timezone-aware in Asia/Dubai, never naive.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from daily_digest.models.digest import ExclusionReason, ReportingWindow
from daily_digest.models.enums import VerificationDecision
from tests.factories_reporting import assemble, milestone, story, verdict
from tests.factories_weekly import assemble_week

DUBAI = ZoneInfo("Asia/Dubai")
DAILY_END = datetime(2026, 9, 15, 7, 0, tzinfo=DUBAI)
WEEK_START = datetime(2026, 9, 13, 0, 0, tzinfo=DUBAI)
WEEK_END = datetime(2026, 9, 20, 0, 0, tzinfo=DUBAI)
SECOND = timedelta(seconds=1)
TICK = timedelta(microseconds=1)


def _cases(start: datetime, end: datetime) -> list[tuple[str, datetime, bool]]:
    return [
        ("one second before the start", start - SECOND, False),
        ("exactly at the start", start, True),
        ("one microsecond before the end", end - TICK, True),
        ("exactly at the end", end, False),
        ("one second after the end", end + SECOND, False),
    ]


@pytest.mark.parametrize(
    ("label", "at", "inside"), _cases(DAILY_END - timedelta(hours=24), DAILY_END)
)
def test_daily_window_is_start_inclusive_end_exclusive(
    label: str, at: datetime, inside: bool
) -> None:
    window = ReportingWindow.ending(DAILY_END, timezone="Asia/Dubai")
    development = verdict(should_track=False, verified_at=at, headline=f"Verified {label}")

    packet = assemble([development], window=window)

    offered = {d for e in packet.entries for d in e.development_ids}
    assert (development.candidate.candidate_id in offered) is inside
    if not inside:
        assert packet.excluded[0].reason is ExclusionReason.OUTSIDE_WINDOW


@pytest.mark.parametrize(("label", "at", "inside"), _cases(WEEK_START, WEEK_END))
def test_weekly_window_is_start_inclusive_end_exclusive(
    label: str, at: datetime, inside: bool
) -> None:
    window = ReportingWindow(start=WEEK_START, end=WEEK_END, timezone="Asia/Dubai")
    development = verdict(should_track=False, verified_at=at, headline=f"Verified {label}")

    packet = assemble_week([development], window=window)

    offered = {d for b in packet.bundles for d in b.development_ids}
    assert (development.candidate.candidate_id in offered) is inside


def test_the_digest_date_is_the_local_date_at_the_end() -> None:
    window = ReportingWindow.ending(DAILY_END, timezone="Asia/Dubai")
    assert window.digest_date.isoformat() == "2026-09-15"
    assert window.end.utcoffset() == timedelta(0)  # stored in UTC, read in Dubai


def test_weekly_ignores_milestones_recorded_at_or_after_the_end() -> None:
    """A ledger snapshot taken after the week already holds later history; the
    week's bundle must stop at its window's end."""
    window = ReportingWindow(start=WEEK_START, end=WEEK_END, timezone="Asia/Dubai")
    inside = WEEK_END - TICK
    first = milestone(WEEK_START - timedelta(days=30), "Opened.", decision=VerificationDecision.NEW)
    this_week = milestone(inside, "Progressed this week.")
    at_end = milestone(WEEK_END, "Recorded at the end: next week's.")
    after = milestone(WEEK_END + timedelta(days=1), "Recorded the next day.")
    tracked = story(
        milestones=(first, this_week, at_end, after), first_seen=WEEK_START - timedelta(days=30)
    )
    development = verdict(
        decision=VerificationDecision.UPDATE, story_id=tracked.event_id, verified_at=inside
    )

    packet = assemble_week([development], [tracked], window=window)

    shown = packet.bundles[0].milestone_ids
    assert this_week.milestone_id in shown
    assert at_end.milestone_id not in shown and after.milestone_id not in shown
    assert packet.bundles[0].latest.description == "Progressed this week."


def test_daily_context_ignores_milestones_recorded_at_or_after_the_end() -> None:
    window = ReportingWindow.ending(DAILY_END, timezone="Asia/Dubai")
    earlier = milestone(DAILY_END - timedelta(days=3), "An earlier step.")
    later = milestone(DAILY_END + SECOND, "Tomorrow's step.")
    tracked = story(milestones=(earlier, later))
    development = verdict(
        decision=VerificationDecision.UPDATE,
        story_id=tracked.event_id,
        verified_at=DAILY_END - SECOND,
    )

    packet = assemble([development], [tracked], window=window)

    context = packet.entries[0].story
    assert context is not None
    assert [m.milestone_id for m in context.prior_milestones] == [earlier.milestone_id]
