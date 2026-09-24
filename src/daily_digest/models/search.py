"""Contracts for retrieval, before any interpretation happens.

A ``SearchResult`` is a normalised provider hit and nothing more. It is
deliberately **not** a ``CandidateEvent``: turning retrieved material into a
proposed development is Milestone 3's job, and keeping the two apart means a
retrieval bug cannot masquerade as an extraction bug.

Everything here is transient collection data. None of it is written to the
Story Ledger - see ADR-0008.
"""

from datetime import date
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field, HttpUrl

from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.enums import QueryKind
from daily_digest.models.operations import ProviderUsage, SourceCoverage

_TRACKING_PARAMETERS: Final[frozenset[str]] = frozenset(
    {"gclid", "fbclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "_ga"}
)
"""Query parameters that identify a campaign or click, never the page."""

_DEFAULT_PORTS: Final[dict[str, int]] = {"http": 80, "https": 443}


def canonical_url(url: str) -> str:
    """A comparison key for recognising the same page reached twice in one run.

    Deliberately conservative - it only removes what cannot change which page
    is served: scheme and host case, a default port, the fragment, a trailing
    path slash, and click-tracking parameters (``utm_*`` and the common click
    ids). Every other query parameter is kept, in order, because article URLs
    often depend on one. ``www.`` is not stripped and http is not equated with
    https: those are usually the same page but not always, and a missed
    duplicate costs one extra extraction while a wrong merge loses a page.

    A key only - the original URL is what provenance records.
    """
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if parts.port is not None and parts.port != _DEFAULT_PORTS.get(scheme):
        host = f"{host}:{parts.port}"
    path = parts.path.rstrip("/") or "/"
    query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMETERS
        ]
    )
    return urlunsplit((scheme, host, path, query, ""))


class ResultOrigin(DomainModel):
    """One (query, URL) pair that surfaced a page - provenance for a hit that
    was not extracted again because its canonical URL already had been."""

    query_id: str = Field(min_length=1)
    url: str = Field(min_length=1)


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

    @property
    def canonical_url(self) -> str:
        """The comparison key for this hit's page - see :func:`canonical_url`."""
        return canonical_url(str(self.url))

    @property
    def origin(self) -> ResultOrigin:
        """This hit's query and original URL."""
        return ResultOrigin(query_id=self.query_id, url=str(self.url))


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
