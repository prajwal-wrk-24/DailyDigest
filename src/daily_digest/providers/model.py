"""The model provider interface.

Mirrors :mod:`daily_digest.providers.base` deliberately: a request, a
normalised response, and a name. Reuses the *same*
:mod:`daily_digest.providers.errors` hierarchy rather than a parallel one -
authentication, rate-limiting, transient and malformed-response failures mean
exactly the same thing for a model call as for a search call, and a second
hierarchy would be pure duplication.

No registry, no plugin discovery, no routing between providers. Nothing has a
second model provider yet.
"""

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from daily_digest.models.common import DomainModel


class ModelRequest(DomainModel):
    """One structured-completion request.

    Only what varies per call lives here. The model identifier, credentials
    and retry budget are constructor arguments on the provider, because they
    are fixed for a given provider instance (brief section 4.1: model
    assignment is configuration, not a per-call choice).
    """

    instructions: str = Field(min_length=1)
    """The stable, version-controlled system/developer prompt for this stage."""

    input: str = Field(min_length=1)
    """This call's data: the material to reason about, plus any small,
    call-specific context. Never the Story Ledger, never the full
    configuration universe."""


class ModelResponse[T: BaseModel](BaseModel):
    """A provider's structured answer, already validated against ``T``.

    Not a :class:`DomainModel` subclass: it is generic, so its two settings -
    reject unknown keys, disallow mutation - are restated directly here
    instead of inherited, exactly as :func:`daily_digest.config.loader._validate`
    uses the same ``[T: BaseModel]`` generic-parameter style elsewhere in the
    codebase.

    ``parsed`` is always present on a successful call - a valid "no candidate"
    (or equivalent) decision is an ordinary instance of ``T``, never an
    exception. Only a genuine provider failure raises.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    parsed: T

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)

    reasoning_tokens: int = Field(default=0, ge=0)
    """Reasoning tokens, where the provider reports them. Already included in
    ``output_tokens``; broken out so a high-effort stage's real cost shape is
    visible rather than hidden inside the total."""

    elapsed_seconds: float = Field(ge=0.0)
    service_tier: str | None = None
    """The processing tier the provider reports it served the request on (``"default"``,
    ``"flex"``), or ``None`` where it reports none. Informational: cost attribution is
    telemetry's, from the same field of the same response."""
    retry_count: int = Field(default=0, ge=0)


class ModelProvider(ABC):
    """A source of schema-constrained structured completions.

    Implementations translate provider-specific failures into the
    :mod:`daily_digest.providers.errors` hierarchy, so callers never branch on
    a provider's own error or response shapes.
    """

    name: str

    @abstractmethod
    def generate[T: BaseModel](
        self,
        request: ModelRequest,
        *,
        response_model: type[T],
        call_id: str,
        json_schema: dict[str, Any] | None = None,
    ) -> ModelResponse[T]:
        """Ask the model to produce an instance of ``response_model``.

        Args:
            json_schema: send this schema instead of deriving one from
                ``response_model.model_json_schema()``. For callers whose
                allowed values depend on configuration rather than the static
                Python type - extraction's event-type taxonomy, for instance
                (see :func:`daily_digest.extraction.schema.schema_for_event_types`).
                The result is still validated against ``response_model``
                regardless of which schema was sent.

        Raises:
            ProviderError: any failure, classified by the error hierarchy.
        """
