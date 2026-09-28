"""Brave Search provider.

The first :class:`~daily_digest.providers.base.SearchProvider`. Reads its API
key from the environment only - never from a committed file - and is required
at the point of use, so an absent key fails here rather than at import time.

**Freshness is a retrieval filter, not evidence.** ``freshness`` (see
``FRESHNESS_CODES``) asks Brave to restrict *which pages it returns* by page
age - and Brave documents that age as "the most relevant date reported by the
content, such as its published or last modified date", not necessarily first
publication. A result passing the filter is not proof the underlying
development is current, and a result Brave has no fresh index entry for is
not proof it is old or that nothing happened - only that Brave's index has no
recent, dated page for it. Nothing here infers an event date from freshness
or from ``page_age``: :func:`_parse_page_age` only ever reads what Brave
reports, and whether a development is itself current, stale or a repeat of
something already tracked stays the verifier's decision, made from evidence
(see ``docs/architecture.md`` section 7.1a).
"""

import json
import random
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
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
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransientError,
)

logger = get_logger(__name__)

BRAVE_ENDPOINT: Final = "https://api.search.brave.com/res/v1/web/search"
PROVIDER_NAME: Final = "brave"

_AUTH_STATUSES: Final = frozenset({401, 403})
_RATE_LIMIT_STATUS: Final = 429
_MAX_BACKOFF_SECONDS: Final = 30.0

FRESHNESS_CODES: Final[dict[int, str]] = {1: "pd", 7: "pw", 31: "pm", 365: "py"}
"""``SearchRequest.freshness_days`` values this provider knows how to express.

Brave's documented `freshness` values are `pd` (24h), `pw` (7d), `pm` (31d),
`py` (365d), or an explicit `YYYY-MM-DDtoYYYY-MM-DD` range - never a bare
number appended to a letter. `f"pd{n}"` (Milestone 5's own bug, corrected in
5.1) silently sent an undocumented value that Brave appears to ignore, so a
7-day request retrieved whatever Brave's default freshness happens to be
rather than the last 7 days.

Only these four values are mapped; a request for anything else raises rather
than inventing a fifth undocumented code. Explicit date-range freshness is
deliberately not built here - nothing yet has the reference-date semantics an
arbitrary window needs, and brief section 13 rules out building it on spec.
"""


def _hostname(url: str) -> str | None:
    """Best-effort publisher name when the provider gives none."""
    host = urlsplit(url).hostname
    return host.removeprefix("www.") if host else None


def _parse_page_age(value: object) -> date | None:
    """Read Brave's ``page_age`` into a date, tolerating what it actually sends.

    Absent or unparseable ages are simply unknown. A publication date we
    cannot trust is worse than none, because the whole recycled-coverage
    check turns on it.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


class BraveSearchProvider(SearchProvider):
    """Search the web through the Brave Search API."""

    name = PROVIDER_NAME

    def __init__(
        self,
        api_key: SecretStr | None,
        *,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        max_attempts: int = 3,
        capture_raw: bool = False,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Build a provider.

        Args:
            api_key: from ``BRAVE_SEARCH_API_KEY`` via ``Settings``. Required.
            client: an ``httpx.Client``; tests supply one with a
                ``MockTransport`` so no test ever reaches the network.
            max_attempts: total attempts per query, retries included.
            capture_raw: keep the unparsed body on the response. Off by
                default so run artefacts do not accumulate provider payloads.
            sleep: injected so tests exercise backoff without waiting.

        Raises:
            ProviderNotConfiguredError: no API key.
        """
        if api_key is None or not api_key.get_secret_value():
            raise ProviderNotConfiguredError(
                "BRAVE_SEARCH_API_KEY is not set; the Brave provider cannot run"
            )
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

        self._api_key = api_key
        self._max_attempts = max_attempts
        self._capture_raw = capture_raw
        self._sleep = sleep
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_seconds)

    def close(self) -> None:
        """Close the HTTP client, if this provider created it."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "BraveSearchProvider":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------

    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        """Run one search, retrying only genuinely retryable failures."""
        started = time.monotonic()
        retries = 0
        last_error: ProviderRateLimitError | ProviderTransientError | None = None

        for attempt in range(1, self._max_attempts + 1):
            try:
                payload, raw = self._request(request)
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
            )

        assert last_error is not None
        final = type(last_error)(f"{last_error} (after {self._max_attempts} attempts)")
        final.attempts = self._max_attempts
        raise final from last_error

    # ------------------------------------------------------------------

    def _request(self, request: SearchRequest) -> tuple[dict[str, Any], str]:
        """Perform one HTTP call and classify the outcome.

        Raises:
            ValueError: ``request.freshness_days`` has no documented Brave
                freshness code (see ``FRESHNESS_CODES``). Raised before any
                network call, and deliberately not a ``ProviderError`` - it
                is not a Brave failure, it is a request this provider was
                never able to send. Not caught by collection's per-query
                resilience loop, because a bad value comes from run-wide
                configuration and would be identically wrong for every query
                in the run - failing the whole run loudly is the point.
                Also raised, for the same reasons, for a non-empty
                ``request.include_domains``, which Brave cannot express.
        """
        if request.include_domains:
            # Brave has no domain-restriction parameter. Ignoring the field
            # would silently widen the search, so refuse it; a Brave query
            # restricts by domain with `site:` in the query text instead.
            raise ValueError(
                "Brave has no domain-inclusion parameter; use site:<domain> in the query "
                f"instead of include_domains={list(request.include_domains)}"
            )
        params: dict[str, str | int] = {
            "q": request.query,
            "count": request.max_results,
        }
        if request.freshness_days is not None:
            try:
                params["freshness"] = FRESHNESS_CODES[request.freshness_days]
            except KeyError:
                raise ValueError(
                    f"freshness_days={request.freshness_days} has no documented Brave "
                    f"freshness code; supported values are "
                    f"{sorted(FRESHNESS_CODES)} (mapping to "
                    f"{[FRESHNESS_CODES[d] for d in sorted(FRESHNESS_CODES)]})"
                ) from None

        try:
            response = self._client.get(
                BRAVE_ENDPOINT,
                params=params,
                headers={
                    "Accept": "application/json",
                    "X-Subscription-Token": self._api_key.get_secret_value(),
                },
            )
        except httpx.TimeoutException as exc:
            raise ProviderTransientError(f"Brave request timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ProviderTransientError(f"Brave request failed: {exc}") from exc

        self._raise_for_status(response)

        body = response.text
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise ProviderResponseError(
                f"Brave returned a body that is not JSON: {exc}", raw_payload=body
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderResponseError(
                f"Brave returned {type(payload).__name__} where an object was expected",
                raw_payload=body,
            )
        return payload, body

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        """Translate an HTTP status into the provider error hierarchy."""
        status = response.status_code
        if status in _AUTH_STATUSES:
            raise ProviderAuthError(f"Brave rejected the API key (HTTP {status})")
        if status == _RATE_LIMIT_STATUS:
            header = response.headers.get("Retry-After")
            retry_after: float | None = None
            if header is not None:
                try:
                    retry_after = float(header)
                except ValueError:
                    retry_after = None
            raise ProviderRateLimitError(
                "Brave rate limit reached (HTTP 429)", retry_after=retry_after
            )
        if status >= 500:
            raise ProviderTransientError(f"Brave server error (HTTP {status})")
        if status >= 400:
            raise ProviderResponseError(f"Brave returned HTTP {status}", raw_payload=response.text)

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        """Seconds to wait before the next attempt.

        Honours the provider's own ``Retry-After`` when it gave one; otherwise
        exponential with jitter, so concurrent runs do not resynchronise.
        """
        if retry_after is not None and retry_after >= 0:
            return min(retry_after, _MAX_BACKOFF_SECONDS)
        base = min(2.0 ** (attempt - 1), _MAX_BACKOFF_SECONDS)
        return base + random.uniform(0, base / 2)

    def _normalise(
        self, payload: dict[str, Any], *, query_id: str, raw: str
    ) -> tuple[SearchResult, ...]:
        """Turn a Brave response into ``SearchResult`` records.

        An empty result set is a valid answer, not an error. A response whose
        shape we cannot read at all is an error, because silently returning
        nothing would be indistinguishable from a genuine zero-result search.
        """
        web = payload.get("web", {})
        if not isinstance(web, dict):
            raise ProviderResponseError(
                f"Brave 'web' field was {type(web).__name__}, expected an object",
                raw_payload=raw,
            )
        entries = web.get("results", [])
        if not isinstance(entries, list):
            raise ProviderResponseError(
                f"Brave 'web.results' was {type(entries).__name__}, expected a list",
                raw_payload=raw,
            )

        retrieved_at = datetime.now(UTC)
        results: list[SearchResult] = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ProviderResponseError(
                    f"Brave result entry was {type(entry).__name__}, expected an object",
                    raw_payload=raw,
                )
            url = entry.get("url")
            title = entry.get("title")
            if not isinstance(url, str) or not isinstance(title, str) or not title:
                raise ProviderResponseError(
                    "Brave result entry is missing a usable title or url", raw_payload=raw
                )

            profile = entry.get("profile")
            publisher = profile.get("name") if isinstance(profile, dict) else None
            if not isinstance(publisher, str) or not publisher:
                publisher = _hostname(url)

            description = entry.get("description")
            try:
                results.append(
                    SearchResult(
                        title=title,
                        url=url,
                        publisher=publisher,
                        snippet=description if isinstance(description, str) else "",
                        publication_date=_parse_page_age(entry.get("page_age")),
                        retrieved_at=retrieved_at,
                        provider=self.name,
                        query_id=query_id,
                    )
                )
            except ValidationError as exc:
                raise ProviderResponseError(
                    f"Brave result entry could not be normalised: {exc}", raw_payload=raw
                ) from exc
        return tuple(results)
