"""Typed data contracts for the intelligence pipeline (brief section 11).

Stage handoffs pass validated instances of these models, never narrative text
(brief section 4.3). Nothing here imports :mod:`daily_digest.config`, so the
contracts stay independent of how the taxonomy happens to be configured.
"""

from daily_digest.models.common import (
    EVENT_TYPE_PATTERN,
    DomainModel,
    DPWorldRelevance,
    EventTypeId,
    UtcDatetime,
)
from daily_digest.models.enums import (
    BusinessLine,
    CollectionMethod,
    DigestType,
    IntelligenceDomain,
    MonitoringDomain,
    RelevanceLevel,
    RunStatus,
    SourceCheckStatus,
    SourceTier,
    SourceType,
    StoryStatus,
    VerificationDecision,
)
from daily_digest.models.events import CandidateEvent, Source, VerifiedEvent
from daily_digest.models.identifiers import (
    CandidateId,
    DigestId,
    MilestoneId,
    ResearchRunId,
    StoryEventId,
    new_candidate_id,
    new_digest_id,
    new_milestone_id,
    new_research_run_id,
    new_story_event_id,
    uuid7,
)
from daily_digest.models.operations import (
    DigestRecord,
    MarketObservation,
    ProviderUsage,
    ResearchRun,
    SourceCoverage,
)
from daily_digest.models.story import DigestAppearance, StoryEvent, StoryMilestone

__all__ = [
    "EVENT_TYPE_PATTERN",
    "BusinessLine",
    "CandidateEvent",
    "CandidateId",
    "CollectionMethod",
    "DPWorldRelevance",
    "DigestAppearance",
    "DigestId",
    "DigestRecord",
    "DigestType",
    "DomainModel",
    "EventTypeId",
    "IntelligenceDomain",
    "MarketObservation",
    "MilestoneId",
    "MonitoringDomain",
    "ProviderUsage",
    "RelevanceLevel",
    "ResearchRun",
    "ResearchRunId",
    "RunStatus",
    "Source",
    "SourceCheckStatus",
    "SourceCoverage",
    "SourceTier",
    "SourceType",
    "StoryEvent",
    "StoryEventId",
    "StoryMilestone",
    "StoryStatus",
    "UtcDatetime",
    "VerificationDecision",
    "VerifiedEvent",
    "new_candidate_id",
    "new_digest_id",
    "new_milestone_id",
    "new_research_run_id",
    "new_story_event_id",
    "uuid7",
]
