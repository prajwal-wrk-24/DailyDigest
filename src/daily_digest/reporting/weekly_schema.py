"""What the Weekly Digest writer is allowed to decide.

``WeeklyDigestDraft`` holds the writer's editorial choices and wording and
nothing Python owns: no section (routing is deterministic), no URLs, no story
or milestone ids (Python maps each story reference to its provenance), no
period or dates of its own, and no Markdown (ADR-0027).

As for the Daily Digest (ADR-0025), every field is required with no default
and no ``Field`` constraint, so the schema satisfies OpenAI Structured Outputs'
strict mode as generated, and :func:`schema_for_weekly_packet` binds every
reference to exactly the refs this packet offered.
"""

from typing import Any

from daily_digest.models.common import DomainModel
from daily_digest.models.weekly import WeeklyDigestInput


class WeeklyDraftItem(DomainModel):
    """One selected story, as the writer presents it."""

    entry_ref: str
    """The story bundle this item reports, e.g. ``E03``."""

    headline: str
    what_changed: str
    """Two to four sentences: where the story started the week, what
    materially changed, and where it stands at the end of it."""

    why_it_matters: str
    """One sentence of strategic relevance to DP World GCC, inferred only from
    the supplied facts - never a new premise about DP World."""

    source_refs: tuple[str, ...]
    """The story's own sources supporting the item, strongest first."""

    selection_rationale: str
    """Why this story earned a place this week. Recorded, never rendered."""


class WeeklyDraftBullet(DomainModel):
    """One Executive Summary bullet, and the body stories it rests on."""

    text: str
    entry_refs: tuple[str, ...]


class WeeklyDraftOmission(DomainModel):
    """A candidate story the writer left out, with a short reason."""

    entry_ref: str
    reason: str


class WeeklyDigestDraft(DomainModel):
    """The writer's structured answer for one week."""

    body_items: tuple[WeeklyDraftItem, ...]
    """Selected stories, most consequential first within each section."""

    executive_summary: tuple[WeeklyDraftBullet, ...]
    omitted_entries: tuple[WeeklyDraftOmission, ...]


def schema_for_weekly_packet(packet: WeeklyDigestInput) -> dict[str, Any]:
    """``WeeklyDigestDraft``'s JSON schema, with every reference bound to this
    packet's story and source refs."""
    schema = WeeklyDigestDraft.model_json_schema()
    entry_refs = sorted(bundle.ref for bundle in packet.bundles)
    source_refs = sorted(source.ref for bundle in packet.bundles for source in bundle.sources)
    defs = schema["$defs"]
    defs["WeeklyDraftItem"]["properties"]["entry_ref"]["enum"] = entry_refs
    defs["WeeklyDraftItem"]["properties"]["source_refs"]["items"]["enum"] = source_refs
    defs["WeeklyDraftBullet"]["properties"]["entry_refs"]["items"]["enum"] = entry_refs
    defs["WeeklyDraftOmission"]["properties"]["entry_ref"]["enum"] = entry_refs
    return schema
