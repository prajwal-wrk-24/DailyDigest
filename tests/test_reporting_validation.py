"""Publication rules for a writer's draft: fail, never coerce."""

from typing import Any

import pytest
from pydantic import BaseModel

from daily_digest.models.digest import DailyDigestInput
from daily_digest.models.enums import VerificationDecision
from daily_digest.reporting.evaluation import assemble_scenario
from daily_digest.reporting.schema import (
    DailyDigestDraft,
    DraftBodyItem,
    DraftOmission,
    DraftSummaryBullet,
    schema_for_packet,
)
from daily_digest.reporting.validation import (
    draft_conflicts,
    packet_conflicts,
    repair_instruction,
)
from tests.factories_reporting import (
    WINDOW_START,
    assemble,
    domains,
    draft_for,
    event_types,
    indicators,
    limits,
    scenario,
    verdict,
)


def _full_day() -> DailyDigestInput:
    return assemble_scenario(
        scenario("full_day"),
        event_types=event_types(),
        domains=domains(),
        indicators=indicators(),
        limits=limits(),
    )


def _conflicts(draft: DailyDigestDraft, packet: DailyDigestInput) -> tuple[str, ...]:
    return draft_conflicts(draft, packet, limits=limits())


def _item(draft: DailyDigestDraft, **changes: Any) -> DailyDigestDraft:
    first = draft.body_items[0].model_copy(update=changes)
    return draft.model_copy(update={"body_items": (first, *draft.body_items[1:])})


class TestAValidDraft:
    def test_has_no_conflicts(self) -> None:
        packet = _full_day()
        assert _conflicts(draft_for(packet), packet) == ()

    def test_a_small_selection_is_valid(self) -> None:
        packet = _full_day()
        assert _conflicts(draft_for(packet, ["E03", "E16"]), packet) == ()


class TestAccountability:
    def test_duplicate_body_item(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E03", "E05"])
        doubled = draft.model_copy(update={"body_items": (*draft.body_items, draft.body_items[0])})
        assert "entry E03 appears more than once in the body." in _conflicts(doubled, packet)

    def test_both_and_neither(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E03", "E05"])
        omitted = tuple(o for o in draft.omitted_entries if o.entry_ref != "E07")
        both = draft.model_copy(
            update={"omitted_entries": (*omitted, DraftOmission(entry_ref="E03", reason="x"))}
        )
        conflicts = _conflicts(both, packet)
        assert "entry E03 is both a body item and omitted." in conflicts
        assert "entry E07 is neither a body item nor omitted." in conflicts

    def test_omitted_twice(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E03"])
        twice = draft.model_copy(
            update={"omitted_entries": (*draft.omitted_entries, draft.omitted_entries[0])}
        )
        assert any("is omitted more than once" in c for c in _conflicts(twice, packet))

    def test_an_unknown_body_entry(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E03"])
        stray = draft.body_items[0].model_copy(update={"entry_ref": "E98"})
        conflicts = _conflicts(
            draft.model_copy(update={"body_items": (*draft.body_items, stray)}), packet
        )
        assert "entry E98 was not supplied." in conflicts

    def test_unknown_entry(self) -> None:
        packet = _full_day()
        draft = draft_for(packet)
        unknown = draft.model_copy(
            update={"omitted_entries": (DraftOmission(entry_ref="E99", reason="x"),)}
        )
        assert "entry E99 was not supplied." in _conflicts(unknown, packet)

    def test_an_empty_body_when_entries_exist(self) -> None:
        packet = _full_day()
        empty = draft_for(packet, [])
        assert "the body is empty, but eligible entries were supplied." in _conflicts(empty, packet)


class TestBounds:
    def test_too_many_body_items(self) -> None:
        packet = _full_day()
        refs = [e.ref for e in packet.entries][:13]
        assert "the body has 13 items; the limit is 12." in _conflicts(
            draft_for(packet, refs), packet
        )

    def test_too_many_watchlist_items(self) -> None:
        packet = _full_day()
        tight = limits().model_copy(update={"max_watchlist_items": 0})
        conflicts = draft_conflicts(draft_for(packet, ["E22"]), packet, limits=tight)
        assert "the Watchlist has 1 items; the limit is 0." in conflicts

    def test_sources(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E05"])
        assert "body item E05 cites no source." in _conflicts(_item(draft, source_refs=()), packet)
        three = ("E05-S1", "E05-S2", "E05-S3")
        assert "body item E05 cites 3 sources; the limit is 2." in _conflicts(
            _item(draft, source_refs=three), packet
        )
        assert "body item E05 cites a source more than once." in _conflicts(
            _item(draft, source_refs=("E05-S1", "E05-S1")), packet
        )
        assert "body item E05 cites E03-S1, which is not one of its own sources." in _conflicts(
            _item(draft, source_refs=("E03-S1",)), packet
        )

    def test_word_limits(self) -> None:
        packet = _full_day()
        long = " ".join(["word"] * 25)
        conflicts = _conflicts(_item(draft_for(packet, ["E05"]), headline=long), packet)
        assert "body item E05 headline has 25 words; the limit is 20." in conflicts

    def test_empty_text(self) -> None:
        packet = _full_day()
        conflicts = _conflicts(_item(draft_for(packet, ["E05"]), why_it_matters="  "), packet)
        assert "body item E05 why_it_matters is empty." in conflicts


class TestExecutiveSummary:
    def test_orphan_reference(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E03"])
        orphan = draft.model_copy(
            update={
                "executive_summary": (
                    DraftSummaryBullet(text="A customs law.", entry_refs=("E03", "E05")),
                )
            }
        )
        assert any(
            "references E05, which is not in the body" in c for c in _conflicts(orphan, packet)
        )

    def test_bullets_need_references_and_a_body(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E03"])
        bare = draft.model_copy(
            update={"executive_summary": (DraftSummaryBullet(text="A law.", entry_refs=()),)}
        )
        assert "summary bullet 1 references no body item." in _conflicts(bare, packet)
        none = draft.model_copy(update={"executive_summary": ()})
        assert "the Executive Summary is empty." in _conflicts(none, packet)

    def test_bullet_count(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E03"])
        bullet = draft.executive_summary[0]
        two = draft.model_copy(update={"executive_summary": (bullet, bullet)})
        assert "the Executive Summary has more bullets than the body has items." in _conflicts(
            two, packet
        )
        six = draft_for(packet).model_copy(update={"executive_summary": (bullet,) * 6})
        assert "the Executive Summary has 6 bullets; the limit is 5." in _conflicts(six, packet)

    def test_a_bullet_may_use_only_its_items_facts(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E03", "E16"])
        bullet = DraftSummaryBullet(text="Growth was 4.2%.", entry_refs=("E03",))
        conflicts = _conflicts(draft.model_copy(update={"executive_summary": (bullet,)}), packet)
        assert any("summary bullet 1 states numbers" in c and "4.2" in c for c in conflicts)
        grounded = bullet.model_copy(update={"entry_refs": ("E16",)})
        assert _conflicts(draft.model_copy(update={"executive_summary": (grounded,)}), packet) == ()


class TestGrounding:
    def test_numbers_must_come_from_the_entry(self) -> None:
        packet = _full_day()
        # E17 is the Saudi annual forecast; 3.9 belongs to the quarterly story (E19).
        draft = _item(draft_for(packet, ["E17"]), development="The IMF expects 3.9% growth.")
        assert any(
            "states numbers not in the facts supplied for it: 3.9" in c
            for c in _conflicts(draft, packet)
        )

    def test_dates_must_come_from_the_entry(self) -> None:
        packet = _full_day()
        draft = _item(
            draft_for(packet, ["E03"]), development="The law applies from 1 February 2027."
        )
        assert any("states dates not in the facts" in c for c in _conflicts(draft, packet))

    def test_urls_and_internal_references_are_refused(self) -> None:
        packet = _full_day()
        draft = draft_for(packet, ["E03"])
        conflicts = _conflicts(_item(draft, why_it_matters="See www.wam.ae (E03-S1)."), packet)
        assert any("contains a URL" in c for c in conflicts)
        assert any("names an internal reference" in c for c in conflicts)


class TestPacket:
    def test_an_assembled_packet_is_clean(self) -> None:
        assert packet_conflicts(_full_day()) == ()

    def test_tampered_packets_are_refused(self) -> None:
        packet = _full_day()
        first, second = packet.entries[0], packet.entries[1]
        repeated = packet.model_copy(update={"entries": (first, first.model_copy(), second)})
        conflicts = packet_conflicts(repeated)
        assert "entry E01 appears more than once in the packet." in conflicts
        assert any("is in both E01 and E01" in c for c in conflicts)

        stale_time = first.developments[0].model_copy(
            update={"verified_at": WINDOW_START.replace(year=2025)}
        )
        outside = packet.model_copy(
            update={
                "entries": (first.model_copy(update={"developments": (stale_time,)}),),
            }
        )
        assert "entry E01 carries a development verified outside the window." in packet_conflicts(
            outside
        )

    def test_an_excluded_development_cannot_be_offered(self) -> None:
        eligible = verdict()
        packet = assemble(
            [eligible, verdict(decision=VerificationDecision.REJECT, report_eligible=False)]
        )
        smuggled = packet.model_copy(
            update={
                "excluded": (
                    packet.excluded[0].model_copy(
                        update={"development_id": eligible.candidate.candidate_id}
                    ),
                )
            }
        )
        assert "entry E01 carries a development recorded as excluded." in packet_conflicts(smuggled)


class TestSchema:
    def test_references_are_bound_to_the_packet(self) -> None:
        packet = assemble([verdict(), verdict()])
        schema = schema_for_packet(packet)
        defs = schema["$defs"]
        assert defs["DraftBodyItem"]["properties"]["entry_ref"]["enum"] == ["E01", "E02"]
        assert defs["DraftBodyItem"]["properties"]["source_refs"]["items"]["enum"] == [
            "E01-S1",
            "E02-S1",
        ]
        assert defs["DraftSummaryBullet"]["properties"]["entry_refs"]["items"]["enum"] == [
            "E01",
            "E02",
        ]
        assert defs["DraftOmission"]["properties"]["entry_ref"]["enum"] == ["E01", "E02"]

    def test_strict_mode_shape(self) -> None:
        schema = DailyDigestDraft.model_json_schema()
        for model in (schema, *schema["$defs"].values()):
            assert model["additionalProperties"] is False
            assert set(model["required"]) == set(model["properties"])

    @pytest.mark.parametrize("model", [DraftBodyItem, DraftSummaryBullet, DraftOmission])
    def test_no_field_defaults(self, model: type[BaseModel]) -> None:
        assert all(field.is_required() for field in model.model_fields.values())


def test_repair_instruction_lists_every_conflict() -> None:
    text = repair_instruction(("rule one.", "rule two."))
    assert "- rule one.\n- rule two." in text
    assert "same entries" in text
