"""Builders for the provider-call telemetry tests (ADR-0032): scripted HTTP, a recording sink,
a pricing config, and a way to make the scripted pipeline providers send real requests."""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from daily_digest.config.schema import PricingConfig
from daily_digest.providers.base import SearchRequest, SearchResponse
from daily_digest.providers.model import ModelRequest, ModelResponse
from daily_digest.telemetry.client import TelemetryClient
from daily_digest.telemetry.observe import brave_observation, openai_observation
from daily_digest.telemetry.records import ProviderCallRecord
from tests.factories_shadow import ScriptedModel, ScriptedSearch

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
OPENAI_URL = "https://api.openai.com/v1/responses"

LUNA_STAGES = {"extraction", "duplicate_adjudication"}


class RecordingSink:
    """Keeps every record in memory, and remembers being closed."""

    def __init__(self) -> None:
        self.records: list[ProviderCallRecord] = []
        self.closed = False

    def record(self, call: ProviderCallRecord) -> None:
        self.records.append(call)

    def close(self) -> None:
        self.closed = True


class FailingSink:
    """A sink that violates its own contract by raising: the client must still be safe."""

    def record(self, call: ProviderCallRecord) -> None:
        raise RuntimeError("telemetry is broken")

    def close(self) -> None:
        return None


def pricing(*entries: dict[str, Any]) -> PricingConfig:
    return PricingConfig.model_validate({"prices": list(entries)})


def token_price(
    product: str = "gpt-6-sol",
    *,
    tier: str | None = "default",
    effective_from: str = "2020-01-01",
    bands: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "provider": "openai",
        "product": product,
        "service_tier": tier,
        "effective_from": effective_from,
        "retrieved_on": effective_from,
        "source": "https://example.test/pricing",
        "bands": bands
        or [
            {
                "name": "short",
                "max_input_tokens": 272000,
                "tokens": {
                    "input_per_million": "2.00",
                    "cached_input_per_million": "0.20",
                    "cache_write_per_million": "2.50",
                    "output_per_million": "10.00",
                },
            },
            {
                "name": "long",
                "tokens": {
                    "input_per_million": "4.00",
                    "cached_input_per_million": "0.40",
                    "cache_write_per_million": "5.00",
                    "output_per_million": "15.00",
                },
            },
        ],
    }


def request_price(effective_from: str = "2020-01-01", per_thousand: str = "5.00") -> dict[str, Any]:
    return {
        "provider": "brave",
        "product": "web_search",
        "effective_from": effective_from,
        "retrieved_on": effective_from,
        "source": "https://example.test/brave",
        "requests": {"per_thousand_requests": per_thousand},
    }


STANDARD_PRICING = pricing(token_price("gpt-6-sol"), token_price("gpt-6-luna"), request_price())


def openai_body(
    *,
    input_tokens: int | None = 100,
    output_tokens: int | None = 20,
    cached: int | None = 0,
    cache_write: int | None = 0,
    reasoning: int | None = 0,
    tier: str | None = "default",
    status: str = "completed",
    **more: Any,
) -> dict[str, Any]:
    """A Responses API body, with usage fields left out when given as ``None``."""
    usage: dict[str, Any] = {}
    if input_tokens is not None:
        usage["input_tokens"] = input_tokens
    if output_tokens is not None:
        usage["output_tokens"] = output_tokens
    details: dict[str, Any] = {}
    if cached is not None:
        details["cached_tokens"] = cached
    if cache_write is not None:
        details["cache_write_tokens"] = cache_write
    if details:
        usage["input_tokens_details"] = details
    if reasoning is not None:
        usage["output_tokens_details"] = {"reasoning_tokens": reasoning}
    body: dict[str, Any] = {
        "id": "resp_1",
        "model": "gpt-6-sol-2026-10-01",
        "status": status,
        "output": [],
        "usage": usage,
    }
    if tier is not None:
        body["service_tier"] = tier
    return body | more


def openai_request(model: str = "gpt-6-sol", effort: str | None = "high") -> httpx.Request:
    body: dict[str, Any] = {"model": model, "input": "x"}
    if effort is not None:
        body["reasoning"] = {"effort": effort}
    return httpx.Request("POST", OPENAI_URL, json=body)


def brave_request() -> httpx.Request:
    return httpx.Request("GET", BRAVE_URL, params={"q": "port"})


def json_response(status: int, body: Any, **headers: str) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(body).encode(), headers=headers)


def telemetry_client(
    sink: Any,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    brave: bool = False,
    config: PricingConfig = STANDARD_PRICING,
    **options: Any,
) -> TelemetryClient:
    return TelemetryClient(
        sink=sink,
        observe=brave_observation if brave else openai_observation,
        pricing=config,
        transport=httpx.MockTransport(handler),
        **options,
    )


@dataclass
class SpentCalls:
    """The two HTTP clients a scripted pipeline spends through, and what they answered."""

    sink: Any
    openai_requests: list[httpx.Request] = field(default_factory=list)
    brave_requests: list[httpx.Request] = field(default_factory=list)
    during: Callable[[], None] | None = None
    """Called as each scripted request is answered, i.e. while a run is in progress."""

    def brave(self, request: httpx.Request) -> httpx.Response:
        self.brave_requests.append(request)
        if self.during is not None:
            self.during()
        return json_response(200, {"web": {"results": []}})

    def openai(self, request: httpx.Request) -> httpx.Response:
        self.openai_requests.append(request)
        if self.during is not None:
            self.during()
        return json_response(200, openai_body())


def route_scripted_through(
    patched: pytest.MonkeyPatch, brave_client: httpx.Client, openai_client: httpx.Client
) -> None:
    """Make each ``ScriptedSearch.search`` and ``ScriptedModel.generate`` first send one real
    request over the given client (a paid request that has happened), then do what it always
    did, including raising its scripted failure."""
    real_search, real_generate = ScriptedSearch.search, ScriptedModel.generate

    def search(self: ScriptedSearch, request: SearchRequest, *, query_id: str) -> SearchResponse:
        brave_client.get(BRAVE_URL, params={"q": request.query, "qid": query_id})
        return real_search(self, request, query_id=query_id)

    def generate(
        self: ScriptedModel,
        request: ModelRequest,
        *,
        response_model: Any,
        call_id: str,
        json_schema: dict[str, Any] | None = None,
    ) -> ModelResponse[Any]:
        model = "gpt-6-luna" if self.stage in LUNA_STAGES else "gpt-6-sol"
        openai_client.post(OPENAI_URL, json={"model": model, "reasoning": {"effort": "high"}})
        return real_generate(
            self,
            request,
            response_model=response_model,
            call_id=call_id,
            json_schema=json_schema,
        )

    patched.setattr(ScriptedSearch, "search", search)
    patched.setattr(ScriptedModel, "generate", generate)


@contextmanager
def scripted_pipeline_spends(
    monkeypatch: pytest.MonkeyPatch, sink: Any, config: PricingConfig = STANDARD_PRICING
) -> Iterator[SpentCalls]:
    """Make the scripted providers send one real request per call through telemetry clients.

    Each ``ScriptedSearch.search`` and ``ScriptedModel.generate`` first sends a request over a
    ``TelemetryClient`` on a mock transport (a paid request that has happened), then does what
    it always did, including raising its scripted failure.
    """
    spent = SpentCalls(sink)
    brave_client = telemetry_client(sink, spent.brave, brave=True, config=config)
    openai_client = telemetry_client(sink, spent.openai, config=config)
    try:
        with monkeypatch.context() as patched:  # undone on exit, so a second use starts clean
            route_scripted_through(patched, brave_client, openai_client)
            yield spent
    finally:
        brave_client.close()
        openai_client.close()


NOW = datetime(2026, 10, 7, 12, 0, tzinfo=UTC)
