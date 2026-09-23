"""Reading the ledger: empty files, retrieval, persistence, corruption."""

import json
from pathlib import Path

import pytest

from daily_digest.ledger import (
    STORY_LEDGER_FILENAME,
    LedgerCorruptionError,
    StoryLedger,
    StoryNotFoundError,
    default_ledger_path,
)
from tests.factories import make_story


class TestEmptyLedger:
    def test_missing_file_is_a_valid_empty_ledger(self, tmp_path: Path) -> None:
        ledger = StoryLedger(tmp_path / "absent.jsonl")

        assert ledger.list_stories() == ()
        assert len(ledger) == 0

    def test_missing_file_is_not_created_by_reading(self, tmp_path: Path) -> None:
        path = tmp_path / "absent.jsonl"
        StoryLedger(path)

        assert not path.exists()

    def test_zero_byte_file_is_empty(self, tmp_path: Path) -> None:
        path = tmp_path / STORY_LEDGER_FILENAME
        path.touch()

        assert StoryLedger(path).list_stories() == ()

    def test_blank_lines_ignored(self, tmp_path: Path) -> None:
        story = make_story()
        path = tmp_path / STORY_LEDGER_FILENAME
        path.write_text(f"\n{story.model_dump_json()}\n\n\n", encoding="utf-8")

        assert len(StoryLedger(path)) == 1

    def test_searching_an_empty_ledger_returns_nothing(self, tmp_ledger: StoryLedger) -> None:
        assert tmp_ledger.search(entity="Anyone") == ()


class TestRetrieval:
    def test_get_returns_the_story(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())

        assert tmp_ledger.get(story.event_id) == story

    def test_get_raises_for_unknown_id(self, tmp_ledger: StoryLedger) -> None:
        with pytest.raises(StoryNotFoundError, match="evt_"):
            tmp_ledger.get(make_story().event_id)

    def test_get_or_none_returns_none_for_unknown_id(self, tmp_ledger: StoryLedger) -> None:
        assert tmp_ledger.get_or_none(make_story().event_id) is None

    def test_list_is_ordered_by_canonical_id(self, tmp_ledger: StoryLedger) -> None:
        # Canonical ids are UUIDv7, so id order is creation order.
        created = [tmp_ledger.create_story(make_story()) for _ in range(5)]

        assert [s.event_id for s in tmp_ledger.list_stories()] == [s.event_id for s in created]


class TestPersistence:
    def test_state_survives_a_new_ledger_instance(self, tmp_path: Path) -> None:
        path = tmp_path / STORY_LEDGER_FILENAME
        story = StoryLedger(path).create_story(make_story(canonical_title="Survives a reopen"))

        reopened = StoryLedger(path)

        assert reopened.get(story.event_id).canonical_title == "Survives a reopen"
        assert reopened.get(story.event_id) == story

    def test_history_survives_a_reopen(self, tmp_path: Path) -> None:
        from tests.factories import make_digest_appearance, make_milestone

        path = tmp_path / STORY_LEDGER_FILENAME
        ledger = StoryLedger(path)
        story = ledger.create_story(make_story())
        ledger.append_milestone(story.event_id, make_milestone(description="First"))
        ledger.record_digest_appearance(story.event_id, make_digest_appearance())

        recovered = StoryLedger(path).get(story.event_id)

        assert [m.description for m in recovered.milestones] == ["First"]
        assert len(recovered.digest_appearances) == 1

    def test_file_is_one_json_object_per_line(self, tmp_path: Path) -> None:
        path = tmp_path / STORY_LEDGER_FILENAME
        ledger = StoryLedger(path)
        for _ in range(3):
            ledger.create_story(make_story())

        lines = path.read_text(encoding="utf-8").splitlines()

        assert len(lines) == 3
        assert all(isinstance(json.loads(line), dict) for line in lines)

    def test_written_file_is_deterministic(self, tmp_path: Path) -> None:
        # Same stories in, byte-identical file out - which is what keeps git
        # diffs on version-controlled state minimal.
        stories = [make_story() for _ in range(4)]

        first = tmp_path / "a.jsonl"
        second = tmp_path / "b.jsonl"
        ledger_a = StoryLedger(first)
        for story in stories:
            ledger_a.create_story(story)
        ledger_b = StoryLedger(second)
        for story in reversed(stories):
            ledger_b.create_story(story)

        assert first.read_bytes() == second.read_bytes()

    def test_atomic_write_leaves_no_temporary_file(self, tmp_path: Path) -> None:
        path = tmp_path / STORY_LEDGER_FILENAME
        StoryLedger(path).create_story(make_story())

        assert list(tmp_path.iterdir()) == [path]

    def test_parent_directory_is_created(self, tmp_path: Path) -> None:
        path = tmp_path / "nested" / "deeper" / STORY_LEDGER_FILENAME
        StoryLedger(path).create_story(make_story())

        assert path.exists()


class TestCorruption:
    def _write(self, tmp_path: Path, content: str) -> Path:
        path = tmp_path / STORY_LEDGER_FILENAME
        path.write_text(content, encoding="utf-8")
        return path

    def test_invalid_json_reports_the_line_number(self, tmp_path: Path) -> None:
        path = self._write(tmp_path, f"{make_story().model_dump_json()}\n{{not json\n")

        with pytest.raises(LedgerCorruptionError, match="line 2: not valid JSON"):
            StoryLedger(path)

    def test_non_object_line_rejected(self, tmp_path: Path) -> None:
        path = self._write(tmp_path, '["a", "list"]\n')

        with pytest.raises(LedgerCorruptionError, match="line 1: expected a JSON object"):
            StoryLedger(path)

    def test_schema_violation_reports_the_field(self, tmp_path: Path) -> None:
        payload = json.loads(make_story().model_dump_json())
        del payload["current_summary"]
        path = self._write(tmp_path, json.dumps(payload) + "\n")

        with pytest.raises(LedgerCorruptionError, match="current_summary"):
            StoryLedger(path)

    def test_unknown_field_rejected(self, tmp_path: Path) -> None:
        payload = json.loads(make_story().model_dump_json())
        payload["invented_field"] = True
        path = self._write(tmp_path, json.dumps(payload) + "\n")

        with pytest.raises(LedgerCorruptionError, match="invented_field"):
            StoryLedger(path)

    def test_duplicate_event_id_in_file_rejected(self, tmp_path: Path) -> None:
        line = make_story().model_dump_json()
        path = self._write(tmp_path, f"{line}\n{line}\n")

        with pytest.raises(LedgerCorruptionError, match="line 2: duplicate event_id"):
            StoryLedger(path)

    def test_bad_lines_are_never_silently_skipped(self, tmp_path: Path) -> None:
        # Dropping a record would lose tracked history unnoticed.
        good = make_story()
        path = self._write(tmp_path, f"{good.model_dump_json()}\nnot json\n")

        with pytest.raises(LedgerCorruptionError):
            StoryLedger(path)


class TestCanonicalLedger:
    def test_committed_ledger_loads_cleanly(self, canonical_ledger_path: Path) -> None:
        # Read-only: the canonical ledger is version-controlled state.
        assert canonical_ledger_path.exists()
        StoryLedger(canonical_ledger_path)

    def test_default_path_helper(self, tmp_path: Path) -> None:
        assert default_ledger_path(tmp_path) == tmp_path / "story_ledger.jsonl"


class TestIoFailures:
    def test_unreadable_ledger_reports_corruption(self, tmp_path: Path) -> None:
        # A directory where the ledger file should be.
        path = tmp_path / STORY_LEDGER_FILENAME
        path.mkdir()

        with pytest.raises(LedgerCorruptionError, match="could not read ledger"):
            StoryLedger(path)

    def test_failed_write_cleans_up_its_temporary_file(self, tmp_path: Path) -> None:
        # Open the ledger while the path is absent, then make the destination
        # un-replaceable so os.replace fails after the temp file is written.
        path = tmp_path / "sub" / STORY_LEDGER_FILENAME
        ledger = StoryLedger(path)
        path.parent.mkdir(parents=True)
        path.mkdir()

        with pytest.raises(OSError, match="directory"):
            ledger.create_story(make_story())

        assert not path.with_name(path.name + ".tmp").exists()
