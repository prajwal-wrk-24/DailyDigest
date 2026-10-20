"""Flex processing for a Sol stage: the request, the one permitted fallback, and the accounting.

Every test drives ``httpx.MockTransport``; nothing reaches the network. The rules under test:

* Standard sends no ``service_tier`` (requests are unchanged); Flex sends ``"flex"``.
* Only a *confirmed* 429 "Resource Unavailable" on a Flex request is answered with a Standard
  request. A timeout, a 5xx, a connection error, an ordinary rate limit, a spent quota and any
  unrecognised 429 are never answered with a different tier.
* The tier the response reports, not the one requested, prices the call.
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, SecretStr

from daily_digest.config import load_models_config, load_pricing_config
from daily_digest.config.schema import StageModelConfig
from daily_digest.providers import (
    ModelRequest,
    OpenAIProvider,
    ProviderAuthError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderTransientError,
)
from daily_digest.providers.openai import FlexCapacityUnavailableError
from daily_digest.telemetry.context import Stage, call_scope, command_scope
from tests.factories_openai import openai_output_text
from tests.factories_telemetry import (
    RecordingSink,
    json_response,
    openai_body,
    telemetry_client,
)

REPO = Path(__file__).resolve().parent.parent
REQUEST = ModelRequest(instructions="Verify.", input="Packet.")


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    ok: bool


def answered(tier: str | None = "flex", **usage: Any) -> httpx.Response:
    return json_response(
        200, openai_body(output=[openai_output_text({"ok": True})], tier=tier, **usage)
    )


def unavailable(**fields: str) -> httpx.Response:
    error = {"message": "Resource Unavailable", "type": "resource_unavailable"} | fields
    return json_response(429, {"error": error})


def provider_for(
    *responses: httpx.Response | Exception,
    tier: str | None = "flex",
    attempts: int = 3,
) -> tuple[OpenAIProvider, list[httpx.Request], list[float]]:
    seen: list[httpx.Request] = []
    slept: list[float] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item

    provider = OpenAIProvider(
        SecretStr("k"),
        model="gpt-6-sol",
        reasoning_effort="high",
        service_tier=tier,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        max_attempts=attempts,
        sleep=slept.append,
    )
    return provider, seen, slept


def tiers(seen: list[httpx.Request]) -> list[str | None]:
    return [json.loads(r.content).get("service_tier") for r in seen]


def ask(provider: OpenAIProvider) -> Any:
    return provider.generate(REQUEST, response_model=Answer, call_id="cnd")


class TestTheRequest:
    def test_standard_sends_no_tier_field_at_all(self) -> None:
        provider, seen, _ = provider_for(answered("default"), tier=None)
        ask(provider)
        assert "service_tier" not in json.loads(seen[0].content)

    def test_flex_sends_flex_and_changes_nothing_else(self) -> None:
        standard, seen_standard, _ = provider_for(answered("default"), tier=None)
        flex, seen_flex, _ = provider_for(answered("flex"))
        ask(standard)
        ask(flex)
        flex_body, standard_body = (
            json.loads(seen_flex[0].content),
            json.loads(seen_standard[0].content),
        )
        assert flex_body.pop("service_tier") == "flex"
        assert flex_body == standard_body  # model, effort, prompt, schema: identical
        assert flex_body["reasoning"] == {"effort": "high"}

    @pytest.mark.parametrize("bad", ["auto", "default", "priority", "Flex", ""])
    def test_only_flex_is_a_requestable_tier(self, bad: str) -> None:
        with pytest.raises(ValueError, match="service_tier"):
            OpenAIProvider(SecretStr("k"), model="gpt-6-sol", service_tier=bad)

    @pytest.mark.parametrize("served", ["flex", "default", None])
    def test_the_response_carries_the_tier_it_reports(self, served: str | None) -> None:
        provider, _, _ = provider_for(answered(served))
        assert ask(provider).service_tier == served


class TestTheOnePermittedFallback:
    @pytest.mark.parametrize(
        "body",
        [
            {"error": {"code": "resource_unavailable", "message": "no capacity"}},
            {"error": {"type": "resource_unavailable", "message": "no capacity"}},
            {"error": {"message": "429 Resource Unavailable: Flex capacity is exhausted"}},
            {"error": {"code": "Resource-Unavailable"}},
        ],
    )
    def test_a_confirmed_capacity_refusal_is_answered_with_one_standard_request(
        self, body: dict[str, Any]
    ) -> None:
        provider, seen, slept = provider_for(json_response(429, body), answered("default"))

        response = ask(provider)

        assert response.parsed == Answer(ok=True) and response.service_tier == "default"
        assert tiers(seen) == ["flex", None]
        assert slept == [] and response.retry_count == 0  # not a retry: no wait, no attempt used
        first, second = (json.loads(r.content) for r in seen)
        second_without_tier = {k: v for k, v in first.items() if k != "service_tier"}
        assert second == second_without_tier  # the same request, minus the tier

    def test_the_fallback_does_not_spend_an_attempt(self) -> None:
        provider, seen, _ = provider_for(unavailable(), answered("default"), attempts=1)
        assert ask(provider).parsed == Answer(ok=True)
        assert len(seen) == 2

    def test_the_rest_of_the_call_stays_on_standard(self) -> None:
        provider, seen, slept = provider_for(
            unavailable(), httpx.Response(503, text="down"), answered("default")
        )
        assert ask(provider).retry_count == 1
        assert tiers(seen) == ["flex", None, None]  # never back to Flex after falling back
        assert len(slept) == 1

    def test_a_failing_standard_request_surfaces_its_own_error(self) -> None:
        provider, seen, _ = provider_for(unavailable(), httpx.Response(401, text="no"))
        with pytest.raises(ProviderAuthError):
            ask(provider)
        assert tiers(seen) == ["flex", None]

    def test_the_next_call_tries_flex_again(self) -> None:
        provider, seen, _ = provider_for(unavailable(), answered("default"), answered("flex"))
        ask(provider)
        ask(provider)
        assert tiers(seen) == ["flex", None, "flex"]

    def test_the_marker_error_is_not_a_rate_limit_or_transient_error(self) -> None:
        assert not issubclass(FlexCapacityUnavailableError, ProviderRateLimitError)
        assert not issubclass(FlexCapacityUnavailableError, ProviderTransientError)


class TestNothingElseChangesTier:
    """Each of these may have been billed or may clear: same-tier rules, never Standard."""

    def test_a_timeout_retries_on_flex_and_never_falls_back(self) -> None:
        provider, seen, _ = provider_for(httpx.ReadTimeout("slow"), answered("flex"))
        assert ask(provider).retry_count == 1
        assert tiers(seen) == ["flex", "flex"]

    def test_an_exhausted_timeout_budget_fails_without_a_standard_request(self) -> None:
        provider, seen, _ = provider_for(httpx.ReadTimeout("slow"))
        with pytest.raises(ProviderTransientError, match="timed out"):
            ask(provider)
        assert tiers(seen) == ["flex", "flex", "flex"]

    @pytest.mark.parametrize(
        "failure",
        [
            httpx.ConnectError("no route"),
            httpx.Response(500, text="boom"),
            httpx.Response(503, text="down"),
            httpx.Response(408, text="timeout"),
        ],
    )
    def test_server_and_network_failures_never_fall_back(
        self, failure: httpx.Response | Exception
    ) -> None:
        provider, seen, _ = provider_for(failure, attempts=2)
        with pytest.raises((ProviderTransientError, Exception)):
            ask(provider)
        assert None not in tiers(seen)

    @pytest.mark.parametrize(
        "response",
        [
            json_response(429, {"error": {"code": "rate_limit_exceeded", "message": "slow down"}}),
            json_response(429, {"error": {"message": "Too many requests"}}),
            json_response(429, {"error": {"code": "unavailable"}}),
            httpx.Response(429, text="Resource Unavailable"),  # not JSON: not confirmed
            httpx.Response(429, text=""),
            json_response(429, ["Resource Unavailable"]),
            json_response(429, {"error": "Resource Unavailable"}),
        ],
    )
    def test_an_ambiguous_429_is_an_ordinary_rate_limit_on_the_same_tier(
        self, response: httpx.Response
    ) -> None:
        provider, seen, slept = provider_for(response)
        with pytest.raises(ProviderRateLimitError):
            ask(provider)
        assert tiers(seen) == ["flex", "flex", "flex"]
        assert len(slept) == 2  # the usual backoff

    def test_a_spent_quota_is_never_a_capacity_refusal(self) -> None:
        body = {"error": {"code": "insufficient_quota", "message": "Resource Unavailable"}}
        provider, seen, _ = provider_for(json_response(429, body))
        with pytest.raises(ProviderQuotaExhaustedError):
            ask(provider)
        assert tiers(seen) == ["flex"]

    def test_a_standard_provider_never_reads_a_capacity_refusal_as_one(self) -> None:
        provider, seen, _ = provider_for(unavailable(), tier=None)
        with pytest.raises(ProviderRateLimitError):
            ask(provider)
        assert tiers(seen) == [None, None, None]

    def test_every_request_is_visible_to_the_transport(self) -> None:
        # No SDK and no transport-level retry hide a request: attempts == requests sent.
        provider, seen, _ = provider_for(httpx.ConnectError("x"), attempts=1)
        with pytest.raises(ProviderTransientError):
            ask(provider)
        assert len(seen) == 1


class TestAccounting:
    def test_the_fallback_is_two_rows_and_the_served_tier_prices_the_call(self) -> None:
        sink = RecordingSink()
        pricing = load_pricing_config(REPO / "config")
        seen: list[httpx.Request] = []
        queue = [unavailable(), answered("default", input_tokens=1000, output_tokens=100)]

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return queue.pop(0)

        provider = OpenAIProvider(
            SecretStr("k"),
            model="gpt-6-sol",
            reasoning_effort="high",
            service_tier="flex",
            client=telemetry_client(sink, handler, config=pricing),
            sleep=lambda _s: None,
        )
        with (
            command_scope(
                run_id="shadow-daily-2026-10-18-asia-dubai", run_kind="daily", attempt_number=1
            ),
            call_scope(Stage.VERIFICATION),
        ):
            ask(provider)

        refused, served = sink.records
        assert (refused.http_status, refused.success) == (429, False)
        assert refused.estimated_cost_usd is None  # the refusal is unpriced, never a guess
        assert served.service_tier == "default"
        assert (refused.logical_call_id, served.retry_number) == (served.logical_call_id, 1)
        # Requested Flex, served Standard: priced at the Standard rate.
        assert served.estimated_cost_usd == Decimal("0.003")  # 1000*2/1M + 100*10/1M

    def test_a_flex_response_is_priced_at_exactly_half_standard(self) -> None:
        pricing = load_pricing_config(REPO / "config")
        costs: dict[str, Decimal] = {}
        for tier in ("default", "flex"):
            sink = RecordingSink()
            provider = OpenAIProvider(
                SecretStr("k"),
                model="gpt-6-sol",
                service_tier="flex",
                client=telemetry_client(
                    sink,
                    lambda _r, tier=tier: answered(  # type: ignore[misc]
                        tier, input_tokens=5000, cached=2000, output_tokens=800
                    ),
                    config=pricing,
                ),
            )
            with (
                command_scope(
                    run_id="shadow-daily-2026-10-18-asia-dubai", run_kind="daily", attempt_number=1
                ),
                call_scope(Stage.VERIFICATION),
            ):
                ask(provider)
            (row,) = sink.records
            assert row.service_tier == tier and row.estimated_cost_usd is not None
            costs[tier] = row.estimated_cost_usd
        assert costs["flex"] * 2 == costs["default"]

    def test_a_flex_response_for_a_model_with_no_flex_entry_is_left_unpriced(self) -> None:
        sink = RecordingSink()
        pricing = load_pricing_config(REPO / "config")
        provider = OpenAIProvider(
            SecretStr("k"),
            model="gpt-6-luna",
            client=telemetry_client(sink, lambda _r: answered("flex"), config=pricing),
        )
        with (
            command_scope(
                run_id="shadow-daily-2026-10-18-asia-dubai", run_kind="daily", attempt_number=1
            ),
            call_scope(Stage.CANDIDATE_EXTRACTION),
        ):
            ask(provider)
        (row,) = sink.records
        assert row.service_tier == "flex" and row.estimated_cost_usd is None  # NULL, never 0


class TestConfiguration:
    def test_a_stage_defaults_to_standard(self) -> None:
        assert StageModelConfig(provider="openai", model="m").service_tier == "standard"

    def test_an_unknown_tier_is_refused(self) -> None:
        with pytest.raises(ValueError):
            StageModelConfig.model_validate(
                {"provider": "openai", "model": "m", "service_tier": "x"}
            )

    def test_the_shipped_configuration_runs_only_verification_on_flex(self) -> None:
        stages = load_models_config(REPO / "config").stages
        assert {name: s.service_tier for name, s in stages.items()} == dict.fromkeys(
            stages, "standard"
        ) | {"verification": "flex"}
        assert stages["verification"].model == "gpt-6-sol"
        assert stages["verification"].reasoning_effort == "high"

    def test_the_shipped_flex_price_is_half_of_standard_in_every_column(self) -> None:
        prices = load_pricing_config(REPO / "config")
        on = date(2026, 10, 18)
        standard = prices.entry_for("openai", "gpt-6-sol", "default", on)
        flex = prices.entry_for("openai", "gpt-6-sol", "flex", on)
        assert standard is not None and flex is not None
        for std_band, flex_band in zip(standard.bands, flex.bands, strict=True):
            assert flex_band.max_input_tokens == std_band.max_input_tokens
            for column in (
                "input_per_million",
                "cached_input_per_million",
                "cache_write_per_million",
            ):
                assert getattr(flex_band.tokens, column) * 2 == getattr(std_band.tokens, column)
        # Long-context output is 15 -> 7.50 (also half); short is 10 -> 5.
        assert [b.tokens.output_per_million * 2 for b in flex.bands] == [
            b.tokens.output_per_million for b in standard.bands
        ]
