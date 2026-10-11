"""Stories as rows and the net change between two ledgers, without a database."""

from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from daily_digest.db.stories import (
    StoryHistoryError,
    milestone_params,
    net_changes,
    source_params,
    story_from_rows,
    story_params,
)
from daily_digest.models.enums import StoryStatus
from daily_digest.models.release import ReleaseIdentity
from daily_digest.models.story import StoryEvent
from tests.factories import (
    FIXED_NOW,
    make_digest_appearance,
    make_milestone,
    make_relevance,
    make_source,
    make_story,
)
from tests.factories_reporting import release

RUN = "shadow-daily-2026-10-01-asia-dubai"
LATER = FIXED_NOW + timedelta(hours=1)


def plain(value: Any) -> Any:
    """What the database hands back for a parameter: jsonb is already loaded."""
    return value.obj if isinstance(value, Jsonb) else value


def stored(story: StoryEvent) -> StoryEvent:
    """The story after a trip through its rows."""
    params = story_params(story, created_run_id=RUN, last_run_id=RUN)
    row = {k: plain(v) for k, v in params.items()}
    milestones = [{k: plain(v) for k, v in m.items()} for m in milestone_params(story, start=0)]
    sources = [{k: plain(v) for k, v in s.items()} for s in source_params(story, start=0)]
    return story_from_rows(row, milestones, sources)


def extended(story: StoryEvent, **changes: Any) -> StoryEvent:
    return story.model_copy(update=changes)


class TestRowsRoundTrip:
    def test_a_story_with_history_comes_back_equal(self) -> None:
        first = make_milestone(source_urls=("https://a.example/1",))
        second = make_milestone(recorded_at=LATER, description="Then more.")
        story = make_story(
            milestones=(first, second),
            sources=(make_source(), make_source(url="https://other.example/x")),
            digest_appearances=(make_digest_appearance(),),
        )

        assert stored(story) == story

    def test_an_unknown_occurrence_date_and_no_relevance_stay_unknown(self) -> None:
        story = make_story(event_date=None, dpworld_relevance=None)

        assert stored(story).event_date is None
        assert stored(story).dpworld_relevance is None

    def test_a_release_story_keeps_its_identity_and_each_stages_facts(self) -> None:
        story = make_story(
            event_type="INDICATOR_ACTUAL",
            release_identity=ReleaseIdentity(indicator_id="uae-gdp", reference_period="2025"),
            milestones=(make_milestone(release=release("FORECAST", 3.1)),),
        )

        back = stored(story)

        assert back == story
        assert back.release_identity is not None
        assert back.milestones[0].release is not None

    def test_the_rows_name_the_runs_and_order_history_by_position(self) -> None:
        story = make_story(milestones=(make_milestone(), make_milestone(recorded_at=LATER)))

        params = story_params(story, created_run_id="a", last_run_id="b")

        assert (params["created_run_id"], params["last_run_id"]) == ("a", "b")
        assert params["release_indicator_id"] is None
        assert [m["seq"] for m in milestone_params(story, start=0)] == [0, 1]
        assert [m["seq"] for m in milestone_params(story, start=1)] == [1]
        assert [s["seq"] for s in source_params(story, start=0)] == [0]
        assert source_params(story, start=1) == []

    def test_plain_values_are_stored_as_plain_text(self) -> None:
        params = story_params(make_story(), created_run_id=RUN, last_run_id=RUN)

        assert type(params["current_status"]) is str
        assert all(type(line) is str for line in params["business_lines"])
        assert all(type(d) is str for d in params["intelligence_domains"])


class TestNetChanges:
    def test_nothing_changed_is_no_change(self) -> None:
        story = make_story()

        assert net_changes({story.event_id: story}, {story.event_id: story}) == ()
        assert net_changes({}, {}) == ()

    def test_a_new_story_is_written_whole(self) -> None:
        story = make_story(milestones=(make_milestone(),))

        (change,) = net_changes({}, {story.event_id: story})

        assert change.created and change.story == story
        assert (change.milestones_stored, change.sources_stored) == (0, 0)

    def test_an_extended_story_is_written_beyond_what_is_stored(self) -> None:
        old = make_story(milestones=(make_milestone(),))
        new = extended(
            old,
            milestones=(*old.milestones, make_milestone(recorded_at=LATER)),
            sources=(*old.sources, make_source(url="https://other.example/y")),
            current_summary="Updated.",
            last_material_update=LATER,
        )

        (change,) = net_changes({old.event_id: old}, {new.event_id: new})

        assert not change.created
        assert (change.milestones_stored, change.sources_stored) == (1, 1)
        assert [m["seq"] for m in milestone_params(new, start=change.milestones_stored)] == [1]
        assert [s["seq"] for s in source_params(new, start=change.sources_stored)] == [1]

    def test_changes_come_in_event_id_order_and_skip_what_did_not_change(self) -> None:
        untouched, other = make_story(), make_story()
        created = make_story()
        changed = extended(other, current_summary="Updated.")

        changes = net_changes(
            {untouched.event_id: untouched, other.event_id: other},
            {x.event_id: x for x in (created, changed, untouched)},
        )

        ids = [c.story.event_id for c in changes]
        assert ids == sorted([created.event_id, other.event_id])
        assert {c.story.event_id: c.created for c in changes} == {
            created.event_id: True,
            other.event_id: False,
        }

    def test_a_story_a_run_removed_is_refused(self) -> None:
        story = make_story()

        with pytest.raises(StoryHistoryError, match="cannot remove a story"):
            net_changes({story.event_id: story}, {})

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            ({"first_seen": FIXED_NOW - timedelta(days=1)}, "when it was first seen"),
            (
                {
                    "release_identity": ReleaseIdentity(
                        indicator_id="uae-gdp", reference_period="2026"
                    )
                },
                "release identity",
            ),
            ({"milestones": ()}, "stored milestones were rewritten"),
            ({"sources": ()}, "stored sources were rewritten"),
        ],
        ids=["first-seen", "release-identity", "milestones", "sources"],
    )
    def test_rewritten_history_or_identity_is_refused(
        self, change: dict[str, Any], message: str
    ) -> None:
        old = make_story(milestones=(make_milestone(),))
        new = extended(old, current_status=StoryStatus.MONITORING, **change)

        with pytest.raises(StoryHistoryError, match=message):
            net_changes({old.event_id: old}, {new.event_id: new})

    def test_two_sources_with_one_key_are_refused_not_dropped(self) -> None:
        story = make_story(
            sources=(
                make_source(),
                make_source(url="https://www.example-shipping-news.com/articles/new-gulf-service/"),
            )
        )

        with pytest.raises(StoryHistoryError, match="one dedupe key"):
            net_changes({}, {story.event_id: story})

    def test_two_stories_for_one_indicator_release_are_refused_with_the_reason(self) -> None:
        identity = ReleaseIdentity(indicator_id="qatar-gdp", reference_period="2026")
        first = make_story(release_identity=identity, event_type="INDICATOR_FORECAST")
        second = make_story(release_identity=identity, event_type="INDICATOR_FORECAST")
        other_period = make_story(
            release_identity=ReleaseIdentity(indicator_id="qatar-gdp", reference_period="2027"),
            event_type="INDICATOR_FORECAST",
        )

        with pytest.raises(StoryHistoryError, match=r"both the release qatar-gdp\|2026.*ADR-0024"):
            net_changes({}, {first.event_id: first, second.event_id: second})
        assert (
            len(net_changes({}, {first.event_id: first, other_period.event_id: other_period})) == 2
        )

    def test_relevance_and_digest_appearances_are_ordinary_updates(self) -> None:
        old = make_story(dpworld_relevance=None)
        new = extended(
            old,
            dpworld_relevance=make_relevance(),
            digest_appearances=(make_digest_appearance(),),
        )

        (change,) = net_changes({old.event_id: old}, {new.event_id: new})

        assert change.story == new
