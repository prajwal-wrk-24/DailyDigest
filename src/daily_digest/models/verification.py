"""Contracts for what verification produced, and what it proposes to persist.

The stage's output is deliberately split in two. A :class:`VerifiedEvent`
(``models.events``) records *what the verifier concluded*; a
:class:`LedgerMutationPlan` records *what the application decided to do about
it*. The model never produces the second - it is derived deterministically
from the first, so a model cannot write to the Story Ledger even indirectly
(ADR-0013).
"""

from datetime import date
from enum import StrEnum

from pydantic import Field

from daily_digest.models.common import DomainModel
from daily_digest.models.enums import StoryStatus
from daily_digest.models.events import CandidateEvent, VerifiedEvent
from daily_digest.models.identifiers import CandidateId, StoryEventId
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.search import SearchResult
from daily_digest.models.story import StoryEvent


class MatchReason(StrEnum):
    """Why the shortlist thought a prior story was worth comparing against.

    Diagnostics, not a verdict. The shortlist decides what the verifier
    *looks at*; it never decides NEW, UPDATE or DUPLICATE (brief section 12).
    """

    SHARED_ENTITY = "SHARED_ENTITY"
    SAME_EVENT_TYPE = "SAME_EVENT_TYPE"
    SHARED_CORRIDOR = "SHARED_CORRIDOR"
    SHARED_GEOGRAPHY = "SHARED_GEOGRAPHY"
    DATE_PROXIMITY = "DATE_PROXIMITY"
    TITLE_OVERLAP = "TITLE_OVERLAP"


class HistoricalMatch(DomainModel):
    """One prior story worth comparing a candidate against."""

    story: StoryEvent
    reasons: tuple[MatchReason, ...] = Field(min_length=1)
    """Never empty - a story with no reason to be compared is not shortlisted."""

    @property
    def event_id(self) -> str:
        return self.story.event_id


class EvidencePacket(DomainModel):
    """Everything the verifier is allowed to reason over for one candidate.

    Assembled by Python. Its contents are the entire universe the model sees:
    never the whole Story Ledger, never prior digests, never the unrelated
    configuration (brief section 18).
    """

    candidate: CandidateEvent
    verification_results: tuple[SearchResult, ...] = ()
    """Targeted corroboration retrieved for this candidate specifically."""

    shortlist: tuple[HistoricalMatch, ...] = ()
    queries_issued: tuple[str, ...] = ()
    """The verification searches actually run, for the audit trail."""

    @property
    def shortlist_ids(self) -> tuple[str, ...]:
        """The only story ids the verifier may legitimately match against."""
        return tuple(match.event_id for match in self.shortlist)


class MutationAction(StrEnum):
    """What the application decided to do to the Story Ledger.

    Three actions, because three are what the decisions map onto. A fourth is
    added when a decision needs one, not in anticipation.
    """

    NONE = "NONE"
    CREATE = "CREATE"
    UPDATE = "UPDATE"


class LedgerMutationPlan(DomainModel):
    """A proposed ledger change, derived deterministically from a verdict.

    Building the plan and applying it are separate steps on purpose: a plan
    can be inspected, recorded as a run artefact, and asserted against in
    tests without any ledger existing at all. Evaluation and smoke runs
    produce plans and never apply them to canonical state.
    """

    candidate_id: CandidateId
    action: MutationAction

    target_event_id: StoryEventId | None = None
    """The story an UPDATE applies to. ``None`` for CREATE and NONE - a
    created story's id does not exist until the moment it is applied."""

    new_status: StoryStatus | None = None
    """The status a CREATE assigns. ``None`` for UPDATE and NONE: Milestone 4
    does not move stories between statuses."""

    reason: str = Field(min_length=1)
    """Why this action, in application terms - readable in ``ledger_mutations.jsonl``."""


class VerificationError(DomainModel):
    """A candidate that could not be verified."""

    candidate_id: CandidateId
    error_type: str = Field(min_length=1)
    message: str = Field(min_length=1)

    semantic_conflicts: tuple[str, ...] = ()
    """The rules a contradictory model answer broke, where that was the cause.

    Kept distinct from a provider or schema failure: a well-formed answer
    whose *judgement* contradicts itself is a different problem from a call
    that failed, and the evaluation reports the two separately so neither
    hides inside the other.
    """


class VerificationRunResult(DomainModel):
    """Everything one verification run produced."""

    run_id: str = Field(min_length=1)
    verified: tuple[VerifiedEvent, ...] = ()
    plans: tuple[LedgerMutationPlan, ...] = ()
    errors: tuple[VerificationError, ...] = ()
    usage: ProviderUsage

    @property
    def decisions_by_id(self) -> dict[str, VerifiedEvent]:
        """Verified events keyed by candidate id."""
        return {event.candidate.candidate_id: event for event in self.verified}

    @property
    def applied_actions(self) -> tuple[MutationAction, ...]:
        """The action of each plan, in order."""
        return tuple(plan.action for plan in self.plans)


class AppliedMutation(DomainModel):
    """The result of applying one plan to a ledger."""

    plan: LedgerMutationPlan
    event_id: StoryEventId | None = None
    """The story created or updated. ``None`` for a NONE plan."""

    created: bool = False
    event_date_filled: date | None = None
    """Set when an UPDATE supplied an occurrence date the story lacked."""
