"""Choose the few prior stories a candidate is worth compared against.

Pure Python over structured fields: entity, event type, corridor, geography,
date proximity, a simple normalised title overlap and, for an indicator
release, its indicator and reference period. No embeddings, no vector
store, no model - a model deciding which stories to compare against would be
the same unbounded search the brief rules out, and would make the choice
uninspectable (brief section 12).

This module answers only *what should the verifier look at*. It never decides
NEW, UPDATE or DUPLICATE: a story appearing here is a question, not an answer,
which is why one shared entity is enough to be compared and never enough to be
matched.

Takes stories rather than a ledger, so the selection logic is testable without
any persistence at all.
"""

from collections.abc import Callable, Iterable, Sequence
from datetime import date
from typing import Final

from daily_digest.config.schema import (
    CompetitorsConfig,
    CorridorsConfig,
    EconomicZonesConfig,
    EntityAliasesConfig,
)
from daily_digest.models.events import CandidateEvent
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import HistoricalMatch, MatchReason

DEFAULT_LIMIT: Final = 5
DEFAULT_PROXIMITY_DAYS: Final = 45
"""How close two occurrence dates must be to count as a reason to compare.

Wide enough to survive the gap between an announcement and its implementation,
narrow enough that unrelated events a season apart are not dragged in.
"""

MIN_TITLE_OVERLAP: Final = 2
"""Significant words two titles must share before that counts as a signal.
One shared word is noise - "service", "Gulf" and a carrier name recur across
most of the corpus."""

_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "its",
        "new", "of", "on", "or", "the", "to", "with",
    }
)  # fmt: skip


def significant_words(text: str) -> set[str]:
    """Significant lowercase word-tokens of a title."""
    cleaned = "".join(char.lower() if char.isalnum() else " " for char in text)
    return {word for word in cleaned.split() if len(word) > 2 and word not in _STOPWORDS}


EntityKey = Callable[[str], str]
"""Maps an entity name to the key two entities are compared by."""


def _casefold(value: str) -> str:
    return value.casefold()


def competitor_entity_key(
    competitors: CompetitorsConfig | None,
    zones: EconomicZonesConfig | None = None,
    aliases: EntityAliasesConfig | None = None,
) -> EntityKey:
    """The entity comparison key for a run.

    With competitors configured, a competitor's name and aliases share one key
    ("AD Ports" = "Abu Dhabi Ports" = "AD Ports Group"). With economic zones
    configured, a zone's do too ("KEZAD" = "Khalifa Economic Zones Abu Dhabi",
    ADR-0020), and with known entity aliases a listed company's ("SABIC AN" =
    "SABIC Agri-Nutrients"). Competitors are checked first, then zones, then
    known aliases; every match is exact. Any other entity is compared
    casefolded, exactly as it was before any of them existed.
    """
    if zones is None and aliases is None:
        return competitors.canonical_key if competitors is not None else _casefold

    def key(entity: str) -> str:
        if competitors is not None and (competitor := competitors.find(entity)) is not None:
            return competitor.name.casefold()
        if zones is not None and (zone := zones.find(entity)) is not None:
            return zone.name.casefold()
        if aliases is not None and (known := aliases.find(entity)) is not None:
            return known.name.casefold()
        return entity.casefold()

    return key


def corridor_key(corridors: CorridorsConfig | None) -> EntityKey:
    """The corridor comparison key for a run.

    With corridors configured, a corridor's name and aliases share one key
    ("Middle Corridor" = "TITR"). Any other corridor string is compared
    casefolded, exactly as before corridor aliases existed.
    """
    return corridors.canonical_key if corridors is not None else _casefold


def _folded(values: Iterable[str], key: EntityKey = _casefold) -> set[str]:
    return {key(value) for value in values}


def date_gap(left: date | None, right: date | None) -> int | None:
    """Days between two dates, or ``None`` when either is unknown."""
    if left is None or right is None:
        return None
    return abs((left - right).days)


def _reasons_for(
    candidate: CandidateEvent,
    story: StoryEvent,
    *,
    proximity_days: int,
    entity_key: EntityKey = _casefold,
    corridor_key: EntityKey = _casefold,
) -> tuple[MatchReason, ...]:
    """Every structured signal linking this candidate to this story."""
    reasons: list[MatchReason] = []

    if _folded(candidate.entities, entity_key) & _folded(story.entities, entity_key):
        reasons.append(MatchReason.SHARED_ENTITY)
    if candidate.event_type == story.event_type:
        reasons.append(MatchReason.SAME_EVENT_TYPE)
    if _folded(candidate.corridors, corridor_key) & _folded(story.corridors, corridor_key):
        reasons.append(MatchReason.SHARED_CORRIDOR)
    if _folded(candidate.countries) & _folded(story.geographies):
        reasons.append(MatchReason.SHARED_GEOGRAPHY)

    gap = date_gap(candidate.possible_event_date, story.event_date)
    if gap is not None and gap <= proximity_days:
        reasons.append(MatchReason.DATE_PROXIMITY)

    if (
        len(significant_words(candidate.headline) & significant_words(story.canonical_title))
        >= MIN_TITLE_OVERLAP
    ):
        reasons.append(MatchReason.TITLE_OVERLAP)

    if candidate.release is not None and candidate.release.identity == story.release_identity:
        reasons.append(MatchReason.SAME_RELEASE)

    return tuple(reasons)


def _other_release(candidate: CandidateEvent, story: StoryEvent) -> bool:
    """Whether both are indicator releases of a different indicator or period.

    Such a story is never offered: an indicator and reference period is the
    story's whole identity (ADR-0024), so the next quarter's GDP, or an annual
    forecast beside a quarterly figure, is never the same development, however
    many other signals the two share."""
    return (
        candidate.release is not None
        and story.release_identity is not None
        and candidate.release.identity != story.release_identity
    )


def shortlist_stories(
    candidate: CandidateEvent,
    stories: Sequence[StoryEvent],
    *,
    limit: int = DEFAULT_LIMIT,
    proximity_days: int = DEFAULT_PROXIMITY_DAYS,
    entity_key: EntityKey = _casefold,
    corridor_key: EntityKey = _casefold,
) -> tuple[HistoricalMatch, ...]:
    """The stories worth comparing ``candidate`` against, best first.

    A story qualifies on one signal, because the shortlist's job is to avoid
    *missing* the right prior story, and the verifier is what rules the wrong
    ones out. Empty when nothing is plausibly related - an empty shortlist is
    a normal, informative answer, and forcing a comparison because some story
    shares a carrier is exactly what produces false matches.

    Ranking is fully deterministic: the same release first, then more signals,
    then closer dates (unknown last), then canonical id. The same ledger and candidate always
    produce the same shortlist in the same order.

    ``entity_key`` decides when two entity names are the same entity. It
    defaults to casefolding. :func:`competitor_entity_key` builds the competitor-aware
    key, under which a configured competitor's aliases are one entity. One
    shared operator is still only a reason to compare, never a match: an
    operator's other terminals are exactly the stories the verifier must rule
    out.

    ``corridor_key`` does the same for corridor names (:func:`corridor_key`).
    One shared corridor is likewise only a reason to compare: a corridor's
    other projects and services are what the verifier must rule out.

    An indicator release (Milestone 5.7) is the one exception to "compare, never
    match" on identity: a story of the same indicator and reference period is
    ranked first (``SAME_RELEASE``), and a release story of any other indicator
    or period is never offered at all.
    """
    if limit <= 0:
        return ()

    scored: list[tuple[int, int, int, str, HistoricalMatch]] = []
    for story in stories:
        if _other_release(candidate, story):
            continue
        reasons = _reasons_for(
            candidate,
            story,
            proximity_days=proximity_days,
            entity_key=entity_key,
            corridor_key=corridor_key,
        )
        if not reasons:
            continue
        gap = date_gap(candidate.possible_event_date, story.event_date)
        scored.append(
            (
                0 if MatchReason.SAME_RELEASE in reasons else 1,
                -len(reasons),
                gap if gap is not None else 10**6,
                story.event_id,
                HistoricalMatch(story=story, reasons=reasons),
            )
        )

    scored.sort(key=lambda row: (row[0], row[1], row[2], row[3]))
    return tuple(row[4] for row in scored[:limit])
