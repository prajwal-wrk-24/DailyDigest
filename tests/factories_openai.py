"""Builders for OpenAI Responses-shaped payloads and a mocked provider."""

import json
from typing import Any

import httpx
from pydantic import SecretStr

from daily_digest.providers.openai import OpenAIProvider

API_KEY = "test-openai-key-not-a-real-credential"
API_SECRET = SecretStr(API_KEY)
DEFAULT_MODEL = "gpt-6-luna"


def openai_output_text(obj: dict[str, Any]) -> dict[str, Any]:
    """A ``message`` output item carrying structured-output JSON text."""
    return {
        "type": "message",
        "content": [{"type": "output_text", "text": json.dumps(obj)}],
    }


def openai_refusal(text: str = "cannot help with that") -> dict[str, Any]:
    """A ``message`` output item where the model refused."""
    return {"type": "message", "content": [{"type": "refusal", "refusal": text}]}


def openai_usage(
    *, input_tokens: int = 100, output_tokens: int = 20, cached_tokens: int = 0
) -> dict[str, Any]:
    """A Responses API ``usage`` block."""
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "input_tokens_details": {"cached_tokens": cached_tokens},
        "output_tokens_details": {"reasoning_tokens": 0},
    }


def openai_response(
    *,
    output: list[dict[str, Any]] | None = None,
    status: str = "completed",
    usage: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    incomplete_details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A full Responses API response body."""
    body: dict[str, Any] = {
        "id": "resp_test",
        "model": DEFAULT_MODEL,
        "status": status,
        "output": output if output is not None else [],
        "usage": usage if usage is not None else openai_usage(),
    }
    if error is not None:
        body["error"] = error
    if incomplete_details is not None:
        body["incomplete_details"] = incomplete_details
    return body


def mock_model_provider(
    *responses: httpx.Response,
    model: str = DEFAULT_MODEL,
    max_attempts: int = 3,
) -> tuple[OpenAIProvider, list[httpx.Request]]:
    """An OpenAI provider wired to a scripted transport.

    Same pattern as ``factories_search.mock_provider``: responses are returned
    in order, the last one repeats if more requests arrive, and every captured
    request is available for assertions - no test ever reaches the network.
    """
    requests: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAIProvider(
        API_SECRET,
        model=model,
        client=client,
        max_attempts=max_attempts,
        sleep=lambda _seconds: None,
    )
    return provider, requests
