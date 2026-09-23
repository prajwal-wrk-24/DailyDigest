"""Contracts for what candidate extraction produced.

Mirrors :mod:`daily_digest.models.search`'s ``CollectionResult`` pattern: a
per-run bundle of decisions, errors and usage, none of it implying anything
about the Story Ledger. Extraction answers only "does this contain a
candidate, and what", never NEW/UPDATE, deduplication or materiality - see
ADR-0011.
"""

from pydantic import Field

from daily_digest.models.common import DomainModel
from daily_digest.models.events import CandidateEvent
from daily_digest.models.operations import ProviderUsage


class ExtractionDecision(DomainModel):
    """What extraction concluded about one retrieved search result."""

    query_id: str = Field(min_length=1)
    """The search result's originating query, for traceability."""

    is_candidate: bool

    candidate: CandidateEvent | None = None
    """Present exactly when ``is_candidate`` is true.

    A valid "no candidate" decision leaves this ``None`` - it is not an error,
    and it is not distinguished from "extraction never ran" by this field
    alone; a decision existing at all means extraction ran and decided.
    """

    used_fallback_event_type: bool = False
    """Whether the model's event type had to be substituted with the
    taxonomy's configured fallback because it was not a configured value."""


class ExtractionError(DomainModel):
    """A search result that could not be processed."""

    query_id: str = Field(min_length=1)
    error_type: str = Field(min_length=1)
    message: str = Field(min_length=1)


class ExtractionRunResult(DomainModel):
    """Everything one extraction run produced.

    Nothing here is persisted beyond the gitignored run directory - the same
    transience rule as collection's ``CollectionResult`` (ADR-0008), extended
    to this stage.
    """

    run_id: str = Field(min_length=1)
    decisions: tuple[ExtractionDecision, ...] = ()
    errors: tuple[ExtractionError, ...] = ()
    usage: ProviderUsage

    @property
    def candidates(self) -> tuple[CandidateEvent, ...]:
        """Every emitted candidate, in decision order."""
        return tuple(d.candidate for d in self.decisions if d.candidate is not None)

    @property
    def no_candidate_count(self) -> int:
        """How many results were validly decided not to be candidates."""
        return sum(1 for d in self.decisions if not d.is_candidate)
