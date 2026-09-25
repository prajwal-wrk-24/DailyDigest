"""Records of how the system ran, rather than what it found.

These exist so that coverage and cost are auditable (brief sections 8 and 15).
They are defined here because Milestone 1 owns the data contracts; the code
that populates them arrives with the milestone that performs the work.
"""

from datetime import date

from pydantic import Field, HttpUrl

from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.enums import DigestType, RunStatus, SourceCheckStatus
from daily_digest.models.events import Source
from daily_digest.models.identifiers import DigestId, ResearchRunId, StoryEventId


class ResearchRun(DomainModel):
    """One execution of the collection and verification pipeline."""

    run_id: ResearchRunId
    started_at: UtcDatetime
    completed_at: UtcDatetime | None = None
    status: RunStatus
    notes: str = ""


class SourceCoverage(DomainModel):
    """Proof that one source was, or was not, successfully checked in a run.

    Mandatory coverage has to be auditable, and a failed check must never
    silently count as success - hence an explicit status per source per run
    rather than inferring coverage from whatever happened to be found.
    """

    run_id: ResearchRunId
    source_name: str = Field(min_length=1)
    source_url: HttpUrl | None = None
    status: SourceCheckStatus
    checked_at: UtcDatetime
    items_found: int = Field(default=0, ge=0)

    failure_reason: str | None = None
    """Diagnostic detail for a non-successful check.

    Carries the specifics - "Brave API returned 429 after 2 retries" - so the
    status vocabulary stays small instead of growing a member per failure mode.
    """


class MarketObservation(DomainModel):
    """One reading of a recurring numeric indicator (the brief's original M8).

    Stored so models interpret a known series instead of re-searching
    historical numbers on every run. Structured market data is deferred to the
    V2 / Later Backlog (ADR-0023): nothing populates this in V1, where macro
    and trade figures are tracked as release stories instead (ADR-0024).
    """

    indicator: str = Field(min_length=1)
    observation_date: date
    current_value: float
    previous_value: float | None = None
    movement: float | None = None
    unit: str | None = None
    source: Source
    retrieved_at: UtcDatetime


class DigestRecord(DomainModel):
    """A generated digest and the stories it carried."""

    digest_id: DigestId
    digest_type: DigestType
    digest_date: date
    generated_at: UtcDatetime
    story_ids: tuple[StoryEventId, ...] = ()


class ProviderUsage(DomainModel):
    """Cost and volume of one provider call (brief section 15).

    ``provider`` and ``stage`` are plain strings rather than enums: the set of
    providers and workflow stages is configuration (``config/models.yaml``), so
    binding them to a Python enum here would defeat provider neutrality.
    """

    run_id: ResearchRunId
    provider: str = Field(min_length=1)

    model: str | None = None
    """The model used, where one applies.

    ``None`` for a search provider, which has no model. Recording a
    placeholder here would pollute later cost reporting.
    """

    stage: str = Field(min_length=1)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)

    cached_tokens: int = Field(default=0, ge=0)
    """Input tokens served from the provider's cache, where it reports them."""

    reasoning_tokens: int = Field(default=0, ge=0)
    """Output tokens the provider spent on reasoning, where it reports them.

    Already counted inside ``output_tokens`` - broken out because a
    high-effort reasoning stage can spend most of its output budget here, and
    a cost report that cannot see that is misleading rather than merely
    incomplete.
    """

    reasoning_effort: str | None = None
    """The effort level requested, for stages configured with one.

    A plain string rather than an enum for the same reason ``provider`` and
    ``stage`` are: the vocabulary belongs to the provider, not to this
    codebase.
    """

    search_requests: int = Field(default=0, ge=0)

    model_calls: int = Field(default=0, ge=0)
    """How many model completions were requested.

    Kept separate from ``search_requests`` rather than overloading it: that
    field is named for, and populated by, the collection stage. A stage that
    calls a model counts calls here instead.
    """

    retry_count: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    duration_seconds: float = Field(default=0.0, ge=0.0)
