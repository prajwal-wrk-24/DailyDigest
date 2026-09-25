"""The Daily Digest writer, driven through a mocked OpenAI transport."""

import json
from typing import Any

import httpx
import pytest

from daily_digest.models.digest import DailyDigestInput
from daily_digest.providers.errors import ProviderAuthError
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.reporting.context import load_instructions
from daily_digest.reporting.evaluation import assemble_scenario
from daily_digest.reporting.schema import DailyDigestDraft
from daily_digest.reporting.writer import (
    DailyDigestWriter,
    DraftValidationError,
    InvalidPacketError,
)
from tests.factories_openai import API_SECRET, openai_output_text, openai_response
from tests.factories_reporting import (
    CONFIG_DIR,
    assemble,
    domains,
    draft_for,
    event_types,
    indicators,
    limits,
    scenario,
)
from tests.factories_search import json_response

PROMPTS_DIR = CONFIG_DIR.parent / "prompts"


def _packet(scenario_id: str = "full_day") -> DailyDigestInput:
    return assemble_scenario(
        scenario(scenario_id),
        event_types=event_types(),
        domains=domains(),
        indicators=indicators(),
        limits=limits(),
    )


def _answer(draft: DailyDigestDraft) -> httpx.Response:
    return json_response(
        openai_response(output=[openai_output_text(json.loads(draft.model_dump_json()))])
    )


def _writer(*responses: httpx.Response) -> tuple[DailyDigestWriter, list[dict[str, Any]]]:
    bodies: list[dict[str, Any]] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return queue.pop(0)

    provider = OpenAIProvider(
        API_SECRET,
        model="gpt-6-sol",
        reasoning_effort="high",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )
    writer = DailyDigestWriter(
        provider, instructions=load_instructions(PROMPTS_DIR), limits=limits()
    )
    return writer, bodies


class TestWrite:
    def test_a_valid_draft_is_returned_after_one_call(self) -> None:
        packet = _packet()
        draft = draft_for(packet, ["E03", "E11", "E16"])
        writer, bodies = _writer(_answer(draft))

        result, usage = writer.write(packet)

        assert result == draft
        assert usage.model_calls == 1
        assert usage.model == "gpt-6-sol"
        assert usage.stage == "daily_writer"
        body = bodies[0]
        assert body["reasoning"] == {"effort": "high"}
        assert body["text"]["format"]["name"] == "DailyDigestDraft"
        assert body["text"]["format"]["strict"] is True
        schema = body["text"]["format"]["schema"]
        assert len(schema["$defs"]["DraftBodyItem"]["properties"]["entry_ref"]["enum"]) == 22
        assert "http" not in body["input"]
        assert "Daily Executive Digest writer" in body["instructions"]

    def test_a_broken_draft_is_repaired_once(self) -> None:
        packet = _packet()
        good = draft_for(packet, ["E03"])
        bad = good.model_copy(update={"omitted_entries": good.omitted_entries[1:]})
        writer, bodies = _writer(_answer(bad), _answer(good))

        result, usage = writer.write(packet)

        assert result == good
        assert usage.model_calls == 2
        assert "## Correction required" in bodies[1]["input"]
        assert "neither a body item nor omitted" in bodies[1]["input"]

    def test_a_draft_still_broken_after_repair_is_refused(self) -> None:
        packet = _packet()
        good = draft_for(packet, ["E03"])
        bad = good.model_copy(update={"omitted_entries": good.omitted_entries[1:]})
        writer, _ = _writer(_answer(bad), _answer(bad))

        with pytest.raises(DraftValidationError) as caught:
            writer.write(packet)
        assert any("neither a body item nor omitted" in c for c in caught.value.conflicts)

    def test_an_empty_packet_never_reaches_the_model(self) -> None:
        writer, bodies = _writer()
        with pytest.raises(InvalidPacketError, match="quiet day needs no writer"):
            writer.write(_packet("empty_day"))
        assert bodies == []

    def test_a_tampered_packet_never_reaches_the_model(self) -> None:
        packet = assemble([])
        full = _packet()
        tampered = packet.model_copy(update={"entries": (full.entries[0], full.entries[0])})
        writer, bodies = _writer()
        with pytest.raises(InvalidPacketError, match="more than once"):
            writer.write(tampered)
        assert bodies == []

    def test_a_provider_failure_propagates(self) -> None:
        writer, _ = _writer(httpx.Response(401, text="{}"))
        with pytest.raises(ProviderAuthError):
            writer.write(_packet("one_item"))
