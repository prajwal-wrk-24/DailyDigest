"""Gather the evidence one candidate is verified against.

Python builds and executes the searches; the model never browses and never
decides what to look for (brief section 15). Retrieval stays with Brave and
reasoning stays with the model, so what the verifier saw is always a
recorded, replayable list rather than a side effect of a model's own
exploration.

Queries are deliberately few and targeted. The default budget is three per
candidate, in descending order of value:

1. **Corroboration** - the event itself, in independent coverage.
2. **Primary source** - what the company or authority itself said, aimed at a
   configured carrier's own domain, then a configured competitor's, then a
   configured economic zone's, and failing all three, the domain of a
   configured mandatory source whose authority the candidate names (a customs
   authority, a ministry). An announcement establishes what was announced;
   broader commercial consequences still need (1).
3. **Recency** - only when the existing evidence is thin, to find a later
   development that would make old coverage stale.

For an indicator release (Milestone 5.7) the primary source is the configured
issuer's own domain, and the recency query names the indicator and its
reference period, not the company-style event type.

Verification searches are not freshness-limited: confirming an event often
means finding the *original* announcement, which predates the coverage that
surfaced it.
"""

from collections.abc import Sequence
from typing import Final

from daily_digest.config.schema import (
    CarriersConfig,
    CompetitorsConfig,
    CorridorsConfig,
    EconomicIndicatorsConfig,
    EconomicZonesConfig,
    EntityAliasesConfig,
    SourcesConfig,
    VerificationConfig,
)
from daily_digest.logging_setup import get_logger
from daily_digest.models.events import CandidateEvent
from daily_digest.models.search import SearchResult
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import EvidencePacket
from daily_digest.providers.base import SearchProvider, SearchRequest
from daily_digest.providers.errors import ProviderError
from daily_digest.verification.shortlist import (
    competitor_entity_key,
    corridor_key,
    shortlist_stories,
)

logger = get_logger(__name__)

THIN_EVIDENCE_SOURCES: Final = 2
"""At or below this many sources, a candidate gets the third, recency query.
A single-source candidate is exactly the case where corroboration matters
most and where a later development is most likely to have been missed."""

_QUERY_WORD_LIMIT: Final = 12
"""Headline words carried into a query. Long verbatim headlines make search
engines match the article rather than the event."""

_STOPWORDS: Final[frozenset[str]] = frozenset(
    {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "the", "to", "with"}
)


def _keywords(headline: str) -> str:
    """The searchable core of a headline."""
    words = [word for word in headline.split() if word.lower() not in _STOPWORDS]
    return " ".join(words[:_QUERY_WORD_LIMIT])


def _official_domain(
    candidate: CandidateEvent,
    *,
    carriers: CarriersConfig,
    sources: SourcesConfig,
    competitors: CompetitorsConfig | None = None,
    zones: EconomicZonesConfig | None = None,
) -> str | None:
    """The official domain of the first entity that names a configured party.

    Carriers are checked first, then competitors, then economic zones with a
    verified domain, then sources, entity by entity. A shipping candidate
    therefore aims exactly where it did before sources, competitors and zones
    were consulted.
    """
    for entity in candidate.entities:
        carrier = carriers.find(entity)
        if carrier is not None and carrier.official_domain:
            return carrier.official_domain
    if competitors is not None:
        for entity in candidate.entities:
            competitor = competitors.find(entity)
            if competitor is not None:
                return competitor.official_domains[0]
    if zones is not None:
        for entity in candidate.entities:
            zone = zones.find(entity)
            if zone is not None and zone.official_domains:
                return zone.official_domains[0]
    for entity in candidate.entities:
        source = sources.find(entity)
        if source is not None:
            return source.domain
    return None


def build_verification_queries(
    candidate: CandidateEvent,
    *,
    carriers: CarriersConfig,
    sources: SourcesConfig,
    competitors: CompetitorsConfig | None = None,
    zones: EconomicZonesConfig | None = None,
    indicators: EconomicIndicatorsConfig | None = None,
    max_queries: int,
) -> tuple[str, ...]:
    """The searches to run for this candidate, most valuable first.

    Deterministic: the same candidate and configuration always produce the
    same queries, so a verification run can be reproduced from its artefacts.
    ``indicators`` changes nothing for a candidate that is not an indicator
    release.
    """
    if max_queries <= 0:
        return ()

    keywords = _keywords(candidate.headline)
    queries: list[str] = [keywords]

    release = candidate.release if indicators is not None else None
    if release is not None and indicators is not None:
        issuer = indicators.issuer(release.issuer_id)
        indicator = indicators.get(release.indicator_id)
        if issuer is not None:
            queries.append(f"site:{issuer.official_domains[0]} {keywords}")
        if len(candidate.sources) <= THIN_EVIDENCE_SOURCES and indicator is not None:
            queries.append(f"{indicator.name} {release.reference_period} latest")
        return tuple(list(dict.fromkeys(queries))[:max_queries])

    official = _official_domain(
        candidate, carriers=carriers, sources=sources, competitors=competitors, zones=zones
    )
    if official is not None:
        queries.append(f"site:{official} {keywords}")

    if len(candidate.sources) <= THIN_EVIDENCE_SOURCES:
        subject = candidate.entities[0] if candidate.entities else keywords
        queries.append(f"{subject} {candidate.event_type.replace('_', ' ').lower()} latest")

    deduplicated = list(dict.fromkeys(queries))
    return tuple(deduplicated[:max_queries])


class EvidenceGatherer:
    """Assembles the evidence packet for a candidate.

    A failing verification search is not fatal: the packet is still built
    from whatever was retrieved, and the verifier judges on thinner evidence
    (which is what MONITOR and REJECT exist for). Losing the whole candidate
    because one corroborating query timed out would be worse than verifying
    it cautiously.
    """

    def __init__(
        self,
        provider: SearchProvider,
        *,
        carriers: CarriersConfig,
        sources: SourcesConfig,
        config: VerificationConfig,
        competitors: CompetitorsConfig | None = None,
        corridors: CorridorsConfig | None = None,
        zones: EconomicZonesConfig | None = None,
        aliases: EntityAliasesConfig | None = None,
        indicators: EconomicIndicatorsConfig | None = None,
    ) -> None:
        self._provider = provider
        self._carriers = carriers
        self._sources = sources
        self._config = config
        self._competitors = competitors
        self._corridors = corridors
        self._zones = zones
        self._aliases = aliases
        self._indicators = indicators

    def gather(
        self, candidate: CandidateEvent, *, stories: Sequence[StoryEvent] = ()
    ) -> EvidencePacket:
        """Search for corroboration and shortlist prior stories."""
        queries = build_verification_queries(
            candidate,
            carriers=self._carriers,
            sources=self._sources,
            competitors=self._competitors,
            zones=self._zones,
            indicators=self._indicators,
            max_queries=self._config.max_searches_per_candidate,
        )

        results: list[SearchResult] = []
        for index, query in enumerate(queries):
            request = SearchRequest(query=query, max_results=self._config.max_results_per_search)
            query_id = f"verify:{candidate.candidate_id}:{index}"
            try:
                response = self._provider.search(request, query_id=query_id)
            except ProviderError as exc:
                logger.warning(
                    "verification search failed",
                    extra={"query_id": query_id, "error": str(exc)},
                )
                continue
            results.extend(response.results)

        return EvidencePacket(
            candidate=candidate,
            verification_results=tuple(results),
            shortlist=shortlist_stories(
                candidate,
                stories,
                limit=self._config.max_shortlist_stories,
                entity_key=competitor_entity_key(self._competitors, self._zones, self._aliases),
                corridor_key=corridor_key(self._corridors),
            ),
            queries_issued=queries,
        )
