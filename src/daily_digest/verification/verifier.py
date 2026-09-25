"""Turn a candidate plus its evidence into a verified judgement.

The stage's shape, and the reason it is shaped this way:

    evidence packet -> model -> shape validation -> semantic validation
                                                         |
                                        one bounded repair attempt
                                                         |
                                                  VerifiedEvent

The model judges evidence. It does not search, does not mint identifiers, does
not choose what to persist, and cannot reach the Story Ledger through anything
here - :mod:`daily_digest.verification.mutations` derives persistence
deterministically from the verdict afterwards.

One candidate failing never aborts the batch: it is recorded and the rest run,
the same resilience policy collection and extraction already use.
"""

import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from daily_digest.config.schema import EventTypesConfig, MaterialityGuidance, StageModelConfig
from daily_digest.extraction.cost import estimate_cost_usd
from daily_digest.logging_setup import get_logger
from daily_digest.models.events import Source, VerifiedEvent
from daily_digest.models.identifiers import new_research_run_id
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.verification import (
    EvidencePacket,
    VerificationError,
    VerificationRunResult,
)
from daily_digest.providers.errors import ProviderError
from daily_digest.providers.model import ModelProvider, ModelRequest
from daily_digest.verification.context import build_input, load_instructions
from daily_digest.verification.mutations import plan_for
from daily_digest.verification.schema import VerificationOutcome, schema_for_shortlist
from daily_digest.verification.validation import repair_instruction, semantic_conflicts

logger = get_logger(__name__)

VERIFICATION_STAGE = "verification"


class SemanticValidationError(Exception):
    """A coherent-looking answer that breaks the application's own rules.

    Raised only after the single repair attempt has also failed. Carries the
    conflicts so the run artefacts record *which* rules broke, rather than
    just that something did.
    """

    def __init__(self, conflicts: tuple[str, ...]) -> None:
        super().__init__("; ".join(conflicts))
        self.conflicts = conflicts


def parse_confirmed_date(text: str | None) -> date | None:
    """Parse the verifier's ISO date text defensively.

    Unparseable is unknown, never an error and never guessed - the same rule
    extraction applies, because a wrong occurrence date is worse than a
    missing one.
    """
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


class CandidateVerifier:
    """Verifies candidates against supplied evidence using a configured model.

    One verifier, one prompt, for every monitoring domain. What differs is the
    guidance it is handed: that domain's materiality and, where configured,
    source hierarchy.
    """

    def __init__(
        self,
        provider: ModelProvider,
        *,
        event_types: EventTypesConfig,
        guidance: MaterialityGuidance,
        domain_label: str,
        prompts_dir: Path | str,
        pricing: StageModelConfig | None = None,
        stage: str = VERIFICATION_STAGE,
    ) -> None:
        self._provider = provider
        self._event_types = event_types
        self._guidance = guidance
        self._domain_label = domain_label
        self._pricing = pricing
        self._stage = stage
        self._instructions = load_instructions(prompts_dir)
        self._reasoning_effort = pricing.reasoning_effort if pricing else None

    def verify_one(self, packet: EvidencePacket) -> tuple[VerifiedEvent, ProviderUsage]:
        """Verify one candidate.

        Raises:
            ProviderError: the model call itself failed.
            SemanticValidationError: the answer contradicted the application's
                rules, and still did after one repair attempt.
            pydantic.ValidationError: the assembled ``VerifiedEvent`` is invalid.
        """
        base_input = build_input(
            packet,
            event_types=self._event_types,
            guidance=self._guidance,
            domain_label=self._domain_label,
        )
        json_schema = schema_for_shortlist(packet.shortlist_ids)
        call_id = packet.candidate.candidate_id

        outcome, usage = self._call(base_input, json_schema=json_schema, call_id=call_id)
        conflicts = semantic_conflicts(
            outcome,
            shortlist_ids=packet.shortlist_ids,
            release_story_ids=packet.release_story_ids,
        )

        if conflicts:
            # One bounded repair attempt over the same evidence. Not a retry
            # loop: a verifier that cannot produce a coherent answer twice is
            # reporting a real problem, and asking again would just spend
            # tokens teaching it to guess.
            logger.warning(
                "verification answer was internally inconsistent, repairing once",
                extra={"candidate_id": call_id, "conflicts": list(conflicts)},
            )
            correction = repair_instruction(conflicts)
            repaired_input = f"{base_input}\n## Correction required\n\n{correction}\n"
            outcome, repair_usage = self._call(
                repaired_input, json_schema=json_schema, call_id=call_id
            )
            usage = _combine(usage, repair_usage)
            conflicts = semantic_conflicts(
                outcome,
                shortlist_ids=packet.shortlist_ids,
                release_story_ids=packet.release_story_ids,
            )
            if conflicts:
                raise SemanticValidationError(conflicts)

        return self._assemble(outcome, packet), usage

    def verify_all(self, packets: tuple[EvidencePacket, ...]) -> VerificationRunResult:
        """Verify many candidates, continuing past failures."""
        run_id = new_research_run_id()
        started = time.monotonic()

        verified: list[VerifiedEvent] = []
        errors: list[VerificationError] = []
        totals = ProviderUsage(
            run_id=run_id,
            provider=self._provider.name,
            stage=self._stage,
            reasoning_effort=self._reasoning_effort,
        )
        model_used: str | None = None

        for packet in packets:
            candidate_id = packet.candidate.candidate_id
            try:
                event, usage = self.verify_one(packet)
            except SemanticValidationError as exc:
                errors.append(
                    VerificationError(
                        candidate_id=candidate_id,
                        error_type=type(exc).__name__,
                        message=str(exc),
                        semantic_conflicts=exc.conflicts,
                    )
                )
                logger.warning(
                    "verification rejected an inconsistent answer",
                    extra={"candidate_id": candidate_id, "error": str(exc)},
                )
                continue
            except (ProviderError, ValidationError) as exc:
                errors.append(
                    VerificationError(
                        candidate_id=candidate_id,
                        error_type=type(exc).__name__,
                        message=str(exc),
                    )
                )
                logger.warning(
                    "verification failed",
                    extra={"candidate_id": candidate_id, "error": str(exc)},
                )
                continue

            verified.append(event)
            totals = _combine(totals, usage)
            model_used = model_used or usage.model

        return VerificationRunResult(
            run_id=run_id,
            verified=tuple(verified),
            plans=tuple(plan_for(event) for event in verified),
            errors=tuple(errors),
            usage=totals.model_copy(
                update={
                    "run_id": run_id,
                    "model": model_used,
                    "duration_seconds": time.monotonic() - started,
                    "estimated_cost_usd": self._estimate_cost(
                        totals.input_tokens, totals.output_tokens
                    ),
                }
            ),
        )

    # ------------------------------------------------------------------

    def _call(
        self, input_text: str, *, json_schema: dict[str, Any], call_id: str
    ) -> tuple[VerificationOutcome, ProviderUsage]:
        request = ModelRequest(instructions=self._instructions, input=input_text)
        response = self._provider.generate(
            request,
            response_model=VerificationOutcome,
            call_id=call_id,
            json_schema=json_schema,
        )
        usage = ProviderUsage(
            run_id=new_research_run_id(),
            provider=response.provider,
            model=response.model,
            stage=self._stage,
            reasoning_effort=self._reasoning_effort,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cached_tokens=response.cached_tokens,
            reasoning_tokens=response.reasoning_tokens,
            model_calls=1,
            retry_count=response.retry_count,
            duration_seconds=response.elapsed_seconds,
            estimated_cost_usd=self._estimate_cost(response.input_tokens, response.output_tokens),
        )
        return response.parsed, usage

    def _estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        return estimate_cost_usd(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            input_price_per_million_tokens=(
                self._pricing.input_price_per_million_tokens if self._pricing else None
            ),
            output_price_per_million_tokens=(
                self._pricing.output_price_per_million_tokens if self._pricing else None
            ),
        )

    def _assemble(self, outcome: VerificationOutcome, packet: EvidencePacket) -> VerifiedEvent:
        """Combine the verdict with the application-owned fields.

        The model chose *which* evidence supports its answer, by URL; the
        ``Source`` objects themselves are resolved here from what was actually
        supplied, so a verdict cannot cite a source that was never in the
        packet.
        """
        return VerifiedEvent(
            candidate=packet.candidate,
            decision=outcome.decision,
            canonical_event_id=outcome.matched_story_id,
            confirmed_event_date=parse_confirmed_date(outcome.confirmed_event_date),
            confidence=outcome.confidence,
            material_change=outcome.material_change,
            previous_state=outcome.previous_state,
            new_state=outcome.new_state,
            report_eligible=outcome.report_eligible,
            should_track=outcome.should_track,
            reporting_rationale=outcome.reporting_rationale or "",
            tracking_rationale=outcome.tracking_rationale or "",
            evidence_conflicts=outcome.evidence_conflicts,
            verification_notes=outcome.verification_notes or "",
            verified_sources=_resolve_sources(outcome.verified_source_urls, packet),
            verified_at=datetime.now(UTC),
        )


def _resolve_sources(urls: tuple[str, ...], packet: EvidencePacket) -> tuple[Source, ...]:
    """The candidate's sources the verifier cited, matched on normalised URL.

    Only the candidate's own ``Source`` records can be returned: a search
    result is not a ``Source`` (it has no tier or type assigned), and
    inventing those classifications here to satisfy the field would be
    fabricating provenance.
    """
    wanted = {url.rstrip("/") for url in urls}
    return tuple(
        source for source in packet.candidate.sources if source.dedupe_key.rstrip("/") in wanted
    )


def _combine(left: ProviderUsage, right: ProviderUsage) -> ProviderUsage:
    """Add one call's usage into a running total."""
    return left.model_copy(
        update={
            "model": left.model or right.model,
            "input_tokens": left.input_tokens + right.input_tokens,
            "output_tokens": left.output_tokens + right.output_tokens,
            "cached_tokens": left.cached_tokens + right.cached_tokens,
            "reasoning_tokens": left.reasoning_tokens + right.reasoning_tokens,
            "model_calls": left.model_calls + right.model_calls,
            "retry_count": left.retry_count + right.retry_count,
            "duration_seconds": left.duration_seconds + right.duration_seconds,
            "estimated_cost_usd": left.estimated_cost_usd + right.estimated_cost_usd,
        }
    )
