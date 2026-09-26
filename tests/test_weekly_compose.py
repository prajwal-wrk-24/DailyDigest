"""Weekly Digest composition, figure lines, rendering and artefacts."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from daily_digest.models import new_digest_id
from daily_digest.models.digest import DigestStatus, ReleaseFigureView
from daily_digest.models.enums import DigestType, ReleaseKind
from daily_digest.models.weekly import (
    WEEKLY_LOW_NEWS_TEXT,
    ExpectationView,
    WeeklyDigest,
    WeeklyDigestInput,
    WeeklyReleaseContext,
    WeeklyReleaseStage,
    WeeklySection,
)
from daily_digest.reporting.artifacts import write_weekly_artifacts
from daily_digest.reporting.render import word_count
from daily_digest.reporting.weekly_compose import (
    compose_weekly_digest,
    empty_week_digest,
    generate_weekly_digest,
    weekly_figure_lines,
)
from daily_digest.reporting.weekly_render import period_heading, render_weekly_markdown
from daily_digest.reporting.weekly_schema import WeeklyDigestDraft
from daily_digest.reporting.writer import DraftValidationError
from tests.factories_weekly import (
    label_key_ref,
    weekly_draft_for,
    weekly_limits,
    weekly_packet,
)

NOW = datetime(2026, 9, 27, 6, 0, tzinfo=UTC)


def _compose(packet: WeeklyDigestInput, draft: WeeklyDigestDraft) -> WeeklyDigest:
    return compose_weekly_digest(
        packet, draft, limits=weekly_limits(), digest_id=new_digest_id(), generated_at=NOW
    )


def _figure(
    value: float, previous: float | None = None, period: str | None = None
) -> ReleaseFigureView:
    return ReleaseFigureView(
        measure="real-growth-yoy-pct",
        label="Real GDP growth, year on year",
        unit="percent",
        value=value,
        previous_value=previous,
        previous_period=period,
    )


def _stage(
    kind: ReleaseKind, issuer: str, value: float, *, week: bool, **figure: object
) -> WeeklyReleaseStage:
    return WeeklyReleaseStage(
        kind=kind,
        issuer_id=issuer.lower(),
        issuer_name=issuer,
        recorded_on=date(2026, 9, 22) if week else date(2026, 4, 1),
        in_window=week,
        figures=(_figure(value, **figure),),  # type: ignore[arg-type]
    )


def _release(
    *stages: WeeklyReleaseStage, expectations: tuple[ExpectationView, ...] = ()
) -> WeeklyReleaseContext:
    return WeeklyReleaseContext(
        indicator_id="uae-gdp",
        indicator_name="UAE GDP",
        geography="United Arab Emirates",
        reference_period="2026",
        stages=stages,
        expectations=expectations,
    )


class TestFigureLines:
    def test_a_revised_forecast_states_the_previous_and_original(self) -> None:
        release = _release(
            _stage(ReleaseKind.FORECAST, "IMF", 4.0, week=False),
            _stage(ReleaseKind.FORECAST, "World Bank", 3.9, week=False),
            _stage(ReleaseKind.FORECAST, "IMF", 4.2, week=False),
            _stage(ReleaseKind.FORECAST, "IMF", 4.5, week=True),
        )
        (line,) = weekly_figure_lines(release)
        assert line == (
            "Real GDP growth, year on year: 4.5% (2026, forecast, IMF) · previous forecast: "
            "4.2% · original forecast: 4.0%"
        )

    def test_a_first_forecast_stands_alone(self) -> None:
        (line,) = weekly_figure_lines(_release(_stage(ReleaseKind.FORECAST, "IMF", 4.5, week=True)))
        assert line == "Real GDP growth, year on year: 4.5% (2026, forecast, IMF)"

    def test_an_outturn_states_forecasts_and_the_previous_comparable(self) -> None:
        views = (
            ExpectationView(
                measure="real-growth-yoy-pct",
                label="Real GDP growth, year on year",
                unit="percent",
                issuer_name="IMF",
                original_value=4.5,
                original_recorded_on=date(2026, 4, 1),
                latest_value=4.8,
                latest_recorded_on=date(2026, 9, 21),
            ),
            ExpectationView(
                measure="real-growth-yoy-pct",
                label="Real GDP growth, year on year",
                unit="percent",
                issuer_name="World Bank",
                original_value=4.1,
                original_recorded_on=date(2026, 6, 1),
                latest_value=4.1,
                latest_recorded_on=date(2026, 6, 1),
            ),
        )
        release = _release(
            _stage(ReleaseKind.FORECAST, "IMF", 4.5, week=False),
            _stage(ReleaseKind.ACTUAL, "FCSC", 4.6, week=True, previous=4.0),
            expectations=views,
        )
        (line,) = weekly_figure_lines(release)
        assert line == (
            "Real GDP growth, year on year: 4.6% (2026, official figure, FCSC) · IMF forecast: "
            "4.5% originally, 4.8% latest · World Bank forecast: 4.1% · previous comparable "
            "period: 4.0%"
        )

    def test_the_fixture_macro_lines(self) -> None:
        packet = weekly_packet()
        kuwait = packet.bundle(label_key_ref("full_week", "kuwait-gdp-2025"))
        oman = packet.bundle(label_key_ref("full_week", "oman-gdp-q1"))
        assert kuwait is not None and kuwait.release is not None
        assert oman is not None and oman.release is not None
        assert weekly_figure_lines(kuwait.release) == (
            "Real GDP growth, year on year: 2.7% (2025, official figure, Central Statistical "
            "Bureau) · World Bank forecast: 2.3% · International Monetary Fund forecast: 2.6% "
            "originally, 2.9% latest · 2024: 0.9%",
        )
        assert weekly_figure_lines(oman.release) == (
            "Real GDP growth, year on year: 2.2% (Q1 2026, revised figure, National Centre for "
            "Statistics and Information) · previously published: 1.8% (official figure, "
            "National Centre for Statistics and Information)",
        )


class TestCompose:
    def test_items_carry_python_owned_sections_sources_and_provenance(self) -> None:
        packet = weekly_packet()
        watch = label_key_ref("full_week", "duqm-park")
        refs = [watch, "E16", "E01", "E12"]
        draft = weekly_draft_for(packet, refs)
        bullet = draft.executive_summary[0].model_copy(update={"entry_refs": ("E01", "E12")})
        digest = _compose(
            packet,
            draft.model_copy(update={"executive_summary": (bullet, *draft.executive_summary[1:])}),
        )

        assert digest.status is DigestStatus.PUBLISHED
        assert [i.section for i in digest.items] == [
            WeeklySection.NEW_DEVELOPMENTS,
            WeeklySection.STORY_PROGRESSION,
            WeeklySection.MACRO_TRADE_PULSE,
            WeeklySection.WATCH_AHEAD,
        ]
        gix = digest.items[0]
        bundle = packet.bundle("E01")
        assert bundle is not None
        assert gix.story_id == bundle.story_id
        assert [p.development_id for p in gix.provenance] == list(bundle.development_ids)
        assert gix.milestone_ids == bundle.milestone_ids
        assert gix.sources[0].url.startswith("https://")
        carried = digest.items[-1]
        assert carried.carry_forward is True
        assert carried.last_material_change_on == date(2026, 9, 15)
        assert digest.items[2].figures
        assert digest.executive_summary[0].story_ids == (
            bundle.story_id,
            packet.bundle("E12").story_id,  # type: ignore[union-attr]
        )
        assert {o.entry_ref for o in digest.omitted} == {b.ref for b in packet.bundles} - set(refs)
        assert digest.record.digest_type is DigestType.WEEKLY
        assert digest.record.digest_date == date(2026, 9, 27)
        assert (digest.period_start, digest.period_end) == (date(2026, 9, 20), date(2026, 9, 26))

    def test_an_untracked_story_has_no_story_ids(self) -> None:
        packet = weekly_packet()
        ref = label_key_ref("full_week", "msc-surcharge")
        digest = _compose(packet, weekly_draft_for(packet, [ref]))
        assert digest.items[0].story_id is None
        assert digest.executive_summary[0].story_ids == ()
        assert digest.record.story_ids == ()

    def test_a_broken_draft_composes_nothing(self) -> None:
        packet = weekly_packet()
        with pytest.raises(DraftValidationError):
            _compose(packet, weekly_draft_for(packet, []))

    def test_an_empty_week_is_the_fixed_text_without_a_model(self) -> None:
        packet = weekly_packet("empty_week")
        digest = generate_weekly_digest(
            packet, writer=None, limits=weekly_limits(), digest_id=new_digest_id(), generated_at=NOW
        )
        assert digest.status is DigestStatus.LOW_NEWS
        assert digest.items == ()
        markdown = render_weekly_markdown(digest)
        assert WEEKLY_LOW_NEWS_TEXT in markdown
        assert "## " not in markdown

    def test_an_empty_week_digest_refuses_a_packet_with_stories(self) -> None:
        with pytest.raises(ValueError, match="not an empty week"):
            empty_week_digest(weekly_packet(), digest_id=new_digest_id(), generated_at=NOW)

    def test_stories_without_a_writer_are_refused(self) -> None:
        with pytest.raises(ValueError, match="needs a writer"):
            generate_weekly_digest(
                weekly_packet(),
                writer=None,
                limits=weekly_limits(),
                digest_id=new_digest_id(),
                generated_at=NOW,
            )


class TestRender:
    @pytest.mark.parametrize(
        ("first", "last", "text"),
        [
            (date(2026, 9, 20), date(2026, 9, 26), "20\u201326 September 2026"),
            (date(2026, 9, 28), date(2026, 10, 4), "28 September \u2013 4 October 2026"),
            (date(2026, 12, 29), date(2027, 1, 4), "29 December 2026 \u2013 4 January 2027"),
            (date(2026, 9, 20), date(2026, 9, 20), "20 September 2026"),
        ],
    )
    def test_the_period_heading(self, first: date, last: date, text: str) -> None:
        assert period_heading(first, last) == text

    def test_the_markdown_layout(self) -> None:
        packet = weekly_packet()
        watch = label_key_ref("full_week", "hamad-tender")
        digest = _compose(packet, weekly_draft_for(packet, ["E01", "E04", "E16", watch]))
        markdown = render_weekly_markdown(digest)
        assert markdown.startswith(
            "# Weekly Executive Digest\n20\u201326 September 2026\n\n_Verified developments from "
            "20 September 2026 00:00 to 27 September 2026 00:00 (Asia/Dubai)._\n"
        )
        order = [
            markdown.index(f"## {title}")
            for title in (
                "Executive Summary",
                "New Developments",
                "Macro & Trade Weekly Pulse",
                "Watch Ahead",
            )
        ]
        assert order == sorted(order)
        assert "## Story Progression" not in markdown
        assert "_Carried forward: still developing; last changed 22 September 2026._" in markdown
        assert "- Real GDP growth, year on year: 2.7%" in markdown
        assert "**Why it matters:**" in markdown
        assert "Source: [" in markdown or "Sources: [" in markdown
        assert "evt_" not in markdown and "E01" not in markdown
        assert markdown.endswith("\n") and not markdown.endswith("\n\n")
        assert word_count(markdown) > 0

    def test_several_sources_render_as_links(self) -> None:
        packet = weekly_packet()
        draft = weekly_draft_for(packet, ["E04"])
        item = draft.body_items[0].model_copy(update={"source_refs": ("E04-S1", "E04-S2")})
        digest = _compose(packet, draft.model_copy(update={"body_items": (item,)}))
        assert "Sources: [Mawani](https://" in render_weekly_markdown(digest)


def test_artifacts_are_written_under_the_window_end(tmp_path: Path) -> None:
    packet = weekly_packet("quiet_week")
    digest = _compose(packet, weekly_draft_for(packet))
    markdown = render_weekly_markdown(digest)
    directory = write_weekly_artifacts(
        digest, packet=packet, markdown=markdown, digests_dir=tmp_path
    )
    assert directory == tmp_path / "weekly" / "2026-09-20" / digest.digest_id
    assert {p.name for p in directory.iterdir()} == {
        "weekly_input.json",
        "weekly_digest.json",
        "weekly_digest.md",
    }
    saved = json.loads((directory / "weekly_digest.json").read_text())
    assert saved["status"] == "PUBLISHED"
    assert (directory / "weekly_digest.md").read_text() == markdown
