"""What the verification model is allowed to decide.

``VerificationOutcome`` is deliberately **not** ``VerifiedEvent``. It omits
everything application code owns: the candidate itself (already known), the
verified ``Source`` objects (resolved from URLs the model selects out of the
supplied evidence), ``verified_at`` (a clock reading, not a judgement), and
any canonical id (minted in Python, never by a model - brief section 4.5).

Two constraints drive the field types, both learned from Milestone 3:

* Every field is ``X | None`` with **no default**, so the generated schema
  already satisfies OpenAI Structured Outputs' strict mode -
  ``additionalProperties: false`` throughout, every key in ``required``.
* No ``Field`` constraints anywhere. ``StoryEventId`` would contribute a
  ``pattern`` keyword, which strict mode rejects, so ids are plain ``str``
  here and their *legal values* are injected per call by
  :func:`schema_for_shortlist` and re-checked by application code regardless.
"""

from typing import Any

from daily_digest.models.common import DomainModel
from daily_digest.models.enums import VerificationDecision

MATCHED_STORY_ID_PROPERTY = "matched_story_id"


class VerificationOutcome(DomainModel):
    """A model's verdict on one candidate, given one evidence packet."""

    decision: VerificationDecision
    """Which of the six lifecycle dispositions applies. A ``StrEnum``, so the
    generated schema constrains it to exactly those values - unlike the event
    taxonomy, this vocabulary is code, not configuration."""

    matched_story_id: str | None
    """The prior story this evidence belongs to, chosen *only* from the
    shortlist supplied in this call's context, or ``null`` for none. The
    allowed values are injected into the outgoing schema per call, so an
    invented id is structurally impossible rather than merely forbidden."""

    confirmed_event_date: str | None
    """ISO 8601 (``YYYY-MM-DD``) date of the underlying event where the
    evidence establishes one - never the publication date, and ``null``
    rather than a guess. Parsed defensively, never trusted verbatim."""

    confidence: float
    """0.0-1.0. Range is enforced by application validation rather than a
    schema constraint, for the strict-mode reason above."""

    material_change: bool
    previous_state: str | None
    new_state: str | None
    """For an UPDATE, what the new milestone actually establishes."""

    report_eligible: bool
    should_track: bool
    reporting_rationale: str | None
    tracking_rationale: str | None

    verified_source_urls: tuple[str, ...]
    """URLs, drawn from the supplied evidence, that support this verdict."""

    verification_notes: str | None
    evidence_conflicts: tuple[str, ...]
    """Material disagreements between sources - recorded, not resolved."""


def schema_for_shortlist(shortlist_ids: tuple[str, ...]) -> dict[str, Any]:
    """``VerificationOutcome``'s JSON schema, with ``matched_story_id`` bound.

    The legal matches are whatever Python shortlisted for *this* candidate, so
    they cannot be part of the static class definition. This patches that one
    property and nothing else:

    * with a shortlist, the string branch gains ``enum`` of exactly those ids;
    * with an empty shortlist, the property becomes null-only, which makes
      claiming a match structurally impossible rather than a rule the model
      is asked to respect (brief section 20).
    """
    schema = VerificationOutcome.model_json_schema()
    prop = schema["properties"][MATCHED_STORY_ID_PROPERTY]

    if not shortlist_ids:
        schema["properties"][MATCHED_STORY_ID_PROPERTY] = {"type": "null"}
        return schema

    for branch in prop["anyOf"]:
        if branch.get("type") == "string":
            branch["enum"] = sorted(shortlist_ids)
    return schema
