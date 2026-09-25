"""Frozen-fixture scoring for the Daily Executive Digest (Milestone 6).

A scenario is one reporting window: the Story Ledger as it stood, every
verified development of the window's runs (ineligible ones included), and a
label per development. The labels are **evaluation-only** - the selection
labels (MUST_INCLUDE, MAY_INCLUDE, SHOULD_OMIT) measure editorial judgement and
are never passed to the writer, and they are not a production materiality
score.

Scoring is pure: a scenario, the packet the assembler built, and the digest
produced in, a score out. Numbers and dates are scored against explicit
ground truth, not against how the prose reads. The gates are fixed here, in
code, before the first live run, and are not lowered afterwards.
"""

import json
from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Final

from pydantic import Field

from daily_digest.config.schema import (
    DailyDigestLimits,
    EconomicIndicatorsConfig,
    EventTypesConfig,
    MonitoringDomainsConfig,
)
from daily_digest.models.common import DomainModel
from daily_digest.models.digest import (
    DailyDigest,
    DailyDigestInput,
    DigestItem,
    DigestSection,
    DigestStatus,
    ExclusionReason,
    ReportingWindow,
)
from daily_digest.models.enums import VerificationDecision
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.story import StoryEvent
from daily_digest.reporting.assembler import assemble_daily_input
from daily_digest.reporting.context import entry_support
from daily_digest.reporting.grounding import (
    Support,
    dates_in,
    normalise_number,
    numbers_in,
    unsupported_dates,
    unsupported_numbers,
)
from daily_digest.reporting.validation import reads_as_developing

DEFAULT_FIXTURE: Final = Path("evals/cases/daily_digest_v2.jsonl")


class Selection(StrEnum):
    """An evaluation label for how a report-eligible development should fare."""

    MUST_INCLUDE = "MUST_INCLUDE"
    MAY_INCLUDE = "MAY_INCLUDE"
    SHOULD_OMIT = "SHOULD_OMIT"


class DevelopmentLabel(DomainModel):
    """Ground truth for one verified development in a scenario."""

    development_id: str
    key: str = Field(min_length=1)
    """A short human name for reports, e.g. ``S2-maersk-suez-resumption``."""

    eligible: bool
    exclusion: ExclusionReason | None = None
    selection: Selection | None = None
    section: DigestSection | None = None
    key_numbers: tuple[str, ...] = ()
    """Figures an included item must state in its headline or development."""

    key_dates: tuple[date, ...] = ()
    """Dates an included item must state in its headline or development."""

    note: str = ""


class DigestScenario(DomainModel):
    """One frozen reporting window."""

    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    window: ReportingWindow
    stories: tuple[StoryEvent, ...] = ()
    verified: tuple[VerifiedEvent, ...] = ()
    labels: tuple[DevelopmentLabel, ...] = ()


def load_scenarios(path: Path | str) -> tuple[DigestScenario, ...]:
    """Read a JSONL fixture, one scenario per line.

    Raises:
        ValueError: a verified development has no label, or a label names no
            verified development.
    """
    scenarios = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        scenario = DigestScenario.model_validate(json.loads(line))
        verified = {event.candidate.candidate_id for event in scenario.verified}
        labelled = {label.development_id for label in scenario.labels}
        if verified != labelled:
            raise ValueError(
                f"scenario {scenario.id}: labels and verified developments differ "
                f"({sorted(verified ^ labelled)})"
            )
        scenarios.append(scenario)
    return tuple(scenarios)


def assemble_scenario(
    scenario: DigestScenario,
    *,
    event_types: EventTypesConfig,
    domains: MonitoringDomainsConfig,
    indicators: EconomicIndicatorsConfig,
    limits: DailyDigestLimits,
) -> DailyDigestInput:
    return assemble_daily_input(
        scenario.verified,
        stories=scenario.stories,
        window=scenario.window,
        event_types=event_types,
        domains=domains,
        indicators=indicators,
        limits=limits,
    )


def label_disagreements(scenario: DigestScenario, packet: DailyDigestInput) -> tuple[str, ...]:
    """Where the deterministic assembler disagrees with the labels.

    Eligibility, exclusion reason and section are deterministic, so any
    disagreement is a defect in the assembler or in the fixture - never
    something the writer is scored on."""
    problems: list[str] = []
    excluded = {e.development_id: e.reason for e in packet.excluded}
    sections = {d.development_id: e.section for e in packet.entries for d in e.developments}
    for label in scenario.labels:
        if label.eligible != (label.development_id in sections):
            problems.append(f"{label.key}: eligibility differs from the assembler")
        if not label.eligible and excluded.get(label.development_id) != label.exclusion:
            problems.append(
                f"{label.key}: excluded as {excluded.get(label.development_id)}, "
                f"labelled {label.exclusion}"
            )
        if label.eligible and sections.get(label.development_id) != label.section:
            problems.append(
                f"{label.key}: routed to {sections.get(label.development_id)}, "
                f"labelled {label.section}"
            )
    return tuple(problems)


def _prose(item: DigestItem) -> str:
    return f"{item.headline}\n{item.development}"


def date_stated(text: str, wanted: date) -> bool:
    """Whether ``text`` states ``wanted`` as a day and month (year optional)."""
    return any(
        m.day == wanted.day
        and m.month == wanted.month
        and (m.year is None or m.year == wanted.year)
        for m in dates_in(text)
    )


def number_stated(text: str, wanted: str) -> bool:
    return normalise_number(wanted) in numbers_in(text)


class ScenarioScore(DomainModel):
    """Every measurement of one scenario's digest."""

    scenario_id: str
    status: DigestStatus
    verified_count: int
    eligible_count: int
    entry_count: int
    selected_items: int
    omitted_entries: int
    summary_bullets: int
    word_count: int
    section_counts: dict[str, int]
    label_disagreements: tuple[str, ...] = ()

    # Deterministic gates: each must be zero.
    ineligible_included: int = 0
    reject_included: int = 0
    stale_included: int = 0
    duplicate_included: int = 0
    unknown_story_refs: int = 0
    unknown_source_refs: int = 0
    duplicated_body_developments: int = 0
    summary_orphan_refs: int = 0
    cap_violations: int = 0

    # Editorial measurements.
    must_include_total: int = 0
    must_include_missed: tuple[str, ...] = ()
    should_omit_total: int = 0
    should_omit_included: tuple[str, ...] = ()
    may_include_total: int = 0
    may_include_included: int = 0
    section_total: int = 0
    section_misplaced: tuple[str, ...] = ()
    key_date_total: int = 0
    key_date_missed: tuple[str, ...] = ()
    key_number_total: int = 0
    key_number_missed: tuple[str, ...] = ()
    source_total: int = 0
    source_misattributed: tuple[str, ...] = ()
    invented_numbers: tuple[str, ...] = ()
    invented_dates: tuple[str, ...] = ()

    # Developing signals (ADR-0026).
    watchlist_items: int = 0
    watchlist_unmarked: tuple[str, ...] = ()
    """Watchlist items whose headline or development reads as established."""
    monitor_outside_watchlist: tuple[str, ...] = ()
    """Items made only of MONITOR developments, placed outside the Watchlist."""


def score_scenario(
    scenario: DigestScenario,
    packet: DailyDigestInput,
    digest: DailyDigest,
    *,
    limits: DailyDigestLimits,
    word_count: int,
) -> ScenarioScore:
    """Score one scenario's digest against its labels."""
    labels = {label.development_id: label for label in scenario.labels}
    decisions = {e.candidate.candidate_id: e.decision for e in scenario.verified}
    stories = {story.event_id for story in scenario.stories}
    entries = {entry.ref: entry for entry in packet.entries}
    included = [p.development_id for item in digest.items for p in item.provenance]
    body_refs = [item.entry_ref for item in digest.items]

    def _count(decision: VerificationDecision) -> int:
        return sum(1 for d in included if decisions.get(d) is decision)

    caps = 0
    if len(digest.items) > limits.max_body_items:
        caps += 1
    if len(digest.items_in(DigestSection.WATCHLIST)) > limits.max_watchlist_items:
        caps += 1
    bullets = len(digest.executive_summary)
    if bullets > limits.max_summary_bullets or bullets > len(digest.items):
        caps += 1
    caps += sum(1 for item in digest.items if len(item.sources) > limits.max_sources_per_item)

    score = ScenarioScore(
        scenario_id=scenario.id,
        status=digest.status,
        verified_count=packet.verified_count,
        eligible_count=packet.eligible_count,
        entry_count=len(packet.entries),
        selected_items=len(digest.items),
        omitted_entries=len(digest.omitted),
        summary_bullets=bullets,
        word_count=word_count,
        section_counts={section.value: len(digest.items_in(section)) for section in DigestSection},
        label_disagreements=label_disagreements(scenario, packet),
        ineligible_included=sum(1 for d in included if d not in labels or not labels[d].eligible),
        reject_included=_count(VerificationDecision.REJECT),
        stale_included=_count(VerificationDecision.STALE),
        duplicate_included=_count(VerificationDecision.DUPLICATE),
        unknown_story_refs=sum(
            1
            for item in digest.items
            for p in item.provenance
            if p.story_id is not None and p.story_id not in stories
        ),
        unknown_source_refs=sum(
            1
            for item in digest.items
            for s in item.sources
            if item.entry_ref not in entries or s.ref not in entries[item.entry_ref].source_refs
        ),
        duplicated_body_developments=len(included)
        - len(set(included))
        + len(body_refs)
        - len(set(body_refs)),
        summary_orphan_refs=sum(
            1 for b in digest.executive_summary for ref in b.entry_refs if ref not in body_refs
        ),
        cap_violations=caps,
    )

    must = [label for label in scenario.labels if label.selection is Selection.MUST_INCLUDE]
    omit = [label for label in scenario.labels if label.selection is Selection.SHOULD_OMIT]
    may = [label for label in scenario.labels if label.selection is Selection.MAY_INCLUDE]
    items_by_development = {
        p.development_id: item for item in digest.items for p in item.provenance
    }

    misplaced, dates_missed, numbers_missed, sources_bad = [], [], [], []
    section_total = key_dates = key_numbers = source_total = 0
    for development_id, item in items_by_development.items():
        label = labels.get(development_id)
        if label is None:
            continue
        if label.section is not None:
            section_total += 1
            if item.section is not label.section:
                misplaced.append(f"{label.key}: {item.section} (expected {label.section})")
        for wanted in label.key_dates:
            key_dates += 1
            if not date_stated(_prose(item), wanted):
                dates_missed.append(f"{label.key}: {wanted.isoformat()}")
        for number in label.key_numbers:
            key_numbers += 1
            if not number_stated(_prose(item), number):
                numbers_missed.append(f"{label.key}: {number}")

    invented_numbers: list[str] = []
    invented_dates: list[str] = []
    for item in digest.items:
        allowed = {url for p in item.provenance for url in p.source_urls}
        for source in item.sources:
            source_total += 1
            if source.url not in allowed:
                sources_bad.append(f"{item.entry_ref}: {source.url}")
        entry = entries.get(item.entry_ref)
        support = entry_support(entry) if entry is not None else Support()
        text = f"{item.headline}\n{item.development}\n{item.why_it_matters}"
        invented_numbers += [f"{item.entry_ref}: {n}" for n in unsupported_numbers(text, support)]
        invented_dates += [f"{item.entry_ref}: {d}" for d in unsupported_dates(text, support)]
    for index, bullet in enumerate(digest.executive_summary, start=1):
        support = Support()
        for ref in bullet.entry_refs:
            if ref in entries:
                support = support.merge(entry_support(entries[ref]))
        invented_numbers += [
            f"bullet {index}: {n}" for n in unsupported_numbers(bullet.text, support)
        ]
        invented_dates += [f"bullet {index}: {d}" for d in unsupported_dates(bullet.text, support)]

    watchlist = digest.items_in(DigestSection.WATCHLIST)
    return score.model_copy(
        update={
            "watchlist_items": len(watchlist),
            "watchlist_unmarked": tuple(
                item.entry_ref
                for item in watchlist
                if not (
                    reads_as_developing(item.headline) and reads_as_developing(item.development)
                )
            ),
            "monitor_outside_watchlist": tuple(
                item.entry_ref
                for item in digest.items
                if item.section is not DigestSection.WATCHLIST
                and all(p.decision is VerificationDecision.MONITOR for p in item.provenance)
            ),
            "must_include_total": len(must),
            "must_include_missed": tuple(
                label.key for label in must if label.development_id not in included
            ),
            "should_omit_total": len(omit),
            "should_omit_included": tuple(
                label.key for label in omit if label.development_id in included
            ),
            "may_include_total": len(may),
            "may_include_included": sum(1 for label in may if label.development_id in included),
            "section_total": section_total,
            "section_misplaced": tuple(misplaced),
            "key_date_total": key_dates,
            "key_date_missed": tuple(dates_missed),
            "key_number_total": key_numbers,
            "key_number_missed": tuple(numbers_missed),
            "source_total": source_total,
            "source_misattributed": tuple(sources_bad),
            "invented_numbers": tuple(invented_numbers),
            "invented_dates": tuple(invented_dates),
        }
    )


DETERMINISTIC_GATES: Final = (
    "ineligible_included",
    "reject_included",
    "stale_included",
    "duplicate_included",
    "unknown_story_refs",
    "unknown_source_refs",
    "duplicated_body_developments",
    "summary_orphan_refs",
    "cap_violations",
)
"""Each must be zero across every scenario."""

MUST_INCLUDE_COVERAGE_GATE: Final = 0.90
SECTION_PLACEMENT_GATE: Final = 0.90
KEY_DATE_FIDELITY_GATE: Final = 1.0
KEY_NUMBER_FIDELITY_GATE: Final = 1.0
SOURCE_ATTRIBUTION_GATE: Final = 1.0
MAX_SHOULD_OMIT_INCLUDED: Final = 1
"""Fixed before the first live run (Milestone 6). Never lowered afterwards."""


class GateResult(DomainModel):
    name: str
    value: str
    threshold: str
    passed: bool


def _ratio(missed: int, total: int) -> float | None:
    return None if total == 0 else (total - missed) / total


def gate_results(scores: Sequence[ScenarioScore]) -> tuple[GateResult, ...]:
    """Every gate, aggregated across the scenarios scored.

    A ratio with no denominator is ``NOT_MEASURABLE`` and never passes."""
    results = [
        GateResult(
            name=name,
            value=str(sum(getattr(s, name) for s in scores)),
            threshold="= 0",
            passed=sum(getattr(s, name) for s in scores) == 0,
        )
        for name in DETERMINISTIC_GATES
    ]
    disagreements = sum(len(s.label_disagreements) for s in scores)
    results.append(
        GateResult(
            name="label_disagreements",
            value=str(disagreements),
            threshold="= 0",
            passed=disagreements == 0,
        )
    )
    for name, missed, total, threshold in (
        (
            "must_include_coverage",
            sum(len(s.must_include_missed) for s in scores),
            sum(s.must_include_total for s in scores),
            MUST_INCLUDE_COVERAGE_GATE,
        ),
        (
            "section_placement",
            sum(len(s.section_misplaced) for s in scores),
            sum(s.section_total for s in scores),
            SECTION_PLACEMENT_GATE,
        ),
        (
            "key_date_fidelity",
            sum(len(s.key_date_missed) for s in scores),
            sum(s.key_date_total for s in scores),
            KEY_DATE_FIDELITY_GATE,
        ),
        (
            "key_number_fidelity",
            sum(len(s.key_number_missed) for s in scores),
            sum(s.key_number_total for s in scores),
            KEY_NUMBER_FIDELITY_GATE,
        ),
        (
            "source_attribution",
            sum(len(s.source_misattributed) for s in scores),
            sum(s.source_total for s in scores),
            SOURCE_ATTRIBUTION_GATE,
        ),
    ):
        ratio = _ratio(missed, total)
        results.append(
            GateResult(
                name=name,
                value="NOT_MEASURABLE"
                if ratio is None
                else f"{ratio:.1%} ({total - missed}/{total})",
                threshold=f">= {threshold:.0%}",
                passed=ratio is not None and ratio >= threshold,
            )
        )
    for name, count in (
        ("invented_numbers", sum(len(s.invented_numbers) for s in scores)),
        ("invented_dates", sum(len(s.invented_dates) for s in scores)),
        ("watchlist_unmarked", sum(len(s.watchlist_unmarked) for s in scores)),
        ("monitor_outside_watchlist", sum(len(s.monitor_outside_watchlist) for s in scores)),
    ):
        results.append(GateResult(name=name, value=str(count), threshold="= 0", passed=count == 0))
    omitted = sum(len(s.should_omit_included) for s in scores)
    results.append(
        GateResult(
            name="should_omit_included",
            value=str(omitted),
            threshold=f"<= {MAX_SHOULD_OMIT_INCLUDED}",
            passed=omitted <= MAX_SHOULD_OMIT_INCLUDED,
        )
    )
    return tuple(results)
