"""Stories as PostgreSQL rows, and the net change between two ledgers (ADR-0031).

Pure: no connection and no SQL text. A run works on a snapshot of the stories held in
memory and mutates it freely; nothing reaches PostgreSQL until the one completion
transaction. :func:`net_changes` turns "the stories we loaded" and "the stories the run
intends" into exactly the rows that transaction must write, and refuses anything the
ledger never does: removing a story, or rewriting history.

A story is three tables. Its milestones and sources are append-only and ordered, so a
row's ``seq`` is its index in the story's tuple, and "new" means "beyond what is stored".
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg.types.json import Jsonb

from daily_digest.models.story import StoryEvent


class StoryHistoryError(ValueError):
    """The stories a run intends to leave are not a valid continuation of the stored ones."""


@dataclass(frozen=True)
class StoryChange:
    """One story that must be written: created whole, or extended."""

    story: StoryEvent
    created: bool
    milestones_stored: int
    """How many of ``story.milestones`` are already stored (0 for a new story)."""

    sources_stored: int
    """How many of ``story.sources`` are already stored (0 for a new story)."""


def net_changes(
    committed: Mapping[str, StoryEvent], working: Mapping[str, StoryEvent]
) -> tuple[StoryChange, ...]:
    """What writing ``working`` over ``committed`` changes, in ``event_id`` order.

    Raises:
        StoryHistoryError: a stored story is missing from ``working``, an identity
            (``first_seen``, release identity) changed, stored history was rewritten
            rather than extended, two stories are one indicator release, or two
            sources of one story share a ``dedupe_key`` (the database refuses all of
            these; none is dropped silently).
    """
    removed = sorted(set(committed) - set(working))
    if removed:
        raise StoryHistoryError(f"a run cannot remove a story: {', '.join(removed)}")
    _one_story_per_release(working)
    changes: list[StoryChange] = []
    for event_id in sorted(working):
        story, stored = working[event_id], committed.get(event_id)
        _one_source_per_key(story)
        if stored is None:
            changes.append(StoryChange(story, True, 0, 0))
        elif story != stored:
            _extends(stored, story)
            changes.append(StoryChange(story, False, len(stored.milestones), len(stored.sources)))
    return tuple(changes)


def _one_story_per_release(stories: Mapping[str, StoryEvent]) -> None:
    """One indicator and reference period is one story (ADR-0024); the database enforces it
    with a unique index, so a run that would break it is refused here with the reason."""
    seen: dict[str, str] = {}
    for story in stories.values():
        identity = story.release_identity
        if identity is None:
            continue
        if identity.key in seen:
            raise StoryHistoryError(
                f"stories {seen[identity.key]} and {story.event_id} are both the release "
                f"{identity.key}: one indicator release is one story (ADR-0024)"
            )
        seen[identity.key] = story.event_id


def _one_source_per_key(story: StoryEvent) -> None:
    keys = [source.dedupe_key for source in story.sources]
    if len(set(keys)) != len(keys):
        raise StoryHistoryError(f"story {story.event_id} has two sources with one dedupe key")


def _extends(stored: StoryEvent, story: StoryEvent) -> None:
    if story.first_seen != stored.first_seen:
        raise StoryHistoryError(f"story {story.event_id} changed when it was first seen")
    if story.release_identity != stored.release_identity:
        raise StoryHistoryError(f"story {story.event_id} changed its release identity")
    if story.milestones[: len(stored.milestones)] != stored.milestones:
        raise StoryHistoryError(f"story {story.event_id}: stored milestones were rewritten")
    if story.sources[: len(stored.sources)] != stored.sources:
        raise StoryHistoryError(f"story {story.event_id}: stored sources were rewritten")


# ---------------------------------------------------------------------------
# Objects -> rows
# ---------------------------------------------------------------------------


def story_params(story: StoryEvent, *, created_run_id: str, last_run_id: str) -> dict[str, Any]:
    """The ``stories`` row for ``story`` (named parameters)."""
    identity = story.release_identity
    return {
        "event_id": story.event_id,
        "canonical_title": story.canonical_title,
        "event_date": story.event_date,
        "first_seen": story.first_seen,
        "last_material_update": story.last_material_update,
        "current_status": str(story.current_status),
        "event_type": story.event_type,
        "current_summary": story.current_summary,
        "entities": list(story.entities),
        "geographies": list(story.geographies),
        "business_lines": [str(line) for line in story.business_lines],
        "intelligence_domains": [str(domain) for domain in story.intelligence_domains],
        "corridors": list(story.corridors),
        "dpworld_relevance": (
            Jsonb(story.dpworld_relevance.model_dump(mode="json"))
            if story.dpworld_relevance is not None
            else None
        ),
        "release_indicator_id": identity.indicator_id if identity is not None else None,
        "release_reference_period": identity.reference_period if identity is not None else None,
        "digest_appearances": Jsonb([a.model_dump(mode="json") for a in story.digest_appearances]),
        "created_run_id": created_run_id,
        "last_run_id": last_run_id,
    }


def milestone_params(story: StoryEvent, *, start: int) -> list[dict[str, Any]]:
    """The ``story_milestones`` rows for ``story.milestones[start:]``."""
    return [
        {
            "milestone_id": milestone.milestone_id,
            "event_id": story.event_id,
            "seq": seq,
            "occurred_on": milestone.occurred_on,
            "recorded_at": milestone.recorded_at,
            "description": milestone.description,
            "decision": str(milestone.decision),
            "source_urls": list(milestone.source_urls),
            "release": (
                Jsonb(milestone.release.model_dump(mode="json"))
                if milestone.release is not None
                else None
            ),
        }
        for seq, milestone in enumerate(story.milestones[start:], start=start)
    ]


def source_params(story: StoryEvent, *, start: int) -> list[dict[str, Any]]:
    """The ``story_sources`` rows for ``story.sources[start:]``."""
    return [
        {
            "event_id": story.event_id,
            "seq": seq,
            "url": str(source.url),
            "dedupe_key": source.dedupe_key,
            "title": source.title,
            "publisher": source.publisher,
            "publication_date": source.publication_date,
            "tier": str(source.tier),
            "source_type": str(source.source_type),
            "retrieved_at": source.retrieved_at,
        }
        for seq, source in enumerate(story.sources[start:], start=start)
    ]


# ---------------------------------------------------------------------------
# Rows -> objects
# ---------------------------------------------------------------------------


def story_from_rows(
    row: Mapping[str, Any],
    milestones: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]],
) -> StoryEvent:
    """The story a ``stories`` row, its milestone rows and its source rows describe.

    ``milestones`` and ``sources`` must already be in ``seq`` order.
    """
    indicator = row["release_indicator_id"]
    return StoryEvent.model_validate(
        {
            "event_id": row["event_id"],
            "canonical_title": row["canonical_title"],
            "event_date": row["event_date"],
            "first_seen": row["first_seen"],
            "last_material_update": row["last_material_update"],
            "current_status": row["current_status"],
            "entities": row["entities"],
            "geographies": row["geographies"],
            "business_lines": row["business_lines"],
            "intelligence_domains": row["intelligence_domains"],
            "event_type": row["event_type"],
            "corridors": row["corridors"],
            "current_summary": row["current_summary"],
            "dpworld_relevance": row["dpworld_relevance"],
            "milestones": [
                {
                    "milestone_id": m["milestone_id"],
                    "occurred_on": m["occurred_on"],
                    "recorded_at": m["recorded_at"],
                    "description": m["description"],
                    "decision": m["decision"],
                    "source_urls": m["source_urls"],
                    "release": m["release"],
                }
                for m in milestones
            ],
            "sources": [
                {
                    "url": s["url"],
                    "title": s["title"],
                    "publisher": s["publisher"],
                    "publication_date": s["publication_date"],
                    "tier": s["tier"],
                    "source_type": s["source_type"],
                    "retrieved_at": s["retrieved_at"],
                }
                for s in sources
            ],
            "digest_appearances": row["digest_appearances"],
            "release_identity": (
                {
                    "indicator_id": indicator,
                    "reference_period": row["release_reference_period"],
                }
                if indicator is not None
                else None
            ),
        }
    )
