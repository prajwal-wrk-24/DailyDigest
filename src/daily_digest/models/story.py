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
from typing import Any

from pydantic import Field, SerializerFunctionWrapHandler, model_serializer, model_validator

from daily_digest.models.common import (
    DomainModel,
    DPWorldRelevance,
    EventTypeId,
    UtcDatetime,
    omit_when_absent,
)
from daily_digest.models.enums import (
    BusinessLine,
    DigestType,
    IntelligenceDomain,
    StoryStatus,
    VerificationDecision,
)
from daily_digest.models.events import Source
from daily_digest.models.identifiers import DigestId, MilestoneId, StoryEventId
from daily_digest.models.release import IndicatorRelease, ReleaseIdentity


class StoryMilestone(DomainModel):
    """One material development in a story's history."""

    milestone_id: MilestoneId

    occurred_on: date | None = None
    """When the development itself happened, where the evidence establishes it.

    ``None`` means the occurrence date is genuinely unknown. It is never
    filled in from ``recorded_at``, a publication date, or today - a guessed
    occurrence date is worse than an absent one (ADR-0012). History ordering
    relies on ``recorded_at``, which is always present, so an undated
    milestone still sits in the right place in the record.
    """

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

    release: IndicatorRelease | None = None
    """For a release story, this stage's facts: its kind, issuer and figures
    (ADR-0024). Each stage keeps its own, so an initial figure and its later
    revision both stay on record - nothing is overwritten."""

    @model_serializer(mode="wrap")
    def _omit_absent_release(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return omit_when_absent(handler(self), self, "release")


class DigestAppearance(DomainModel):
    """A record that a story was published in a digest."""

    digest_id: DigestId
    digest_type: DigestType
    digest_date: date


class StoryEvent(DomainModel):
    """A canonical tracked development."""

    event_id: StoryEventId
    canonical_title: str = Field(min_length=1)

    event_date: date | None = None
    """The best-supported occurrence date of the underlying real-world event.

    ``None`` where the evidence does not establish one - a development can be
    worth tracking before its date is known, which is the ordinary case for a
    MONITORING story about a proposed change. It must **never** fall back to
    the publication date, the retrieval date, ``first_seen`` or today: those
    answer different questions, and conflating them is exactly what lets
    recycled coverage pass as a current event (brief section 6). An ACTIVE
    story is not required to carry one either.

    Once known it is not revised away: ``StoryLedger.update_state`` fills an
    unknown date but never overwrites a known one. See ADR-0012.
    """

    first_seen: UtcDatetime
    """When DailyDigest first identified this development. Always known."""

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

    release_identity: ReleaseIdentity | None = None
    """For a release story, the indicator and reference period it is about
    (ADR-0024). Set when the story is created and never changed: a later
    period of the same indicator is a different story."""

    @model_serializer(mode="wrap")
    def _omit_absent_release(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return omit_when_absent(handler(self), self, "release_identity")

    @model_validator(mode="after")
    def _update_not_before_first_seen(self) -> "StoryEvent":
        if self.last_material_update < self.first_seen:
            raise ValueError("last_material_update cannot precede first_seen")
        return self

    @model_validator(mode="after")
    def _releases_belong_to_this_story(self) -> "StoryEvent":
        # One indicator and reference period is one story (ADR-0024). The
        # ledger re-validates every write, so a stage of another period can
        # never be appended here, even by mistake.
        for milestone in self.milestones:
            if milestone.release is not None and (
                milestone.release.identity != self.release_identity
            ):
                raise ValueError(
                    f"milestone {milestone.milestone_id} is a release of "
                    f"{milestone.release.identity.key}, not of this story's release"
                )
        return self
