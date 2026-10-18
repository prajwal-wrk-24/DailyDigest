"""OpenAI model provider.

The first :class:`~daily_digest.providers.model.ModelProvider`. Calls the
Responses API directly over ``httpx`` rather than through the official
``openai`` package - see ADR-0010 for why. Structurally this is deliberately
the same shape as :class:`~daily_digest.providers.brave.BraveSearchProvider`:
key required at construction from the environment only, injectable client and
sleep function, bounded exponential backoff, and the same status-code-to-error
mapping. Consistency with the proven Brave shape was chosen over inventing a
different one.
"""

import json
import random
import re
import time
from collections.abc import Callable
from typing import Any, Final

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from daily_digest.logging_setup import get_logger
from daily_digest.providers.errors import (
    ProviderAuthError,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransientError,
)
from daily_digest.providers.model import ModelProvider, ModelRequest, ModelResponse

logger = get_logger(__name__)

OPENAI_RESPONSES_ENDPOINT: Final = "https://api.openai.com/v1/responses"
PROVIDER_NAME: Final = "openai"

_AUTH_STATUSES: Final = frozenset({401, 403})
_RATE_LIMIT_STATUS: Final = 429
_MAX_BACKOFF_SECONDS: Final = 30.0

FLEX_TIER: Final = "flex"
"""The Responses API ``service_tier`` value that requests Flex processing. Standard is
requested by omitting the field, exactly as before Flex existed."""


class FlexCapacityUnavailableError(ProviderError):
    """A Flex request was refused for lack of capacity: HTTP 429 "Resource Unavailable".

    OpenAI documents that this response is not charged. Internal to the provider: it is
    raised by one request and always consumed by :meth:`OpenAIProvider.generate`, which
    answers it with one Standard request. It is deliberately *not* a rate-limit or
    transient error, so no generic retry path can treat it as one.
    """


QUOTA_EXHAUSTED_CODES: Final = frozenset({"insufficient_quota"})
"""OpenAI error codes on an HTTP 429 that mean the account's credit or quota is
spent, not that requests are arriving too fast. OpenAI's error-code guide
documents both under 429: "Rate limit reached for requests" (retry after a
pause) and "You exceeded your current quota, please check your plan and
billing details", whose body carries ``"code": "insufficient_quota"`` and
``"type": "insufficient_quota"``. Only the documented code is listed."""


class OpenAIProvider(ModelProvider):
    """Structured completions through the OpenAI Responses API."""

    name = PROVIDER_NAME

    def __init__(
        self,
        api_key: SecretStr | None,
        *,
        model: str,
        client: httpx.Client | None = None,
        timeout_seconds: float = 30.0,
        max_attempts: int = 3,
        reasoning_effort: str | None = None,
        service_tier: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Build a provider.

        One instance serves one workflow stage. Extraction and verification
        differ only in the model and the effort configured here, so a second
        provider class for the second stage would be pure duplication
        (ADR-0013).

        Args:
            api_key: from ``OPENAI_API_KEY`` via ``Settings``. Required.
            model: the model id for this stage, read by the caller from
                ``config/models.yaml`` - never hard-coded here (brief section
                4.1).
            client: an ``httpx.Client``; tests supply one with a
                ``MockTransport`` so no test ever reaches the network.
            max_attempts: total attempts per call, retries included.
            reasoning_effort: sent as the Responses API's top-level
                ``reasoning.effort`` when set, and omitted entirely when not.
                Also configuration (``StageModelConfig.reasoning_effort``):
                verification runs deliberately higher than extraction.
            service_tier: ``"flex"`` requests Flex processing (half price, may queue or be
                refused for capacity); ``None`` sends no tier, which is Standard exactly as
                before. A Flex request refused with a confirmed 429 "Resource Unavailable"
                is answered with one Standard request (see :meth:`generate`).
            sleep: injected so tests exercise backoff without waiting.

        Raises:
            ProviderNotConfiguredError: no API key.
        """
        if api_key is None or not api_key.get_secret_value():
            raise ProviderNotConfiguredError(
                "OPENAI_API_KEY is not set; the OpenAI provider cannot run"
            )
        if not model:
            raise ValueError("model must not be empty")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if service_tier not in (None, FLEX_TIER):
            raise ValueError(f"service_tier must be None or {FLEX_TIER!r}, not {service_tier!r}")

        self._api_key = api_key
        self._model = model
        self._max_attempts = max_attempts
        self._reasoning_effort = reasoning_effort
        self._service_tier = service_tier
        self._sleep = sleep
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_seconds)

    def close(self) -> None:
        """Close the HTTP client, if this provider created it."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "OpenAIProvider":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------

    def generate[T: BaseModel](
        self,
        request: ModelRequest,
        *,
        response_model: type[T],
        call_id: str,
        json_schema: dict[str, Any] | None = None,
    ) -> ModelResponse[T]:
        """Ask the model for a ``response_model``, retrying only genuinely
        retryable failures.

        **Flex.** A Flex request refused with a confirmed capacity 429 was not charged and
        produced nothing, so it is answered immediately with one Standard request, and the
        rest of this call stays on Standard. That fallback is not a retry and does not
        spend an attempt. Nothing else changes tier: a timeout, a 5xx, an ordinary rate
        limit or an unrecognised 429 may have been billed or may clear, so they follow the
        usual same-tier retry rules and are never answered with a Standard request.
        """
        started = time.monotonic()
        retries = 0
        last_error: ProviderRateLimitError | ProviderTransientError | None = None
        tier = self._service_tier

        for attempt in range(1, self._max_attempts + 1):
            try:
                try:
                    payload, raw = self._request(request, response_model, json_schema, tier)
                except FlexCapacityUnavailableError:
                    logger.warning(
                        "Flex capacity unavailable; falling back to Standard for this call",
                        extra={"call_id": call_id, "model": self._model},
                    )
                    tier = None
                    payload, raw = self._request(request, response_model, json_schema, tier)
            except (ProviderRateLimitError, ProviderTransientError) as exc:
                last_error = exc
                if attempt == self._max_attempts:
                    break
                retries += 1
                delay = self._backoff(attempt, getattr(exc, "retry_after", None))
                logger.warning(
                    "model call failed, retrying",
                    extra={
                        "call_id": call_id,
                        "attempt": attempt,
                        "delay_seconds": round(delay, 2),
                        "error": str(exc),
                    },
                )
                self._sleep(delay)
                continue
            except ProviderError as exc:
                exc.attempts = attempt
                raise

            parsed = self._parse(payload, response_model=response_model, raw=raw)

            usage_raw = payload.get("usage")
            usage: dict[str, Any] = usage_raw if isinstance(usage_raw, dict) else {}
            details_raw = usage.get("input_tokens_details")
            input_details: dict[str, Any] = details_raw if isinstance(details_raw, dict) else {}
            output_raw = usage.get("output_tokens_details")
            output_details: dict[str, Any] = output_raw if isinstance(output_raw, dict) else {}

            return ModelResponse[T](
                provider=self.name,
                model=self._model,
                parsed=parsed,
                input_tokens=_as_int(usage.get("input_tokens")),
                output_tokens=_as_int(usage.get("output_tokens")),
                cached_tokens=_as_int(input_details.get("cached_tokens")),
                reasoning_tokens=_as_int(output_details.get("reasoning_tokens")),
                elapsed_seconds=time.monotonic() - started,
                retry_count=retries,
                service_tier=_served_tier(payload),
            )

        assert last_error is not None
        final = type(last_error)(f"{last_error} (after {self._max_attempts} attempts)")
        final.attempts = self._max_attempts
        raise final from last_error

    # ------------------------------------------------------------------

    def _request(
        self,
        request: ModelRequest,
        response_model: type[BaseModel],
        json_schema: dict[str, Any] | None,
        tier: str | None,
    ) -> tuple[dict[str, Any], str]:
        """Perform one HTTP call and classify the outcome."""
        schema = json_schema if json_schema is not None else response_model.model_json_schema()
        body: dict[str, Any] = {
            "model": self._model,
            "instructions": request.instructions,
            "input": request.input,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": response_model.__name__,
                    "schema": schema,
                    "strict": True,
                }
            },
        }
        if self._reasoning_effort is not None:
            body["reasoning"] = {"effort": self._reasoning_effort}
        if tier is not None:
            body["service_tier"] = tier

        try:
            response = self._client.post(
                OPENAI_RESPONSES_ENDPOINT,
                json=body,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self._api_key.get_secret_value()}",
                },
            )
        except httpx.TimeoutException as exc:
            raise ProviderTransientError(f"OpenAI request timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ProviderTransientError(f"OpenAI request failed: {exc}") from exc

        self._raise_for_status(response, requested_tier=tier)

        raw = response.text
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderResponseError(
                f"OpenAI returned a body that is not JSON: {exc}", raw_payload=raw
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderResponseError(
                f"OpenAI returned {type(payload).__name__} where an object was expected",
                raw_payload=raw,
            )
        return payload, raw

    @staticmethod
    def _raise_for_status(response: httpx.Response, *, requested_tier: str | None = None) -> None:
        """Translate an HTTP status into the provider error hierarchy."""
        status = response.status_code
        if status in _AUTH_STATUSES:
            raise ProviderAuthError(f"OpenAI rejected the API key (HTTP {status})")
        if status == _RATE_LIMIT_STATUS:
            spent = _error_codes(response) & QUOTA_EXHAUSTED_CODES
            if spent:
                raise ProviderQuotaExhaustedError(
                    f"OpenAI reports the account's quota is exhausted "
                    f"({', '.join(sorted(spent))}, HTTP 429); not retried"
                )
            if requested_tier == FLEX_TIER and _is_flex_capacity_refusal(response):
                raise FlexCapacityUnavailableError(
                    "OpenAI Flex capacity unavailable (HTTP 429 Resource Unavailable)"
                )
            header = response.headers.get("Retry-After")
            retry_after: float | None = None
            if header is not None:
                try:
                    retry_after = float(header)
                except ValueError:
                    retry_after = None
            raise ProviderRateLimitError(
                "OpenAI rate limit reached (HTTP 429)", retry_after=retry_after
            )
        if status >= 500:
            raise ProviderTransientError(f"OpenAI server error (HTTP {status})")
        if status >= 400:
            raise ProviderResponseError(f"OpenAI returned HTTP {status}", raw_payload=response.text)

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        """Seconds to wait before the next attempt. Same policy as Brave's:
        honour the provider's own ``Retry-After``, otherwise exponential with
        jitter so concurrent runs do not resynchronise."""
        if retry_after is not None and retry_after >= 0:
            return min(retry_after, _MAX_BACKOFF_SECONDS)
        base = min(2.0 ** (attempt - 1), _MAX_BACKOFF_SECONDS)
        return base + random.uniform(0, base / 2)

    def _parse[T: BaseModel](
        self, payload: dict[str, Any], *, response_model: type[T], raw: str
    ) -> T:
        """Extract and validate the structured output from a Responses payload.

        Handles the documented shapes: a completed response with an
        ``output_text`` content item carrying the JSON text, a ``refusal``
        content item (the model declined - not malformed, but not usable
        either), and an incomplete or errored response.
        """
        status = payload.get("status")
        if status == "failed":
            error = payload.get("error")
            message = error.get("message") if isinstance(error, dict) else "unknown error"
            raise ProviderResponseError(f"OpenAI response failed: {message}", raw_payload=raw)
        if status == "incomplete":
            details = payload.get("incomplete_details")
            reason = details.get("reason") if isinstance(details, dict) else "unknown reason"
            raise ProviderResponseError(
                f"OpenAI response was incomplete: {reason}", raw_payload=raw
            )

        output = payload.get("output")
        if not isinstance(output, list):
            raise ProviderResponseError(
                f"OpenAI 'output' was {type(output).__name__}, expected a list", raw_payload=raw
            )

        text = self._extract_output_text(output, raw=raw)
        try:
            parsed_json = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProviderResponseError(
                f"OpenAI structured output was not valid JSON: {exc}", raw_payload=raw
            ) from exc

        try:
            return response_model.model_validate(parsed_json)
        except ValidationError as exc:
            raise ProviderResponseError(
                f"OpenAI structured output did not match the schema: {exc}", raw_payload=raw
            ) from exc

    @staticmethod
    def _extract_output_text(output: list[Any], *, raw: str) -> str:
        """Find the message's text content, or raise on a refusal or an
        unrecognised shape."""
        for item in output:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for piece in content:
                if not isinstance(piece, dict):
                    continue
                text = piece.get("text")
                if piece.get("type") == "output_text" and isinstance(text, str):
                    return text
                if piece.get("type") == "refusal":
                    refusal = piece.get("refusal", "no reason given")
                    raise ProviderResponseError(
                        f"OpenAI refused the request: {refusal}", raw_payload=raw
                    )
        raise ProviderResponseError(
            "OpenAI response contained no usable output text", raw_payload=raw
        )


def _error_codes(response: httpx.Response) -> frozenset[str]:
    """The ``error.code`` and ``error.type`` values of an OpenAI error body;
    empty when the body carries neither."""
    try:
        payload = json.loads(response.text)
    except json.JSONDecodeError:
        return frozenset()
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return frozenset()
    return frozenset(value for key in ("code", "type") if isinstance(value := error.get(key), str))


def _is_flex_capacity_refusal(response: httpx.Response) -> bool:
    """Whether a 429 is OpenAI's Flex "Resource Unavailable" refusal, and nothing else.

    OpenAI documents the status and the name, not the body, so this reads the error's
    ``code``, ``type`` and ``message`` and requires the words "resource unavailable"
    (any case, ``_``/``-`` as spaces). The caller has already ruled out a spent quota.
    An ordinary rate limit, an unreadable body or any other 429 is not: those return
    ``False`` and so are never answered with a Standard request.
    """
    try:
        payload = json.loads(response.text)
    except json.JSONDecodeError:
        return False
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return False
    for key in ("code", "type", "message"):
        value = error.get(key)
        if (
            isinstance(value, str)
            and "resource unavailable" in re.sub(r"[_\-]+", " ", value).casefold()
        ):
            return True
    return False


def _served_tier(payload: dict[str, Any]) -> str | None:
    """The tier OpenAI reports it served the request on; ``None`` if it reports none."""
    tier = payload.get("service_tier")
    return tier if isinstance(tier, str) and tier else None


def _as_int(value: object) -> int:
    """Coerce a usage-field value to a non-negative int, tolerating absence."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0
