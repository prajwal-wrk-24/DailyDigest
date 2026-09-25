"""Manual collection proof of concept, for one monitoring domain.

Runs a deliberately tiny live collection against Brave and prints the
normalised results, the coverage table and the usage telemetry. For Shipping &
Maritime (the default): one carrier query, one Jebel Ali / Gulf query, one
mandatory-source query. For Government & Regulation: two themes and two
official-source sweeps.

    export BRAVE_SEARCH_API_KEY=...
    python -m daily_digest.collection.poc [--domain GOVERNMENT_REGULATION]

A handful of queries, not the full set, because this costs real money every
time it is run. Nothing in the automated test suite calls this.
"""

import argparse
import sys
from datetime import UTC, datetime

from daily_digest.collection.artifacts import write_run_artifacts
from daily_digest.collection.queries import build_domain_queries
from daily_digest.collection.runner import Collector, research_run_for
from daily_digest.config import (
    Settings,
    load_app_config,
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_indicators_config,
    load_economic_zones_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.logging_setup import configure_logging
from daily_digest.models.enums import MonitoringDomain, QueryKind
from daily_digest.models.search import CollectionResult, SearchQuery
from daily_digest.providers.errors import ProviderNotConfiguredError
from daily_digest.providers.factory import build_search_provider

POC_QUERY_IDS: dict[MonitoringDomain, tuple[str, ...]] = {
    MonitoringDomain.SHIPPING_MARITIME: (
        "carrier:maersk",
        "theme:jebel-ali-port",
        "source:wam-ae",
    ),
    MonitoringDomain.GOVERNMENT_REGULATION: (
        "theme:uae-cabinet-decree-law",
        "theme:customs-rules",
        "source:wam-ae",
        "source:spa-gov-sa",
    ),
    MonitoringDomain.COMPETITORS_INFRASTRUCTURE: (
        "competitor:ad-ports-group",
        "competitor:red-sea-gateway-terminal",
        "theme:concession-awards",
        "theme:capacity-expansion",
        "source:mawani-gov-sa",
    ),
    MonitoringDomain.TRADE_CORRIDORS: (
        "corridor:middle-corridor",
        "corridor:iraq-development-road",
        "corridor:india-middle-east-europe-economic-corridor",
        "theme:etihad-rail-freight",
        "theme:rail-sea-intermodal",
        "theme:border-crossing-freight",
    ),
    MonitoringDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES: (
        "zone:khalifa-economic-zones-abu-dhabi",
        "zone:jebel-ali-free-zone",
        "zone:special-economic-zone-at-duqm",
        "theme:gcc-zone-expansion",
        "theme:gulf-factory-investment",
        "source:wam-ae",
    ),
    MonitoringDomain.LOGISTICS: (
        "competitor:dhl-group",
        "competitor:dsv",
        "competitor:aramex",
        "theme:gcc-logistics-hub-investment",
        "theme:contract-logistics",
        "theme:distribution-centre",
    ),
    MonitoringDomain.MACROECONOMICS_TRADE: (
        "indicator:uae-gdp",
        "indicator:uae-pmi",
        "indicator:saudi-cpi",
        "indicator:saudi-merchandise-trade",
        "indicator:oman-gdp",
        "theme:imf-gcc-forecast",
    ),
}
"""The demonstration queries per domain: each kind the domain issues, kept tiny."""

_FALLBACK_KINDS: dict[MonitoringDomain, tuple[QueryKind, ...]] = {
    MonitoringDomain.SHIPPING_MARITIME: (
        QueryKind.CARRIER,
        QueryKind.THEMATIC,
        QueryKind.MANDATORY_SOURCE,
    ),
    MonitoringDomain.GOVERNMENT_REGULATION: (QueryKind.THEMATIC, QueryKind.MANDATORY_SOURCE),
    MonitoringDomain.COMPETITORS_INFRASTRUCTURE: (
        QueryKind.COMPETITOR,
        QueryKind.THEMATIC,
        QueryKind.MANDATORY_SOURCE,
    ),
    MonitoringDomain.TRADE_CORRIDORS: (
        QueryKind.CORRIDOR,
        QueryKind.THEMATIC,
        QueryKind.MANDATORY_SOURCE,
    ),
    MonitoringDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES: (
        QueryKind.ZONE,
        QueryKind.THEMATIC,
        QueryKind.MANDATORY_SOURCE,
    ),
    MonitoringDomain.LOGISTICS: (
        QueryKind.COMPETITOR,
        QueryKind.THEMATIC,
    ),
    MonitoringDomain.MACROECONOMICS_TRADE: (
        QueryKind.INDICATOR,
        QueryKind.THEMATIC,
    ),
}


def select_poc_queries(
    queries: tuple[SearchQuery, ...],
    domain: MonitoringDomain = MonitoringDomain.SHIPPING_MARITIME,
) -> tuple[SearchQuery, ...]:
    """Pick the demonstration queries from a domain's full set.

    Falls back to the first query of each kind if configuration has been
    changed such that the named ids no longer exist.
    """
    wanted_ids = POC_QUERY_IDS[domain]
    by_id = {query.query_id: query for query in queries}
    chosen = [by_id[query_id] for query_id in wanted_ids if query_id in by_id]
    if len(chosen) == len(wanted_ids):
        return tuple(chosen)

    wanted = _FALLBACK_KINDS[domain]
    fallback: list[SearchQuery] = []
    for kind in wanted:
        match = next((q for q in queries if q.kind is kind), None)
        if match is not None:
            fallback.append(match)
    return tuple(fallback)


def _report(result: CollectionResult) -> None:
    print(f"\n=== QUERIES ({result.query_count}) ===")
    for query in result.queries:
        print(f"  [{query.kind}] {query.query_id}\n      {query.text}")

    print(f"\n=== NORMALISED RESULTS ({result.result_count}) ===")
    for item in result.results:
        published = item.publication_date.isoformat() if item.publication_date else "unknown"
        print(f"  - {item.title[:80]}")
        print(f"    {item.url}")
        print(f"    publisher={item.publisher}  published={published}  query={item.query_id}")

    print("\n=== MANDATORY SOURCE COVERAGE ===")
    for row in result.coverage:
        detail = f"  reason={row.failure_reason}" if row.failure_reason else ""
        print(f"  {row.status:<18} {row.source_name:<34} items={row.items_found}{detail}")

    if result.errors:
        print("\n=== ERRORS ===")
        for error in result.errors:
            print(f"  {error.query_id}: {error.error_type}: {error.message}")

    usage = result.usage
    print("\n=== USAGE TELEMETRY ===")
    print(f"  provider      : {usage.provider}")
    print(f"  queries       : {usage.search_requests}")
    print(f"  results       : {result.result_count}")
    print(f"  retries       : {usage.retry_count}")
    print(f"  elapsed (s)   : {usage.duration_seconds:.2f}")


def main(argv: list[str] | None = None) -> int:
    """Run the proof of concept. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.collection.poc",
        description="Run a small live collection for one monitoring domain against Brave Search.",
    )
    parser.add_argument(
        "--domain",
        type=MonitoringDomain,
        choices=list(MonitoringDomain),
        default=MonitoringDomain.SHIPPING_MARITIME,
    )
    parser.add_argument(
        "--provider",
        choices=["brave", "exa"],
        default=None,
        help="search provider (default: collection.search_provider, i.e. brave)",
    )
    parser.add_argument("--max-results", type=int, default=3, help="results per query (default: 3)")
    parser.add_argument(
        "--debug-raw",
        action="store_true",
        help="also write unparsed provider responses under runs/<run_id>/raw/",
    )
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)

    carriers = load_carriers_config(settings.config_dir)
    competitors = load_competitors_config(settings.config_dir)
    zones = load_economic_zones_config(settings.config_dir)
    corridors = load_corridors_config(settings.config_dir)
    sources = load_sources_config(settings.config_dir)
    domains = load_monitoring_domains_config(settings.config_dir)

    collection = app_config.collection.model_copy(
        update={"max_results_per_query": args.max_results}
    )
    queries = select_poc_queries(
        build_domain_queries(
            args.domain,
            domains=domains,
            sources=sources,
            carriers=carriers,
            corridors=corridors,
            competitors=competitors,
            zones=zones,
            indicators=load_economic_indicators_config(settings.config_dir),
            max_queries=collection.max_queries_per_run,
        ),
        args.domain,
    )

    try:
        provider = build_search_provider(
            args.provider or collection.search_provider,
            settings=settings,
            collection=collection,
            capture_raw=args.debug_raw,
        )
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    started_at = datetime.now(UTC)
    with provider:
        # Per-query provider failures are captured by the collector and
        # reported as errors and coverage, so a partial run still produces
        # output rather than a traceback.
        result = Collector(provider, collection=collection).collect(
            queries, sources=sources.for_domain(args.domain), scoped=True
        )

    _report(result)
    directory = write_run_artifacts(
        result,
        runs_dir=app_config.paths.runs_dir,
        research_run=research_run_for(result, started_at=started_at),
    )
    print(f"\nartefacts written to {directory}")
    return 1 if result.errors else 0


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
