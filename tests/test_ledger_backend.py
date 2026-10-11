"""The ledger backend seam: StoryLedger's rules hold over any backend.

``StoryLedger`` keeps every rule (validation, history, deduplication, atomic
batches); a backend only loads and saves. These tests prove the JSONL backend
is exactly ADR-0005's file, that the memory backend is indistinguishable to the
ledger, and that atomic blocks reach a backend once or not at all.
"""

import json
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path

import pytest

from daily_digest.ledger import (
    DuplicateStoryError,
    InvalidStatusTransitionError,
    InvalidStoryError,
    JsonlLedgerBackend,
    LedgerBackend,
    LedgerCorruptionError,
    MemoryLedgerBackend,
    StoryLedger,
    default_ledger_path,
)
from daily_digest.models.enums import StoryStatus
from daily_digest.models.story import StoryEvent
from tests.factories import (
    FIXED_NOW,
    make_digest_appearance,
    make_milestone,
    make_source,
    make_story,
)


class CountingBackend:
    """A memory backend that records every snapshot it is asked to save."""

    def __init__(self) -> None:
        self.inner = MemoryLedgerBackend()
        self.saves: list[dict[str, StoryEvent]] = []

    def load(self) -> dict[str, StoryEvent]:
        return self.inner.load()

    def save(self, stories: Mapping[str, StoryEvent]) -> None:
        self.saves.append(dict(stories))
        self.inner.save(stories)


class FailingBackend(CountingBackend):
    def save(self, stories: Mapping[str, StoryEvent]) -> None:
        raise OSError(28, "No space left on device")


def _history(ledger: StoryLedger, story: StoryEvent) -> None:
    """The same sequence of ledger operations, with every time fixed."""
    created = ledger.create_story(story)
    ledger.append_milestone(
        created.event_id,
        make_milestone(
            milestone_id="mst_01900000-0000-7000-8000-000000000001",
            recorded_at=FIXED_NOW + timedelta(hours=1),
        ),
    )
    ledger.add_sources(created.event_id, [make_source(url="https://example.com/second")])
    ledger.update_state(
        created.event_id,
        summary="A revised summary.",
        recorded_at=FIXED_NOW + timedelta(hours=2),
    )
    ledger.record_digest_appearance(
        created.event_id,
        make_digest_appearance(digest_id="dig_01900000-0000-7000-8000-000000000001"),
    )


class TestJsonlBackend:
    def test_a_path_opens_the_jsonl_backend(self, tmp_path: Path) -> None:
        path = default_ledger_path(tmp_path)

        assert StoryLedger(path).path == path
        assert StoryLedger(str(path)).path == path
        assert StoryLedger(JsonlLedgerBackend(path)).path == path

    def test_stories_with_their_whole_history_round_trip_unchanged(self, tmp_path: Path) -> None:
        backend = JsonlLedgerBackend(default_ledger_path(tmp_path))
        ledger = StoryLedger(backend)
        _history(ledger, make_story())
        saved = ledger.list_stories()

        assert tuple(backend.load().values()) == saved
        assert StoryLedger(backend.path).list_stories() == saved

    def test_a_missing_file_loads_empty_and_is_not_created(self, tmp_path: Path) -> None:
        backend = JsonlLedgerBackend(tmp_path / "absent.jsonl")

        assert backend.load() == {}
        assert not backend.path.exists()

    def test_the_file_is_one_sorted_line_per_story_whatever_the_save_order(
        self, tmp_path: Path
    ) -> None:
        stories = [make_story() for _ in range(3)]
        forward, backward = tmp_path / "a" / "ledger.jsonl", tmp_path / "b" / "ledger.jsonl"

        JsonlLedgerBackend(forward).save({s.event_id: s for s in stories})
        JsonlLedgerBackend(backward).save({s.event_id: s for s in reversed(stories)})

        assert forward.read_bytes() == backward.read_bytes()
        lines = forward.read_text(encoding="utf-8").splitlines()
        assert [json.loads(line)["event_id"] for line in lines] == sorted(
            s.event_id for s in stories
        )
        assert forward.read_text(encoding="utf-8") == "".join(
            s.model_dump_json() + "\n" for s in sorted(stories, key=lambda s: s.event_id)
        )

    def test_a_failed_write_leaves_the_old_file_and_no_temp_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = JsonlLedgerBackend(default_ledger_path(tmp_path))
        first = make_story()
        backend.save({first.event_id: first})
        before = backend.path.read_bytes()

        def disk_full(src: object, dst: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("os.replace", disk_full)
        second = make_story()
        with pytest.raises(OSError, match="No space left"):
            backend.save({first.event_id: first, second.event_id: second})

        assert backend.path.read_bytes() == before
        assert list(tmp_path.glob("*.tmp")) == []

    def test_a_corrupt_file_is_refused_by_the_backend_and_the_ledger(self, tmp_path: Path) -> None:
        path = default_ledger_path(tmp_path)
        path.write_text("{not json\n", encoding="utf-8")

        with pytest.raises(LedgerCorruptionError, match="line 1"):
            JsonlLedgerBackend(path).load()
        with pytest.raises(LedgerCorruptionError, match="line 1"):
            StoryLedger(path)


class TestMemoryBackend:
    def test_it_starts_empty_or_with_the_stories_it_is_given(self) -> None:
        story = make_story()

        assert MemoryLedgerBackend().load() == {}
        assert MemoryLedgerBackend({story.event_id: story}).load() == {story.event_id: story}

    def test_it_never_aliases_a_callers_mapping(self) -> None:
        story = make_story()
        given = {story.event_id: story}
        backend = MemoryLedgerBackend(given)
        given.clear()

        loaded = backend.load()
        loaded.clear()

        assert backend.load() == {story.event_id: story}

        other = make_story()
        saved = {other.event_id: other}
        backend.save(saved)
        saved.clear()
        assert backend.load() == {other.event_id: other}

    def test_a_ledger_over_it_reloads_what_it_wrote(self) -> None:
        backend = MemoryLedgerBackend()
        ledger = StoryLedger(backend)
        _history(ledger, make_story())

        assert StoryLedger(backend).list_stories() == ledger.list_stories()

    def test_a_ledger_over_it_has_no_file(self) -> None:
        with pytest.raises(AttributeError, match="not backed by a file"):
            _ = StoryLedger(MemoryLedgerBackend()).path

    def test_both_backends_satisfy_the_protocol(self, tmp_path: Path) -> None:
        backends: list[LedgerBackend] = [
            MemoryLedgerBackend(),
            JsonlLedgerBackend(default_ledger_path(tmp_path)),
        ]
        story = make_story()
        for backend in backends:
            backend.save({story.event_id: story})
            assert backend.load() == {story.event_id: story}


class TestTheRulesLiveInTheLedgerNotTheBackend:
    def test_the_same_operations_give_identical_stories_on_either_backend(
        self, tmp_path: Path
    ) -> None:
        story = make_story()
        on_file = StoryLedger(default_ledger_path(tmp_path))
        in_memory = StoryLedger(MemoryLedgerBackend())

        _history(on_file, story)
        _history(in_memory, story)

        assert on_file.list_stories() == in_memory.list_stories()
        assert StoryLedger(on_file.path).list_stories() == in_memory.list_stories()
        (result,) = in_memory.list_stories()
        assert len(result.milestones) == 1 and len(result.sources) == 2
        assert result.current_summary == "A revised summary."

    def test_rejections_are_the_ledgers_and_write_nothing(self) -> None:
        backend = CountingBackend()
        ledger = StoryLedger(backend)
        story = ledger.create_story(make_story())
        saves = len(backend.saves)

        with pytest.raises(DuplicateStoryError):
            ledger.create_story(story)

        assert len(backend.saves) == saves

    def test_a_save_receives_every_story_not_just_the_change(self) -> None:
        backend = CountingBackend()
        ledger = StoryLedger(backend)
        first = ledger.create_story(make_story())
        second = ledger.create_story(make_story())

        assert [set(snapshot) for snapshot in backend.saves] == [
            {first.event_id},
            {first.event_id, second.event_id},
        ]


class TestAtomicBatchesReachTheBackendOnceOrNotAtAll:
    def test_a_batch_is_one_save_holding_the_whole_batch(self) -> None:
        backend = CountingBackend()
        ledger = StoryLedger(backend)

        with ledger.atomic():
            first = ledger.create_story(make_story())
            second = ledger.create_story(make_story())
            ledger.update_state(first.event_id, status=StoryStatus.MONITORING)

        assert len(backend.saves) == 1
        assert set(backend.saves[0]) == {first.event_id, second.event_id}
        assert backend.saves[0][first.event_id].current_status is StoryStatus.MONITORING

    def test_a_batch_that_changes_nothing_saves_nothing(self) -> None:
        backend = CountingBackend()

        with StoryLedger(backend).atomic():
            pass

        assert backend.saves == []

    def test_a_failing_batch_leaves_neither_the_backend_nor_the_ledger_changed(self) -> None:
        backend = CountingBackend()
        ledger = StoryLedger(backend)
        kept = ledger.create_story(make_story())
        saves = len(backend.saves)

        with pytest.raises(RuntimeError, match="boom"), ledger.atomic():
            ledger.create_story(make_story())
            raise RuntimeError("boom")

        assert len(backend.saves) == saves
        assert [s.event_id for s in ledger.list_stories()] == [kept.event_id]
        assert list(StoryLedger(backend).list_stories()) == [kept]

    def test_a_failing_save_restores_the_ledgers_view(self) -> None:
        backend = FailingBackend()
        ledger = StoryLedger(backend)

        with pytest.raises(OSError, match="No space left"), ledger.atomic():
            ledger.create_story(make_story())

        assert len(ledger) == 0
        assert backend.inner.load() == {}

    def test_a_nested_block_belongs_to_the_outer_one(self) -> None:
        backend = CountingBackend()
        ledger = StoryLedger(backend)

        with ledger.atomic():
            with ledger.atomic():
                ledger.create_story(make_story())
            assert backend.saves == []

        assert len(backend.saves) == 1


@pytest.fixture(params=["jsonl", "memory"])
def ledger(request: pytest.FixtureRequest, tmp_path: Path) -> StoryLedger:
    """An empty ledger over each backend: the same rules must hold over both."""
    if request.param == "jsonl":
        return StoryLedger(default_ledger_path(tmp_path))
    return StoryLedger(MemoryLedgerBackend())


class TestOneRuleBookOverEveryBackend:
    """A representative slice of the ledger's own rules, once per backend. The full
    suites (``test_ledger_write`` and friends) still run over the JSONL file."""

    def test_an_unknown_event_date_is_filled_once_and_never_overwritten(
        self, ledger: StoryLedger
    ) -> None:
        story = ledger.create_story(make_story(event_date=None))

        ledger.update_state(story.event_id, event_date=date(2026, 2, 1))
        ledger.update_state(story.event_id, event_date=date(2026, 3, 1))

        assert ledger.get(story.event_id).event_date == date(2026, 2, 1)

    def test_a_source_already_on_record_keeps_its_stored_copy(self, ledger: StoryLedger) -> None:
        story = ledger.create_story(make_story())
        original = story.sources[0]

        later = make_source(url=str(original.url) + "/", retrieved_at=FIXED_NOW + timedelta(days=9))
        ledger.add_sources(story.event_id, [later, make_source(url="https://example.com/other")])

        sources = ledger.get(story.event_id).sources
        assert sources[0] == original
        assert len(sources) == 2

    def test_history_only_grows(self, ledger: StoryLedger) -> None:
        story = ledger.create_story(make_story())
        first = make_milestone(recorded_at=FIXED_NOW + timedelta(hours=1))
        second = make_milestone(recorded_at=FIXED_NOW + timedelta(hours=2))

        ledger.append_milestone(story.event_id, first)
        ledger.append_milestone(story.event_id, second)
        ledger.update_state(story.event_id, summary="Revised.")

        kept = ledger.get(story.event_id)
        assert kept.milestones == (first, second)
        assert kept.last_material_update >= second.recorded_at

    def test_a_refused_status_change_leaves_the_story_exactly_as_it_was(
        self, ledger: StoryLedger
    ) -> None:
        story = ledger.create_story(make_story(current_status=StoryStatus.ACTIVE))

        with pytest.raises(InvalidStatusTransitionError):
            ledger.update_state(story.event_id, status=StoryStatus.ACTIVE)

        assert ledger.get(story.event_id) == story

    def test_a_write_that_would_break_an_invariant_is_refused_and_not_stored(
        self, ledger: StoryLedger
    ) -> None:
        story = ledger.create_story(make_story())

        with pytest.raises(InvalidStoryError):
            ledger.update_state(story.event_id, recorded_at=FIXED_NOW - timedelta(days=1))

        assert ledger.get(story.event_id) == story
        assert list(ledger.list_stories()) == [story]

    def test_a_failed_batch_leaves_nothing_of_itself(self, ledger: StoryLedger) -> None:
        kept = ledger.create_story(make_story())

        with pytest.raises(DuplicateStoryError), ledger.atomic():
            ledger.update_state(kept.event_id, summary="Changed inside the batch.")
            ledger.create_story(make_story())
            ledger.create_story(kept)

        assert ledger.list_stories() == (kept,)
