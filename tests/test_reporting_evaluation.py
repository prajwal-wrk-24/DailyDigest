"""Daily Digest evaluation scoring, against synthetic drafts - no model."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from daily_digest.models.digest import DailyDigest, DailyDigestInput, DigestSection
from daily_digest.models.identifiers import new_digest_id
from daily_digest.reporting.compose import compose_digest, generate_daily_digest
from daily_digest.reporting.evaluation import (
    DigestScenario,
    ScenarioScore,
    Selection,
    assemble_scenario,
    date_stated,
    gate_results,
    label_disagreements,
    load_scenarios,
    number_stated,
    score_scenario,
)
from daily_digest.reporting.render import render_markdown, word_count
from tests.factories_reporting import (
    FIXTURE,
    domains,
    draft_for,
    event_types,
    indicators,
    limits,
    scenario,
    scenarios,
)

AT = datetime(2026, 9, 25, 2, 30, tzinfo=UTC)


def _packet(s: DigestScenario) -> DailyDigestInput:
    return assemble_scenario(
        s, event_types=event_types(), domains=domains(), indicators=indicators(), limits=limits()
    )


def _score(s: DigestScenario, digest: DailyDigest, packet: DailyDigestInput) -> ScenarioScore:
    return score_scenario(
        s, packet, digest, limits=limits(), word_count=word_count(render_markdown(digest))
    )


def _digest(packet: DailyDigestInput, refs: list[str] | None) -> DailyDigest:
    return compose_digest(
        packet, draft_for(packet, refs), limits=limits(), digest_id=new_digest_id(), generated_at=AT
    )


class TestFixture:
    def test_every_scenario_loads_with_a_label_per_development(self) -> None:
        loaded = load_scenarios(FIXTURE)
        assert [s.id for s in loaded] == [
            "full_day",
            "macro_cases",
            "update_cases",
            "one_item",
            "empty_day",
        ]
        full = scenario("full_day")
        selections = [label.selection for label in full.labels if label.eligible]
        assert selections.count(Selection.MUST_INCLUDE) == 8
        assert selections.count(Selection.SHOULD_OMIT) == 4

    def test_the_full_day_spans_all_seven_domains(self) -> None:
        packet = _packet(scenario("full_day"))
        areas = {d.monitoring_area for e in packet.entries for d in e.developments}
        assert areas == {
            "Shipping & Maritime",
            "Government & Regulation",
            "Competitors & Infrastructure",
            "Trade Corridors",
            "Economic Zones & Industrial Cities",
            "Logistics",
            "Macroeconomic & Trade Releases",
        }

    def test_labels_never_reach_the_writer(self) -> None:
        from daily_digest.reporting.context import build_input

        text = build_input(_packet(scenario("full_day")), limits=limits())
        for word in ("MUST_INCLUDE", "MAY_INCLUDE", "SHOULD_OMIT", "S2-maersk"):
            assert word not in text

    def test_blank_lines_are_ignored(self, tmp_path: Path) -> None:
        path = tmp_path / "spaced.jsonl"
        path.write_text(FIXTURE.read_text(encoding="utf-8").replace("\n", "\n\n"), "utf-8")
        assert len(load_scenarios(path)) == len(scenarios())

    def test_label_disagreements_are_reported(self) -> None:
        s = scenario("one_item")
        packet = _packet(s)
        wrong = []
        for label in s.labels:
            if label.eligible:
                wrong.append(label.model_copy(update={"section": DigestSection.UPDATES}))
            elif label.key.startswith("X1"):
                wrong.append(label.model_copy(update={"eligible": True, "section": None}))
            else:
                wrong.append(label.model_copy(update={"exclusion": None}))
        problems = label_disagreements(s.model_copy(update={"labels": tuple(wrong)}), packet)
        assert any("routed to NEW_DEVELOPMENTS, labelled UPDATES" in p for p in problems)
        assert any("X1-khalifa-duplicate: eligibility differs" in p for p in problems)
        assert any(
            "X3-cold-chain-reject: excluded as DECISION_NOT_REPORTABLE" in p for p in problems
        )

    def test_a_missing_label_is_refused(self, tmp_path: Path) -> None:
        line = FIXTURE.read_text(encoding="utf-8").splitlines()[3]
        row = json.loads(line)
        row["labels"] = row["labels"][1:]
        path = tmp_path / "broken.jsonl"
        path.write_text(json.dumps(row) + "\n\n", encoding="utf-8")
        with pytest.raises(ValueError, match="labels and verified developments differ"):
            load_scenarios(path)


class TestScoring:
    def test_a_perfect_selection_passes_every_gate(self) -> None:
        s = scenario("full_day")
        packet = _packet(s)
        must = {
            label.development_id for label in s.labels if label.selection is Selection.MUST_INCLUDE
        }
        refs = [e.ref for e in packet.entries if must & set(e.development_ids)]
        score = _score(s, _digest(packet, refs), packet)
        assert score.must_include_missed == ()
        assert score.should_omit_included == ()
        assert score.section_misplaced == ()
        assert score.invented_numbers == () and score.invented_dates == ()
        assert score.key_number_missed == () and score.key_date_missed == ()
        assert score.selected_items == len(refs) == 8
        gates = gate_results([score])
        assert all(gate.passed for gate in gates), [g for g in gates if not g.passed]

    def test_misses_and_padding_are_counted(self) -> None:
        s = scenario("full_day")
        packet = _packet(s)
        # E02 is the surcharge (SHOULD_OMIT); E03 the customs law (MUST).
        score = _score(s, _digest(packet, ["E02", "E05"]), packet)
        assert "G1-uae-federal-customs-law" in score.must_include_missed
        assert score.should_omit_included == ("S3-hapag-lloyd-surcharge",)
        gates = {g.name: g for g in gate_results([score])}
        assert not gates["must_include_coverage"].passed

    def test_key_facts_must_be_stated(self) -> None:
        s = scenario("full_day")
        packet = _packet(s)
        draft = draft_for(packet, ["E03"])
        vague = draft.model_copy(
            update={
                "body_items": (
                    draft.body_items[0].model_copy(
                        update={"development": "The UAE issued a new customs law."}
                    ),
                )
            }
        )
        digest = compose_digest(
            packet, vague, limits=limits(), digest_id=new_digest_id(), generated_at=AT
        )
        score = _score(s, digest, packet)
        assert score.key_number_missed == ("G1-uae-federal-customs-law: 48",)
        assert score.key_date_missed == ()  # the headline states 1 January 2027

    def test_ineligible_content_in_a_digest_is_counted(self) -> None:
        s = scenario("full_day")
        packet = _packet(s)
        digest = _digest(packet, ["E03"])
        rejected = next(label for label in s.labels if label.key == "X3-cold-chain-reject")
        item = digest.items[0]
        forged = item.model_copy(
            update={
                "provenance": (
                    item.provenance[0].model_copy(
                        update={
                            "development_id": rejected.development_id,
                            "story_id": "evt_01a0e600-0000-7e10-8000-00000000ffff",
                        }
                    ),
                ),
                "section": DigestSection.UPDATES,
                "sources": (
                    item.sources[0].model_copy(
                        update={"ref": "E99-S1", "url": "https://example.com/unapproved"}
                    ),
                ),
            }
        )
        tampered = digest.model_copy(
            update={
                "items": (forged, forged),
                "executive_summary": (
                    digest.executive_summary[0].model_copy(update={"entry_refs": ("E77",)}),
                ),
            }
        )
        score = _score(s, tampered, packet)
        assert score.ineligible_included == 2
        assert score.reject_included == 2
        assert score.unknown_story_refs == 2
        assert score.unknown_source_refs == 2
        assert score.duplicated_body_developments == 2
        assert score.summary_orphan_refs == 1
        assert score.source_misattributed != ()
        assert not all(g.passed for g in gate_results([score]))

    def test_misplacement_missed_dates_and_unlabelled_items_are_counted(self) -> None:
        s = scenario("full_day")
        packet = _packet(s)
        digest = _digest(packet, ["E11", "E03"])
        moved = digest.items[0].model_copy(update={"section": DigestSection.WATCHLIST})
        # The Maersk update without its resumption date.
        quiet = digest.items[1].model_copy(
            update={"headline": "Maersk ME11 returns to Suez", "development": "Maersk said so."}
        )
        stranger = digest.items[0].model_copy(
            update={
                "provenance": (
                    digest.items[0]
                    .provenance[0]
                    .model_copy(
                        update={"development_id": "cnd_01a0e600-0000-7e00-8000-00000000eeee"}
                    ),
                )
            }
        )
        forged = digest.model_copy(update={"items": (moved, quiet, stranger)})
        score = _score(s, forged, packet)
        assert score.section_misplaced == (
            "G1-uae-federal-customs-law: WATCHLIST (expected NEW_DEVELOPMENTS)",
        )
        assert score.key_date_missed == ("S2-maersk-me11-suez-resumption: 2026-10-01",)
        assert score.ineligible_included == 1

    def test_cap_violations_are_counted(self) -> None:
        s = scenario("full_day")
        packet = _packet(s)
        digest = _digest(packet, ["E22"])
        tight = limits().model_copy(
            update={
                "max_body_items": 0,
                "max_watchlist_items": 0,
                "max_sources_per_item": 0,
                "max_summary_bullets": 0,
            }
        )
        score = score_scenario(s, packet, digest, limits=tight, word_count=0)
        assert score.cap_violations == 4

    def test_invented_facts_are_found_even_past_validation(self) -> None:
        s = scenario("one_item")
        packet = _packet(s)
        digest = _digest(packet, None)
        item = digest.items[0].model_copy(
            update={"why_it_matters": "Filings rise 17% from 3 March 2027."}
        )
        bullet = digest.executive_summary[0].model_copy(update={"text": "Up 7% on 9 May."})
        forged = digest.model_copy(update={"items": (item,), "executive_summary": (bullet,)})
        score = _score(s, forged, packet)
        assert score.invented_numbers == ("E01: 17", "E01: 3", "bullet 1: 7", "bullet 1: 9")
        assert score.invented_dates == ("E01: 3 March 2027", "bullet 1: 9 May")

    def test_the_empty_day_is_low_news_and_measurable(self) -> None:
        s = scenario("empty_day")
        packet = _packet(s)
        digest = generate_daily_digest(
            packet, writer=None, limits=limits(), digest_id=new_digest_id(), generated_at=AT
        )
        score = _score(s, digest, packet)
        assert score.status == "LOW_NEWS"
        assert score.entry_count == 0 and score.selected_items == 0

    def test_every_scenario_scores_cleanly_with_all_must_items(self) -> None:
        scores = []
        for s in scenarios():
            packet = _packet(s)
            if not packet.entries:
                continue
            must = {
                label.development_id
                for label in s.labels
                if label.selection is Selection.MUST_INCLUDE
            }
            refs = [e.ref for e in packet.entries if must & set(e.development_ids)]
            scores.append(_score(s, _digest(packet, refs), packet))
        assert all(g.passed for g in gate_results(scores))


class TestGates:
    def test_no_denominator_is_not_measurable_and_fails(self) -> None:
        gates = {g.name: g for g in gate_results([])}
        assert gates["must_include_coverage"].value == "NOT_MEASURABLE"
        assert not gates["must_include_coverage"].passed
        assert gates["invented_numbers"].passed

    def test_helpers(self) -> None:
        assert date_stated("from 1 October", date(2026, 10, 1))
        assert date_stated("on October 1, 2026", date(2026, 10, 1))
        assert not date_stated("on 1 October 2025", date(2026, 10, 1))
        assert number_stated("AED 1,730.5 billion", "1730.5")
        assert number_stated("4%", "4.0")
        assert not number_stated("4.2%", "4")
