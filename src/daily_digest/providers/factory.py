"""Construct the configured search provider.

Two providers, one function - not a registry. Brave is production; Exa exists
for the Milestone 5.2 shadow evaluation and explicit ``--provider exa`` runs
(ADR-0016). Callers pass the name; nothing here chooses one on its own.
"""

from datetime import datetime

from daily_digest.config.schema import CollectionConfig, SearchProviderName
from daily_digest.config.settings import Settings
from daily_digest.providers.base import SearchProvider
from daily_digest.providers.brave import BraveSearchProvider
from daily_digest.providers.exa import ExaSearchProvider


def build_search_provider(
    name: SearchProviderName,
    *,
    settings: Settings,
    collection: CollectionConfig,
    capture_raw: bool = False,
    reference_time: datetime | None = None,
) -> BraveSearchProvider | ExaSearchProvider:
    """The named provider, built from settings and collection limits.

    Args:
        reference_time: Exa only - the fixed instant ``freshness_days``
            counts back from. Brave's freshness codes are relative to Brave's
            own clock, so it has no equivalent.

    Raises:
        ProviderNotConfiguredError: the provider's API key is not set.
    """
    if name == "exa":
        return ExaSearchProvider(
            settings.exa_api_key,
            max_attempts=collection.max_retry_attempts,
            capture_raw=capture_raw,
            reference_time=reference_time,
        )
    return BraveSearchProvider(
        settings.brave_search_api_key,
        timeout_seconds=collection.request_timeout_seconds,
        max_attempts=collection.max_retry_attempts,
        capture_raw=capture_raw,
    )


__all__ = ["SearchProvider", "build_search_provider"]
