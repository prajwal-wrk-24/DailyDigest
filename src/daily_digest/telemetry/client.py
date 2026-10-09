"""An ``httpx`` client that records every actual request it sends (ADR-0032).

**The boundary.** ``OpenAIProvider`` and ``BraveSearchProvider`` already accept an injected
``httpx.Client`` and call ``client.post`` / ``client.get`` once per attempt, inside their own
retry loops. :class:`TelemetryClient` is that client: it overrides ``send``, the one method
every request passes through, so each retry is observed exactly where it happens and the
providers' retry and backoff code is untouched.

``send`` is not a wrapper around a stream: ``httpx`` has already read a non-streamed body
when it returns, so reading ``response.content`` here consumes nothing, and the same
``Response`` object goes back to the provider unchanged. A streamed response is handed back
untouched and its body is simply not read.

**Timeouts.** An injected client replaces the provider's own (``httpx.Client(timeout=...)``),
so the caller passes the same ``timeout`` the provider would have used. Nothing here sets
or changes one.

**Fail-open.** Recording happens after the response exists, inside a guard that swallows
everything: whatever goes wrong in telemetry, the provider sees exactly the response, or
exactly the exception, it would have seen without it.
"""

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Final

import httpx

from daily_digest.config.schema import PricingConfig
from daily_digest.logging_setup import get_logger
from daily_digest.models.identifiers import new_logical_call_id
from daily_digest.telemetry.context import (
    UNSCOPED,
    current_call,
    current_command,
    current_domain,
)
from daily_digest.telemetry.pricing import estimate
from daily_digest.telemetry.records import Observation, ProviderCallRecord
from daily_digest.telemetry.sink import TelemetrySink

logger = get_logger(__name__)

Observer = Callable[[httpx.Request, httpx.Response | None, Exception | None], Observation]
"""Reads one request and what came back (or what was raised) into an ``Observation``."""

_MILLISECONDS: Final = 1000


class TelemetryClient(httpx.Client):
    """An ``httpx.Client`` that reports each request to a sink. See the module docstring."""

    def __init__(
        self,
        *,
        sink: TelemetrySink,
        observe: Observer,
        pricing: PricingConfig,
        **client_options: Any,
    ) -> None:
        super().__init__(**client_options)
        self._sink = sink
        self._observe = observe
        self._pricing = pricing
        self._warned = False
        self._warned_unscoped = False

    def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        if current_command() is None:  # no run to attribute it to
            return super().send(request, **kwargs)
        started_at = datetime.now(UTC)
        started = time.monotonic()
        try:
            response = super().send(request, **kwargs)
        except Exception as exc:
            self._record(request, None, exc, started_at, started)
            raise
        self._record(request, response, None, started_at, started)
        return response

    def _record(
        self,
        request: httpx.Request,
        response: httpx.Response | None,
        error: Exception | None,
        started_at: datetime,
        started: float,
    ) -> None:
        latency_ms = round((time.monotonic() - started) * _MILLISECONDS)
        try:
            observation = self._observe(request, response, error)
            record = build_record(
                observation, self._pricing, started_at=started_at, latency_ms=latency_ms
            )
            if record.stage == UNSCOPED and not self._warned_unscoped:
                # Recorded, not lost, but a complete run labels every request: this is a seam
                # (a provider call made outside a logical-call scope) that should be fixed.
                self._warned_unscoped = True
                logger.warning(
                    "provider-call telemetry recorded a request outside any stage scope",
                    extra={"provider": record.provider, "operation": record.operation},
                )
            self._sink.record(record)
        except Exception as exc:  # telemetry never reaches the provider
            if not self._warned:
                self._warned = True
                logger.warning(
                    "provider-call telemetry could not record a request",
                    extra={"error": type(exc).__name__},
                )


def build_record(
    observation: Observation,
    pricing: PricingConfig,
    *,
    started_at: datetime,
    latency_ms: int,
) -> ProviderCallRecord:
    """The ``provider_calls`` row for one observed request, from the scoped context.

    Must be called inside a command scope. A request outside any logical-call scope is
    recorded as its own logical call under the stage ``unscoped``, rather than lost.
    """
    command = current_command()
    assert command is not None
    scope = current_call()
    if scope is None:
        stage, logical_call_id, retry_number = UNSCOPED, new_logical_call_id(), 0
    else:
        stage, logical_call_id, retry_number = (
            scope.stage,
            scope.logical_call_id,
            scope.next_request(),
        )
    priced = estimate(pricing, observation, at=started_at)
    return ProviderCallRecord(
        **observation.model_dump(),
        logical_call_id=logical_call_id,
        retry_number=retry_number,
        invocation_id=command.invocation_id,
        run_id=command.run_id,
        run_kind=command.run_kind,
        attempt_number=command.attempt_number,
        domain=current_domain(),
        stage=stage,
        started_at=started_at,
        latency_ms=latency_ms,
        estimated_cost_usd=priced.cost if priced else None,
        pricing_version=priced.version if priced else None,
        pricing_basis=priced.basis if priced else None,
    )
