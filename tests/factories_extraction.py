"""Builders for extraction fixtures: search results and a mocked model provider."""

from datetime import UTC, date, datetime
from typing import Any

import httpx
from pydantic import SecretStr

from daily_digest.config.schema import (
    CarriersConfig,
    CorridorsConfig,
    EventTypesConfig,
    MonitoringDomainConfig,
    SourcesConfig,
)
from daily_digest.models.enums import QueryKind
from daily_digest.models.search import SearchQuery, SearchResult
from daily_digest.providers.openai import OpenAIProvider

FIXED_RETRIEVED_AT = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


def make_search_result(**overrides: Any) -> SearchResult:
    fields: dict[str, Any] = {
        "title": "Maersk adds second weekly Jebel Ali call",
        "url": "https://www.example-shipping-news.com/maersk-jebel-ali",
        "publisher": "Example Shipping News",
        "snippet": "The carrier will double its Jebel Ali frequency from March.",
        "publication_date": date(2026, 2, 25),
        "retrieved_at": FIXED_RETRIEVED_AT,
        "provider": "brave",
        "query_id": "carrier:maersk",
    }
    return SearchResult(**(fields | overrides))


def make_search_query(**overrides: Any) -> SearchQuery:
    fields: dict[str, Any] = {
        "query_id": "carrier:maersk",
        "text": '"Maersk" container shipping',
        "kind": QueryKind.CARRIER,
        "subject": "Maersk",
    }
    return SearchQuery(**(fields | overrides))


def make_event_types(*, extra: list[dict[str, Any]] | None = None) -> EventTypesConfig:
    """A small taxonomy with a fallback, for extractor tests."""
    event_types = [
        {"id": "SERVICE_LAUNCH", "label": "Service Launch", "domain": "OCEAN_CARRIERS"},
        {"id": "BLANK_SAILING", "label": "Blank Sailing", "domain": "OCEAN_CARRIERS"},
        {
            "id": "OTHER_SHIPPING_EVENT",
            "label": "Other",
            "domain": "OCEAN_CARRIERS",
            "is_fallback": True,
        },
    ]
    return EventTypesConfig.model_validate({"event_types": event_types + (extra or [])})


def make_profile(**overrides: Any) -> MonitoringDomainConfig:
    """A Shipping-shaped monitoring-domain profile for extractor tests."""
    fields: dict[str, Any] = {
        "label": "Shipping & Maritime",
        "intelligence_domains": ["OCEAN_CARRIERS", "FREIGHT_SHIPPING_MARKETS"],
        "extraction_prompt": "shipping_extraction.md",
        "priority_geographies": ["United Arab Emirates", "Jebel Ali"],
    }
    fields.update(overrides)
    return MonitoringDomainConfig.model_validate(fields)


def make_corridors_config(*names: str) -> CorridorsConfig:
    return CorridorsConfig.model_validate(
        {
            "corridors": [
                {"name": n, "terms": [n], "reason": "test", "monitored_by": ["SHIPPING_MARITIME"]}
                for n in (names or ("Gulf-North Europe",))
            ]
        }
    )


def make_sources_config(*domains: str) -> SourcesConfig:
    return SourcesConfig.model_validate(
        {
            "mandatory": [
                {
                    "name": d,
                    "domain": d,
                    "tier": "TIER_1",
                    "source_type": "GOVERNMENT",
                    "monitored_by": ["SHIPPING_MARITIME"],
                }
                for d in (domains or ("wam.ae",))
            ]
        }
    )


def make_carriers_config(*names: str) -> CarriersConfig:
    """A small carrier set.

    With no arguments, mirrors the shipped configuration closely enough for
    verification tests: real names, an alias, and official domains, so
    primary-source query construction is exercised against the same shape
    production uses.
    """
    if names:
        return CarriersConfig.model_validate({"carriers": [{"name": n} for n in names]})
    return CarriersConfig.model_validate(
        {
            "carriers": [
                {"name": "Maersk", "aliases": ["Maersk Line"], "official_domain": "maersk.com"},
                {
                    "name": "Ocean Network Express",
                    "aliases": ["ONE"],
                    "official_domain": "one-line.com",
                },
            ]
        }
    )


OPENAI_API_KEY = SecretStr("test-openai-key-not-a-real-credential")


def mock_openai_provider(
    *responses: httpx.Response, model: str = "gpt-6-luna", max_attempts: int = 2
) -> OpenAIProvider:
    """An OpenAI provider on a scripted transport, for extractor-level tests
    that do not need to inspect individual requests."""
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return OpenAIProvider(
        OPENAI_API_KEY,
        model=model,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        max_attempts=max_attempts,
        sleep=lambda _s: None,
    )
