"""Fail-fast provider wrappers for a shadow run (Milestone 9A).

The pipeline stages record a provider failure per item and carry on
(collection per query, extraction per page, evidence per search, verification
per candidate). That is right for an item-level failure - one page whose
structured output would not validate - and wrong for a failure of the account
or the service: an exhausted credit balance or a revoked key fails every
remaining call identically, and a run that "succeeds" with every call
recorded as an error would publish a valid-looking empty digest.

These wrappers sit between the orchestrator and each real provider. An
item-level :class:`ProviderResponseError` passes through unchanged, so the
stage records it exactly as before. Any other :class:`ProviderError` -
exhausted quota, authentication, missing configuration, or a rate limit or
transient failure that outlasted the provider's own bounded retries - raises
:class:`RunAbortedError`, which is deliberately *not* a ``ProviderError``, so
no stage's per-item handler swallows it. The run stops at the first such
failure and is recorded as ``FAILED_PROVIDER``.

Stage contracts are unchanged: nothing here is imported outside the shadow
orchestration, and the retry policy stays the provider's own.

Each wrapper also opens one **logical-call scope** per ``generate()`` or ``search()`` for
provider-call telemetry (ADR-0032): every actual request the provider makes inside it
shares one ``logical_call_id`` and is labelled with ``call_stage``. The label is always
passed explicitly: ``stage`` is the abort label and only happens to match for some stages
(the two evidence and collection searches share one, for instance). The scope records
nothing by itself and changes no result.
"""

from typing import Any

from pydantic import BaseModel

from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.providers.errors import ProviderError, ProviderResponseError
from daily_digest.providers.model import ModelProvider, ModelRequest, ModelResponse
from daily_digest.telemetry.context import Stage, call_scope


class RunAbortedError(Exception):
    """A provider failure no further call in this run can succeed past."""

    def __init__(self, stage: str, error: ProviderError) -> None:
        super().__init__(f"{stage}: {type(error).__name__}: {error}")
        self.stage = stage
        self.error = error

    @property
    def classification(self) -> str:
        return self.error.classification

    @property
    def attempts(self) -> int | None:
        return self.error.attempts


def _item_level(error: ProviderError) -> bool:
    return isinstance(error, ProviderResponseError)


class FailFastSearchProvider(SearchProvider):
    """A search provider that aborts the run on a non-item failure."""

    def __init__(self, inner: SearchProvider, *, stage: str, call_stage: Stage) -> None:
        self._inner = inner
        self._stage = stage
        self._call_stage = call_stage
        self.name = inner.name

    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        try:
            with call_scope(self._call_stage):
                return self._inner.search(request, query_id=query_id)
        except ProviderError as exc:
            if _item_level(exc):
                raise
            raise RunAbortedError(self._stage, exc) from exc


class FailFastModelProvider(ModelProvider):
    """A model provider that aborts the run on a non-item failure."""

    def __init__(self, inner: ModelProvider, *, stage: str, call_stage: Stage) -> None:
        self._inner = inner
        self._stage = stage
        self._call_stage = call_stage
        self.name = inner.name

    def generate[T: BaseModel](
        self,
        request: ModelRequest,
        *,
        response_model: type[T],
        call_id: str,
        json_schema: dict[str, Any] | None = None,
    ) -> ModelResponse[T]:
        try:
            with call_scope(self._call_stage):
                return self._inner.generate(
                    request,
                    response_model=response_model,
                    call_id=call_id,
                    json_schema=json_schema,
                )
        except ProviderError as exc:
            if _item_level(exc):
                raise
            raise RunAbortedError(self._stage, exc) from exc
