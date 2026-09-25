"""The deterministic Daily Digest input packet (Milestone 6, ADR-0025).

Eligibility, section routing, one-entry-per-story grouping, the reporting
window, bounded story context, release context and source selection - all
Python, all checked here before any writer runs.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from daily_digest.models import IntelligenceDomain, SourceTier, SourceType, VerificationDecision
from daily_digest.models.digest import (
    DigestDevelopment,
    DigestSection,
    ExclusionReason,
    ReportingWindow,
)
from daily_digest.models.release import ReleaseIdentity
from daily_digest.reporting.assembler import (
    DigestInputError,
    approved_sources,
    exclusion_reason,
    route_section,
)
from daily_digest.reporting.context import build_input
from daily_digest.reporting.evaluation import assemble_scenario, label_disagreements
from tests.factories import make_source
from tests.factories_reporting import (
    BEFORE_WINDOW,
    WINDOW_END,
    WINDOW_START,
    assemble,
    domains,
    event_types,
    in_window,
    indicators,
    limits,
    milestone,
    release,
    scenario,
    scenarios,
    story,
    verdict,
    window,
)

D = VerificationDecision


class TestReportingWindow:
    def test_contains_is_half_open(self) -> None:
        w = window()
        assert w.contains(WINDOW_START)
        assert not w.contains(WINDOW_END)
        assert not w.contains(WINDOW_START - timedelta(microseconds=1))

    def test_digest_date_is_the_local_date_at_the_end(self) -> None:
        assert window().digest_date == date(2026, 9, 25)
        midnight = datetime(2026, 9, 24, 20, 0, tzinfo=UTC)  # 00:00 in Dubai
        assert ReportingWindow.ending(midnight, timezone="Asia/Dubai").digest_date == date(
            2026, 9, 25
        )

    def test_ending_defaults_to_twenty_four_hours(self) -> None:
        w = ReportingWindow.ending(WINDOW_END, timezone="Asia/Dubai")
        assert w.start == WINDOW_START

    def test_rejects_an_empty_or_inverted_window(self) -> None:
        with pytest.raises(ValidationError, match="must start before"):
            ReportingWindow(start=WINDOW_END, end=WINDOW_START, timezone="Asia/Dubai")

    def test_rejects_an_unknown_timezone(self) -> None:
        with pytest.raises(ValidationError, match="unknown timezone"):
            ReportingWindow(start=WINDOW_START, end=WINDOW_END, timezone="Mars/Olympus")

    def test_rejects_a_naive_datetime(self) -> None:
        with pytest.raises(ValidationError):
            ReportingWindow(start=datetime(2026, 9, 24), end=WINDOW_END, timezone="Asia/Dubai")


class TestEligibility:
    @pytest.mark.parametrize("decision", [D.REJECT, D.STALE, D.DUPLICATE])
    def test_non_reportable_decisions_are_excluded_even_if_flagged_eligible(
        self, decision: VerificationDecision
    ) -> None:
        # A flag the verifier's own validation would refuse still never reaches
        # the writer: the decision alone excludes it.
        event = verdict(decision=decision, story_id="evt_01a0e600-0000-7e10-8000-000000000001")
        assert exclusion_reason(event, window()) is ExclusionReason.DECISION_NOT_REPORTABLE

    def test_should_track_alone_is_not_permission_to_report(self) -> None:
        event = verdict(report_eligible=False, should_track=True)
        assert exclusion_reason(event, window()) is ExclusionReason.NOT_REPORT_ELIGIBLE

    def test_a_tracked_monitor_that_is_not_report_eligible_stays_out(self) -> None:
        event = verdict(decision=D.MONITOR, report_eligible=False)
        assert exclusion_reason(event, window()) is ExclusionReason.NOT_REPORT_ELIGIBLE

    def test_outside_the_window_is_excluded_first(self) -> None:
        event = verdict(verified_at=WINDOW_START - timedelta(hours=1))
        assert exclusion_reason(event, window()) is ExclusionReason.OUTSIDE_WINDOW

    @pytest.mark.parametrize("decision", [D.NEW, D.UPDATE, D.MONITOR])
    def test_eligible_decisions_pass(self, decision: VerificationDecision) -> None:
        story_id = "evt_01a0e600-0000-7e10-8000-000000000001" if decision is D.UPDATE else None
        assert exclusion_reason(verdict(decision=decision, story_id=story_id), window()) is None

    def test_excluded_developments_are_recorded_and_never_offered(self) -> None:
        packet = assemble(
            [
                verdict(),
                verdict(report_eligible=False, headline="Not reportable today"),
                verdict(decision=D.REJECT, report_eligible=False, headline="Rejected coverage"),
            ]
        )
        assert len(packet.entries) == 1
        assert {e.reason for e in packet.excluded} == {
            ExclusionReason.NOT_REPORT_ELIGIBLE,
            ExclusionReason.DECISION_NOT_REPORTABLE,
        }
        text = build_input(packet, limits=limits())
        assert "Not reportable today" not in text
        assert "Rejected coverage" not in text

    @pytest.mark.parametrize(
        ("decision", "eligible"),
        [(D.REJECT, True), (D.STALE, True), (D.DUPLICATE, True), (D.NEW, False)],
    )
    def test_an_ineligible_development_cannot_be_constructed(
        self, decision: VerificationDecision, eligible: bool
    ) -> None:
        packet = assemble([verdict()])
        development = packet.entries[0].developments[0]
        with pytest.raises(ValidationError, match=r"never reportable|report-eligible"):
            DigestDevelopment.model_validate(
                development.model_dump() | {"decision": decision, "report_eligible": eligible}
            )

    def test_a_development_supplied_twice_fails_loudly(self) -> None:
        event = verdict()
        with pytest.raises(DigestInputError, match="more than once"):
            assemble([event, event])


class TestSectionRouting:
    def _route(self, *pairs: tuple[VerificationDecision, IntelligenceDomain]) -> DigestSection:
        developments = []
        for decision, domain in pairs:
            packet = assemble(
                [
                    verdict(
                        decision=D.NEW if decision is D.UPDATE else decision,
                        intelligence_domain=domain,
                        event_type="INDICATOR_ACTUAL"
                        if domain is IntelligenceDomain.MACROECONOMICS_TRADE
                        else "SERVICE_LAUNCH",
                    )
                ]
            )
            developments.append(
                packet.entries[0].developments[0].model_copy(update={"decision": decision})
            )
        return route_section(developments)

    def test_macro_new_and_update_go_to_the_pulse(self) -> None:
        macro = IntelligenceDomain.MACROECONOMICS_TRADE
        assert self._route((D.NEW, macro)) is DigestSection.MACRO_TRADE_PULSE
        assert self._route((D.UPDATE, macro)) is DigestSection.MACRO_TRADE_PULSE

    def test_other_domains_route_by_decision(self) -> None:
        ports = IntelligenceDomain.PORTS_TERMINALS
        assert self._route((D.NEW, ports)) is DigestSection.NEW_DEVELOPMENTS
        assert self._route((D.UPDATE, ports)) is DigestSection.UPDATES
        assert self._route((D.MONITOR, ports)) is DigestSection.WATCHLIST

    def test_a_macro_monitor_is_watchlist(self) -> None:
        assert (
            self._route((D.MONITOR, IntelligenceDomain.MACROECONOMICS_TRADE))
            is DigestSection.WATCHLIST
        )

    def test_a_story_first_reported_today_is_new_even_with_a_later_update(self) -> None:
        ports = IntelligenceDomain.PORTS_TERMINALS
        assert self._route((D.NEW, ports), (D.UPDATE, ports)) is DigestSection.NEW_DEVELOPMENTS


class TestGroupingAndStories:
    def test_two_developments_on_one_story_are_one_entry(self) -> None:
        tracked = story(milestones=(milestone(BEFORE_WINDOW, decision=D.NEW),))
        packet = assemble(
            [
                verdict(decision=D.UPDATE, story_id=tracked.event_id, headline="First step"),
                verdict(decision=D.UPDATE, story_id=tracked.event_id, headline="Second step"),
                verdict(headline="Something else"),
            ],
            [tracked],
        )
        assert len(packet.entries) == 2
        grouped = next(e for e in packet.entries if e.story is not None)
        assert [d.headline for d in grouped.developments] == ["First step", "Second step"]

    def test_an_update_to_an_unknown_story_fails_loudly(self) -> None:
        with pytest.raises(DigestInputError, match="does not hold"):
            assemble(
                [verdict(decision=D.UPDATE, story_id="evt_01a0e600-0000-7e10-8000-00000000abcd")]
            )

    def test_a_new_verdict_links_to_the_story_its_plan_created(self) -> None:
        event = verdict()
        created = story(
            title=event.candidate.headline,
            first_seen=event.verified_at,
            milestones=(milestone(event.verified_at, decision=D.NEW),),
        )
        packet = assemble([event], [created])
        development = packet.entries[0].developments[0]
        assert development.story_id == created.event_id
        assert development.milestone_id == created.milestones[0].milestone_id
        assert packet.entries[0].story is not None
        assert packet.entries[0].story.tracked_before_window is False

    def test_an_untracked_development_has_no_story(self) -> None:
        packet = assemble([verdict(should_track=False)])
        assert packet.entries[0].story is None
        assert packet.entries[0].developments[0].story_id is None

    def test_an_ambiguous_milestone_link_fails_loudly(self) -> None:
        at = in_window()
        tracked = story(milestones=(milestone(at), milestone(at)))
        event = verdict(decision=D.UPDATE, story_id=tracked.event_id, verified_at=at)
        with pytest.raises(DigestInputError, match="milestones recorded by one verdict"):
            assemble([event], [tracked])

    def test_two_stories_opened_by_one_verdict_fail_loudly(self) -> None:
        event = verdict()
        twins = [
            story(
                title=event.candidate.headline,
                first_seen=event.verified_at,
                milestones=(milestone(event.verified_at, decision=D.NEW),),
            )
            for _ in range(2)
        ]
        with pytest.raises(DigestInputError, match="opened by one verdict"):
            assemble([event], twins)


class TestBoundedContext:
    def _history(self, count: int) -> tuple:  # type: ignore[type-arg]
        return tuple(
            milestone(BEFORE_WINDOW + timedelta(days=i), f"Step {i}") for i in range(count)
        )

    def test_keeps_the_original_and_the_most_recent_steps(self) -> None:
        at = in_window()
        tracked = story(milestones=(*self._history(6), milestone(at, "Today's step")))
        event = verdict(decision=D.UPDATE, story_id=tracked.event_id, verified_at=at)
        entry = assemble([event], [tracked]).entries[0]
        assert entry.developments[0].milestone_id == tracked.milestones[-1].milestone_id
        context = entry.story
        assert context is not None
        assert [m.description for m in context.prior_milestones] == ["Step 0", "Step 4", "Step 5"]
        assert context.omitted_prior_milestones == 3
        assert context.tracked_before_window

    def test_a_short_history_is_kept_whole(self) -> None:
        tracked = story(milestones=self._history(2))
        event = verdict(decision=D.UPDATE, story_id=tracked.event_id)
        context = assemble([event], [tracked]).entries[0].story
        assert context is not None
        assert [m.description for m in context.prior_milestones] == ["Step 0", "Step 1"]
        assert context.omitted_prior_milestones == 0

    def test_nothing_after_the_window_leaks_in(self) -> None:
        later = milestone(WINDOW_END + timedelta(days=1), "A later step")
        tracked = story(milestones=(*self._history(1), later))
        event = verdict(decision=D.UPDATE, story_id=tracked.event_id)
        context = assemble([event], [tracked]).entries[0].story
        assert context is not None
        assert "A later step" not in [m.description for m in context.prior_milestones]

    def test_history_can_be_switched_off(self) -> None:
        tracked = story(milestones=self._history(3))
        event = verdict(decision=D.UPDATE, story_id=tracked.event_id)
        bounded = limits().model_copy(update={"max_prior_milestones": 0})
        context = assemble([event], [tracked], limits=bounded).entries[0].story
        assert context is not None
        assert context.prior_milestones == ()
        assert context.omitted_prior_milestones == 3


_MACRO: dict[str, Any] = {
    "intelligence_domain": IntelligenceDomain.MACROECONOMICS_TRADE,
    "event_type": "INDICATOR_ACTUAL",
}


class TestReleaseContext:
    def test_an_actual_is_compared_with_the_latest_forecast(self) -> None:
        today = release("ACTUAL", 4.2, previous=3.8, previous_period="2024")
        at = in_window()
        tracked = story(
            identity=ReleaseIdentity(indicator_id="uae-gdp", reference_period="2025"),
            domain=IntelligenceDomain.MACROECONOMICS_TRADE,
            milestones=(
                milestone(BEFORE_WINDOW, release=release("FORECAST", 3.7, issuer="imf")),
                milestone(
                    BEFORE_WINDOW + timedelta(days=30),
                    release=release("FORECAST", 4.0, issuer="imf"),
                ),
                milestone(at, release=today),
            ),
        )
        event = verdict(
            decision=D.UPDATE,
            story_id=tracked.event_id,
            verified_at=at,
            release=today,
            **_MACRO,
        )
        entry = assemble([event], [tracked]).entries[0]
        assert entry.section is DigestSection.MACRO_TRADE_PULSE
        context = entry.release
        assert context is not None
        assert context.indicator_name == "UAE GDP"
        assert context.latest_kind == "ACTUAL"
        assert [s.reported_today for s in context.stages] == [False, False, True]
        assert len(context.comparisons) == 1
        comparison = context.comparisons[0]
        assert (comparison.outturn_value, comparison.forecast_value) == (4.2, 4.0)
        assert comparison.forecast_issuer_name == "International Monetary Fund"
        assert comparison.result == "ABOVE_EXPECTATION"
        assert comparison.label == "Real GDP growth, year on year"

    def test_a_revised_forecast_has_no_outturn_comparison(self) -> None:
        today = release("FORECAST", 3.5, issuer="imf", indicator="saudi-gdp", period="2026")
        at = in_window()
        tracked = story(
            identity=ReleaseIdentity(indicator_id="saudi-gdp", reference_period="2026"),
            domain=IntelligenceDomain.MACROECONOMICS_TRADE,
            milestones=(
                milestone(
                    BEFORE_WINDOW,
                    release=release(
                        "FORECAST", 4.0, issuer="imf", indicator="saudi-gdp", period="2026"
                    ),
                ),
                milestone(at, release=today),
            ),
        )
        event = verdict(
            decision=D.UPDATE,
            story_id=tracked.event_id,
            verified_at=at,
            release=today,
            **_MACRO,
        )
        context = assemble([event], [tracked]).entries[0].release
        assert context is not None
        assert context.latest_kind == "FORECAST"
        assert context.comparisons == ()

    def test_a_stage_the_ledger_does_not_hold_is_added_as_today(self) -> None:
        today = release("ACTUAL", 3.9, indicator="saudi-gdp", period="2026-Q2", issuer="gastat")
        event = verdict(release=today, should_track=False, **_MACRO)
        context = assemble([event]).entries[0].release
        assert context is not None
        assert len(context.stages) == 1
        assert context.stages[0].reported_today
        assert context.stages[0].issuer_name == "General Authority for Statistics"
        assert context.geography == "Saudi Arabia"

    def test_an_unconfigured_indicator_falls_back_to_its_ids(self) -> None:
        today = release("ACTUAL", 1.0, indicator="nowhere-gdp", issuer="nobody")
        event = verdict(release=today, should_track=False, **_MACRO)
        context = assemble([event]).entries[0].release
        assert context is not None
        assert context.indicator_name == "nowhere-gdp"
        assert context.stages[0].issuer_name == "nobody"
        assert context.stages[0].figures[0].unit == ""


class TestSources:
    def test_strongest_first_deduplicated_and_bounded(self) -> None:
        sources = (
            make_source(url="https://example-a.com/1", tier=SourceTier.TIER_3),
            make_source(
                url="https://example-b.com/2",
                tier=SourceTier.TIER_2,
                source_type=SourceType.TRADE_PRESS,
            ),
            make_source(
                url="https://example-c.com/3",
                tier=SourceTier.TIER_2,
                source_type=SourceType.NEWS_MEDIA,
            ),
            make_source(
                url="https://gov.example.ae/4",
                tier=SourceTier.TIER_1,
                source_type=SourceType.GOVERNMENT,
            ),
            make_source(url="https://example-a.com/1/", tier=SourceTier.TIER_3),
            make_source(url="https://example-d.com/5", tier=SourceTier.TIER_3),
        )
        event = verdict(sources=sources).model_copy(update={"verified_sources": sources})
        entry = assemble([event]).entries[0]
        assert [s.url for s in entry.sources] == [
            "https://gov.example.ae/4",
            "https://example-c.com/3",
            "https://example-b.com/2",
            "https://example-a.com/1",
        ]
        assert [s.ref for s in entry.sources] == ["E01-S1", "E01-S2", "E01-S3", "E01-S4"]

    def test_the_candidate_sources_stand_in_when_the_verifier_cited_none(self) -> None:
        event = verdict().model_copy(update={"verified_sources": ()})
        assert approved_sources(event) == event.candidate.sources


class TestFrozenFixture:
    def test_the_assembler_agrees_with_every_label(self) -> None:
        for s in scenarios():
            packet = assemble_scenario(
                s,
                event_types=event_types(),
                domains=domains(),
                indicators=indicators(),
                limits=limits(),
            )
            assert label_disagreements(s, packet) == (), s.id

    def test_full_day_has_more_eligible_entries_than_the_body_holds(self) -> None:
        s = scenario("full_day")
        packet = assemble_scenario(
            s,
            event_types=event_types(),
            domains=domains(),
            indicators=indicators(),
            limits=limits(),
        )
        assert packet.verified_count == 29
        assert len(packet.entries) == 22
        assert len(packet.entries) > limits().max_body_items
        assert {d.decision for e in packet.entries for d in e.developments} == {
            D.NEW,
            D.UPDATE,
            D.MONITOR,
        }

    def test_the_writer_never_sees_excluded_content_or_urls(self) -> None:
        s = scenario("full_day")
        packet = assemble_scenario(
            s,
            event_types=event_types(),
            domains=domains(),
            indicators=indicators(),
            limits=limits(),
        )
        text = build_input(packet, limits=limits())
        for excluded in packet.excluded:
            assert excluded.headline not in text
        assert "http" not in text
        assert "evt_" not in text and "cnd_" not in text and "mst_" not in text

    def test_an_old_monitor_story_without_a_development_is_not_offered(self) -> None:
        s = scenario("empty_day")
        packet = assemble_scenario(
            s,
            event_types=event_types(),
            domains=domains(),
            indicators=indicators(),
            limits=limits(),
        )
        assert any(story.current_status == "MONITORING" for story in s.stories)
        assert packet.entries == ()

    def test_quarterly_and_annual_stories_stay_separate(self) -> None:
        s = scenario("macro_cases")
        packet = assemble_scenario(
            s,
            event_types=event_types(),
            domains=domains(),
            indicators=indicators(),
            limits=limits(),
        )
        periods = {
            e.release.indicator_id + "|" + e.release.reference_period
            for e in packet.entries
            if e.release is not None
        }
        assert {"saudi-gdp|2026", "saudi-gdp|2026-Q2"} <= periods


def test_an_unconfigured_intelligence_domain_gets_a_readable_label() -> None:
    packet = assemble([verdict(intelligence_domain=IntelligenceDomain.MARINE_SERVICES)])
    assert packet.entries[0].developments[0].monitoring_area == "Marine Services"
