"""Search and model provider interfaces and adapters.

Application logic depends on the interfaces here, never on a specific vendor
(brief section 4.1).
"""

from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.providers.brave import BRAVE_ENDPOINT, FRESHNESS_CODES, BraveSearchProvider
from daily_digest.providers.errors import (
    ProviderAuthError,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransientError,
)
from daily_digest.providers.exa import EXA_ENDPOINT, ExaSearchProvider
from daily_digest.providers.model import ModelProvider, ModelRequest, ModelResponse
from daily_digest.providers.openai import OPENAI_RESPONSES_ENDPOINT, OpenAIProvider

__all__ = [
    "BRAVE_ENDPOINT",
    "EXA_ENDPOINT",
    "FRESHNESS_CODES",
    "OPENAI_RESPONSES_ENDPOINT",
    "BraveSearchProvider",
    "ExaSearchProvider",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
    "OpenAIProvider",
    "ProviderAuthError",
    "ProviderError",
    "ProviderNotConfiguredError",
    "ProviderQuotaExhaustedError",
    "ProviderRateLimitError",
    "ProviderResponseError",
    "ProviderTransientError",
    "SearchProvider",
    "SearchRequest",
    "SearchResponse",
]
