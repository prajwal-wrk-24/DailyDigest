"""Compose a validated ``WeeklyDigest`` from a packet and a writer's draft.

Python owns everything but the words (ADR-0027): the section of each story
(the packet's routing), section order, source references resolved to URLs,
each item's provenance back to its story, milestones, verification decisions
and evidence, the carry-forward marking, and a release story's figure lines,
rendered from verified facts rather than the writer's prose. A draft is
re-validated before anything is composed from it.

An empty week needs no model: with no candidate story, the digest is the
fixed low-news text.
"""

from collections.abc import Sequence
from datetime import datetime

from daily_digest.config.schema import WeeklyDigestLimits
from daily_digest.models.digest import DigestStatus, ItemProvenance, ItemSource
from daily_digest.models.enums import DigestType, ReleaseKind
from daily_digest.models.operations import DigestRecord, ProviderUsage
from daily_digest.models.weekly import (
    WEEKLY_SECTION_ORDER,
    WeeklyDigest,
    WeeklyDigestInput,
    WeeklyDigestItem,
    WeeklyOmittedEntry,
    WeeklyReleaseContext,
    WeeklyReleaseStage,
    WeeklyStoryBundle,
    WeeklySummaryBullet,
)
from daily_digest.reporting.compose import period_label, value_text
from daily_digest.reporting.weekly_schema import WeeklyDigestDraft
from daily_digest.reporting.weekly_validation import weekly_draft_conflicts
from daily_digest.reporting.weekly_writer import WeeklyDigestWriter
from daily_digest.reporting.writer import DraftValidationError

_KIND_WORDS = {
    ReleaseKind.FORECAST: "forecast",
    ReleaseKind.ESTIMATE: "estimate",
    ReleaseKind.ACTUAL: "official figure",
    ReleaseKind.REVISION: "revised figure",
}


def _value(stage: WeeklyReleaseStage, measure: str) -> float | None:
    figure = next((f for f in stage.figures if f.measure == measure), None)
    return figure.value if figure is not None else None


def weekly_figure_lines(release: WeeklyReleaseContext) -> tuple[str, ...]:
    """One line per measure stated this week, from verified release facts.

    The line leads with the latest stage this week that states the measure,
    then sets beside it only the same measure: for a forecast, that
    institution's previous and original forecasts; for an outturn, each
    institution's original and latest forecast, the figure it replaces, and
    the previous comparable value the source stated. Nothing is calculated.
    """
    stages = release.stages
    measures = list(dict.fromkeys(f.measure for s in stages if s.in_window for f in s.figures))
    lines = []
    for measure in measures:
        index = max(
            i for i, s in enumerate(stages) if s.in_window and _value(s, measure) is not None
        )
        stage = stages[index]
        figure = next(f for f in stage.figures if f.measure == measure)
        unit = figure.unit
        parts = [
            f"{figure.label}: {value_text(figure.value, unit)} "
            f"({period_label(release.reference_period)}, {_KIND_WORDS[stage.kind]}, "
            f"{stage.issuer_name})"
        ]
        earlier = [(s, value) for s in stages[:index] if (value := _value(s, measure)) is not None]
        if stage.kind is ReleaseKind.FORECAST:
            own = [
                (s, v)
                for s, v in earlier
                if s.kind is ReleaseKind.FORECAST and s.issuer_id == stage.issuer_id
            ]
            if own:
                parts.append(f"previous forecast: {value_text(own[-1][1], unit)}")
            if len(own) > 1:
                parts.append(f"original forecast: {value_text(own[0][1], unit)}")
        else:
            for expectation in (e for e in release.expectations if e.measure == measure):
                if expectation.original_value == expectation.latest_value:
                    parts.append(
                        f"{expectation.issuer_name} forecast: "
                        f"{value_text(expectation.latest_value, unit)}"
                    )
                else:
                    parts.append(
                        f"{expectation.issuer_name} forecast: "
                        f"{value_text(expectation.original_value, unit)} originally, "
                        f"{value_text(expectation.latest_value, unit)} latest"
                    )
            outturns = [(s, v) for s, v in earlier if s.kind is not ReleaseKind.FORECAST]
            if outturns:
                previous, value = outturns[-1]
                parts.append(
                    f"previously published: {value_text(value, unit)} "
                    f"({_KIND_WORDS[previous.kind]}, {previous.issuer_name})"
                )
        if figure.previous_value is not None:
            period = (
                period_label(figure.previous_period)
                if figure.previous_period is not None
                else "previous comparable period"
            )
            parts.append(f"{period}: {value_text(figure.previous_value, unit)}")
        lines.append(" · ".join(parts))
    return tuple(lines)


def _provenance(bundle: WeeklyStoryBundle) -> tuple[ItemProvenance, ...]:
    return tuple(
        ItemProvenance(
            development_id=d.development_id,
            story_id=d.story_id,
            milestone_id=d.milestone_id,
            decision=d.decision,
            verified_at=d.verified_at,
            source_urls=d.source_urls,
        )
        for d in bundle.developments
    )


def _record(
    items: Sequence[WeeklyDigestItem],
    *,
    digest_id: str,
    packet: WeeklyDigestInput,
    at: datetime,
) -> DigestRecord:
    story_ids = dict.fromkeys(item.story_id for item in items if item.story_id is not None)
    return DigestRecord(
        digest_id=digest_id,
        digest_type=DigestType.WEEKLY,
        digest_date=packet.digest_date,
        generated_at=at,
        story_ids=tuple(story_ids),
    )


def empty_week_digest(
    packet: WeeklyDigestInput, *, digest_id: str, generated_at: datetime
) -> WeeklyDigest:
    """The deterministic digest of a week with no candidate story. No model."""
    if packet.bundles:
        raise ValueError("a packet with candidate stories is not an empty week")
    first, last = packet.period
    return WeeklyDigest(
        digest_id=digest_id,
        window=packet.window,
        period_start=first,
        period_end=last,
        generated_at=generated_at,
        status=DigestStatus.LOW_NEWS,
        record=_record((), digest_id=digest_id, packet=packet, at=generated_at),
    )


def compose_weekly_digest(
    packet: WeeklyDigestInput,
    draft: WeeklyDigestDraft,
    *,
    limits: WeeklyDigestLimits,
    digest_id: str,
    generated_at: datetime,
    usage: ProviderUsage | None = None,
) -> WeeklyDigest:
    """Compose the published digest from a validated draft.

    Raises:
        DraftValidationError: the draft breaks a rule. Nothing is composed.
    """
    conflicts = weekly_draft_conflicts(draft, packet, limits=limits)
    if conflicts:
        raise DraftValidationError(conflicts)

    bundles = {bundle.ref: bundle for bundle in packet.bundles}
    items = []
    for body in draft.body_items:
        bundle = bundles[body.entry_ref]
        sources = {source.ref: source for source in bundle.sources}
        items.append(
            WeeklyDigestItem(
                entry_ref=bundle.ref,
                section=bundle.section,
                story_id=bundle.story_id,
                headline=body.headline.strip(),
                what_changed=body.what_changed.strip(),
                why_it_matters=body.why_it_matters.strip(),
                figures=weekly_figure_lines(bundle.release) if bundle.release is not None else (),
                sources=tuple(
                    ItemSource(
                        ref=ref,
                        url=sources[ref].url,
                        publisher=sources[ref].publisher,
                        title=sources[ref].title,
                    )
                    for ref in body.source_refs
                ),
                provenance=_provenance(bundle),
                milestone_ids=bundle.milestone_ids,
                lifecycle=bundle.lifecycle,
                carry_forward=bundle.carry_forward,
                last_material_change_on=bundle.last_material_change_on,
                selection_rationale=body.selection_rationale,
            )
        )
    items.sort(key=lambda item: WEEKLY_SECTION_ORDER.index(item.section))

    first, last = packet.period
    return WeeklyDigest(
        digest_id=digest_id,
        window=packet.window,
        period_start=first,
        period_end=last,
        generated_at=generated_at,
        status=DigestStatus.PUBLISHED,
        executive_summary=tuple(
            WeeklySummaryBullet(
                text=bullet.text.strip(),
                entry_refs=bullet.entry_refs,
                story_ids=tuple(
                    story_id
                    for ref in bullet.entry_refs
                    if (story_id := bundles[ref].story_id) is not None
                ),
            )
            for bullet in draft.executive_summary
        ),
        items=tuple(items),
        omitted=tuple(
            WeeklyOmittedEntry(
                entry_ref=omission.entry_ref,
                story_id=bundles[omission.entry_ref].story_id,
                development_ids=bundles[omission.entry_ref].development_ids,
                reason=omission.reason,
            )
            for omission in draft.omitted_entries
        ),
        writer_model=usage.model if usage is not None else None,
        writer_usage=usage,
        record=_record(items, digest_id=digest_id, packet=packet, at=generated_at),
    )


def generate_weekly_digest(
    packet: WeeklyDigestInput,
    *,
    writer: WeeklyDigestWriter | None,
    limits: WeeklyDigestLimits,
    digest_id: str,
    generated_at: datetime,
) -> WeeklyDigest:
    """The whole weekly reporting step for one packet.

    A week with no candidate story is the deterministic low-news digest and
    never calls a model, so ``writer`` may be ``None`` for it.

    Raises:
        ValueError: candidate stories were supplied without a writer.
        DraftValidationError, InvalidPacketError, ProviderError: from the
            writer. Nothing is published on any of them.
    """
    if not packet.bundles:
        return empty_week_digest(packet, digest_id=digest_id, generated_at=generated_at)
    if writer is None:
        raise ValueError("a packet with candidate stories needs a writer")
    draft, usage = writer.write(packet)
    return compose_weekly_digest(
        packet,
        draft,
        limits=limits,
        digest_id=digest_id,
        generated_at=generated_at,
        usage=usage,
    )
