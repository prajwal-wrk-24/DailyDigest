"""Where a Story Ledger's stories are loaded from and saved to.

``StoryLedger`` owns every rule about stories: validation, creation, history,
source deduplication, fill-only dates and atomic batches. It owns none of the
storage. A backend does exactly two things - load every story, and save every
story - so the same rules run over a JSONL file today and over any other store
later (ADR-0031) without a rule moving.

Two backends exist:

* :class:`JsonlLedgerBackend` is ADR-0005's file: one line per story, sorted by
  ``event_id``, written by temp file, ``fsync`` and ``os.replace``.
* :class:`MemoryLedgerBackend` keeps stories in the process. It is the working
  copy a run can mutate freely, and the backend tests use.

A backend sees whole snapshots, never single operations: ``save`` receives the
complete set of stories after a write (or once, after an atomic block).
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from daily_digest.ledger.errors import LedgerCorruptionError
from daily_digest.models.story import StoryEvent


class LedgerBackend(Protocol):
    """Loads and saves a complete set of stories, keyed by ``event_id``."""

    def load(self) -> dict[str, StoryEvent]:
        """Every stored story. An absent store is a valid empty ledger.

        Raises:
            LedgerCorruptionError: the store exists but cannot be read as valid
                stories. A bad record is never skipped.
        """
        ...

    def save(self, stories: Mapping[str, StoryEvent]) -> None:
        """Make exactly these stories the stored ones, all or nothing."""
        ...


class JsonlLedgerBackend:
    """The JSONL file of ADR-0005.

    File format: one JSON object per line, one line per story, holding that
    story's current state with its history embedded. Lines are written sorted by
    ``event_id``; since UUIDv7 sorts by creation time, a given set of stories
    has exactly one byte-for-byte representation, which keeps Git diffs to the
    records that changed.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, StoryEvent]:
        """Parse the whole file, failing loudly on the first bad record."""
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise LedgerCorruptionError(f"could not read ledger {self.path}: {exc}") from exc

        stories: dict[str, StoryEvent] = {}
        for number, line in enumerate(raw.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise LedgerCorruptionError(
                    f"{self.path} line {number}: not valid JSON: {exc}"
                ) from exc
            if not isinstance(payload, dict):
                raise LedgerCorruptionError(
                    f"{self.path} line {number}: expected a JSON object, "
                    f"got {type(payload).__name__}"
                )
            try:
                story = StoryEvent.model_validate(payload)
            except ValidationError as exc:
                problems = "; ".join(
                    f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
                    for error in exc.errors()
                )
                raise LedgerCorruptionError(
                    f"{self.path} line {number}: not a valid StoryEvent: {problems}"
                ) from exc
            if story.event_id in stories:
                raise LedgerCorruptionError(
                    f"{self.path} line {number}: duplicate event_id {story.event_id}"
                )
            stories[story.event_id] = story
        return stories

    def save(self, stories: Mapping[str, StoryEvent]) -> None:
        """Rewrite the whole ledger atomically.

        A partial write to canonical, version-controlled state would be
        committed as corruption, and rewriting in place leaves a real window
        where the file is truncated. Writing a sibling temp file and calling
        ``os.replace`` makes the swap atomic on POSIX, so a reader - or an
        interrupted run - sees either the complete old file or the complete new
        one, never a torn one.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_name(self.path.name + ".tmp")

        payload = "".join(story.model_dump_json() + "\n" for _, story in sorted(stories.items()))
        try:
            with temp_path.open("w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
        except OSError:
            temp_path.unlink(missing_ok=True)
            raise


class MemoryLedgerBackend:
    """Stories held in the process: nothing persists beyond this object.

    Stories are immutable, so holding the same instances is safe; the mapping
    itself is copied on the way in and out so a caller's dict is never aliased.
    """

    def __init__(self, stories: Mapping[str, StoryEvent] | None = None) -> None:
        self._stories: dict[str, StoryEvent] = dict(stories or {})

    def load(self) -> dict[str, StoryEvent]:
        return dict(self._stories)

    def save(self, stories: Mapping[str, StoryEvent]) -> None:
        self._stories = dict(stories)
