"""Compose a validated ``DailyDigest`` from a packet and a writer's draft.

Python owns everything here: which section an item is in (the packet's
deterministic routing), the order sections appear in, the resolution of source
references into URLs, the provenance of every item, and the figure lines of a
release, which are rendered from verified facts rather than the writer's
prose. A draft is re-validated before anything is composed from it, so a
partially valid digest can never be produced.

A quiet day needs no model: with no eligible entries, the digest is the fixed
low-news text.
"""

import re
from collections.abc import Sequence
from datetime import datetime

from daily_digest.config.schema import DailyDigestLimits
from daily_digest.models.digest import (
    SECTION_ORDER,
    DailyDigest,
    DailyDigestInput,
    DigestEntry,
    DigestItem,
    DigestStatus,
    ItemProvenance,
    ItemSource,
    OmittedEntry,
    ReleaseContext,
    ReleaseStageView,
    SummaryBullet,
)
from daily_digest.models.enums import DigestType, ReleaseKind
from daily_digest.models.operations import DigestRecord, ProviderUsage
from daily_digest.models.release import period_granularity
from daily_digest.reporting.context import number_text
from daily_digest.reporting.schema import DailyDigestDraft
from daily_digest.reporting.validation import draft_conflicts
from daily_digest.reporting.writer import DailyDigestWriter, DraftValidationError

_CURRENCY_UNIT = re.compile(r"^([A-Z]{3}) (.+)$")
_OUTTURNS = frozenset({ReleaseKind.ESTIMATE, ReleaseKind.ACTUAL, ReleaseKind.REVISION})
_KIND_WORDS = {
    ReleaseKind.FORECAST: "forecast",
    ReleaseKind.ESTIMATE: "estimate",
    ReleaseKind.ACTUAL: "official figure",
    ReleaseKind.REVISION: "revised figure",
}


def value_text(value: float, unit: str) -> str:
    """A figure with its configured unit: ``4.2%``, ``AED 1,730.5 billion``."""
    number = number_text(value, unit)
    if unit == "percent":
        return f"{number}%"
    currency = _CURRENCY_UNIT.match(unit)
    if currency is not None:
        return f"{currency.group(1)} {number} {currency.group(2)}"
    return f"{number} {unit}".strip()


def period_label(period: str) -> str:
    """A reference period, briefly: ``2025``, ``Q2 2026``, ``August 2026``."""
    kind = period_granularity(period)
    year = period[:4]
    if kind == "year":
        return year
    if kind == "fiscal_year":
        return f"FY{period}"
    suffix = period[5:]
    if kind == "month":
        return datetime(int(year), int(suffix), 1).strftime("%B %Y")
    return f"{suffix} {year}"


def _earlier(
    stages: Sequence[ReleaseStageView], measure: str, *, kinds: frozenset[ReleaseKind]
) -> tuple[ReleaseStageView, float] | None:
    found = None
    for stage in stages:
        if stage.reported_today or stage.kind not in kinds:
            continue
        figure = next((f for f in stage.figures if f.measure == measure), None)
        if figure is not None:
            found = (stage, figure.value)
    return found


def figure_lines(release: ReleaseContext) -> tuple[str, ...]:
    """One line per figure reported today, from verified release facts only.

    Beside each figure: the latest forecasts ``ledger.releases`` compared it
    with, the earlier forecast or published figure it replaces, and the
    previous comparable value where the source stated one. Only the same
    measure is ever set beside it, so real and nominal, annual and quarterly,
    or year-on-year and quarter-on-quarter figures are never mixed.
    """
    lines = []
    for stage in (s for s in release.stages if s.reported_today):
        for figure in stage.figures:
            parts = [
                f"{figure.label}: {value_text(figure.value, figure.unit)} "
                f"({period_label(release.reference_period)}, {_KIND_WORDS[stage.kind]}, "
                f"{stage.issuer_name})"
            ]
            forecasts = [c for c in release.comparisons if c.measure == figure.measure]
            if forecasts:
                label = "latest forecast" if len(forecasts) == 1 else "latest forecasts"
                listed = ", ".join(
                    f"{value_text(c.forecast_value, c.unit)} ({c.forecast_issuer_name})"
                    for c in forecasts
                )
                parts.append(f"{label}: {listed}")
            if stage.kind is ReleaseKind.FORECAST:
                previous = _earlier(
                    [s for s in release.stages if s.issuer_id == stage.issuer_id],
                    figure.measure,
                    kinds=frozenset({ReleaseKind.FORECAST}),
                )
                if previous is not None:
                    parts.append(
                        f"previous forecast: {value_text(previous[1], figure.unit)} "
                        f"({previous[0].issuer_name})"
                    )
            else:
                previous = _earlier(release.stages, figure.measure, kinds=_OUTTURNS)
                if previous is not None:
                    parts.append(
                        f"previously published: {value_text(previous[1], figure.unit)} "
                        f"({_KIND_WORDS[previous[0].kind]}, {previous[0].issuer_name})"
                    )
            if figure.previous_value is not None:
                period = (
                    period_label(figure.previous_period)
                    if figure.previous_period is not None
                    else "previous comparable period"
                )
                parts.append(f"{period}: {value_text(figure.previous_value, figure.unit)}")
            lines.append(" · ".join(parts))
    return tuple(lines)


def _provenance(entry: DigestEntry) -> tuple[ItemProvenance, ...]:
    return tuple(
        ItemProvenance(
            development_id=d.development_id,
            story_id=d.story_id,
            milestone_id=d.milestone_id,
            decision=d.decision,
            verified_at=d.verified_at,
            source_urls=d.source_urls,
        )
        for d in entry.developments
    )


def _record(
    items: Sequence[DigestItem], *, digest_id: str, packet: DailyDigestInput, at: datetime
) -> DigestRecord:
    story_ids = dict.fromkeys(
        p.story_id for item in items for p in item.provenance if p.story_id is not None
    )
    return DigestRecord(
        digest_id=digest_id,
        digest_type=DigestType.DAILY,
        digest_date=packet.digest_date,
        generated_at=at,
        story_ids=tuple(story_ids),
    )


def low_news_digest(
    packet: DailyDigestInput, *, digest_id: str, generated_at: datetime
) -> DailyDigest:
    """The deterministic digest of a day with no eligible entry. No model."""
    if packet.entries:
        raise ValueError("a packet with eligible entries is not a low-news day")
    return DailyDigest(
        digest_id=digest_id,
        digest_date=packet.digest_date,
        window=packet.window,
        generated_at=generated_at,
        status=DigestStatus.LOW_NEWS,
        record=_record((), digest_id=digest_id, packet=packet, at=generated_at),
    )


def compose_digest(
    packet: DailyDigestInput,
    draft: DailyDigestDraft,
    *,
    limits: DailyDigestLimits,
    digest_id: str,
    generated_at: datetime,
    usage: ProviderUsage | None = None,
) -> DailyDigest:
    """Compose the published digest from a validated draft.

    Raises:
        DraftValidationError: the draft breaks a rule. Nothing is composed.
    """
    conflicts = draft_conflicts(draft, packet, limits=limits)
    if conflicts:
        raise DraftValidationError(conflicts)

    entries = {entry.ref: entry for entry in packet.entries}
    items = []
    for body in draft.body_items:
        entry = entries[body.entry_ref]
        sources = {source.ref: source for source in entry.sources}
        items.append(
            DigestItem(
                entry_ref=entry.ref,
                section=entry.section,
                headline=body.headline.strip(),
                development=body.development.strip(),
                why_it_matters=body.why_it_matters.strip(),
                figures=figure_lines(entry.release) if entry.release is not None else (),
                sources=tuple(
                    ItemSource(
                        ref=ref,
                        url=sources[ref].url,
                        publisher=sources[ref].publisher,
                        title=sources[ref].title,
                    )
                    for ref in body.source_refs
                ),
                provenance=_provenance(entry),
                selection_rationale=body.selection_rationale,
            )
        )
    # Sections in their fixed order; within one, the writer's order.
    items.sort(key=lambda item: SECTION_ORDER.index(item.section))

    return DailyDigest(
        digest_id=digest_id,
        digest_date=packet.digest_date,
        window=packet.window,
        generated_at=generated_at,
        status=DigestStatus.PUBLISHED,
        executive_summary=tuple(
            SummaryBullet(text=bullet.text.strip(), entry_refs=bullet.entry_refs)
            for bullet in draft.executive_summary
        ),
        items=tuple(items),
        omitted=tuple(
            OmittedEntry(
                entry_ref=omission.entry_ref,
                development_ids=entries[omission.entry_ref].development_ids,
                reason=omission.reason,
            )
            for omission in draft.omitted_entries
        ),
        writer_model=usage.model if usage is not None else None,
        writer_usage=usage,
        record=_record(items, digest_id=digest_id, packet=packet, at=generated_at),
    )


def generate_daily_digest(
    packet: DailyDigestInput,
    *,
    writer: DailyDigestWriter | None,
    limits: DailyDigestLimits,
    digest_id: str,
    generated_at: datetime,
) -> DailyDigest:
    """The whole reporting step for one packet.

    A day with no eligible entry is the deterministic low-news digest and
    never calls a model, so ``writer`` may be ``None`` for it.

    Raises:
        ValueError: eligible entries were supplied without a writer.
        DraftValidationError, InvalidPacketError, ProviderError: from the
            writer. Nothing is published on any of them.
    """
    if not packet.entries:
        return low_news_digest(packet, digest_id=digest_id, generated_at=generated_at)
    if writer is None:
        raise ValueError("a packet with eligible entries needs a writer")
    draft, usage = writer.write(packet)
    return compose_digest(
        packet,
        draft,
        limits=limits,
        digest_id=digest_id,
        generated_at=generated_at,
        usage=usage,
    )
