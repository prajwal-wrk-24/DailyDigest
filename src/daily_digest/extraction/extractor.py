"""Convert normalised search results into validated candidate events.

Answers exactly one question per result: does this establish a concrete,
relevant development for this monitoring domain, and what is it? Never whether it is
new, a duplicate, material enough to publish, or worth tracking - those are
Milestone 4 questions this module cannot express (see ADR-0011). Nothing here
imports :mod:`daily_digest.ledger`.
"""

import time
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

from daily_digest.collection.dedup import deduplicate_results
from daily_digest.config.schema import (
    CompetitorsConfig,
    CorridorsConfig,
    EconomicIndicatorsConfig,
    EconomicZonesConfig,
    EventTypesConfig,
    MonitoringDomainConfig,
    SourcesConfig,
    StageModelConfig,
)
from daily_digest.extraction.context import build_input, load_instructions
from daily_digest.extraction.cost import estimate_cost_usd
from daily_digest.extraction.schema import (
    ExtractionOutcome,
    ReleaseExtractionOutcome,
    ReleaseOutcome,
    schema_for_event_types,
    schema_for_release,
)
from daily_digest.logging_setup import get_logger
from daily_digest.models.enums import CollectionMethod, SourceTier, SourceType
from daily_digest.models.events import CandidateEvent, Source
from daily_digest.models.extraction import ExtractionDecision, ExtractionError, ExtractionRunResult
from daily_digest.models.identifiers import new_candidate_id, new_research_run_id
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.release import (
    IndicatorFigure,
    IndicatorRelease,
    earlier_comparable,
    period_granularity,
    valid_reference_period,
)
from daily_digest.models.search import SearchQuery, SearchResult
from daily_digest.providers.errors import ProviderError
from daily_digest.providers.model import ModelProvider, ModelRequest

logger = get_logger(__name__)

EXTRACTION_STAGE = "candidate_extraction"


class ExtractionAssemblyError(Exception):
    """Raised when a valid ``ExtractionOutcome`` still cannot become a
    ``CandidateEvent`` - for instance no configured event type matched and the
    taxonomy has no fallback. Caught the same way a schema-validation failure
    is: reported per-result, never aborting the batch."""


def parse_possible_event_date(text: str | None) -> date | None:
    """Parse the model's ISO date text defensively.

    Mirrors ``BraveSearchProvider._parse_page_age``: absent or unparseable is
    simply unknown, never an error and never guessed at.
    """
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


class CandidateExtractor:
    """Extracts candidates from search results using a configured model.

    The same class for every monitoring domain. ``profile`` supplies what
    differs - the prompt file, the priority geographies and which intelligence
    domains' event types are offered - so Government & Regulation is never
    asked to choose a shipping type, nor Shipping a regulatory one, and each
    domain's own fallback type is the one substituted.

    One instance per run: loads the prompt and registries once, then handles
    many results. A failing result is recorded and the batch continues -
    the same resilience policy ``Collector`` already uses for queries.
    """

    def __init__(
        self,
        provider: ModelProvider,
        *,
        profile: MonitoringDomainConfig,
        event_types: EventTypesConfig,
        corridors: CorridorsConfig,
        sources: SourcesConfig,
        prompts_dir: Path | str,
        pricing: StageModelConfig | None = None,
        stage: str = EXTRACTION_STAGE,
        competitors: CompetitorsConfig | None = None,
        zones: EconomicZonesConfig | None = None,
        indicators: EconomicIndicatorsConfig | None = None,
    ) -> None:
        # indicators is given for Macroeconomic & Trade Releases only: it
        # switches on the release schema, context and assembly, and classifies
        # a configured issuer's own pages. Every other domain passes None and
        # sees exactly what it saw before (Milestone 5.7).
        #
        # event_types is the whole taxonomy, narrowed here to the profile's
        # intelligence domains. sources is every configured source, not just
        # this domain's, so a result from any known official domain gets its
        # configured tier rather than "unclassified". competitors and zones do
        # the same for a configured competitor's or economic zone's own domains.
        self._provider = provider
        self._event_types = event_types.for_domains(profile.intelligence_domains)
        self._corridors = corridors
        self._sources = sources
        self._competitor_domains = (
            competitors.official_domains() if competitors is not None else frozenset()
        )
        self._zone_domains = zones.official_domains() if zones is not None else frozenset()
        self._priority_geographies = profile.priority_geographies
        self._pricing = pricing
        self._stage = stage
        self._instructions = load_instructions(prompts_dir, profile.extraction_prompt)
        self._indicators = indicators
        self._outcome_model: type[ExtractionOutcome] = ExtractionOutcome
        self._json_schema = schema_for_event_types(tuple(self._event_types.ids()))
        if indicators is not None:
            self._outcome_model = ReleaseExtractionOutcome
            self._json_schema = schema_for_release(
                tuple(self._event_types.ids()),
                indicator_ids=tuple(i.id for i in indicators.indicators),
                issuer_ids=tuple(i.id for i in indicators.issuers),
                measure_ids=indicators.measure_ids(),
            )

    def extract_one(
        self, result: SearchResult, *, query: SearchQuery | None = None
    ) -> tuple[ExtractionDecision, ProviderUsage]:
        """Extract a decision from one result.

        Returns the decision and the usage for *this one call* - callers
        processing many results aggregate usage themselves (see
        ``extract_all``).

        Raises:
            ProviderError: the model call itself failed (auth, rate limit,
                transient, or malformed/refused response).
            ExtractionAssemblyError: the model produced a well-formed
                decision that still cannot become a valid candidate.
        """
        input_text = build_input(
            result,
            query=query,
            event_types=self._event_types,
            corridors=self._corridors,
            priority_geographies=self._priority_geographies,
            indicators=self._indicators,
        )
        request = ModelRequest(instructions=self._instructions, input=input_text)
        response = self._provider.generate(
            request,
            response_model=self._outcome_model,
            call_id=result.query_id,
            json_schema=self._json_schema,
        )
        outcome = response.parsed

        usage = ProviderUsage(
            run_id=new_research_run_id(),
            provider=response.provider,
            model=response.model,
            stage=self._stage,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cached_tokens=response.cached_tokens,
            model_calls=1,
            retry_count=response.retry_count,
            duration_seconds=response.elapsed_seconds,
            estimated_cost_usd=self._estimate_cost(response.input_tokens, response.output_tokens),
        )

        if not outcome.is_candidate:
            return ExtractionDecision(query_id=result.query_id, is_candidate=False), usage

        candidate, used_fallback = self._assemble_candidate(outcome, result)
        decision = ExtractionDecision(
            query_id=result.query_id,
            is_candidate=True,
            candidate=candidate,
            used_fallback_event_type=used_fallback,
        )
        return decision, usage

    def extract_all(
        self, results: tuple[SearchResult, ...], *, queries: tuple[SearchQuery, ...] = ()
    ) -> ExtractionRunResult:
        """Extract decisions for many results, continuing past failures.

        A page returned by several queries is extracted once: hits are first
        collapsed by canonical URL, and the repeats' queries are recorded on
        the kept hit's decision (``duplicate_origins``) rather than lost.
        """
        unique = deduplicate_results(results)
        by_id = {query.query_id: query for query in queries}
        run_id = new_research_run_id()
        started = time.monotonic()

        decisions: list[ExtractionDecision] = []
        errors: list[ExtractionError] = []
        input_tokens = output_tokens = cached_tokens = 0
        retry_count = model_calls = 0
        model_used: str | None = None

        for result, duplicate_origins in unique:
            try:
                decision, usage = self.extract_one(result, query=by_id.get(result.query_id))
            except ProviderError as exc:
                errors.append(
                    ExtractionError(
                        query_id=result.query_id,
                        error_type=type(exc).__name__,
                        message=str(exc),
                    )
                )
                logger.warning(
                    "extraction call failed",
                    extra={"query_id": result.query_id, "error": str(exc)},
                )
                continue
            except (ExtractionAssemblyError, ValidationError) as exc:
                errors.append(
                    ExtractionError(
                        query_id=result.query_id,
                        error_type=type(exc).__name__,
                        message=str(exc),
                    )
                )
                logger.warning(
                    "extraction produced an invalid candidate",
                    extra={"query_id": result.query_id, "error": str(exc)},
                )
                continue

            if duplicate_origins:
                decision = decision.model_copy(update={"duplicate_origins": duplicate_origins})
            decisions.append(decision)
            input_tokens += usage.input_tokens
            output_tokens += usage.output_tokens
            cached_tokens += usage.cached_tokens
            retry_count += usage.retry_count
            model_calls += usage.model_calls
            model_used = model_used or usage.model

        return ExtractionRunResult(
            run_id=run_id,
            decisions=tuple(decisions),
            errors=tuple(errors),
            duplicate_results=len(results) - len(unique),
            usage=ProviderUsage(
                run_id=run_id,
                provider=self._provider.name,
                model=model_used,
                stage=self._stage,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                model_calls=model_calls,
                retry_count=retry_count,
                duration_seconds=time.monotonic() - started,
                estimated_cost_usd=self._estimate_cost(input_tokens, output_tokens),
            ),
        )

    # ------------------------------------------------------------------

    def _estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        return estimate_cost_usd(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            input_price_per_million_tokens=(
                self._pricing.input_price_per_million_tokens if self._pricing else None
            ),
            output_price_per_million_tokens=(
                self._pricing.output_price_per_million_tokens if self._pricing else None
            ),
        )

    def _resolve_event_type(self, raw: str | None) -> tuple[str, bool]:
        """The configured event type to use, and whether it is a fallback
        substitution.

        Raises:
            ExtractionAssemblyError: neither the model's choice nor a
                configured fallback is usable.
        """
        if raw is not None and self._event_types.is_known(raw):
            return raw, False

        fallback = self._event_types.fallback()
        if fallback is not None:
            return fallback.id, True

        raise ExtractionAssemblyError(
            f"event type {raw!r} is not configured, and the taxonomy has no fallback"
        )

    def _classify_source(self, url: str) -> tuple[SourceTier, SourceType]:
        """Tier and type for a retrieved URL.

        Matched against the configured mandatory sources when the domain is
        one of them, then a configured competitor's or economic zone's own
        domains (first-party: what the company or zone itself published); otherwise an honest
        "unclassified" default. This is not
        inventing a fact - it is declaring that we have no stronger
        classification for an arbitrary web result, the same spirit as
        Brave's own hostname fallback for a missing publisher name.
        """
        host = urlsplit(url).hostname
        if host:
            host = host.removeprefix("www.")
            for configured in self._sources.mandatory:
                if configured.domain == host:
                    return configured.tier, configured.source_type
            if host in self._competitor_domains or host in self._zone_domains:
                return SourceTier.TIER_1, SourceType.COMPANY_NEWSROOM
            issuer = self._indicators.classify(host) if self._indicators is not None else None
            if issuer is not None:
                return issuer.tier, issuer.source_type
        return SourceTier.TIER_3, SourceType.OTHER

    def _assemble_candidate(
        self, outcome: ExtractionOutcome, result: SearchResult
    ) -> tuple[CandidateEvent, bool]:
        """Combine the model's decision with deterministic, app-owned fields.

        Raises:
            ExtractionAssemblyError: no usable event type.
            pydantic.ValidationError: the assembled object is not a valid
                ``CandidateEvent`` - caught by the caller as a schema failure,
                per instruction 10's second validation stage.
        """
        event_type_id, used_fallback = self._resolve_event_type(outcome.event_type)
        definition = self._event_types.get(event_type_id)
        assert definition is not None  # guaranteed by _resolve_event_type

        tier, source_type = self._classify_source(str(result.url))
        source = Source(
            url=result.url,
            title=result.title,
            publisher=result.publisher or "Unknown",
            publication_date=result.publication_date,
            tier=tier,
            source_type=source_type,
            retrieved_at=result.retrieved_at,
        )

        release = None
        if self._indicators is not None:
            release = self._assemble_release(outcome, event_type_id)

        candidate = CandidateEvent(
            candidate_id=new_candidate_id(),
            headline=outcome.headline or "",
            summary=outcome.summary or "",
            publication_date=result.publication_date,
            possible_event_date=parse_possible_event_date(outcome.possible_event_date),
            entities=outcome.entities,
            countries=outcome.countries,
            business_lines=outcome.business_lines,
            intelligence_domain=definition.domain,
            event_type=event_type_id,
            corridors=outcome.corridors,
            sources=(source,),
            reason_for_candidate=outcome.reason_for_candidate or "",
            collection_method=CollectionMethod.SEARCH,
            release=release,
        )
        return candidate, used_fallback

    def _assemble_release(self, outcome: ExtractionOutcome, event_type_id: str) -> IndicatorRelease:
        """Resolve the model's release reading against the registry.

        Every id must be configured and belong together: the issuer and
        measures to the indicator, the stage (the event type's configured
        release kind) to the indicator's stages, the reference period to its
        granularities. A mismatch is a model error, reported per result -
        never quietly corrected. A stated previous period that is malformed
        or not an earlier period of the same granularity is unknown, exactly
        as an unparseable date is; the stated value is kept.

        Raises:
            ExtractionAssemblyError: the release facts are missing or do not
                fit the registry.
        """
        assert self._indicators is not None
        reading = outcome.release if isinstance(outcome, ReleaseExtractionOutcome) else None
        if reading is None:
            raise ExtractionAssemblyError("a release candidate needs its release facts")
        kind = self._event_types.get(event_type_id)
        if kind is None or kind.release_kind is None:
            raise ExtractionAssemblyError(f"event type {event_type_id!r} names no release stage")
        indicator = self._indicators.get(reading.indicator)
        if indicator is None:
            raise ExtractionAssemblyError(f"indicator {reading.indicator!r} is not configured")
        problems = self._release_problems(reading, indicator.id)
        if kind.release_kind not in indicator.release_kinds:
            problems.append(f"{indicator.id} has no {kind.release_kind} stage")
        if problems:
            raise ExtractionAssemblyError("; ".join(problems))
        figures = tuple(
            IndicatorFigure(
                measure=figure.measure,
                value=figure.value,
                previous_value=figure.previous_value,
                previous_period=(
                    figure.previous_period
                    if figure.previous_period is not None
                    and earlier_comparable(figure.previous_period, reading.reference_period)
                    else None
                ),
            )
            for figure in reading.figures
        )
        return IndicatorRelease(
            indicator_id=indicator.id,
            reference_period=reading.reference_period,
            kind=kind.release_kind,
            issuer_id=reading.issuer,
            figures=figures,
        )

    def _release_problems(self, reading: ReleaseOutcome, indicator_id: str) -> list[str]:
        """Every way the reading does not fit its indicator's configuration."""
        assert self._indicators is not None
        indicator = self._indicators.get(indicator_id)
        assert indicator is not None
        problems: list[str] = []
        if reading.issuer not in indicator.issuers:
            problems.append(f"issuer {reading.issuer!r} is not configured for {indicator.id}")
        period = reading.reference_period
        if not valid_reference_period(period):
            problems.append(f"reference period {period!r} is not valid")
        elif period_granularity(period) not in indicator.periods:
            problems.append(f"{indicator.id} is not published by {period_granularity(period)}")
        problems += [
            f"measure {figure.measure!r} is not configured for {indicator.id}"
            for figure in reading.figures
            if indicator.measure(figure.measure) is None
        ]
        return problems
