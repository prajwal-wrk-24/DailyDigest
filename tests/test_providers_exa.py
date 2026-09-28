"""Exa provider: request shape, date filtering, normalisation, failures and retries.

Every test drives ``httpx.MockTransport``. Nothing here touches the network - the
autouse fixture in conftest makes that impossible.
"""

import json
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from daily_digest.providers import (
    EXA_ENDPOINT,
    ExaSearchProvider,
    ProviderAuthError,
    ProviderNotConfiguredError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransientError,
    SearchRequest,
)
from daily_digest.providers.exa import HIGHLIGHT_MAX_CHARACTERS, SNIPPET_MAX_CHARACTERS

EXA_KEY = "test-exa-key-not-a-real-credential"
EXA_SECRET = SecretStr(EXA_KEY)
RUN_NOW = datetime(2026, 9, 24, 6, 30, tzinfo=UTC)
REQUEST = SearchRequest(query="customs regulation", max_results=7, freshness_days=7)


def exa_result(**overrides: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": "https://zatca.gov.sa/en/news/1",
        "url": "https://zatca.gov.sa/en/news/1",
        "title": "ZATCA announces new customs procedure",
        "publishedDate": "2026-09-20T05:42:38.677Z",
        "author": "Zakat, Tax and Customs Authority",
        "highlights": ["ZATCA announced a new customs clearance procedure for imports."],
    }
    result.update(overrides)
    return {key: value for key, value in result.items() if value is not None}


def exa_payload(*results: dict[str, Any], cost: object = 0.007) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "requestId": "req-1",
        "resolvedSearchType": "neural",
        "results": list(results),
        "searchTime": 812,
    }
    if cost is not None:
        payload["costDollars"] = {"total": cost, "search": {"neural": cost}}
    return payload


def ok(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json=payload)


def mock_exa(
    *responses: httpx.Response,
    max_attempts: int = 3,
    reference_time: datetime | None = RUN_NOW,
    capture_raw: bool = False,
    delays: list[float] | None = None,
) -> tuple[ExaSearchProvider, list[httpx.Request]]:
    requests: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    provider = ExaSearchProvider(
        EXA_SECRET,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        max_attempts=max_attempts,
        reference_time=reference_time,
        capture_raw=capture_raw,
        sleep=(delays.append if delays is not None else lambda _s: None),
    )
    return provider, requests


def sent_body(request: httpx.Request) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(request.content)
    return body


class TestConfiguration:
    def test_missing_api_key_is_rejected_at_construction(self) -> None:
        with pytest.raises(ProviderNotConfiguredError, match="EXA_API_KEY"):
            ExaSearchProvider(None)

    def test_blank_api_key_is_rejected(self) -> None:
        with pytest.raises(ProviderNotConfiguredError):
            ExaSearchProvider(SecretStr(""))

    def test_zero_attempts_rejected(self) -> None:
        with pytest.raises(ValueError, match="max_attempts"):
            ExaSearchProvider(EXA_SECRET, max_attempts=0)

    def test_naive_reference_time_rejected(self) -> None:
        with pytest.raises(ValueError, match="timezone-aware"):
            ExaSearchProvider(EXA_SECRET, reference_time=datetime(2026, 9, 24))


class TestRequest:
    def test_posts_to_the_search_endpoint_with_the_key_header(self) -> None:
        provider, requests = mock_exa(ok(exa_payload(exa_result())))

        provider.search(REQUEST, query_id="q")

        request = requests[0]
        assert request.method == "POST"
        assert str(request.url) == EXA_ENDPOINT
        assert request.headers["x-api-key"] == EXA_KEY
        assert "authorization" not in request.headers

    def test_body_carries_query_type_count_and_highlights_only(self) -> None:
        provider, requests = mock_exa(ok(exa_payload()))

        provider.search(REQUEST, query_id="q")

        body = sent_body(requests[0])
        assert body["query"] == "customs regulation"
        assert body["type"] == "auto"
        assert body["numResults"] == 7
        assert body["contents"] == {"highlights": {"maxCharacters": HIGHLIGHT_MAX_CHARACTERS}}
        # Never full page text: it would bloat extraction input and cost.
        assert "text" not in body["contents"]

    def test_freshness_becomes_a_start_published_date_from_the_pinned_time(self) -> None:
        provider, requests = mock_exa(ok(exa_payload()))

        provider.search(REQUEST, query_id="q")

        assert sent_body(requests[0])["startPublishedDate"] == "2026-09-17T06:30:00.000Z"

    @pytest.mark.parametrize("days", [1, 7, 14, 31, 365])
    def test_any_positive_window_is_expressible(self, days: int) -> None:
        provider, requests = mock_exa(ok(exa_payload()))

        provider.search(SearchRequest(query="x", freshness_days=days), query_id="q")

        expected = (RUN_NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        assert sent_body(requests[0])["startPublishedDate"] == expected

    def test_a_non_utc_reference_time_is_converted_to_utc(self) -> None:
        gulf = timezone(timedelta(hours=4))
        provider, requests = mock_exa(
            ok(exa_payload()), reference_time=datetime(2026, 9, 24, 10, 30, tzinfo=gulf)
        )

        provider.search(REQUEST, query_id="q")

        assert sent_body(requests[0])["startPublishedDate"] == "2026-09-17T06:30:00.000Z"

    def test_every_query_in_a_run_shares_the_pinned_window(self) -> None:
        provider, requests = mock_exa(ok(exa_payload()))

        provider.search(REQUEST, query_id="a")
        provider.search(REQUEST, query_id="b")

        starts = {sent_body(request)["startPublishedDate"] for request in requests}
        assert starts == {"2026-09-17T06:30:00.000Z"}

    def test_without_a_pinned_time_the_window_counts_back_from_now(self) -> None:
        provider, requests = mock_exa(ok(exa_payload()), reference_time=None)
        before = datetime.now(UTC)

        provider.search(REQUEST, query_id="q")

        start = datetime.fromisoformat(
            sent_body(requests[0])["startPublishedDate"].replace("Z", "+00:00")
        )
        assert before - timedelta(days=7, seconds=5) <= start <= before - timedelta(days=6)

    def test_no_freshness_sends_no_date_filter(self) -> None:
        provider, requests = mock_exa(ok(exa_payload()))

        provider.search(SearchRequest(query="x"), query_id="q")

        assert "startPublishedDate" not in sent_body(requests[0])
        assert "endPublishedDate" not in sent_body(requests[0])

    def test_include_domains_is_sent_as_include_domains(self) -> None:
        provider, requests = mock_exa(ok(exa_payload()))

        provider.search(
            SearchRequest(query="x", include_domains=("zatca.gov.sa", "spa.gov.sa")),
            query_id="q",
        )

        assert sent_body(requests[0])["includeDomains"] == ["zatca.gov.sa", "spa.gov.sa"]

    def test_no_include_domains_sends_no_domain_filter(self) -> None:
        provider, requests = mock_exa(ok(exa_payload()))

        provider.search(REQUEST, query_id="q")

        assert "includeDomains" not in sent_body(requests[0])

    def test_request_body_is_inspectable_without_sending(self) -> None:
        provider, requests = mock_exa(ok(exa_payload()))

        body = provider.request_body(REQUEST)

        assert body["startPublishedDate"] == "2026-09-17T06:30:00.000Z"
        assert requests == []


class TestNormalisation:
    def test_result_fields_map_into_the_shared_model(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result())))

        response = provider.search(REQUEST, query_id="theme:customs-rules")

        result = response.results[0]
        assert response.provider == "exa"
        assert response.query_id == "theme:customs-rules"
        assert result.provider == "exa"
        assert result.query_id == "theme:customs-rules"
        assert result.title == "ZATCA announces new customs procedure"
        assert str(result.url) == "https://zatca.gov.sa/en/news/1"
        assert result.publisher == "zatca.gov.sa"
        assert result.snippet.startswith("ZATCA announced a new customs clearance")
        assert result.publication_date == date(2026, 9, 20)
        assert result.retrieved_at.tzinfo is not None

    def test_rank_is_preserved_as_result_order(self) -> None:
        provider, _ = mock_exa(
            ok(
                exa_payload(
                    exa_result(url="https://e.com/1", title="First"),
                    exa_result(url="https://e.com/2", title="Second"),
                )
            )
        )

        titles = [r.title for r in provider.search(REQUEST, query_id="q").results]

        assert titles == ["First", "Second"]

    def test_missing_published_date_is_none_not_invented(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result(publishedDate=None))))

        assert provider.search(REQUEST, query_id="q").results[0].publication_date is None

    def test_unparseable_published_date_is_none(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result(publishedDate="recently"))))

        assert provider.search(REQUEST, query_id="q").results[0].publication_date is None

    def test_www_is_dropped_from_the_publisher(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result(url="https://www.wam.ae/en/a"))))

        assert provider.search(REQUEST, query_id="q").results[0].publisher == "wam.ae"

    def test_an_untitled_page_is_labelled_by_its_url(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result(title="  "))))

        result = provider.search(REQUEST, query_id="q").results[0]

        assert result.title == "https://zatca.gov.sa/en/news/1"

    def test_a_missing_title_is_labelled_by_its_url(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result(title=None))))

        assert provider.search(REQUEST, query_id="q").results[0].title.startswith("https://")

    def test_highlights_are_joined_whitespace_normalised_and_capped(self) -> None:
        long = "word " * 400
        provider, _ = mock_exa(
            ok(exa_payload(exa_result(highlights=["First\n\nhighlight", "", 7, long])))
        )

        snippet = provider.search(REQUEST, query_id="q").results[0].snippet

        assert snippet.startswith("First highlight … word word")
        assert len(snippet) == SNIPPET_MAX_CHARACTERS

    def test_missing_highlights_give_an_empty_snippet(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result(highlights=None))))

        assert provider.search(REQUEST, query_id="q").results[0].snippet == ""

    def test_empty_results_are_a_valid_answer(self) -> None:
        provider, _ = mock_exa(ok(exa_payload()))

        assert provider.search(REQUEST, query_id="q").results == ()

    def test_a_response_without_results_is_empty_not_an_error(self) -> None:
        provider, _ = mock_exa(ok({"requestId": "r"}))

        assert provider.search(REQUEST, query_id="q").results == ()

    def test_reported_cost_is_carried(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result(), cost=0.012)))

        assert provider.search(REQUEST, query_id="q").reported_cost_usd == 0.012

    @pytest.mark.parametrize("cost", [None, "free", True, -1])
    def test_absent_or_unusable_cost_is_unknown_not_zero(self, cost: object) -> None:
        payload = exa_payload(exa_result(), cost=None)
        if cost is not None:
            payload["costDollars"] = {"total": cost}
        provider, _ = mock_exa(ok(payload))

        assert provider.search(REQUEST, query_id="q").reported_cost_usd is None

    def test_raw_payload_absent_by_default_and_present_when_enabled(self) -> None:
        quiet, _ = mock_exa(ok(exa_payload(exa_result())))
        loud, _ = mock_exa(ok(exa_payload(exa_result())), capture_raw=True)

        assert quiet.search(REQUEST, query_id="q").raw_payload is None
        raw = loud.search(REQUEST, query_id="q").raw_payload
        assert raw is not None
        assert json.loads(raw)["results"]


class TestMalformedResponses:
    def test_non_json_body(self) -> None:
        provider, _ = mock_exa(httpx.Response(200, text="<html>nope</html>"))

        with pytest.raises(ProviderResponseError, match="not JSON"):
            provider.search(REQUEST, query_id="q")

    def test_json_that_is_not_an_object(self) -> None:
        provider, _ = mock_exa(httpx.Response(200, text="[1, 2]"))

        with pytest.raises(ProviderResponseError, match="expected"):
            provider.search(REQUEST, query_id="q")

    def test_results_of_the_wrong_type(self) -> None:
        provider, _ = mock_exa(ok({"results": "nope"}))

        with pytest.raises(ProviderResponseError, match="'results'"):
            provider.search(REQUEST, query_id="q")

    def test_result_entry_of_the_wrong_type(self) -> None:
        provider, _ = mock_exa(ok({"results": ["a string"]}))

        with pytest.raises(ProviderResponseError, match="result entry"):
            provider.search(REQUEST, query_id="q")

    def test_entry_without_a_url(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result(url=None))))

        with pytest.raises(ProviderResponseError, match="url"):
            provider.search(REQUEST, query_id="q")

    def test_entry_with_an_unusable_url(self) -> None:
        provider, _ = mock_exa(ok(exa_payload(exa_result(url="not-a-url"))))

        with pytest.raises(ProviderResponseError, match="could not be normalised"):
            provider.search(REQUEST, query_id="q")

    def test_malformed_response_is_not_retried(self) -> None:
        provider, requests = mock_exa(httpx.Response(200, text="{{{"))

        with pytest.raises(ProviderResponseError):
            provider.search(REQUEST, query_id="q")
        assert len(requests) == 1


class TestFailureClassification:
    @pytest.mark.parametrize("status", [401, 403])
    def test_auth_failure_is_not_retried(self, status: int) -> None:
        provider, requests = mock_exa(httpx.Response(status, text="{}"))

        with pytest.raises(ProviderAuthError, match=str(status)):
            provider.search(REQUEST, query_id="q")
        assert len(requests) == 1

    def test_out_of_credits_is_a_non_retryable_quota_failure(self) -> None:
        provider, requests = mock_exa(httpx.Response(402, json={"error": "NO_MORE_CREDITS"}))

        with pytest.raises(ProviderQuotaExhaustedError, match="402"):
            provider.search(REQUEST, query_id="q")
        assert len(requests) == 1

    def test_bad_request_is_a_response_error_and_not_retried(self) -> None:
        provider, requests = mock_exa(httpx.Response(400, text="INVALID_REQUEST_BODY"))

        with pytest.raises(ProviderResponseError, match="400"):
            provider.search(REQUEST, query_id="q")
        assert len(requests) == 1

    def test_rate_limit_after_exhausting_attempts(self) -> None:
        provider, requests = mock_exa(httpx.Response(429, text="{}"), max_attempts=2)

        with pytest.raises(ProviderRateLimitError, match="after 2 attempts"):
            provider.search(REQUEST, query_id="q")
        assert len(requests) == 2

    def test_rate_limit_honours_retry_after(self) -> None:
        delays: list[float] = []
        provider, _ = mock_exa(
            httpx.Response(429, text="{}", headers={"Retry-After": "3"}),
            ok(exa_payload(exa_result())),
            delays=delays,
        )

        assert provider.search(REQUEST, query_id="q").retry_count == 1
        assert delays == [3.0]

    def test_malformed_retry_after_falls_back_to_backoff(self) -> None:
        delays: list[float] = []
        provider, _ = mock_exa(
            httpx.Response(429, text="{}", headers={"Retry-After": "soon"}),
            ok(exa_payload()),
            delays=delays,
        )

        provider.search(REQUEST, query_id="q")

        assert delays and delays[0] > 0

    @pytest.mark.parametrize("status", [500, 503])
    def test_server_error_is_retried_then_raises(self, status: int) -> None:
        provider, requests = mock_exa(httpx.Response(status, text="err"), max_attempts=3)

        with pytest.raises(ProviderTransientError, match="after 3 attempts"):
            provider.search(REQUEST, query_id="q")
        assert len(requests) == 3

    def test_transient_failure_recovers_on_retry(self) -> None:
        provider, requests = mock_exa(
            httpx.Response(503, text="overloaded"), ok(exa_payload(exa_result()))
        )

        response = provider.search(REQUEST, query_id="q")

        assert len(response.results) == 1
        assert response.retry_count == 1
        assert len(requests) == 2

    def test_network_error_is_transient(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        provider = ExaSearchProvider(
            EXA_SECRET,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            max_attempts=1,
        )

        with pytest.raises(ProviderTransientError, match="Exa request failed"):
            provider.search(REQUEST, query_id="q")

    def test_timeout_is_transient(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("too slow")

        provider = ExaSearchProvider(
            EXA_SECRET,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            max_attempts=1,
        )

        with pytest.raises(ProviderTransientError, match="timed out"):
            provider.search(REQUEST, query_id="q")


class TestClientLifecycle:
    def test_context_manager_closes_an_owned_client(self) -> None:
        provider = ExaSearchProvider(EXA_SECRET)

        with provider:
            pass

        assert provider._client.is_closed

    def test_injected_client_is_not_closed(self) -> None:
        client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))

        ExaSearchProvider(EXA_SECRET, client=client).close()

        assert not client.is_closed


class TestSharedRequestContract:
    @pytest.mark.parametrize("domain", ["https://zatca.gov.sa", "ZATCA.GOV.SA", "zatca", ""])
    def test_include_domains_must_be_bare_domains(self, domain: str) -> None:
        with pytest.raises(ValidationError, match="bare domains"):
            SearchRequest(query="x", include_domains=(domain,))

    def test_include_domains_defaults_to_no_restriction(self) -> None:
        assert SearchRequest(query="x").include_domains == ()
