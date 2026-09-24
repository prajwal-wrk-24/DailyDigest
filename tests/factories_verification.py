"""Builders for verification fixtures: outcomes, packets and a mocked verifier."""

from typing import Any

import httpx
from pydantic import SecretStr

from daily_digest.config.schema import MaterialityGuidance, StageModelConfig
from daily_digest.models.enums import VerificationDecision
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import EvidencePacket, HistoricalMatch, MatchReason
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.verification.verifier import CandidateVerifier
from tests.factories import make_candidate
from tests.factories_extraction import make_event_types
from tests.factories_openai import API_SECRET

SOL_MODEL = "gpt-6-sol"


def verification_outcome(**overrides: Any) -> dict[str, Any]:
    """A complete, coherent VerificationOutcome payload as the model returns it.

    Every key is present because strict mode requires it; overrides let a test
    state only the field under examination.
    """
    payload: dict[str, Any] = {
        "decision": VerificationDecision.NEW.value,
        "matched_story_id": None,
        "confirmed_event_date": "2026-02-24",
        "confidence": 0.9,
        "material_change": True,
        "previous_state": None,
        "new_state": "A new weekly Gulf-North Europe service was announced.",
        "report_eligible": True,
        "should_track": True,
        "reporting_rationale": "A new Jebel Ali service affects terminal volumes.",
        "tracking_rationale": "Further milestones are expected as the service starts.",
        "verified_source_urls": ["https://www.example-shipping-news.com/articles/new-gulf-service"],
        "verification_notes": "Confirmed against the carrier's own advisory.",
        "evidence_conflicts": [],
    }
    return payload | overrides


def make_materiality(**overrides: Any) -> MaterialityGuidance:
    fields: dict[str, Any] = {
        "normally_reportable": ("A new carrier service touching Jebel Ali.",),
        "normally_trackable": ("A development with plausible future milestones.",),
        "normally_below_threshold": ("Routine corporate public relations.",),
    }
    return MaterialityGuidance(**(fields | overrides))


def make_packet(
    *,
    shortlist: tuple[StoryEvent, ...] = (),
    reasons: tuple[MatchReason, ...] = (MatchReason.SHARED_ENTITY,),
    **overrides: Any,
) -> EvidencePacket:
    """An evidence packet, optionally carrying shortlisted prior stories."""
    fields: dict[str, Any] = {
        "candidate": make_candidate(),
        "verification_results": (),
        "shortlist": tuple(HistoricalMatch(story=story, reasons=reasons) for story in shortlist),
        "queries_issued": ("Carrier launches Gulf service",),
    }
    return EvidencePacket(**(fields | overrides))


def mock_sol_provider(
    *responses: httpx.Response, max_attempts: int = 3
) -> tuple[OpenAIProvider, list[httpx.Request]]:
    """An OpenAI provider wired to canned responses, configured as Sol.

    Returns the provider and the list of requests it made, so a test can
    assert on what actually went over the wire - the reasoning effort, or
    that a repair attempt was or was not made.
    """
    requests: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    provider = OpenAIProvider(
        API_SECRET,
        model=SOL_MODEL,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        max_attempts=max_attempts,
        reasoning_effort="high",
        sleep=lambda _seconds: None,
    )
    return provider, requests


def make_verifier(
    provider: OpenAIProvider,
    *,
    prompts_dir: Any,
    reasoning_effort: str | None = "high",
) -> CandidateVerifier:
    return CandidateVerifier(
        provider,
        event_types=make_event_types(),
        guidance=make_materiality(),
        domain_label="Shipping & Maritime",
        prompts_dir=prompts_dir,
        pricing=StageModelConfig(
            provider="openai", model=SOL_MODEL, reasoning_effort=reasoning_effort
        ),
    )


__all__ = [
    "API_SECRET",
    "SOL_MODEL",
    "SecretStr",
    "make_materiality",
    "make_packet",
    "make_verifier",
    "mock_sol_provider",
    "verification_outcome",
]
