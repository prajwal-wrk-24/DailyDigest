"""Brave vs Exa shadow evaluation (Milestone 5.2).

Answers one question: given the same intelligence query and the same time
window, does Exa produce better *downstream* intelligence than Brave? The search
provider is the only independent variable::

    same configured query ──► Brave ──┐      ┌──► same Luna extraction
                          └─► Exa ────┴─ kept separate ─┤
                                                        └──► same bounded Sol
                                                             verification
                                                             (Brave evidence)

Nothing is merged, ranked across providers, blended or routed: each provider's
results are extracted and verified on their own, and only the *metrics* are put
side by side. Production is untouched - Brave stays the collection default and
nothing here writes the Story Ledger (this module does not import it).

Held constant so the comparison measures discovery and nothing else:

* **One pinned run window.** ``RUN_NOW`` is fixed when the run starts; Exa's
  ``startPublishedDate`` and every inside/outside-window classification count
  back from it, inclusively by date, so a result dated exactly
  ``freshness_days`` ago is inside. Brave's ``pw`` is relative to Brave's own
  clock - the one asymmetry that cannot be removed.
* **The same query text** for thematic queries, taken from the configured query
  set rather than an experimental universe.
* **The same extractor, verifier, prompts, models and materiality.**
* **Brave verification evidence for both arms**, because production
  verification uses Brave; otherwise an Exa candidate would also be verified on
  Exa evidence and two variables would move at once.
* **No prior stories**: the canonical ledger is empty, and this measures
  discovery, not historical matching.

Undated results are never given a date. Dates are page-date metadata, not
evidence of when a development happened (``docs/architecture.md`` 7.1a).

    export BRAVE_SEARCH_API_KEY=... EXA_API_KEY=... OPENAI_API_KEY=...
    python -m daily_digest.verification.shadow
"""

import argparse
import json
import sys
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import urlsplit

from pydantic import ValidationError

from daily_digest.collection.queries import build_domain_queries
from daily_digest.config import (
    CarriersConfig,
    CompetitorsConfig,
    CorridorsConfig,
    EconomicZonesConfig,
    EntityAliasesConfig,
    EventTypesConfig,
    MaterialityConfig,
    MonitoringDomainsConfig,
    Settings,
    SourcesConfig,
    StageModelConfig,
    VerificationConfig,
    load_app_config,
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_zones_config,
    load_entity_aliases_config,
    load_event_types_config,
    load_materiality_config,
    load_models_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.extraction.extractor import (
    EXTRACTION_STAGE,
    CandidateExtractor,
    ExtractionAssemblyError,
)
from daily_digest.logging_setup import configure_logging
from daily_digest.models.enums import MonitoringDomain, QueryKind, VerificationDecision
from daily_digest.models.events import CandidateEvent, VerifiedEvent
from daily_digest.models.search import SearchResult
from daily_digest.providers.base import SearchProvider, SearchRequest
from daily_digest.providers.errors import ProviderError, ProviderNotConfiguredError
from daily_digest.providers.factory import build_search_provider
from daily_digest.providers.model import ModelProvider
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.verification.evidence import EvidenceGatherer
from daily_digest.verification.verifier import (
    VERIFICATION_STAGE,
    CandidateVerifier,
    SemanticValidationError,
)

ProviderName = Literal["brave", "exa"]
PROVIDERS: Final[tuple[ProviderName, ...]] = ("brave", "exa")

Suite = Literal[
    "SHIPPING_MARITIME",
    "GOVERNMENT_REGULATION",
    "COMPETITORS_INFRASTRUCTURE",
    "TRADE_CORRIDORS",
    "ECONOMIC_ZONES_INDUSTRIAL_CITIES",
    "LOGISTICS",
    "OFFICIAL_SOURCES",
]
DiscoverySuite = Literal[
    "SHIPPING_MARITIME",
    "GOVERNMENT_REGULATION",
    "COMPETITORS_INFRASTRUCTURE",
    "TRADE_CORRIDORS",
    "ECONOMIC_ZONES_INDUSTRIAL_CITIES",
    "LOGISTICS",
]
DISCOVERY_SUITES: Final[tuple[DiscoverySuite, ...]] = (
    "SHIPPING_MARITIME",
    "GOVERNMENT_REGULATION",
)
"""The default suites: the Milestone 5.2 comparison, so it stays reproducible."""

SHIPPING_QUERY_IDS: Final = (
    "theme:service-change",
    "theme:jebel-ali-port",
    "corridor:red-sea-suez",
    "theme:insurance-risk",
    "theme:surcharge",
    "theme:fleet-capacity",
)
"""Carrier service changes, Jebel Ali port calls, Red Sea/Suez disruption,
war-risk, surcharges and capacity/network - all configured queries."""

GOVERNMENT_REGULATION_QUERY_IDS: Final = (
    "theme:customs-rules",
    "theme:tariffs-trade-measures",
    "theme:foreign-investment",
    "theme:free-economic-zones",
    "theme:logistics-maritime-regulation",
    "theme:sanctions",
    "theme:implementation-dates",
)

COMPETITORS_INFRASTRUCTURE_QUERY_IDS: Final = (
    "competitor:ad-ports-group",
    "competitor:psa-international",
    "competitor:hutchison-ports",
    "competitor:ictsi",
    "competitor:apm-terminals",
    "competitor:cosco-shipping-ports",
)
"""The Milestone 5.3 entity-heavy sub-test: six configured competitor
queries, each a name-and-alias search."""

TRADE_CORRIDORS_QUERY_IDS: Final = (
    "corridor:middle-corridor",
    "corridor:iraq-development-road",
    "corridor:india-middle-east-europe-economic-corridor",
    "theme:rail-sea-intermodal",
    "theme:red-sea-land-bridge",
)
"""The Milestone 5.4 corridor sub-test: three name-and-alias corridor queries
and two semantically broad themes, where a neural index might differ most."""

ECONOMIC_ZONES_QUERY_IDS: Final = (
    "zone:khalifa-economic-zones-abu-dhabi",
    "zone:sohar-freezone",
    "zone:saudi-authority-for-industrial-cities-and-technology-zones",
    "theme:gcc-zone-expansion",
    "theme:anchor-tenant",
)
"""The Milestone 5.5 zone sub-test: three name-and-alias zone queries and two
broad themes, where official zone pages and neural discovery might differ."""

LOGISTICS_QUERY_IDS: Final = (
    "competitor:dhl-group",
    "competitor:kuehne-nagel",
    "competitor:aramex",
    "theme:contract-logistics",
    "theme:cold-chain",
)
"""The Milestone 5.6 logistics sub-test: three name-and-alias company queries,
where first-party newsrooms matter, and two broad themes."""

QUERY_IDS: Final[dict[DiscoverySuite, tuple[str, ...]]] = {
    "SHIPPING_MARITIME": SHIPPING_QUERY_IDS,
    "GOVERNMENT_REGULATION": GOVERNMENT_REGULATION_QUERY_IDS,
    "COMPETITORS_INFRASTRUCTURE": COMPETITORS_INFRASTRUCTURE_QUERY_IDS,
    "TRADE_CORRIDORS": TRADE_CORRIDORS_QUERY_IDS,
    "ECONOMIC_ZONES_INDUSTRIAL_CITIES": ECONOMIC_ZONES_QUERY_IDS,
    "LOGISTICS": LOGISTICS_QUERY_IDS,
}

OFFICIAL_SOURCE_DOMAINS: Final = (
    "wam.ae",
    "dubaicustoms.gov.ae",
    "moet.gov.ae",
    "zatca.gov.sa",
    "spa.gov.sa",
    "mawani.gov.sa",
)
"""The official-source sub-test: Brave keeps its production ``site:`` sweep,
Exa gets the same terms with ``include_domains`` instead."""

USEFUL_DECISIONS: Final = frozenset(
    {VerificationDecision.NEW, VerificationDecision.UPDATE, VerificationDecision.MONITOR}
)
"""A "useful verified development" for this comparison: something the verifier
judged a real development to act on or follow. Report eligibility is reported
separately, and the full decision distribution is always shown."""

MATCH_OVERLAP: Final = 0.5
REVIEW_OVERLAP: Final = 0.3
"""Headline significant-word overlap (Jaccard) at which two candidates count
as the same development, and below which but above ``REVIEW_OVERLAP`` a pair
is flagged for manual review instead of being counted either way."""

_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "its",
        "new", "of", "on", "or", "the", "to", "with", "after", "over", "amid",
    }
)  # fmt: skip


# --- the plan and the window -------------------------------------------------


@dataclass(frozen=True)
class ShadowWindow:
    """One pinned window for the whole run."""

    run_now: datetime
    freshness_days: int

    @property
    def start(self) -> datetime:
        return self.run_now - timedelta(days=self.freshness_days)

    def classify(self, published: date | None) -> Literal["inside", "outside", "undated"]:
        """Inside is inclusive by date: a page dated exactly ``freshness_days``
        before the run day is inside, which is the boundary a clock-time
        comparison gets wrong. Undated is never guessed at."""
        if published is None:
            return "undated"
        return "inside" if published >= self.start.date() else "outside"


@dataclass(frozen=True)
class ShadowQuery:
    """One query, as each provider will be asked it."""

    suite: Suite
    domain: MonitoringDomain
    query_id: str
    requests: dict[ProviderName, SearchRequest]
    target_domain: str | None = None
    """For the official-source sub-test: the source being checked."""


def build_shadow_plan(
    *,
    domains: MonitoringDomainsConfig,
    sources: SourcesConfig,
    carriers: CarriersConfig,
    corridors: CorridorsConfig,
    freshness_days: int,
    max_results: int,
    include_official: bool = True,
    competitors: CompetitorsConfig | None = None,
    zones: EconomicZonesConfig | None = None,
    suites: Sequence[DiscoverySuite] = DISCOVERY_SUITES,
) -> tuple[ShadowQuery, ...]:
    """The controlled query subset, built from the configured query sets.

    Thematic queries go to both providers verbatim. For the official-source
    sub-test Brave gets its production ``site:`` sweep and Exa gets the sweep
    terms with ``include_domains`` - the capability being tested.

    Raises:
        KeyError: a named query or source is no longer configured.
    """
    plan: list[ShadowQuery] = []
    for suite in suites:
        domain = MonitoringDomain(suite)
        configured = {
            query.query_id: query
            for query in build_domain_queries(
                domain,
                domains=domains,
                sources=sources,
                carriers=carriers,
                corridors=corridors,
                competitors=competitors,
                zones=zones,
            )
        }
        for query_id in QUERY_IDS[suite]:
            text = configured[query_id].text
            request = SearchRequest(
                query=text, max_results=max_results, freshness_days=freshness_days
            )
            plan.append(
                ShadowQuery(
                    suite=domain.value,
                    domain=domain,
                    query_id=query_id,
                    requests={"brave": request, "exa": request},
                )
            )

    if include_official:
        profile = domains.get(MonitoringDomain.GOVERNMENT_REGULATION)
        terms = profile.source_sweep_terms or ""
        configured = {
            query.subject or query.query_id: query
            for query in build_domain_queries(
                MonitoringDomain.GOVERNMENT_REGULATION,
                domains=domains,
                sources=sources,
                carriers=carriers,
                corridors=corridors,
            )
            if query.kind is QueryKind.MANDATORY_SOURCE
        }
        for source_domain in OFFICIAL_SOURCE_DOMAINS:
            sweep = configured[source_domain]
            plan.append(
                ShadowQuery(
                    suite="OFFICIAL_SOURCES",
                    domain=MonitoringDomain.GOVERNMENT_REGULATION,
                    query_id=sweep.query_id,
                    target_domain=source_domain,
                    requests={
                        "brave": SearchRequest(
                            query=sweep.text,
                            max_results=max_results,
                            freshness_days=freshness_days,
                        ),
                        "exa": SearchRequest(
                            query=terms or source_domain,
                            max_results=max_results,
                            freshness_days=freshness_days,
                            include_domains=(source_domain,),
                        ),
                    },
                )
            )
    return tuple(plan)


# --- what happened, per provider ---------------------------------------------


@dataclass
class QueryRun:
    """One query through one provider."""

    provider: ProviderName
    query: ShadowQuery
    results: tuple[SearchResult, ...] = ()
    error: str | None = None
    elapsed_seconds: float = 0.0
    retries: int = 0
    reported_cost_usd: float | None = None


@dataclass
class ExtractionRecord:
    """One unique result through Luna."""

    provider: ProviderName
    suite: Suite
    url: str
    candidate: CandidateEvent | None = None
    error: str | None = None


@dataclass
class VerificationRecord:
    """One candidate through Sol."""

    provider: ProviderName
    suite: Suite
    candidate: CandidateEvent
    verified: VerifiedEvent | None = None
    error: str | None = None
    model_calls: int = 0


@dataclass
class ModelUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    seconds: float = 0.0


@dataclass
class ShadowRun:
    """Everything one shadow run produced, kept separate per provider."""

    window: ShadowWindow
    queries: list[QueryRun] = field(default_factory=list)
    extractions: list[ExtractionRecord] = field(default_factory=list)
    verifications: list[VerificationRecord] = field(default_factory=list)
    luna: dict[ProviderName, ModelUsage] = field(
        default_factory=lambda: {name: ModelUsage() for name in PROVIDERS}
    )
    sol: dict[ProviderName, ModelUsage] = field(
        default_factory=lambda: {name: ModelUsage() for name in PROVIDERS}
    )
    evidence_searches: dict[ProviderName, int] = field(
        default_factory=lambda: {name: 0 for name in PROVIDERS}
    )


# --- deterministic helpers ----------------------------------------------------


def host_of(url: str) -> str:
    """Lower-case hostname without ``www.``, or the URL itself if it has none."""
    host = urlsplit(url).hostname
    return host.removeprefix("www.") if host else url


def normalise_url(url: str) -> str:
    """Scheme-, ``www``-, query- and trailing-slash-insensitive URL key."""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}".lower()


def is_first_party(host: str, first_party_domains: Iterable[str]) -> bool:
    """Whether ``host`` is a configured first-party domain or a subdomain of one.

    Deterministic: the configured official sources and carrier newsrooms are the
    whole definition. No model decides what counts as first-party."""
    return any(host == domain or host.endswith(f".{domain}") for domain in first_party_domains)


def first_party_domains(
    sources: SourcesConfig,
    carriers: CarriersConfig,
    competitors: CompetitorsConfig | None = None,
    zones: EconomicZonesConfig | None = None,
) -> frozenset[str]:
    """Every configured official source domain, carrier newsroom domain,
    competitor domain and economic-zone domain, excluding general media, which
    is configured as a source but is not first-party for anything it reports."""
    official = {
        source.domain for source in sources.mandatory if source.source_type.value != "NEWS_MEDIA"
    }
    newsrooms = {
        carrier.official_domain for carrier in carriers.carriers if carrier.official_domain
    }
    companies = competitors.official_domains() if competitors is not None else frozenset()
    zone_sites = zones.official_domains() if zones is not None else frozenset()
    return frozenset(official | newsrooms | companies | zone_sites)


def significant_words(text: str) -> frozenset[str]:
    cleaned = "".join(char.lower() if char.isalnum() else " " for char in text)
    return frozenset(w for w in cleaned.split() if len(w) > 2 and w not in _STOPWORDS)


def headline_overlap(left: str, right: str) -> float:
    a, b = significant_words(left), significant_words(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _share(count: int, total: int) -> float | None:
    return None if total == 0 else count / total


# --- metrics ------------------------------------------------------------------


def retrieval_metrics(
    runs: Sequence[QueryRun], *, window: ShadowWindow, first_party: frozenset[str]
) -> dict[str, Any]:
    """Retrieval, concentration and first-party metrics for one provider's runs."""
    results = [result for run in runs for result in run.results]
    classes = Counter(window.classify(result.publication_date) for result in results)
    hosts = Counter(host_of(str(result.url)) for result in results)
    total = len(results)
    urls = [normalise_url(str(result.url)) for result in results]
    top = hosts.most_common(3)
    first_party_count = sum(
        count for host, count in hosts.items() if is_first_party(host, first_party)
    )
    succeeded = [run for run in runs if run.error is None]
    costs = [run.reported_cost_usd for run in runs if run.reported_cost_usd is not None]
    return {
        "queries_executed": len(runs),
        "successful_queries": len(succeeded),
        "errors": [f"{run.query.query_id}: {run.error}" for run in runs if run.error],
        "search_requests": len(runs) + sum(run.retries for run in runs),
        "total_results": total,
        "dated_results": total - classes["undated"],
        "undated_results": classes["undated"],
        "inside_window": classes["inside"],
        "outside_window": classes["outside"],
        "unique_urls": len(set(urls)),
        "repeated_urls": total - len(set(urls)),
        "unique_domains": len(hosts),
        "average_results_per_query": (total / len(succeeded)) if succeeded else None,
        "latency_seconds_total": round(sum(run.elapsed_seconds for run in runs), 2),
        "latency_seconds_mean": (
            round(sum(run.elapsed_seconds for run in succeeded) / len(succeeded), 2)
            if succeeded
            else None
        ),
        "top_domains": [{"domain": host, "results": count} for host, count in top],
        "top_domain_share": _share(top[0][1], total) if top else None,
        "top3_domain_share": _share(sum(count for _, count in top), total) if top else None,
        "first_party_results": first_party_count,
        "first_party_share": _share(first_party_count, total),
        "provider_reported_cost_usd": round(sum(costs), 4) if costs else None,
    }


def official_source_metrics(runs: Sequence[QueryRun], *, window: ShadowWindow) -> dict[str, Any]:
    """Per official source: results, dates, current results and precision -
    the share of results actually on the targeted domain (or its subdomains)."""
    rows: dict[str, Any] = {}
    for run in runs:
        target = run.query.target_domain or ""
        on_target = sum(
            1 for r in run.results if is_first_party(host_of(str(r.url)), frozenset({target}))
        )
        classes = Counter(window.classify(r.publication_date) for r in run.results)
        rows[target] = {
            "results": len(run.results),
            "dated": len(run.results) - classes["undated"],
            "inside_window": classes["inside"],
            "outside_window": classes["outside"],
            "undated": classes["undated"],
            "on_target": on_target,
            "first_party_precision": _share(on_target, len(run.results)),
            "error": run.error,
        }
    return rows


def extraction_metrics(records: Sequence[ExtractionRecord], *, results: int) -> dict[str, Any]:
    candidates = sum(1 for r in records if r.candidate is not None)
    errors = sum(1 for r in records if r.error is not None)
    return {
        "luna_calls": len(records),
        "unique_results_extracted": len(records),
        "candidates": candidates,
        "candidates_per_10_results": None if results == 0 else round(10 * candidates / results, 2),
        "no_candidate_results": len(records) - candidates - errors,
        "extraction_errors": errors,
    }


def verification_metrics(records: Sequence[VerificationRecord], *, results: int) -> dict[str, Any]:
    verdicts = [r.verified for r in records if r.verified is not None]
    decisions = Counter(v.decision.value for v in verdicts)
    useful = [v for v in verdicts if v.decision in USEFUL_DECISIONS]
    sol_calls = sum(r.model_calls for r in records)
    return {
        "candidates_verified": len(records),
        "sol_calls": sol_calls,
        "repair_attempts": sum(max(r.model_calls - 1, 0) for r in records),
        "errors": sum(1 for r in records if r.error is not None),
        "decisions": {d.value: decisions.get(d.value, 0) for d in VerificationDecision},
        "report_eligible": sum(1 for v in verdicts if v.report_eligible),
        "trackable": sum(1 for v in verdicts if v.should_track),
        "useful_developments": len(useful),
        "useful_report_eligible": sum(1 for v in useful if v.report_eligible),
        "useful_per_search_result": _share(len(useful), results),
        "useful_per_sol_call": _share(len(useful), sol_calls),
    }


@dataclass(frozen=True)
class UniqueFinding:
    provider: ProviderName
    headline: str
    url: str
    decision: str
    report_eligible: bool
    bucket: Literal["both", "only", "review"]
    matched_headline: str | None = None
    overlap: float | None = None


def provider_unique_findings(
    useful: Sequence[VerifiedEvent],
    *,
    provider: ProviderName,
    other_candidates: Sequence[CandidateEvent],
    other_useful_ids: frozenset[str],
) -> list[UniqueFinding]:
    """Classify each useful development against everything the other provider
    extracted.

    ``both``: the same URL, or a headline overlap of at least ``MATCH_OVERLAP``,
    with a candidate the other provider's verification *also* judged useful.
    ``only``: nothing the other provider extracted resembles it at all.
    ``review``: everything in between - a weak headline match, or a match the
    other side extracted but did not verify or did not judge useful. These are
    the uncertain cases, left for a person rather than counted either way.
    """
    findings: list[UniqueFinding] = []
    for event in useful:
        candidate = event.candidate
        url = str(candidate.sources[0].url)
        key = normalise_url(url)
        best: tuple[float, CandidateEvent] | None = None
        for other in other_candidates:
            score = (
                1.0
                if normalise_url(str(other.sources[0].url)) == key
                else headline_overlap(candidate.headline, other.headline)
            )
            if best is None or score > best[0]:
                best = (score, other)

        bucket: Literal["both", "only", "review"] = "only"
        if best is not None and best[0] >= MATCH_OVERLAP:
            bucket = "both" if best[1].candidate_id in other_useful_ids else "review"
        elif best is not None and best[0] >= REVIEW_OVERLAP:
            bucket = "review"
        findings.append(
            UniqueFinding(
                provider=provider,
                headline=candidate.headline,
                url=url,
                decision=event.decision.value,
                report_eligible=event.report_eligible,
                bucket=bucket,
                matched_headline=best[1].headline if best and bucket != "only" else None,
                overlap=round(best[0], 2) if best and bucket != "only" else None,
            )
        )
    return findings


# --- running it ---------------------------------------------------------------


@dataclass(frozen=True)
class ShadowConfig:
    """The static configuration a run needs, loaded once."""

    domains: MonitoringDomainsConfig
    sources: SourcesConfig
    carriers: CarriersConfig
    corridors: CorridorsConfig
    event_types: EventTypesConfig
    materiality: MaterialityConfig
    verification: VerificationConfig
    prompts_dir: Path
    extraction_stage: StageModelConfig
    verification_stage: StageModelConfig
    competitors: CompetitorsConfig | None = None
    zones: EconomicZonesConfig | None = None
    aliases: EntityAliasesConfig | None = None


def run_shadow(
    plan: Sequence[ShadowQuery],
    *,
    window: ShadowWindow,
    search: dict[ProviderName, SearchProvider],
    evidence_search: SearchProvider,
    extraction_model: ModelProvider,
    verification_model: ModelProvider,
    config: ShadowConfig,
    max_verify: int,
) -> ShadowRun:
    """Search, extract and verify - separately per provider, same everything else."""
    run = ShadowRun(window=window)

    for query in plan:
        for provider in PROVIDERS:
            record = QueryRun(provider=provider, query=query)
            started = time.monotonic()
            try:
                response = search[provider].search(
                    query.requests[provider], query_id=query.query_id
                )
            except ProviderError as exc:
                record.error = f"{type(exc).__name__}: {exc}"
            else:
                record.results = response.results
                record.retries = response.retry_count
                record.reported_cost_usd = response.reported_cost_usd
            record.elapsed_seconds = time.monotonic() - started
            run.queries.append(record)

    extractors = {
        domain: CandidateExtractor(
            extraction_model,
            profile=config.domains.get(domain),
            event_types=config.event_types,
            corridors=config.corridors.for_domain(domain),
            sources=config.sources,
            prompts_dir=config.prompts_dir,
            pricing=config.extraction_stage,
            competitors=config.competitors,
            zones=config.zones,
        )
        for domain in MonitoringDomain
    }
    seen: set[tuple[ProviderName, Suite, str]] = set()
    for query_run in run.queries:
        extractor = extractors[query_run.query.domain]
        for result in query_run.results:
            key = (query_run.provider, query_run.query.suite, normalise_url(str(result.url)))
            if key in seen:
                continue
            seen.add(key)
            record_x = ExtractionRecord(
                provider=query_run.provider, suite=query_run.query.suite, url=str(result.url)
            )
            usage = run.luna[query_run.provider]
            try:
                decision, call = extractor.extract_one(result)
            except (ProviderError, ExtractionAssemblyError, ValidationError) as exc:
                record_x.error = f"{type(exc).__name__}: {exc}"
                usage.calls += 1
            else:
                record_x.candidate = decision.candidate
                usage.calls += call.model_calls
                usage.input_tokens += call.input_tokens
                usage.output_tokens += call.output_tokens
                usage.cached_tokens += call.cached_tokens
                usage.seconds += call.duration_seconds
            run.extractions.append(record_x)

    counting = _CountingSearch(evidence_search)
    gatherer = EvidenceGatherer(
        counting,
        carriers=config.carriers,
        sources=config.sources,
        config=config.verification,
        competitors=config.competitors,
        corridors=config.corridors,
        zones=config.zones,
        aliases=config.aliases,
    )
    verifiers = {
        domain: CandidateVerifier(
            verification_model,
            event_types=config.event_types,
            guidance=config.materiality.for_domain(domain),
            domain_label=config.domains.get(domain).label,
            prompts_dir=config.prompts_dir,
            pricing=config.verification_stage,
        )
        for domain in MonitoringDomain
    }
    for suite in _discovery_suites(query.suite for query in plan):
        domain = MonitoringDomain(suite)
        for provider in PROVIDERS:
            chosen = [
                r.candidate
                for r in run.extractions
                if r.provider == provider and r.suite == suite and r.candidate is not None
            ][:max_verify]
            for candidate in chosen:
                before = counting.calls
                record_v = VerificationRecord(provider=provider, suite=suite, candidate=candidate)
                usage = run.sol[provider]
                try:
                    packet = gatherer.gather(candidate, stories=())
                    verified, call = verifiers[domain].verify_one(packet)
                except SemanticValidationError as exc:
                    record_v.error = f"semantic: {exc}"
                    record_v.model_calls = 2
                except (ProviderError, ValidationError) as exc:
                    record_v.error = f"{type(exc).__name__}: {exc}"
                    record_v.model_calls = 1
                else:
                    record_v.verified = verified
                    record_v.model_calls = call.model_calls
                    usage.input_tokens += call.input_tokens
                    usage.output_tokens += call.output_tokens
                    usage.cached_tokens += call.cached_tokens
                    usage.reasoning_tokens += call.reasoning_tokens
                    usage.seconds += call.duration_seconds
                usage.calls += record_v.model_calls
                run.evidence_searches[provider] += counting.calls - before
                run.verifications.append(record_v)
    return run


class _CountingSearch(SearchProvider):
    """Counts evidence searches per arm without changing what is searched."""

    def __init__(self, inner: SearchProvider) -> None:
        self.name = inner.name
        self._inner = inner
        self.calls = 0

    def search(self, request: SearchRequest, *, query_id: str) -> Any:
        self.calls += 1
        return self._inner.search(request, query_id=query_id)


def _discovery_suites(suites: Iterable[Suite]) -> tuple[DiscoverySuite, ...]:
    """The discovery suites present, in first-seen order."""
    ordered: list[DiscoverySuite] = []
    for suite in suites:
        if suite != "OFFICIAL_SOURCES" and suite not in ordered:
            ordered.append(suite)
    return tuple(ordered)


def build_report(run: ShadowRun, *, first_party: frozenset[str]) -> dict[str, Any]:
    """Provider-level metrics, per suite, plus provider-unique findings."""
    report: dict[str, Any] = {
        "run_now": run.window.run_now.isoformat(),
        "window_start": run.window.start.isoformat(),
        "freshness_days": run.window.freshness_days,
        "suites": {},
        "usage": {},
    }
    discovery = _discovery_suites(q.query.suite for q in run.queries)
    for suite in (*discovery, "OFFICIAL_SOURCES"):
        per_provider: dict[str, Any] = {}
        for provider in PROVIDERS:
            runs = [q for q in run.queries if q.provider == provider and q.query.suite == suite]
            if not runs:
                continue
            retrieval = retrieval_metrics(runs, window=run.window, first_party=first_party)
            extracted = [r for r in run.extractions if r.provider == provider and r.suite == suite]
            entry: dict[str, Any] = {
                "retrieval": retrieval,
                "luna": extraction_metrics(extracted, results=retrieval["total_results"]),
            }
            verified = [r for r in run.verifications if r.provider == provider and r.suite == suite]
            if suite == "OFFICIAL_SOURCES":
                entry["official_sources"] = official_source_metrics(runs, window=run.window)
            else:
                entry["sol"] = verification_metrics(verified, results=retrieval["total_results"])
            per_provider[provider] = entry
        if per_provider:
            report["suites"][suite] = per_provider
        if suite in discovery and per_provider:
            report["suites"][suite]["unique_findings"] = _unique(run, suite)
            report["suites"][suite]["verdicts"] = _verdicts(run, suite)

    for provider in PROVIDERS:
        runs = [q for q in run.queries if q.provider == provider]
        report["usage"][provider] = {
            "discovery_searches": len(runs) + sum(q.retries for q in runs),
            "evidence_searches_brave": run.evidence_searches[provider],
            "provider_reported_search_cost_usd": (
                round(sum(q.reported_cost_usd for q in runs if q.reported_cost_usd), 4)
                if any(q.reported_cost_usd is not None for q in runs)
                else None
            ),
            "luna": asdict(run.luna[provider]),
            "sol": asdict(run.sol[provider]),
        }
    return report


def _verdicts(run: ShadowRun, suite: Suite) -> list[dict[str, Any]]:
    """Every verified candidate's verdict, rejected ones included, so a run's
    within-run duplicates and rejections can be read back afterwards."""
    return [
        {
            "provider": record.provider,
            "headline": record.candidate.headline,
            "event_type": record.candidate.event_type,
            "url": str(record.candidate.sources[0].url) if record.candidate.sources else None,
            "decision": record.verified.decision.value if record.verified else None,
            "report_eligible": record.verified.report_eligible if record.verified else None,
            "should_track": record.verified.should_track if record.verified else None,
            "error": record.error,
        }
        for record in run.verifications
        if record.suite == suite
    ]


def _unique(run: ShadowRun, suite: Suite) -> dict[str, Any]:
    useful: dict[ProviderName, list[VerifiedEvent]] = {name: [] for name in PROVIDERS}
    for record in run.verifications:
        verified = record.verified
        if record.suite == suite and verified is not None and verified.decision in USEFUL_DECISIONS:
            useful[record.provider].append(verified)
    candidates: dict[ProviderName, list[CandidateEvent]] = {
        name: [
            r.candidate
            for r in run.extractions
            if r.provider == name and r.suite == suite and r.candidate is not None
        ]
        for name in PROVIDERS
    }
    useful_ids = {
        name: frozenset(v.candidate.candidate_id for v in useful[name]) for name in PROVIDERS
    }
    findings = {
        name: provider_unique_findings(
            useful[name],
            provider=name,
            other_candidates=candidates["exa" if name == "brave" else "brave"],
            other_useful_ids=useful_ids["exa" if name == "brave" else "brave"],
        )
        for name in PROVIDERS
    }
    return {
        "found_by_both": sum(1 for f in findings["brave"] if f.bucket == "both"),
        "only_brave": sum(1 for f in findings["brave"] if f.bucket == "only"),
        "only_exa": sum(1 for f in findings["exa"] if f.bucket == "only"),
        "manual_review": sum(1 for side in findings.values() for f in side if f.bucket == "review"),
        "findings": [asdict(f) for side in findings.values() for f in side],
    }


# --- the command ----------------------------------------------------------------


def _print_report(report: dict[str, Any]) -> None:
    print(f"Run window: {report['window_start']} -> {report['run_now']}")
    for suite, per_provider in report["suites"].items():
        print(f"\n=== {suite} ===")
        for provider in PROVIDERS:
            # Every query runs through both providers, so both are present.
            entry = per_provider[provider]
            r, x = entry["retrieval"], entry["luna"]
            print(
                f"  {provider:5} results={r['total_results']} inside={r['inside_window']} "
                f"outside={r['outside_window']} undated={r['undated_results']} "
                f"domains={r['unique_domains']} top1={_pct(r['top_domain_share'])} "
                f"top3={_pct(r['top3_domain_share'])} first_party={r['first_party_results']} "
                f"({_pct(r['first_party_share'])}) errors={len(r['errors'])}"
            )
            print(
                f"        luna calls={x['luna_calls']} candidates={x['candidates']} "
                f"per10={x['candidates_per_10_results']} errors={x['extraction_errors']}"
            )
            if "sol" in entry:
                s = entry["sol"]
                print(
                    f"        sol calls={s['sol_calls']} decisions={s['decisions']} "
                    f"useful={s['useful_developments']} report={s['report_eligible']} "
                    f"track={s['trackable']} errors={s['errors']}"
                )
        if "unique_findings" in per_provider:
            u = per_provider["unique_findings"]
            print(
                f"  unique: both={u['found_by_both']} only_brave={u['only_brave']} "
                f"only_exa={u['only_exa']} review={u['manual_review']}"
            )


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def main(argv: list[str] | None = None) -> int:
    """Run one shadow comparison. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.verification.shadow",
        description="Brave vs Exa shadow comparison through the same extraction and verification.",
    )
    parser.add_argument(
        "--max-verify",
        type=int,
        default=8,
        help="candidates verified per provider per domain, first in query order (default 8)",
    )
    parser.add_argument("--skip-official", action="store_true", help="omit the official sub-test")
    parser.add_argument(
        "--domain",
        action="append",
        choices=sorted(QUERY_IDS),
        dest="suites",
        help="a discovery suite to compare (repeatable; default: the Milestone 5.2 two)",
    )
    parser.add_argument("--results-dir", type=Path, default=Path("evals/results"))
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)
    models = load_models_config(settings.config_dir)
    config = ShadowConfig(
        domains=load_monitoring_domains_config(settings.config_dir),
        sources=load_sources_config(settings.config_dir),
        carriers=load_carriers_config(settings.config_dir),
        competitors=load_competitors_config(settings.config_dir),
        corridors=load_corridors_config(settings.config_dir),
        zones=load_economic_zones_config(settings.config_dir),
        aliases=load_entity_aliases_config(settings.config_dir),
        event_types=load_event_types_config(settings.config_dir),
        materiality=load_materiality_config(settings.config_dir),
        verification=app_config.verification,
        prompts_dir=app_config.paths.prompts_dir,
        extraction_stage=models.stages[EXTRACTION_STAGE],
        verification_stage=models.stages[VERIFICATION_STAGE],
    )
    freshness_days = app_config.collection.freshness_days or 7
    window = ShadowWindow(run_now=datetime.now(UTC), freshness_days=freshness_days)

    try:
        search: dict[ProviderName, SearchProvider] = {
            name: build_search_provider(
                name,
                settings=settings,
                collection=app_config.collection,
                reference_time=window.run_now,
            )
            for name in PROVIDERS
        }
        evidence = build_search_provider(
            "brave", settings=settings, collection=app_config.collection
        )
        luna = OpenAIProvider(settings.openai_api_key, model=config.extraction_stage.model)
        sol = OpenAIProvider(
            settings.openai_api_key,
            model=config.verification_stage.model,
            reasoning_effort=config.verification_stage.reasoning_effort,
        )
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    plan = build_shadow_plan(
        domains=config.domains,
        sources=config.sources,
        carriers=config.carriers,
        corridors=config.corridors,
        freshness_days=freshness_days,
        max_results=app_config.collection.max_results_per_query,
        include_official=not args.skip_official,
        competitors=config.competitors,
        zones=config.zones,
        suites=tuple(args.suites or DISCOVERY_SUITES),
    )
    run = run_shadow(
        plan,
        window=window,
        search=search,
        evidence_search=evidence,
        extraction_model=luna,
        verification_model=sol,
        config=config,
        max_verify=args.max_verify,
    )
    report = build_report(
        run,
        first_party=first_party_domains(
            config.sources, config.carriers, config.competitors, config.zones
        ),
    )
    report["plan"] = [
        {
            "suite": q.suite,
            "query_id": q.query_id,
            "brave": q.requests["brave"].query,
            "exa": q.requests["exa"].query,
            "exa_include_domains": list(q.requests["exa"].include_domains),
        }
        for q in plan
    ]
    report["max_results"] = app_config.collection.max_results_per_query
    report["max_verify"] = args.max_verify
    _print_report(report)

    args.results_dir.mkdir(parents=True, exist_ok=True)
    stamp = window.run_now.strftime("%Y%m%dT%H%M%SZ")
    path = args.results_dir / f"brave_vs_exa_shadow_{stamp}.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n")
    print(f"\nResults written to {path}")
    return 0


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
