"""Contracts for retrieval, before any interpretation happens.

A ``SearchResult`` is a normalised provider hit and nothing more. It is
deliberately **not** a ``CandidateEvent``: turning retrieved material into a
proposed development is Milestone 3's job, and keeping the two apart means a
retrieval bug cannot masquerade as an extraction bug.

Everything here is transient collection data. None of it is written to the
Story Ledger - see ADR-0008.
"""

from datetime import date

from pydantic import Field, HttpUrl

from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.enums import QueryKind
from daily_digest.models.operations import ProviderUsage, SourceCoverage


class SearchQuery(DomainModel):
    """One query the system decided to issue.

    Constructed deterministically from configuration and persisted with the
    run, so what was asked is always inspectable after the fact.
    """

    query_id: str = Field(min_length=1)
    """Stable slug, e.g. ``carrier:maersk``. Used to name run artefacts."""

    text: str = Field(min_length=1)
    kind: QueryKind

    subject: str | None = None
    """The carrier, corridor or source this query is about, where it has one."""


class SearchResult(DomainModel):
    """One normalised hit from a search provider."""

    title: str = Field(min_length=1)
    url: HttpUrl
    publisher: str | None = None
    """Publisher name, or the hostname where the provider gives no better."""

    snippet: str = ""

    publication_date: date | None = None
    """When the page was published, where the provider reports it.

    Frequently absent. Kept strictly separate from ``retrieved_at`` - the
    distinction between when something was published and when we saw it is
    load-bearing for the whole system (brief section 6).
    """

    retrieved_at: UtcDatetime
    provider: str = Field(min_length=1)
    query_id: str = Field(min_length=1)
    """The query that produced this hit, for traceability."""


class CollectionError(DomainModel):
    """A query that could not be completed."""

    query_id: str = Field(min_length=1)
    error_type: str = Field(min_length=1)
    message: str = Field(min_length=1)


class CollectionResult(DomainModel):
    """Everything one collection run produced.

    Holds retrieved material, proof of what was checked, and what it cost.
    Nothing here is persisted beyond the gitignored run directory.
    """

    run_id: str = Field(min_length=1)
    queries: tuple[SearchQuery, ...] = ()
    results: tuple[SearchResult, ...] = ()
    coverage: tuple[SourceCoverage, ...] = ()
    errors: tuple[CollectionError, ...] = ()
    usage: ProviderUsage

    @property
    def query_count(self) -> int:
        """How many queries were issued."""
        return len(self.queries)

    @property
    def result_count(self) -> int:
        """How many normalised results were returned in total."""
        return len(self.results)
