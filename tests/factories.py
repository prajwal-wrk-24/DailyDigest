"""Builders for valid domain models.

Twelve frozen models with required fields would otherwise mean dozens of lines
of setup per test. Each builder produces a valid instance and accepts keyword
overrides, so a test states only the fields it actually cares about.
"""

from datetime import UTC, date, datetime
from typing import Any

from daily_digest.models import (
    BusinessLine,
    CandidateEvent,
    CollectionMethod,
    DigestAppearance,
    DigestType,
    DPWorldRelevance,
    IntelligenceDomain,
    RelevanceLevel,
    Source,
    SourceTier,
    SourceType,
    StoryEvent,
    StoryMilestone,
    StoryStatus,
    VerificationDecision,
    VerifiedEvent,
    new_candidate_id,
    new_digest_id,
    new_milestone_id,
    new_story_event_id,
)

FIXED_NOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
FIXED_EVENT_DATE = date(2026, 2, 24)
FIXED_PUBLICATION_DATE = date(2026, 2, 25)


def make_source(**overrides: Any) -> Source:
    """A valid Source."""
    fields: dict[str, Any] = {
        "url": "https://www.example-shipping-news.com/articles/new-gulf-service",
        "title": "Carrier launches new Gulf service",
        "publisher": "Example Shipping News",
        "publication_date": FIXED_PUBLICATION_DATE,
        "tier": SourceTier.TIER_2,
        "source_type": SourceType.TRADE_PRESS,
        "retrieved_at": FIXED_NOW,
    }
    return Source(**(fields | overrides))


def make_relevance(**overrides: Any) -> DPWorldRelevance:
    """A valid DPWorldRelevance."""
    fields: dict[str, Any] = {
        "level": RelevanceLevel.DIRECT,
        "rationale": "New direct call at Jebel Ali affects terminal volumes.",
    }
    return DPWorldRelevance(**(fields | overrides))


def make_candidate(**overrides: Any) -> CandidateEvent:
    """A valid CandidateEvent."""
    fields: dict[str, Any] = {
        "candidate_id": new_candidate_id(),
        "headline": "Carrier launches new Gulf service",
        "summary": "A weekly service connecting Jebel Ali and North Europe.",
        "publication_date": FIXED_PUBLICATION_DATE,
        "possible_event_date": FIXED_EVENT_DATE,
        "entities": ("Example Carrier",),
        "countries": ("United Arab Emirates",),
        "business_lines": (BusinessLine.PORTS,),
        "intelligence_domain": IntelligenceDomain.OCEAN_CARRIERS,
        "event_type": "SERVICE_LAUNCH",
        "corridors": ("Gulf-North Europe",),
        "sources": (make_source(),),
        "reason_for_candidate": "New service with a direct Jebel Ali call.",
        "collection_method": CollectionMethod.SEARCH,
    }
    return CandidateEvent(**(fields | overrides))


def make_verified(**overrides: Any) -> VerifiedEvent:
    """A valid VerifiedEvent, NEW by default."""
    fields: dict[str, Any] = {
        "candidate": make_candidate(),
        "decision": VerificationDecision.NEW,
        "confirmed_event_date": FIXED_EVENT_DATE,
        "confidence": 0.9,
        "material_change": True,
        "new_state": "Service announced.",
        "verification_notes": "Confirmed against the carrier advisory.",
        "verified_sources": (make_source(),),
        "dpworld_relevance": make_relevance(),
        "verified_at": FIXED_NOW,
    }
    return VerifiedEvent(**(fields | overrides))


def make_milestone(**overrides: Any) -> StoryMilestone:
    """A valid StoryMilestone."""
    fields: dict[str, Any] = {
        "milestone_id": new_milestone_id(),
        "occurred_on": FIXED_EVENT_DATE,
        "recorded_at": FIXED_NOW,
        "description": "Service announced.",
        "decision": VerificationDecision.NEW,
        "source_urls": (),
    }
    return StoryMilestone(**(fields | overrides))


def make_digest_appearance(**overrides: Any) -> DigestAppearance:
    """A valid DigestAppearance."""
    fields: dict[str, Any] = {
        "digest_id": new_digest_id(),
        "digest_type": DigestType.DAILY,
        "digest_date": date(2026, 3, 1),
    }
    return DigestAppearance(**(fields | overrides))


def make_story(**overrides: Any) -> StoryEvent:
    """A valid StoryEvent with no history yet."""
    fields: dict[str, Any] = {
        "event_id": new_story_event_id(),
        "canonical_title": "Example Carrier launches Gulf-North Europe service",
        "event_date": FIXED_EVENT_DATE,
        "first_seen": FIXED_NOW,
        "last_material_update": FIXED_NOW,
        "current_status": StoryStatus.ACTIVE,
        "entities": ("Example Carrier",),
        "geographies": ("United Arab Emirates",),
        "business_lines": (BusinessLine.PORTS,),
        "intelligence_domains": (IntelligenceDomain.OCEAN_CARRIERS,),
        "event_type": "SERVICE_LAUNCH",
        "corridors": ("Gulf-North Europe",),
        "current_summary": "A weekly service connecting Jebel Ali and North Europe.",
        "dpworld_relevance": make_relevance(),
        "milestones": (),
        "sources": (make_source(),),
        "digest_appearances": (),
    }
    return StoryEvent(**(fields | overrides))
