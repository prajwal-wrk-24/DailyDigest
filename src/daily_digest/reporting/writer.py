"""Turn a Daily Digest input packet into a validated draft.

    DailyDigestInput -> model -> shape validation -> draft_conflicts
                                                         |
                                           one bounded repair attempt
                                                         |
                                                 DailyDigestDraft

The writer selects among eligible entries and words them. It does not search,
has no retrieval capability, cannot add an entry the packet did not offer, and
cannot cite a source it was not given - the schema binds every reference to
the packet, and validation checks again. It never re-verifies: whether a
development is true, current, new or worth tracking was decided upstream.
"""

import time
from typing import Any

from pydantic import BaseModel

from daily_digest.config.schema import DailyDigestLimits, StageModelConfig
from daily_digest.extraction.cost import estimate_cost_usd
from daily_digest.logging_setup import get_logger
from daily_digest.models.digest import DailyDigestInput
from daily_digest.models.identifiers import new_research_run_id
from daily_digest.models.operations import ProviderUsage
from daily_digest.providers.model import ModelProvider, ModelRequest
from daily_digest.reporting.context import build_input
from daily_digest.reporting.schema import DailyDigestDraft, schema_for_packet
from daily_digest.reporting.validation import (
    draft_conflicts,
    packet_conflicts,
    repair_instruction,
)

logger = get_logger(__name__)

DAILY_WRITER_STAGE = "daily_writer"


class DraftValidationError(Exception):
    """A draft that broke the publication rules, after its one repair attempt.

    Carries the rules broken. Nothing is published from it."""

    def __init__(self, conflicts: tuple[str, ...]) -> None:
        super().__init__("; ".join(conflicts))
        self.conflicts = conflicts


class InvalidPacketError(Exception):
    """A packet that must never reach the writer."""

    def __init__(self, conflicts: tuple[str, ...]) -> None:
        super().__init__("; ".join(conflicts))
        self.conflicts = conflicts


class DailyDigestWriter:
    """Writes one Daily Digest draft with a configured model."""

    def __init__(
        self,
        provider: ModelProvider,
        *,
        instructions: str,
        limits: DailyDigestLimits,
        pricing: StageModelConfig | None = None,
        stage: str = DAILY_WRITER_STAGE,
    ) -> None:
        self._provider = provider
        self._instructions = instructions
        self._limits = limits
        self._pricing = pricing
        self._stage = stage

    def write(self, packet: DailyDigestInput) -> tuple[DailyDigestDraft, ProviderUsage]:
        """Write and validate a draft for a packet with at least one entry.

        Raises:
            InvalidPacketError: the packet is empty or breaks a packet rule.
                An empty day never needs a model (``compose.low_news_digest``).
            ProviderError: the model call itself failed.
            DraftValidationError: the draft broke a rule, and still did after
                one repair attempt.
        """
        problems = packet_conflicts(packet)
        if not packet.entries:
            problems = ("the packet has no entries; a quiet day needs no writer.", *problems)
        if problems:
            raise InvalidPacketError(problems)

        started = time.monotonic()
        base_input = build_input(packet, limits=self._limits)
        schema = schema_for_packet(packet)
        call_id = f"daily-digest-{packet.digest_date.isoformat()}"

        draft, usage = self._call(base_input, schema=schema, call_id=call_id)
        conflicts = draft_conflicts(draft, packet, limits=self._limits)
        if conflicts:
            logger.warning(
                "daily digest draft broke publication rules, repairing once",
                extra={"conflicts": list(conflicts)},
            )
            repaired = f"{base_input}\n## Correction required\n\n{repair_instruction(conflicts)}\n"
            draft, repair_usage = self._call(repaired, schema=schema, call_id=call_id)
            usage = combine_usage(usage, repair_usage)
            conflicts = draft_conflicts(draft, packet, limits=self._limits)
            if conflicts:
                raise DraftValidationError(conflicts)

        return draft, usage.model_copy(update={"duration_seconds": time.monotonic() - started})

    def _call(
        self, input_text: str, *, schema: dict[str, Any], call_id: str
    ) -> tuple[DailyDigestDraft, ProviderUsage]:
        return call_writer(
            self._provider,
            instructions=self._instructions,
            input_text=input_text,
            schema=schema,
            response_model=DailyDigestDraft,
            call_id=call_id,
            stage=self._stage,
            pricing=self._pricing,
        )


def call_writer[T: BaseModel](
    provider: ModelProvider,
    *,
    instructions: str,
    input_text: str,
    schema: dict[str, Any],
    response_model: type[T],
    call_id: str,
    stage: str,
    pricing: StageModelConfig | None,
) -> tuple[T, ProviderUsage]:
    """One Structured Outputs call for a digest writer, and its usage.

    Shared by the Daily and Weekly writers: the only thing either sends a
    model is its instructions and a packet rendered as text, with a schema
    that binds every reference to that packet."""
    response = provider.generate(
        ModelRequest(instructions=instructions, input=input_text),
        response_model=response_model,
        call_id=call_id,
        json_schema=schema,
    )
    return response.parsed, ProviderUsage(
        run_id=new_research_run_id(),
        provider=response.provider,
        model=response.model,
        stage=stage,
        reasoning_effort=pricing.reasoning_effort if pricing else None,
        input_tokens=response.input_tokens,
        output_tokens=response.output_tokens,
        cached_tokens=response.cached_tokens,
        reasoning_tokens=response.reasoning_tokens,
        model_calls=1,
        retry_count=response.retry_count,
        duration_seconds=response.elapsed_seconds,
        estimated_cost_usd=estimate_cost_usd(
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            input_price_per_million_tokens=(
                pricing.input_price_per_million_tokens if pricing else None
            ),
            output_price_per_million_tokens=(
                pricing.output_price_per_million_tokens if pricing else None
            ),
        ),
    )


def combine_usage(left: ProviderUsage, right: ProviderUsage) -> ProviderUsage:
    return left.model_copy(
        update={
            "input_tokens": left.input_tokens + right.input_tokens,
            "output_tokens": left.output_tokens + right.output_tokens,
            "cached_tokens": left.cached_tokens + right.cached_tokens,
            "reasoning_tokens": left.reasoning_tokens + right.reasoning_tokens,
            "model_calls": left.model_calls + right.model_calls,
            "retry_count": left.retry_count + right.retry_count,
            "estimated_cost_usd": left.estimated_cost_usd + right.estimated_cost_usd,
        }
    )
