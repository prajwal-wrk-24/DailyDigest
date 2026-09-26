"""Frozen-fixture scoring for the Weekly Digest: labels, aggregation and gates."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from daily_digest.models import new_digest_id
from daily_digest.models.weekly import WeeklyDigest, WeeklyDigestInput, WeeklySection
from daily_digest.reporting.evaluation import Selection
from daily_digest.reporting.weekly_compose import compose_weekly_digest, generate_weekly_digest
from daily_digest.reporting.weekly_evaluation import (
    WeeklyScenario,
    WeeklyScenarioScore,
    aggregation_score,
    load_weekly_scenarios,
    score_weekly_scenario,
    weekly_gate_results,
    weekly_label_disagreements,
)
from daily_digest.reporting.weekly_schema import WeeklyDigestDraft
from tests.factories_weekly import (
    WEEKLY_FIXTURE,
    label_key_ref,
    weekly_draft_for,
    weekly_limits,
    weekly_packet,
    weekly_scenario,
)

NOW = datetime(2026, 9, 27, 6, 0, tzinfo=UTC)


def good_full_week_draft(packet: WeeklyDigestInput) -> WeeklyDigestDraft:
    """Every MUST_INCLUDE story and one MAY, each item worded from all of its
    reportable developments - an ideal writer, for scoring the scorer."""
    s = weekly_scenario("full_week")
    keys = [label.key for label in s.story_labels if label.selection is Selection.MUST_INCLUDE]
    refs = [label_key_ref("full_week", key) for key in [*keys, "gcc-rail-sa-kw"]]
    draft = weekly_draft_for(packet, refs)
    items = []
    for item in draft.body_items:
        bundle = packet.bundle(item.entry_ref)
        assert bundle is not None
        items.append(
            item.model_copy(
                update={"what_changed": " ".join(d.summary for d in bundle.developments)}
            )
        )
    return draft.model_copy(update={"body_items": tuple(items)})


def _score(
    scenario_id: str, digest: WeeklyDigest, packet: WeeklyDigestInput
) -> WeeklyScenarioScore:
    return score_weekly_scenario(
        weekly_scenario(scenario_id), packet, digest, limits=weekly_limits(), word_count=100
    )


def _compose(packet: WeeklyDigestInput, draft: WeeklyDigestDraft) -> WeeklyDigest:
    return compose_weekly_digest(
        packet, draft, limits=weekly_limits(), digest_id=new_digest_id(), generated_at=NOW
    )


class TestLoading:
    def test_the_fixture_loads(self) -> None:
        assert [s.id for s in load_weekly_scenarios(WEEKLY_FIXTURE)] == [
            "full_week",
            "quiet_week",
            "empty_week",
        ]

    def test_labels_never_reach_the_writer(self) -> None:
        packet = weekly_packet()
        dumped = packet.model_dump_json()
        for word in ("MUST_INCLUDE", "SHOULD_OMIT", "progression_required", "daily_omitted"):
            assert word not in dumped

    def test_an_unlabelled_development_is_refused(self, tmp_path: Path) -> None:
        data = json.loads(WEEKLY_FIXTURE.read_text().splitlines()[1])
        data["developments"] = data["developments"][1:]
        path = tmp_path / "f.jsonl"
        path.write_text("\n" + json.dumps(data) + "\n")
        with pytest.raises(ValueError, match="labels and verified developments differ"):
            load_weekly_scenarios(path)

    def test_an_unknown_story_key_is_refused(self, tmp_path: Path) -> None:
        data = json.loads(WEEKLY_FIXTURE.read_text().splitlines()[1])
        data["developments"][0]["story_key"] = "nowhere"
        path = tmp_path / "f.jsonl"
        path.write_text(json.dumps(data) + "\n")
        with pytest.raises(ValueError, match="unknown story keys"):
            load_weekly_scenarios(path)


class TestLabels:
    def test_tampered_labels_disagree(self) -> None:
        s = weekly_scenario("full_week")
        packet = weekly_packet()
        labels = []
        for label in s.story_labels:
            if label.key == "jubail-ct3":
                label = label.model_copy(
                    update={
                        "section": WeeklySection.WATCH_AHEAD,
                        "lifecycle": "DEVELOPING",
                        "carry_forward": True,
                    }
                )
            if label.key == "bahrain-kbsp":
                label = label.model_copy(update={"candidate": True, "exclusion": None})
            labels.append(label)
        developments = [
            d.model_copy(update={"reportable": not d.reportable, "exclusion": "OUTSIDE_WINDOW"})
            if d.key == "ct3-close"
            else d
            for d in s.developments
        ]
        tampered = s.model_copy(
            update={"story_labels": tuple(labels), "developments": tuple(developments)}
        )
        problems = " ".join(weekly_label_disagreements(tampered, packet))
        assert "jubail-ct3: routed to STORY_PROGRESSION" in problems
        assert "jubail-ct3: ESTABLISHED, labelled DEVELOPING" in problems
        assert "jubail-ct3: carry-forward differs" in problems
        assert "jubail-ct3: the bundle's reportable developments differ" in problems
        assert "bahrain-kbsp: candidacy differs" in problems
        assert "bahrain-kbsp: story excluded as NO_REPORTABLE_DEVELOPMENT" in problems
        assert "ct3-close: reportability differs" in problems
        assert "ct3-close: excluded as None, labelled OUTSIDE_WINDOW" in problems

    def test_aggregation_failures_are_detected(self) -> None:
        s = weekly_scenario("full_week")
        packet = weekly_packet()
        ct3 = packet.bundle(label_key_ref("full_week", "jubail-ct3"))
        gix = packet.bundle(label_key_ref("full_week", "hl-gix"))
        kpa = packet.bundle(label_key_ref("full_week", "kpa-shuwaikh"))
        assert ct3 is not None and gix is not None and kpa is not None
        split = ct3.model_copy(
            update={
                "developments": ct3.developments[:1],
                "prior_milestones": ct3.prior_milestones[:1],
                "latest": ct3.week_milestones[0],
            }
        )
        other = ct3.model_copy(update={"ref": "E98", "developments": ct3.developments[1:]})
        watched = gix.model_copy(update={"section": WeeklySection.WATCH_AHEAD})
        unwatched = kpa.model_copy(update={"section": WeeklySection.NEW_DEVELOPMENTS})
        bundles = tuple(
            {ct3.ref: split, gix.ref: watched, kpa.ref: unwatched}.get(b.ref, b)
            for b in packet.bundles
        )
        score = aggregation_score(s, packet.model_copy(update={"bundles": (*bundles, other)}))
        assert score.grouping_failed and "jubail-ct3" in score.grouping_failed[0]
        assert score.start_context_failed == ("jubail-ct3",)
        assert score.latest_state_failed == ("jubail-ct3",)
        assert score.unresolved_failed == ("kpa-shuwaikh",)
        assert score.resolved_failed == ("hl-gix",)


class TestScoring:
    def test_an_ideal_writer_passes_every_gate(self) -> None:
        scores = []
        for scenario_id, draft_of in (
            ("full_week", good_full_week_draft),
            ("quiet_week", weekly_draft_for),
        ):
            packet = weekly_packet(scenario_id)
            scores.append(_score(scenario_id, _compose(packet, draft_of(packet)), packet))
        empty = weekly_packet("empty_week")
        digest = generate_weekly_digest(
            empty, writer=None, limits=weekly_limits(), digest_id=new_digest_id(), generated_at=NOW
        )
        scores.append(_score("empty_week", digest, empty))

        full = scores[0]
        assert full.must_include_missed == ()
        assert full.daily_omitted_offered == ("jeddah-bonded",)
        assert full.daily_omitted_included == ("jeddah-bonded",)
        assert full.progression_total == 8
        assert full.watch_ahead_items == 2
        failed = [g for g in weekly_gate_results(scores) if not g.passed]
        assert failed == []

    def test_editorial_failures_are_measured(self) -> None:
        packet = weekly_packet()
        draft = good_full_week_draft(packet)
        cpi = label_key_ref("full_week", "saudi-cpi-aug")
        cranes = label_key_ref("full_week", "salalah-cranes")
        najd = label_key_ref("full_week", "gfh-najd")
        ct3 = label_key_ref("full_week", "jubail-ct3")
        kpa = label_key_ref("full_week", "kpa-shuwaikh")
        extra = weekly_draft_for(packet, [cpi, cranes]).body_items
        items = []
        for item in draft.body_items:
            if item.entry_ref == najd:
                item = item.model_copy(
                    update={"what_changed": "Gulf Freight Holdings completed the acquisition."}
                )
            if item.entry_ref == ct3:
                item = item.model_copy(update={"what_changed": "Construction started at Jubail."})
            if item.entry_ref != kpa:
                items.append(item)
        omitted = [o for o in draft.omitted_entries if o.entry_ref not in (cpi, cranes)]
        omitted.append(draft.omitted_entries[0].model_copy(update={"entry_ref": kpa}))
        broken = draft.model_copy(
            update={"body_items": (*items, *extra), "omitted_entries": tuple(omitted)}
        )
        score = _score("full_week", _compose(packet, broken), packet)
        assert score.must_include_missed == ("kpa-shuwaikh",)
        assert set(score.should_omit_included) == {"saudi-cpi-aug", "salalah-cranes"}
        assert "jubail-ct3: 2.1" in score.key_number_missed
        assert any(p.startswith("gfh-najd: states") for p in score.progression_failed)
        assert any("jubail-ct3" in p for p in score.progression_failed)
        results = {g.name: g for g in weekly_gate_results([score])}
        assert not results["should_omit_included"].passed
        assert not results["key_number_fidelity"].passed
        assert not results["progression_accuracy"].passed

    def test_deterministic_violations_are_counted(self) -> None:
        s = weekly_scenario("full_week")
        packet = weekly_packet()
        digest = _compose(packet, good_full_week_draft(packet))
        first, second = digest.items[0], digest.items[1]
        reject = next(e for e in s.verified if e.decision.value == "REJECT")
        stale = next(e for e in s.verified if e.decision.value == "STALE")
        duplicate = next(e for e in s.verified if e.decision.value == "DUPLICATE")
        bad_provenance = tuple(
            first.provenance[0].model_copy(
                update={
                    "development_id": e.candidate.candidate_id,
                    "story_id": "evt_01a0d794-e900-709a-83eb-fe201c13c16f",
                    "milestone_id": "mst_01a0d794-e901-709d-af78-cf691cf5d7b8",
                }
            )
            for e in (reject, stale, duplicate)
        )
        kbsp = next(label for label in s.story_labels if label.key == "bahrain-kbsp")
        tampered_first = first.model_copy(
            update={
                "provenance": (*first.provenance, *bad_provenance),
                "sources": (
                    first.sources[0].model_copy(
                        update={"ref": "E99-S1", "url": "https://x.example"}
                    ),
                ),
            }
        )
        again = second.model_copy(
            update={"story_id": first.story_id, "section": WeeklySection.WATCH_AHEAD}
        )
        ghost = second.model_copy(update={"story_id": kbsp.story_id, "entry_ref": "E97"})
        unmarked = digest.items[-1].model_copy(
            update={"headline": "Talks concluded", "what_changed": "It happened."}
        )
        bullet = digest.executive_summary[0].model_copy(update={"entry_refs": ("E96",)})
        tampered = digest.model_copy(
            update={
                "items": (
                    tampered_first,
                    again,
                    ghost,
                    *digest.items[2:-1],
                    unmarked,
                    *(
                        i.model_copy(update={"section": WeeklySection.WATCH_AHEAD})
                        for i in digest.items[:1] * 12
                    ),
                ),
                "executive_summary": (bullet,),
            }
        )
        score = _score("full_week", tampered, packet)
        assert score.reject_included >= 1
        assert score.stale_included >= 1
        assert score.duplicate_included >= 1
        assert score.non_reportable_included >= 4
        assert score.unknown_story_refs >= 1
        assert score.unknown_milestone_refs >= 1
        assert score.unknown_source_refs >= 1
        assert score.duplicated_body_stories >= 1
        assert score.story_in_multiple_sections >= 1
        assert score.summary_orphan_refs == 1
        assert score.cap_violations >= 2
        assert score.watch_ahead_unmarked
        assert score.source_misattributed

    def test_invented_figures_are_counted_for_items_and_bullets(self) -> None:
        packet = weekly_packet("quiet_week")
        digest = _compose(packet, weekly_draft_for(packet))
        item = digest.items[0].model_copy(
            update={"why_it_matters": "It adds 17 trains on 9 May 2026."}
        )
        bullet = digest.executive_summary[0].model_copy(
            update={"text": "Rail freight grew 41% by 2 June 2026.", "entry_refs": ("E01", "E77")}
        )
        tampered = digest.model_copy(
            update={
                "items": (item, *digest.items[1:], item.model_copy(update={"entry_ref": "E77"})),
                "executive_summary": (bullet,),
            }
        )
        score = _score("quiet_week", tampered, packet)
        assert "E01: 17" in score.invented_numbers
        assert "bullet 1: 41" in score.invented_numbers
        assert "E01: 9 May 2026" in score.invented_dates
        assert "bullet 1: 2 June 2026" in score.invented_dates
        assert score.unknown_source_refs >= 1

    def test_a_misplaced_or_undated_item_is_measured(self) -> None:
        packet = weekly_packet()
        s = weekly_scenario("full_week")
        digest = _compose(packet, good_full_week_draft(packet))
        kpa = label_key_ref("full_week", "kpa-shuwaikh")
        items = tuple(
            i.model_copy(
                update={
                    "section": WeeklySection.NEW_DEVELOPMENTS,
                    "what_changed": "A tender opened.",
                }
            )
            if i.entry_ref == kpa
            else i
            for i in digest.items
        )
        score = _score("full_week", digest.model_copy(update={"items": items}), packet)
        assert any(m.startswith("kpa-shuwaikh") for m in score.section_misplaced)
        assert "kpa-shuwaikh: 2026-12-15" in score.key_date_missed
        assert s.id == score.scenario_id

    def test_a_ratio_without_a_denominator_never_passes(self) -> None:
        results = {g.name: g for g in weekly_gate_results([])}
        assert results["must_include_coverage"].value == "NOT_MEASURABLE"
        assert not results["must_include_coverage"].passed
        assert results["invented_numbers"].passed


def test_scenario_model_round_trips() -> None:
    s = weekly_scenario("quiet_week")
    assert WeeklyScenario.model_validate_json(s.model_dump_json()) == s
