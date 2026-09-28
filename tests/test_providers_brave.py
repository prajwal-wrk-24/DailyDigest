"""Brave provider: parsing, failure classification and retry policy.

Every test drives ``httpx.MockTransport``. Nothing here touches the network -
an autouse fixture in conftest makes that impossible.
"""

import json
from datetime import date

import httpx
import pytest
from pydantic import SecretStr

from daily_digest.providers import (
    BRAVE_ENDPOINT,
    FRESHNESS_CODES,
    BraveSearchProvider,
    ProviderAuthError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransientError,
    SearchRequest,
)
from tests.factories_search import (
    API_KEY,
    API_SECRET,
    brave_payload,
    brave_result,
    json_response,
    mock_provider,
)

REQUEST = SearchRequest(query="Maersk Jebel Ali", max_results=3, freshness_days=7)


def _search(provider: BraveSearchProvider) -> object:
    return provider.search(REQUEST, query_id="carrier:maersk")


class TestConfiguration:
    def test_missing_api_key_is_rejected_at_construction(self) -> None:
        # Fails at the point of use, not at import, so unrelated commands
        # still work without a key.
        with pytest.raises(ProviderNotConfiguredError, match="BRAVE_SEARCH_API_KEY"):
            BraveSearchProvider(None)

    def test_blank_api_key_is_rejected(self) -> None:
        with pytest.raises(ProviderNotConfiguredError):
            BraveSearchProvider(SecretStr(""))

    def test_zero_attempts_rejected(self) -> None:
        with pytest.raises(ValueError, match="max_attempts"):
            BraveSearchProvider(API_SECRET, max_attempts=0)


class TestSuccessfulSearch:
    def test_returns_normalised_results(self) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))

        response = provider.search(REQUEST, query_id="carrier:maersk")

        assert response.provider == "brave"
        assert response.query_id == "carrier:maersk"
        assert len(response.results) == 1
        assert response.retry_count == 0

    def test_result_fields_are_mapped(self) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))

        result = provider.search(REQUEST, query_id="q").results[0]

        assert result.title == "Maersk adds Jebel Ali call to Gulf service"
        assert str(result.url).startswith("https://www.example-shipping-news.com")
        assert result.publisher == "Example Shipping News"
        assert result.snippet.startswith("The carrier will call weekly")
        assert result.publication_date == date(2026, 2, 25)
        assert result.query_id == "q"

    def test_sends_api_key_and_parameters(self) -> None:
        provider, requests = mock_provider(json_response(brave_payload(brave_result())))

        _search(provider)

        request = requests[0]
        assert str(request.url).startswith(BRAVE_ENDPOINT)
        assert request.headers["X-Subscription-Token"] == API_KEY
        assert request.url.params["q"] == "Maersk Jebel Ali"
        assert request.url.params["count"] == "3"
        assert request.url.params["freshness"] == "pw"

    def test_freshness_omitted_when_unset(self) -> None:
        provider, requests = mock_provider(json_response(brave_payload(brave_result())))

        provider.search(SearchRequest(query="x"), query_id="q")

        assert "freshness" not in requests[0].url.params

    def test_records_elapsed_time(self) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))

        assert provider.search(REQUEST, query_id="q").elapsed_seconds >= 0.0


class TestFreshnessMapping:
    """Milestone 5.1: the four documented Brave freshness codes, and nothing
    else - never a fabricated value like the ``pd7`` this corrects."""

    @pytest.mark.parametrize(
        ("freshness_days", "code"),
        [(1, "pd"), (7, "pw"), (31, "pm"), (365, "py")],
    )
    def test_documented_values_map_to_their_code(self, freshness_days: int, code: str) -> None:
        provider, requests = mock_provider(json_response(brave_payload(brave_result())))

        provider.search(SearchRequest(query="x", freshness_days=freshness_days), query_id="q")

        assert requests[0].url.params["freshness"] == code

    def test_the_mapping_covers_exactly_the_documented_codes(self) -> None:
        # Pins the mapping itself, independent of how a request happens to
        # exercise it - a value silently added or dropped here is a change
        # to what this provider will send Brave.
        assert FRESHNESS_CODES == {1: "pd", 7: "pw", 31: "pm", 365: "py"}

    def test_seven_days_never_becomes_pd7(self) -> None:
        # The exact regression this correction fixes: freshness_days=7 was
        # sent as the undocumented "pd7" (an invalid pd-prefixed number)
        # instead of the documented "pw" code for a 7-day window.
        provider, requests = mock_provider(json_response(brave_payload(brave_result())))

        provider.search(SearchRequest(query="x", freshness_days=7), query_id="q")

        sent = requests[0].url.params["freshness"]
        assert sent != "pd7"
        assert sent == "pw"

    @pytest.mark.parametrize("freshness_days", [2, 3, 10, 14, 30, 90, 200])
    def test_an_undocumented_value_raises_before_any_request_is_sent(
        self, freshness_days: int
    ) -> None:
        provider, requests = mock_provider(json_response(brave_payload(brave_result())))

        with pytest.raises(ValueError, match=str(freshness_days)):
            provider.search(SearchRequest(query="x", freshness_days=freshness_days), query_id="q")

        # Fails clearly instead of silently sending an invalid parameter -
        # Brave is never asked at all.
        assert requests == []

    def test_the_error_names_the_supported_values(self) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))

        with pytest.raises(ValueError, match=r"\[1, 7, 31, 365\]"):
            provider.search(SearchRequest(query="x", freshness_days=10), query_id="q")

    def test_an_undocumented_value_is_not_retried(self) -> None:
        # A ValueError is a request we could never have sent, not a Brave
        # failure - retrying it would just repeat the same mistake three
        # times instead of failing loudly once.
        provider, requests = mock_provider(
            json_response(brave_payload(brave_result())), max_attempts=3
        )

        with pytest.raises(ValueError):
            provider.search(SearchRequest(query="x", freshness_days=10), query_id="q")

        assert requests == []

    def test_no_freshness_days_leaves_the_no_filter_behaviour_untouched(self) -> None:
        provider, requests = mock_provider(json_response(brave_payload(brave_result())))

        provider.search(SearchRequest(query="x"), query_id="q")

        assert "freshness" not in requests[0].url.params


class TestResultNormalisation:
    def test_missing_publication_date_is_none_not_invented(self) -> None:
        # A publication date we cannot trust is worse than none: the whole
        # recycled-coverage check turns on it.
        provider, _ = mock_provider(json_response(brave_payload(brave_result(page_age=None))))

        assert provider.search(REQUEST, query_id="q").results[0].publication_date is None

    def test_unparseable_publication_date_is_none(self) -> None:
        provider, _ = mock_provider(
            json_response(brave_payload(brave_result(page_age="last Tuesday")))
        )

        assert provider.search(REQUEST, query_id="q").results[0].publication_date is None

    def test_publisher_falls_back_to_hostname(self) -> None:
        provider, _ = mock_provider(
            json_response(
                brave_payload(brave_result(profile=None, url="https://www.gulfnews.com/a"))
            )
        )

        assert provider.search(REQUEST, query_id="q").results[0].publisher == "gulfnews.com"

    def test_missing_description_becomes_empty_snippet(self) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result(description=None))))

        assert provider.search(REQUEST, query_id="q").results[0].snippet == ""

    def test_multiple_results_preserved_in_order(self) -> None:
        provider, _ = mock_provider(
            json_response(
                brave_payload(
                    brave_result(title="First", url="https://e.com/1"),
                    brave_result(title="Second", url="https://e.com/2"),
                )
            )
        )

        titles = [r.title for r in provider.search(REQUEST, query_id="q").results]

        assert titles == ["First", "Second"]


class TestEmptyResults:
    def test_empty_result_list_is_not_an_error(self) -> None:
        # Zero results is a valid answer. Treating it as a failure would make
        # "nothing happened today" indistinguishable from "we broke".
        provider, _ = mock_provider(json_response(brave_payload()))

        assert provider.search(REQUEST, query_id="q").results == ()

    def test_response_without_a_web_key_is_empty_not_an_error(self) -> None:
        provider, _ = mock_provider(json_response({"type": "search"}))

        assert provider.search(REQUEST, query_id="q").results == ()


class TestFailureClassification:
    @pytest.mark.parametrize("status", [401, 403])
    def test_auth_failure(self, status: int) -> None:
        provider, requests = mock_provider(httpx.Response(status, text="{}"))

        with pytest.raises(ProviderAuthError, match=str(status)):
            _search(provider)
        # Never retried - the key will not become valid by asking again.
        assert len(requests) == 1

    def test_rate_limit_after_exhausting_attempts(self) -> None:
        provider, requests = mock_provider(httpx.Response(429, text="{}"), max_attempts=2)

        with pytest.raises(ProviderRateLimitError, match="after 2 attempts") as caught:
            _search(provider)
        assert len(requests) == 2
        assert caught.value.attempts == 2

    def test_rate_limit_honours_retry_after(self) -> None:
        delays: list[float] = []
        requests: list[httpx.Request] = []
        responses = [
            httpx.Response(429, text="{}", headers={"Retry-After": "4"}),
            json_response(brave_payload(brave_result())),
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return responses[len(requests) - 1]

        provider = BraveSearchProvider(
            API_SECRET,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=delays.append,
        )

        assert provider.search(REQUEST, query_id="q").retry_count == 1
        assert delays == [4.0]

    def test_malformed_retry_after_falls_back_to_backoff(self) -> None:
        delays: list[float] = []
        requests: list[httpx.Request] = []
        responses = [
            httpx.Response(429, text="{}", headers={"Retry-After": "soon"}),
            json_response(brave_payload()),
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return responses[len(requests) - 1]

        provider = BraveSearchProvider(
            API_SECRET,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=delays.append,
        )
        provider.search(REQUEST, query_id="q")

        assert delays and delays[0] > 0

    @pytest.mark.parametrize("status", [500, 502, 503])
    def test_server_error_is_retried_then_raises(self, status: int) -> None:
        provider, requests = mock_provider(httpx.Response(status, text="err"), max_attempts=3)

        with pytest.raises(ProviderTransientError, match="after 3 attempts"):
            _search(provider)
        assert len(requests) == 3

    def test_transient_failure_recovers_on_retry(self) -> None:
        provider, requests = mock_provider(
            httpx.Response(503, text="err"),
            json_response(brave_payload(brave_result())),
        )

        response = provider.search(REQUEST, query_id="q")

        assert len(response.results) == 1
        assert response.retry_count == 1
        assert len(requests) == 2

    def test_unexpected_client_error_is_not_retried(self) -> None:
        provider, requests = mock_provider(httpx.Response(418, text="teapot"))

        with pytest.raises(ProviderResponseError, match="418"):
            _search(provider)
        assert len(requests) == 1

    def test_network_error_is_transient(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        provider = BraveSearchProvider(
            API_SECRET,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            max_attempts=2,
            sleep=lambda _s: None,
        )

        with pytest.raises(ProviderTransientError, match="Brave request failed"):
            _search(provider)

    def test_timeout_is_transient(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("too slow")

        provider = BraveSearchProvider(
            API_SECRET,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            max_attempts=1,
            sleep=lambda _s: None,
        )

        with pytest.raises(ProviderTransientError, match="timed out"):
            _search(provider)


class TestMalformedResponses:
    def test_non_json_body(self) -> None:
        provider, _ = mock_provider(httpx.Response(200, text="<html>nope</html>"))

        with pytest.raises(ProviderResponseError, match="not JSON"):
            _search(provider)

    def test_json_that_is_not_an_object(self) -> None:
        provider, _ = mock_provider(httpx.Response(200, text="[1, 2, 3]"))

        with pytest.raises(ProviderResponseError, match="expected"):
            _search(provider)

    def test_web_field_of_wrong_type(self) -> None:
        provider, _ = mock_provider(json_response({"web": "not an object"}))

        with pytest.raises(ProviderResponseError, match="'web' field"):
            _search(provider)

    def test_results_field_of_wrong_type(self) -> None:
        provider, _ = mock_provider(json_response({"web": {"results": "nope"}}))

        with pytest.raises(ProviderResponseError, match=r"web\.results"):
            _search(provider)

    def test_result_entry_of_wrong_type(self) -> None:
        provider, _ = mock_provider(json_response({"web": {"results": ["a string"]}}))

        with pytest.raises(ProviderResponseError, match="result entry"):
            _search(provider)

    def test_entry_missing_url(self) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result(url=None))))

        with pytest.raises(ProviderResponseError, match="title or url"):
            _search(provider)

    def test_entry_with_unusable_url(self) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result(url="not-a-url"))))

        with pytest.raises(ProviderResponseError, match="could not be normalised"):
            _search(provider)

    def test_malformed_response_is_not_retried(self) -> None:
        # A bad body will not fix itself; retrying only hides the defect.
        provider, requests = mock_provider(httpx.Response(200, text="{{{"), max_attempts=3)

        with pytest.raises(ProviderResponseError):
            _search(provider)
        assert len(requests) == 1

    def test_error_carries_a_bounded_payload_snippet(self) -> None:
        # The raw bytes are the only way to diagnose a parse failure later.
        body = "x" * 5_000
        provider, _ = mock_provider(httpx.Response(200, text=body))

        with pytest.raises(ProviderResponseError) as caught:
            _search(provider)

        snippet = caught.value.payload_snippet
        assert snippet is not None
        assert len(snippet) == 2_000


class TestRawCapture:
    def test_raw_payload_absent_by_default(self) -> None:
        # Normal runs must not accumulate copies of provider responses.
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))

        assert provider.search(REQUEST, query_id="q").raw_payload is None

    def test_raw_payload_present_when_enabled(self) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())), capture_raw=True)

        raw = provider.search(REQUEST, query_id="q").raw_payload

        assert raw is not None
        assert json.loads(raw)["web"]["results"]


class TestClientLifecycle:
    def test_context_manager_closes_an_owned_client(self) -> None:
        provider = BraveSearchProvider(API_SECRET, timeout_seconds=1.0)

        with provider:
            pass

        assert provider._client.is_closed

    def test_injected_client_is_not_closed(self) -> None:
        client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
        provider = BraveSearchProvider(API_SECRET, client=client)

        provider.close()

        assert not client.is_closed


class TestErrorDiagnostics:
    def test_payload_snippet_is_none_when_no_payload_was_captured(self) -> None:
        assert ProviderResponseError("bad shape").payload_snippet is None

    def test_retryable_flags_encode_the_retry_policy(self) -> None:
        # The class hierarchy *is* the policy; nothing else decides.
        assert ProviderRateLimitError("x").retryable
        assert ProviderTransientError("x").retryable
        assert not ProviderAuthError("x").retryable
        assert not ProviderResponseError("x").retryable
        assert not ProviderNotConfiguredError("x").retryable


class TestDomainRestriction:
    """Milestone 5.2 added provider-neutral ``include_domains``; Brave has no
    parameter for it and must refuse rather than silently widen the search."""

    def test_a_domain_restriction_is_refused_before_any_request(self) -> None:
        provider, requests = mock_provider(json_response(brave_payload(brave_result())))

        with pytest.raises(ValueError, match="site:"):
            provider.search(SearchRequest(query="x", include_domains=("wam.ae",)), query_id="q")

        assert requests == []

    def test_existing_requests_are_unchanged(self) -> None:
        provider, requests = mock_provider(json_response(brave_payload(brave_result())))

        provider.search(REQUEST, query_id="q")

        assert dict(requests[0].url.params) == {
            "q": "Maersk Jebel Ali",
            "count": "3",
            "freshness": "pw",
        }
        assert requests[0].method == "GET"
