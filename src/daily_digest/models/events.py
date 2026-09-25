"""Contracts for evidence moving through the pipeline.

``Source`` -> ``CandidateEvent`` -> ``VerifiedEvent`` is the first half of the
audit trail in brief section 4.5. Each stage preserves the one before it
verbatim, so a published story can be traced back to what was retrieved.
"""

from datetime import date
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from pydantic import (
    Field,
    HttpUrl,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from daily_digest.models.common import (
    DomainModel,
    DPWorldRelevance,
    EventTypeId,
    UtcDatetime,
    omit_when_absent,
)
from daily_digest.models.enums import (
    BusinessLine,
    CollectionMethod,
    IntelligenceDomain,
    SourceTier,
    SourceType,
    VerificationDecision,
)
from daily_digest.models.identifiers import CandidateId, StoryEventId
from daily_digest.models.release import IndicatorRelease


class Source(DomainModel):
    """A retrieved document that evidences a candidate or story."""

    url: HttpUrl
    title: str = Field(min_length=1)
    publisher: str = Field(min_length=1)
    publication_date: date | None = None
    """When the document was published. Absent where a source does not expose it."""

    tier: SourceTier
    source_type: SourceType
    retrieved_at: UtcDatetime
    """When *we* fetched it. Never conflate with ``publication_date``."""

    @property
    def dedupe_key(self) -> str:
        """Normalised URL used to recognise a source already on record.

        Drops the fragment and any trailing slash; keeps the query string,
        which is frequently load-bearing for article URLs. Pydantic has already
        lowercased the scheme and host.
        """
        parts = urlsplit(str(self.url))
        return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), parts.query, ""))


class CandidateEvent(DomainModel):
    """A possible development, extracted from retrieved sources.

    Nothing here is verified yet: ``possible_event_date`` is the extractor's
    reading, and the event type may not be in the configured taxonomy. Both are
    the verifier's problem (Milestone 4).
    """

    candidate_id: CandidateId
    headline: str = Field(min_length=1)
    summary: str = Field(min_length=1)

    publication_date: date | None = None
    """When the coverage was published.

    Absent where the source it came from does not expose one - Brave's own
    dates are "frequently absent" (see ``Source.publication_date``). Requiring
    this would force extraction to either invent a date or silently drop
    every result the search provider didn't timestamp, purely to satisfy the
    schema. Neither is acceptable (brief section 6; this milestone's own rule
    against inventing facts).
    """

    possible_event_date: date | None = None
    """When the underlying development is believed to have occurred.

    Held separately from ``publication_date`` throughout - telling the two
    apart is what lets recycled coverage of an old event be rejected
    (brief section 6).
    """

    entities: tuple[str, ...] = ()
    countries: tuple[str, ...] = ()
    business_lines: tuple[BusinessLine, ...] = ()
    intelligence_domain: IntelligenceDomain
    event_type: EventTypeId
    corridors: tuple[str, ...] = ()

    sources: tuple[Source, ...] = Field(min_length=1)
    """At least one - a candidate with no source cannot be verified."""

    reason_for_candidate: str = Field(min_length=1)
    collection_method: CollectionMethod

    release: IndicatorRelease | None = None
    """The indicator release this candidate reports - Macroeconomic & Trade
    Releases only (Milestone 5.7, ADR-0024). Assembled by the extractor from
    configured ids; absent for every other domain, and then omitted from the
    serialised record, so no other domain's output changes."""

    @model_serializer(mode="wrap")
    def _omit_absent_release(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return omit_when_absent(handler(self), self, "release")


class VerifiedEvent(DomainModel):
    """A verifier's decision about one candidate.

    Composes the candidate rather than subclassing it, so what the extractor
    proposed stays distinguishable from what the verifier concluded.

    A ``VerifiedEvent`` does not itself imply a ledger write: persistence is
    decided separately and deterministically by
    :mod:`daily_digest.verification.mutations`, never by the model.

    Only the *structural* invariant below is enforced here. The policy rules
    relating a decision to ``report_eligible``/``should_track`` live in
    :func:`daily_digest.verification.validation.semantic_conflicts`, so that a
    contradictory judgement is a scoreable, repairable outcome rather than an
    object that cannot be constructed - see ADR-0013.
    """

    candidate: CandidateEvent
    decision: VerificationDecision

    canonical_event_id: StoryEventId | None = None
    """The story this evidence belongs to, where one was matched."""

    confirmed_event_date: date | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    material_change: bool = False

    previous_state: str | None = None
    """What was known about the underlying development before this evidence."""

    new_state: str | None = None
    """What is known after it - and, for an UPDATE, the material change itself."""

    report_eligible: bool = False
    """Whether this is current and material enough to be eligible for today's
    report. Eligibility only; final selection is a later milestone's job."""

    should_track: bool = False
    """Whether maintaining persistent canonical history is likely to pay off,
    because the development has ongoing relevance or plausible future
    milestones. Deliberately independent of ``report_eligible``: a one-off
    operating event can be worth reporting and not worth tracking, and a
    credible unconfirmed proposal the reverse."""

    reporting_rationale: str = ""
    tracking_rationale: str = ""

    evidence_conflicts: tuple[str, ...] = ()
    """Material disagreements between sources, recorded rather than resolved."""

    verification_notes: str = ""
    verified_sources: tuple[Source, ...] = ()
    dpworld_relevance: DPWorldRelevance | None = None
    verified_at: UtcDatetime

    @model_validator(mode="after")
    def _canonical_id_matches_decision(self) -> "VerifiedEvent":
        needs_match = {VerificationDecision.UPDATE, VerificationDecision.DUPLICATE}
        if self.decision in needs_match and self.canonical_event_id is None:
            raise ValueError(f"decision {self.decision} requires a canonical_event_id")
        if self.decision is VerificationDecision.NEW and self.canonical_event_id is not None:
            raise ValueError("decision NEW must not carry a canonical_event_id")
        return self
