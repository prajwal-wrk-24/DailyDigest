"""Ledger mutations: creation, history, status transitions, deduplication."""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from daily_digest.config import EventTypesConfig
from daily_digest.ledger import (
    STORY_LEDGER_FILENAME,
    DuplicateStoryError,
    InvalidStatusTransitionError,
    InvalidStoryError,
    StoryLedger,
    StoryNotFoundError,
    UnknownEventTypeError,
)
from daily_digest.models import RelevanceLevel, StoryStatus, VerificationDecision
from tests.factories import (
    FIXED_NOW,
    make_digest_appearance,
    make_milestone,
    make_relevance,
    make_source,
    make_story,
)


class TestCreateStory:
    def test_creates_and_persists(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        assert tmp_ledger.get(story.event_id) == story
        assert tmp_ledger.path.exists()

    def test_duplicate_canonical_id_rejected(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        with pytest.raises(DuplicateStoryError, match=story.event_id):
            tmp_ledger.create_story(story)

    def test_duplicate_rejection_does_not_alter_the_stored_story(
        self, tmp_ledger: StoryLedger
    ) -> None:
        story = tmp_ledger.create_story(make_story(canonical_title="Original"))

        with pytest.raises(DuplicateStoryError):
            tmp_ledger.create_story(make_story(event_id=story.event_id, canonical_title="Other"))

        assert tmp_ledger.get(story.event_id).canonical_title == "Original"


class TestConfiguredEventTypeValidation:
    def _ledger(self, tmp_path: Path) -> StoryLedger:
        config = EventTypesConfig.model_validate(
            {
                "event_types": [
                    {"id": "SERVICE_LAUNCH", "label": "Service Launch", "domain": "OCEAN_CARRIERS"}
                ]
            }
        )
        return StoryLedger(tmp_path / STORY_LEDGER_FILENAME, event_types=config)

    def test_configured_type_accepted(self, tmp_path: Path) -> None:
        ledger = self._ledger(tmp_path)

        assert ledger.create_story(make_story(event_type="SERVICE_LAUNCH"))

    def test_unconfigured_type_rejected(self, tmp_path: Path) -> None:
        ledger = self._ledger(tmp_path)

        with pytest.raises(UnknownEventTypeError, match="PORT_CONCESSION"):
            ledger.create_story(make_story(event_type="PORT_CONCESSION"))

    def test_rejected_story_is_not_persisted(self, tmp_path: Path) -> None:
        ledger = self._ledger(tmp_path)

        with pytest.raises(UnknownEventTypeError):
            ledger.create_story(make_story(event_type="PORT_CONCESSION"))

        assert len(ledger) == 0

    def test_taxonomy_is_optional(self, tmp_ledger: StoryLedger) -> None:
        assert tmp_ledger.create_story(make_story(event_type="ANYTHING_AT_ALL"))


class TestMilestones:
    def test_append_adds_a_milestone(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        updated = tmp_ledger.append_milestone(story.event_id, make_milestone(description="First"))

        assert [m.description for m in updated.milestones] == ["First"]

    def test_history_accumulates_in_order(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())
        for label in ("First", "Second", "Third"):
            tmp_ledger.append_milestone(story.event_id, make_milestone(description=label))

        assert [m.description for m in tmp_ledger.get(story.event_id).milestones] == [
            "First",
            "Second",
            "Third",
        ]

    def test_earlier_milestones_survive_later_ones(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())
        first = make_milestone(description="First", occurred_on=date(2026, 1, 5))
        tmp_ledger.append_milestone(story.event_id, first)

        tmp_ledger.append_milestone(story.event_id, make_milestone(description="Second"))

        assert first in tmp_ledger.get(story.event_id).milestones

    def test_advances_last_material_update(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())
        later = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

        updated = tmp_ledger.append_milestone(story.event_id, make_milestone(recorded_at=later))

        assert updated.last_material_update == later

    def test_older_milestone_does_not_rewind_last_material_update(
        self, tmp_ledger: StoryLedger
    ) -> None:
        story = tmp_ledger.create_story(make_story())
        older = datetime(2025, 1, 1, 12, 0, tzinfo=UTC)

        updated = tmp_ledger.append_milestone(story.event_id, make_milestone(recorded_at=older))

        assert updated.last_material_update == story.last_material_update

    def test_unknown_story_raises(self, tmp_ledger: StoryLedger) -> None:
        with pytest.raises(StoryNotFoundError):
            tmp_ledger.append_milestone(make_story().event_id, make_milestone())


class TestUpdateState:
    def test_updates_the_summary(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        updated = tmp_ledger.update_state(story.event_id, summary="Now operating weekly.")

        assert updated.current_summary == "Now operating weekly."

    def test_summary_update_leaves_status_alone(self, tmp_ledger: StoryLedger) -> None:
        # An UPDATE decision revises a story without moving its lifecycle state.
        story = tmp_ledger.create_story(make_story(current_status=StoryStatus.ACTIVE))

        updated = tmp_ledger.update_state(story.event_id, summary="Revised.")

        assert updated.current_status is StoryStatus.ACTIVE

    def test_advances_last_material_update_when_material(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(first_seen=FIXED_NOW))

        updated = tmp_ledger.update_state(story.event_id, summary="Revised.", material=True)

        assert updated.last_material_update > story.last_material_update

    def test_immaterial_update_does_not_advance_it(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        updated = tmp_ledger.update_state(story.event_id, summary="Typo fix.", material=False)

        assert updated.last_material_update == story.last_material_update

    def test_updates_relevance(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        updated = tmp_ledger.update_state(
            story.event_id,
            dpworld_relevance=make_relevance(
                level=RelevanceLevel.INDIRECT, rationale="Downgraded."
            ),
        )

        assert updated.dpworld_relevance is not None
        assert updated.dpworld_relevance.level is RelevanceLevel.INDIRECT

    def test_never_truncates_history(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())
        tmp_ledger.append_milestone(story.event_id, make_milestone(description="Kept"))
        tmp_ledger.record_digest_appearance(story.event_id, make_digest_appearance())

        updated = tmp_ledger.update_state(
            story.event_id, summary="Revised.", status=StoryStatus.MONITORING
        )

        assert [m.description for m in updated.milestones] == ["Kept"]
        assert len(updated.sources) == 1
        assert len(updated.digest_appearances) == 1

    def test_unknown_story_raises(self, tmp_ledger: StoryLedger) -> None:
        with pytest.raises(StoryNotFoundError):
            tmp_ledger.update_state(make_story().event_id, summary="x")


class TestStatusTransitions:
    @pytest.mark.parametrize(
        ("start", "target"),
        [
            (StoryStatus.ACTIVE, StoryStatus.MONITORING),
            (StoryStatus.ACTIVE, StoryStatus.CLOSED),
            (StoryStatus.MONITORING, StoryStatus.ACTIVE),
            (StoryStatus.MONITORING, StoryStatus.CLOSED),
            (StoryStatus.CLOSED, StoryStatus.ACTIVE),
            (StoryStatus.CLOSED, StoryStatus.MONITORING),
        ],
    )
    def test_valid_transitions_are_allowed(
        self, tmp_ledger: StoryLedger, start: StoryStatus, target: StoryStatus
    ) -> None:
        story = tmp_ledger.create_story(make_story(current_status=start))

        assert tmp_ledger.update_state(story.event_id, status=target).current_status is target

    @pytest.mark.parametrize("status", list(StoryStatus))
    def test_self_transition_rejected(self, tmp_ledger: StoryLedger, status: StoryStatus) -> None:
        # Re-asserting the current status is a no-op that signals a caller bug.
        story = tmp_ledger.create_story(make_story(current_status=status))

        with pytest.raises(InvalidStatusTransitionError, match="cannot move"):
            tmp_ledger.update_state(story.event_id, status=status)

    def test_rejected_transition_leaves_the_story_unchanged(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(current_status=StoryStatus.ACTIVE))

        with pytest.raises(InvalidStatusTransitionError):
            tmp_ledger.update_state(
                story.event_id, summary="Should not apply", status=StoryStatus.ACTIVE
            )

        assert tmp_ledger.get(story.event_id) == story

    def test_closed_story_can_revive(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(current_status=StoryStatus.CLOSED))

        updated = tmp_ledger.update_state(story.event_id, status=StoryStatus.ACTIVE)

        assert updated.current_status is StoryStatus.ACTIVE

    def test_error_names_the_permitted_targets(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(current_status=StoryStatus.ACTIVE))

        with pytest.raises(InvalidStatusTransitionError, match="permitted: CLOSED, MONITORING"):
            tmp_ledger.update_state(story.event_id, status=StoryStatus.ACTIVE)


class TestSources:
    def test_adds_a_new_source(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(sources=()))

        updated = tmp_ledger.add_sources(story.event_id, [make_source()])

        assert len(updated.sources) == 1

    def test_duplicate_url_not_added_twice(self, tmp_ledger: StoryLedger) -> None:
        source = make_source()
        story = tmp_ledger.create_story(make_story(sources=(source,)))

        updated = tmp_ledger.add_sources(story.event_id, [source])

        assert len(updated.sources) == 1

    def test_deduplication_normalises_the_url(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(sources=(make_source(url="https://e.com/a"),)))

        updated = tmp_ledger.add_sources(
            story.event_id, [make_source(url="https://e.com/a/#section")]
        )

        assert len(updated.sources) == 1

    def test_earliest_retrieval_is_kept(self, tmp_ledger: StoryLedger) -> None:
        # Re-ingesting a source must not overwrite when we first saw it.
        original = make_source(retrieved_at=datetime(2026, 1, 1, 8, 0, tzinfo=UTC))
        story = tmp_ledger.create_story(make_story(sources=(original,)))

        updated = tmp_ledger.add_sources(
            story.event_id, [make_source(retrieved_at=datetime(2026, 9, 1, 8, 0, tzinfo=UTC))]
        )

        assert updated.sources[0].retrieved_at == original.retrieved_at

    def test_existing_sources_are_preserved(self, tmp_ledger: StoryLedger) -> None:
        first = make_source(url="https://e.com/one")
        story = tmp_ledger.create_story(make_story(sources=(first,)))

        updated = tmp_ledger.add_sources(story.event_id, [make_source(url="https://e.com/two")])

        assert first in updated.sources
        assert len(updated.sources) == 2

    def test_duplicates_within_one_batch_collapse(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(sources=()))

        updated = tmp_ledger.add_sources(
            story.event_id,
            [make_source(url="https://e.com/a"), make_source(url="https://e.com/a")],
        )

        assert len(updated.sources) == 1

    def test_adding_nothing_is_a_no_op(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        assert tmp_ledger.add_sources(story.event_id, []) == story


class TestDigestAppearances:
    def test_records_an_appearance(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        updated = tmp_ledger.record_digest_appearance(story.event_id, make_digest_appearance())

        assert len(updated.digest_appearances) == 1

    def test_is_idempotent_per_digest(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())
        appearance = make_digest_appearance()
        tmp_ledger.record_digest_appearance(story.event_id, appearance)

        updated = tmp_ledger.record_digest_appearance(story.event_id, appearance)

        assert len(updated.digest_appearances) == 1

    def test_different_digests_both_recorded(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())
        tmp_ledger.record_digest_appearance(story.event_id, make_digest_appearance())

        updated = tmp_ledger.record_digest_appearance(story.event_id, make_digest_appearance())

        assert len(updated.digest_appearances) == 2

    def test_unknown_story_raises(self, tmp_ledger: StoryLedger) -> None:
        with pytest.raises(StoryNotFoundError):
            tmp_ledger.record_digest_appearance(make_story().event_id, make_digest_appearance())


class TestAcceptanceLifecycle:
    def test_new_then_milestone_then_update_then_milestone(self, tmp_path: Path) -> None:
        """The lifecycle the brief's Milestone 1 acceptance criterion names."""
        path = tmp_path / STORY_LEDGER_FILENAME
        ledger = StoryLedger(path)

        story = ledger.create_story(make_story(current_status=StoryStatus.ACTIVE))
        ledger.append_milestone(
            story.event_id,
            make_milestone(description="Service announced.", decision=VerificationDecision.NEW),
        )
        ledger.update_state(story.event_id, summary="Service is now operating weekly.")
        ledger.append_milestone(
            story.event_id,
            make_milestone(
                description="First sailing completed.", decision=VerificationDecision.UPDATE
            ),
        )

        recovered = StoryLedger(path).get(story.event_id)

        assert [m.decision for m in recovered.milestones] == [
            VerificationDecision.NEW,
            VerificationDecision.UPDATE,
        ]
        assert recovered.current_summary == "Service is now operating weekly."
        assert recovered.current_status is StoryStatus.ACTIVE
        assert recovered.last_material_update > recovered.first_seen


class TestHistoricalReplay:
    def test_update_state_accepts_an_explicit_timestamp(self, tmp_ledger: StoryLedger) -> None:
        # Replaying a historical case must not stamp it with today's date.
        story = tmp_ledger.create_story(make_story())
        when = datetime(2026, 4, 3, 6, 15, tzinfo=UTC)

        updated = tmp_ledger.update_state(story.event_id, summary="Then.", recorded_at=when)

        assert updated.last_material_update == when

    def test_defaults_to_now_when_not_supplied(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        updated = tmp_ledger.update_state(story.event_id, summary="Now.")

        assert updated.last_material_update > story.last_material_update

    def test_explicit_timestamp_ignored_when_immaterial(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        updated = tmp_ledger.update_state(
            story.event_id,
            summary="Typo.",
            material=False,
            recorded_at=datetime(2026, 4, 3, 6, 15, tzinfo=UTC),
        )

        assert updated.last_material_update == story.last_material_update


class TestInvariantsSurviveWrites:
    def test_write_that_would_break_an_invariant_is_refused(self, tmp_ledger: StoryLedger) -> None:
        # Ledger operations build results with model_copy, which skips
        # validators. Without a re-check this would persist a record the
        # ledger then refuses to load - it would corrupt its own file.
        story = tmp_ledger.create_story(make_story())

        with pytest.raises(InvalidStoryError, match="cannot precede first_seen"):
            tmp_ledger.update_state(
                story.event_id,
                summary="Backdated.",
                recorded_at=datetime(2020, 1, 1, tzinfo=UTC),
            )

    def test_refused_write_leaves_the_story_untouched(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        with pytest.raises(InvalidStoryError):
            tmp_ledger.update_state(
                story.event_id, summary="Backdated.", recorded_at=datetime(2020, 1, 1, tzinfo=UTC)
            )

        assert tmp_ledger.get(story.event_id) == story

    def test_ledger_always_reloads_what_it_wrote(self, tmp_path: Path) -> None:
        path = tmp_path / STORY_LEDGER_FILENAME
        ledger = StoryLedger(path)
        story = ledger.create_story(make_story())
        ledger.append_milestone(story.event_id, make_milestone())
        ledger.update_state(story.event_id, summary="Revised.", status=StoryStatus.MONITORING)

        assert StoryLedger(path).get(story.event_id) == ledger.get(story.event_id)
