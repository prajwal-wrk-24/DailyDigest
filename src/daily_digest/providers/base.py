"""The search provider interface.

Deliberately small. It abstracts exactly what is needed to run the Brave
implementation today and to drop in a replacement later - a request, a
normalised response, and a name. No registry, no plugin discovery, no
capability negotiation; none of that has a caller yet.
"""

import re
from abc import ABC, abstractmethod
from typing import Final

from pydantic import Field, field_validator

from daily_digest.models.common import DomainModel
from daily_digest.models.search import SearchResult

_DOMAIN: Final = re.compile(r"[a-z0-9.-]+\.[a-z]{2,}")
"""The same bare-domain shape ``MandatorySource.domain`` accepts."""


class SearchRequest(DomainModel):
    """One search to perform.

    Only the parameters that vary per query live here. Region, language and
    credentials are provider configuration, set once when the provider is
    constructed.
    """

    query: str = Field(min_length=1)
    max_results: int = Field(default=10, ge=1, le=50)

    freshness_days: int | None = None
    """Restrict to pages from the last N days, where the provider supports it.

    A retrieval filter on the provider's own page-date metadata, never evidence
    that the underlying development is recent (``docs/architecture.md`` 7.1a).
    Each provider expresses it its own way and rejects values it cannot."""

    include_domains: tuple[str, ...] = ()
    """Restrict results to these domains, where the provider has a parameter
    for it (Exa does; Brave does not, and rejects a non-empty value rather than
    silently ignoring it). Bare domains only - ``zatca.gov.sa``, not a URL.
    Empty means no restriction, which is every existing request."""

    @field_validator("include_domains")
    @classmethod
    def _bare_domains(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        bad = [domain for domain in value if not _DOMAIN.fullmatch(domain)]
        if bad:
            raise ValueError(f"include_domains must be bare domains, got {bad}")
        return value


class SearchResponse(DomainModel):
    """A provider's answer, already normalised."""

    provider: str = Field(min_length=1)
    query_id: str = Field(min_length=1)
    results: tuple[SearchResult, ...] = ()
    elapsed_seconds: float = Field(ge=0.0)
    retry_count: int = Field(default=0, ge=0)

    reported_cost_usd: float | None = Field(default=None, ge=0.0)
    """The provider's own reported cost for this request, when it reports one
    (Exa does, Brave does not). Never estimated here: ``None`` means unknown."""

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
