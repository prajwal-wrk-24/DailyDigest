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
from daily_digest.models.search import ResultOrigin, SearchResult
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

    SAME_RELEASE = "SAME_RELEASE"
    """The same configured indicator and reference period (Milestone 5.7,
    ADR-0024) - the one story an indicator release can belong to."""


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

    @property
    def release_story_ids(self) -> tuple[str, ...] | None:
        """For a release candidate, the shortlisted stories of its own
        indicator and reference period - the only ones it may match. ``None``
        for any other candidate, whose matching has no such rule."""
        if self.candidate.release is None:
            return None
        return tuple(
            match.event_id for match in self.shortlist if MatchReason.SAME_RELEASE in match.reasons
        )


class GroupMember(DomainModel):
    """One extracted candidate inside a within-run group (Milestone 5.4.1)."""

    candidate_id: CandidateId
    headline: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    origins: tuple[ResultOrigin, ...] = ()
    """Every (query, URL) that surfaced this candidate, repeats included."""

    grouped_because: tuple[str, ...] = ()
    """The deterministic signals that tied this member to every other member
    of its group. Empty for the member that opened the group."""


class CandidateGroup(DomainModel):
    """Candidates from one run judged to describe the same development.

    Transient, like everything upstream of verification: written to run
    artefacts, never to the Story Ledger (ADR-0019). A group of one is the
    normal case, and its representative is the candidate exactly as extracted.
    """

    group_id: str = Field(pattern=r"^grp_")
    """Derived by Python from the representative's candidate id - never a model."""

    representative: CandidateEvent
    """The candidate verified on the group's behalf. For a group of several,
    its ``sources`` also carry a bounded set of the other members' sources, so
    the verifier sees the corroboration; every other field is the
    representative's own extraction, unchanged."""

    members: tuple[GroupMember, ...] = Field(min_length=1)
    """Representative first, then the rest in extraction order."""

    @property
    def member_candidate_ids(self) -> tuple[str, ...]:
        return tuple(member.candidate_id for member in self.members)

    @property
    def urls(self) -> tuple[str, ...]:
        """Every distinct URL any member was found at, in first-seen order."""
        return tuple(dict.fromkeys(o.url for m in self.members for o in m.origins))

    @property
    def query_ids(self) -> tuple[str, ...]:
        """Every query that surfaced any member, in first-seen order."""
        return tuple(dict.fromkeys(o.query_id for m in self.members for o in m.origins))


class EventTypeDisagreement(DomainModel):
    """Two candidates that met every grouping condition except the event type.

    Kept apart - there is no event-type compatibility matrix - and recorded, so
    a taxonomy ambiguity that splits one development shows up in the run
    artefacts instead of only as an extra verification."""

    candidate_ids: tuple[CandidateId, CandidateId]
    event_types: tuple[str, str]


class ConsolidationResult(DomainModel):
    """What within-run consolidation produced for one run."""

    groups: tuple[CandidateGroup, ...] = ()
    event_type_disagreements: tuple[EventTypeDisagreement, ...] = ()
    issues: tuple[str, ...] = ()
    """Comparisons that could not be made. Each left its candidates in
    separate groups - consolidation fails towards more verification, never
    towards dropping a candidate."""

    @property
    def candidate_count(self) -> int:
        return sum(len(group.members) for group in self.groups)


class CreateCollision(DomainModel):
    """Two pending CREATE plans that may record one development twice.

    Found by the mutation preflight (``verification.preflight``) before any
    write. It is a reason to refuse automatic persistence and ask a person,
    never a merge: nothing about either plan is changed (ADR-0019)."""

    candidate_ids: tuple[CandidateId, CandidateId]
    group_ids: tuple[str, str]
    headlines: tuple[str, str]
    event_types: tuple[str, str]
    event_dates: tuple[date | None, date | None]
    """The verifier's confirmed date where it gave one, else the extractor's."""
    entities: tuple[tuple[str, ...], tuple[str, ...]]
    corridors: tuple[tuple[str, ...], tuple[str, ...]]
    reasons: tuple[str, ...] = Field(min_length=1)
    """The deterministic signals that made the pair a possible duplicate."""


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
