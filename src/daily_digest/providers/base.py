"""The search provider interface.

Deliberately small. It abstracts exactly what is needed to run the Brave
implementation today and to drop in a replacement later - a request, a
normalised response, and a name. No registry, no plugin discovery, no
capability negotiation; none of that has a caller yet.
"""

from abc import ABC, abstractmethod

from pydantic import Field

from daily_digest.models.common import DomainModel
from daily_digest.models.search import SearchResult


class SearchRequest(DomainModel):
    """One search to perform.

    Only the parameters that vary per query live here. Region, language and
    credentials are provider configuration, set once when the provider is
    constructed.
    """

    query: str = Field(min_length=1)
    max_results: int = Field(default=10, ge=1, le=50)

    freshness_days: int | None = None
    """Restrict to pages from the last N days, where the provider supports it."""


class SearchResponse(DomainModel):
    """A provider's answer, already normalised."""

    provider: str = Field(min_length=1)
    query_id: str = Field(min_length=1)
    results: tuple[SearchResult, ...] = ()
    elapsed_seconds: float = Field(ge=0.0)
    retry_count: int = Field(default=0, ge=0)

    raw_payload: str | None = None
    """The unparsed provider body.

    Populated only when the provider was built with ``capture_raw``. Normal
    runs leave this ``None`` so that run artefacts do not accumulate copies of
    provider responses (ADR-0008).
    """


class SearchProvider(ABC):
    """A source of web search results.

    Implementations translate provider-specific responses into
    :class:`SearchResult`, and provider-specific failures into the
    :mod:`daily_digest.providers.errors` hierarchy, so callers never branch on
    a provider's own error shapes.
    """

    name: str

    @abstractmethod
    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        """Run one search.

        Raises:
            ProviderError: any failure, classified by the error hierarchy.
        """
