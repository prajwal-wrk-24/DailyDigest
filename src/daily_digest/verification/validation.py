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
        VerificationDecision.REJECT,
    }
)
"""Decisions that cannot be report-eligible.

DUPLICATE and STALE because nothing new happened; REJECT because it failed
outright. MONITOR is deliberately absent (ADR-0026): it describes how
established a development is, not whether executives should hear about it.
A credible, strategically material developing signal may be report-eligible
and appears in the Daily Digest's Watchlist as developing intelligence.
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
    outcome: VerificationOutcome,
    *,
    shortlist_ids: tuple[str, ...],
    release_story_ids: tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    """Every application rule this answer breaks, in stable order.

    Empty means the answer is coherent. Each entry is a short sentence naming
    the rule, written to be usable both as a diagnostic in the run artefacts
    and verbatim as the correction handed back on the single repair attempt.

    ``release_story_ids`` is given only for an indicator release: the
    shortlisted stories of its own indicator and reference period (Milestone
    5.7, ADR-0024). A release may match only one of those, and may not open a
    second story beside one.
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
    if decision is VerificationDecision.MONITOR:
        conflicts += _monitor_conflicts(outcome)
    if not 0.0 <= outcome.confidence <= 1.0:
        conflicts.append(f"confidence must be between 0.0 and 1.0, but was {outcome.confidence}.")
    if release_story_ids is not None:
        conflicts += _release_conflicts(outcome, release_story_ids)

    return tuple(conflicts)


def _monitor_conflicts(outcome: VerificationOutcome) -> list[str]:
    """The two rules a developing signal must keep (ADR-0026).

    Every MONITOR is tracked, whether or not it is report-eligible: a credible
    developing signal is a developing story, followed until it is confirmed or
    ends, so the outcome attaches to the same story rather than arriving later
    as an unrelated NEW. A signal too weak or immaterial to follow is not a
    MONITOR; it is REJECT. And a MONITOR on a story already tracked must add
    something material; repeated coverage of the same signal is DUPLICATE.
    """
    conflicts: list[str] = []
    if not outcome.should_track:
        conflicts.append(
            "Every MONITOR must be tracked, so should_track must be true: a credible "
            "developing signal is followed until it is confirmed or ends. A signal too "
            "weak or immaterial to follow is REJECT, not MONITOR."
        )
    if outcome.matched_story_id is not None and not outcome.material_change:
        conflicts.append(
            "A MONITOR on a supplied story must add a material new development, so "
            "material_change must be true. Coverage that repeats what is already known is "
            "DUPLICATE."
        )
    return conflicts


def _release_conflicts(
    outcome: VerificationOutcome, release_story_ids: tuple[str, ...]
) -> list[str]:
    """The identity rules of an indicator release story (ADR-0024).

    One indicator and reference period is one story, so a release can belong
    only to that story, and a second story for it can never be opened.
    """
    conflicts: list[str] = []
    matched = outcome.matched_story_id
    if matched is not None and matched not in release_story_ids:
        conflicts.append(
            f"matched_story_id {matched!r} is not a story of this release's indicator and "
            "reference period; an indicator release belongs only to the story of its own "
            "indicator and period."
        )
    opens_story = outcome.decision is VerificationDecision.NEW or (
        outcome.decision is VerificationDecision.MONITOR
        and outcome.should_track
        and matched is None
    )
    if release_story_ids and opens_story:
        conflicts.append(
            f"story {release_story_ids[0]!r} already tracks this indicator and reference "
            "period, so this release cannot open another story: a new forecast, estimate, "
            "official figure or revision for it is an UPDATE to that story, the same figures "
            "again are DUPLICATE, and old figures are STALE."
        )
    return conflicts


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
