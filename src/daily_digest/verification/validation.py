"""Semantic validation of a verifier's answer.

The second of two validation stages. Structured Outputs and Pydantic settle
the *shape* of an answer; these rules settle whether the answer is internally
coherent. A well-formed verdict can still be nonsense - DUPLICATE coverage
that is somehow also report-eligible, an UPDATE with nothing that changed -
and accepting either would put a contradiction into the audit trail.

Two deliberate properties:

* **Fail, never coerce.** A contradictory answer is reported, not rewritten.
  Silently flipping ``report_eligible`` to false would make a systematically
  confused verifier look correct, and the evaluation would never see it.
* **Pure and separate.** These rules live here, not in ``VerifiedEvent``'s
  validator, so a contradiction is a *scoreable, repairable* outcome rather
  than an object that cannot be constructed. The verifier gets one bounded
  repair attempt from this list before giving up on the candidate (ADR-0013).

The structural invariant - which decisions may carry a canonical id at all -
stays on ``VerifiedEvent`` itself, because that one must hold for every
instance however it was built.
"""

from daily_digest.models.enums import VerificationDecision
from daily_digest.verification.schema import VerificationOutcome

_NOT_REPORTABLE: frozenset[VerificationDecision] = frozenset(
    {
        VerificationDecision.DUPLICATE,
        VerificationDecision.STALE,
        VerificationDecision.MONITOR,
        VerificationDecision.REJECT,
    }
)
"""Decisions that cannot be report-eligible.

DUPLICATE and STALE because nothing new happened; MONITOR because it is by
definition not yet ready to publish; REJECT because it failed outright.
"""

_REQUIRES_MATCH: frozenset[VerificationDecision] = frozenset(
    {VerificationDecision.UPDATE, VerificationDecision.DUPLICATE}
)
"""Decisions that are *about* an existing story and are meaningless without one.

STALE is deliberately absent: it may name the tracked story an old event
belongs to, but is equally valid with no match at all.
"""

_NEVER_TRACKED: frozenset[VerificationDecision] = frozenset(
    {
        VerificationDecision.DUPLICATE,
        VerificationDecision.STALE,
        VerificationDecision.REJECT,
    }
)
"""Decisions that can never open or extend a tracked record.

``should_track`` asks whether *this candidate* should, not whether its subject
is interesting: a duplicate adds nothing to a story already tracked, stale
coverage opens nothing, and a rejected candidate is not tracked at all. The
verifier prompt states the same rule; this is where it is enforced.
"""


def semantic_conflicts(
    outcome: VerificationOutcome, *, shortlist_ids: tuple[str, ...]
) -> tuple[str, ...]:
    """Every application rule this answer breaks, in stable order.

    Empty means the answer is coherent. Each entry is a short sentence naming
    the rule, written to be usable both as a diagnostic in the run artefacts
    and verbatim as the correction handed back on the single repair attempt.
    """
    conflicts: list[str] = []
    decision = outcome.decision
    matched = outcome.matched_story_id

    if decision in _REQUIRES_MATCH and matched is None:
        conflicts.append(
            f"{decision} must reference one of the supplied story ids, but matched_story_id "
            f"was null."
        )
    if decision is VerificationDecision.NEW and matched is not None:
        conflicts.append(
            "NEW means no supplied story matches, so matched_story_id must be null, "
            f"but it was {matched!r}."
        )
    if matched is not None and matched not in shortlist_ids:
        allowed = ", ".join(shortlist_ids) if shortlist_ids else "none were supplied"
        conflicts.append(
            f"matched_story_id {matched!r} is not one of the supplied story ids ({allowed})."
        )
    if decision is VerificationDecision.UPDATE and not outcome.material_change:
        conflicts.append(
            "UPDATE requires a material new development, so material_change must be true. "
            "Coverage that repeats what is already known is DUPLICATE."
        )
    if decision in _NOT_REPORTABLE and outcome.report_eligible:
        conflicts.append(f"{decision} cannot be report_eligible, but report_eligible was true.")
    if decision in _NEVER_TRACKED and outcome.should_track:
        conflicts.append(f"{decision} cannot be tracked, so should_track must be false.")
    if not 0.0 <= outcome.confidence <= 1.0:
        conflicts.append(f"confidence must be between 0.0 and 1.0, but was {outcome.confidence}.")

    return tuple(conflicts)


def repair_instruction(conflicts: tuple[str, ...]) -> str:
    """The correction sent with the single repair attempt.

    States the rules that were broken and asks for a coherent answer over the
    *same* evidence. It never suggests which decision to pick: the point is to
    resolve the contradiction, not to talk the model into a particular verdict.
    """
    listed = "\n".join(f"- {conflict}" for conflict in conflicts)
    return (
        "Your previous answer was internally inconsistent and was rejected:\n"
        f"{listed}\n"
        "Reconsider the same evidence and return one coherent answer. Do not invent "
        "new evidence, and do not change your decision merely to satisfy a rule - if "
        "the decision was right, correct the fields that contradict it; if the fields "
        "were right, the decision was wrong."
    )
