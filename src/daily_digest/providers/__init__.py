"""Search and model provider interfaces and adapters.

Application logic depends on the interfaces here, never on a specific vendor
(brief section 4.1).
"""

from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.providers.brave import BRAVE_ENDPOINT, BraveSearchProvider
from daily_digest.providers.errors import (
    ProviderAuthError,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransientError,
)

__all__ = [
    "BRAVE_ENDPOINT",
    "BraveSearchProvider",
    "ProviderAuthError",
    "ProviderError",
    "ProviderNotConfiguredError",
    "ProviderRateLimitError",
    "ProviderResponseError",
    "ProviderTransientError",
    "SearchProvider",
    "SearchRequest",
    "SearchResponse",
]
