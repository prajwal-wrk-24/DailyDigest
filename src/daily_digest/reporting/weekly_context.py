"""What is sent to the Weekly Digest writer, and nothing more.

The packet's story bundles are the writer's whole universe (ADR-0027): each
story's bounded history before the week, its verified milestones this week,
where it stands at the week's end, the report-eligible developments the item
may report, a release story's stages and forecasts from ``ledger.releases``,
and the approved sources it may cite by reference. Never raw search results,
never an excluded development, never a URL, never the whole Story Ledger, and
never a Daily Digest.

``StoryStatus`` is deliberately not shown: verification does not move it, so
a confirmed or collapsed developing story can still say MONITORING. Where a
story stands is its latest verified milestone (ADR-0026).

Each bundle's block is also its **support**: every number and date the writer
states about the story must appear in it or in the reporting period
(``reporting.grounding``). Counts of what was left out are therefore stated in
words, never digits, so they can never lend a number to prose.
"""

from pathlib import Path
from typing import Final

from daily_digest.config.schema import WeeklyDigestLimits
from daily_digest.models.enums import VerificationDecision
from daily_digest.models.weekly import (
    WEEKLY_SECTION_TITLES,
    StoryLifecycle,
    TimelineMilestone,
    WeeklyDigestInput,
    WeeklyReleaseContext,
    WeeklyStoryBundle,
)
from daily_digest.reporting.context import (
    block_support,
    day_text,
    development_lines,
    figure_text,
    number_text,
    period_text,
    source_authority,
)
from daily_digest.reporting.grounding import Support

WEEKLY_PROMPT_FILENAME: Final = "weekly_executive_digest.md"

_STEP_TEXT: Final = {
    VerificationDecision.NEW: "NEW - established",
    VerificationDecision.UPDATE: "UPDATE - established change",
    VerificationDecision.MONITOR: "MONITOR - developing signal, not yet established",
}

_CONFLICT_RULE: Final = (
    "Do not state a disputed fact as settled: leave it out, or attribute it and say the "
    "sources differ."
)


def load_weekly_instructions(prompts_dir: Path | str) -> str:
    """Read the version-controlled Weekly Digest writer prompt."""
    return (Path(prompts_dir) / WEEKLY_PROMPT_FILENAME).read_text(encoding="utf-8")


def period_line(packet: WeeklyDigestInput) -> str:
    first, last = packet.period
    return f"Reporting period: {day_text(first)} to {day_text(last)}"


def _step(milestone: TimelineMilestone, *, role: str = "") -> str:
    occurred = (
        f" (occurred {day_text(milestone.occurred_on)})"
        if milestone.occurred_on is not None
        else ""
    )
    marks = [_STEP_TEXT[milestone.decision]]
    if role:
        marks.insert(0, role)
    if milestone.in_window:
        marks.append("reportable" if milestone.reportable else "context only")
    elif milestone.reportable:
        marks.append("report-eligible when verified")
    return (
        f"- {day_text(milestone.recorded_on)}{occurred} [{'; '.join(marks)}]: "
        f"{milestone.description}"
    )


def _story_lines(bundle: WeeklyStoryBundle) -> list[str]:
    lines = [f'Story, as first recorded: "{bundle.title}"']
    if bundle.story_id is None:
        lines.append(
            "Tracking: a one-off development verification judged reportable but not worth "
            "tracking; it has no earlier history."
        )
    elif bundle.tracked_before_window:
        lines.append(f"Tracking: tracked since {day_text(bundle.first_seen_on)}, before this week")
    else:
        lines.append(f"Tracking: first seen this week, on {day_text(bundle.first_seen_on)}")
    if bundle.carry_forward:
        lines.append(
            "Carried forward: nothing reportable was verified on this story this week. Its "
            "report-eligible developing signal from before the week is still its latest open "
            f"state; the story last changed on {day_text(bundle.last_material_change_on)}. "
            "Include it only if it still deserves executive attention next week."
        )

    if bundle.prior_milestones:
        lines.append("Where the story stood when the week began, oldest first:")
        for index, milestone in enumerate(bundle.prior_milestones):
            role = ""
            if index == 0 and len(bundle.prior_milestones) > 1:
                role = "origin"
            if index == len(bundle.prior_milestones) - 1:
                role = "state at the start of the week"
            lines.append(_step(milestone, role=role))
        if bundle.omitted_prior_milestones:
            lines.append("(Other earlier milestones are not shown.)")
    if bundle.week_milestones:
        lines.append("Verified milestones this week, oldest first:")
        lines += [_step(m) for m in bundle.week_milestones]
        if bundle.omitted_week_milestones:
            lines.append("(Other intermediate milestones this week are not shown.)")
    else:
        lines.append("Verified milestones this week: none")

    latest = bundle.latest
    if bundle.lifecycle is StoryLifecycle.DEVELOPING:
        state = (
            f"DEVELOPING - the latest verified milestone ({day_text(latest.recorded_on)}) is a "
            "developing signal, not yet established. Write it as reported, proposed, under "
            "discussion or awaiting confirmation - never as settled."
        )
    else:
        state = (
            f"ESTABLISHED - the latest verified milestone ({day_text(latest.recorded_on)}) is "
            f'{latest.decision}: "{latest.description}". '
            "An UPDATE may confirm, advance, delay, cancel or end a story - say which, from "
            "what it establishes."
        )
    lines.append(f"Where the story stands at the end of the week: {state}")
    return lines


def _release_lines(release: WeeklyReleaseContext) -> list[str]:
    lines = [
        f"Indicator release: {release.indicator_name} ({release.geography}), reference period "
        f"{period_text(release.reference_period)}. Another reference period of this "
        "indicator is a different story: never set its figures beside these.",
        "Release stages on record by the end of the week, oldest first:",
    ]
    for stage in release.stages:
        marker = " [this week]" if stage.in_window else ""
        figures = "; ".join(figure_text(f) for f in stage.figures) or "no figures stated"
        lines.append(
            f"- {stage.kind} by {stage.issuer_name}, recorded {day_text(stage.recorded_on)}"
            f"{marker}: {figures}"
        )
    if release.expectations:
        lines.append("Each institution's forecasts before any outturn (same measure only):")
        lines += [
            f"- {e.label}: {e.issuer_name} original forecast "
            f"{number_text(e.original_value, e.unit)} {e.unit} "
            f"(recorded {day_text(e.original_recorded_on)}), latest forecast "
            f"{number_text(e.latest_value, e.unit)} {e.unit} "
            f"(recorded {day_text(e.latest_recorded_on)})"
            for e in release.expectations
        ]
    if release.comparisons:
        lines.append(
            "Exact comparisons of this week's outturn with each institution's latest "
            "forecast (same measure only):"
        )
        lines += [
            f"- {c.label}: {c.outturn_kind} {number_text(c.outturn_value, c.unit)} {c.unit} "
            f"against {c.forecast_issuer_name} forecast {number_text(c.forecast_value, c.unit)} "
            f"{c.unit}: {c.result}"
            for c in release.comparisons
        ]
    return lines


def bundle_block(bundle: WeeklyStoryBundle) -> str:
    """One story bundle, as the writer sees it."""
    lines = [
        f"### {bundle.ref}",
        f"Section: {WEEKLY_SECTION_TITLES[bundle.section]}",
        f"Monitoring area: {bundle.monitoring_area}",
        *_story_lines(bundle),
        (
            "The report-eligible developing signal this item rests on:"
            if bundle.carry_forward
            else "Report-eligible developments this week (what the item reports):"
        ),
    ]
    for development in bundle.developments:
        lines += development_lines(development)
    if bundle.release is not None:
        lines += _release_lines(bundle.release)
    if bundle.evidence_conflicts:
        lines.append(
            "Source conflicts verification recorded: "
            f"{'; '.join(bundle.evidence_conflicts)}. {_CONFLICT_RULE}"
        )
    lines.append("Sources you may cite, by reference only:")
    for source in bundle.sources:
        lines.append(
            f'- {source.ref}: {source.publisher}, "{source.title}" (published '
            f"{day_text(source.publication_date)}; "
            f"{source_authority(source.tier, source.source_type)})"
        )
    return "\n".join(lines)


def bundle_support(packet: WeeklyDigestInput, bundle: WeeklyStoryBundle) -> Support:
    """The numbers and dates the writer may state about ``bundle``: its own
    block and the reporting period, nothing else."""
    return block_support(bundle_block(bundle)).merge(Support.from_texts(period_line(packet)))


def build_weekly_input(packet: WeeklyDigestInput, *, limits: WeeklyDigestLimits) -> str:
    """Compose the writer call's content from the packet's bundles only."""
    window = packet.window
    start = window.local(window.start)
    end = window.local(window.end)
    header = [
        "## Weekly digest",
        "",
        period_line(packet),
        f"Reporting window: {day_text(start.date())} {start:%H:%M} to "
        f"{day_text(end.date())} {end:%H:%M} ({window.timezone})",
        f"Candidate stories: {len(packet.bundles)}",
        "",
        "## Limits",
        "",
        f"- Normally six to ten body stories; at most {limits.max_body_items} in all, of "
        f"which at most {limits.max_watch_ahead_items} in Watch Ahead. Fewer on a quiet week.",
        f"- Between {limits.min_summary_bullets} and {limits.max_summary_bullets} Executive "
        "Summary bullets, never more bullets than body stories.",
        f"- Between one and {limits.max_sources_per_item} sources per body story, cited by "
        "reference from that story's own list.",
        f"- Headline at most {limits.max_headline_words} words; what changed at most "
        f"{limits.max_what_changed_words} words; why it matters at most "
        f"{limits.max_why_it_matters_words} words; each summary bullet at most "
        f"{limits.max_summary_bullet_words} words.",
        "- Every story is either a body item or an omitted story, never both, never neither.",
        "",
        "## Stories",
        "",
        "",
    ]
    return "\n".join(header) + "\n\n".join(bundle_block(b) for b in packet.bundles) + "\n"
