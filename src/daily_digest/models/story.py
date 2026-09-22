"""The Story Ledger's record: a tracked development and its full history.

This - not the Markdown digests - is the system's memory (brief section 4.4).
A ``StoryEvent`` carries its own milestone, source and digest history, so the
current state and how it was reached live in one record.

History collections are tuples rather than lists. ``frozen=True`` alone would
still permit ``story.milestones.append(...)``, mutating history in memory
without persisting it; a tuple makes that impossible, so the only way to extend
history is through a ledger operation that also writes.
"""

from datetime import date

from pydantic import Field, model_validator

from daily_digest.models.common import DomainModel, DPWorldRelevance, EventTypeId, UtcDatetime
from daily_digest.models.enums import (
    BusinessLine,
    DigestType,
    IntelligenceDomain,
    StoryStatus,
    VerificationDecision,
)
from daily_digest.models.events import Source
from daily_digest.models.identifiers import DigestId, MilestoneId, StoryEventId


class StoryMilestone(DomainModel):
    """One material development in a story's history."""

    milestone_id: MilestoneId

    occurred_on: date
    """When the development happened."""

    recorded_at: UtcDatetime
    """When the system learned of it. Separate from ``occurred_on`` by design."""

    description: str = Field(min_length=1)

    decision: VerificationDecision
    """The verification decision that produced this milestone.

    Keeps the audit trail joined up: every entry in a story's history records
    why it was added, not just what changed.
    """

    source_urls: tuple[str, ...] = ()
    """Sources evidencing this specific milestone, drawn from the story's sources."""


class DigestAppearance(DomainModel):
    """A record that a story was published in a digest."""

    digest_id: DigestId
    digest_type: DigestType
    digest_date: date


class StoryEvent(DomainModel):
    """A canonical tracked development."""

    event_id: StoryEventId
    canonical_title: str = Field(min_length=1)

    event_date: date
    """When the underlying development occurred."""

    first_seen: UtcDatetime
    last_material_update: UtcDatetime

    current_status: StoryStatus

    entities: tuple[str, ...] = ()

    geographies: tuple[str, ...] = ()
    """Countries, and where useful broader regions or specific locations."""

    business_lines: tuple[BusinessLine, ...] = ()
    intelligence_domains: tuple[IntelligenceDomain, ...] = Field(min_length=1)
    event_type: EventTypeId
    corridors: tuple[str, ...] = ()

    current_summary: str = Field(min_length=1)
    dpworld_relevance: DPWorldRelevance | None = None

    milestones: tuple[StoryMilestone, ...] = ()
    sources: tuple[Source, ...] = ()
    digest_appearances: tuple[DigestAppearance, ...] = ()

    @model_validator(mode="after")
    def _update_not_before_first_seen(self) -> "StoryEvent":
        if self.last_material_update < self.first_seen:
            raise ValueError("last_material_update cannot precede first_seen")
        return self
