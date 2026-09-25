"""Semantic validation and the model-facing schema.

Pure logic: a contradictory verdict must be caught and named, never quietly
rewritten into a valid-looking one.
"""

import json

import pytest

from daily_digest.models.enums import VerificationDecision
from daily_digest.verification.schema import (
    VerificationOutcome,
    schema_for_shortlist,
)
from daily_digest.verification.validation import repair_instruction, semantic_conflicts
from tests.factories_verification import verification_outcome


def outcome(**overrides: object) -> VerificationOutcome:
    return VerificationOutcome.model_validate(verification_outcome(**overrides))


class TestCoherentAnswers:
    def test_a_clean_new_verdict_has_no_conflicts(self) -> None:
        assert semantic_conflicts(outcome(), shortlist_ids=()) == ()

    def test_a_clean_update_has_no_conflicts(self) -> None:
        result = outcome(
            decision=VerificationDecision.UPDATE.value,
            matched_story_id="evt_1",
            material_change=True,
            report_eligible=True,
        )

        assert semantic_conflicts(result, shortlist_ids=("evt_1",)) == ()

    def test_a_clean_duplicate_has_no_conflicts(self) -> None:
        result = outcome(
            decision=VerificationDecision.DUPLICATE.value,
            matched_story_id="evt_1",
            material_change=False,
            report_eligible=False,
            should_track=False,
        )

        assert semantic_conflicts(result, shortlist_ids=("evt_1",)) == ()

    def test_stale_without_a_match_has_no_conflicts(self) -> None:
        result = outcome(
            decision=VerificationDecision.STALE.value,
            matched_story_id=None,
            report_eligible=False,
            should_track=False,
        )

        assert semantic_conflicts(result, shortlist_ids=("evt_1",)) == ()

    def test_stale_may_name_the_tracked_story_it_belongs_to(self) -> None:
        # Optional, not required: an old event may or may not already be tracked.
        result = outcome(
            decision=VerificationDecision.STALE.value,
            matched_story_id="evt_1",
            report_eligible=False,
            should_track=False,
        )

        assert semantic_conflicts(result, shortlist_ids=("evt_1",)) == ()

    def test_monitor_may_be_tracked_but_not_reported(self) -> None:
        result = outcome(
            decision=VerificationDecision.MONITOR.value,
            report_eligible=False,
            should_track=True,
        )

        assert semantic_conflicts(result, shortlist_ids=()) == ()

    def test_a_credible_developing_signal_may_be_reported(self) -> None:
        # ADR-0026: MONITOR is an evidentiary state, not "not reportable".
        result = outcome(
            decision=VerificationDecision.MONITOR.value,
            report_eligible=True,
            should_track=True,
        )

        assert semantic_conflicts(result, shortlist_ids=()) == ()

    def test_a_developing_signal_may_extend_a_tracked_story(self) -> None:
        result = outcome(
            decision=VerificationDecision.MONITOR.value,
            matched_story_id="evt_1",
            material_change=True,
            report_eligible=True,
            should_track=True,
        )

        assert semantic_conflicts(result, shortlist_ids=("evt_1",)) == ()


class TestContradictions:
    def test_update_without_a_match_is_rejected(self) -> None:
        result = outcome(decision=VerificationDecision.UPDATE.value, matched_story_id=None)

        conflicts = semantic_conflicts(result, shortlist_ids=("evt_1",))

        assert any("matched_story_id was null" in c for c in conflicts)

    def test_update_without_a_material_change_is_rejected(self) -> None:
        result = outcome(
            decision=VerificationDecision.UPDATE.value,
            matched_story_id="evt_1",
            material_change=False,
        )

        conflicts = semantic_conflicts(result, shortlist_ids=("evt_1",))

        assert any("material_change must be true" in c for c in conflicts)

    def test_duplicate_without_a_match_is_rejected(self) -> None:
        result = outcome(
            decision=VerificationDecision.DUPLICATE.value,
            matched_story_id=None,
            report_eligible=False,
        )

        assert semantic_conflicts(result, shortlist_ids=("evt_1",))

    def test_new_with_a_match_is_rejected(self) -> None:
        result = outcome(decision=VerificationDecision.NEW.value, matched_story_id="evt_1")

        conflicts = semantic_conflicts(result, shortlist_ids=("evt_1",))

        assert any("must be null" in c for c in conflicts)

    def test_an_unsupplied_story_id_is_rejected(self) -> None:
        # Defence in depth: the schema already makes this impossible, and
        # application code refuses it anyway.
        result = outcome(
            decision=VerificationDecision.UPDATE.value, matched_story_id="evt_invented"
        )

        conflicts = semantic_conflicts(result, shortlist_ids=("evt_1",))

        assert any("not one of the supplied story ids" in c for c in conflicts)

    def test_an_unsupplied_id_is_named_when_no_shortlist_existed(self) -> None:
        result = outcome(
            decision=VerificationDecision.UPDATE.value, matched_story_id="evt_invented"
        )

        conflicts = semantic_conflicts(result, shortlist_ids=())

        assert any("none were supplied" in c for c in conflicts)

    @pytest.mark.parametrize(
        "decision",
        [
            VerificationDecision.DUPLICATE,
            VerificationDecision.STALE,
            VerificationDecision.REJECT,
        ],
    )
    def test_these_decisions_can_never_be_report_eligible(
        self, decision: VerificationDecision
    ) -> None:
        result = outcome(
            decision=decision.value,
            matched_story_id="evt_1" if decision is VerificationDecision.DUPLICATE else None,
            report_eligible=True,
            should_track=False,
        )

        conflicts = semantic_conflicts(result, shortlist_ids=("evt_1",))

        assert any("cannot be report_eligible" in c for c in conflicts)

    @pytest.mark.parametrize(
        "decision",
        [
            VerificationDecision.DUPLICATE,
            VerificationDecision.STALE,
            VerificationDecision.REJECT,
        ],
    )
    def test_these_decisions_can_never_be_tracked(self, decision: VerificationDecision) -> None:
        result = outcome(
            decision=decision.value,
            matched_story_id="evt_1" if decision is VerificationDecision.DUPLICATE else None,
            report_eligible=False,
            should_track=True,
        )

        conflicts = semantic_conflicts(result, shortlist_ids=("evt_1",))

        assert conflicts == (f"{decision} cannot be tracked, so should_track must be false.",)

    @pytest.mark.parametrize(
        "decision",
        [VerificationDecision.NEW, VerificationDecision.MONITOR, VerificationDecision.UPDATE],
    )
    def test_decisions_that_can_open_or_extend_a_record_may_be_tracked(
        self, decision: VerificationDecision
    ) -> None:
        result = outcome(
            decision=decision.value,
            matched_story_id="evt_1" if decision is VerificationDecision.UPDATE else None,
            material_change=decision is VerificationDecision.UPDATE,
            report_eligible=False,
            should_track=True,
        )

        assert semantic_conflicts(result, shortlist_ids=("evt_1",)) == ()

    @pytest.mark.parametrize("report_eligible", [True, False])
    def test_every_monitor_must_be_tracked(self, report_eligible: bool) -> None:
        # Reported (Watchlist) or not, a developing signal is a developing
        # story; one too weak to follow is REJECT (ADR-0026).
        result = outcome(
            decision=VerificationDecision.MONITOR.value,
            report_eligible=report_eligible,
            should_track=False,
        )

        conflicts = semantic_conflicts(result, shortlist_ids=())

        assert conflicts == (
            "Every MONITOR must be tracked, so should_track must be true: a credible "
            "developing signal is followed until it is confirmed or ends. A signal too "
            "weak or immaterial to follow is REJECT, not MONITOR.",
        )

    def test_a_monitor_on_a_tracked_story_must_add_something(self) -> None:
        result = outcome(
            decision=VerificationDecision.MONITOR.value,
            matched_story_id="evt_1",
            material_change=False,
            report_eligible=False,
            should_track=True,
        )

        conflicts = semantic_conflicts(result, shortlist_ids=("evt_1",))

        assert len(conflicts) == 1
        assert "DUPLICATE" in conflicts[0]

    def test_confidence_outside_the_range_is_rejected(self) -> None:
        conflicts = semantic_conflicts(outcome(confidence=1.5), shortlist_ids=())

        assert any("confidence must be between" in c for c in conflicts)

    def test_several_conflicts_are_all_reported(self) -> None:
        result = outcome(
            decision=VerificationDecision.REJECT.value,
            report_eligible=True,
            should_track=True,
        )

        assert len(semantic_conflicts(result, shortlist_ids=())) == 2


class TestRepairInstruction:
    def test_lists_every_conflict(self) -> None:
        text = repair_instruction(("first problem.", "second problem."))

        assert "first problem." in text
        assert "second problem." in text

    def test_does_not_suggest_a_decision(self) -> None:
        # Repair must resolve the contradiction, not steer the verdict.
        text = repair_instruction(("UPDATE requires a material change.",)).lower()

        assert "do not change your decision merely to satisfy a rule" in text


class TestSchema:
    def test_every_field_is_required_for_strict_mode(self) -> None:
        schema = VerificationOutcome.model_json_schema()

        assert set(schema["required"]) == set(schema["properties"])
        assert schema["additionalProperties"] is False

    def test_no_unsupported_string_keywords_leak_in(self) -> None:
        # A pattern-constrained id type would make strict mode reject the
        # whole schema, which is why ids are plain strings here.
        assert "pattern" not in json.dumps(VerificationOutcome.model_json_schema())

    def test_the_shortlist_constrains_the_allowed_ids(self) -> None:
        patched = schema_for_shortlist(("evt_b", "evt_a"))

        branches = patched["properties"]["matched_story_id"]["anyOf"]
        string_branch = next(b for b in branches if b.get("type") == "string")
        assert string_branch["enum"] == ["evt_a", "evt_b"]

    def test_an_empty_shortlist_makes_a_match_structurally_impossible(self) -> None:
        patched = schema_for_shortlist(())

        assert patched["properties"]["matched_story_id"] == {"type": "null"}

    def test_patching_does_not_mutate_the_class_schema(self) -> None:
        schema_for_shortlist(("evt_a",))

        fresh = VerificationOutcome.model_json_schema()
        assert "enum" not in json.dumps(fresh["properties"]["matched_story_id"])

    def test_the_decision_vocabulary_is_closed(self) -> None:
        schema = VerificationOutcome.model_json_schema()

        assert set(schema["$defs"]["VerificationDecision"]["enum"]) == {
            "NEW",
            "UPDATE",
            "DUPLICATE",
            "STALE",
            "MONITOR",
            "REJECT",
        }
