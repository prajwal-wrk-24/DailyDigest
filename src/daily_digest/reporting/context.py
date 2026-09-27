"""What is sent to the Daily Digest writer, and nothing more.

The packet's entries are the writer's whole universe: verified, report-eligible
developments, a bounded slice of each story's history, a release story's
stages and exact comparisons, and the approved sources it may cite by
reference. Never raw search results, never an excluded development, never a
URL, never the whole Story Ledger (ADR-0025).

Each entry is rendered as one block, and that block is also the entry's
**support**: every number and date the writer states about the entry must
appear in it (``reporting.grounding``). Reference labels are stripped before
the support is read, so "E03" or "S1" never lends a number to prose. For the
same reason nothing else in a block carries digits that are not facts: source
authority is described in words, not as "tier 1".
"""

import re
from datetime import date
from pathlib import Path
from typing import Final

from daily_digest.config.schema import DailyDigestLimits
from daily_digest.models.digest import (
    SECTION_TITLES,
    DailyDigestInput,
    DigestDevelopment,
    DigestEntry,
    ReleaseContext,
    ReleaseFigureView,
    StoryContext,
)
from daily_digest.models.enums import SourceTier, SourceType, VerificationDecision
from daily_digest.models.release import period_granularity
from daily_digest.reporting.grounding import Support

PROMPT_FILENAME = "daily_executive_digest.md"

_REFS: Final = re.compile(r"\bE\d{2}(?:-S\d+)?\b")

_DECISION_TEXT: Final = {
    VerificationDecision.NEW: "NEW - not previously tracked",
    VerificationDecision.UPDATE: "UPDATE - a material new milestone on a tracked story",
    VerificationDecision.MONITOR: "MONITOR - a credible developing signal, not yet established",
}

DEVELOPING_STATUS: Final = (
    "developing and not yet established. Write it as reported, proposed, under "
    "discussion, expected, being considered or awaiting confirmation - never as "
    "announced, signed, awarded, opened, completed or effective."
)
"""What the writer is told about every MONITOR development (ADR-0026)."""

_QUARTERS: Final = {"Q1": "first", "Q2": "second", "Q3": "third", "Q4": "fourth"}


def load_instructions(prompts_dir: Path | str) -> str:
    """Read the version-controlled Daily Digest writer prompt."""
    return (Path(prompts_dir) / PROMPT_FILENAME).read_text(encoding="utf-8")


def day_text(value: date | None) -> str:
    """``24 September 2026``, or ``unknown``."""
    return f"{value.day} {value:%B %Y}" if value is not None else "unknown"


def number_text(value: float, unit: str = "") -> str:
    """A figure as stated: thousands separated and never rounded. A
    percentage keeps one decimal place ("4.0"), as statistics quote it; any
    other integral value drops its decimal part."""
    if value.is_integer():
        return f"{value:,.1f}" if unit == "percent" else f"{int(value):,}"
    return f"{value:,}"


def period_text(period: str) -> str:
    """A reference period in words, keeping its granularity explicit."""
    kind = period_granularity(period)
    year = period[:4]
    if kind == "year":
        return f"calendar year {year}"
    if kind == "fiscal_year":
        return f"fiscal year {period}"
    suffix = period[5:]
    if kind == "half":
        return f"{'first' if suffix == 'H1' else 'second'} half of {year}"
    if kind == "nine_months":
        return f"first nine months of {year}"
    if kind == "quarter":
        return f"{_QUARTERS[suffix]} quarter of {year}"
    return date(int(year), int(suffix), 1).strftime("%B %Y")


def source_authority(tier: SourceTier, source_type: SourceType) -> str:
    """How authoritative a source is, in words."""
    if tier is SourceTier.TIER_1:
        return "first-party or official"
    if tier is SourceTier.TIER_2:
        return "trade press" if source_type is SourceType.TRADE_PRESS else "established media"
    return "secondary reporting"


def figure_text(figure: ReleaseFigureView) -> str:
    text = f"{figure.label}: {number_text(figure.value, figure.unit)} {figure.unit}"
    if figure.previous_value is not None:
        period = (
            f" for {period_text(figure.previous_period)}"
            if figure.previous_period is not None
            else ""
        )
        previous = number_text(figure.previous_value, figure.unit)
        text += f" (previous comparable value stated: {previous} {figure.unit}{period})"
    return text


def _release_lines(release: ReleaseContext) -> list[str]:
    lines = [
        f"Indicator release: {release.indicator_name} ({release.geography}), reference period "
        f"{period_text(release.reference_period)}",
        f"Reported today: {release.latest_kind}",
        "Release stages on record, oldest first:",
    ]
    for stage in release.stages:
        marker = " [reported today]" if stage.reported_today else ""
        figures = "; ".join(figure_text(f) for f in stage.figures) or "no figures stated"
        lines.append(
            f"- {stage.kind} by {stage.issuer_name}, recorded {day_text(stage.recorded_on)}"
            f"{marker}: {figures}"
        )
    if release.comparisons:
        lines.append(
            "Exact comparisons of today's figure with each institution's latest earlier "
            "forecast (same measure only):"
        )
        lines += [
            f"- {c.label}: {c.outturn_kind} {number_text(c.outturn_value, c.unit)} {c.unit} "
            f"against {c.forecast_issuer_name} forecast {number_text(c.forecast_value, c.unit)} "
            f"{c.unit}: "
            f"{c.result}"
            for c in release.comparisons
        ]
    return lines


def _story_lines(story: StoryContext, *, release: bool) -> list[str]:
    # StoryStatus is never shown: verification does not move it, so a story
    # confirmed or ended today can still read MONITORING. Where the story
    # stands is its verified milestones (ADR-0026, Milestone 8).
    since = "tracked before today" if story.tracked_before_window else "first tracked today"
    lines = [f'Tracked story: "{story.title}" ({since}, since {day_text(story.first_seen_on)})']
    if release or not story.prior_milestones:
        return lines
    hidden = (
        f"; {story.omitted_prior_milestones} earlier milestones not shown"
        if story.omitted_prior_milestones
        else ""
    )
    lines.append(f"Earlier history, oldest first{hidden}:")
    for milestone in story.prior_milestones:
        occurred = (
            f" (occurred {day_text(milestone.occurred_on)})"
            if milestone.occurred_on is not None
            else ""
        )
        developing = (
            " [recorded then as a developing signal, not yet established]"
            if milestone.decision is VerificationDecision.MONITOR
            else ""
        )
        lines.append(
            f"- {day_text(milestone.recorded_on)}{occurred}{developing}: {milestone.description}"
        )
    return lines


def development_lines(development: DigestDevelopment) -> list[str]:
    lines = [
        f"- Decision: {_DECISION_TEXT.get(development.decision, str(development.decision))}",
        f"  Event type: {development.event_type_label}",
        f"  Headline: {development.headline}",
        f"  Summary: {development.summary}",
    ]
    if development.decision is VerificationDecision.MONITOR:
        lines.append(f"  Evidentiary status: {DEVELOPING_STATUS}")
    if development.new_state:
        lines.append(f"  What this development establishes: {development.new_state}")
    if development.previous_state:
        lines.append(f"  State before it: {development.previous_state}")
    lines += [
        f"  Event date: {day_text(development.event_date)}",
        f"  Entities: {', '.join(development.entities) or 'none named'}",
        f"  Geographies: {', '.join(development.geographies) or 'none named'}",
    ]
    if development.corridors:
        lines.append(f"  Corridors: {', '.join(development.corridors)}")
    if development.dpworld_relevance is not None:
        relevance = development.dpworld_relevance
        lines.append(
            f"  Relevance to DP World GCC (verifier's assessment, {relevance.level}): "
            f"{relevance.rationale}"
        )
    if development.reporting_rationale:
        lines.append(f"  Why verification judged it reportable: {development.reporting_rationale}")
    conflicts = "; ".join(development.evidence_conflicts) or "none recorded"
    lines.append(f"  Evidence conflicts: {conflicts}")
    return lines


def entry_block(entry: DigestEntry) -> str:
    """One entry, as the writer sees it."""
    first = entry.developments[0]
    lines = [
        f"### {entry.ref}",
        f"Section: {SECTION_TITLES[entry.section]}",
        f"Monitoring area: {first.monitoring_area}",
    ]
    if entry.story is not None:
        lines += _story_lines(entry.story, release=entry.release is not None)
    else:
        lines.append("Tracked story: none - reportable but not tracked")
    heading = (
        "Today's development:"
        if len(entry.developments) == 1
        else ("Today's developments on this story (report them as one item):")
    )
    lines.append(heading)
    for development in entry.developments:
        lines += development_lines(development)
    if entry.release is not None:
        lines += _release_lines(entry.release)
    lines.append("Sources you may cite, by reference only:")
    for source in entry.sources:
        lines.append(
            f'- {source.ref}: {source.publisher}, "{source.title}" (published '
            f"{day_text(source.publication_date)}; "
            f"{source_authority(source.tier, source.source_type)})"
        )
    return "\n".join(lines)


def block_support(block: str) -> Support:
    """The numbers and dates a block of writer input establishes, with its
    reference labels stripped so "E03" or "S1" never lends a number."""
    return Support.from_texts(_REFS.sub(" ", block))


def entry_support(entry: DigestEntry) -> Support:
    """The numbers and dates the writer may state about ``entry``."""
    return block_support(entry_block(entry))


def build_input(packet: DailyDigestInput, *, limits: DailyDigestLimits) -> str:
    """Compose the writer call's content from the packet's entries only."""
    window = packet.window
    start = window.local(window.start)
    end = window.local(window.end)
    header = [
        "## Digest",
        "",
        f"Digest date: {day_text(packet.digest_date)}",
        f"Reporting window: {day_text(start.date())} {start:%H:%M} to "
        f"{day_text(end.date())} {end:%H:%M} ({window.timezone})",
        f"Eligible entries: {len(packet.entries)}",
        "",
        "## Limits",
        "",
        f"- At most {limits.max_body_items} body items in all, of which at most "
        f"{limits.max_watchlist_items} in the Watchlist.",
        f"- Between one and {limits.max_summary_bullets} Executive Summary bullets, and no "
        "more bullets than body items.",
        f"- Between one and {limits.max_sources_per_item} sources per body item, cited by "
        "reference from that entry's own list.",
        f"- Headline at most {limits.max_headline_words} words; development at most "
        f"{limits.max_development_words} words; why it matters at most "
        f"{limits.max_why_it_matters_words} words; each summary bullet at most "
        f"{limits.max_summary_bullet_words} words.",
        "- Every entry is either a body item or an omitted entry, never both, never neither.",
        "",
        "## Entries",
        "",
        "",
    ]
    return "\n".join(header) + "\n\n".join(entry_block(e) for e in packet.entries) + "\n"
