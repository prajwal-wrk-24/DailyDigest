"""Exa Search provider (Milestone 5.2 - shadow evaluation only).

The second :class:`~daily_digest.providers.base.SearchProvider`. Brave remains the
production default; Exa exists so the same queries can be compared through the
same downstream pipeline (``verification/shadow.py``, ADR-0016). Its API key
comes from ``EXA_API_KEY`` via ``Settings`` only and is required at the point of
use, exactly as Brave's is.

Wire contract, verified against the official reference and the ``exa-py`` SDK
source (not remembered syntax): ``POST https://api.exa.ai/search`` with an
``x-api-key`` header and a JSON body - ``query``, ``type``, ``numResults``,
``startPublishedDate`` (ISO 8601), ``includeDomains`` and
``contents.highlights.maxCharacters``. The response carries ``results[]`` with
``url``, ``title``, ``publishedDate`` and ``highlights``, and a per-request
``costDollars.total``.

**Dates are a filter, not evidence** - the same rule as Brave (``docs/architecture.md``
7.1a). Exa documents ``publishedDate`` as an *estimated* creation date, and in
practice a static regulation page can carry a recent crawl date. It is parsed
into ``SearchResult.publication_date`` only when present, never invented, and
never taken as proof that the underlying development is current.
"""

import json
import random
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr, ValidationError

from daily_digest.logging_setup import get_logger
from daily_digest.models.search import SearchResult
from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.providers.errors import (
    ProviderAuthError,
    ProviderNotConfiguredError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransientError,
)

logger = get_logger(__name__)

EXA_ENDPOINT: Final = "https://api.exa.ai/search"
PROVIDER_NAME: Final = "exa"

SEARCH_TYPE: Final = "auto"
"""Exa's documented default search type, sent explicitly so a change in Exa's
default cannot silently change what an evaluation measured."""

HIGHLIGHT_MAX_CHARACTERS: Final = 400
"""Highlights, never full page text: comparable in size to a Brave snippet, so
the providers are compared on what they found rather than on how much text
extraction was handed - and so a result stays cheap to extract from."""

SNIPPET_MAX_CHARACTERS: Final = 500
"""Hard cap on the normalised snippet, whatever Exa returns."""

_AUTH_STATUSES: Final = frozenset({401, 403})
_PAYMENT_STATUS: Final = 402
_RATE_LIMIT_STATUS: Final = 429
_MAX_BACKOFF_SECONDS: Final = 30.0


def _hostname(url: str) -> str | None:
    """Best-effort publisher name: Exa gives no publisher, only an author."""
    host = urlsplit(url).hostname
    return host.removeprefix("www.") if host else None


def _parse_published_date(value: object) -> date | None:
    """Read Exa's ``publishedDate``; absent or unparseable is simply unknown."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _snippet(highlights: object) -> str:
    """One concise snippet from Exa's highlight list."""
    if not isinstance(highlights, list):
        return ""
    joined = " … ".join(
        " ".join(item.split()) for item in highlights if isinstance(item, str) and item.strip()
    )
    return joined[:SNIPPET_MAX_CHARACTERS]


class ExaSearchProvider(SearchProvider):
    """Search the web through the Exa Search API."""

    name = PROVIDER_NAME

    def __init__(
        self,
        api_key: SecretStr | None,
        *,
        client: httpx.Client | None = None,
        timeout_seconds: float = 30.0,
        max_attempts: int = 3,
        capture_raw: bool = False,
        reference_time: datetime | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Build a provider.

        Args:
            api_key: from ``EXA_API_KEY`` via ``Settings``. Required.
            client: an ``httpx.Client``; tests supply a ``MockTransport``.
            max_attempts: total attempts per query, retries included.
            capture_raw: keep the unparsed body on the response.
            reference_time: the instant ``freshness_days`` counts back from.
                An evaluation pins one per run so every query shares the same
                window; when absent, the current time at each request is used.
                Must be timezone-aware.
            sleep: injected so tests exercise backoff without waiting.

        Raises:
            ProviderNotConfiguredError: no API key.
        """
        if api_key is None or not api_key.get_secret_value():
            raise ProviderNotConfiguredError("EXA_API_KEY is not set; the Exa provider cannot run")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if reference_time is not None and reference_time.tzinfo is None:
            raise ValueError("reference_time must be timezone-aware")

        self._api_key = api_key
        self._max_attempts = max_attempts
        self._capture_raw = capture_raw
        self._reference_time = reference_time
        self._sleep = sleep
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_seconds)

    def close(self) -> None:
        """Close the HTTP client, if this provider created it."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "ExaSearchProvider":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------

    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        """Run one search, retrying only genuinely retryable failures."""
        started = time.monotonic()
        retries = 0
        last_error: ProviderRateLimitError | ProviderTransientError | None = None
        body = self.request_body(request)

        for attempt in range(1, self._max_attempts + 1):
            try:
                payload, raw = self._request(body)
            except (ProviderRateLimitError, ProviderTransientError) as exc:
                last_error = exc
                if attempt == self._max_attempts:
                    break
                retries += 1
                delay = self._backoff(attempt, getattr(exc, "retry_after", None))
                logger.warning(
                    "search attempt failed, retrying",
                    extra={
                        "query_id": query_id,
                        "attempt": attempt,
                        "delay_seconds": round(delay, 2),
                        "error": str(exc),
                    },
                )
                self._sleep(delay)
                continue

            return SearchResponse(
                provider=self.name,
                query_id=query_id,
                results=self._normalise(payload, query_id=query_id, raw=raw),
                elapsed_seconds=time.monotonic() - started,
                retry_count=retries,
                raw_payload=raw if self._capture_raw else None,
                reported_cost_usd=self._reported_cost(payload),
            )

        assert last_error is not None
        final = type(last_error)(f"{last_error} (after {self._max_attempts} attempts)")
        final.attempts = self._max_attempts
        raise final from last_error

    def request_body(self, request: SearchRequest) -> dict[str, Any]:
        """The JSON body sent for ``request`` - public so a run can record
        exactly what it asked, including the resolved date window."""
        body: dict[str, Any] = {
            "query": request.query,
            "type": SEARCH_TYPE,
            "numResults": request.max_results,
            "contents": {"highlights": {"maxCharacters": HIGHLIGHT_MAX_CHARACTERS}},
        }
        if request.freshness_days is not None:
            reference = self._reference_time or datetime.now(UTC)
            start = reference.astimezone(UTC) - timedelta(days=request.freshness_days)
            body["startPublishedDate"] = start.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        if request.include_domains:
            body["includeDomains"] = list(request.include_domains)
        return body

    # ------------------------------------------------------------------

    def _request(self, body: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """Perform one HTTP call and classify the outcome."""
        try:
            response = self._client.post(
                EXA_ENDPOINT,
                json=body,
                headers={
                    "Accept": "application/json",
                    "x-api-key": self._api_key.get_secret_value(),
                },
            )
        except httpx.TimeoutException as exc:
            raise ProviderTransientError(f"Exa request timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ProviderTransientError(f"Exa request failed: {exc}") from exc

        self._raise_for_status(response)

        text = response.text
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProviderResponseError(
                f"Exa returned a body that is not JSON: {exc}", raw_payload=text
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderResponseError(
                f"Exa returned {type(payload).__name__} where an object was expected",
                raw_payload=text,
            )
        return payload, text

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        """Translate an HTTP status into the shared provider error hierarchy."""
        status = response.status_code
        if status in _AUTH_STATUSES:
            raise ProviderAuthError(f"Exa rejected the API key (HTTP {status})")
        if status == _PAYMENT_STATUS:
            # Out of credits or over the key's budget. Not retryable - asking
            # again will not add credit - and, like an auth failure, a property
            # of the key rather than of the request.
            raise ProviderQuotaExhaustedError(
                "Exa refused the request: out of credits or API key budget exceeded (HTTP 402)"
            )
        if status == _RATE_LIMIT_STATUS:
            header = response.headers.get("Retry-After")
            retry_after: float | None = None
            if header is not None:
                try:
                    retry_after = float(header)
                except ValueError:
                    retry_after = None
            raise ProviderRateLimitError(
                "Exa rate limit reached (HTTP 429)", retry_after=retry_after
            )
        if status >= 500:
            raise ProviderTransientError(f"Exa server error (HTTP {status})")
        if status >= 400:
            raise ProviderResponseError(f"Exa returned HTTP {status}", raw_payload=response.text)

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        """Seconds to wait before the next attempt - Brave's policy exactly."""
        if retry_after is not None and retry_after >= 0:
            return min(retry_after, _MAX_BACKOFF_SECONDS)
        base = min(2.0 ** (attempt - 1), _MAX_BACKOFF_SECONDS)
        return base + random.uniform(0, base / 2)

    @staticmethod
    def _reported_cost(payload: dict[str, Any]) -> float | None:
        """Exa's own per-request cost, when present and well-formed."""
        cost = payload.get("costDollars")
        total = cost.get("total") if isinstance(cost, dict) else None
        if isinstance(total, int | float) and not isinstance(total, bool) and total >= 0:
            return float(total)
        return None

    def _normalise(
        self, payload: dict[str, Any], *, query_id: str, raw: str
    ) -> tuple[SearchResult, ...]:
        """Turn an Exa response into ``SearchResult`` records.

        An empty result list is a valid answer. A response whose shape cannot
        be read is an error, never a silent empty list.
        """
        entries = payload.get("results", [])
        if not isinstance(entries, list):
            raise ProviderResponseError(
                f"Exa 'results' was {type(entries).__name__}, expected a list", raw_payload=raw
            )

        retrieved_at = datetime.now(UTC)
        results: list[SearchResult] = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ProviderResponseError(
                    f"Exa result entry was {type(entry).__name__}, expected an object",
                    raw_payload=raw,
                )
            url = entry.get("url")
            if not isinstance(url, str) or not url:
                raise ProviderResponseError("Exa result entry has no usable url", raw_payload=raw)

            title = entry.get("title")
            if not isinstance(title, str) or not title.strip():
                # Exa does return untitled pages. The URL is a label, not an
                # invented fact - the same spirit as a hostname publisher.
                title = url
            try:
                results.append(
                    SearchResult(
                        title=title.strip(),
                        url=url,
                        publisher=_hostname(url),
                        snippet=_snippet(entry.get("highlights")),
                        publication_date=_parse_published_date(entry.get("publishedDate")),
                        retrieved_at=retrieved_at,
                        provider=self.name,
                        query_id=query_id,
                    )
                )
            except ValidationError as exc:
                raise ProviderResponseError(
                    f"Exa result entry could not be normalised: {exc}", raw_payload=raw
                ) from exc
        return tuple(results)
