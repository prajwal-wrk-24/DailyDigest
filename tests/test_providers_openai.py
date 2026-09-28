"""OpenAI provider: parsing, failure classification and retry policy.

Every test drives ``httpx.MockTransport``. Nothing here touches the network -
the autouse fixture in conftest makes that impossible, and no API key is ever
a real credential.
"""

import json

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, SecretStr

from daily_digest.providers import (
    OPENAI_RESPONSES_ENDPOINT,
    ModelRequest,
    ModelResponse,
    OpenAIProvider,
    ProviderAuthError,
    ProviderNotConfiguredError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransientError,
)
from tests.factories_openai import (
    API_KEY,
    API_SECRET,
    DEFAULT_MODEL,
    mock_model_provider,
    openai_output_text,
    openai_refusal,
    openai_response,
    openai_usage,
)
from tests.factories_search import json_response


class Outcome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    is_candidate: bool
    note: str | None


REQUEST = ModelRequest(instructions="Decide if this is relevant.", input="Some article text.")


def _generate(provider: OpenAIProvider) -> ModelResponse[Outcome]:
    return provider.generate(REQUEST, response_model=Outcome, call_id="case:1")


class TestConfiguration:
    def test_missing_api_key_is_rejected_at_construction(self) -> None:
        with pytest.raises(ProviderNotConfiguredError, match="OPENAI_API_KEY"):
            OpenAIProvider(None, model=DEFAULT_MODEL)

    def test_blank_api_key_is_rejected(self) -> None:
        with pytest.raises(ProviderNotConfiguredError):
            OpenAIProvider(SecretStr(""), model=DEFAULT_MODEL)

    def test_blank_model_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="model"):
            OpenAIProvider(API_SECRET, model="")

    def test_zero_attempts_rejected(self) -> None:
        with pytest.raises(ValueError, match="max_attempts"):
            OpenAIProvider(API_SECRET, model=DEFAULT_MODEL, max_attempts=0)


class TestSuccessfulGeneration:
    def test_returns_a_validated_instance(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": "x"})])
            )
        )

        response = _generate(provider)

        assert response.parsed == Outcome(is_candidate=True, note="x")
        assert response.provider == "openai"
        assert response.model == DEFAULT_MODEL
        assert response.retry_count == 0

    def test_valid_no_candidate_is_not_an_error(self) -> None:
        # A structured "no" is a normal, successful response.
        provider, _ = mock_model_provider(
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": False, "note": None})])
            )
        )

        response = _generate(provider)

        assert response.parsed.is_candidate is False

    def test_sends_the_documented_request_shape(self) -> None:
        provider, requests = mock_model_provider(
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            )
        )

        _generate(provider)

        body = json.loads(requests[0].content)
        assert body["model"] == DEFAULT_MODEL
        assert body["instructions"] == REQUEST.instructions
        assert body["input"] == REQUEST.input
        assert body["text"]["format"]["type"] == "json_schema"
        assert body["text"]["format"]["name"] == "Outcome"
        assert body["text"]["format"]["strict"] is True
        assert body["text"]["format"]["schema"]["additionalProperties"] is False

    def test_json_schema_override_is_sent_instead_of_the_derived_one(self) -> None:
        # Extraction needs this to constrain event_type to the configured
        # taxonomy, which is not a static part of the Python type.
        provider, requests = mock_model_provider(
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            )
        )
        custom_schema = {"type": "object", "properties": {}, "additionalProperties": False}

        provider.generate(
            REQUEST, response_model=Outcome, call_id="case:1", json_schema=custom_schema
        )

        body = json.loads(requests[0].content)
        assert body["text"]["format"]["schema"] == custom_schema

    def test_sends_bearer_auth(self) -> None:
        provider, requests = mock_model_provider(
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            )
        )

        _generate(provider)

        assert requests[0].headers["Authorization"] == f"Bearer {API_KEY}"

    def test_posts_to_the_responses_endpoint(self) -> None:
        provider, requests = mock_model_provider(
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            )
        )

        _generate(provider)

        assert str(requests[0].url) == OPENAI_RESPONSES_ENDPOINT

    def test_records_elapsed_time(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            )
        )

        assert _generate(provider).elapsed_seconds >= 0.0


class TestUsageCapture:
    def test_captures_input_and_output_tokens(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(
                    output=[openai_output_text({"is_candidate": True, "note": None})],
                    usage=openai_usage(input_tokens=250, output_tokens=40),
                )
            )
        )

        response = _generate(provider)

        assert response.input_tokens == 250
        assert response.output_tokens == 40

    def test_captures_cached_tokens_when_reported(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(
                    output=[openai_output_text({"is_candidate": True, "note": None})],
                    usage=openai_usage(cached_tokens=64),
                )
            )
        )

        assert _generate(provider).cached_tokens == 64

    def test_missing_usage_block_defaults_to_zero(self) -> None:
        payload = openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
        del payload["usage"]
        provider, _ = mock_model_provider(json_response(payload))

        response = _generate(provider)

        assert response.input_tokens == 0
        assert response.cached_tokens == 0


class TestFailureClassification:
    @pytest.mark.parametrize("status", [401, 403])
    def test_auth_failure(self, status: int) -> None:
        provider, requests = mock_model_provider(httpx.Response(status, text="{}"))

        with pytest.raises(ProviderAuthError, match=str(status)) as caught:
            _generate(provider)
        assert len(requests) == 1
        assert caught.value.attempts == 1
        assert caught.value.classification == "auth"

    def test_rate_limit_after_exhausting_attempts(self) -> None:
        provider, requests = mock_model_provider(httpx.Response(429, text="{}"), max_attempts=2)

        with pytest.raises(ProviderRateLimitError, match="after 2 attempts") as caught:
            _generate(provider)
        assert len(requests) == 2
        assert caught.value.attempts == 2

    @pytest.mark.parametrize("field", ["code", "type"])
    def test_insufficient_quota_is_not_a_rate_limit(self, field: str) -> None:
        """Exhausted credit arrives as HTTP 429 too (M8 prerequisite, fixed in
        M9A). It fails on the first attempt and is never retried."""
        body = {"error": {"message": "You exceeded your quota", field: "insufficient_quota"}}
        provider, requests = mock_model_provider(
            httpx.Response(429, text=json.dumps(body)), max_attempts=3
        )

        with pytest.raises(ProviderQuotaExhaustedError, match="insufficient_quota") as caught:
            _generate(provider)
        assert len(requests) == 1
        assert caught.value.attempts == 1
        assert not caught.value.retryable
        assert caught.value.classification == "quota_exhausted"

    @pytest.mark.parametrize(
        "body",
        [
            '{"error": {"message": "Rate limit reached", "type": "requests", '
            '"code": "rate_limit_exceeded"}}',
            '{"error": "not an object"}',
            "[1, 2]",
            "not json",
            '{"error": {"code": null}}',
        ],
    )
    def test_other_429_bodies_stay_a_bounded_rate_limit(self, body: str) -> None:
        provider, requests = mock_model_provider(httpx.Response(429, text=body), max_attempts=3)

        with pytest.raises(ProviderRateLimitError) as caught:
            _generate(provider)
        assert len(requests) == 3
        assert caught.value.attempts == 3
        assert caught.value.classification == "rate_limited"

    def test_rate_limit_honours_retry_after(self) -> None:
        delays: list[float] = []
        requests: list[httpx.Request] = []
        responses = [
            httpx.Response(429, text="{}", headers={"Retry-After": "3"}),
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            ),
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return responses[len(requests) - 1]

        provider = OpenAIProvider(
            API_SECRET,
            model=DEFAULT_MODEL,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=delays.append,
        )

        assert _generate(provider).retry_count == 1
        assert delays == [3.0]

    @pytest.mark.parametrize("status", [500, 502, 503])
    def test_server_error_is_retried_then_raises(self, status: int) -> None:
        provider, requests = mock_model_provider(httpx.Response(status, text="err"), max_attempts=3)

        with pytest.raises(ProviderTransientError, match="after 3 attempts"):
            _generate(provider)
        assert len(requests) == 3

    def test_transient_failure_recovers_on_retry(self) -> None:
        provider, requests = mock_model_provider(
            httpx.Response(503, text="err"),
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            ),
        )

        response = _generate(provider)

        assert response.parsed.is_candidate is True
        assert response.retry_count == 1
        assert len(requests) == 2

    def test_network_error_is_transient(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        provider = OpenAIProvider(
            API_SECRET,
            model=DEFAULT_MODEL,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            max_attempts=1,
            sleep=lambda _s: None,
        )

        with pytest.raises(ProviderTransientError, match="OpenAI request failed"):
            _generate(provider)

    def test_timeout_is_transient(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("too slow")

        provider = OpenAIProvider(
            API_SECRET,
            model=DEFAULT_MODEL,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            max_attempts=1,
            sleep=lambda _s: None,
        )

        with pytest.raises(ProviderTransientError, match="timed out"):
            _generate(provider)

    def test_unexpected_client_error_is_not_retried(self) -> None:
        provider, requests = mock_model_provider(httpx.Response(418, text="teapot"))

        with pytest.raises(ProviderResponseError, match="418"):
            _generate(provider)
        assert len(requests) == 1


class TestResponseStatusHandling:
    def test_failed_status_is_a_response_error(self) -> None:
        provider, _ = mock_model_provider(
            json_response(openai_response(status="failed", error={"message": "server overloaded"}))
        )

        with pytest.raises(ProviderResponseError, match="server overloaded"):
            _generate(provider)

    def test_incomplete_status_is_a_response_error(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(
                    status="incomplete", incomplete_details={"reason": "max_output_tokens"}
                )
            )
        )

        with pytest.raises(ProviderResponseError, match="max_output_tokens"):
            _generate(provider)

    def test_refusal_is_a_response_error_not_a_crash(self) -> None:
        provider, _ = mock_model_provider(
            json_response(openai_response(output=[openai_refusal("policy declined")]))
        )

        with pytest.raises(ProviderResponseError, match="policy declined"):
            _generate(provider)

    def test_refusal_is_not_retried(self) -> None:
        provider, requests = mock_model_provider(
            json_response(openai_response(output=[openai_refusal()])), max_attempts=3
        )

        with pytest.raises(ProviderResponseError):
            _generate(provider)
        assert len(requests) == 1


class TestMalformedResponses:
    def test_non_json_body(self) -> None:
        provider, _ = mock_model_provider(httpx.Response(200, text="<html>nope</html>"))

        with pytest.raises(ProviderResponseError, match="not JSON"):
            _generate(provider)

    def test_json_that_is_not_an_object(self) -> None:
        provider, _ = mock_model_provider(httpx.Response(200, text="[1, 2, 3]"))

        with pytest.raises(ProviderResponseError, match="expected"):
            _generate(provider)

    def test_output_field_of_wrong_type(self) -> None:
        payload = openai_response()
        payload["output"] = "not a list"
        provider, _ = mock_model_provider(json_response(payload))

        with pytest.raises(ProviderResponseError, match="'output' was"):
            _generate(provider)

    def test_no_usable_output_text(self) -> None:
        provider, _ = mock_model_provider(
            json_response(openai_response(output=[{"type": "message", "content": []}]))
        )

        with pytest.raises(ProviderResponseError, match="no usable output text"):
            _generate(provider)

    def test_output_text_is_not_valid_json(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(
                    output=[
                        {"type": "message", "content": [{"type": "output_text", "text": "{{{"}]}
                    ]
                )
            )
        )

        with pytest.raises(ProviderResponseError, match="not valid JSON"):
            _generate(provider)

    def test_output_text_fails_schema_validation(self) -> None:
        # Well-formed JSON that does not match Outcome's schema at all.
        provider, _ = mock_model_provider(
            json_response(openai_response(output=[openai_output_text({"unexpected": "shape"})]))
        )

        with pytest.raises(ProviderResponseError, match="did not match the schema"):
            _generate(provider)

    def test_malformed_response_is_not_retried(self) -> None:
        provider, requests = mock_model_provider(httpx.Response(200, text="{{{"), max_attempts=3)

        with pytest.raises(ProviderResponseError):
            _generate(provider)
        assert len(requests) == 1

    def test_error_carries_a_bounded_payload_snippet(self) -> None:
        body = "x" * 5_000
        provider, _ = mock_model_provider(httpx.Response(200, text=body))

        with pytest.raises(ProviderResponseError) as caught:
            _generate(provider)

        snippet = caught.value.payload_snippet
        assert snippet is not None
        assert len(snippet) == 2_000


class TestClientLifecycle:
    def test_context_manager_closes_an_owned_client(self) -> None:
        provider = OpenAIProvider(API_SECRET, model=DEFAULT_MODEL, timeout_seconds=1.0)

        with provider:
            pass

        assert provider._client.is_closed

    def test_injected_client_is_not_closed(self) -> None:
        client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
        provider = OpenAIProvider(API_SECRET, model=DEFAULT_MODEL, client=client)

        provider.close()

        assert not client.is_closed


class TestDefensiveParsingBranches:
    def test_malformed_retry_after_falls_back_to_backoff(self) -> None:
        delays: list[float] = []
        requests: list[httpx.Request] = []
        responses = [
            httpx.Response(429, text="{}", headers={"Retry-After": "soon"}),
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            ),
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return responses[len(requests) - 1]

        provider = OpenAIProvider(
            API_SECRET,
            model=DEFAULT_MODEL,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=delays.append,
        )
        provider.generate(REQUEST, response_model=Outcome, call_id="case:1")

        assert delays and delays[0] > 0

    def test_non_message_output_items_are_skipped(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(
                    output=[
                        {"type": "reasoning", "content": []},
                        openai_output_text({"is_candidate": True, "note": None}),
                    ]
                )
            )
        )

        assert _generate(provider).parsed.is_candidate is True

    def test_message_with_non_list_content_is_skipped(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(
                    output=[
                        {"type": "message", "content": "not a list"},
                        openai_output_text({"is_candidate": True, "note": None}),
                    ]
                )
            )
        )

        assert _generate(provider).parsed.is_candidate is True

    def test_non_dict_content_piece_is_skipped(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(
                    output=[
                        {"type": "message", "content": ["not a dict"]},
                        openai_output_text({"is_candidate": True, "note": None}),
                    ]
                )
            )
        )

        assert _generate(provider).parsed.is_candidate is True


class TestStageSpecificConfiguration:
    """One provider class serves both model stages (ADR-0013).

    Extraction and verification differ only in the model and the reasoning
    effort configured on the instance, which is why a second provider class
    would be duplication rather than separation.
    """

    def test_reasoning_effort_is_omitted_when_unset(self) -> None:
        # Extraction's stage configures none, and a model without the concept
        # must not receive the parameter at all.
        provider, requests = mock_model_provider(
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            )
        )

        _generate(provider)

        assert "reasoning" not in json.loads(requests[0].content)

    def test_reasoning_effort_is_sent_when_configured(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            )

        provider = OpenAIProvider(
            API_SECRET,
            model="gpt-6-sol",
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            reasoning_effort="high",
            sleep=lambda _seconds: None,
        )

        _generate(provider)

        body = json.loads(requests[0].content)
        assert body["reasoning"] == {"effort": "high"}
        assert body["model"] == "gpt-6-sol"

    def test_two_stages_can_run_side_by_side(self) -> None:
        # Nothing is shared between instances but the class itself.
        luna, luna_requests = mock_model_provider(
            json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            ),
            model="gpt-6-luna",
        )
        sol_requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            sol_requests.append(request)
            return json_response(
                openai_response(output=[openai_output_text({"is_candidate": True, "note": None})])
            )

        sol = OpenAIProvider(
            API_SECRET,
            model="gpt-6-sol",
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            reasoning_effort="high",
            sleep=lambda _seconds: None,
        )

        _generate(luna)
        _generate(sol)

        assert json.loads(luna_requests[0].content)["model"] == "gpt-6-luna"
        assert "reasoning" not in json.loads(luna_requests[0].content)
        assert json.loads(sol_requests[0].content)["model"] == "gpt-6-sol"
        assert json.loads(sol_requests[0].content)["reasoning"] == {"effort": "high"}

    def test_reasoning_tokens_are_captured_from_usage(self) -> None:
        # At high effort most output tokens can be reasoning tokens; a cost
        # report that cannot see them is misleading.
        provider, _ = mock_model_provider(
            json_response(
                openai_response(
                    output=[openai_output_text({"is_candidate": True, "note": None})],
                    usage={
                        "input_tokens": 500,
                        "output_tokens": 400,
                        "input_tokens_details": {"cached_tokens": 50},
                        "output_tokens_details": {"reasoning_tokens": 350},
                    },
                )
            )
        )

        response = _generate(provider)

        assert response.reasoning_tokens == 350
        assert response.output_tokens == 400

    def test_absent_reasoning_details_report_zero(self) -> None:
        provider, _ = mock_model_provider(
            json_response(
                openai_response(
                    output=[openai_output_text({"is_candidate": True, "note": None})],
                    usage={"input_tokens": 10, "output_tokens": 5, "input_tokens_details": {}},
                )
            )
        )

        assert _generate(provider).reasoning_tokens == 0
