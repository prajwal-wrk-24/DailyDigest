"""Composing, rendering and generating a Daily Digest - no model involved."""

from datetime import UTC, datetime

import pytest

from daily_digest.models import SourceTier, SourceType
from daily_digest.models.digest import (
    LOW_NEWS_TEXT,
    DailyDigestInput,
    DigestSection,
    DigestStatus,
)
from daily_digest.models.identifiers import new_digest_id
from daily_digest.reporting.compose import (
    compose_digest,
    figure_lines,
    generate_daily_digest,
    low_news_digest,
    period_label,
    value_text,
)
from daily_digest.reporting.context import period_text, source_authority
from daily_digest.reporting.evaluation import assemble_scenario
from daily_digest.reporting.render import render_markdown, word_count
from daily_digest.reporting.writer import DraftValidationError
from tests.factories_reporting import (
    domains,
    draft_for,
    event_types,
    indicators,
    limits,
    scenario,
)

GENERATED = datetime(2026, 9, 25, 2, 30, tzinfo=UTC)


def _packet(scenario_id: str) -> DailyDigestInput:
    return assemble_scenario(
        scenario(scenario_id),
        event_types=event_types(),
        domains=domains(),
        indicators=indicators(),
        limits=limits(),
    )


def _compose(packet: DailyDigestInput, refs: list[str] | None = None):  # type: ignore[no-untyped-def]
    return compose_digest(
        packet,
        draft_for(packet, refs),
        limits=limits(),
        digest_id=new_digest_id(),
        generated_at=GENERATED,
    )


class TestLowNews:
    def test_an_empty_day_needs_no_writer(self) -> None:
        packet = _packet("empty_day")
        digest = generate_daily_digest(
            packet, writer=None, limits=limits(), digest_id=new_digest_id(), generated_at=GENERATED
        )
        assert digest.status is DigestStatus.LOW_NEWS
        assert digest.items == ()
        assert digest.record.story_ids == ()
        assert render_markdown(digest) == (
            "# Daily Executive Digest\n"
            "25 September 2026\n"
            "\n"
            "_Verified developments from 24 September 2026 06:00 to 25 September 2026 06:00 "
            "(Asia/Dubai)._\n"
            "\n"
            f"{LOW_NEWS_TEXT}\n"
        )

    def test_low_news_refuses_a_packet_with_entries(self) -> None:
        with pytest.raises(ValueError, match="not a low-news day"):
            low_news_digest(_packet("one_item"), digest_id=new_digest_id(), generated_at=GENERATED)

    def test_entries_without_a_writer_fail(self) -> None:
        with pytest.raises(ValueError, match="needs a writer"):
            generate_daily_digest(
                _packet("one_item"),
                writer=None,
                limits=limits(),
                digest_id=new_digest_id(),
                generated_at=GENERATED,
            )


class TestCompose:
    def test_one_item_day(self) -> None:
        digest = _compose(_packet("one_item"))
        assert digest.status is DigestStatus.PUBLISHED
        assert len(digest.items) == 1
        assert len(digest.executive_summary) == 1
        markdown = render_markdown(digest)
        assert "## New Developments" in markdown
        for absent in ("## Updates", "## Macro", "## Watchlist"):
            assert absent not in markdown

    def test_sections_are_ordered_and_the_writers_order_kept_within(self) -> None:
        packet = _packet("full_day")
        digest = _compose(packet, ["E22", "E16", "E11", "E05", "E03"])
        assert [i.entry_ref for i in digest.items] == ["E05", "E03", "E11", "E16", "E22"]
        assert [i.section for i in digest.items] == [
            DigestSection.NEW_DEVELOPMENTS,
            DigestSection.NEW_DEVELOPMENTS,
            DigestSection.UPDATES,
            DigestSection.MACRO_TRADE_PULSE,
            DigestSection.WATCHLIST,
        ]

    def test_provenance_and_sources_are_resolved_by_python(self) -> None:
        packet = _packet("full_day")
        digest = _compose(packet, ["E12"])
        item = digest.items[0]
        entry = packet.entry("E12")
        assert entry is not None
        assert [p.development_id for p in item.provenance] == list(entry.development_ids)
        assert all(p.story_id is not None and p.milestone_id is not None for p in item.provenance)
        assert item.sources[0].url == entry.sources[0].url
        assert digest.record.story_ids == (entry.developments[0].story_id,)
        assert {o.entry_ref for o in digest.omitted} == {e.ref for e in packet.entries} - {"E12"}

    def test_an_invalid_draft_is_never_composed(self) -> None:
        packet = _packet("one_item")
        draft = draft_for(packet)
        broken = draft.model_copy(update={"executive_summary": ()})
        with pytest.raises(DraftValidationError):
            compose_digest(
                packet, broken, limits=limits(), digest_id=new_digest_id(), generated_at=GENERATED
            )


class TestFigures:
    def _lines(self, ref: str) -> tuple[str, ...]:
        entry = _packet("macro_cases").entry(ref)
        assert entry is not None and entry.release is not None
        return figure_lines(entry.release)

    def test_case_a_actual_against_the_latest_forecast(self) -> None:
        assert self._lines("E01") == (
            "Real GDP growth, year on year: 4.2% (2025, official figure, Federal "
            "Competitiveness and Statistics Centre) · latest forecast: 4.0% (International "
            "Monetary Fund) · 2024: 3.8%",
            "Non-oil real GDP growth, year on year: 5.1% (2025, official figure, Federal "
            "Competitiveness and Statistics Centre) · 2024: 4.8%",
        )

    def test_case_b_a_revised_forecast_is_a_forecast(self) -> None:
        assert self._lines("E02") == (
            "Real GDP growth, year on year: 3.5% (2026, forecast, International Monetary Fund)"
            " · previous forecast: 4.0% (International Monetary Fund)",
        )

    def test_case_c_a_revision_shows_what_it_replaces(self) -> None:
        assert self._lines("E03") == (
            "Real GDP growth, year on year: 3.4% (Q1 2026, revised figure, Dubai Statistics "
            "Center) · previously published: 3.1% (official figure, Dubai Statistics Center)",
        )

    def test_case_d_a_quarterly_figure_stays_quarterly(self) -> None:
        lines = self._lines("E04")
        assert lines[0] == (
            "Real GDP growth, year on year: 3.9% (Q2 2026, official figure, General Authority "
            "for Statistics) · Q2 2025: 1.3%"
        )
        assert all("3.5" not in line and "4.6%" not in lines[0] for line in lines)

    @pytest.mark.parametrize(
        ("value", "unit", "expected"),
        [
            (4.0, "percent", "4.0%"),
            (1730.5, "AED billion", "AED 1,730.5 billion"),
            (54.1, "index points", "54.1 index points"),
            (12.0, "", "12"),
        ],
    )
    def test_value_text(self, value: float, unit: str, expected: str) -> None:
        assert value_text(value, unit) == expected

    @pytest.mark.parametrize(
        ("period", "expected"),
        [
            ("2025", "2025"),
            ("2025/26", "FY2025/26"),
            ("2026-H1", "H1 2026"),
            ("2026-9M", "9M 2026"),
            ("2026-Q2", "Q2 2026"),
            ("2026-08", "August 2026"),
        ],
    )
    def test_period_label(self, period: str, expected: str) -> None:
        assert period_label(period) == expected


class TestWriterFacing:
    @pytest.mark.parametrize(
        ("period", "expected"),
        [
            ("2025", "calendar year 2025"),
            ("2025/26", "fiscal year 2025/26"),
            ("2026-H1", "first half of 2026"),
            ("2026-H2", "second half of 2026"),
            ("2026-9M", "first nine months of 2026"),
            ("2026-Q3", "third quarter of 2026"),
            ("2026-08", "August 2026"),
        ],
    )
    def test_period_text(self, period: str, expected: str) -> None:
        assert period_text(period) == expected

    @pytest.mark.parametrize(
        ("tier", "source_type", "expected"),
        [
            (SourceTier.TIER_1, SourceType.GOVERNMENT, "first-party or official"),
            (SourceTier.TIER_2, SourceType.TRADE_PRESS, "trade press"),
            (SourceTier.TIER_2, SourceType.NEWS_MEDIA, "established media"),
            (SourceTier.TIER_3, SourceType.OTHER, "secondary reporting"),
        ],
    )
    def test_source_authority(
        self, tier: SourceTier, source_type: SourceType, expected: str
    ) -> None:
        assert source_authority(tier, source_type) == expected


class TestRender:
    def test_structure(self) -> None:
        packet = _packet("full_day")
        digest = _compose(packet, ["E03", "E11", "E21", "E22"])
        markdown = render_markdown(digest)
        headings = [line for line in markdown.splitlines() if line.startswith("#")]
        assert headings[:2] == ["# Daily Executive Digest", "## Executive Summary"]
        assert [h for h in headings if h.startswith("## ")][1:] == [
            "## New Developments",
            "## Updates to Tracked Developments",
            "## Macro & Trade Pulse",
            "## Watchlist",
        ]
        assert "**Why it matters:**" in markdown
        assert "- Non-oil foreign trade value: AED 1,730.5 billion (H1 2026" in markdown
        assert "Source: [WAM](https://www.wam.ae/" in markdown
        assert "cnd_" not in markdown and "evt_" not in markdown and "E03" not in markdown
        assert markdown.endswith("\n") and not markdown.endswith("\n\n")

    def test_rendering_is_deterministic(self) -> None:
        packet = _packet("full_day")
        digest = _compose(packet, ["E03", "E16"])
        assert render_markdown(digest) == render_markdown(digest)

    def test_brackets_in_publisher_names_cannot_break_a_link(self) -> None:
        packet = _packet("one_item")
        digest = _compose(packet)
        item = digest.items[0]
        odd = item.model_copy(
            update={"sources": (item.sources[0].model_copy(update={"publisher": "A [B]"}),)}
        )
        markdown = render_markdown(digest.model_copy(update={"items": (odd,)}))
        assert "Source: [A (B)](" in markdown

    def test_word_count_counts_link_text_only(self) -> None:
        assert word_count("Source: [Example Wire](https://example.com/a-b-c)") == 3
