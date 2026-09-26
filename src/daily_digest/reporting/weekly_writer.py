"""Turn a Weekly Digest input packet into a validated draft.

    WeeklyDigestInput -> model -> shape validation -> weekly_draft_conflicts
                                                             |
                                               one bounded repair attempt
                                                             |
                                                     WeeklyDigestDraft

The same boundary as the Daily Digest writer (ADR-0025, ADR-0027): it selects
among the story bundles and words them. It cannot search, has no retrieval
capability, cannot add a story the packet did not offer or cite a source it
was not given, and never re-verifies anything.
"""

import time
from typing import Any

from daily_digest.config.schema import StageModelConfig, WeeklyDigestLimits
from daily_digest.logging_setup import get_logger
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.weekly import WeeklyDigestInput
from daily_digest.providers.model import ModelProvider
from daily_digest.reporting.weekly_context import build_weekly_input
from daily_digest.reporting.weekly_schema import WeeklyDigestDraft, schema_for_weekly_packet
from daily_digest.reporting.weekly_validation import (
    weekly_draft_conflicts,
    weekly_packet_conflicts,
    weekly_repair_instruction,
)
from daily_digest.reporting.writer import (
    DraftValidationError,
    InvalidPacketError,
    call_writer,
    combine_usage,
)

logger = get_logger(__name__)

WEEKLY_WRITER_STAGE = "weekly_writer"


class WeeklyDigestWriter:
    """Writes one Weekly Digest draft with a configured model."""

    def __init__(
        self,
        provider: ModelProvider,
        *,
        instructions: str,
        limits: WeeklyDigestLimits,
        pricing: StageModelConfig | None = None,
        stage: str = WEEKLY_WRITER_STAGE,
    ) -> None:
        self._provider = provider
        self._instructions = instructions
        self._limits = limits
        self._pricing = pricing
        self._stage = stage

    def write(self, packet: WeeklyDigestInput) -> tuple[WeeklyDigestDraft, ProviderUsage]:
        """Write and validate a draft for a packet with at least one story.

        Raises:
            InvalidPacketError: the packet is empty or breaks a packet rule. An
                empty week never needs a model.
            ProviderError: the model call itself failed.
            DraftValidationError: the draft broke a rule, and still did after
                one repair attempt.
        """
        problems = weekly_packet_conflicts(packet)
        if not packet.bundles:
            problems = ("the packet has no stories; an empty week needs no writer.", *problems)
        if problems:
            raise InvalidPacketError(problems)

        started = time.monotonic()
        base_input = build_weekly_input(packet, limits=self._limits)
        schema = schema_for_weekly_packet(packet)
        call_id = f"weekly-digest-{packet.digest_date.isoformat()}"

        draft, usage = self._call(base_input, schema=schema, call_id=call_id)
        conflicts = weekly_draft_conflicts(draft, packet, limits=self._limits)
        if conflicts:
            logger.warning(
                "weekly digest draft broke publication rules, repairing once",
                extra={"conflicts": list(conflicts)},
            )
            repaired = (
                f"{base_input}\n## Correction required\n\n{weekly_repair_instruction(conflicts)}\n"
            )
            draft, repair_usage = self._call(repaired, schema=schema, call_id=call_id)
            usage = combine_usage(usage, repair_usage)
            conflicts = weekly_draft_conflicts(draft, packet, limits=self._limits)
            if conflicts:
                raise DraftValidationError(conflicts)

        return draft, usage.model_copy(update={"duration_seconds": time.monotonic() - started})

    def _call(
        self, input_text: str, *, schema: dict[str, Any], call_id: str
    ) -> tuple[WeeklyDigestDraft, ProviderUsage]:
        return call_writer(
            self._provider,
            instructions=self._instructions,
            input_text=input_text,
            schema=schema,
            response_model=WeeklyDigestDraft,
            call_id=call_id,
            stage=self._stage,
            pricing=self._pricing,
        )
