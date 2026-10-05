"""Mutation planning and application.

Two guarantees are load-bearing here and are tested as such:

* the plan is derived from the verdict deterministically, so the model can
  never cause a write it did not earn;
* applying a plan never loses anything already on a story.

Every test writes to a ``tmp_path`` ledger. The canonical ledger is guarded
session-wide by ``conftest``'s ``_canonical_ledger_untouched``.
"""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import StoryStatus, VerificationDecision
from daily_digest.models.verification import MutationAction
from daily_digest.verification.mutations import apply_plan, apply_plans, plan_for
from tests.factories import make_candidate, make_source, make_story, make_verified

LATER = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)


class TestPlanning:
    def test_new_and_tracked_creates_an_active_story(self) -> None:
        plan = plan_for(make_verified(decision=VerificationDecision.NEW, should_track=True))

        assert plan.action is MutationAction.CREATE
        assert plan.new_status is StoryStatus.ACTIVE

    def test_monitor_and_tracked_creates_a_monitoring_story(self) -> None:
        plan = plan_for(
            make_verified(
                decision=VerificationDecision.MONITOR,
                should_track=True,
                report_eligible=False,
            )
        )

        assert plan.action is MutationAction.CREATE
        assert plan.new_status is StoryStatus.MONITORING

    def test_new_but_not_tracked_creates_nothing(self) -> None:
        # Reportable and trackable are different questions: a one-off event
        # can be worth reporting and not worth a permanent record.
        plan = plan_for(
            make_verified(
                decision=VerificationDecision.NEW, should_track=False, report_eligible=True
            )
        )

        assert plan.action is MutationAction.NONE
        assert "not judged worth persistent tracking" in plan.reason

    def test_monitor_but_not_tracked_creates_nothing(self) -> None:
        plan = plan_for(
            make_verified(
                decision=VerificationDecision.MONITOR,
                should_track=False,
                report_eligible=False,
            )
        )

        assert plan.action is MutationAction.NONE

    def test_update_targets_the_matched_story(self) -> None:
        plan = plan_for(
            make_verified(
                decision=VerificationDecision.UPDATE,
                canonical_event_id="evt_0195a0bc-1234-7abc-8def-0123456789ab",
                material_change=True,
            )
        )

        assert plan.action is MutationAction.UPDATE
        assert plan.target_event_id == "evt_0195a0bc-1234-7abc-8def-0123456789ab"
        assert plan.new_status is None

    @pytest.mark.parametrize(
        "decision",
        [
            VerificationDecision.DUPLICATE,
            VerificationDecision.STALE,
            VerificationDecision.REJECT,
        ],
    )
    def test_these_decisions_never_mutate(self, decision: VerificationDecision) -> None:
        canonical = (
            "evt_0195a0bc-1234-7abc-8def-0123456789ab"
            if decision is VerificationDecision.DUPLICATE
            else None
        )
        plan = plan_for(
            make_verified(
                decision=decision,
                canonical_event_id=canonical,
                report_eligible=False,
                should_track=decision is not VerificationDecision.REJECT,
            )
        )

        assert plan.action is MutationAction.NONE

    def test_a_monitor_on_a_tracked_story_extends_it(self) -> None:
        # ADR-0026: a developing signal on a story already tracked extends that
        # story; opening a second one would split one development in two.
        plan = plan_for(
            make_verified(
                decision=VerificationDecision.MONITOR,
                canonical_event_id="evt_0195a0bc-1234-7abc-8def-0123456789ab",
                material_change=True,
                report_eligible=True,
                should_track=True,
            )
        )

        assert plan.action is MutationAction.UPDATE
        assert plan.target_event_id == "evt_0195a0bc-1234-7abc-8def-0123456789ab"
        assert plan.new_status is None

    def test_an_untracked_monitor_on_a_tracked_story_changes_nothing(self) -> None:
        plan = plan_for(
            make_verified(
                decision=VerificationDecision.MONITOR,
                canonical_event_id="evt_0195a0bc-1234-7abc-8def-0123456789ab",
                material_change=True,
                report_eligible=False,
                should_track=False,
            )
        )

        assert plan.action is MutationAction.NONE

    def test_stale_naming_a_tracked_story_still_changes_nothing(self) -> None:
        # The link is recorded on the verdict for the audit trail; the story
        # itself gains no milestone, because nothing new happened.
        plan = plan_for(
            make_verified(
                decision=VerificationDecision.STALE,
                canonical_event_id="evt_0195a0bc-1234-7abc-8def-0123456789ab",
                report_eligible=False,
                should_track=False,
            )
        )

        assert plan.action is MutationAction.NONE
        assert plan.target_event_id is None


class TestApplyCreate:
    def test_creates_exactly_one_story_with_its_first_milestone(
        self, tmp_ledger: StoryLedger
    ) -> None:
        event = make_verified(decision=VerificationDecision.NEW, should_track=True)

        applied = apply_plan(plan_for(event), event, tmp_ledger)

        assert applied.created is True
        assert len(tmp_ledger) == 1
        story = tmp_ledger.get(applied.event_id or "")
        assert len(story.milestones) == 1
        assert story.milestones[0].decision is VerificationDecision.NEW

    def test_a_monitoring_story_may_be_created_with_no_event_date(
        self, tmp_ledger: StoryLedger
    ) -> None:
        # The ordinary case for a credible proposal awaiting confirmation.
        event = make_verified(
            decision=VerificationDecision.MONITOR,
            confirmed_event_date=None,
            report_eligible=False,
            should_track=True,
        )

        applied = apply_plan(plan_for(event), event, tmp_ledger)
        story = tmp_ledger.get(applied.event_id or "")

        assert story.current_status is StoryStatus.MONITORING
        assert story.event_date is None
        assert story.first_seen is not None

    def test_the_publication_date_is_never_used_as_the_event_date(
        self, tmp_ledger: StoryLedger
    ) -> None:
        candidate = make_candidate(
            publication_date=date(2026, 2, 25), possible_event_date=date(2026, 2, 24)
        )
        event = make_verified(
            candidate=candidate,
            decision=VerificationDecision.NEW,
            confirmed_event_date=None,
            should_track=True,
        )

        applied = apply_plan(plan_for(event), event, tmp_ledger)
        story = tmp_ledger.get(applied.event_id or "")

        assert story.event_date is None
        assert story.event_date != candidate.publication_date

    def test_the_confirmed_date_is_used_when_the_evidence_establishes_one(
        self, tmp_ledger: StoryLedger
    ) -> None:
        event = make_verified(
            decision=VerificationDecision.NEW,
            confirmed_event_date=date(2026, 3, 15),
            should_track=True,
        )

        applied = apply_plan(plan_for(event), event, tmp_ledger)

        assert tmp_ledger.get(applied.event_id or "").event_date == date(2026, 3, 15)

    def test_a_none_plan_writes_nothing(self, tmp_ledger: StoryLedger) -> None:
        event = make_verified(decision=VerificationDecision.REJECT, report_eligible=False)

        applied = apply_plan(plan_for(event), event, tmp_ledger)

        assert applied.event_id is None
        assert len(tmp_ledger) == 0


class TestAppliedMilestoneProvenance:
    """An applied mutation names the milestone it added, so persistence never has to
    infer it from timestamps."""

    def test_a_create_returns_the_story_and_the_milestone_it_minted(
        self, tmp_ledger: StoryLedger
    ) -> None:
        event = make_verified(decision=VerificationDecision.NEW, should_track=True)

        applied = apply_plan(plan_for(event), event, tmp_ledger)

        story = tmp_ledger.get(applied.event_id or "")
        assert applied.milestone_id == story.milestones[0].milestone_id

    def test_an_update_returns_the_milestone_it_appended_not_an_earlier_one(
        self, tmp_ledger: StoryLedger
    ) -> None:
        story = make_story()
        tmp_ledger.create_story(story)
        event = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=story.event_id,
            verified_at=LATER,
        )

        applied = apply_plan(plan_for(event), event, tmp_ledger)

        milestones = tmp_ledger.get(story.event_id).milestones
        assert applied.event_id == story.event_id
        assert applied.milestone_id == milestones[-1].milestone_id

    def test_a_plan_that_changes_nothing_names_no_story_and_no_milestone(
        self, tmp_ledger: StoryLedger
    ) -> None:
        event = make_verified(decision=VerificationDecision.REJECT, report_eligible=False)

        applied = apply_plan(plan_for(event), event, tmp_ledger)

        assert applied.event_id is None and applied.milestone_id is None

    def test_every_plan_in_a_batch_reports_its_own_milestone(self, tmp_ledger: StoryLedger) -> None:
        first = make_verified(decision=VerificationDecision.NEW, should_track=True)
        second = make_verified(
            decision=VerificationDecision.NEW,
            should_track=True,
            candidate=make_candidate(
                headline="Unrelated terminal concession signed",
                entities=("Another Operator",),
                countries=("Oman",),
                corridors=(),
                event_type="CONCESSION_AWARD",
                possible_event_date=date(2026, 1, 5),
                sources=(make_source(url="https://other.example/concession"),),
            ),
        )

        applied = apply_plans((plan_for(first), plan_for(second)), (first, second), tmp_ledger)

        ids = [a.milestone_id for a in applied]
        stored = {m.milestone_id for story in tmp_ledger.list_stories() for m in story.milestones}
        assert len(set(ids)) == 2 and set(ids) == stored


class TestApplyUpdate:
    def _tracked(self, ledger: StoryLedger, **overrides: object) -> str:
        story = make_story(**overrides)
        ledger.create_story(story)
        return story.event_id

    def test_modifies_the_matched_story_instead_of_creating_another(
        self, tmp_ledger: StoryLedger
    ) -> None:
        event_id = self._tracked(tmp_ledger)
        event = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=event_id,
            material_change=True,
            new_state="Service start pushed to April.",
            verified_at=LATER,
        )

        apply_plan(plan_for(event), event, tmp_ledger)

        assert len(tmp_ledger) == 1
        assert tmp_ledger.get(event_id).current_summary == "Service start pushed to April."

    def test_milestone_history_survives(self, tmp_ledger: StoryLedger) -> None:
        from tests.factories import make_milestone

        existing = make_milestone(description="Originally announced.")
        event_id = self._tracked(tmp_ledger, milestones=(existing,))
        event = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=event_id,
            material_change=True,
            new_state="Now delayed.",
            verified_at=LATER,
        )

        apply_plan(plan_for(event), event, tmp_ledger)
        story = tmp_ledger.get(event_id)

        assert len(story.milestones) == 2
        assert story.milestones[0].description == "Originally announced."
        assert story.milestones[1].description == "Now delayed."

    def test_source_history_survives_and_grows(self, tmp_ledger: StoryLedger) -> None:
        original = make_source(url="https://www.example-shipping-news.com/original")
        event_id = self._tracked(tmp_ledger, sources=(original,))
        candidate = make_candidate(
            sources=(make_source(url="https://www.other-trade-press.com/follow-up"),)
        )
        event = make_verified(
            candidate=candidate,
            decision=VerificationDecision.UPDATE,
            canonical_event_id=event_id,
            material_change=True,
            verified_at=LATER,
        )

        apply_plan(plan_for(event), event, tmp_ledger)
        urls = {str(source.url) for source in tmp_ledger.get(event_id).sources}

        assert "https://www.example-shipping-news.com/original" in urls
        assert "https://www.other-trade-press.com/follow-up" in urls

    def test_advances_the_last_material_update(self, tmp_ledger: StoryLedger) -> None:
        event_id = self._tracked(tmp_ledger)
        before = tmp_ledger.get(event_id).last_material_update
        event = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=event_id,
            material_change=True,
            verified_at=LATER,
        )

        apply_plan(plan_for(event), event, tmp_ledger)

        assert tmp_ledger.get(event_id).last_material_update > before

    def test_does_not_change_status(self, tmp_ledger: StoryLedger) -> None:
        # Milestone 4 neither promotes nor closes stories.
        event_id = self._tracked(tmp_ledger, current_status=StoryStatus.MONITORING)
        event = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=event_id,
            material_change=True,
            verified_at=LATER,
        )

        apply_plan(plan_for(event), event, tmp_ledger)

        assert tmp_ledger.get(event_id).current_status is StoryStatus.MONITORING


class TestEventDateOnUpdate:
    def test_a_later_update_fills_a_previously_unknown_date(self, tmp_ledger: StoryLedger) -> None:
        story = make_story(event_date=None, current_status=StoryStatus.MONITORING)
        tmp_ledger.create_story(story)
        event = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=story.event_id,
            material_change=True,
            confirmed_event_date=date(2026, 5, 1),
            verified_at=LATER,
        )

        applied = apply_plan(plan_for(event), event, tmp_ledger)

        assert tmp_ledger.get(story.event_id).event_date == date(2026, 5, 1)
        assert applied.event_date_filled == date(2026, 5, 1)

    def test_a_known_date_is_not_overwritten_by_different_evidence(
        self, tmp_ledger: StoryLedger
    ) -> None:
        story = make_story(event_date=date(2026, 2, 24))
        tmp_ledger.create_story(story)
        event = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=story.event_id,
            material_change=True,
            confirmed_event_date=date(2026, 9, 9),
            verified_at=LATER,
        )

        applied = apply_plan(plan_for(event), event, tmp_ledger)

        assert tmp_ledger.get(story.event_id).event_date == date(2026, 2, 24)
        assert applied.event_date_filled is None

    def test_a_known_date_is_not_erased_by_unknown_evidence(self, tmp_ledger: StoryLedger) -> None:
        story = make_story(event_date=date(2026, 2, 24))
        tmp_ledger.create_story(story)
        event = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=story.event_id,
            material_change=True,
            confirmed_event_date=None,
            verified_at=LATER,
        )

        apply_plan(plan_for(event), event, tmp_ledger)

        assert tmp_ledger.get(story.event_id).event_date == date(2026, 2, 24)


class TestApplyPlans:
    def test_applies_each_plan_against_its_own_verdict(self, tmp_ledger: StoryLedger) -> None:
        tracked = make_verified(decision=VerificationDecision.NEW, should_track=True)
        rejected = make_verified(
            candidate=make_candidate(),
            decision=VerificationDecision.REJECT,
            report_eligible=False,
        )
        events = (tracked, rejected)
        plans = tuple(plan_for(event) for event in events)

        applied = apply_plans(plans, events, tmp_ledger)

        assert [a.created for a in applied] == [True, False]
        assert len(tmp_ledger) == 1

    def test_a_plan_with_no_matching_verdict_is_skipped(self, tmp_ledger: StoryLedger) -> None:
        event = make_verified(decision=VerificationDecision.NEW, should_track=True)
        orphan = plan_for(make_verified(candidate=make_candidate()))

        applied = apply_plans((orphan,), (event,), tmp_ledger)

        assert applied == ()
        assert len(tmp_ledger) == 0


class TestDevelopingStoryLifecycle:
    """A developing signal, followed until it is confirmed or ends (ADR-0026).

    One story throughout: the first milestone records that it began as a
    developing signal, later milestones record what happened. Status is not
    moved by verification (ADR-0013); see ADR-0026's recorded limitation.
    """

    def _signal(self, ledger: StoryLedger) -> str:
        first = make_verified(
            candidate=make_candidate(headline="Operator in talks for a Gulf terminal concession"),
            decision=VerificationDecision.MONITOR,
            report_eligible=True,
            should_track=True,
            new_state="Talks reported by two established outlets; no agreement signed.",
        )
        applied = apply_plans((plan_for(first),), (first,), ledger)
        assert applied[0].created
        event_id = applied[0].event_id
        assert event_id is not None
        assert ledger.get(event_id).current_status is StoryStatus.MONITORING
        return event_id

    def _follow(
        self, ledger: StoryLedger, event_id: str, decision: VerificationDecision, state: str
    ) -> None:
        later = make_verified(
            decision=decision,
            canonical_event_id=event_id,
            material_change=True,
            report_eligible=True,
            should_track=True,
            new_state=state,
            verified_at=LATER,
        )
        apply_plans((plan_for(later),), (later,), ledger)

    def test_confirmation_extends_the_same_story(self, tmp_ledger: StoryLedger) -> None:
        event_id = self._signal(tmp_ledger)
        self._follow(tmp_ledger, event_id, VerificationDecision.UPDATE, "Concession signed.")

        assert len(tmp_ledger) == 1
        story = tmp_ledger.get(event_id)
        assert [m.decision for m in story.milestones] == [
            VerificationDecision.MONITOR,
            VerificationDecision.UPDATE,
        ]
        assert story.current_summary == "Concession signed."

    def test_further_developing_news_extends_the_same_story(self, tmp_ledger: StoryLedger) -> None:
        event_id = self._signal(tmp_ledger)
        self._follow(tmp_ledger, event_id, VerificationDecision.MONITOR, "Exclusive talks.")

        assert len(tmp_ledger) == 1
        assert [m.decision for m in tmp_ledger.get(event_id).milestones] == [
            VerificationDecision.MONITOR,
            VerificationDecision.MONITOR,
        ]

    def test_a_collapse_is_recorded_on_the_same_story(self, tmp_ledger: StoryLedger) -> None:
        event_id = self._signal(tmp_ledger)
        self._follow(tmp_ledger, event_id, VerificationDecision.UPDATE, "Talks ended.")

        story = tmp_ledger.get(event_id)
        assert len(tmp_ledger) == 1
        assert story.current_summary == "Talks ended."
        # The recorded limitation: verification does not close stories.
        assert story.current_status is StoryStatus.MONITORING


def test_canonical_ledger_is_untouched_by_these_tests(repo_root: Path) -> None:
    """Explicit companion to conftest's session-wide guard."""
    canonical = repo_root / "state" / "story_ledger.jsonl"

    assert canonical.read_text(encoding="utf-8") == ""
