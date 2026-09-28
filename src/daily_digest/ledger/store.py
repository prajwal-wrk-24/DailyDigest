"""JSONL-backed Story Ledger: the system's persistent memory.

File format: one JSON object per line, one line per story, holding that
story's current state with its history embedded. Not an append-only event log
- ``StoryEvent`` already carries milestone, source and digest history, so a
replay log would store the same facts twice, and because the ledger is
version-controlled, Git supplies the file-level history. See ADR-0005.

Lines are written sorted by ``event_id``. Since UUIDv7 sorts by creation time,
a given set of stories has exactly one byte-for-byte representation, which
makes the file deterministic and keeps Git diffs to the records that actually
changed.

Single-process use is assumed. There is no file locking in this milestone.
"""

import json
import os
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from daily_digest.config.schema import EventTypesConfig
from daily_digest.ledger.errors import (
    DuplicateStoryError,
    InvalidStatusTransitionError,
    InvalidStoryError,
    LedgerCorruptionError,
    StoryNotFoundError,
    UnknownEventTypeError,
)
from daily_digest.logging_setup import get_logger
from daily_digest.models.common import DPWorldRelevance
from daily_digest.models.enums import BusinessLine, IntelligenceDomain, StoryStatus
from daily_digest.models.events import Source
from daily_digest.models.story import DigestAppearance, StoryEvent, StoryMilestone

logger = get_logger(__name__)

STORY_LEDGER_FILENAME: Final = "story_ledger.jsonl"

ALLOWED_STATUS_TRANSITIONS: Final[dict[StoryStatus, frozenset[StoryStatus]]] = {
    StoryStatus.ACTIVE: frozenset({StoryStatus.MONITORING, StoryStatus.CLOSED}),
    StoryStatus.MONITORING: frozenset({StoryStatus.ACTIVE, StoryStatus.CLOSED}),
    # A concluded development can revive when new evidence arrives.
    StoryStatus.CLOSED: frozenset({StoryStatus.ACTIVE, StoryStatus.MONITORING}),
}
"""Permitted story status changes.

Self-transitions are absent deliberately: re-asserting the current status is a
no-op that usually signals a logic error in the caller.
"""


def default_ledger_path(state_dir: Path | str) -> Path:
    """The canonical ledger location inside a state directory."""
    return Path(state_dir) / STORY_LEDGER_FILENAME


def _now() -> datetime:
    return datetime.now(UTC)


class StoryLedger:
    """Create, query and extend tracked developments.

    All mutation goes through the explicit operations below; there is no public
    way to write the file directly. Every write returns the resulting
    ``StoryEvent``, and no operation truncates history.
    """

    def __init__(self, path: Path | str, *, event_types: EventTypesConfig | None = None) -> None:
        """Open the ledger at ``path``, loading it if the file exists.

        Args:
            path: The JSONL file. A missing or empty file is a valid empty ledger.
            event_types: When given, ``create_story`` rejects an event type
                outside the configured taxonomy. Optional so the ledger is
                usable without loading configuration.

        Raises:
            LedgerCorruptionError: the file exists but is not valid, schema
                conforming JSONL.
        """
        self.path = Path(path)
        self._event_types = event_types
        self._stories: dict[str, StoryEvent] = self._read()
        self._deferred = False
        self._dirty = False

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _read(self) -> dict[str, StoryEvent]:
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

    def _write(self) -> None:
        """Rewrite the whole ledger atomically.

        A partial write to canonical, version-controlled state would be
        committed as corruption, and rewriting in place leaves a real window
        where the file is truncated. Writing a sibling temp file and calling
        ``os.replace`` makes the swap atomic on POSIX, so a reader - or an
        interrupted run - sees either the complete old file or the complete new
        one, never a torn one.

        Inside :meth:`atomic` the write is deferred to the end of the block.
        """
        if self._deferred:
            self._dirty = True
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_name(self.path.name + ".tmp")

        payload = "".join(
            story.model_dump_json() + "\n" for _, story in sorted(self._stories.items())
        )
        try:
            with temp_path.open("w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
        except OSError:
            temp_path.unlink(missing_ok=True)
            raise

    @contextmanager
    def atomic(self) -> Iterator["StoryLedger"]:
        """Make every operation inside the block one write: all of it or none.

        Each operation still validates and updates the ledger as it runs, but
        nothing reaches the file until the block ends, when the whole ledger is
        written once, atomically (:meth:`_write`) - or not at all when nothing
        changed. If anything raises - an
        operation inside the block, or that final write - the ledger's stories
        are restored to what they were and the file is untouched, so neither
        the file nor this object ever holds part of a batch. A block inside a
        block belongs to the outer one.
        """
        if self._deferred:
            yield self
            return
        snapshot = dict(self._stories)
        self._deferred, self._dirty = True, False
        try:
            yield self
            self._deferred = False
            if self._dirty:
                self._write()
        except BaseException:
            self._stories = snapshot
            raise
        finally:
            self._deferred = self._dirty = False

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._stories)

    def get(self, event_id: str) -> StoryEvent:
        """Return the story with this canonical id.

        Raises:
            StoryNotFoundError: no such story.
        """
        story = self._stories.get(event_id)
        if story is None:
            raise StoryNotFoundError(f"no story with event_id {event_id}")
        return story

    def get_or_none(self, event_id: str) -> StoryEvent | None:
        """Return the story with this canonical id, or ``None``."""
        return self._stories.get(event_id)

    def list_stories(self) -> tuple[StoryEvent, ...]:
        """Every story, in canonical id order (which is creation order)."""
        return tuple(story for _, story in sorted(self._stories.items()))

    def search(
        self,
        *,
        entity: str | None = None,
        event_type: str | None = None,
        domain: IntelligenceDomain | None = None,
        business_line: BusinessLine | None = None,
        geography: str | None = None,
        corridor: str | None = None,
        status: StoryStatus | None = None,
        event_date_from: date | None = None,
        event_date_to: date | None = None,
        first_seen_from: datetime | None = None,
        first_seen_to: datetime | None = None,
    ) -> tuple[StoryEvent, ...]:
        """Return stories matching every filter supplied.

        Filters combine with AND, so the "this entity, this event type, in this
        window" query that candidate matching needs is a single call. Text
        filters are case-insensitive exact matches against list membership -
        deliberately literal. Semantic matching is a later milestone's problem.

        Date bounds are inclusive.
        """
        results = [
            story
            for story in self.list_stories()
            if self._matches(
                story,
                entity=entity,
                event_type=event_type,
                domain=domain,
                business_line=business_line,
                geography=geography,
                corridor=corridor,
                status=status,
                event_date_from=event_date_from,
                event_date_to=event_date_to,
                first_seen_from=first_seen_from,
                first_seen_to=first_seen_to,
            )
        ]
        return tuple(results)

    @staticmethod
    def _matches(
        story: StoryEvent,
        *,
        entity: str | None,
        event_type: str | None,
        domain: IntelligenceDomain | None,
        business_line: BusinessLine | None,
        geography: str | None,
        corridor: str | None,
        status: StoryStatus | None,
        event_date_from: date | None,
        event_date_to: date | None,
        first_seen_from: datetime | None,
        first_seen_to: datetime | None,
    ) -> bool:
        def contains(values: Sequence[str], wanted: str) -> bool:
            folded = wanted.casefold()
            return any(value.casefold() == folded for value in values)

        if entity is not None and not contains(story.entities, entity):
            return False
        if geography is not None and not contains(story.geographies, geography):
            return False
        if corridor is not None and not contains(story.corridors, corridor):
            return False
        if event_type is not None and story.event_type != event_type:
            return False
        if domain is not None and domain not in story.intelligence_domains:
            return False
        if business_line is not None and business_line not in story.business_lines:
            return False
        if status is not None and story.current_status is not status:
            return False
        if event_date_from is not None or event_date_to is not None:
            # A story whose occurrence date is unknown cannot satisfy a
            # date-bounded query. Treating it as a match would silently widen
            # every window; treating the absence as an error would make the
            # filter unusable once undated stories exist (ADR-0012).
            if story.event_date is None:
                return False
            if event_date_from is not None and story.event_date < event_date_from:
                return False
            if event_date_to is not None and story.event_date > event_date_to:
                return False
        if first_seen_from is not None and story.first_seen < first_seen_from:
            return False
        if first_seen_to is not None and story.first_seen > first_seen_to:  # noqa: SIM103
            return False
        return True

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def create_story(self, story: StoryEvent) -> StoryEvent:
        """Add a new story.

        Raises:
            DuplicateStoryError: a story with this id already exists.
            UnknownEventTypeError: the event type is outside the configured
                taxonomy, when the ledger was given one.
        """
        if story.event_id in self._stories:
            raise DuplicateStoryError(f"story {story.event_id} already exists")
        if self._event_types is not None and not self._event_types.is_known(story.event_type):
            raise UnknownEventTypeError(
                f"event type {story.event_type!r} is not in the configured taxonomy"
            )
        self._stories[story.event_id] = story
        self._write()
        logger.info(
            "story created",
            extra={"event_id": story.event_id, "event_type": story.event_type},
        )
        return story

    def append_milestone(self, event_id: str, milestone: StoryMilestone) -> StoryEvent:
        """Add a milestone to a story's history, preserving existing ones."""
        story = self.get(event_id)
        updated = story.model_copy(
            update={
                "milestones": (*story.milestones, milestone),
                "last_material_update": max(story.last_material_update, milestone.recorded_at),
            }
        )
        return self._replace(updated)

    def update_state(
        self,
        event_id: str,
        *,
        summary: str | None = None,
        status: StoryStatus | None = None,
        dpworld_relevance: DPWorldRelevance | None = None,
        event_date: date | None = None,
        material: bool = True,
        recorded_at: datetime | None = None,
    ) -> StoryEvent:
        """Update a story's current state.

        Only the scalar current-state fields change; milestones, source history
        and digest history are untouched.

        ``status`` is optional and independent of any verification decision: an
        UPDATE decision revises a story's summary without necessarily moving it
        between ACTIVE, MONITORING and CLOSED. Supply ``status`` only when the
        lifecycle state genuinely changes.

        Args:
            event_date: fill in a previously unknown occurrence date. **Only**
                fills: a story that already has a date keeps it, because later
                coverage is not automatically better evidence than what first
                established the date, and a canonical date that silently moves
                is worse than one that is missing. The guard lives here rather
                than in the caller so no caller can lose a known date
                (ADR-0012).
            material: whether this constitutes a material change, advancing
                ``last_material_update``.
            recorded_at: when the change was learned of. Defaults to now.
                Supply it explicitly when replaying historical cases, so a
                rerun does not stamp old developments with today's date -
                ``append_milestone`` takes its timestamp from the milestone for
                the same reason.

        Raises:
            StoryNotFoundError: no such story.
            InvalidStatusTransitionError: the status change is not permitted.
        """
        story = self.get(event_id)
        changes: dict[str, object] = {}

        if event_date is not None and story.event_date is None:
            changes["event_date"] = event_date

        if status is not None:
            allowed = ALLOWED_STATUS_TRANSITIONS[story.current_status]
            if status not in allowed:
                permitted = ", ".join(sorted(allowed)) or "nothing"
                raise InvalidStatusTransitionError(
                    f"cannot move story {event_id} from {story.current_status} to {status}; "
                    f"permitted: {permitted}"
                )
            changes["current_status"] = status

        if summary is not None:
            changes["current_summary"] = summary
        if dpworld_relevance is not None:
            changes["dpworld_relevance"] = dpworld_relevance
        if material:
            changes["last_material_update"] = recorded_at or _now()

        return self._replace(story.model_copy(update=changes))

    def add_sources(self, event_id: str, sources: Iterable[Source]) -> StoryEvent:
        """Append sources not already on record.

        Deduplicated on normalised URL, keeping the copy already stored, so
        re-ingesting a source cannot overwrite its original ``retrieved_at``.
        """
        story = self.get(event_id)
        known = {source.dedupe_key for source in story.sources}

        additions: list[Source] = []
        for source in sources:
            key = source.dedupe_key
            if key in known:
                continue
            known.add(key)
            additions.append(source)

        if not additions:
            return story
        return self._replace(story.model_copy(update={"sources": (*story.sources, *additions)}))

    def record_digest_appearance(self, event_id: str, appearance: DigestAppearance) -> StoryEvent:
        """Record that a story was published in a digest. Idempotent per digest."""
        story = self.get(event_id)
        if any(existing.digest_id == appearance.digest_id for existing in story.digest_appearances):
            return story
        return self._replace(
            story.model_copy(update={"digest_appearances": (*story.digest_appearances, appearance)})
        )

    def _replace(self, story: StoryEvent) -> StoryEvent:
        """Validate a modified story, then persist it.

        Every write above builds its result with ``model_copy``, which does
        *not* re-run validators. Without this check a caller could persist a
        record that violates a model invariant - for instance an explicit
        ``recorded_at`` older than ``first_seen`` - and the ledger would write
        a file it then refuses to load. Re-validating turns that into an
        immediate, local failure rather than corruption of canonical state.

        Raises:
            InvalidStoryError: the modified story is not valid.
        """
        try:
            validated = StoryEvent.model_validate(story.model_dump())
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
                for error in exc.errors()
            )
            raise InvalidStoryError(
                f"refusing to persist an invalid story {story.event_id}: {problems}"
            ) from exc

        self._stories[validated.event_id] = validated
        self._write()
        return validated
