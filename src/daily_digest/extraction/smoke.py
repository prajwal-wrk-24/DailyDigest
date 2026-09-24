"""Manual live smoke test: real Brave results through real extraction.

Reuses ``collection.poc``'s tiny per-domain query selection rather than the
full set, and pipes whatever results come back through the real OpenAI
extractor.
Prints candidate / no-candidate decisions and usage for both stages, and
writes normal gitignored ``runs/`` artefacts. Makes no Story Ledger changes -
nothing here can, since extraction never imports the ledger.

    export BRAVE_SEARCH_API_KEY=...
    export OPENAI_API_KEY=...
    python -m daily_digest.extraction.smoke [--domain GOVERNMENT_REGULATION]

Deliberately small to limit API spend on both providers.
"""

import argparse
import sys
from datetime import UTC, datetime

from daily_digest.collection.artifacts import write_run_artifacts
from daily_digest.collection.poc import select_poc_queries
from daily_digest.collection.queries import build_domain_queries
from daily_digest.collection.runner import Collector, research_run_for
from daily_digest.config import (
    Settings,
    load_app_config,
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_zones_config,
    load_event_types_config,
    load_models_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.extraction.artifacts import write_extraction_artifacts
from daily_digest.extraction.extractor import EXTRACTION_STAGE, CandidateExtractor
from daily_digest.logging_setup import configure_logging
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.extraction import ExtractionRunResult
from daily_digest.providers.errors import ProviderNotConfiguredError
from daily_digest.providers.factory import build_search_provider
from daily_digest.providers.openai import OpenAIProvider


def _report_extraction(result: ExtractionRunResult) -> None:
    print(f"\n=== EXTRACTION DECISIONS ({len(result.decisions)}) ===")
    if result.duplicate_results:
        print(f"  ({result.duplicate_results} repeated pages were not extracted again)")
    for decision in result.decisions:
        if decision.is_candidate and decision.candidate is not None:
            candidate = decision.candidate
            fallback = " (fallback event type)" if decision.used_fallback_event_type else ""
            print(f"  CANDIDATE  [{candidate.event_type}]{fallback} {candidate.headline}")
            print(
                f"             entities={list(candidate.entities)} "
                f"event_date={candidate.possible_event_date}"
            )
        else:
            print(f"  no-candidate  query={decision.query_id}")

    if result.errors:
        print("\n=== EXTRACTION ERRORS ===")
        for error in result.errors:
            print(f"  {error.query_id}: {error.error_type}: {error.message}")

    usage = result.usage
    print("\n=== EXTRACTION USAGE TELEMETRY ===")
    print(f"  provider      : {usage.provider}")
    print(f"  model         : {usage.model}")
    print(f"  model calls   : {usage.model_calls}")
    print(f"  input tokens  : {usage.input_tokens}")
    print(f"  output tokens : {usage.output_tokens}")
    print(f"  cached tokens : {usage.cached_tokens}")
    print(f"  retries       : {usage.retry_count}")
    print(f"  est. cost usd : {usage.estimated_cost_usd:.4f}")
    print(f"  elapsed (s)   : {usage.duration_seconds:.2f}")


def main(argv: list[str] | None = None) -> int:
    """Run the smoke test. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.extraction.smoke",
        description="Run a small live collection-then-extraction smoke test.",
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
    parser.add_argument("--max-results", type=int, default=3)
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)

    carriers = load_carriers_config(settings.config_dir)
    competitors = load_competitors_config(settings.config_dir)
    zones = load_economic_zones_config(settings.config_dir)
    corridors = load_corridors_config(settings.config_dir)
    sources = load_sources_config(settings.config_dir)
    event_types = load_event_types_config(settings.config_dir)
    domains = load_monitoring_domains_config(settings.config_dir)
    extraction_stage = load_models_config(settings.config_dir).stages[EXTRACTION_STAGE]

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
            max_queries=collection.max_queries_per_run,
        ),
        args.domain,
    )

    try:
        search = build_search_provider(
            args.provider or collection.search_provider,
            settings=settings,
            collection=collection,
        )
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        openai_provider = OpenAIProvider(settings.openai_api_key, model=extraction_stage.model)
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    started_at = datetime.now(UTC)
    with search:
        collection_result = Collector(search, collection=collection).collect(
            queries, sources=sources.for_domain(args.domain), scoped=True
        )

    print(f"\n=== COLLECTED ({collection_result.result_count} results) ===")
    for item in collection_result.results:
        print(f"  - {item.title[:80]}  ({item.url})")

    with openai_provider:
        extractor = CandidateExtractor(
            openai_provider,
            profile=domains.get(args.domain),
            event_types=event_types,
            corridors=corridors.for_domain(args.domain),
            sources=sources,
            prompts_dir=app_config.paths.prompts_dir,
            competitors=competitors,
            zones=zones,
            pricing=extraction_stage,
        )
        extraction_result = extractor.extract_all(
            collection_result.results, queries=collection_result.queries
        )

    _report_extraction(extraction_result)

    directory = write_run_artifacts(
        collection_result,
        runs_dir=app_config.paths.runs_dir,
        research_run=research_run_for(collection_result, started_at=started_at),
    )
    write_extraction_artifacts(
        extraction_result, runs_dir=app_config.paths.runs_dir, run_id=collection_result.run_id
    )
    print(f"\nartefacts written to {directory}")

    return 1 if (collection_result.errors or extraction_result.errors) else 0


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
