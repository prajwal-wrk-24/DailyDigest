"""Decide, deterministically, what a verdict does to the Story Ledger.

Two separate steps, and the separation is the point:

``plan_for`` derives a :class:`LedgerMutationPlan` from a verdict using pure
application logic - no model, no ledger, no clock. A plan can be inspected,
written to run artefacts and asserted against in tests without any ledger
existing, which is what lets evaluation and smoke runs exercise the whole
decision path while touching nothing persistent.

``apply_plan`` executes one, and only through the existing ``StoryLedger``
operations: nothing here writes JSONL, and nothing truncates history.

The model never participates in either. It produced a judgement; what that
judgement *does* is the application's decision (brief section 4.4).

**The ledger stores developments worth following over time, not every
candidate and not every article.** That is why ``should_track`` - not the
verification decision alone - gates creation: a NEW development that is worth
reporting once and will never develop further is reported and not tracked.
"""

from datetime import datetime

from daily_digest.config.schema import CorridorsConfig
from daily_digest.ledger.store import StoryLedger
from daily_digest.logging_setup import get_logger
from daily_digest.models.enums import StoryStatus, VerificationDecision
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.identifiers import new_milestone_id, new_story_event_id
from daily_digest.models.story import StoryEvent, StoryMilestone
from daily_digest.models.verification import (
    AppliedMutation,
    LedgerMutationPlan,
    MutationAction,
)
from daily_digest.verification.preflight import (
    CollisionPolicy,
    CreateCollisionError,
    collision_fingerprint,
    find_create_collisions,
    is_hard_collision,
)
from daily_digest.verification.shortlist import EntityKey

logger = get_logger(__name__)

_CREATE_STATUS: dict[VerificationDecision, StoryStatus] = {
    VerificationDecision.NEW: StoryStatus.ACTIVE,
    VerificationDecision.MONITOR: StoryStatus.MONITORING,
}
"""Which status a newly tracked story starts in.

NEW is a confirmed development, so it is tracked and publication-eligible.
MONITOR is credible but not yet ready to publish, which is exactly what
MONITORING means - the one place a verification decision and a story status
legitimately line up, and even here the mapping is explicit rather than
inferred (``docs/architecture.md`` section 6.2).
"""


def plan_for(event: VerifiedEvent) -> LedgerMutationPlan:
    """The ledger change this verdict implies."""
    candidate_id = event.candidate.candidate_id
    decision = event.decision

    if decision is VerificationDecision.UPDATE:
        return LedgerMutationPlan(
            candidate_id=candidate_id,
            action=MutationAction.UPDATE,
            target_event_id=event.canonical_event_id,
            reason="a material new milestone on an already tracked development",
        )

    if decision is VerificationDecision.MONITOR and event.canonical_event_id is not None:
        # A developing signal on a story already tracked extends that story;
        # opening a second one would split one development in two (ADR-0026).
        if not event.should_track:
            return LedgerMutationPlan(
                candidate_id=candidate_id,
                action=MutationAction.NONE,
                reason="MONITOR on a tracked story but not judged worth extending it",
            )
        return LedgerMutationPlan(
            candidate_id=candidate_id,
            action=MutationAction.UPDATE,
            target_event_id=event.canonical_event_id,
            reason="a developing signal on an already tracked development; extends it",
        )

    if decision in _CREATE_STATUS and event.should_track:
        status = _CREATE_STATUS[decision]
        return LedgerMutationPlan(
            candidate_id=candidate_id,
            action=MutationAction.CREATE,
            new_status=status,
            reason=f"{decision} judged worth tracking; opens as {status}",
        )

    if decision in _CREATE_STATUS:
        return LedgerMutationPlan(
            candidate_id=candidate_id,
            action=MutationAction.NONE,
            reason=f"{decision} but not judged worth persistent tracking",
        )

    return LedgerMutationPlan(
        candidate_id=candidate_id,
        action=MutationAction.NONE,
        reason=f"{decision} never creates or modifies a story",
    )


def apply_plan(
    plan: LedgerMutationPlan, event: VerifiedEvent, ledger: StoryLedger
) -> AppliedMutation:
    """Execute one plan against a ledger.

    The caller chooses the ledger, which is how evaluation and smoke runs stay
    off canonical state: they either build no ledger at all or build one in a
    temporary directory.

    Raises:
        StoryNotFoundError: an UPDATE targets a story that is not there.
    """
    if plan.action is MutationAction.NONE:
        return AppliedMutation(plan=plan)
    if plan.action is MutationAction.CREATE:
        return _create(plan, event, ledger)
    return _update(plan, event, ledger)


def _milestone(event: VerifiedEvent, *, recorded_at: datetime) -> StoryMilestone:
    return StoryMilestone(
        milestone_id=new_milestone_id(),
        occurred_on=event.confirmed_event_date,
        recorded_at=recorded_at,
        description=event.new_state or event.candidate.headline,
        decision=event.decision,
        source_urls=tuple(str(source.url) for source in event.candidate.sources),
        # A release stage keeps its own facts, so a forecast, the official
        # figure and a later revision all stay on record (ADR-0024).
        release=event.candidate.release,
    )


def _create(plan: LedgerMutationPlan, event: VerifiedEvent, ledger: StoryLedger) -> AppliedMutation:
    """Open a new tracked story, with its first milestone already recorded."""
    candidate = event.candidate
    recorded_at = event.verified_at
    assert plan.new_status is not None  # guaranteed by plan_for

    story = StoryEvent(
        event_id=new_story_event_id(),
        canonical_title=candidate.headline,
        # Only what the evidence established. Never the publication date,
        # never today - an unknown occurrence date stays unknown (ADR-0012).
        event_date=event.confirmed_event_date,
        first_seen=recorded_at,
        last_material_update=recorded_at,
        current_status=plan.new_status,
        entities=candidate.entities,
        geographies=candidate.countries,
        business_lines=candidate.business_lines,
        intelligence_domains=(candidate.intelligence_domain,),
        event_type=candidate.event_type,
        corridors=candidate.corridors,
        current_summary=candidate.summary,
        dpworld_relevance=event.dpworld_relevance,
        sources=candidate.sources,
        release_identity=candidate.release.identity if candidate.release is not None else None,
    )
    created = ledger.create_story(story)
    milestone = _milestone(event, recorded_at=recorded_at)
    ledger.append_milestone(created.event_id, milestone)

    logger.info(
        "story created from verification",
        extra={"event_id": created.event_id, "status": str(plan.new_status)},
    )
    return AppliedMutation(
        plan=plan, event_id=created.event_id, milestone_id=milestone.milestone_id, created=True
    )


def _update(plan: LedgerMutationPlan, event: VerifiedEvent, ledger: StoryLedger) -> AppliedMutation:
    """Extend an existing story without losing anything already on it.

    Appends rather than replaces throughout: a new milestone, any sources not
    already on record, a revised current summary. Status is deliberately not
    touched - Milestone 4 does not promote or close stories, and re-asserting
    the current status is rejected by the ledger as the no-op it is.
    """
    target = plan.target_event_id
    assert target is not None  # guaranteed by plan_for
    recorded_at = event.verified_at

    before = ledger.get(target)
    milestone = _milestone(event, recorded_at=recorded_at)
    ledger.append_milestone(target, milestone)
    ledger.add_sources(target, event.candidate.sources)
    after = ledger.update_state(
        target,
        summary=event.new_state or event.candidate.summary,
        event_date=event.confirmed_event_date,
        material=True,
        recorded_at=recorded_at,
    )

    filled = after.event_date if before.event_date is None and after.event_date else None
    logger.info(
        "story updated from verification",
        extra={"event_id": target, "event_date_filled": str(filled) if filled else None},
    )
    return AppliedMutation(
        plan=plan, event_id=target, milestone_id=milestone.milestone_id, event_date_filled=filled
    )


def apply_plans(
    plans: tuple[LedgerMutationPlan, ...],
    events: tuple[VerifiedEvent, ...],
    ledger: StoryLedger,
    *,
    entity_key: EntityKey | None = None,
    corridor_keys: CorridorsConfig | None = None,
    allowed_collisions: frozenset[str] = frozenset(),
    collision_policy: CollisionPolicy = CollisionPolicy.REFUSE_ALL,
) -> tuple[AppliedMutation, ...]:
    """Apply a run's plans in order, pairing each with its verdict.

    The whole batch is checked first, and refused whole: either every plan is
    applied or nothing is written. That holds after the checks too: the batch
    is applied inside :meth:`StoryLedger.atomic`, so a plan that fails
    part-way leaves the ledger exactly as it was. A batch is refused when two plans name one
    candidate, or when two CREATE plans may be the same development
    (:func:`~daily_digest.verification.preflight.find_create_collisions`) -
    opening two stories for one development cannot be undone by a later run,
    so a plausible duplicate stops automation for a person to review.

    ``entity_key`` and ``corridor_keys`` are the identity keys the collision
    check compares by - pass the run's configured ones, as consolidation used.

    ``allowed_collisions`` holds the fingerprints
    (:func:`~daily_digest.verification.preflight.collision_fingerprint`) of
    pairs a person reviewed and recorded as distinct developments (M9A shadow
    operation, ADR-0019 amendment). Only those exact pairs stop refusing the
    batch; every other collision still does. Empty by default, which is every
    caller but the shadow orchestrator.

    ``collision_policy`` decides which of the remaining collisions refuse the
    batch. The default, ``REFUSE_ALL``, is ADR-0019's rule. The shadow
    orchestrator passes ``REFUSE_HARD_ONLY`` (ADR-0030): after deterministic
    consolidation and duplicate adjudication, a possible duplicate is applied
    as separate stories and reported by the caller, and only a hard collision
    (two stories for one indicator release) still refuses the batch.

    Raises:
        ValueError: two plans name the same candidate.
        CreateCollisionError: CREATE plans may duplicate one development; the
            collisions are on the exception.
    """
    candidate_ids = [plan.candidate_id for plan in plans]
    repeated = sorted({c for c in candidate_ids if candidate_ids.count(c) > 1})
    if repeated:
        raise ValueError(f"more than one plan for candidate(s): {', '.join(repeated)}")
    collisions = tuple(
        c
        for c in find_create_collisions(
            plans, events, entity_key=entity_key, corridor_keys=corridor_keys
        )
        if collision_fingerprint(c, events) not in allowed_collisions
        and (collision_policy is CollisionPolicy.REFUSE_ALL or is_hard_collision(c, events))
    )
    if collisions:
        logger.warning(
            "mutation batch refused: possible duplicate CREATE plans",
            extra={"collisions": len(collisions)},
        )
        raise CreateCollisionError(collisions)
    by_candidate = {event.candidate.candidate_id: event for event in events}
    # One write for the whole batch: a plan that fails part-way - a missing
    # target, an invalid story, a full disk - leaves nothing of the batch in
    # the file or in the ledger (Milestone 8).
    with ledger.atomic():
        return tuple(
            apply_plan(plan, by_candidate[plan.candidate_id], ledger)
            for plan in plans
            if plan.candidate_id in by_candidate
        )
