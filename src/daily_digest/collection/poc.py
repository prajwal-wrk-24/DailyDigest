"""Manual Shipping & Maritime collection proof of concept.

Runs a deliberately tiny live collection against Brave - one carrier query,
one Jebel Ali / Gulf query, one mandatory-source query - and prints the
normalised results, the coverage table and the usage telemetry.

    export BRAVE_SEARCH_API_KEY=...
    python -m daily_digest.collection.poc

Three queries, not nineteen, because this costs real money every time it is
run. Nothing in the automated test suite calls this.
"""

import argparse
import sys
from datetime import UTC, datetime

from daily_digest.collection.artifacts import write_run_artifacts
from daily_digest.collection.queries import build_shipping_queries
from daily_digest.collection.runner import ShippingCollector, research_run_for
from daily_digest.config import (
    Settings,
    load_app_config,
    load_carriers_config,
    load_corridors_config,
    load_sources_config,
)
from daily_digest.logging_setup import configure_logging
from daily_digest.models.enums import QueryKind
from daily_digest.models.search import CollectionResult, SearchQuery
from daily_digest.providers.brave import BraveSearchProvider
from daily_digest.providers.errors import ProviderNotConfiguredError

POC_QUERY_IDS = ("carrier:maersk", "theme:jebel-ali-port", "source:wam-ae")
"""One query of each kind the acceptance test asks to see demonstrated."""


def select_poc_queries(queries: tuple[SearchQuery, ...]) -> tuple[SearchQuery, ...]:
    """Pick the three demonstration queries from the full set.

    Falls back to the first query of each kind if configuration has been
    changed such that the named ids no longer exist.
    """
    by_id = {query.query_id: query for query in queries}
    chosen = [by_id[query_id] for query_id in POC_QUERY_IDS if query_id in by_id]
    if len(chosen) == len(POC_QUERY_IDS):
        return tuple(chosen)

    wanted = (QueryKind.CARRIER, QueryKind.THEMATIC, QueryKind.MANDATORY_SOURCE)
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
        description="Run a small live Shipping & Maritime collection against Brave Search.",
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
    corridors = load_corridors_config(settings.config_dir)
    sources = load_sources_config(settings.config_dir)

    collection = app_config.collection.model_copy(
        update={"max_results_per_query": args.max_results}
    )
    queries = select_poc_queries(
        build_shipping_queries(carriers=carriers, corridors=corridors, sources=sources)
    )

    try:
        provider = BraveSearchProvider(
            settings.brave_search_api_key,
            timeout_seconds=collection.request_timeout_seconds,
            max_attempts=collection.max_retry_attempts,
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
        result = ShippingCollector(provider, collection=collection).collect(
            carriers=carriers, corridors=corridors, sources=sources, queries=queries, scoped=True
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
