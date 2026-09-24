"""Builders for Brave-shaped payloads and collection fixtures."""

import json
from typing import Any

import httpx
from pydantic import SecretStr

from daily_digest.config.schema import (
    CarriersConfig,
    CollectionConfig,
    CorridorsConfig,
    SourcesConfig,
)
from daily_digest.providers.brave import BraveSearchProvider

API_KEY = "test-key-not-a-real-credential"
API_SECRET = SecretStr(API_KEY)


def brave_result(**overrides: Any) -> dict[str, Any]:
    """One entry in a Brave ``web.results`` array."""
    entry: dict[str, Any] = {
        "title": "Maersk adds Jebel Ali call to Gulf service",
        "url": "https://www.example-shipping-news.com/articles/gulf-service",
        "description": "The carrier will call weekly at Jebel Ali from March.",
        "page_age": "2026-02-25T08:00:00Z",
        "profile": {"name": "Example Shipping News"},
    }
    return entry | overrides


def brave_payload(*results: dict[str, Any]) -> dict[str, Any]:
    """A Brave web-search response body."""
    return {"type": "search", "web": {"type": "search", "results": list(results)}}


def mock_provider(
    *responses: httpx.Response,
    capture_raw: bool = False,
    max_attempts: int = 3,
) -> tuple[BraveSearchProvider, list[httpx.Request]]:
    """A Brave provider wired to a scripted transport.

    Responses are returned in order; the last one repeats if more requests
    arrive. Returns the captured requests so tests can assert on headers and
    parameters without ever touching the network.
    """
    requests: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = BraveSearchProvider(
        API_SECRET,
        client=client,
        capture_raw=capture_raw,
        max_attempts=max_attempts,
        sleep=lambda _seconds: None,
    )
    return provider, requests


def json_response(payload: dict[str, Any], status_code: int = 200) -> httpx.Response:
    """A JSON HTTP response for the mock transport."""
    return httpx.Response(status_code, text=json.dumps(payload))


def make_collection_config(**overrides: Any) -> CollectionConfig:
    """Collection caps small enough to keep tests fast."""
    fields: dict[str, Any] = {
        "max_queries_per_run": 25,
        "max_results_per_query": 3,
        "freshness_days": 7,
        "request_timeout_seconds": 5.0,
        "max_retry_attempts": 2,
    }
    return CollectionConfig(**(fields | overrides))


def make_carriers(*names: str) -> CarriersConfig:
    """A carriers config from bare names."""
    return CarriersConfig.model_validate(
        {"carriers": [{"name": name} for name in (names or ("Maersk", "MSC"))]}
    )


def make_corridors(*names: str) -> CorridorsConfig:
    """A corridors config from bare names."""
    return CorridorsConfig.model_validate(
        {
            "corridors": [
                {
                    "name": name,
                    "terms": [name],
                    "reason": "test",
                    "monitored_by": ["SHIPPING_MARITIME"],
                }
                for name in (names or ("Gulf-Asia",))
            ]
        }
    )


def make_sources(*domains: str) -> SourcesConfig:
    """A mandatory-sources config from bare domains."""
    return SourcesConfig.model_validate(
        {
            "mandatory": [
                {
                    "name": domain,
                    "domain": domain,
                    "tier": "TIER_1",
                    "source_type": "GOVERNMENT",
                    "monitored_by": ["SHIPPING_MARITIME"],
                }
                for domain in (domains or ("wam.ae",))
            ]
        }
    )
