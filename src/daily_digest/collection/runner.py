"""Run one Shipping & Maritime collection.

Retrieves, normalises, and records what was checked and what it cost. It does
**not** interpret: no candidates, no classification, no ledger writes. Output
is transient collection data (ADR-0008), and this module deliberately does not
import :mod:`daily_digest.ledger`.
"""

from datetime import UTC, datetime

from daily_digest.collection.queries import build_shipping_queries
from daily_digest.config.schema import (
    CarriersConfig,
    CollectionConfig,
    CorridorsConfig,
    SourcesConfig,
)
from daily_digest.logging_setup import get_logger
from daily_digest.models.enums import QueryKind, RunStatus, SourceCheckStatus
from daily_digest.models.identifiers import new_research_run_id
from daily_digest.models.operations import ProviderUsage, ResearchRun, SourceCoverage
from daily_digest.models.search import (
    CollectionError,
    CollectionResult,
    SearchQuery,
    SearchResult,
)
from daily_digest.providers.base import SearchProvider, SearchRequest
from daily_digest.providers.errors import ProviderError

logger = get_logger(__name__)

COLLECTION_STAGE = "collection"


class ShippingCollector:
    """Executes a query set and reports coverage and usage.

    One query failing does not abort the run: the rest still execute, and the
    failure is recorded rather than thrown away. A partial run with explicit
    gaps is far more useful than no run at all, provided the gaps are visible.
    """

    def __init__(
        self,
        provider: SearchProvider,
        *,
        collection: CollectionConfig,
    ) -> None:
        self._provider = provider
        self._config = collection

    def collect(
        self,
        *,
        carriers: CarriersConfig,
        corridors: CorridorsConfig,
        sources: SourcesConfig,
        queries: tuple[SearchQuery, ...] | None = None,
        scoped: bool = False,
    ) -> CollectionResult:
        """Run collection and return everything it produced.

        Args:
            queries: override the constructed set. Used by the proof-of-concept
                command to run a deliberately tiny subset.
            scoped: whether this run was deliberately restricted to less than
                full mandatory-source coverage - true for the PoC's three-query
                demonstration. A mandatory source outside a scoped run's plan
                is reported ``NOT_ATTEMPTED``; outside an unscoped (full) run's
                plan it is ``SOURCE_FAILED``, because a full run silently
                missing mandatory coverage is exactly what section 8 forbids.
        """
        run_id = new_research_run_id()
        started_at = datetime.now(UTC)
        plan = queries or build_shipping_queries(
            carriers=carriers,
            corridors=corridors,
            sources=sources,
            max_queries=self._config.max_queries_per_run,
        )

        results: list[SearchResult] = []
        errors: list[CollectionError] = []
        retry_count = 0
        # query_id -> (items found, failure reason). Absent means never run.
        outcomes: dict[str, tuple[int, str | None]] = {}

        for query in plan:
            request = SearchRequest(
                query=query.text,
                max_results=self._config.max_results_per_query,
                freshness_days=self._config.freshness_days,
            )
            try:
                response = self._provider.search(request, query_id=query.query_id)
            except ProviderError as exc:
                errors.append(
                    CollectionError(
                        query_id=query.query_id,
                        error_type=type(exc).__name__,
                        message=str(exc),
                    )
                )
                outcomes[query.query_id] = (0, f"{type(exc).__name__}: {exc}")
                logger.warning(
                    "query failed",
                    extra={"query_id": query.query_id, "error": str(exc)},
                )
                continue

            results.extend(response.results)
            retry_count += response.retry_count
            outcomes[query.query_id] = (len(response.results), None)

        completed_at = datetime.now(UTC)
        return CollectionResult(
            run_id=run_id,
            queries=plan,
            results=tuple(results),
            coverage=self._coverage(
                run_id=run_id,
                sources=sources,
                plan=plan,
                outcomes=outcomes,
                checked_at=completed_at,
                scoped=scoped,
            ),
            errors=tuple(errors),
            usage=ProviderUsage(
                run_id=run_id,
                provider=self._provider.name,
                stage=COLLECTION_STAGE,
                search_requests=len(plan),
                retry_count=retry_count,
                duration_seconds=(completed_at - started_at).total_seconds(),
            ),
        )

    @staticmethod
    def _coverage(
        *,
        run_id: str,
        sources: SourcesConfig,
        plan: tuple[SearchQuery, ...],
        outcomes: dict[str, tuple[int, str | None]],
        checked_at: datetime,
        scoped: bool,
    ) -> tuple[SourceCoverage, ...]:
        """One row per mandatory source, always.

        Brief section 8's rule - a failed check must never silently count as
        successful coverage - only holds if a row cannot be missing. So every
        configured source gets a row whatever happened, including sources no
        query covered.

        A source with no query in the plan is ``NOT_ATTEMPTED`` only when
        ``scoped`` says this run was deliberately restricted; otherwise it is
        ``SOURCE_FAILED``. Budget trimming on a full run must never be
        reported as a deliberate exclusion.
        """
        by_subject = {
            query.subject: query
            for query in plan
            if query.kind is QueryKind.MANDATORY_SOURCE and query.subject
        }

        rows: list[SourceCoverage] = []
        for source in sources.mandatory:
            query = by_subject.get(source.domain)
            if query is None:
                exclusion_status, exclusion_reason = (
                    (SourceCheckStatus.NOT_ATTEMPTED, "excluded from this deliberately scoped run")
                    if scoped
                    else (
                        SourceCheckStatus.SOURCE_FAILED,
                        "no query was issued for this mandatory source",
                    )
                )
                rows.append(
                    SourceCoverage(
                        run_id=run_id,
                        source_name=source.name,
                        source_url=f"https://{source.domain}",
                        status=exclusion_status,
                        checked_at=checked_at,
                        failure_reason=exclusion_reason,
                    )
                )
                continue

            outcome = outcomes.get(query.query_id)
            items: int
            reason: str | None
            if outcome is None:
                status = SourceCheckStatus.SOURCE_FAILED
                items, reason = 0, "the query was planned but never executed"
            else:
                items, reason = outcome
                if reason is not None:
                    # Our retrieval failed. Not evidence the source is down -
                    # searching about a source cannot establish that - so this
                    # is SOURCE_FAILED, never SOURCE_UNAVAILABLE.
                    status = SourceCheckStatus.SOURCE_FAILED
                elif items:
                    status = SourceCheckStatus.CHECKED
                else:
                    # A successful search that matched nothing. A valid
                    # answer, not a failure.
                    status = SourceCheckStatus.NO_NEW_CONTENT

            rows.append(
                SourceCoverage(
                    run_id=run_id,
                    source_name=source.name,
                    source_url=f"https://{source.domain}",
                    status=status,
                    checked_at=checked_at,
                    items_found=items,
                    failure_reason=reason,
                )
            )
        return tuple(rows)


def research_run_for(result: CollectionResult, *, started_at: datetime) -> ResearchRun:
    """Summarise a collection result as a ``ResearchRun`` record.

    Failed when any query failed - a run that half-worked should not read as
    a clean success in the audit trail.
    """
    return ResearchRun(
        run_id=result.run_id,
        started_at=started_at,
        completed_at=datetime.now(UTC),
        status=RunStatus.FAILED if result.errors else RunStatus.COMPLETED,
        notes=(
            f"{result.query_count} queries, {result.result_count} results, "
            f"{len(result.errors)} failed"
        ),
    )
