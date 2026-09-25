"""Collection runs: coverage recording, resilience and telemetry."""

from datetime import UTC, datetime
from pathlib import Path

import httpx

from daily_digest.collection.queries import build_shipping_queries
from daily_digest.collection.runner import Collector, research_run_for
from daily_digest.models.enums import QueryKind, RunStatus, SourceCheckStatus
from daily_digest.models.identifiers import new_research_run_id
from daily_digest.models.search import CollectionResult, SearchQuery
from tests.factories_search import (
    brave_payload,
    brave_result,
    json_response,
    make_carriers,
    make_collection_config,
    make_corridors,
    make_sources,
    mock_provider,
)
from tests.factories_search import (
    make_collection_config as _cfg,
)

CARRIERS = make_carriers("Maersk")
CORRIDORS = make_corridors("Gulf-Asia")
SOURCES = make_sources("wam.ae", "gulfnews.com")


def shipping_plan(max_queries: int | None = 25) -> tuple[SearchQuery, ...]:
    """The Shipping plan a caller would build and hand to the collector."""
    return build_shipping_queries(
        carriers=CARRIERS, corridors=CORRIDORS, sources=SOURCES, max_queries=max_queries
    )


def run(
    *responses: httpx.Response,
    queries: tuple[SearchQuery, ...] | None = None,
    scoped: bool = False,
) -> CollectionResult:
    """Run a collection against a scripted transport."""
    provider, _ = mock_provider(*responses)
    collector = Collector(provider, collection=make_collection_config())
    return collector.collect(queries or shipping_plan(), sources=SOURCES, scoped=scoped)


class TestSuccessfulRun:
    def test_collects_results_from_every_query(self) -> None:
        result = run(json_response(brave_payload(brave_result())))

        assert result.query_count == result.usage.search_requests
        assert result.result_count == result.query_count
        assert result.errors == ()

    def test_results_carry_the_query_that_produced_them(self) -> None:
        result = run(json_response(brave_payload(brave_result())))

        assert {r.query_id for r in result.results} == {q.query_id for q in result.queries}

    def test_run_id_is_shared_across_every_record(self) -> None:
        result = run(json_response(brave_payload(brave_result())))

        assert result.usage.run_id == result.run_id
        assert {c.run_id for c in result.coverage} == {result.run_id}

    def test_explicit_query_subset_is_honoured(self) -> None:
        plan = build_shipping_queries(carriers=CARRIERS, corridors=CORRIDORS, sources=SOURCES)[:2]

        result = run(json_response(brave_payload(brave_result())), queries=plan)

        assert result.query_count == 2


class TestMandatorySourceCoverage:
    def test_one_row_per_mandatory_source_always(self) -> None:
        # Section 8's rule only holds if a missing row is impossible.
        result = run(json_response(brave_payload(brave_result())))

        assert len(result.coverage) == len(SOURCES.mandatory)
        assert [c.source_name for c in result.coverage] == [s.name for s in SOURCES.mandatory]

    def test_results_found_is_checked(self) -> None:
        result = run(json_response(brave_payload(brave_result())))

        assert all(c.status is SourceCheckStatus.CHECKED for c in result.coverage)
        assert all(c.items_found == 1 for c in result.coverage)

    def test_zero_results_is_no_new_content_not_a_failure(self) -> None:
        # An empty search is a valid answer about the world, not a fault.
        result = run(json_response(brave_payload()))

        assert all(c.status is SourceCheckStatus.NO_NEW_CONTENT for c in result.coverage)
        assert all(c.failure_reason is None for c in result.coverage)

    def test_provider_failure_is_source_failed(self) -> None:
        result = run(httpx.Response(500, text="boom"))

        assert all(c.status is SourceCheckStatus.SOURCE_FAILED for c in result.coverage)

    def test_failure_reason_names_the_cause(self) -> None:
        result = run(httpx.Response(429, text="{}"))

        reason = result.coverage[0].failure_reason
        assert reason is not None
        assert "RateLimit" in reason

    def test_auth_failure_is_source_failed_not_unavailable(self) -> None:
        # Searching *about* a source cannot establish that the source is down,
        # so an ambiguous failure never claims SOURCE_UNAVAILABLE.
        result = run(httpx.Response(401, text="{}"))

        assert all(c.status is SourceCheckStatus.SOURCE_FAILED for c in result.coverage)
        assert not any(c.status is SourceCheckStatus.SOURCE_UNAVAILABLE for c in result.coverage)

    def test_source_with_no_query_is_reported_failed_not_omitted(self) -> None:
        # A budget that trims a mandatory source must be visible, not silent.
        plan = build_shipping_queries(
            carriers=CARRIERS, corridors=CORRIDORS, sources=SOURCES, max_queries=1
        )

        result = run(json_response(brave_payload(brave_result())), queries=plan)

        assert len(result.coverage) == len(SOURCES.mandatory)
        assert all(c.status is SourceCheckStatus.SOURCE_FAILED for c in result.coverage)
        assert all("no query was issued" in (c.failure_reason or "") for c in result.coverage)

    def test_coverage_records_the_source_url(self) -> None:
        result = run(json_response(brave_payload()))

        assert str(result.coverage[0].source_url).startswith("https://wam.ae")


class TestResilience:
    def test_a_failing_query_does_not_abort_the_run(self) -> None:
        # A partial run with explicit gaps beats no run at all.
        result = run(httpx.Response(401, text="{}"))

        assert len(result.errors) == result.query_count
        assert result.coverage

    def test_errors_identify_the_query_and_type(self) -> None:
        result = run(httpx.Response(401, text="{}"))

        error = result.errors[0]
        assert error.error_type == "ProviderAuthError"
        assert error.query_id == result.queries[0].query_id

    def test_mixed_success_and_failure(self) -> None:
        provider, _ = mock_provider(
            httpx.Response(401, text="{}"),
            json_response(brave_payload(brave_result())),
        )
        collector = Collector(provider, collection=make_collection_config())

        result = collector.collect(shipping_plan(), sources=SOURCES)

        assert len(result.errors) == 1
        assert result.result_count == result.query_count - 1


class TestTelemetry:
    def test_records_provider_and_counts(self) -> None:
        result = run(json_response(brave_payload(brave_result())))

        usage = result.usage
        assert usage.provider == "brave"
        assert usage.stage == "collection"
        assert usage.search_requests == result.query_count
        assert usage.duration_seconds >= 0.0

    def test_model_is_none_for_a_search_provider(self) -> None:
        assert run(json_response(brave_payload())).usage.model is None

    def test_no_tokens_are_reported(self) -> None:
        # No model was called; reporting tokens would be a lie.
        usage = run(json_response(brave_payload())).usage

        assert usage.input_tokens == 0
        assert usage.output_tokens == 0

    def test_retries_are_summed_across_queries(self) -> None:
        provider, _ = mock_provider(
            httpx.Response(503, text="x"),
            json_response(brave_payload(brave_result())),
        )
        collector = Collector(provider, collection=make_collection_config())

        result = collector.collect(shipping_plan(), sources=SOURCES)

        assert result.usage.retry_count == 1

    def test_result_and_query_counts_are_derived(self) -> None:
        result = run(
            json_response(brave_payload(brave_result(), brave_result(url="https://e.com/2")))
        )

        assert result.result_count == 2 * result.query_count


class TestResearchRunSummary:
    def test_clean_run_is_completed(self) -> None:
        result = run(json_response(brave_payload(brave_result())))

        summary = research_run_for(result, started_at=datetime.now(UTC))

        assert summary.status is RunStatus.COMPLETED
        assert summary.run_id == result.run_id

    def test_run_with_any_failure_is_marked_failed(self) -> None:
        # A half-working run must not read as a clean success in the audit.
        result = run(httpx.Response(500, text="x"))

        assert research_run_for(result, started_at=datetime.now(UTC)).status is RunStatus.FAILED

    def test_notes_summarise_the_run(self) -> None:
        result = run(json_response(brave_payload(brave_result())))

        assert "queries" in research_run_for(result, started_at=datetime.now(UTC)).notes


class TestBudgets:
    def test_the_capped_plan_is_exactly_what_runs(self) -> None:
        provider, requests = mock_provider(json_response(brave_payload()))
        collector = Collector(provider, collection=make_collection_config())

        # The builder applies the cap; the collector runs exactly the plan.
        result = collector.collect(shipping_plan(max_queries=3), sources=SOURCES)

        assert result.query_count == 3
        assert len(requests) == 3

    def test_results_per_query_cap_reaches_the_provider(self) -> None:
        provider, requests = mock_provider(json_response(brave_payload()))
        collector = Collector(provider, collection=_cfg(max_results_per_query=7))

        collector.collect(shipping_plan(), sources=SOURCES)

        assert requests[0].url.params["count"] == "7"


class TestLedgerIsolation:
    def test_no_collection_module_imports_the_ledger(self) -> None:
        """Retrieval output is transient (ADR-0008).

        Nothing collected is a tracked development until verification says
        so, and the cheapest way to keep that true is to make the ledger
        unreachable from this package. Checked against the import graph
        rather than the file text, so a docstring mentioning the ledger does
        not trip it and a real import cannot hide in one.
        """
        import ast

        import daily_digest.collection as package

        offenders: list[str] = []
        for path in Path(package.__path__[0]).glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                    "daily_digest.ledger"
                ):
                    offenders.append(f"{path.name}: from {node.module}")
                elif isinstance(node, ast.Import):
                    offenders.extend(
                        f"{path.name}: import {alias.name}"
                        for alias in node.names
                        if alias.name.startswith("daily_digest.ledger")
                    )

        assert offenders == []

    def test_result_contains_no_story_events(self) -> None:
        result = run(json_response(brave_payload(brave_result())))

        assert not hasattr(result, "stories")
        assert all(type(item).__name__ == "SearchResult" for item in result.results)


class TestQueryKindsExecuted:
    def test_every_kind_is_issued(self) -> None:
        result = run(json_response(brave_payload()))

        # Every kind the Shipping & Maritime plan uses. COMPETITOR and ZONE
        # queries belong to Competitors & Infrastructure's and Economic Zones'
        # configured plans.
        assert {q.kind for q in result.queries} == set(QueryKind) - {
            QueryKind.COMPETITOR,
            QueryKind.ZONE,
            QueryKind.INDICATOR,
        }


class TestCoverageDefensiveBranch:
    def test_a_planned_but_unexecuted_query_is_reported_failed(self) -> None:
        """A planned mandatory query with no outcome must not read as success.

        Unreachable today - every planned query either succeeds or records an
        error - but coverage is the one place where a silent gap would defeat
        the audit, so the fallback is explicit and tested rather than assumed.
        """
        plan = build_shipping_queries(carriers=CARRIERS, corridors=CORRIDORS, sources=SOURCES)

        rows = Collector._coverage(
            run_id=new_research_run_id(),
            sources=SOURCES,
            plan=plan,
            outcomes={},
            checked_at=datetime.now(UTC),
            scoped=False,
        )

        assert all(r.status is SourceCheckStatus.SOURCE_FAILED for r in rows)
        assert all("never executed" in (r.failure_reason or "") for r in rows)

    def test_a_planned_but_unexecuted_query_is_failed_even_when_scoped(self) -> None:
        # A query genuinely in scope that never produced an outcome is an
        # internal gap, never a deliberate exclusion - `scoped` must not mask it.
        plan = build_shipping_queries(carriers=CARRIERS, corridors=CORRIDORS, sources=SOURCES)

        rows = Collector._coverage(
            run_id=new_research_run_id(),
            sources=SOURCES,
            plan=plan,
            outcomes={},
            checked_at=datetime.now(UTC),
            scoped=True,
        )

        assert all(r.status is SourceCheckStatus.SOURCE_FAILED for r in rows)


class TestNotAttemptedForScopedRuns:
    def test_source_outside_a_scoped_plan_is_not_attempted(self) -> None:
        plan = build_shipping_queries(
            carriers=CARRIERS, corridors=CORRIDORS, sources=SOURCES, max_queries=1
        )

        result = run(json_response(brave_payload(brave_result())), queries=plan, scoped=True)

        assert len(result.coverage) == len(SOURCES.mandatory)
        assert all(c.status is SourceCheckStatus.NOT_ATTEMPTED for c in result.coverage)
        assert all("scoped" in (c.failure_reason or "") for c in result.coverage)

    def test_unscoped_full_run_never_reports_not_attempted(self) -> None:
        # Budget trimming on a full run must stay visible as a failure, never
        # be mistaken for a deliberate exclusion.
        plan = build_shipping_queries(
            carriers=CARRIERS, corridors=CORRIDORS, sources=SOURCES, max_queries=1
        )

        result = run(json_response(brave_payload(brave_result())), queries=plan)

        assert not any(c.status is SourceCheckStatus.NOT_ATTEMPTED for c in result.coverage)
