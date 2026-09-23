"""What the extraction model is allowed to decide.

``ExtractionOutcome`` is deliberately **not** ``CandidateEvent``. It omits
everything application code must own: ``candidate_id`` (minted, never a model
job), ``intelligence_domain`` (derived from the chosen event type's configured
domain, not asked twice), ``publication_date`` (already known from the
``SearchResult`` and sent to the model only as context), ``sources`` and
``collection_method`` (assembled deterministically by the extractor). Asking
the model for less leaves less to reconcile or contradict later.

Every field is typed ``X | None`` with no default, rather than an optional
field with a default. That is not a style choice: with ``extra="forbid"``, a
Pydantic model whose fields all lack defaults already produces exactly what
OpenAI Structured Outputs' strict mode requires - ``additionalProperties:
false`` throughout, and every key present in ``required`` regardless of
nullability - with no schema post-processing beyond the one deliberate patch
this module makes for ``event_type`` (see :func:`schema_for_event_types`).
"""

from typing import Any

from daily_digest.models.common import DomainModel
from daily_digest.models.enums import BusinessLine


class ExtractionOutcome(DomainModel):
    """A model's decision about one retrieved search result.

    ``is_candidate=False`` is a complete, valid answer: the other fields are
    simply absent. Nothing here asserts novelty, duplicate status or Story
    Ledger fit - those are Milestone 4 questions this schema cannot express.
    """

    is_candidate: bool
    """Whether the result establishes a concrete, relevant shipping event."""

    headline: str | None
    summary: str | None

    possible_event_date: str | None
    """ISO 8601 date text (``YYYY-MM-DD``) for the underlying event, kept
    strictly distinct from the source's publication date - or ``null`` when
    the evidence does not establish one. Parsed, never trusted verbatim: see
    :func:`daily_digest.extraction.extractor.parse_possible_event_date`."""

    entities: tuple[str, ...]
    countries: tuple[str, ...]
    business_lines: tuple[BusinessLine, ...]

    event_type: str | None
    """One of the event type ids supplied in this call's context.

    Shape only at the Python type level - the *allowed values* are injected
    into the outgoing JSON schema per call (see
    :func:`schema_for_event_types`), and membership is re-checked by
    application code regardless, the same defence-in-depth the ledger already
    applies to event types (brief section 4.3: validate before it is used by
    another stage)."""

    corridors: tuple[str, ...]

    reason_for_candidate: str | None
    """Why this is a candidate, in the model's own words. Absent when
    ``is_candidate`` is false."""


def schema_for_event_types(event_type_ids: tuple[str, ...]) -> dict[str, Any]:
    """``ExtractionOutcome``'s JSON schema, with ``event_type`` constrained.

    The event-type taxonomy is configuration (``config/event_types.yaml``),
    not a Python enum, so it cannot be a static part of the class definition.
    This patches only the one property that needs it, immediately before a
    request is built - the rest of the generated schema already satisfies
    OpenAI's strict-mode requirements untouched.

    Args:
        event_type_ids: the currently configured event type ids. Must be
            non-empty - an empty taxonomy is a configuration error the loader
            already rejects before extraction ever runs.
    """
    if not event_type_ids:
        raise ValueError("event_type_ids must not be empty")

    schema = ExtractionOutcome.model_json_schema()
    event_type_property = schema["properties"]["event_type"]
    for branch in event_type_property["anyOf"]:
        if branch.get("type") == "string":
            branch["enum"] = sorted(event_type_ids)
    return schema
