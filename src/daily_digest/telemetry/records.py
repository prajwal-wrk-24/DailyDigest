"""What one observed request is, and the row it becomes (ADR-0032).

:class:`Observation` is what the request boundary can see by itself: provider facts, outcome
and usage. :class:`ProviderCallRecord` adds who asked (the scoped context), when, and the
estimated cost with its price snapshot - one append-only ``provider_calls`` row.

Null semantics are the point of these models: ``None`` is *unknown or not reported*; ``0``
is *the provider said zero*. Nothing here turns one into the other.
"""

from decimal import Decimal
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.identifiers import InvocationId, LogicalCallId

_IDENTIFIER = r"^[a-z][a-z0-9_]*$"


class Observation(DomainModel):
    """One actual request as the boundary saw it."""

    provider: str = Field(pattern=_IDENTIFIER)
    operation: str = Field(pattern=_IDENTIFIER)
    model: str | None = Field(default=None, min_length=1)
    served_model: str | None = Field(default=None, min_length=1)
    service_tier: str | None = Field(default=None, min_length=1)
    reasoning_effort: str | None = Field(default=None, min_length=1)

    success: bool
    """The provider answered with a completed response (HTTP 2xx, not reported as failed or
    incomplete). Not a judgement on whether the content was usable: a refusal or a schema
    mismatch is found later, costs the same, and is still a success here."""

    http_status: int | None = Field(default=None, ge=100, le=599)
    """``None`` when there was no response (a timeout or a transport error)."""

    error_type: str | None = Field(default=None, min_length=1)
    error_code: str | None = Field(default=None, min_length=1)
    provider_request_id: str | None = Field(default=None, min_length=1)

    input_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    cache_write_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    request_units: int | None = Field(default=None, ge=0)
    raw_usage: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        if self.success and self.http_status is None:
            raise ValueError("a success was answered, so it has an HTTP status")
        if not self.success and self.error_type is None:
            raise ValueError("a failure names its error_type")
        if self.error_code is not None and self.error_type is None:
            raise ValueError("an error_code needs an error_type")
        if self.input_tokens is not None and (
            (self.cached_input_tokens or 0) + (self.cache_write_tokens or 0) > self.input_tokens
        ):
            raise ValueError("cached and cache-write tokens are parts of the input tokens")
        if (
            self.output_tokens is not None
            and self.reasoning_tokens is not None
            and self.reasoning_tokens > self.output_tokens
        ):
            raise ValueError("reasoning tokens are part of the output tokens")
        return self


class ProviderCallRecord(Observation):
    """One ``provider_calls`` row."""

    logical_call_id: LogicalCallId
    retry_number: int = Field(ge=0)
    invocation_id: InvocationId
    run_id: str = Field(min_length=1)
    run_kind: Literal["daily", "weekly"]
    attempt_number: int = Field(ge=1)
    domain: str | None = Field(default=None, min_length=1)
    stage: str = Field(pattern=_IDENTIFIER)

    started_at: UtcDatetime
    latency_ms: int = Field(ge=0)

    estimated_cost_usd: Decimal | None = Field(default=None, ge=0)
    """An estimate at configured list prices, a ``Decimal`` to eight places: never a binary
    float. ``None`` is *unpriced*, never zero."""

    pricing_version: str | None = Field(default=None, min_length=1)
    pricing_basis: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _priced_together(self) -> Self:
        priced = (self.estimated_cost_usd, self.pricing_version, self.pricing_basis)
        if any(value is None for value in priced) and not all(value is None for value in priced):
            raise ValueError("cost, pricing version and pricing basis are all set or all unset")
        return self
