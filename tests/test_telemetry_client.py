"""The telemetry client: every actual request is one record, outside the providers' retry loops.

The real OpenAI and Brave providers run unchanged over a ``TelemetryClient`` on a scripted
transport, so these tests exercise the actual retry loops and show what the boundary sees.
"""

import logging
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, SecretStr

from daily_digest.providers.base import SearchRequest
from daily_digest.providers.brave import BraveSearchProvider
from daily_digest.providers.errors import ProviderTransientError
from daily_digest.providers.model import ModelRequest
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.shadow.providers import (
    FailFastModelProvider,
    FailFastSearchProvider,
    RunAbortedError,
)
from daily_digest.telemetry.context import Stage, call_scope, command_scope, domain_scope
from tests.factories_openai import openai_output_text
from tests.factories_telemetry import (
    BRAVE_URL,
    OPENAI_URL,
    STANDARD_PRICING,
    FailingSink,
    RecordingSink,
    json_response,
    openai_body,
    telemetry_client,
)


class Answer(BaseModel):
    ok: bool


def answered(**usage: Any) -> httpx.Response:
    return json_response(
        200,
        openai_body(output=[openai_output_text({"ok": True})], **usage),
        **{"x-request-id": "req_ok"},
    )


def model_provider(
    sink: Any, *responses: httpx.Response | Exception, attempts: int = 3
) -> tuple[FailFastModelProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []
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
        client=telemetry_client(sink, handler),
        max_attempts=attempts,
        sleep=lambda _seconds: None,
    )
    return FailFastModelProvider(
        provider, stage="verification", call_stage=Stage.VERIFICATION
    ), seen


def ask(provider: FailFastModelProvider) -> Answer:
    return provider.generate(
        ModelRequest(instructions="i", input="x"), response_model=Answer, call_id="cnd"
    ).parsed


def command() -> Any:
    return command_scope(
        run_id="shadow-daily-2026-10-01-asia-dubai", run_kind="daily", attempt_number=2
    )


class TestEveryActualRequestIsOneRecord:
    def test_retries_are_separate_rows_of_one_logical_call(self) -> None:
        sink = RecordingSink()
        provider, seen = model_provider(
            sink,
            json_response(503, {"error": {"message": "down"}}),
            json_response(429, {"error": {"code": "rate_limit_exceeded"}}),
            answered(input_tokens=1000, output_tokens=200, cached=100, reasoning=50),
        )

        with command() as context, domain_scope("LOGISTICS"):
            assert ask(provider) == Answer(ok=True)

        assert len(seen) == 3  # the provider's own retry loop made three real requests
        first, second, third = sink.records
        assert [r.retry_number for r in sink.records] == [0, 1, 2]
        assert len({r.logical_call_id for r in sink.records}) == 1
        assert [r.http_status for r in sink.records] == [503, 429, 200]
        assert [r.success for r in sink.records] == [False, False, True]
        assert (first.error_type, second.error_code) == ("http_error", "rate_limit_exceeded")
        # Usage and cost belong only to the request that reported usage.
        assert first.input_tokens is None and second.estimated_cost_usd is None
        assert (third.input_tokens, third.output_tokens) == (1000, 200)
        assert (third.cached_input_tokens, third.reasoning_tokens) == (100, 50)
        assert third.estimated_cost_usd is not None and third.pricing_version is not None
        assert third.provider_request_id == "req_ok" and third.service_tier == "default"
        # Context: the same command and call on every row.
        assert {r.invocation_id for r in sink.records} == {context.invocation_id}
        assert {(r.run_id, r.run_kind, r.attempt_number) for r in sink.records} == {
            (context.run_id, "daily", 2)
        }
        assert {(r.stage, r.domain) for r in sink.records} == {("verification", "LOGISTICS")}
        assert all(r.model == "gpt-6-sol" and r.reasoning_effort == "high" for r in sink.records)
        assert all(r.latency_ms >= 0 for r in sink.records)

    def test_a_repair_is_a_different_logical_call(self) -> None:
        sink = RecordingSink()
        provider, _ = model_provider(sink, answered())

        with command():
            ask(provider)  # the first answer
            ask(provider)  # the repair: a new prompt, so a new logical call

        first, repair = sink.records
        assert first.logical_call_id != repair.logical_call_id
        assert (first.retry_number, repair.retry_number) == (0, 0)

    def test_separate_commands_have_separate_invocation_ids_for_the_same_attempt(self) -> None:
        sink = RecordingSink()
        provider, _ = model_provider(sink, answered())

        for _ in range(2):
            with command():
                ask(provider)

        first, second = sink.records
        assert (first.run_id, first.attempt_number) == (second.run_id, second.attempt_number)
        assert first.invocation_id != second.invocation_id

    def test_timeouts_are_recorded_per_attempt_with_no_invented_usage(self) -> None:
        sink = RecordingSink()
        provider, seen = model_provider(sink, httpx.ReadTimeout("slow"))

        with command(), pytest.raises(RunAbortedError) as raised:
            ask(provider)

        assert isinstance(
            raised.value.error, ProviderTransientError
        )  # exactly as without telemetry
        assert len(seen) == 3 and len(sink.records) == 3
        for row in sink.records:
            assert (row.success, row.http_status, row.error_type) == (False, None, "timeout")
            assert row.input_tokens is None and row.estimated_cost_usd is None

    def test_an_answered_response_the_provider_later_rejects_still_keeps_its_usage(self) -> None:
        sink = RecordingSink()
        bad = json_response(
            200,
            openai_body(
                output=[openai_output_text({"wrong": 1})], input_tokens=70, output_tokens=9
            ),
        )
        provider, _ = model_provider(sink, bad)

        with command(), pytest.raises(Exception, match="did not match the schema"):
            ask(provider)

        (row,) = sink.records
        assert row.success and (row.input_tokens, row.output_tokens) == (70, 9)
        assert row.estimated_cost_usd is not None

    def test_a_cost_is_snapshotted_on_the_row(self) -> None:
        sink = RecordingSink()
        provider, _ = model_provider(sink, answered(input_tokens=100_000, output_tokens=100_000))

        with command():
            ask(provider)

        (row,) = sink.records
        assert row.estimated_cost_usd == Decimal("1.20")
        assert row.pricing_version is not None
        assert row.pricing_version.startswith("openai/gpt-6-sol/default/short@2020-01-01#")
        assert row.pricing_basis is not None and row.pricing_basis["band"] == "short"

    def test_a_request_outside_any_logical_call_is_kept_as_unscoped(self) -> None:
        sink = RecordingSink()
        client = telemetry_client(sink, lambda r: answered())

        with command():
            client.post(OPENAI_URL, json={"model": "gpt-6-sol"})
            client.post(OPENAI_URL, json={"model": "gpt-6-sol"})

        first, second = sink.records
        assert (first.stage, second.stage) == ("unscoped", "unscoped")
        assert first.logical_call_id != second.logical_call_id
        assert (first.retry_number, second.retry_number) == (0, 0)

    def test_an_unscoped_request_is_kept_and_warned_about_once_per_client(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        sink = RecordingSink()
        client = telemetry_client(sink, lambda r: answered())

        with caplog.at_level(logging.WARNING), command():
            client.post(OPENAI_URL, json={"model": "gpt-6-sol"})
            client.post(OPENAI_URL, json={"model": "gpt-6-sol"})

        assert len(sink.records) == 2  # recorded, not lost
        warnings = [r for r in caplog.records if "outside any stage scope" in r.getMessage()]
        assert len(warnings) == 1
        assert (warnings[0].provider, warnings[0].operation) == (  # type: ignore[attr-defined]
            "openai",
            "responses",
        )

    def test_a_scoped_request_raises_no_unscoped_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        provider, _ = model_provider(RecordingSink(), answered())

        with caplog.at_level(logging.WARNING), command():
            ask(provider)

        assert not [r for r in caplog.records if "outside any stage scope" in r.getMessage()]

    def test_nothing_is_recorded_without_a_command(self) -> None:
        sink = RecordingSink()
        provider, seen = model_provider(sink, answered())

        assert ask(provider) == Answer(ok=True)

        assert len(seen) == 1 and sink.records == []


class TestBraveRequests:
    def provider(
        self, sink: Any, *responses: httpx.Response, label: Stage = Stage.COLLECTION
    ) -> FailFastSearchProvider:
        queue = list(responses)

        def handler(request: httpx.Request) -> httpx.Response:
            return queue.pop(0) if len(queue) > 1 else queue[0]

        inner = BraveSearchProvider(
            SecretStr("k"),
            client=telemetry_client(sink, handler, brave=True),
            max_attempts=3,
            sleep=lambda _seconds: None,
        )
        return FailFastSearchProvider(inner, stage="search", call_stage=label)

    def test_a_successful_search_is_one_billable_unit_with_no_tokens_and_a_list_price(self) -> None:
        sink = RecordingSink()
        provider = self.provider(sink, json_response(200, {"web": {"results": []}}))

        with command(), domain_scope("SHIPPING_MARITIME"):
            provider.search(SearchRequest(query="port"), query_id="q1")

        (row,) = sink.records
        assert (row.provider, row.operation, row.stage) == ("brave", "web_search", "collection")
        assert row.request_units == 1 and row.input_tokens is None and row.model is None
        assert row.estimated_cost_usd == Decimal("0.005")
        assert row.pricing_version is not None
        assert row.pricing_version.startswith("brave/web_search/none@2020-01-01#")
        assert row.domain == "SHIPPING_MARITIME"

    def test_a_billed_retry_after_an_unbilled_error(self) -> None:
        sink = RecordingSink()
        provider = self.provider(
            sink,
            json_response(429, {"error": {"code": "RATE_LIMITED"}}),
            json_response(200, {"web": {"results": []}}),
        )

        with command():
            provider.search(SearchRequest(query="port"), query_id="q1")

        error, ok = sink.records
        assert error.logical_call_id == ok.logical_call_id
        assert (error.retry_number, ok.retry_number) == (0, 1)
        assert (error.request_units, ok.request_units) == (0, 1)
        assert error.estimated_cost_usd == Decimal("0")  # a known zero, priced
        assert ok.estimated_cost_usd == Decimal("0.005")

    def test_an_ambiguous_transport_failure_is_not_assumed_billed(self) -> None:
        sink = RecordingSink()
        client = telemetry_client(
            sink, lambda r: (_ for _ in ()).throw(httpx.ConnectError("x")), brave=True
        )

        with command(), pytest.raises(httpx.ConnectError):
            client.get(BRAVE_URL)

        (row,) = sink.records
        assert row.request_units is None and row.estimated_cost_usd is None
        assert (row.error_type, row.error_code) == ("transport_error", "ConnectError")

    def test_evidence_searches_carry_their_own_stage(self) -> None:
        sink = RecordingSink()
        evidence = self.provider(
            sink, json_response(200, {"web": {"results": []}}), label=Stage.VERIFICATION_EVIDENCE
        )

        with command():
            evidence.search(SearchRequest(query="confirm"), query_id="verify:cnd:0")

        assert [r.stage for r in sink.records] == ["verification_evidence"]


class TestTheClientIsInvisibleToTheProvider:
    def test_the_response_is_returned_unchanged_and_its_body_is_intact(self) -> None:
        sink = RecordingSink()
        client = telemetry_client(sink, lambda r: json_response(200, {"a": 1}))

        with command(), call_scope("collection"):
            response = client.get(OPENAI_URL)

        assert response.json() == {"a": 1} and response.status_code == 200
        assert len(sink.records) == 1

    def test_the_exception_is_re_raised_unchanged(self) -> None:
        sink = RecordingSink()
        boom = httpx.ReadTimeout("slow")
        client = telemetry_client(sink, lambda r: (_ for _ in ()).throw(boom))

        with command(), pytest.raises(httpx.ReadTimeout) as raised:
            client.get(OPENAI_URL)

        assert raised.value is boom

    def test_a_streamed_response_is_not_consumed(self) -> None:
        sink = RecordingSink()
        client = telemetry_client(sink, lambda r: json_response(200, {"a": 1}), brave=True)

        with command():
            response = client.send(client.build_request("GET", BRAVE_URL), stream=True)
            body = response.read()

        assert body == b'{"a": 1}'  # still unread when it came back
        assert len(sink.records) == 1

    def test_request_options_pass_through(self) -> None:
        sink = RecordingSink()
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(302, headers={"location": BRAVE_URL + "?next=1"})
            return json_response(200, {})

        client = telemetry_client(sink, handler, brave=True)
        with command():
            response = client.get(BRAVE_URL, follow_redirects=True)

        assert response.status_code == 200 and len(calls) == 2
        assert [r.http_status for r in sink.records] == [200]  # the redirect is part of one send

    def test_the_providers_timeout_is_whatever_the_caller_gave_the_client(self) -> None:
        client = telemetry_client(RecordingSink(), lambda r: json_response(200, {}), timeout=300.0)
        assert client.timeout.read == 300.0 and client.timeout.connect == 300.0
        default = telemetry_client(RecordingSink(), lambda r: json_response(200, {}))
        assert default.timeout.read == httpx.Client().timeout.read


class TestTelemetryCannotFailARequest:
    def test_a_sink_that_raises_changes_nothing_and_warns_once(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        provider, seen = model_provider(FailingSink(), answered(), answered())

        with caplog.at_level(logging.WARNING), command():
            assert ask(provider) == Answer(ok=True)
            assert ask(provider) == Answer(ok=True)

        assert len(seen) == 2
        warnings = [r for r in caplog.records if "could not record" in r.getMessage()]
        assert len(warnings) == 1 and warnings[0].error == "RuntimeError"  # type: ignore[attr-defined]

    def test_an_observer_that_raises_changes_nothing(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        def broken(*_: Any) -> Any:
            raise ValueError("cannot read")

        from daily_digest.telemetry.client import TelemetryClient

        sink = RecordingSink()
        client = TelemetryClient(
            sink=sink,
            observe=broken,
            pricing=STANDARD_PRICING,
            transport=httpx.MockTransport(lambda r: json_response(200, {"ok": 1})),
        )

        with caplog.at_level(logging.WARNING), command():
            assert client.get(OPENAI_URL).json() == {"ok": 1}

        assert sink.records == []
        assert any("could not record" in r.getMessage() for r in caplog.records)
