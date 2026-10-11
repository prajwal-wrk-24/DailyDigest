"""Every state the application can produce, held by the schema (migration 0001).

``test_postgres_schema`` proves each constraint refuses what it should. This module
proves the other half, which is what freezing the migration depends on: every *valid*
state - every verdict shape, window, attempt history and report the shadow runtime
writes today - is accepted, and the stored order reads back exactly.

Everything is written as the runtime role inside a transaction that is rolled back.
"""

import random
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
import pytest
from psycopg.types.json import Jsonb

from daily_digest.config.schema import WEEKDAYS
from daily_digest.db.connection import Connection
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.identifiers import (
    new_candidate_id,
    new_digest_id,
    new_milestone_id,
    new_research_run_id,
    new_story_event_id,
)
from daily_digest.shadow.postgres import VERDICTS_IN_ORDER
from daily_digest.shadow.records import daily_run_id, daily_window, weekly_run_id, weekly_window
from tests.postgres_rows import (
    NOW,
    RUN_ID,
    Chain,
    artifact_row,
    attempt_row,
    digest_row,
    domain_row,
    milestone_row,
    refused,
    run_row,
    scalar,
    story_row,
    verified_row,
    violates,
)
from tests.postgres_support import APP_ROLE, insert

pytestmark = pytest.mark.postgres

DOMAINS = tuple(str(d) for d in MonitoringDomain)


def utc(month: int, day: int, hour: int = 0, *, year: int = 2026) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Run windows are calendar spans in the run's own timezone
# ---------------------------------------------------------------------------

ACCEPTED_WINDOWS = {
    "Dubai daily": ("Asia/Dubai", "daily", utc(9, 29, 20), utc(9, 30, 20)),
    "Dubai weekly": ("Asia/Dubai", "weekly", utc(9, 26, 20), utc(10, 3, 20)),
    "London daily, an ordinary summer day": (
        "Europe/London",
        "daily",
        utc(6, 1, 23),
        utc(6, 2, 23),
    ),
    "London daily on the spring-forward day, 23 elapsed hours": (
        "Europe/London",
        "daily",
        utc(3, 29, 0),
        utc(3, 29, 23),
    ),
    "London daily on the fall-back day, 25 elapsed hours": (
        "Europe/London",
        "daily",
        utc(10, 24, 23),
        utc(10, 26, 0),
    ),
    "London weekly across the spring-forward, 167 elapsed hours": (
        "Europe/London",
        "weekly",
        utc(3, 29, 0),
        utc(4, 4, 23),
    ),
    "London weekly across the fall-back, 169 elapsed hours": (
        "Europe/London",
        "weekly",
        utc(10, 24, 23),
        utc(11, 1, 0),
    ),
    "New York daily on the spring-forward day": (
        "America/New_York",
        "daily",
        utc(3, 8, 5),
        utc(3, 9, 4),
    ),
}

REFUSED_WINDOWS = {
    "Dubai: 25 hours is not a day": ("Asia/Dubai", "daily", utc(9, 29, 20), utc(9, 30, 21)),
    "Dubai: 23 hours is not a day": ("Asia/Dubai", "daily", utc(9, 29, 20), utc(9, 30, 19)),
    "Dubai: two days is not a day": ("Asia/Dubai", "daily", utc(9, 29, 20), utc(10, 1, 20)),
    "Dubai: a week is not a day": ("Asia/Dubai", "daily", utc(9, 26, 20), utc(10, 3, 20)),
    "Dubai: a day is not a week": ("Asia/Dubai", "weekly", utc(9, 29, 20), utc(9, 30, 20)),
    "Dubai: six days is not a week": ("Asia/Dubai", "weekly", utc(9, 26, 20), utc(10, 2, 20)),
    "Dubai: eight days is not a week": ("Asia/Dubai", "weekly", utc(9, 26, 20), utc(10, 4, 20)),
    "Dubai: a window that ends before it starts": (
        "Asia/Dubai",
        "daily",
        utc(9, 30, 20),
        utc(9, 29, 20),
    ),
    # Boundaries, but the wrong number of local days across a clock change.
    "London: two local days is not a day": (
        "Europe/London",
        "daily",
        utc(3, 28, 0),
        utc(3, 29, 23),
    ),
    "London: eight local days is not a week": (
        "Europe/London",
        "weekly",
        utc(3, 28, 0),
        utc(4, 5, 23),
    ),
    # A day that is 24 elapsed hours across the spring-forward ends at 01:00 local.
    "London: 24 elapsed hours across the spring-forward": (
        "Europe/London",
        "daily",
        utc(3, 29, 0),
        utc(3, 30, 0),
    ),
    "London: 168 elapsed hours across the spring-forward ends at 01:00 local": (
        "Europe/London",
        "weekly",
        utc(3, 29, 0),
        utc(4, 5, 0),
    ),
}

# Windows whose two ends are exactly 1 (or 7) local calendar dates apart, yet which are
# not whole local days. A date difference alone would accept every one of them: the rule
# also needs both ends to be day boundaries.
NOT_BOUNDARY_WINDOWS = {
    "Dubai: noon to noon, daily": ("Asia/Dubai", "daily", utc(9, 29, 8), utc(9, 30, 8)),
    "Dubai: noon to noon, weekly": ("Asia/Dubai", "weekly", utc(9, 26, 8), utc(10, 3, 8)),
    "Dubai: 06:00 to 06:00, daily": ("Asia/Dubai", "daily", utc(9, 29, 2), utc(9, 30, 2)),
    "London: 02:00 to 02:00 around the spring-forward, daily": (
        "Europe/London",
        "daily",
        utc(3, 29, 1),
        utc(3, 30, 1),
    ),
    "London: 01:00 to 01:00 around the spring-forward, weekly": (
        "Europe/London",
        "weekly",
        utc(3, 22, 1),
        utc(3, 29, 1),
    ),
    "London: starts at midnight, ends an hour after, daily": (
        "Europe/London",
        "daily",
        utc(3, 29, 0),
        utc(3, 30, 0),
    ),
    "London: shifted by an hour around the fall-back, daily": (
        "Europe/London",
        "daily",
        utc(10, 25, 0),
        utc(10, 26, 1),
    ),
}

# Where each clock change falls in 2026, as the run dates whose windows touch it. These
# are zones whose change shifts local time by an hour (London, Azores), skips local
# midnight (Santiago, Beirut, Azores in spring), or repeats it (Havana, Azores in autumn).
TRANSITIONS = {
    "Asia/Dubai (no change)": ("Asia/Dubai", [date(2026, 9, 30), date(2026, 10, 1)]),
    "Europe/London spring": ("Europe/London", [date(2026, 3, 29), date(2026, 3, 30)]),
    "Europe/London autumn": ("Europe/London", [date(2026, 10, 25), date(2026, 10, 26)]),
    "America/Santiago, midnight skipped": (
        "America/Santiago",
        [date(2026, 9, 6), date(2026, 9, 7)],
    ),
    "Asia/Beirut, midnight skipped": ("Asia/Beirut", [date(2026, 3, 29), date(2026, 3, 30)]),
    "Atlantic/Azores, midnight skipped": (
        "Atlantic/Azores",
        [date(2026, 3, 29), date(2026, 3, 30)],
    ),
    "America/Havana, midnight repeated": ("America/Havana", [date(2026, 11, 1), date(2026, 11, 2)]),
    "Atlantic/Azores, midnight repeated": (
        "Atlantic/Azores",
        [date(2026, 10, 25), date(2026, 10, 26)],
    ),
}


def application_windows(tz: str, days: list[date]) -> list[dict[str, Any]]:
    """The run rows the real shadow code makes for these run dates: each day's Daily,
    and the Weeklies ending on it and a week later (so the change falls at the start,
    the end and the middle of a week)."""
    rows: list[dict[str, Any]] = []
    for day in days:
        window = daily_window(day, timezone=tz)
        rows.append(
            run_row(
                daily_run_id(day, timezone=tz),
                timezone=tz,
                run_date=day,
                window_start=window.start,
                window_end=window.end,
            )
        )
        for end_day in (day, day + timedelta(days=7)):
            week = weekly_window(end_day, timezone=tz, week_ends_on=WEEKDAYS[end_day.weekday()])
            rows.append(
                run_row(
                    weekly_run_id(week),
                    kind="weekly",
                    timezone=tz,
                    run_date=week.digest_date,
                    window_start=week.start,
                    window_end=week.end,
                )
            )
    return rows


def window_run(tz: str, kind: str, start: datetime, end: datetime, **o: Any) -> dict[str, Any]:
    try:
        run_date = end.astimezone(ZoneInfo(tz)).date()
    except ZoneInfoNotFoundError:  # a zone Python does not know, for the refusal test
        run_date = end.date()
    return run_row(
        f"window-{kind}-{start:%Y%m%dT%H}-{tz.lower().replace('/', '-')}",
        kind=kind,
        timezone=tz,
        window_start=start,
        window_end=end,
        run_date=run_date,
        **o,
    )


class TestRunWindows:
    @pytest.mark.parametrize("window", ACCEPTED_WINDOWS.values(), ids=list(ACCEPTED_WINDOWS))
    def test_a_window_that_is_whole_local_days_in_its_timezone_is_accepted(
        self, app: Connection, window: tuple[str, str, datetime, datetime]
    ) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "runs", **window_run(*window))

    @pytest.mark.parametrize("window", REFUSED_WINDOWS.values(), ids=list(REFUSED_WINDOWS))
    def test_a_window_that_is_not_one_local_day_or_seven_is_refused(
        self, app: Connection, window: tuple[str, str, datetime, datetime]
    ) -> None:
        with app.transaction(force_rollback=True):
            violates(app, "runs", "runs_window_length", **window_run(*window))

    @pytest.mark.parametrize(
        "window", NOT_BOUNDARY_WINDOWS.values(), ids=list(NOT_BOUNDARY_WINDOWS)
    )
    def test_a_window_that_is_not_made_of_local_day_boundaries_is_refused(
        self, app: Connection, window: tuple[str, str, datetime, datetime]
    ) -> None:
        with app.transaction(force_rollback=True):
            violates(app, "runs", "runs_window_length", **window_run(*window))

    @pytest.mark.parametrize(
        "window", NOT_BOUNDARY_WINDOWS.values(), ids=list(NOT_BOUNDARY_WINDOWS)
    )
    def test_the_date_difference_alone_would_have_accepted_those_windows(
        self, app: Connection, window: tuple[str, str, datetime, datetime]
    ) -> None:
        # Why the boundary check is part of the rule: these ends are exactly 1 (or 7)
        # local dates apart, so a rule made of the date difference alone would pass them.
        tz, kind, start, end = window
        days = scalar(
            app,
            "SELECT (%(end)s::timestamptz AT TIME ZONE %(tz)s)::date "
            "- (%(start)s::timestamptz AT TIME ZONE %(tz)s)::date",
            {"tz": tz, "start": start, "end": end},
        )

        assert days == (1 if kind == "daily" else 7)

    @pytest.mark.parametrize("case", TRANSITIONS.values(), ids=list(TRANSITIONS))
    def test_the_windows_the_application_makes_at_a_clock_change_are_accepted(
        self, app: Connection, case: tuple[str, list[date]]
    ) -> None:
        tz, days = case
        rows = application_windows(tz, days)
        with app.transaction(force_rollback=True):
            for row in rows:
                insert(app, "runs", **row)
            assert scalar(app, "SELECT count(*) FROM dailydigest.runs") == len(rows) == 6

    def test_the_transitions_tested_really_are_irregular(self, app: Connection) -> None:
        # Guard against a test that proves nothing: away from Dubai, at least one window
        # at each change is not 24 elapsed hours, and where midnight is skipped one end
        # reads 01:00 on the local clock rather than 00:00.
        def reads(row: dict[str, Any], column: str) -> str:
            local = scalar(
                app,
                f"SELECT ({column} AT TIME ZONE timezone)::time FROM (SELECT %s::timestamptz "
                f"AS {column}, %s::text AS timezone) t",
                (row[column], row["timezone"]),
            )
            return str(local)

        skipped = {
            "America/Santiago": "01:00:00",
            "Asia/Beirut": "01:00:00",
            "Atlantic/Azores": "01:00:00",
        }
        for name, (tz, days) in TRANSITIONS.items():
            rows = application_windows(tz, days)
            dailies = [r for r in rows if r["kind"] == "daily"]
            elapsed = {r["window_end"] - r["window_start"] for r in dailies}
            if tz == "Asia/Dubai":
                assert elapsed == {timedelta(days=1)}
                continue
            assert elapsed != {timedelta(days=1)}, name
            if "skipped" in name:
                boundaries = {reads(r, c) for r in dailies for c in ("window_start", "window_end")}
                assert skipped[tz] in boundaries, (name, boundaries)

    def test_an_unknown_timezone_is_refused_not_guessed(self, app: Connection) -> None:
        with (
            app.transaction(force_rollback=True),
            pytest.raises(psycopg.errors.InvalidParameterValue),
            app.transaction(),
        ):
            insert(
                app, "runs", **window_run("Mars/Olympus", "daily", utc(9, 29, 20), utc(9, 30, 20))
            )

    @pytest.mark.parametrize(
        "timezone",
        [
            "Asia/Dubai",
            "Europe/London",
            "America/New_York",
            "Australia/Lord_Howe",
            "Pacific/Auckland",
            "America/Santiago",
            "Asia/Beirut",
            "America/Havana",
            "Atlantic/Azores",
        ],
    )
    def test_every_window_the_application_makes_for_a_whole_year_is_accepted(
        self, app: Connection, timezone: str
    ) -> None:
        # The windows are made by the real shadow code, around every clock change of the
        # year: Weeklies ending on every day of the week, in zones that shift by an hour and
        # by half an hour, and that skip or repeat local midnight.
        days = [date(2026, 1, 1) + timedelta(days=n) for n in range(365)]
        rows = application_windows(timezone, days)
        unique = list({row["run_id"]: row for row in rows}.values())
        with app.transaction(force_rollback=True):
            for row in unique:
                insert(app, "runs", **row)
            assert scalar(app, "SELECT count(*) FROM dailydigest.runs") == len(unique) > 365 * 2

    @pytest.mark.parametrize(
        ("abbreviation", "region"),
        [("CET", "Europe/Paris"), ("EET", "Europe/Helsinki"), ("MET", "Europe/Paris"),
         ("WET", "Europe/Lisbon")],
    )  # fmt: skip
    def test_legacy_names_are_read_differently_by_python_and_postgresql(
        self, app: Connection, abbreviation: str, region: str
    ) -> None:
        # Why CET, EET, MET and WET are not supported configuration: PostgreSQL reads them
        # as fixed-offset abbreviations, Python applies daylight saving. A region name agrees.
        moment = utc(7, 1, 0)

        def postgres_hour(name: str) -> int:
            local = scalar(app, "SELECT %s::timestamptz AT TIME ZONE %s", (moment, name))
            return int(local.hour)

        def python_hour(name: str) -> int:
            return moment.astimezone(ZoneInfo(name)).hour

        assert postgres_hour(region) == python_hour(region)
        assert python_hour(abbreviation) == (postgres_hour(abbreviation) + 1) % 24


# ---------------------------------------------------------------------------
# Every verdict / plan combination the application produces
# ---------------------------------------------------------------------------


class World:
    """A run, one domain run and one existing story, for verdicts to act on."""

    def __init__(self, conn: Connection) -> None:
        self.conn = conn
        self.domain_run = new_research_run_id()
        insert(conn, "runs", **run_row())
        insert(conn, "run_attempts", **attempt_row())
        insert(conn, "domain_runs", **domain_row(self.domain_run))
        self.story = new_story_event_id()
        insert(conn, "stories", **story_row(self.story))
        insert(conn, "story_milestones", **milestone_row(new_milestone_id(), self.story))
        self.milestones = {self.story: 1}
        self.ordinal = 0

    def milestone(self, event_id: str, decision: str) -> str:
        milestone_id = new_milestone_id()
        seq = self.milestones[event_id]
        self.milestones[event_id] = seq + 1
        insert(
            self.conn,
            "story_milestones",
            **milestone_row(milestone_id, event_id, seq=seq, decision=decision),
        )
        return milestone_id

    def new_story(self, decision: str) -> tuple[str, str]:
        event_id = new_story_event_id()
        insert(self.conn, "stories", **story_row(event_id))
        self.milestones[event_id] = 0
        return event_id, self.milestone(event_id, decision)

    def add(self, **fields: Any) -> dict[str, Any]:
        self.ordinal += 1
        row = verified_row(new_candidate_id(), self.domain_run, ordinal=self.ordinal, **fields)
        insert(self.conn, "verified_developments", **row)
        return row


def creates(w: World, decision: str, status: str, **flags: Any) -> dict[str, Any]:
    event_id, milestone_id = w.new_story(decision)
    return {
        "decision": decision,
        "plan_action": "CREATE",
        "plan_new_status": status,
        "applied_event_id": event_id,
        "applied_milestone_id": milestone_id,
        **flags,
    }


def updates(w: World, decision: str, **flags: Any) -> dict[str, Any]:
    return {
        "decision": decision,
        "canonical_event_id": w.story,
        "plan_action": "UPDATE",
        "plan_target_event_id": w.story,
        "applied_event_id": w.story,
        "applied_milestone_id": w.milestone(w.story, decision),
        **flags,
    }


def changes_nothing(
    w: World, decision: str, *, matched: bool = False, **flags: Any
) -> dict[str, Any]:
    matching = {"canonical_event_id": w.story} if matched else {}
    return {"decision": decision, "plan_action": "NONE", **matching, **flags}


SHAPES = {
    "NEW creates a story": lambda w: creates(w, "NEW", "ACTIVE"),
    "NEW changes nothing: reportable but not worth tracking": lambda w: changes_nothing(
        w, "NEW", should_track=False
    ),
    "NEW changes nothing: neither reportable nor tracked": lambda w: changes_nothing(
        w, "NEW", should_track=False, report_eligible=False
    ),
    "MONITOR creates a story that is reported (Watchlist)": lambda w: creates(
        w, "MONITOR", "MONITORING"
    ),
    "MONITOR creates a story that is only kept": lambda w: creates(
        w, "MONITOR", "MONITORING", report_eligible=False
    ),
    "MONITOR extends the story it matched": lambda w: updates(w, "MONITOR"),
    "MONITOR matched a story but is not worth extending it": lambda w: changes_nothing(
        w, "MONITOR", matched=True, should_track=False
    ),
    "UPDATE extends the story it matched": lambda w: updates(w, "UPDATE"),
    "UPDATE fills an unknown occurrence date": lambda w: updates(
        w, "UPDATE", event_date_filled=date(2026, 9, 29), confirmed_event_date=date(2026, 9, 29)
    ),
    "DUPLICATE changes nothing": lambda w: changes_nothing(
        w, "DUPLICATE", matched=True, report_eligible=False, should_track=False
    ),
    "STALE changes nothing": lambda w: changes_nothing(
        w, "STALE", report_eligible=False, should_track=False
    ),
    "STALE that named a story changes nothing": lambda w: changes_nothing(
        w, "STALE", matched=True, report_eligible=False, should_track=False
    ),
    "REJECT changes nothing": lambda w: changes_nothing(
        w, "REJECT", report_eligible=False, should_track=False
    ),
}


class TestEveryVerdictShapeIsAccepted:
    @pytest.mark.parametrize("make", SHAPES.values(), ids=list(SHAPES))
    def test_the_shape_is_stored_and_reads_back_with_its_provenance(
        self, app: Connection, make: Any
    ) -> None:
        with app.transaction(force_rollback=True):
            world = World(app)
            fields = make(world)
            world.add(**fields)

            row = app.execute(
                "SELECT decision, plan_action, applied_event_id, applied_milestone_id "
                "FROM dailydigest.verified_developments"
            ).fetchone()
            belonging = scalar(
                app,
                "SELECT count(*) FROM dailydigest.verified_developments v "
                "JOIN dailydigest.story_milestones m "
                "  ON m.milestone_id = v.applied_milestone_id AND m.event_id = v.applied_event_id",
            )

        assert row == (
            fields["decision"],
            fields["plan_action"],
            fields.get("applied_event_id"),
            fields.get("applied_milestone_id"),
        )
        # A verdict that applied something names a milestone of that very story; one that
        # applied nothing names neither (nothing forces a story onto a verdict).
        assert belonging == (0 if fields["plan_action"] == "NONE" else 1)

    @pytest.mark.parametrize(
        ("constraint", "make"),
        [
            (
                "verified_plan_applied",
                lambda w: {
                    "decision": "DUPLICATE",
                    "report_eligible": False,
                    "canonical_event_id": w.story,
                    "plan_action": "CREATE",
                    "plan_new_status": "ACTIVE",
                    "applied_event_id": w.story,
                    "applied_milestone_id": new_milestone_id(),
                },
            ),
            ("verified_story_match", lambda w: {"decision": "UPDATE", "plan_action": "NONE"}),
            ("verified_plan_applied", lambda w: {"decision": "NEW", "plan_action": "UPDATE"}),
            (
                "verified_not_reportable",
                lambda w: {"decision": "DUPLICATE", "canonical_event_id": w.story},
            ),
        ],
        ids=["DUPLICATE→CREATE", "UPDATE with no story", "NEW→UPDATE", "reportable DUPLICATE"],
    )
    def test_a_combination_the_application_never_produces_is_refused(
        self, app: Connection, constraint: str, make: Any
    ) -> None:
        with app.transaction(force_rollback=True):
            world = World(app)
            violates(
                app,
                "verified_developments",
                constraint,
                **verified_row(new_candidate_id(), world.domain_run, ordinal=1, **make(world)),
            )


# ---------------------------------------------------------------------------
# A representative shadow-shaped dataset, and the order it reads back in
# ---------------------------------------------------------------------------

WRITE_ORDER = (
    "runs",
    "run_attempts",
    "domain_runs",
    "stories",
    "story_milestones",
    "story_sources",
    "verified_developments",
    "digests",
    "artifacts",
)


class Dataset:
    """Two completed dailies of three domains, as rows (nothing is written yet).

    Built from the shapes the live shadow state holds: stories with no occurrence date,
    a DUPLICATE of a story created earlier the same day by another domain, a DUPLICATE of
    a story from the day before, a reportable verdict that was never tracked, a MONITOR
    that opens a story and later extends it, and a release story. Held as rows, so a test
    can write them in any order, and with a clock that runs backwards.
    """

    def __init__(self, *, reverse_clock: bool = False) -> None:
        self.reverse_clock = reverse_clock
        self.rows: dict[str, list[dict[str, Any]]] = {table: [] for table in WRITE_ORDER}
        self.expected: dict[str, list[str]] = {}
        self.run_ids: list[str] = []
        self._events: dict[str, str] = {}
        self._seq: dict[str, int] = {}
        self._ticks = 0
        for day in (date(2026, 10, 1), date(2026, 10, 2)):
            self._day(day)

    # -- building blocks ---------------------------------------------------

    def _stamp(self, window_end: datetime) -> datetime:
        """The next logical time in the run's last hour: one second on, or (with a clock
        that runs backwards) one second earlier, than the one before."""
        self._ticks += 1
        step = timedelta(seconds=self._ticks)
        return window_end - timedelta(hours=1) + (-step if self.reverse_clock else step)

    def _story(self, label: str) -> dict[str, Any]:
        event_id = self._events[label]
        return next(r for r in self.rows["stories"] if r["event_id"] == event_id)

    def _milestone(self, label: str, stamp: datetime, decision: str) -> str:
        event_id, milestone_id = self._events[label], new_milestone_id()
        seq = self._seq.get(label, 0)
        self._seq[label] = seq + 1
        self.rows["story_milestones"].append(
            milestone_row(milestone_id, event_id, seq=seq, recorded_at=stamp, decision=decision)
        )
        if seq:
            self._story(label)["last_material_update"] = stamp
        return milestone_id

    def _create(self, label: str, stamp: datetime, decision: str, run_id: str, **story: Any) -> str:
        self._events[label] = new_story_event_id()
        self.rows["stories"].append(
            story_row(
                self._events[label],
                first_seen=stamp,
                last_material_update=stamp,
                current_status="ACTIVE" if decision == "NEW" else "MONITORING",
                created_run_id=run_id,
                last_run_id=run_id,
                **story,
            )
        )
        return self._milestone(label, stamp, decision)

    # -- one day -----------------------------------------------------------

    def _day(self, day: date) -> None:
        window = daily_window(day, timezone="Asia/Dubai")
        run_id = daily_run_id(day, timezone="Asia/Dubai")
        self.run_ids.append(run_id)
        self.expected[run_id] = []
        self.rows["runs"].append(
            run_row(run_id, run_date=day, window_start=window.start, window_end=window.end)
        )
        self.rows["run_attempts"].append(attempt_row(run_id))
        first = day == date(2026, 10, 1)

        def domain(position: int) -> tuple[str, Any]:
            research_run_id = new_research_run_id()
            self.rows["domain_runs"].append(
                domain_row(
                    research_run_id,
                    run_id,
                    domain=DOMAINS[position],
                    position=position,
                    started_at=self._stamp(window.end),
                )
            )
            ordinal = iter(range(100))

            def verdict(decision: str, label: str | None = None, **fields: Any) -> None:
                stamp = self._stamp(window.end)
                candidate_id = new_candidate_id()
                kind = fields.pop("kind", "NONE")
                story: dict[str, Any] = fields.pop("story", {})
                extra: dict[str, Any] = {}
                if kind == "CREATE" and label:
                    status = "ACTIVE" if decision == "NEW" else "MONITORING"
                    milestone_id = self._create(label, stamp, decision, run_id, **story)
                    extra = {
                        "plan_action": "CREATE",
                        "plan_new_status": status,
                        "applied_event_id": self._events[label],
                        "applied_milestone_id": milestone_id,
                    }
                    extra.update({k: v for k, v in story.items() if k.startswith("release_")})
                elif kind == "UPDATE" and label:
                    milestone_id = self._milestone(label, stamp, decision)
                    self._story(label)["last_run_id"] = run_id
                    extra = {
                        "canonical_event_id": self._events[label],
                        "plan_action": "UPDATE",
                        "plan_target_event_id": self._events[label],
                        "applied_event_id": self._events[label],
                        "applied_milestone_id": milestone_id,
                    }
                    if filled := fields.get("event_date_filled"):
                        self._story(label)["event_date"] = filled
                elif label:  # a verdict that names a story and changes nothing
                    extra = {"canonical_event_id": self._events[label]}
                self.rows["verified_developments"].append(
                    verified_row(
                        candidate_id,
                        research_run_id,
                        run_id=run_id,
                        ordinal=next(ordinal),
                        verified_at=stamp,
                        decision=decision,
                        plan_reason="shape",
                        **(extra | {k: v for k, v in fields.items()}),
                    )
                )
                self.expected[run_id].append(candidate_id)

            return research_run_id, verdict

        if first:
            _, verdict = domain(0)
            verdict("NEW", "A", kind="CREATE")  # no occurrence date
            verdict("STALE", report_eligible=False, should_track=False)
            verdict("NEW", should_track=False)  # reportable, never tracked
            _, verdict = domain(1)
            verdict("MONITOR", "B", kind="CREATE", report_eligible=True)
            verdict("REJECT", report_eligible=False, should_track=False)
            _, verdict = domain(2)
            # Another domain's DUPLICATE of the story the first domain created today.
            verdict("DUPLICATE", "A", report_eligible=False, should_track=False)
            verdict("NEW", "C", kind="CREATE", story={"event_date": date(2026, 9, 30)})
            self.rows["story_sources"] += [
                self._source("A", 0, "https://a.example/1"),
                self._source("A", 1, "https://a.example/2"),
                self._source("B", 0, "https://b.example/1"),
            ]
        else:
            _, verdict = domain(0)
            verdict(  # fills the occurrence date the story lacked
                "UPDATE", "A", kind="UPDATE", event_date_filled=date(2026, 9, 29)
            )
            # A DUPLICATE of a story an earlier day created.
            verdict("DUPLICATE", "C", report_eligible=False, should_track=False)
            _, verdict = domain(1)
            verdict("MONITOR", "B", kind="UPDATE", report_eligible=True)
            verdict(
                "NEW",
                "D",
                kind="CREATE",
                story={"release_indicator_id": "uae-gdp", "release_reference_period": "2026"},
            )
            _, verdict = domain(2)
            verdict("STALE", "C", report_eligible=False, should_track=False)
        digest_id = new_digest_id()
        self.rows["digests"].append(
            digest_row(
                digest_id,
                run_id,
                digest_date=day,
                window_start=window.start,
                window_end=window.end,
                story_ids=[],
            )
        )
        self.rows["artifacts"].append(artifact_row(run_id=run_id, digest_id=digest_id))

    def _source(self, label: str, seq: int, url: str) -> dict[str, Any]:
        return {
            "event_id": self._events[label],
            "seq": seq,
            "url": url,
            "dedupe_key": url,
            "title": "t",
            "publisher": "p",
            "tier": "TIER_2",
            "source_type": "NEWS_MEDIA",
            "retrieved_at": NOW,
        }

    # -- writing -----------------------------------------------------------

    def write(self, conn: Connection, rng: random.Random | None = None) -> None:
        """Insert every row, parents first; within a table, in a shuffled order."""
        for table in WRITE_ORDER:
            rows = list(self.rows[table])
            if rng is not None:
                rng.shuffle(rows)
            for row in rows:
                insert(conn, table, **row)

    @property
    def verdict_count(self) -> int:
        return len(self.rows["verified_developments"])


class TestAShadowShapedDataset:
    def test_it_is_all_accepted_and_the_questions_the_runtime_asks_have_answers(
        self, app: Connection
    ) -> None:
        data = Dataset()
        with app.transaction(force_rollback=True):
            data.write(app)

            def count(query: str) -> int:
                return int(scalar(app, f"SELECT count(*) FROM dailydigest.{query}"))

            assert count("verified_developments") == data.verdict_count == 12
            assert count("stories") == 4
            assert count("stories WHERE event_date IS NULL") == 2  # B, and the release story
            assert count("story_milestones") == 6
            # Every milestone is the product of exactly one verdict, and no other verdict
            # has one.
            assert count("verified_developments WHERE applied_milestone_id IS NOT NULL") == 6
            assert (
                count(
                    "story_milestones m WHERE (SELECT count(*) "
                    "FROM dailydigest.verified_developments v "
                    "WHERE v.applied_milestone_id = m.milestone_id) <> 1"
                )
                == 0
            )
            # A reportable verdict that was never tracked exists only as a verdict row.
            assert (
                count(
                    "verified_developments WHERE report_eligible AND NOT should_track "
                    "AND applied_event_id IS NULL AND decision = 'NEW'"
                )
                == 1
            )
            # A DUPLICATE names a story created earlier (the same day, and a day before).
            assert count("verified_developments WHERE decision = 'DUPLICATE'") == 2
            # Weekly reads every verdict of every COMPLETED daily.
            assert (
                count(
                    "verified_developments v JOIN dailydigest.runs r USING (run_id) "
                    "WHERE r.kind = 'daily' AND r.status = 'COMPLETED'"
                )
                == 12
            )
            # Lifecycle is the latest milestone's decision, whatever current_status says.
            latest = dict(
                app.execute(
                    "SELECT DISTINCT ON (event_id) event_id, decision "
                    "FROM dailydigest.story_milestones ORDER BY event_id, seq DESC"
                ).fetchall()
            )
            assert sorted(latest.values()) == ["MONITOR", "NEW", "NEW", "UPDATE"]


class TestVerdictsReadBackInTheApplicationsOrder:
    """Run order, then the domains in the order they ran, then verification order."""

    @pytest.mark.parametrize(
        "reverse_clock", [False, True], ids=["clock forward", "clock backward"]
    )
    @pytest.mark.parametrize("seed", [1, 2, 3])
    def test_the_order_does_not_depend_on_insertion_order_or_clocks(
        self, app: Connection, seed: int, reverse_clock: bool
    ) -> None:
        data = Dataset(reverse_clock=reverse_clock)
        first, second = data.run_ids
        with app.transaction(force_rollback=True):
            data.write(app, random.Random(seed))  # tables in a shuffled physical order

            for requested in ([first, second], [second, first], [first], [second]):
                got = [
                    c for c, _ in app.execute(VERDICTS_IN_ORDER, {"run_ids": requested}).fetchall()
                ]
                assert got == [c for run in requested for c in data.expected[run]], requested

    def test_the_alternatives_would_have_got_it_wrong(self, app: Connection) -> None:
        # The proof above bites: neither the domain name nor the clock gives this order.
        data = Dataset(reverse_clock=True)
        expected = data.expected[data.run_ids[0]]
        with app.transaction(force_rollback=True):
            data.write(app)
            by_name = [
                c
                for (c,) in app.execute(
                    "SELECT v.candidate_id FROM dailydigest.verified_developments v "
                    "JOIN dailydigest.domain_runs d USING (research_run_id) WHERE v.run_id = %s "
                    "ORDER BY d.domain, v.ordinal",
                    (data.run_ids[0],),
                ).fetchall()
            ]
            by_clock = [
                c
                for (c,) in app.execute(
                    "SELECT candidate_id FROM dailydigest.verified_developments "
                    "WHERE run_id = %s ORDER BY verified_at",
                    (data.run_ids[0],),
                ).fetchall()
            ]
        assert by_name != expected
        assert by_clock != expected

    def test_a_run_not_asked_for_is_not_returned_and_an_unknown_run_returns_nothing(
        self, app: Connection
    ) -> None:
        data = Dataset()
        with app.transaction(force_rollback=True):
            data.write(app)

            none = app.execute(VERDICTS_IN_ORDER, {"run_ids": ["no-such-run"]}).fetchall()
            one = app.execute(VERDICTS_IN_ORDER, {"run_ids": [data.run_ids[1]]}).fetchall()

        assert none == []
        assert [c for c, _ in one] == data.expected[data.run_ids[1]]


# ---------------------------------------------------------------------------
# Attempts: failed, blocked, retried, abandoned, weekly
# ---------------------------------------------------------------------------


class TestAttemptsAndRuns:
    def count(self, conn: Connection, table: str, where: str = "true") -> int:
        return int(scalar(conn, f"SELECT count(*) FROM dailydigest.{table} WHERE {where}"))

    def test_a_blocked_attempt_leaves_diagnostics_only_and_its_retry_completes_the_run(
        self, app: Connection
    ) -> None:
        pair = {
            "fingerprint": "cfp_" + "a" * 32,
            "headlines": ["one", "two"],
            "reasons": ["same entity"],
            "sources": [["https://a.example/"], ["https://b.example/"]],
        }
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row(status="BLOCKED"))
            insert(
                app,
                "run_attempts",
                **attempt_row(
                    outcome="BLOCKED_COLLISION",
                    error="the CREATE-collision preflight refused the batch",
                    error_classification="collision",
                ),
            )
            blocked = []
            for position, domain in enumerate(DOMAINS[:2]):
                rid = new_research_run_id()
                blocked.append(rid)
                insert(
                    app,
                    "domain_runs",
                    **domain_row(
                        rid,
                        domain=domain,
                        position=position,
                        preflight="blocked" if position == 1 else "clear",
                        collisions=Jsonb([pair] if position == 1 else []),
                    ),
                )
            # What a BLOCKED attempt leaves: the run, the attempt, the domain runs and
            # their collision pairs - no verdict, no story, no digest.
            assert self.count(app, "domain_runs") == 2
            for table in ("verified_developments", "stories", "story_milestones", "digests"):
                assert self.count(app, table) == 0, table

            # The retry: the same window, a second attempt, the same domains again.
            app.execute(
                "UPDATE dailydigest.runs SET status = 'COMPLETED', updated_at = now() "
                "WHERE run_id = %s",
                (RUN_ID,),
            )
            insert(app, "run_attempts", **attempt_row(number=2))
            retried = [new_research_run_id() for _ in range(2)]
            for position, (rid, domain) in enumerate(zip(retried, DOMAINS, strict=False)):
                insert(
                    app,
                    "domain_runs",
                    **domain_row(rid, domain=domain, position=position, attempt_number=2),
                )
            event_id, milestone_id = new_story_event_id(), new_milestone_id()
            insert(app, "stories", **story_row(event_id))
            insert(app, "story_milestones", **milestone_row(milestone_id, event_id))
            made = new_candidate_id()
            insert(
                app,
                "verified_developments",
                **verified_row(
                    made,
                    retried[0],
                    plan_action="CREATE",
                    plan_new_status="ACTIVE",
                    applied_event_id=event_id,
                    applied_milestone_id=milestone_id,
                ),
            )
            insert(app, "digests", **digest_row(new_digest_id()))
            insert(app, "artifacts", **artifact_row(attempt_number=2))

            assert self.count(app, "domain_runs", "attempt_number = 1") == 2  # history is kept
            assert self.count(app, "domain_runs", "attempt_number = 2") == 2
            assert self.count(app, "run_attempts") == 2
            reads = app.execute(VERDICTS_IN_ORDER, {"run_ids": [RUN_ID]}).fetchall()
            assert [c for c, _ in reads] == [made]
            attempts = app.execute(
                "SELECT DISTINCT d.attempt_number FROM dailydigest.verified_developments v "
                "JOIN dailydigest.domain_runs d USING (research_run_id)"
            ).fetchall()
            assert attempts == [(2,)]  # canonical verdicts come from the completed attempt

    def test_a_failed_attempt_keeps_the_domains_that_finished_and_nothing_else(
        self, app: Connection
    ) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row(status="FAILED"))
            insert(
                app,
                "run_attempts",
                **attempt_row(
                    outcome="FAILED_PROVIDER",
                    error="insufficient_quota",
                    error_classification="quota",
                    waivers_used=["cfp_" + "b" * 32],
                    host="runner",
                    pid=1234,
                ),
            )
            for position, domain in enumerate(DOMAINS[:3]):  # the 4th domain raised
                insert(
                    app,
                    "domain_runs",
                    **domain_row(new_research_run_id(), domain=domain, position=position),
                )

            assert self.count(app, "domain_runs") == 3
            for table in ("verified_developments", "stories", "digests"):
                assert self.count(app, table) == 0, table

    def test_a_day_abandoned_before_it_ever_ran_has_no_attempts(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(
                app,
                "runs",
                **run_row(status="ABANDONED", resolution="provider outage", resolved_at=NOW),
            )

            assert self.count(app, "run_attempts") == 0
            assert self.count(app, "runs", "status = 'ABANDONED'") == 1

    def test_a_blocked_day_is_abandoned_with_a_reason_and_keeps_its_attempts(
        self, app: Connection
    ) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row(status="BLOCKED"))
            insert(app, "run_attempts", **attempt_row(outcome="BLOCKED_COLLISION"))
            with pytest.raises(psycopg.errors.CheckViolation), app.transaction():
                app.execute("UPDATE dailydigest.runs SET status = 'ABANDONED'")  # no reason

            app.execute(
                "UPDATE dailydigest.runs SET status = 'ABANDONED', resolution = 'reviewed', "
                "resolved_at = now(), updated_at = now()"
            )

            assert self.count(app, "run_attempts") == 1
            assert scalar(app, "SELECT status FROM dailydigest.runs") == "ABANDONED"

    def test_a_completed_weekly_has_a_digest_and_no_domain_runs(self, app: Connection) -> None:
        weekly = weekly_window(date(2026, 10, 4), timezone="Asia/Dubai", week_ends_on="sunday")
        weekly_id = weekly_run_id(weekly)
        digest_id = new_digest_id()
        with app.transaction(force_rollback=True):
            insert(
                app,
                "runs",
                **run_row(
                    weekly_id,
                    kind="weekly",
                    run_date=weekly.digest_date,
                    window_start=weekly.start,
                    window_end=weekly.end,
                    ledger_version_before=7,
                    ledger_version_after=7,  # a weekly never writes a story
                ),
            )
            insert(app, "run_attempts", **attempt_row(weekly_id))
            insert(
                app,
                "digests",
                **digest_row(
                    digest_id,
                    weekly_id,
                    digest_type="WEEKLY",
                    digest_date=weekly.digest_date,
                    window_start=weekly.start,
                    window_end=weekly.end,
                ),
            )
            insert(app, "artifacts", **artifact_row(run_id=weekly_id, digest_id=digest_id))

            assert self.count(app, "domain_runs") == 0
            assert self.count(app, "verified_developments") == 0
            assert self.count(app, "digests", "digest_type = 'WEEKLY'") == 1

    def test_a_quiet_day_is_a_digest_without_a_writer(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row())
            insert(app, "run_attempts", **attempt_row())
            insert(
                app,
                "digests",
                **digest_row(new_digest_id(), status="LOW_NEWS", item_count=0, story_ids=[]),
            )

            row = app.execute(
                "SELECT status, writer_model, writer_usage, item_count FROM dailydigest.digests"
            ).fetchone()

        assert row == ("LOW_NEWS", None, None, 0)


# ---------------------------------------------------------------------------
# What the runtime role can write, and what it needs to
# ---------------------------------------------------------------------------


class TestTheRuntimeRolesWrites:
    IMPORT: ClassVar[dict[str, Any]] = {
        "source": "shadow-state@0123abc",
        "source_kind": "git-branch",
        "started_at": NOW,
        "finished_at": NOW,
        "counts": {"stories": 36},
        "checksums": {"ledger": "0" * 64},
        "status": "COMPLETED",
    }

    def test_an_import_can_be_recorded_but_not_rewritten(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "imports", **self.IMPORT)
            insert(app, "imports", **self.IMPORT)
            ids = [
                i for (i,) in app.execute("SELECT import_id FROM dailydigest.imports ORDER BY 1")
            ]

            assert len(ids) == 2 and ids[0] < ids[1]  # the identity column numbers them
            refused(
                app,
                psycopg.errors.InsufficientPrivilege,
                "UPDATE dailydigest.imports SET status = 'edited'",
            )

    def test_an_identity_column_cannot_be_set_by_hand(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            with pytest.raises(psycopg.errors.GeneratedAlways), app.transaction():
                insert(app, "imports", import_id=99, **self.IMPORT)
            Chain(app)
            with pytest.raises(psycopg.errors.GeneratedAlways), app.transaction():
                insert(app, "artifacts", artifact_id=99, **artifact_row())

    def test_the_runtime_role_holds_nothing_on_sequences_and_identity_inserts_need_nothing(
        self, owner: Connection, app: Connection
    ) -> None:
        names = {
            name
            for (name,) in owner.execute(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'dailydigest' AND c.relkind = 'S'"
            ).fetchall()
        }
        assert names == {"artifacts_artifact_id_seq", "imports_import_id_seq"}  # the identities

        for name in sorted(names):
            for privilege in ("USAGE", "SELECT", "UPDATE"):
                held = scalar(
                    owner,
                    "SELECT has_sequence_privilege(%s, %s, %s)",
                    (APP_ROLE, f"dailydigest.{name}", privilege),
                )
                assert held is False, (name, privilege)
            denied = psycopg.errors.InsufficientPrivilege
            refused(app, denied, f"SELECT nextval('dailydigest.{name}')")
            refused(app, denied, f"SELECT setval('dailydigest.{name}', 1000)")

        # Yet an insert still draws from its identity sequence, with no grant on it.
        with app.transaction(force_rollback=True):
            insert(app, "imports", **self.IMPORT)
            Chain(app)
            assert scalar(app, "SELECT count(*) FROM dailydigest.imports") == 1
            assert scalar(app, "SELECT count(*) FROM dailydigest.artifacts") == 1
