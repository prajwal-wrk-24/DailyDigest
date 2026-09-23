"""The occurrence-date contract (ADR-0012).

``StoryEvent.event_date`` means one thing only: the best-supported date the
underlying real-world event happened. It may be unknown, it is never
substituted from a date that answers a different question, and once known it
is not silently revised.
"""

from datetime import UTC, date, datetime

import pytest

from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import StoryStatus
from daily_digest.models.story import StoryEvent
from tests.factories import FIXED_NOW, make_milestone, make_story

LATER = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)


class TestUnknownDatesAreAllowed:
    def test_a_monitoring_story_may_have_no_event_date(self, tmp_ledger: StoryLedger) -> None:
        story = make_story(event_date=None, current_status=StoryStatus.MONITORING)

        created = tmp_ledger.create_story(story)

        assert created.event_date is None
        assert created.current_status is StoryStatus.MONITORING

    def test_an_active_story_may_also_have_no_event_date(self, tmp_ledger: StoryLedger) -> None:
        # Status and date knowledge are independent questions.
        created = tmp_ledger.create_story(
            make_story(event_date=None, current_status=StoryStatus.ACTIVE)
        )

        assert created.event_date is None

    def test_first_seen_is_still_required(self) -> None:
        # When we learned of it is always known, even when the event date is not.
        with pytest.raises(ValueError, match="first_seen"):
            StoryEvent.model_validate(
                make_story(event_date=None).model_dump(exclude={"first_seen"})
            )

    def test_first_seen_is_populated_on_an_undated_story(self, tmp_ledger: StoryLedger) -> None:
        created = tmp_ledger.create_story(make_story(event_date=None))

        assert created.first_seen == FIXED_NOW

    def test_a_milestone_may_have_an_unknown_occurrence_date(self) -> None:
        milestone = make_milestone(occurred_on=None)

        assert milestone.occurred_on is None
        # The system timestamp stays separate and always known, so history
        # remains orderable.
        assert milestone.recorded_at == FIXED_NOW

    def test_an_undated_story_survives_a_round_trip(
        self, tmp_path_factory: pytest.TempPathFactory
    ) -> None:
        path = tmp_path_factory.mktemp("ledger") / "story_ledger.jsonl"
        StoryLedger(path).create_story(make_story(event_date=None))

        reloaded = StoryLedger(path).list_stories()[0]

        assert reloaded.event_date is None


class TestFillingAnUnknownDate:
    def test_update_state_fills_a_previously_unknown_date(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(event_date=None))

        updated = tmp_ledger.update_state(
            story.event_id, event_date=date(2026, 5, 20), recorded_at=LATER
        )

        assert updated.event_date == date(2026, 5, 20)

    def test_a_known_date_is_never_overwritten(self, tmp_ledger: StoryLedger) -> None:
        # Later coverage is not automatically better evidence, and a canonical
        # date that silently moves is worse than one that is missing.
        story = tmp_ledger.create_story(make_story(event_date=date(2026, 2, 24)))

        updated = tmp_ledger.update_state(
            story.event_id, event_date=date(2026, 9, 9), recorded_at=LATER
        )

        assert updated.event_date == date(2026, 2, 24)

    def test_omitting_the_date_leaves_a_known_one_alone(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(event_date=date(2026, 2, 24)))

        updated = tmp_ledger.update_state(story.event_id, summary="Revised.", recorded_at=LATER)

        assert updated.event_date == date(2026, 2, 24)

    def test_omitting_the_date_leaves_an_unknown_one_unknown(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story(event_date=None))

        updated = tmp_ledger.update_state(story.event_id, summary="Revised.", recorded_at=LATER)

        assert updated.event_date is None


class TestDateFilteredSearch:
    def test_an_undated_story_never_matches_a_date_window(self, tmp_ledger: StoryLedger) -> None:
        # Treating unknown as a match would silently widen every window.
        tmp_ledger.create_story(make_story(event_date=None))

        assert (
            tmp_ledger.search(event_date_from=date(2020, 1, 1), event_date_to=date(2030, 1, 1))
            == ()
        )

    def test_an_undated_story_never_matches_a_lower_bound_alone(
        self, tmp_ledger: StoryLedger
    ) -> None:
        tmp_ledger.create_story(make_story(event_date=None))

        assert tmp_ledger.search(event_date_from=date(2020, 1, 1)) == ()

    def test_an_undated_story_never_matches_an_upper_bound_alone(
        self, tmp_ledger: StoryLedger
    ) -> None:
        tmp_ledger.create_story(make_story(event_date=None))

        assert tmp_ledger.search(event_date_to=date(2030, 1, 1)) == ()

    def test_an_undated_story_is_returned_by_an_undated_query(
        self, tmp_ledger: StoryLedger
    ) -> None:
        story = tmp_ledger.create_story(make_story(event_date=None))

        assert tmp_ledger.search(entity="Example Carrier") == (story,)

    def test_dated_stories_still_filter_normally(self, tmp_ledger: StoryLedger) -> None:
        inside = tmp_ledger.create_story(make_story(event_date=date(2026, 2, 24)))
        tmp_ledger.create_story(make_story(event_date=date(2025, 1, 1)))
        tmp_ledger.create_story(make_story(event_date=None))

        found = tmp_ledger.search(event_date_from=date(2026, 1, 1))

        assert found == (inside,)
