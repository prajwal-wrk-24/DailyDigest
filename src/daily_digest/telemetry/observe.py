"""Reading one request and its response into an :class:`Observation` (ADR-0032).

One function per provider, each pure over an ``httpx`` request and what came back. They
read only what is already there: the request JSON the provider built, the status, a few
headers, and the response body when it was fully read. They never raise on a strange body
- unknown stays ``None`` - and never invent a number: no usage is read from an error, and a
missing field is NULL, not zero.

**OpenAI** (Responses API): ``usage.input_tokens``, ``usage.output_tokens``,
``usage.input_tokens_details.{cached_tokens, cache_write_tokens}`` and
``usage.output_tokens_details.reasoning_tokens``. Cached and cache-write tokens are parts of
the input count and reasoning tokens a part of the output count. The response's own
``service_tier`` and ``model`` are recorded as reported; the request's ``model`` and
``reasoning.effort`` are what was asked for.

**Brave** (Search): request-priced, so every token field is NULL and ``request_units`` is
what was billed. Brave documents that only successful requests are billed, so a received
error response is a known zero; a timeout or a transport failure leaves it unknown.
"""

import json
from typing import Any, Final

import httpx

from daily_digest.telemetry.records import Observation

OPENAI_PROVIDER: Final = "openai"
OPENAI_OPERATION: Final = "responses"
BRAVE_PROVIDER: Final = "brave"
BRAVE_OPERATION: Final = "web_search"

TIMEOUT: Final = "timeout"
TRANSPORT_ERROR: Final = "transport_error"
HTTP_ERROR: Final = "http_error"
RESPONSE_FAILED: Final = "response_failed"
RESPONSE_INCOMPLETE: Final = "response_incomplete"
UNREADABLE_RESPONSE: Final = "unreadable_response"
"""The ``error_type`` values this module writes: short, stable categories. The provider's
own code, or the exception class of a transport failure, goes in ``error_code``."""


def _json_object(raw: bytes | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _request_body(request: httpx.Request) -> dict[str, Any] | None:
    try:
        return _json_object(request.content)
    except httpx.RequestNotRead:
        return None


def _response_body(response: httpx.Response) -> dict[str, Any] | None:
    try:
        return _json_object(response.content)
    except httpx.ResponseNotRead:
        return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    """A token count the provider reported: a non-negative integer, else unknown."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _object(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _failure(exc: Exception) -> tuple[str, str]:
    kind = TIMEOUT if isinstance(exc, httpx.TimeoutException) else TRANSPORT_ERROR
    return kind, type(exc).__name__


def openai_observation(
    request: httpx.Request, response: httpx.Response | None, error: Exception | None
) -> Observation:
    """One Responses API request. ``response`` is ``None`` when ``error`` was raised."""
    asked = _request_body(request) or {}
    common: dict[str, Any] = {
        "provider": OPENAI_PROVIDER,
        "operation": OPENAI_OPERATION,
        "model": _text(asked.get("model")),
        "reasoning_effort": _text(_object(asked.get("reasoning")).get("effort")),
    }
    if response is None:
        assert error is not None
        kind, code = _failure(error)
        return Observation(**common, success=False, error_type=kind, error_code=code)

    body = _response_body(response)
    common |= {
        "http_status": response.status_code,
        "provider_request_id": _text(response.headers.get("x-request-id")),
    }
    if body is None:
        unreadable = HTTP_ERROR if response.status_code >= 400 else UNREADABLE_RESPONSE
        return Observation(**common, success=False, error_type=unreadable)

    usage = _object(body.get("usage"))
    input_details = _object(usage.get("input_tokens_details"))
    output_details = _object(usage.get("output_tokens_details"))
    tokens: dict[str, Any] = {
        "input_tokens": _count(usage.get("input_tokens")),
        "cached_input_tokens": _count(input_details.get("cached_tokens")),
        "cache_write_tokens": _count(input_details.get("cache_write_tokens")),
        "output_tokens": _count(usage.get("output_tokens")),
        "reasoning_tokens": _count(output_details.get("reasoning_tokens")),
    }
    tokens = _consistent(tokens)
    common |= {
        "served_model": _text(body.get("model")),
        "service_tier": _text(body.get("service_tier")),
        "raw_usage": usage or None,
        **tokens,
    }

    if response.status_code >= 400:
        failure = _object(body.get("error"))
        provider_code = _text(failure.get("code")) or _text(failure.get("type"))
        return Observation(**common, success=False, error_type=HTTP_ERROR, error_code=provider_code)
    if not response.is_success:
        return Observation(**common, success=False, error_type=HTTP_ERROR)
    status = body.get("status")
    if status == "failed":
        failed_code = _text(_object(body.get("error")).get("code"))
        return Observation(
            **common, success=False, error_type=RESPONSE_FAILED, error_code=failed_code
        )
    if status == "incomplete":
        reason = _text(_object(body.get("incomplete_details")).get("reason"))
        return Observation(
            **common, success=False, error_type=RESPONSE_INCOMPLETE, error_code=reason
        )
    return Observation(**common, success=True)


def _consistent(tokens: dict[str, Any]) -> dict[str, Any]:
    """Drop a breakdown that contradicts its total. The raw usage object keeps what was
    sent; a column must never assert more cache or reasoning tokens than there are tokens."""
    total_in, total_out = tokens["input_tokens"], tokens["output_tokens"]
    held = (tokens["cached_input_tokens"] or 0) + (tokens["cache_write_tokens"] or 0)
    if total_in is not None and held > total_in:
        tokens = {**tokens, "cached_input_tokens": None, "cache_write_tokens": None}
    reasoning = tokens["reasoning_tokens"]
    if total_out is not None and reasoning is not None and reasoning > total_out:
        tokens = {**tokens, "reasoning_tokens": None}
    return tokens


def brave_observation(
    request: httpx.Request, response: httpx.Response | None, error: Exception | None
) -> Observation:
    """One Brave Search request: request-priced, no tokens."""
    common: dict[str, Any] = {"provider": BRAVE_PROVIDER, "operation": BRAVE_OPERATION}
    if response is None:
        assert error is not None
        kind, code = _failure(error)
        return Observation(**common, success=False, error_type=kind, error_code=code)

    common["http_status"] = response.status_code
    if response.is_success:
        return Observation(**common, success=True, request_units=1)
    if response.status_code >= 400:
        body = _response_body(response)
        brave_code = _text(_object(_object(body).get("error")).get("code"))
        # An error response is not billed (Brave's rate-limiting guide): a known zero.
        return Observation(
            **common, success=False, error_type=HTTP_ERROR, error_code=brave_code, request_units=0
        )
    return Observation(**common, success=False, error_type=HTTP_ERROR)
