"""The Weekly Digest assembler: window, story aggregation, state, routing, context."""

from datetime import date, datetime, timedelta

import pytest

from daily_digest.models import (
    IntelligenceDomain,
    StoryEvent,
    StoryStatus,
    VerificationDecision,
    VerifiedEvent,
)
from daily_digest.models.digest import ExclusionReason
from daily_digest.models.release import ReleaseIdentity
from daily_digest.models.weekly import StoryLifecycle, WeeklySection, WeeklyStoryExclusion
from daily_digest.reporting.assembler import DigestInputError
from daily_digest.reporting.weekly_assembler import route_weekly_section
from daily_digest.reporting.weekly_context import bundle_block
from daily_digest.reporting.weekly_evaluation import (
    aggregation_score,
    bundle_for,
    weekly_label_disagreements,
)
from tests.factories import make_source
from tests.factories_reporting import milestone, release, story, verdict
from tests.factories_weekly import (
    LAST_WEEK,
    LONG_AGO,
    WEEK_END,
    WEEK_START,
    assemble_week,
    day,
    label_key_ref,
    weekly_limits,
    weekly_packet,
    weekly_scenario,
)

D = VerificationDecision


def _applied(s: StoryEvent, event: VerifiedEvent) -> StoryEvent:
    """``s`` with the milestone ``event`` produced, as the mutation layer records it."""
    m = milestone(event.verified_at, event.new_state or "step", decision=event.decision)
    return s.model_copy(update={"milestones": (*s.milestones, m)})


class TestRouting:
    @pytest.mark.parametrize(
        ("kwargs", "section"),
        [
            ({"open_signal": True}, WeeklySection.WATCH_AHEAD),
            ({"carry_forward": True}, WeeklySection.WATCH_AHEAD),
            ({"open_signal": True, "macro": True}, WeeklySection.WATCH_AHEAD),
            ({"macro": True, "tracked_before_window": True}, WeeklySection.MACRO_TRADE_PULSE),
            ({}, WeeklySection.NEW_DEVELOPMENTS),
            ({"tracked_before_window": True}, WeeklySection.STORY_PROGRESSION),
        ],
    )
    def test_rules(self, kwargs: dict[str, bool], section: WeeklySection) -> None:
        base = {
            "open_signal": False,
            "carry_forward": False,
            "macro": False,
            "tracked_before_window": False,
        }
        assert route_weekly_section(**(base | kwargs)) is section


class TestFixture:
    """The frozen fixture's labels are deterministic ground truth."""

    @pytest.mark.parametrize("scenario_id", ["full_week", "quiet_week", "empty_week"])
    def test_the_assembler_agrees_with_every_label(self, scenario_id: str) -> None:
        packet = weekly_packet(scenario_id)
        assert weekly_label_disagreements(weekly_scenario(scenario_id), packet) == ()

    @pytest.mark.parametrize("scenario_id", ["full_week", "quiet_week", "empty_week"])
    def test_every_aggregation_gate_holds(self, scenario_id: str) -> None:
        score = aggregation_score(weekly_scenario(scenario_id), weekly_packet(scenario_id))
        assert score.grouping_failed == ()
        assert score.start_context_failed == ()
        assert score.latest_state_failed == ()
        assert score.unresolved_failed == ()
        assert score.resolved_failed == ()

    def test_the_full_week_meets_its_design(self) -> None:
        s = weekly_scenario("full_week")
        packet = weekly_packet()
        in_window = [e for e in s.verified if packet.window.contains(e.verified_at)]
        assert len(s.verified) == 41
        assert len(in_window) == 34
        assert len(packet.bundles) == 23
        assert len(packet.bundles) > weekly_limits().max_body_items
        areas = {b.intelligence_domain for b in packet.bundles}
        assert len(areas) == 7
        counts = {section: 0 for section in WeeklySection}
        for bundle in packet.bundles:
            counts[bundle.section] += 1
        assert counts == {
            WeeklySection.NEW_DEVELOPMENTS: 9,
            WeeklySection.STORY_PROGRESSION: 6,
            WeeklySection.MACRO_TRADE_PULSE: 4,
            WeeklySection.WATCH_AHEAD: 4,
        }

    def test_rejected_stale_and_duplicate_never_become_candidates(self) -> None:
        s = weekly_scenario("full_week")
        packet = weekly_packet()
        offered = {d for b in packet.bundles for d in b.development_ids}
        for event in s.verified:
            if event.decision in (D.REJECT, D.STALE, D.DUPLICATE):
                assert event.candidate.candidate_id not in offered

    def test_several_milestones_of_one_story_are_one_bundle(self) -> None:
        packet = weekly_packet()
        gix = packet.bundle(label_key_ref("full_week", "hl-gix"))
        assert gix is not None
        assert [d.decision for d in gix.developments] == [D.MONITOR, D.UPDATE, D.UPDATE]
        assert len({b.story_id for b in packet.bundles if b.story_id}) == len(
            [b for b in packet.bundles if b.story_id]
        )

    def test_status_monitoring_is_not_the_state_at_the_end_of_the_week(self) -> None:
        """Verification never moves status: the adopted draft rule still says
        MONITORING, but its latest verified milestone is an UPDATE."""
        s = weekly_scenario("full_week")
        packet = weekly_packet()
        bundle = packet.bundle(label_key_ref("full_week", "gcc-ecommerce"))
        assert bundle is not None
        ledger_story = next(st for st in s.stories if st.event_id == bundle.story_id)
        assert ledger_story.current_status is StoryStatus.MONITORING
        assert bundle.lifecycle is StoryLifecycle.ESTABLISHED
        assert bundle.section is WeeklySection.STORY_PROGRESSION

    def test_history_after_the_window_never_leaks_in(self) -> None:
        s = weekly_scenario("full_week")
        packet = weekly_packet()
        bundle = packet.bundle(label_key_ref("full_week", "kpa-shuwaikh"))
        assert bundle is not None
        ledger_story = next(st for st in s.stories if st.event_id == bundle.story_id)
        assert ledger_story.milestones[-1].recorded_at >= WEEK_END
        assert bundle.latest.milestone_id == ledger_story.milestones[0].milestone_id
        assert bundle.section is WeeklySection.WATCH_AHEAD
        assert "31 January 2027" not in bundle.model_dump_json()

    def test_a_context_only_milestone_is_shown_but_never_reportable(self) -> None:
        packet = weekly_packet()
        bundle = packet.bundle(label_key_ref("full_week", "psa-sohar"))
        assert bundle is not None
        context, signed = bundle.week_milestones
        assert (context.decision, context.reportable) == (D.MONITOR, False)
        assert (signed.decision, signed.reportable) == (D.UPDATE, True)
        assert len(bundle.developments) == 1
        excluded = {e.development_id: e.reason for e in packet.excluded}
        assert excluded[context.development_id] is ExclusionReason.NOT_REPORT_ELIGIBLE  # type: ignore[index]

    def test_bounded_prior_history_keeps_the_origin_and_the_start_of_the_week(self) -> None:
        packet = weekly_packet()
        bundle = packet.bundle(label_key_ref("full_week", "jubail-ct3"))
        assert bundle is not None
        origin, start = bundle.prior_milestones
        assert origin.decision is D.MONITOR and "tender" in origin.description
        assert start.decision is D.UPDATE and "signed" in start.description
        assert bundle.state_at_start == start
        assert bundle.omitted_prior_milestones == 2

    def test_the_next_reference_period_is_a_separate_story(self) -> None:
        packet = weekly_packet()
        this = packet.bundle(label_key_ref("full_week", "kuwait-gdp-2025"))
        following = packet.bundle(label_key_ref("full_week", "kuwait-gdp-2026"))
        assert this is not None and following is not None
        assert this.ref != following.ref
        assert this.release is not None and following.release is not None
        assert this.release.reference_period == "2025"
        assert following.release.reference_period == "2026"

    def test_expectations_are_paired_by_institution(self) -> None:
        packet = weekly_packet()
        bundle = packet.bundle(label_key_ref("full_week", "kuwait-gdp-2025"))
        assert bundle is not None and bundle.release is not None
        views = {
            e.issuer_name: (e.original_value, e.latest_value) for e in bundle.release.expectations
        }
        assert views == {"World Bank": (2.3, 2.3), "International Monetary Fund": (2.6, 2.9)}
        assert {c.result for c in bundle.release.comparisons} == {
            "ABOVE_EXPECTATION",
            "BELOW_EXPECTATION",
        }

    def test_a_non_reportable_monitor_is_tracked_but_excluded(self) -> None:
        packet = weekly_packet()
        s = weekly_scenario("full_week")
        label = next(label for label in s.story_labels if label.key == "bahrain-kbsp")
        assert bundle_for(s, packet, label) is None
        excluded = {e.story_id: e for e in packet.excluded_stories}
        assert label.story_id is not None
        assert excluded[label.story_id].reason is WeeklyStoryExclusion.NO_REPORTABLE_DEVELOPMENT
        assert excluded[label.story_id].latest_decision is D.MONITOR


class TestAggregation:
    def test_an_ineligible_development_alone_never_makes_a_candidate(self) -> None:
        packet = assemble_week([verdict(report_eligible=False, verified_at=day(1))])
        assert packet.bundles == ()
        assert packet.excluded[0].reason is ExclusionReason.NOT_REPORT_ELIGIBLE

    def test_an_untracked_reportable_development_is_its_own_bundle(self) -> None:
        packet = assemble_week([verdict(should_track=False, verified_at=day(2))])
        (bundle,) = packet.bundles
        assert bundle.story_id is None
        assert bundle.section is WeeklySection.NEW_DEVELOPMENTS
        assert bundle.latest.milestone_id is None
        assert bundle.tracked_before_window is False

    def test_outside_the_window_is_excluded(self) -> None:
        after = verdict(verified_at=WEEK_END + timedelta(hours=1))
        before = verdict(verified_at=WEEK_START - timedelta(hours=1))
        packet = assemble_week([after, before])
        assert packet.bundles == ()
        assert packet.in_window_count == 0
        assert {e.reason for e in packet.excluded} == {ExclusionReason.OUTSIDE_WINDOW}

    def test_a_development_supplied_twice_is_refused(self) -> None:
        event = verdict(verified_at=day(1))
        with pytest.raises(DigestInputError, match="more than once"):
            assemble_week([event, event])

    def test_a_story_the_ledger_does_not_hold_is_refused(self) -> None:
        missing = story()
        event = verdict(decision=D.UPDATE, story_id=missing.event_id, verified_at=day(1))
        with pytest.raises(DigestInputError, match="does not hold"):
            assemble_week([event], [])

    def test_a_verdict_whose_plan_the_snapshot_lacks_is_still_on_the_timeline(self) -> None:
        tracked = story(title="Old story", milestones=(milestone(LONG_AGO, decision=D.NEW),))
        event = verdict(decision=D.UPDATE, story_id=tracked.event_id, verified_at=day(3))
        (bundle,) = assemble_week([event], [tracked]).bundles
        assert bundle.section is WeeklySection.STORY_PROGRESSION
        assert bundle.latest.milestone_id is None
        assert bundle.latest.development_id == event.candidate.candidate_id
        assert bundle.week_milestones[0].reportable is True

    def test_the_week_timeline_is_bounded_keeping_first_last_and_transitions(self) -> None:
        start = day(0)
        s = story(title="Busy story", first_seen=start)
        events = []
        decisions = [D.MONITOR, *[D.MONITOR] * 3, D.UPDATE, *[D.UPDATE] * 4, D.MONITOR]
        for n, decision in enumerate(decisions):
            event = verdict(
                decision=decision,
                story_id=s.event_id if n else None,
                verified_at=start + timedelta(hours=10 * n + 1),
                report_eligible=n in (0, 4),
            )
            s = _applied(s, event)
            events.append(event)
        # The first verdict opened the story: it has no canonical id.
        s = s.model_copy(
            update={
                "first_seen": events[0].verified_at,
                "canonical_title": events[0].candidate.headline,
            }
        )
        (bundle,) = assemble_week(events, [s]).bundles
        kept = [m.decision for m in bundle.week_milestones]
        assert len(kept) == weekly_limits().max_week_milestones
        assert bundle.omitted_week_milestones == len(decisions) - len(kept)
        assert bundle.week_milestones[0].development_id == events[0].candidate.candidate_id
        assert bundle.latest.development_id == events[-1].candidate.candidate_id
        # MONITOR -> UPDATE and UPDATE -> MONITOR are both kept.
        ids = {m.development_id for m in bundle.week_milestones}
        assert events[4].candidate.candidate_id in ids
        assert events[-1].candidate.candidate_id in ids
        block = bundle_block(bundle)
        assert "(Other intermediate milestones this week are not shown.)" in block
        # The last step is a MONITOR, but not a reportable one after the UPDATE.
        assert bundle.lifecycle is StoryLifecycle.DEVELOPING
        assert bundle.open_signal is False
        assert bundle.section is WeeklySection.NEW_DEVELOPMENTS

    def test_sources_rank_official_first_then_most_recent(self) -> None:
        tracked = story(milestones=(milestone(LONG_AGO, decision=D.NEW),))
        official = make_source(
            url="https://www.official.gov/a", tier="TIER_1", source_type="GOVERNMENT"
        )
        early = verdict(decision=D.UPDATE, story_id=tracked.event_id, verified_at=day(1))
        late = verdict(
            decision=D.UPDATE,
            story_id=tracked.event_id,
            verified_at=day(4),
            sources=(make_source(url="https://www.example-news.com/late"), official),
        )
        early = early.model_copy(
            update={"verified_sources": (make_source(url="https://www.example-news.com/early"),)}
        )
        late = late.model_copy(update={"verified_sources": late.candidate.sources})
        (bundle,) = assemble_week([early, late], [tracked]).bundles
        assert [s.url for s in bundle.sources] == [
            "https://www.official.gov/a",
            "https://www.example-news.com/late",
            "https://www.example-news.com/early",
        ]
        assert [s.ref for s in bundle.sources] == ["E01-S1", "E01-S2", "E01-S3"]

    def test_recorded_source_conflicts_reach_the_writer_with_the_rule(self) -> None:
        event = verdict(verified_at=day(2))
        event = event.model_copy(
            update={"evidence_conflicts": ("One source gives 12 berths, another 14.",)}
        )
        (bundle,) = assemble_week([event]).bundles
        assert bundle.evidence_conflicts == ("One source gives 12 berths, another 14.",)
        block = bundle_block(bundle)
        assert "Source conflicts verification recorded: One source gives 12 berths" in block
        assert "Do not state a disputed fact as settled" in block

    def test_coverage_volume_never_inflates_a_story(self) -> None:
        """Selection stress: however much coverage a story drew, it is one
        bundle with a bounded source list, and its block never counts sources."""
        many = tuple(make_source(url=f"https://www.example-news.com/{n}") for n in range(9))
        event = verdict(verified_at=day(1), sources=many)
        event = event.model_copy(update={"verified_sources": many})
        (bundle,) = assemble_week([event]).bundles
        assert len(bundle.sources) == weekly_limits().max_sources_offered
        assert "9" not in bundle_block(bundle).replace("2026", "")


class TestCarryForward:
    def _signal_story(self, *later: object) -> tuple:  # type: ignore[type-arg]
        signal = verdict(decision=D.MONITOR, verified_at=LAST_WEEK)
        s = story(
            title=signal.candidate.headline, first_seen=LAST_WEEK, status=StoryStatus.MONITORING
        )
        s = _applied(s, signal)
        return signal, s

    def test_an_open_reportable_signal_from_before_the_week_is_carried(self) -> None:
        signal, s = self._signal_story()
        (bundle,) = assemble_week([signal], [s]).bundles
        assert bundle.carry_forward is True
        assert bundle.section is WeeklySection.WATCH_AHEAD
        assert bundle.week_milestones == ()
        assert bundle.last_material_change_on == date(2026, 9, 15)
        assert bundle.prior_milestones[-1].reportable is True

    def test_a_context_only_monitor_this_week_updates_the_last_change(self) -> None:
        signal, s = self._signal_story()
        quiet = verdict(
            decision=D.MONITOR, story_id=s.event_id, report_eligible=False, verified_at=day(2)
        )
        s = _applied(s, quiet)
        packet = assemble_week([signal, quiet], [s])
        (bundle,) = packet.bundles
        assert bundle.carry_forward is True
        assert bundle.last_material_change_on == date(2026, 9, 22)
        assert packet.excluded_stories == ()

    def test_a_signal_resolved_before_the_week_is_not_carried(self) -> None:
        signal, s = self._signal_story()
        confirmed = verdict(
            decision=D.UPDATE, story_id=s.event_id, verified_at=LAST_WEEK + timedelta(days=1)
        )
        s = _applied(s, confirmed)
        packet = assemble_week([signal, confirmed], [s])
        assert packet.bundles == ()
        assert len(packet.excluded) == 2

    def test_a_signal_the_story_does_not_hold_is_not_carried(self) -> None:
        signal, _ = self._signal_story()
        earlier = LAST_WEEK - timedelta(days=1)
        other = story(first_seen=earlier, milestones=(milestone(earlier, decision=D.MONITOR),))
        on_other = signal.model_copy(update={"canonical_event_id": other.event_id})
        assert assemble_week([on_other], [other]).bundles == ()

    def test_a_non_reportable_signal_is_not_carried(self) -> None:
        signal, s = self._signal_story()
        quiet = signal.model_copy(update={"report_eligible": False})
        assert assemble_week([quiet], [s]).bundles == ()

    def test_an_untracked_earlier_signal_is_not_carried(self) -> None:
        signal = verdict(decision=D.MONITOR, verified_at=LAST_WEEK)
        assert assemble_week([signal], []).bundles == ()

    def test_a_story_reportable_this_week_is_never_a_carry_forward(self) -> None:
        signal, s = self._signal_story()
        more = verdict(decision=D.MONITOR, story_id=s.event_id, verified_at=day(3))
        s = _applied(s, more)
        (bundle,) = assemble_week([signal, more], [s]).bundles
        assert bundle.carry_forward is False
        assert bundle.section is WeeklySection.WATCH_AHEAD
        assert bundle.development_ids == (more.candidate.candidate_id,)


class TestReleases:
    def _release_story(self) -> tuple:  # type: ignore[type-arg]
        identity = ReleaseIdentity(indicator_id="uae-gdp", reference_period="2025")
        forecast = verdict(
            decision=D.NEW,
            verified_at=LONG_AGO,
            release=release("FORECAST", 4.0, issuer="imf"),
            intelligence_domain=IntelligenceDomain.MACROECONOMICS_TRADE,
            event_type="INDICATOR_FORECAST",
        )
        s = story(identity=identity, domain=IntelligenceDomain.MACROECONOMICS_TRADE)
        s = s.model_copy(
            update={
                "milestones": (
                    milestone(
                        LONG_AGO, decision=D.NEW, release=release("FORECAST", 4.0, issuer="imf")
                    ),
                )
            }
        )
        return forecast, s

    def test_an_unapplied_outturn_is_this_weeks_stage(self) -> None:
        _, s = self._release_story()
        actual = verdict(
            decision=D.UPDATE,
            story_id=s.event_id,
            verified_at=day(2),
            release=release("ACTUAL", 4.2, previous=3.8, previous_period="2024"),
            intelligence_domain=IntelligenceDomain.MACROECONOMICS_TRADE,
            event_type="INDICATOR_ACTUAL",
        )
        (bundle,) = assemble_week([actual], [s]).bundles
        assert bundle.section is WeeklySection.MACRO_TRADE_PULSE
        assert bundle.release is not None
        assert [st.in_window for st in bundle.release.stages] == [False, True]
        # Comparisons come only from the ledger's own history.
        assert bundle.release.comparisons == ()
        assert bundle.release.expectations[0].issuer_name == "International Monetary Fund"

    def test_an_outturn_before_the_week_is_not_compared_again(self) -> None:
        _, s = self._release_story()
        old_actual = milestone(LAST_WEEK, decision=D.UPDATE, release=release("ACTUAL", 4.2))
        s = s.model_copy(update={"milestones": (*s.milestones, old_actual)})
        revision = verdict(
            decision=D.UPDATE,
            story_id=s.event_id,
            verified_at=day(4),
            release=release("REVISION", 4.4),
            intelligence_domain=IntelligenceDomain.MACROECONOMICS_TRADE,
            event_type="INDICATOR_REVISION",
        )
        (bundle,) = assemble_week([revision], [s]).bundles
        assert bundle.release is not None
        # The revision is not in the ledger snapshot, so the latest outturn the
        # history knows is last week's: no comparison is shown this week.
        assert bundle.release.comparisons == ()

    def test_a_measure_an_institution_never_forecast_before_has_no_original(self) -> None:
        identity = ReleaseIdentity(indicator_id="uae-gdp", reference_period="2025")
        first = release("FORECAST", 4.0, issuer="imf")
        second = first.model_copy(
            update={
                "figures": (
                    *first.figures,
                    first.figures[0].model_copy(
                        update={"measure": "non-oil-real-growth-yoy-pct", "value": 5.0}
                    ),
                )
            }
        )
        s = story(identity=identity, domain=IntelligenceDomain.MACROECONOMICS_TRADE)
        s = s.model_copy(
            update={
                "milestones": (
                    milestone(LONG_AGO, decision=D.NEW, release=first),
                    milestone(LAST_WEEK, decision=D.UPDATE, release=second),
                )
            }
        )
        actual = verdict(
            decision=D.UPDATE,
            story_id=s.event_id,
            verified_at=day(2),
            release=release("ACTUAL", 4.2),
            intelligence_domain=IntelligenceDomain.MACROECONOMICS_TRADE,
            event_type="INDICATOR_ACTUAL",
        )
        (bundle,) = assemble_week([actual], [s]).bundles
        assert bundle.release is not None
        assert [e.measure for e in bundle.release.expectations] == ["real-growth-yoy-pct"]

    def test_an_untracked_release_has_its_own_stage(self) -> None:
        figures = verdict(
            decision=D.NEW,
            should_track=False,
            verified_at=day(1),
            release=release("ACTUAL", 4.2),
            intelligence_domain=IntelligenceDomain.MACROECONOMICS_TRADE,
            event_type="INDICATOR_ACTUAL",
        )
        (bundle,) = assemble_week([figures]).bundles
        assert bundle.release is not None
        assert len(bundle.release.stages) == 1
        assert bundle.release.expectations == ()


def test_an_old_monitoring_story_with_nothing_this_week_is_never_offered() -> None:
    old = story(
        status=StoryStatus.MONITORING,
        milestones=(milestone(LONG_AGO, decision=D.MONITOR),),
    )
    assert assemble_week([], [old]).bundles == ()


def test_the_window_decides_by_verification_time_not_event_date() -> None:
    event = verdict(verified_at=day(1))
    event = event.model_copy(update={"confirmed_event_date": date(2020, 1, 1)})
    (bundle,) = assemble_week([event]).bundles
    assert bundle.first_seen_on == date(2026, 9, 21)
    assert isinstance(WEEK_START, datetime)
