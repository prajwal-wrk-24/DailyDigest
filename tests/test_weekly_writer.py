"""The Weekly Digest writer, driven through a mocked OpenAI transport."""

import json
from typing import Any

import httpx
import pytest

from daily_digest.providers.errors import ProviderAuthError
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.reporting.weekly_context import build_weekly_input, load_weekly_instructions
from daily_digest.reporting.weekly_schema import WeeklyDigestDraft
from daily_digest.reporting.weekly_writer import WeeklyDigestWriter
from daily_digest.reporting.writer import DraftValidationError, InvalidPacketError
from tests.factories_openai import API_SECRET, openai_output_text, openai_response
from tests.factories_reporting import CONFIG_DIR
from tests.factories_search import json_response
from tests.factories_weekly import (
    label_key_ref,
    weekly_draft_for,
    weekly_limits,
    weekly_packet,
    weekly_scenario,
)

PROMPTS_DIR = CONFIG_DIR.parent / "prompts"


def _answer(draft: WeeklyDigestDraft) -> httpx.Response:
    return json_response(
        openai_response(output=[openai_output_text(json.loads(draft.model_dump_json()))])
    )


def _writer(*responses: httpx.Response) -> tuple[WeeklyDigestWriter, list[dict[str, Any]]]:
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
    writer = WeeklyDigestWriter(
        provider, instructions=load_weekly_instructions(PROMPTS_DIR), limits=weekly_limits()
    )
    return writer, bodies


class TestWrite:
    def test_a_valid_draft_is_returned_after_one_call(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, ["E01", "E04", "E12", "E16"])
        writer, bodies = _writer(_answer(draft))

        result, usage = writer.write(packet)

        assert result == draft
        assert usage.model_calls == 1
        assert usage.stage == "weekly_writer"
        body = bodies[0]
        assert body["reasoning"] == {"effort": "high"}
        assert body["text"]["format"]["name"] == "WeeklyDigestDraft"
        assert body["text"]["format"]["strict"] is True
        schema = body["text"]["format"]["schema"]
        assert len(schema["$defs"]["WeeklyDraftItem"]["properties"]["entry_ref"]["enum"]) == 23
        assert "Weekly Executive Digest writer" in body["instructions"]

    def test_the_writer_never_sees_urls_labels_status_or_excluded_content(self) -> None:
        packet = weekly_packet()
        text = build_weekly_input(packet, limits=weekly_limits())
        s = weekly_scenario("full_week")
        assert "http" not in text
        for word in ("MUST_INCLUDE", "MAY_INCLUDE", "SHOULD_OMIT", "daily_omitted"):
            assert word not in text
        # StoryStatus is never shown: it is not where a story stands.
        assert "MONITORING" not in text and "status ACTIVE" not in text
        for excluded in packet.excluded:
            if excluded.reason.value == "DECISION_NOT_REPORTABLE":
                assert excluded.headline not in text
        rumour = next(e for e in s.verified if e.decision.value == "REJECT")
        assert rumour.candidate.summary not in text

    def test_the_input_shows_the_weeks_progression(self) -> None:
        packet = weekly_packet()
        text = build_weekly_input(packet, limits=weekly_limits())
        assert "Reporting period: 20 September 2026 to 26 September 2026" in text
        ct3 = label_key_ref("full_week", "jubail-ct3")
        block = text.split(f"### {ct3}\n", 1)[1].split("\n### ", 1)[0]
        assert "[origin; MONITOR" in block
        assert "[state at the start of the week; UPDATE" in block
        assert "(Other earlier milestones are not shown.)" in block
        assert "Where the story stands at the end of the week: ESTABLISHED" in block
        hamad = label_key_ref("full_week", "hamad-tender")
        block = text.split(f"### {hamad}\n", 1)[1].split("\n### ", 1)[0]
        assert "Carried forward:" in block
        assert "report-eligible when verified" in block
        assert "context only" in block
        assert "DEVELOPING" in block

    def test_a_broken_draft_is_repaired_once(self) -> None:
        packet = weekly_packet()
        good = weekly_draft_for(packet, ["E01"])
        bad = good.model_copy(update={"omitted_entries": good.omitted_entries[1:]})
        writer, bodies = _writer(_answer(bad), _answer(good))

        result, usage = writer.write(packet)

        assert result == good
        assert usage.model_calls == 2
        assert "## Correction required" in bodies[1]["input"]
        assert "neither a body item nor omitted" in bodies[1]["input"]

    def test_a_draft_still_broken_after_repair_is_refused(self) -> None:
        packet = weekly_packet()
        good = weekly_draft_for(packet, ["E01"])
        bad = good.model_copy(update={"omitted_entries": good.omitted_entries[1:]})
        writer, _ = _writer(_answer(bad), _answer(bad))
        with pytest.raises(DraftValidationError) as caught:
            writer.write(packet)
        assert any("neither a body item nor omitted" in c for c in caught.value.conflicts)

    def test_an_empty_week_never_reaches_the_model(self) -> None:
        writer, bodies = _writer()
        with pytest.raises(InvalidPacketError, match="empty week needs no writer"):
            writer.write(weekly_packet("empty_week"))
        assert bodies == []

    def test_a_tampered_packet_never_reaches_the_model(self) -> None:
        packet = weekly_packet()
        tampered = packet.model_copy(update={"bundles": (packet.bundles[0], packet.bundles[0])})
        writer, bodies = _writer()
        with pytest.raises(InvalidPacketError, match="more than once"):
            writer.write(tampered)
        assert bodies == []

    def test_a_provider_failure_propagates(self) -> None:
        writer, _ = _writer(httpx.Response(401, text="{}"))
        with pytest.raises(ProviderAuthError):
            writer.write(weekly_packet("quiet_week"))
