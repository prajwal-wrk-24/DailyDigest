"""Shared building blocks for the domain contracts."""

from datetime import UTC, datetime
from typing import Annotated, Any, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from daily_digest.models.enums import RelevanceLevel


def _require_utc(value: datetime) -> datetime:
    """Reject naive datetimes and normalise everything else to UTC.

    Mixing naive and aware datetimes raises at comparison time, which in a
    date-range ledger query would surface as an unrelated-looking crash long
    after the bad value was stored. Failing at construction is cheaper.
    """
    if value.tzinfo is None:
        raise ValueError("datetime must be timezone-aware; a naive value is ambiguous")
    return value.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_require_utc)]
"""A timezone-aware datetime, normalised to UTC on construction."""

EVENT_TYPE_PATTERN: Final = r"^[A-Z][A-Z0-9_]*$"

EventTypeId = Annotated[str, StringConstraints(pattern=EVENT_TYPE_PATTERN)]
"""Identifier of a business event type.

Shape only. Membership is validated against ``config/event_types.yaml`` at the
boundary that has the registry, because the taxonomy is expected to change and
must not require a code change to extend.
"""


class DomainModel(BaseModel):
    """Base for every domain contract.

    ``extra="forbid"`` so an unexpected key from a model provider or a corrupt
    ledger line fails loudly instead of being dropped. ``frozen=True`` so
    persisted records cannot be edited in place, bypassing the ledger
    operations that maintain history.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)


class DPWorldRelevance(DomainModel):
    """Why a development matters to DP World GCC."""

    level: RelevanceLevel
    rationale: str = Field(min_length=1)


def omit_when_absent(data: dict[str, Any], model: object, name: str) -> dict[str, Any]:
    """Drop an optional field from a serialised record when it is unset.

    Used for the release fields only Macroeconomic & Trade Releases records
    carry (Milestone 5.7, ADR-0024): omitting them when absent keeps every
    other domain's ledger lines and run artefacts byte-identical to what they
    were before the fields existed.
    """
    if getattr(model, name) is None:
        data.pop(name, None)
    return data
