"""Weekly Digest contracts and publication rules: fail, never coerce."""

from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from daily_digest.models import VerificationDecision
from daily_digest.models.digest import ReportingWindow
from daily_digest.models.weekly import (
    StoryLifecycle,
    TimelineMilestone,
    WeeklyDigestInput,
    WeeklySection,
    period_of,
)
from daily_digest.reporting.weekly_schema import WeeklyDigestDraft, schema_for_weekly_packet
from daily_digest.reporting.weekly_validation import (
    summary_minimum,
    weekly_draft_conflicts,
    weekly_packet_conflicts,
    weekly_repair_instruction,
)
from tests.factories_weekly import (
    WEEK_END,
    WEEK_START,
    label_key_ref,
    weekly_draft_for,
    weekly_limits,
    weekly_packet,
)

D = VerificationDecision


def _conflicts(
    draft: WeeklyDigestDraft, packet: WeeklyDigestInput | None = None
) -> tuple[str, ...]:
    return weekly_draft_conflicts(draft, packet or weekly_packet(), limits=weekly_limits())


def _watch_refs() -> list[str]:
    return [b.ref for b in weekly_packet().bundles if b.section is WeeklySection.WATCH_AHEAD]


class TestContracts:
    def test_the_lifecycle_follows_the_decision(self) -> None:
        assert StoryLifecycle.of(D.MONITOR) is StoryLifecycle.DEVELOPING
        assert StoryLifecycle.of(D.UPDATE) is StoryLifecycle.ESTABLISHED
        with pytest.raises(ValueError, match="never sets"):
            StoryLifecycle.of(D.DUPLICATE)

    def test_a_period_covers_its_local_days(self) -> None:
        window = ReportingWindow(start=WEEK_START, end=WEEK_END, timezone="Asia/Dubai")
        assert period_of(window) == (date(2026, 9, 20), date(2026, 9, 26))

    @pytest.mark.parametrize(
        ("fields", "message"),
        [
            ({"decision": D.STALE}, "never adds a milestone"),
            ({"reportable": True, "development_id": None}, "names the development"),
            ({"milestone_id": None, "development_id": None}, "ledger milestone or"),
        ],
    )
    def test_a_timeline_point_is_coherent(self, fields: dict[str, object], message: str) -> None:
        base: dict[str, object] = {
            "milestone_id": "mst_01a0d794-e901-709d-af78-cf691cf5d7b8",
            "recorded_on": date(2026, 9, 22),
            "decision": D.UPDATE,
            "description": "A step.",
            "in_window": True,
            "reportable": False,
        }
        with pytest.raises(ValidationError, match=message):
            TimelineMilestone.model_validate(base | fields)

    @pytest.mark.parametrize(
        ("key", "update", "message"),
        [
            ("jubail-ct3", {"prior_milestones": "week"}, "prior milestone lies inside"),
            ("jubail-ct3", {"week_milestones": "prior"}, "week milestone lies outside"),
            ("jubail-ct3", {"lifecycle": StoryLifecycle.DEVELOPING}, "follow the latest"),
            ("jubail-ct3", {"open_signal": True}, "needs a developing latest"),
            ("jubail-ct3", {"section": WeeklySection.WATCH_AHEAD}, "only stories with an open"),
            ("gcc-rail-sa-kw", {"carry_forward": True}, "tracked before the window"),
            (
                "duqm-park",
                {
                    "section": WeeklySection.STORY_PROGRESSION,
                    "open_signal": False,
                    "lifecycle": StoryLifecycle.ESTABLISHED,
                },
                "follow the latest",
            ),
            ("msc-surcharge", {"tracked_before_window": True}, "cannot predate"),
        ],
    )
    def test_a_bundle_is_coherent(self, key: str, update: dict[str, object], message: str) -> None:
        bundle = weekly_packet().bundle(label_key_ref("full_week", key))
        assert bundle is not None
        data = bundle.model_dump()
        for name, value in update.items():
            if value == "week":
                data[name] = [m.model_dump() for m in bundle.week_milestones]
            elif value == "prior":
                data[name] = [m.model_dump() for m in bundle.prior_milestones]
            else:
                data[name] = value
        with pytest.raises(ValidationError, match=message):
            type(bundle).model_validate(data)

    def test_a_carry_forward_belongs_only_in_watch_ahead(self) -> None:
        bundle = weekly_packet().bundle(label_key_ref("full_week", "duqm-park"))
        assert bundle is not None
        data = bundle.model_dump() | {
            "section": WeeklySection.NEW_DEVELOPMENTS,
            "open_signal": False,
        }
        with pytest.raises(ValidationError, match="only in Watch Ahead"):
            type(bundle).model_validate(data)

    def test_the_schema_binds_every_reference_to_the_packet(self) -> None:
        packet = weekly_packet()
        defs = schema_for_weekly_packet(packet)["$defs"]
        refs = sorted(b.ref for b in packet.bundles)
        assert defs["WeeklyDraftItem"]["properties"]["entry_ref"]["enum"] == refs
        assert defs["WeeklyDraftBullet"]["properties"]["entry_refs"]["items"]["enum"] == refs
        assert defs["WeeklyDraftOmission"]["properties"]["entry_ref"]["enum"] == refs
        sources = defs["WeeklyDraftItem"]["properties"]["source_refs"]["items"]["enum"]
        assert "E01-S1" in sources
        assert "section" not in defs["WeeklyDraftItem"]["properties"]


class TestPacket:
    def test_an_assembled_packet_breaks_no_rule(self) -> None:
        assert weekly_packet_conflicts(weekly_packet()) == ()

    def test_a_tampered_packet_is_refused(self) -> None:
        packet = weekly_packet()
        first, second = packet.bundles[0], packet.bundles[1]
        moved = second.model_copy(
            update={"story_id": first.story_id, "developments": first.developments}
        )
        misrouted = packet.bundles[2].model_copy(update={"section": WeeklySection.WATCH_AHEAD})
        outside = packet.bundles[3].model_copy(
            update={
                "developments": tuple(
                    d.model_copy(update={"verified_at": WEEK_END + timedelta(days=1)})
                    for d in packet.bundles[3].developments
                )
            }
        )
        excluded = packet.excluded[0].model_copy(
            update={"development_id": packet.bundles[4].development_ids[0]}
        )
        tampered = packet.model_copy(
            update={
                "bundles": (first, moved, misrouted, outside, packet.bundles[4], first),
                "excluded": (excluded,),
            }
        )
        conflicts = " ".join(weekly_packet_conflicts(tampered))
        assert "appears more than once in the packet" in conflicts
        assert f"story {first.story_id} is in both" in conflicts
        assert "is in both E01 and E02" in conflicts
        assert "belongs in NEW_DEVELOPMENTS" in conflicts
        assert "verified outside the window" in conflicts
        assert "recorded as excluded" in conflicts

    def test_a_carry_forward_with_a_development_from_the_week_is_refused(self) -> None:
        packet = weekly_packet()
        bundle = packet.bundle(label_key_ref("full_week", "duqm-park"))
        assert bundle is not None
        moved = bundle.model_copy(
            update={
                "developments": tuple(
                    d.model_copy(update={"verified_at": WEEK_START + timedelta(days=1)})
                    for d in bundle.developments
                )
            }
        )
        conflicts = weekly_packet_conflicts(packet.model_copy(update={"bundles": (moved,)}))
        assert any(
            "carried forward but carries a development from the week" in c for c in conflicts
        )


class TestDraft:
    def test_a_valid_draft_breaks_no_rule(self) -> None:
        packet = weekly_packet()
        assert _conflicts(weekly_draft_for(packet)) == ()

    def test_every_story_is_accounted_for_once(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, ["E01", "E02"])
        broken = draft.model_copy(
            update={
                "body_items": (
                    *draft.body_items,
                    draft.body_items[0],
                    draft.body_items[0].model_copy(update={"entry_ref": "E98"}),
                ),
                "omitted_entries": (
                    *draft.omitted_entries[1:],
                    draft.omitted_entries[1],
                    draft.omitted_entries[1].model_copy(update={"entry_ref": "E01"}),
                    draft.omitted_entries[1].model_copy(update={"entry_ref": "E99"}),
                ),
            }
        )
        conflicts = " ".join(_conflicts(broken))
        assert "story E01 appears more than once in the body" in conflicts
        assert "is omitted more than once" in conflicts
        assert "story E99 was not supplied" in conflicts
        assert "story E98 was not supplied" in conflicts
        assert "story E01 is both a body item and omitted" in conflicts
        assert "story E03 is neither a body item nor omitted" in conflicts

    def test_caps_are_enforced_never_trimmed(self) -> None:
        packet = weekly_packet()
        refs = [b.ref for b in packet.bundles]
        draft = weekly_draft_for(packet, refs)
        conflicts = " ".join(_conflicts(draft))
        assert "the body has 23 stories; the limit is 12" in conflicts
        assert "Watch Ahead has 4 stories; the limit is 3" in conflicts

    def test_an_empty_body_is_refused(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, [])
        assert any("the body is empty" in c for c in _conflicts(draft))

    def test_sources_are_the_storys_own_and_bounded(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, ["E04"])
        item = draft.body_items[0]
        broken = draft.model_copy(
            update={
                "body_items": (
                    item.model_copy(update={"source_refs": ("E04-S1", "E04-S1", "E01-S1")}),
                ),
            }
        )
        conflicts = " ".join(_conflicts(broken))
        assert "cites 3 sources; the limit is 2" in conflicts
        assert "cites a source more than once" in conflicts
        assert "cites E01-S1, which is not one of its own sources" in conflicts
        none = draft.model_copy(
            update={"body_items": (item.model_copy(update={"source_refs": ()}),)}
        )
        assert any("cites no source" in c for c in _conflicts(none))

    def test_grounding_and_prose_rules(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, ["E04"])
        item = draft.body_items[0].model_copy(
            update={
                "headline": "Bonded zone opens with 300,000 sq m, see https://x.example E04",
                "what_changed": "It opened on 3 March 2026. " + "word " * 140,
                "why_it_matters": "",
            }
        )
        conflicts = " ".join(_conflicts(draft.model_copy(update={"body_items": (item,)})))
        assert "states numbers not in the facts supplied for it: 300000" in conflicts
        assert "contains a URL" in conflicts
        assert "names an internal reference" in conflicts
        assert "states dates not in the facts supplied for it: 3 March 2026" in conflicts
        assert "what_changed has" in conflicts and "the limit is 130" in conflicts
        assert "why_it_matters is empty" in conflicts

    def test_the_reporting_period_is_supported_for_every_story(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, ["E04"])
        item = draft.body_items[0].model_copy(
            update={"what_changed": "In the week from 20 September to 26 September, it opened."}
        )
        assert _conflicts(draft.model_copy(update={"body_items": (item,)})) == ()

    def test_a_number_from_another_story_is_refused(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, ["E04"])
        item = draft.body_items[0].model_copy(
            update={"what_changed": "It opened, as Kuwait grew 2.7% in 2025."}
        )
        assert any("2.7" in c for c in _conflicts(draft.model_copy(update={"body_items": (item,)})))

    def test_watch_ahead_must_read_as_developing(self) -> None:
        packet = weekly_packet()
        ref = _watch_refs()[0]
        draft = weekly_draft_for(packet, [ref])
        item = draft.body_items[0].model_copy(
            update={
                "headline": "Kuwait awards Shuwaikh terminal concession",
                "what_changed": "The concession was signed.",
            }
        )
        conflicts = " ".join(_conflicts(draft.model_copy(update={"body_items": (item,)})))
        assert f"body item {ref} headline reads as established" in conflicts
        assert f"body item {ref} what_changed reads as established" in conflicts

    def test_summary_rules(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, ["E01", "E02", "E03", "E04"])
        too_few = draft.model_copy(update={"executive_summary": draft.executive_summary[:2]})
        assert any("it needs at least 3" in c for c in _conflicts(too_few))
        bullet = draft.executive_summary[0]
        orphan = bullet.model_copy(update={"entry_refs": ("E09",)})
        empty = bullet.model_copy(update={"entry_refs": ()})
        many = draft.model_copy(
            update={"executive_summary": (bullet, orphan, empty, bullet, bullet, bullet)}
        )
        conflicts = " ".join(_conflicts(many))
        assert "the Executive Summary has 6 bullets; the limit is 5" in conflicts
        assert "more bullets than the body has stories" in conflicts
        assert "summary bullet 2 references E09, which is not in the body" in conflicts
        assert "summary bullet 3 references no body story" in conflicts

    def test_a_bullet_may_draw_on_several_stories_it_cites(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, ["E01", "E02", "E04"])
        joint = draft.executive_summary[0].model_copy(
            update={
                "text": "A Jebel Ali service was announced and a 250,000 sq m bonded zone opened.",
                "entry_refs": ("E01", "E04"),
            }
        )
        fine = draft.model_copy(update={"executive_summary": (joint, *draft.executive_summary[1:])})
        assert _conflicts(fine) == ()
        alone = joint.model_copy(update={"entry_refs": ("E01",)})
        broken = draft.model_copy(
            update={"executive_summary": (alone, *draft.executive_summary[1:])}
        )
        assert any("250000" in c for c in _conflicts(broken))

    def test_a_quiet_week_needs_only_as_many_bullets_as_stories(self) -> None:
        packet = weekly_packet("quiet_week")
        draft = weekly_draft_for(packet)
        assert len(draft.executive_summary) == 2
        assert _conflicts(draft, packet) == ()
        assert summary_minimum(2, weekly_limits()) == 2
        assert summary_minimum(9, weekly_limits()) == 3

    def test_the_repair_instruction_lists_the_rules_and_suggests_no_selection(self) -> None:
        text = weekly_repair_instruction(("rule one.", "rule two."))
        assert "- rule one.\n- rule two." in text
        assert "same stories" in text
