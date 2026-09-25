"""What is sent to the verification model, and nothing more.

The evidence packet is the model's whole universe (brief section 18): the
candidate, the sources it came from, the targeted verification evidence, at
most a handful of shortlisted prior stories, the event-type definitions and
the materiality guidance of the monitoring domain being verified. Never the
Story Ledger, never previous digests, never the unrelated configuration, never
the project brief.

The prompt is shared by every monitoring domain. What differs by domain
arrives here, as configuration: the guidance and, where a domain has one, its
source hierarchy.

Prior stories are rendered as a summary, not a full ``StoryEvent`` dump: the
verifier needs to recognise whether this is the same development, which takes
the title, date, status, entities and current summary - not the whole
milestone and digest history.
"""

from pathlib import Path

from daily_digest.config.schema import EventTypesConfig, MaterialityGuidance
from daily_digest.models.release import IndicatorRelease
from daily_digest.models.story import StoryEvent, StoryMilestone
from daily_digest.models.verification import EvidencePacket, HistoricalMatch

PROMPT_FILENAME = "verification.md"


def load_instructions(prompts_dir: Path | str) -> str:
    """Read the version-controlled verification prompt."""
    return (Path(prompts_dir) / PROMPT_FILENAME).read_text(encoding="utf-8")


def _format_date(value: object) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else "unknown"


def _figures(release: IndicatorRelease) -> str:
    """A release's figures on one line, previous values only where stated."""
    parts = []
    for figure in release.figures:
        text = f"{figure.measure} = {figure.value:g}"
        if figure.previous_value is not None:
            period = f" for {figure.previous_period}" if figure.previous_period else ""
            text += f" (previous {figure.previous_value:g}{period})"
        parts.append(text)
    return "; ".join(parts) or "none stated"


def _release_line(release: IndicatorRelease) -> str:
    return (
        f"{release.indicator_id} | reference period {release.reference_period} | "
        f"stage {release.kind} | issuer {release.issuer_id} | figures: {_figures(release)}"
    )


def _milestone_line(milestone: StoryMilestone) -> str:
    text = f"{_format_date(milestone.occurred_on)}: {milestone.description}"
    if milestone.release is not None:
        text += (
            f" [{milestone.release.kind} by {milestone.release.issuer_id}: "
            f"{_figures(milestone.release)}]"
        )
    return text


def _story_summary(match: HistoricalMatch) -> str:
    story: StoryEvent = match.story
    reasons = ", ".join(reason.value for reason in match.reasons)
    milestones = "; ".join(_milestone_line(m) for m in story.milestones[-3:])
    # Only a release story gets the line, so every other story's summary is
    # exactly what it was before release stories existed (Milestone 5.7).
    release = (
        [
            f"  release: {story.release_identity.indicator_id} | "
            f"reference period {story.release_identity.reference_period}"
        ]
        if story.release_identity is not None
        else []
    )
    return "\n".join(
        [
            f"- id: {story.event_id}",
            f"  title: {story.canonical_title}",
            f"  event_type: {story.event_type}",
            f"  event_date: {_format_date(story.event_date)}",
            f"  status: {story.current_status}",
            f"  entities: {', '.join(story.entities) or 'none recorded'}",
            f"  corridors: {', '.join(story.corridors) or 'none recorded'}",
            *release,
            f"  current_summary: {story.current_summary}",
            f"  recent_milestones: {milestones or 'none recorded'}",
            f"  shortlisted_because: {reasons}",
        ]
    )


def build_input(
    packet: EvidencePacket,
    *,
    event_types: EventTypesConfig,
    guidance: MaterialityGuidance,
    domain_label: str,
) -> str:
    """Compose one verification call's content.

    Args:
        guidance: the materiality guidance of the monitoring domain being
            verified - only that domain's, never every domain's.
        domain_label: its display name, e.g. ``Shipping & Maritime``.
    """
    candidate = packet.candidate

    definition = event_types.get(candidate.event_type)
    event_type_line = f"{candidate.event_type}"
    if definition is not None:
        event_type_line += f" ({definition.label})"
        if definition.description:
            event_type_line += f" - {definition.description}"

    candidate_sources = "\n".join(
        f"- {source.url}\n"
        f"  publisher: {source.publisher} (tier {source.tier}, {source.source_type})\n"
        f"  title: {source.title}\n"
        f"  published: {_format_date(source.publication_date)}"
        for source in candidate.sources
    )

    verification_evidence = (
        "\n".join(
            f"- {result.url}\n"
            f"  publisher: {result.publisher or 'unknown'}\n"
            f"  title: {result.title}\n"
            f"  published: {_format_date(result.publication_date)}\n"
            f"  snippet: {result.snippet or '(none)'}"
            for result in packet.verification_results
        )
        or "(no additional evidence was retrieved)"
    )

    shortlist = (
        "\n".join(_story_summary(match) for match in packet.shortlist)
        or "(no previously tracked story was plausibly related)"
    )

    guidance_text = "\n".join(
        [
            "Normally reportable:",
            *(f"- {item}" for item in guidance.normally_reportable),
            "",
            "Normally worth tracking:",
            *(f"- {item}" for item in guidance.normally_trackable),
            "",
            "Normally below the intelligence threshold:",
            *(f"- {item}" for item in guidance.normally_below_threshold),
        ]
    )
    # Only a domain that configures a hierarchy gets the section, so a domain
    # without one sees exactly what it saw before the section existed.
    hierarchy = ""
    if guidance.source_hierarchy:
        ranked = "\n".join(
            f"{rank}. {item}" for rank, item in enumerate(guidance.source_hierarchy, start=1)
        )
        hierarchy = (
            f"\n## Source hierarchy ({domain_label}), most authoritative first\n\n{ranked}\n"
        )

    release_line = (
        f"Indicator release: {_release_line(candidate.release)}\n"
        if candidate.release is not None
        else ""
    )

    return (
        "## Candidate under verification\n\n"
        f"Headline: {candidate.headline}\n"
        f"Summary: {candidate.summary}\n"
        f"Event type: {event_type_line}\n"
        f"Publication date of the coverage: {_format_date(candidate.publication_date)}\n"
        f"Extractor's possible event date: {_format_date(candidate.possible_event_date)}\n"
        f"Entities: {', '.join(candidate.entities) or 'none identified'}\n"
        f"Countries: {', '.join(candidate.countries) or 'none identified'}\n"
        f"Corridors: {', '.join(candidate.corridors) or 'none identified'}\n"
        f"{release_line}"
        f"Why it was extracted: {candidate.reason_for_candidate}\n\n"
        "## Sources the candidate came from\n\n"
        f"{candidate_sources}\n\n"
        "## Targeted verification evidence\n\n"
        f"{verification_evidence}\n\n"
        "## Previously tracked stories you may match against\n\n"
        "These are the only story ids you may use. If none of them is the same "
        "underlying development, this is not a match - say so rather than forcing one.\n\n"
        f"{shortlist}\n\n"
        f"## Materiality guidance ({domain_label})\n\n"
        f"{guidance_text}\n"
        f"{hierarchy}"
    )
