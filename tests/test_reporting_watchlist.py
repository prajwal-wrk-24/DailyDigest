"""The Watchlist: credible developing signals, reported as developing (ADR-0026).

A MONITOR that verification judged report-eligible reaches the Watchlist, is
written as unconfirmed, and - when later confirmed, progressed or abandoned -
stays one story. Deterministic throughout; the live writer run is recorded in
``docs/evaluations/milestone_6_daily_digest.md``.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from daily_digest.models.digest import DailyDigestInput, DigestSection
from daily_digest.models.enums import VerificationDecision
from daily_digest.models.identifiers import new_digest_id
from daily_digest.reporting.compose import compose_digest
from daily_digest.reporting.context import build_input
from daily_digest.reporting.evaluation import (
    assemble_scenario,
    gate_results,
    label_disagreements,
    load_scenarios,
    score_scenario,
)
from daily_digest.reporting.render import render_markdown
from daily_digest.reporting.validation import draft_conflicts, reads_as_developing
from tests.factories_reporting import (
    FIXTURE,
    domains,
    draft_for,
    event_types,
    indicators,
    limits,
)

V2 = FIXTURE.with_name("daily_digest_v2.jsonl")
AT = datetime(2026, 9, 28, 2, 30, tzinfo=UTC)


def _packet(scenario_id: str) -> DailyDigestInput:
    scenario = next(s for s in load_scenarios(V2) if s.id == scenario_id)
    return assemble_scenario(
        scenario,
        event_types=event_types(),
        domains=domains(),
        indicators=indicators(),
        limits=limits(),
    )


class TestFixtureV2:
    def test_v1_scenarios_are_kept_with_only_w1s_note_corrected(self) -> None:
        v1 = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
        v2 = [json.loads(line) for line in V2.read_text().splitlines()]
        assert [s["id"] for s in v2] == [s["id"] for s in v1] + [
            "watchlist_day1",
            "watchlist_day4_confirmed",
        ]
        for old, new in zip(v1, v2, strict=False):
            for a, b in zip(old["labels"], new["labels"], strict=True):
                if a["key"].startswith("W1-"):
                    assert "valid verifier output" in b["note"]
                    b = b | {"note": a["note"]}
                assert a == b
            assert {k: v for k, v in old.items() if k != "labels"} == {
                k: v for k, v in new.items() if k != "labels"
            }

    def test_the_assembler_agrees_with_every_label(self) -> None:
        for scenario in load_scenarios(V2):
            packet = assemble_scenario(
                scenario,
                event_types=event_types(),
                domains=domains(),
                indicators=indicators(),
                limits=limits(),
            )
            assert label_disagreements(scenario, packet) == (), scenario.id


class TestDayOne:
    def test_reportable_signals_reach_the_watchlist_and_nothing_else_does(self) -> None:
        packet = _packet("watchlist_day1")
        watch = [e for e in packet.entries if e.section is DigestSection.WATCHLIST]
        assert len(watch) == 4
        assert all(
            d.decision is VerificationDecision.MONITOR for e in watch for d in e.developments
        )
        assert {e.reason for e in packet.excluded} == {
            "NOT_REPORT_ELIGIBLE",  # the RAKEZ study: tracked, not reportable
            "DECISION_NOT_REPORTABLE",  # the rejected social-media rumour
        }

    def test_the_writer_is_told_each_signal_is_developing(self) -> None:
        text = build_input(_packet("watchlist_day1"), limits=limits())
        assert text.count("Evidentiary status: developing and not yet established") == 4
        assert "social media post claims" not in text

    def test_the_watchlist_cap_holds(self) -> None:
        packet = _packet("watchlist_day1")
        draft = draft_for(packet)  # every entry, four of them Watchlist
        assert "the Watchlist has 4 items; the limit is 3." in draft_conflicts(
            draft, packet, limits=limits()
        )

    def test_a_watchlist_item_written_as_established_is_refused(self) -> None:
        packet = _packet("watchlist_day1")
        ref = next(e.ref for e in packet.entries if e.section is DigestSection.WATCHLIST)
        draft = draft_for(packet, [ref])
        confident = draft.body_items[0].model_copy(
            update={
                "headline": "Maersk buys Wadi Logistics",
                "development": "Maersk has bought Wadi Logistics.",
            }
        )
        conflicts = draft_conflicts(
            draft.model_copy(update={"body_items": (confident,)}), packet, limits=limits()
        )
        assert sum("reads as established" in c for c in conflicts) == 2

    def test_a_valid_digest_renders_a_watchlist(self) -> None:
        packet = _packet("watchlist_day1")
        refs = [e.ref for e in packet.entries][:5]  # two confirmed, three signals
        digest = compose_digest(
            packet,
            draft_for(packet, refs),
            limits=limits(),
            digest_id=new_digest_id(),
            generated_at=AT,
        )
        markdown = render_markdown(digest)
        assert markdown.index("## New Developments") < markdown.index("## Watchlist")
        assert len(digest.items_in(DigestSection.WATCHLIST)) == 3


class TestDayFour:
    def test_later_stages_stay_on_the_same_stories(self) -> None:
        day1 = _packet("watchlist_day1")
        day4 = _packet("watchlist_day4_confirmed")
        day1_stories = {
            d.story_id for e in day1.entries for d in e.developments if d.story_id is not None
        }
        day4_stories = {d.story_id for e in day4.entries for d in e.developments}
        assert day4_stories <= day1_stories

    def test_confirmation_and_collapse_are_updates_progress_stays_developing(self) -> None:
        sections = {
            e.developments[0].headline.split()[0]: e.section
            for e in _packet("watchlist_day4_confirmed").entries
        }
        assert sections == {
            "Maersk": DigestSection.UPDATES,
            "Helion": DigestSection.UPDATES,
            "Kuwait": DigestSection.WATCHLIST,
        }

    def test_the_writer_sees_that_a_confirmed_story_began_as_a_signal(self) -> None:
        text = build_input(_packet("watchlist_day4_confirmed"), limits=limits())
        assert text.count("[recorded then as a developing signal, not yet established]") == 3


class TestScoring:
    def test_watchlist_measurements(self) -> None:
        scenario = next(s for s in load_scenarios(V2) if s.id == "watchlist_day1")
        packet = _packet("watchlist_day1")
        signal = next(e.ref for e in packet.entries if e.section is DigestSection.WATCHLIST)
        digest = compose_digest(
            packet,
            draft_for(packet, [signal]),
            limits=limits(),
            digest_id=new_digest_id(),
            generated_at=AT,
        )
        clean = score_scenario(scenario, packet, digest, limits=limits(), word_count=0)
        assert clean.watchlist_items == 1
        assert clean.watchlist_unmarked == ()
        assert clean.monitor_outside_watchlist == ()

        item = digest.items[0].model_copy(
            update={
                "section": DigestSection.NEW_DEVELOPMENTS,
                "headline": "Maersk buys Wadi Logistics",
            }
        )
        watch = item.model_copy(update={"section": DigestSection.WATCHLIST})
        forged = digest.model_copy(update={"items": (item, watch)})
        score = score_scenario(scenario, packet, forged, limits=limits(), word_count=0)
        assert score.monitor_outside_watchlist == (signal,)
        assert score.watchlist_unmarked == (signal,)
        gates = {g.name: g for g in gate_results([score])}
        assert not gates["watchlist_unmarked"].passed
        assert not gates["monitor_outside_watchlist"].passed


def test_status_words() -> None:
    assert reads_as_developing("Kuwait reportedly preparing a tender")
    assert reads_as_developing("Heads of terms agreed; concession still to be signed")
    assert not reads_as_developing("Maersk acquires Wadi Logistics")


def test_the_fixture_files_exist() -> None:
    assert Path(V2).exists()
