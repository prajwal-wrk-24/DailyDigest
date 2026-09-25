"""What the Daily Digest writer is allowed to decide.

``DailyDigestDraft`` is deliberately **not** ``DailyDigest``: it holds the
writer's editorial choices and wording and nothing Python owns. It has no
section (routing is deterministic), no URLs (sources are cited by reference
and resolved by the renderer), no ids beyond the entry and source references
it was given, no dates or digest metadata, and no Markdown - layout is the
renderer's job (ADR-0025).

The same two constraints as the verifier's schema apply: every field is
required with no default and carries no ``Field`` constraint, so the schema
satisfies OpenAI Structured Outputs' strict mode as generated.
:func:`schema_for_packet` then binds every reference field to exactly the refs
this packet offered, so an unknown entry or an invented source is structurally
impossible rather than merely forbidden - and ``reporting.validation`` checks
again regardless.
"""

from typing import Any

from daily_digest.models.common import DomainModel
from daily_digest.models.digest import DailyDigestInput


class DraftBodyItem(DomainModel):
    """One selected entry, as the writer presents it."""

    entry_ref: str
    """The entry this item reports, e.g. ``E03``."""

    headline: str
    development: str
    """What happened, in one to three sentences; for an UPDATE, what changed."""

    why_it_matters: str
    """One sentence of strategic relevance to DP World GCC - analysis, clearly
    grounded in the entry, never a new fact."""

    source_refs: tuple[str, ...]
    """The entry's own sources supporting the item, strongest first."""

    selection_rationale: str
    """Why this entry earned a place. Recorded, never rendered."""


class DraftSummaryBullet(DomainModel):
    """One Executive Summary bullet, and the body items it summarises."""

    text: str
    entry_refs: tuple[str, ...]


class DraftOmission(DomainModel):
    """An eligible entry the writer left out, with a short reason."""

    entry_ref: str
    reason: str


class DailyDigestDraft(DomainModel):
    """The writer's structured answer for one digest."""

    body_items: tuple[DraftBodyItem, ...]
    """Selected entries, most consequential first within each section."""

    executive_summary: tuple[DraftSummaryBullet, ...]
    omitted_entries: tuple[DraftOmission, ...]


def schema_for_packet(packet: DailyDigestInput) -> dict[str, Any]:
    """``DailyDigestDraft``'s JSON schema, with every reference bound to this
    packet's entry and source refs."""
    schema = DailyDigestDraft.model_json_schema()
    entry_refs = sorted(entry.ref for entry in packet.entries)
    source_refs = sorted(source.ref for entry in packet.entries for source in entry.sources)
    defs = schema["$defs"]
    defs["DraftBodyItem"]["properties"]["entry_ref"]["enum"] = entry_refs
    defs["DraftBodyItem"]["properties"]["source_refs"]["items"]["enum"] = source_refs
    defs["DraftSummaryBullet"]["properties"]["entry_refs"]["items"]["enum"] = entry_refs
    defs["DraftOmission"]["properties"]["entry_ref"]["enum"] = entry_refs
    return schema
