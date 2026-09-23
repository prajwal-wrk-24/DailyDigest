"""What is sent to the extraction model, and nothing more.

Deliberately small (brief section 9): the search result's own fields, the
currently configured event types and corridors, and a short static geography
list. Never the Story Ledger, never the full configuration universe.
"""

from pathlib import Path
from typing import Final

from daily_digest.config.schema import CorridorsConfig, EventTypesConfig
from daily_digest.models.search import SearchQuery, SearchResult

PRIORITY_GEOGRAPHIES: Final[tuple[str, ...]] = (
    "United Arab Emirates",
    "Jebel Ali",
    "GCC",
    "Red Sea / Suez",
    "India-GCC flows",
    "Gulf-Europe flows",
)
"""Static, not configuration - ``geographies.yaml`` remains deferred
(``docs/architecture.md`` section 3.2). This is deliberately short."""


def load_instructions(prompts_dir: Path | str) -> str:
    """Read the version-controlled extraction prompt."""
    path = Path(prompts_dir) / "shipping_extraction.md"
    return path.read_text(encoding="utf-8")


def build_input(
    result: SearchResult,
    *,
    query: SearchQuery | None,
    event_types: EventTypesConfig,
    corridors: CorridorsConfig,
) -> str:
    """Compose one call's user content: context, then the material to decide on."""
    event_type_lines = "\n".join(
        f"- {definition.id}: {definition.label}"
        + (f" - {definition.description}" if definition.description else "")
        + (" (fallback - use only if nothing else fits)" if definition.is_fallback else "")
        for definition in event_types.event_types
    )
    corridor_names = ", ".join(corridor.name for corridor in corridors.corridors)
    geography_names = ", ".join(PRIORITY_GEOGRAPHIES)

    query_context = ""
    if query is not None:
        subject = f" ({query.subject})" if query.subject else ""
        query_context = f"This result was returned by a {query.kind} search{subject}.\n"

    publication_date = result.publication_date.isoformat() if result.publication_date else "unknown"

    return (
        "## Context for this call\n\n"
        f"Allowed event types:\n{event_type_lines}\n\n"
        f"Configured trade corridors: {corridor_names}\n"
        f"Priority geographies: {geography_names}\n\n"
        "## Search result to evaluate\n\n"
        f"{query_context}"
        f"Title: {result.title}\n"
        f"Publisher: {result.publisher or 'unknown'}\n"
        f"URL: {result.url}\n"
        f"Publication date: {publication_date}\n"
        f"Snippet: {result.snippet or '(none provided)'}\n"
    )
