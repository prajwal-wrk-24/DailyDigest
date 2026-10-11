"""Refuse a mutation batch whose CREATE plans may be one development twice.

Within-run consolidation (``verification.consolidation``) merges candidates
only when it is confident they are the same development, and keeps them apart
otherwise. That is right for *verification* - a wrong merge hides a real
development - but it means two copies of one development that consolidation
could not safely merge each reach the verifier. If both are judged NEW and
worth tracking, both produce a CREATE, and the ledger would hold two stories
for one development. The Milestone 5.4.1 live run left 14 copies of one rail
launch as three such paths.

This is the second layer (ADR-0019). It runs over a batch's pending CREATE
plans before anything is written, and it is deliberately *more* sensitive
than consolidation, because its consequence is different: consolidation
getting it wrong corrupts judgement; this getting it wrong only stops
automation and asks a person. So where consolidation needs certainty to
merge, this needs only plausibility to refuse.

It never merges, never picks one CREATE, never turns one into NONE, never
invents a matched story and never drops evidence. It reports.

A pair of CREATEs collides when all of these hold:

1. **Same intelligence domain.** The event type is evidence, not a gate: a
   taxonomy split is exactly how one development gets two types.
2. **No conflicting occurrence dates** - the verifier's confirmed date where it
   gave one, else the extractor's; unknown conflicts with nothing.
3. **No disjoint countries**, when both name any.
4. **A shared identity**: a canonical entity or corridor, through the same
   configured aliases consolidation uses. Generic words never count.
5. **No two-sided unrelated entity.** Weaker than consolidation's rule: an
   entity counts as mentioned by the other side if *any* of its distinctive
   words (country names aside) appears there, so "Abu Dhabi's industrial heartland" is not a
   different node from a story set in Abu Dhabi. Two stories naming wholly
   different assets of one operator stay independent.
6. **Enough shared evidence**: shared identities, plus one for the same event
   type, plus shared distinctive words beyond the shared names, reach
   :data:`MIN_COLLISION_EVIDENCE`.

Consolidation's headline-name rule is deliberately absent: a copy that never
names the node ("the UAE's East Coast maritime gateway") is what it misses.

**Two indicator-release CREATEs (Milestone 5.7, ADR-0024) collide exactly when
they share an indicator and reference period**, whatever their stage, issuer
or dates: that pair is one release story by definition, so opening both would
split its history. Two releases of different indicators or periods never
collide - a statistics office publishing CPI, trade and industrial output in
one week is three stories, and refusing the batch for it would be wrong.

UPDATE plans are not examined. Two real milestones may update one story in
one run.
"""

import hashlib
from collections.abc import Mapping, Sequence
from datetime import date
from enum import StrEnum
from typing import Final

from daily_digest.config.schema import CorridorsConfig
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.search import canonical_url
from daily_digest.models.verification import (
    CreateCollision,
    LedgerMutationPlan,
    MutationAction,
)
from daily_digest.verification.consolidation import (
    DATE_TOLERANCE_DAYS,
    _acronym,
    _distinctive,
    _group_id,
    _Profile,
    _profile,
)
from daily_digest.verification.shortlist import (
    EntityKey,
    corridor_key,
    date_gap,
    significant_words,
)

MIN_COLLISION_EVIDENCE: Final = 3
"""Shared identities + same event type + shared distinctive words a pair of
CREATEs needs to be refused together. The same total consolidation requires,
but with the event type counted as evidence rather than required."""


HARD_REASON_PREFIX: Final = "same release: "
"""Begins the reason of a *hard* collision: two CREATEs for one indicator release identity.
Reasons are what a run record stores for a refused pair, so a stored pair can say whether it
was hard without re-deriving it (:func:`reasons_are_hard`)."""


def reasons_are_hard(reasons: Sequence[str]) -> bool:
    """Whether a stored collision pair's reasons are those of a hard (release-identity)
    collision, which no reviewer may waive: one release identity is one story (ADR-0024)."""
    return any(reason.startswith(HARD_REASON_PREFIX) for reason in reasons)


class CollisionPolicy(StrEnum):
    """Which collisions refuse a mutation batch (ADR-0030).

    ``REFUSE_ALL`` is ADR-0019's original rule: any plausible duplicate CREATE
    pair stops automation for a person. It stays the default for every
    caller - the smoke command, the M8 harness, evaluation.

    ``REFUSE_HARD_ONLY`` is the shadow/production path, where deterministic
    consolidation and model adjudication have already settled what they can:
    a remaining plausible duplicate is applied as separate stories and
    reported as a diagnostic, and only a *hard* collision
    (:func:`is_hard_collision`) refuses the batch."""

    REFUSE_ALL = "refuse_all"
    REFUSE_HARD_ONLY = "refuse_hard_only"


class CreateCollisionError(Exception):
    """A mutation batch was refused before any write: CREATE plans in it may
    record one development more than once. Carries the collisions."""

    def __init__(self, collisions: tuple[CreateCollision, ...]) -> None:
        super().__init__(
            "; ".join(
                f"{' vs '.join(c.candidate_ids)} ({', '.join(c.reasons)})" for c in collisions
            )
        )
        self.collisions = collisions


def _loosely_mentioned(name: str, other: _Profile, *, geography: set[str]) -> bool:
    """Whether ``other`` refers to ``name`` at all: any distinctive word of it,
    or its acronym. Country words do not count - "Kazakhstan State Revenue
    Committee" is not mentioned by a story that merely happens in Kazakhstan.
    A name with no remaining significant word distinguishes nothing."""
    words = (_distinctive(name) or significant_words(name)) - geography
    acronym = _acronym(name)
    return (
        not words or bool(words & other.words) or (acronym is not None and acronym in other.words)
    )


def possible_duplicate_reasons(
    a: _Profile, b: _Profile, *, left_date: date | None, right_date: date | None
) -> tuple[str, ...] | None:
    """The signals that make this pair a possible duplicate, or ``None``.

    The rule the module docstring describes, over two candidate profiles and
    the best occurrence date known for each. The preflight passes the
    verifier's confirmed dates; duplicate adjudication
    (:mod:`daily_digest.verification.adjudication`) applies the same rule
    before verification, with the extractor's dates, to decide which pairs of
    consolidated groups are ambiguous enough to ask a model about."""
    left, right = a.candidate, b.candidate
    if left.intelligence_domain != right.intelligence_domain:
        return None
    if left.release is not None and right.release is not None:
        if left.release.identity != right.release.identity:
            return None
        return (
            f"same intelligence domain: {left.intelligence_domain}",
            f"{HARD_REASON_PREFIX}{left.release.identity.key}",
        )

    gap = date_gap(left_date, right_date)
    if gap is not None and gap > DATE_TOLERANCE_DAYS:
        return None
    if a.countries and b.countries and not a.countries & b.countries:
        return None

    shared_entities = sorted(a.entities.keys() & b.entities.keys())
    shared_corridors = sorted(a.corridors.keys() & b.corridors.keys())
    identities = len(shared_entities) + len(shared_corridors)
    if not identities:
        return None

    geography: set[str] = set()
    for country in (*left.countries, *right.countries):
        geography |= significant_words(country)

    def unrelated(this: _Profile, other: _Profile) -> list[str]:
        return [
            name
            for key, names in this.entities.items()
            if key not in shared_entities
            for name in names
            if not _loosely_mentioned(name, other, geography=geography)
        ]

    if unrelated(a, b) and unrelated(b, a):
        return None

    anchor_words: set[str] = set()
    for shared, left_names, right_names in (
        (shared_entities, a.entities, b.entities),
        (shared_corridors, a.corridors, b.corridors),
    ):
        for key in shared:
            for name in (*left_names[key], *right_names[key]):
                anchor_words |= significant_words(name)
    common = sorted((a.distinctive & b.distinctive) - anchor_words)
    same_type = left.event_type == right.event_type
    if identities + int(same_type) + len(common) < MIN_COLLISION_EVIDENCE:
        return None

    reasons = [f"same intelligence domain: {left.intelligence_domain}"]
    if same_type:
        reasons.append(f"same event type: {left.event_type}")
    reasons += [f"shared entity: {key}" for key in shared_entities]
    reasons += [f"shared corridor: {key}" for key in shared_corridors]
    if common:
        reasons.append(f"shared words: {', '.join(common)}")
    reasons.append("event dates unknown" if gap is None else f"event dates {gap} day(s) apart")
    return tuple(reasons)


def collision_fingerprint(collision: CreateCollision, events: Sequence[VerifiedEvent]) -> str:
    """A stable identity for one collision pair, for an audited human decision.

    Built only from the two sides' canonical source URLs - each side's full set,
    order-insensitive within and between sides - so the same two reports get
    the same fingerprint on any later run, whatever candidate, group or run ids
    were minted. A pair that differs by any source is a different fingerprint.
    Never an entity, a word or a domain: nothing here can name more than the one
    reviewed pair.
    """
    by_id = {event.candidate.candidate_id: event for event in events}
    sides = sorted(
        "\n".join(sorted({canonical_url(str(s.url)) for s in by_id[cid].candidate.sources}))
        for cid in collision.candidate_ids
    )
    digest = hashlib.sha256("\x1f".join(sides).encode("utf-8")).hexdigest()
    return f"cfp_{digest[:32]}"


def find_create_collisions(
    plans: Sequence[LedgerMutationPlan],
    events: Sequence[VerifiedEvent],
    *,
    entity_key: EntityKey | None = None,
    corridor_keys: CorridorsConfig | None = None,
) -> tuple[CreateCollision, ...]:
    """Every pair of pending CREATE plans that may be the same development.

    Deterministic and order-independent: pairs are examined in candidate-id
    order and reported sorted, so any permutation of the same batch gives the
    same answer. A batch with fewer than two CREATEs cannot collide.

    Args:
        entity_key: when two entity names are one party - normally
            :func:`~daily_digest.verification.consolidation.consolidation_entity_key`,
            the same key consolidation grouped with. Defaults to casefolding.
        corridor_keys: the corridor registry, whose aliases fold together.
    """
    by_id: Mapping[str, VerifiedEvent] = {e.candidate.candidate_id: e for e in events}
    creates = sorted(
        {
            plan.candidate_id
            for plan in plans
            if plan.action is MutationAction.CREATE and plan.candidate_id in by_id
        }
    )
    if len(creates) < 2:
        return ()

    key = entity_key or (lambda entity: entity.strip().casefold())
    corridor = corridor_key(corridor_keys)
    profiles = {
        cid: _profile(by_id[cid].candidate, entity_key=key, corridors=corridor) for cid in creates
    }

    collisions: list[CreateCollision] = []
    for i, left_id in enumerate(creates):
        for right_id in creates[i + 1 :]:
            left, right = by_id[left_id], by_id[right_id]
            reasons = possible_duplicate_reasons(
                profiles[left_id],
                profiles[right_id],
                left_date=left.confirmed_event_date or left.candidate.possible_event_date,
                right_date=right.confirmed_event_date or right.candidate.possible_event_date,
            )
            if reasons is None:
                continue
            collisions.append(
                CreateCollision(
                    candidate_ids=(left_id, right_id),
                    # The same derivation consolidation uses, so artefacts line up.
                    group_ids=(_group_id(left_id), _group_id(right_id)),
                    headlines=(left.candidate.headline, right.candidate.headline),
                    event_types=(left.candidate.event_type, right.candidate.event_type),
                    event_dates=(
                        left.confirmed_event_date or left.candidate.possible_event_date,
                        right.confirmed_event_date or right.candidate.possible_event_date,
                    ),
                    entities=(left.candidate.entities, right.candidate.entities),
                    corridors=(left.candidate.corridors, right.candidate.corridors),
                    reasons=reasons,
                )
            )
    return tuple(collisions)


def is_hard_collision(collision: CreateCollision, events: Sequence[VerifiedEvent]) -> bool:
    """Whether opening both sides would break a ledger invariant, not merely
    risk a duplicate story.

    Exactly one case today: two CREATEs for one indicator release identity.
    One indicator and reference period is one story by definition (ADR-0024);
    verification already refuses a second story beside an existing one, and
    a batch must not open two. Every other collision is a *possible*
    duplicate, which a run may record and continue past (ADR-0030)."""
    by_id = {event.candidate.candidate_id: event.candidate for event in events}
    left, right = (by_id[cid] for cid in collision.candidate_ids)
    return (
        left.release is not None
        and right.release is not None
        and left.release.identity == right.release.identity
    )
