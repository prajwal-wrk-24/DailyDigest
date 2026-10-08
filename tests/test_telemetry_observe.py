"""One request and its response, read into an observation (ADR-0032).

OpenAI: usage, tier and model as reported. Brave: request units as billed. Never an invented
number: an unknown is None.
"""

import httpx
import pytest

from daily_digest.telemetry.observe import brave_observation, openai_observation
from tests.factories_telemetry import (
    brave_request,
    json_response,
    openai_body,
    openai_request,
)


def observe_openai(response: httpx.Response, **request: str | None):  # type: ignore[no-untyped-def]
    return openai_observation(openai_request(**request), response, None)  # type: ignore[arg-type]


class TestAnOrdinaryOpenAIResponse:
    def test_usage_tier_model_and_request_id_are_recorded(self) -> None:
        seen = observe_openai(
            json_response(
                200,
                openai_body(input_tokens=1200, output_tokens=300, cached=200, reasoning=120),
                **{"x-request-id": "req_abc"},
            )
        )

        assert seen.success and seen.http_status == 200 and seen.error_type is None
        assert (seen.provider, seen.operation) == ("openai", "responses")
        assert (seen.model, seen.served_model) == ("gpt-6-sol", "gpt-6-sol-2026-10-01")
        assert (seen.service_tier, seen.reasoning_effort) == ("default", "high")
        assert seen.provider_request_id == "req_abc"
        assert (seen.input_tokens, seen.cached_input_tokens) == (1200, 200)
        assert (seen.output_tokens, seen.reasoning_tokens) == (300, 120)
        assert seen.cache_write_tokens == 0 and seen.request_units is None
        assert seen.raw_usage is not None and seen.raw_usage["input_tokens"] == 1200

    def test_cached_and_cache_write_tokens_are_kept_apart(self) -> None:
        seen = observe_openai(
            json_response(200, openai_body(input_tokens=1000, cached=300, cache_write=200))
        )
        assert (seen.input_tokens, seen.cached_input_tokens, seen.cache_write_tokens) == (
            1000,
            300,
            200,
        )

    def test_missing_usage_is_unknown_not_zero(self) -> None:
        seen = observe_openai(json_response(200, {"status": "completed", "output": []}))
        assert seen.success
        assert seen.input_tokens is None and seen.output_tokens is None
        assert seen.cached_input_tokens is None and seen.reasoning_tokens is None
        assert seen.raw_usage is None

    def test_partly_reported_usage_leaves_the_rest_unknown(self) -> None:
        seen = observe_openai(
            json_response(
                200, openai_body(input_tokens=50, output_tokens=None, cached=None, reasoning=None)
            )
        )
        assert seen.input_tokens == 50
        assert seen.output_tokens is None and seen.cached_input_tokens is None

    def test_a_reported_zero_is_recorded_as_zero(self) -> None:
        seen = observe_openai(json_response(200, openai_body(cached=0, reasoning=0)))
        assert seen.cached_input_tokens == 0 and seen.reasoning_tokens == 0

    @pytest.mark.parametrize("bad", [True, -3, "7", 1.5, None])
    def test_a_count_that_is_not_a_count_is_unknown(self, bad: object) -> None:
        body = openai_body()
        body["usage"]["input_tokens"] = bad
        body["usage"]["output_tokens_details"]["reasoning_tokens"] = bad
        seen = observe_openai(json_response(200, body))
        assert seen.input_tokens is None and seen.reasoning_tokens is None

    def test_a_breakdown_larger_than_its_total_is_dropped_and_the_raw_usage_kept(self) -> None:
        seen = observe_openai(
            json_response(
                200,
                openai_body(input_tokens=10, cached=8, cache_write=5, output_tokens=4, reasoning=9),
            )
        )
        assert (seen.input_tokens, seen.output_tokens) == (10, 4)
        assert seen.cached_input_tokens is None and seen.cache_write_tokens is None
        assert seen.reasoning_tokens is None
        assert seen.raw_usage is not None
        assert seen.raw_usage["input_tokens_details"]["cached_tokens"] == 8

    def test_the_request_effort_and_model_are_optional(self) -> None:
        seen = observe_openai(json_response(200, openai_body()), model="gpt-6-luna", effort=None)
        assert (seen.model, seen.reasoning_effort) == ("gpt-6-luna", None)

    def test_an_unreadable_request_body_leaves_the_model_unknown(self) -> None:
        streamed = httpx.Request(
            "POST", "https://api.openai.com/v1/responses", content=iter([b"{}"])
        )
        seen = openai_observation(streamed, json_response(200, openai_body()), None)
        assert seen.model is None and seen.success

    def test_a_request_that_is_not_json_leaves_the_model_unknown(self) -> None:
        plain = httpx.Request("POST", "https://api.openai.com/v1/responses", content=b"not json")
        assert openai_observation(plain, json_response(200, openai_body()), None).model is None

    def test_a_response_with_no_tier_has_none(self) -> None:
        seen = observe_openai(json_response(200, openai_body(tier=None)))
        assert seen.service_tier is None


class TestAnAnsweredButUnusableOpenAIResponse:
    def test_an_incomplete_response_keeps_its_paid_usage(self) -> None:
        seen = observe_openai(
            json_response(
                200,
                openai_body(
                    status="incomplete",
                    incomplete_details={"reason": "max_output_tokens"},
                    input_tokens=900,
                    output_tokens=4000,
                ),
            )
        )
        assert not seen.success and seen.http_status == 200
        assert (seen.error_type, seen.error_code) == ("response_incomplete", "max_output_tokens")
        assert (seen.input_tokens, seen.output_tokens) == (900, 4000)

    def test_a_failed_response(self) -> None:
        seen = observe_openai(
            json_response(
                200, openai_body(status="failed", error={"code": "server_error", "message": "m"})
            )
        )
        assert (seen.success, seen.error_type, seen.error_code) == (
            False,
            "response_failed",
            "server_error",
        )

    def test_a_failed_response_without_a_code(self) -> None:
        seen = observe_openai(json_response(200, openai_body(status="failed")))
        assert seen.error_type == "response_failed" and seen.error_code is None

    def test_an_incomplete_response_without_a_reason(self) -> None:
        seen = observe_openai(json_response(200, openai_body(status="incomplete")))
        assert seen.error_type == "response_incomplete" and seen.error_code is None

    def test_a_refusal_is_still_a_completed_response(self) -> None:
        refusal = openai_body(
            output=[{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]
        )
        assert observe_openai(json_response(200, refusal)).success

    def test_a_2xx_body_that_is_not_json(self) -> None:
        seen = observe_openai(httpx.Response(200, content=b"<html>"))
        assert not seen.success and seen.error_type == "unreadable_response"
        assert seen.http_status == 200 and seen.input_tokens is None

    def test_a_3xx_is_not_a_success(self) -> None:
        seen = observe_openai(json_response(302, {"moved": True}))
        assert not seen.success and seen.error_type == "http_error"


class TestAnOpenAIFailure:
    def test_a_quota_error_keeps_its_code_and_invents_no_tokens(self) -> None:
        seen = observe_openai(
            json_response(
                429,
                {"error": {"code": "insufficient_quota", "type": "insufficient_quota"}},
                **{"x-request-id": "req_q"},
            )
        )
        assert not seen.success and seen.http_status == 429
        assert (seen.error_type, seen.error_code) == ("http_error", "insufficient_quota")
        assert seen.provider_request_id == "req_q"
        assert seen.input_tokens is None and seen.output_tokens is None

    def test_an_error_with_only_a_type_uses_it_as_the_code(self) -> None:
        seen = observe_openai(json_response(400, {"error": {"type": "invalid_request_error"}}))
        assert seen.error_code == "invalid_request_error"

    def test_an_error_with_no_code_at_all(self) -> None:
        seen = observe_openai(json_response(401, {"error": {"message": "bad key"}}))
        assert seen.error_type == "http_error" and seen.error_code is None

    def test_a_server_error_that_is_not_json(self) -> None:
        seen = observe_openai(httpx.Response(503, content=b"<html>down</html>"))
        assert (seen.http_status, seen.error_type, seen.error_code) == (503, "http_error", None)
        assert seen.input_tokens is None

    def test_a_timeout_has_no_status_and_no_usage(self) -> None:
        seen = openai_observation(openai_request(), None, httpx.ReadTimeout("slow"))
        assert not seen.success and seen.http_status is None
        assert (seen.error_type, seen.error_code) == ("timeout", "ReadTimeout")
        assert seen.input_tokens is None and seen.model == "gpt-6-sol"

    def test_a_transport_error(self) -> None:
        seen = openai_observation(openai_request(), None, httpx.ConnectError("refused"))
        assert (seen.error_type, seen.error_code) == ("transport_error", "ConnectError")

    def test_an_unread_streamed_response_has_no_body_to_read(self) -> None:
        unread = httpx.Response(200, stream=httpx.ByteStream(b"{}"))
        seen = openai_observation(openai_request(), unread, None)
        assert seen.http_status == 200 and not seen.success and seen.input_tokens is None


class TestBraveAccounting:
    def test_a_successful_request_is_one_billable_unit_and_no_tokens(self) -> None:
        seen = brave_observation(brave_request(), json_response(200, {"web": {}}), None)
        assert seen.success and seen.request_units == 1
        assert (seen.provider, seen.operation, seen.model) == ("brave", "web_search", None)
        assert seen.input_tokens is None and seen.output_tokens is None
        assert seen.raw_usage is None

    def test_a_rate_limit_error_is_a_known_zero_not_one(self) -> None:
        seen = brave_observation(
            brave_request(),
            json_response(429, {"error": {"code": "RATE_LIMITED", "status": 429}}),
            None,
        )
        assert not seen.success and seen.http_status == 429
        assert seen.request_units == 0
        assert (seen.error_type, seen.error_code) == ("http_error", "RATE_LIMITED")

    def test_an_error_that_is_not_json_is_still_a_known_zero(self) -> None:
        seen = brave_observation(brave_request(), httpx.Response(500, content=b"oops"), None)
        assert seen.request_units == 0 and seen.error_code is None

    def test_a_redirect_leaves_billing_unknown(self) -> None:
        seen = brave_observation(brave_request(), httpx.Response(302), None)
        assert not seen.success and seen.request_units is None

    def test_a_timeout_leaves_billing_unknown(self) -> None:
        seen = brave_observation(brave_request(), None, httpx.ConnectTimeout("slow"))
        assert (seen.error_type, seen.error_code) == ("timeout", "ConnectTimeout")
        assert seen.request_units is None and seen.http_status is None

    def test_a_transport_failure_leaves_billing_unknown(self) -> None:
        seen = brave_observation(brave_request(), None, httpx.ReadError("reset"))
        assert seen.error_type == "transport_error" and seen.request_units is None

    def test_an_unread_error_response_is_still_a_known_zero(self) -> None:
        unread = httpx.Response(503, stream=httpx.ByteStream(b"{}"))
        assert brave_observation(brave_request(), unread, None).request_units == 0
