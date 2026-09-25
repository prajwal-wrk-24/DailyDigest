"""What is sent to the extraction model, and nothing more.

Deliberately small (brief section 9): the search result's own fields, the
monitoring domain's event types, the configured corridors, and the domain's
short priority-geography list - plus, for Macroeconomic & Trade Releases only,
the indicator and issuer registry it must choose ids from (Milestone 5.7).
Never the Story Ledger, never the full configuration universe.
"""

from pathlib import Path

from daily_digest.config.schema import (
    CorridorsConfig,
    EconomicIndicatorsConfig,
    EventTypesConfig,
)
from daily_digest.models.search import SearchQuery, SearchResult


def load_instructions(prompts_dir: Path | str, filename: str) -> str:
    """Read one monitoring domain's version-controlled extraction prompt."""
    return (Path(prompts_dir) / filename).read_text(encoding="utf-8")


PERIOD_FORMATS = (
    "2026 (calendar year), 2025/26 (fiscal year), 2026-H1 or 2026-H2 (half), "
    "2026-9M (first nine months), 2026-Q2 (quarter), 2026-08 (month). Name a "
    "year-to-date period by where it ends: the first three months are Q1, six H1, "
    "nine 9M, twelve the year."
)


def indicator_context(indicators: EconomicIndicatorsConfig) -> str:
    """The release registry block: every configured indicator and issuer."""
    indicator_lines = []
    for indicator in indicators.indicators:
        also = f" (also: {', '.join(indicator.aliases)})" if indicator.aliases else ""
        measures = "; ".join(f"{m.id} = {m.label} ({m.unit})" for m in indicator.measures)
        indicator_lines.append(
            f"- {indicator.id}: {indicator.name}{also} | {indicator.geography} "
            f"({indicator.geography_level}) | periods: {', '.join(indicator.periods)} | "
            f"stages: {', '.join(indicator.release_kinds)} | "
            f"issuers: {', '.join(indicator.issuers)}\n"
            f"  measures: {measures}"
        )
    issuer_lines = "\n".join(
        f"- {issuer.id}: {', '.join(issuer.names())}" for issuer in indicators.issuers
    )
    return (
        "Configured indicators (the id fixes the geography):\n"
        + "\n".join(indicator_lines)
        + f"\n\nConfigured issuers:\n{issuer_lines}\n\n"
        f"Reference period formats: {PERIOD_FORMATS}\n\n"
    )


def build_input(
    result: SearchResult,
    *,
    query: SearchQuery | None,
    event_types: EventTypesConfig,
    corridors: CorridorsConfig,
    priority_geographies: tuple[str, ...],
    indicators: EconomicIndicatorsConfig | None = None,
) -> str:
    """Compose one call's user content: context, then the material to decide on.

    ``indicators`` is given only for Macroeconomic & Trade Releases; without it
    the content is exactly what every other domain has always received.
    """
    event_type_lines = "\n".join(
        f"- {definition.id}: {definition.label}"
        + (f" - {definition.description}" if definition.description else "")
        + (" (fallback - use only if nothing else fits)" if definition.is_fallback else "")
        for definition in event_types.event_types
    )
    corridor_names = ", ".join(corridor.name for corridor in corridors.corridors)
    geography_names = ", ".join(priority_geographies)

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
        f"{indicator_context(indicators) if indicators is not None else ''}"
        "## Search result to evaluate\n\n"
        f"{query_context}"
        f"Title: {result.title}\n"
        f"Publisher: {result.publisher or 'unknown'}\n"
        f"URL: {result.url}\n"
        f"Publication date: {publication_date}\n"
        f"Snippet: {result.snippet or '(none provided)'}\n"
    )
