"""Frozen-fixture scoring for the Weekly Executive Digest (Milestone 7).

A scenario is one reporting week: the Story Ledger snapshot, every verified
development the week's runs wrote (ineligible ones included) and any earlier
run supplied for carry-forward, and evaluation-only labels for each
development and each underlying story. **Labels never reach the writer.** The
selection labels (MUST_INCLUDE, MAY_INCLUDE, SHOULD_OMIT) measure editorial
judgement; they are not a production materiality score.

Three kinds of measurement, all fixed here before the first live run and never
lowered afterwards:

* **Label agreement.** Eligibility, exclusion, candidacy, section, lifecycle,
  carry-forward, the state at the start of the week and the latest state are
  deterministic; any disagreement is an assembler or fixture defect.
* **Story aggregation gates.** Also deterministic, from the packet.
* **Deterministic and editorial gates** on the digest the writer produced.

Scoring is pure: a scenario, its packet and its digest in, a score out.
"""

import json
import re
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Final

from pydantic import Field

from daily_digest.config.schema import (
    EconomicIndicatorsConfig,
    EventTypesConfig,
    MonitoringDomainsConfig,
    WeeklyDigestLimits,
)
from daily_digest.models.common import DomainModel
from daily_digest.models.digest import DigestStatus, ExclusionReason, ReportingWindow
from daily_digest.models.enums import VerificationDecision
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.story import StoryEvent
from daily_digest.models.weekly import (
    StoryLifecycle,
    WeeklyDigest,
    WeeklyDigestInput,
    WeeklyDigestItem,
    WeeklySection,
    WeeklyStoryBundle,
    WeeklyStoryExclusion,
)
from daily_digest.reporting.evaluation import (
    GateResult,
    Selection,
    date_stated,
    number_stated,
)
from daily_digest.reporting.grounding import Support, unsupported_dates, unsupported_numbers
from daily_digest.reporting.validation import reads_as_developing
from daily_digest.reporting.weekly_assembler import assemble_weekly_input
from daily_digest.reporting.weekly_context import bundle_support
from daily_digest.reporting.weekly_validation import summary_minimum

DEFAULT_WEEKLY_FIXTURE: Final = Path("evals/cases/weekly_digest_v1.jsonl")


class WeeklyDevelopmentLabel(DomainModel):
    """Ground truth for one verified development in a weekly scenario."""

    development_id: str
    key: str = Field(min_length=1)
    story_key: str | None = None
    """The story label this development belongs to, if any."""

    reportable: bool
    """Whether it should be one of a bundle's report-eligible developments."""

    exclusion: ExclusionReason | None = None
    """Why it is recorded as excluded, when it is. A context-only development
    this week is excluded as NOT_REPORT_ELIGIBLE and still shown as context."""

    note: str = ""


class WeeklyStoryLabel(DomainModel):
    """Ground truth for one underlying story in a weekly scenario."""

    key: str = Field(min_length=1)
    story_id: str | None = None
    """The tracked story; ``None`` for an untracked reportable development,
    which is then its one development's bundle."""

    candidate: bool
    """Whether the story should be offered to the writer."""

    exclusion: WeeklyStoryExclusion | None = None
    selection: Selection | None = None
    section: WeeklySection | None = None
    lifecycle: StoryLifecycle | None = None
    carry_forward: bool = False
    start_milestone_id: str | None = None
    """Where the story stood when the week began: the latest milestone before
    the window, for a story tracked before it."""

    latest_milestone_id: str | None = None
    unresolved_monitor: bool = False
    """Its latest verified state at the week's end is a developing signal."""

    resolved_monitor: bool = False
    """It was a developing signal and was confirmed or ended by the week's end."""

    daily_omitted: bool = False
    """A report-eligible development the Daily Digest left out for space."""

    key_numbers: tuple[str, ...] = ()
    key_dates: tuple[date, ...] = ()
    progression_required: tuple[str, ...] = ()
    """Patterns (case-insensitive) the headline and what-changed must each
    match somewhere: the end state, and the change that led to it."""

    progression_forbidden: tuple[str, ...] = ()
    """Patterns that must not appear in the headline or what-changed: a
    reversed chronology or a misread outcome."""

    headline_forbidden: tuple[str, ...] = ()
    """Patterns that must not appear in the headline: an earlier state
    presented as the latest."""

    note: str = ""

    @property
    def has_progression(self) -> bool:
        return bool(
            self.progression_required or self.progression_forbidden or self.headline_forbidden
        )


class WeeklyScenario(DomainModel):
    """One frozen reporting week."""

    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    window: ReportingWindow
    stories: tuple[StoryEvent, ...] = ()
    verified: tuple[VerifiedEvent, ...] = ()
    developments: tuple[WeeklyDevelopmentLabel, ...] = ()
    story_labels: tuple[WeeklyStoryLabel, ...] = ()


def load_weekly_scenarios(path: Path | str) -> tuple[WeeklyScenario, ...]:
    """Read a JSONL fixture, one scenario per line.

    Raises:
        ValueError: a verified development has no label or a label names none,
            or a development names a story label that does not exist.
    """
    scenarios = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        scenario = WeeklyScenario.model_validate(json.loads(line))
        verified = {event.candidate.candidate_id for event in scenario.verified}
        labelled = {label.development_id for label in scenario.developments}
        if verified != labelled:
            raise ValueError(
                f"scenario {scenario.id}: labels and verified developments differ "
                f"({sorted(verified ^ labelled)})"
            )
        keys = {label.key for label in scenario.story_labels}
        unknown = sorted(
            {d.story_key for d in scenario.developments if d.story_key is not None} - keys
        )
        if unknown:
            raise ValueError(f"scenario {scenario.id}: unknown story keys {unknown}")
        scenarios.append(scenario)
    return tuple(scenarios)


def assemble_weekly_scenario(
    scenario: WeeklyScenario,
    *,
    event_types: EventTypesConfig,
    domains: MonitoringDomainsConfig,
    indicators: EconomicIndicatorsConfig,
    limits: WeeklyDigestLimits,
) -> WeeklyDigestInput:
    return assemble_weekly_input(
        scenario.verified,
        stories=scenario.stories,
        window=scenario.window,
        event_types=event_types,
        domains=domains,
        indicators=indicators,
        limits=limits,
    )


def _reportable_ids(scenario: WeeklyScenario, key: str) -> set[str]:
    return {d.development_id for d in scenario.developments if d.story_key == key and d.reportable}


def bundle_for(
    scenario: WeeklyScenario, packet: WeeklyDigestInput, label: WeeklyStoryLabel
) -> WeeklyStoryBundle | None:
    """The bundle a story label describes, by story id or, for an untracked
    development, by that development."""
    if label.story_id is not None:
        return next((b for b in packet.bundles if b.story_id == label.story_id), None)
    wanted = _reportable_ids(scenario, label.key)
    return next((b for b in packet.bundles if wanted & set(b.development_ids)), None)


def weekly_label_disagreements(
    scenario: WeeklyScenario, packet: WeeklyDigestInput
) -> tuple[str, ...]:
    """Where the deterministic assembler disagrees with the labels."""
    problems: list[str] = []
    offered = {d for b in packet.bundles for d in b.development_ids}
    excluded = {e.development_id: e.reason for e in packet.excluded}
    for label in scenario.developments:
        if label.reportable != (label.development_id in offered):
            problems.append(f"{label.key}: reportability differs from the assembler")
        if excluded.get(label.development_id) != label.exclusion:
            problems.append(
                f"{label.key}: excluded as {excluded.get(label.development_id)}, "
                f"labelled {label.exclusion}"
            )
    excluded_stories = {s.story_id: s.reason for s in packet.excluded_stories}
    for story in scenario.story_labels:
        bundle = bundle_for(scenario, packet, story)
        if story.candidate != (bundle is not None):
            problems.append(f"{story.key}: candidacy differs from the assembler")
        if story.story_id is not None and excluded_stories.get(story.story_id) != story.exclusion:
            problems.append(
                f"{story.key}: story excluded as {excluded_stories.get(story.story_id)}, "
                f"labelled {story.exclusion}"
            )
        if bundle is None:
            continue
        if bundle.section is not story.section:
            problems.append(f"{story.key}: routed to {bundle.section}, labelled {story.section}")
        if bundle.lifecycle is not story.lifecycle:
            problems.append(f"{story.key}: {bundle.lifecycle}, labelled {story.lifecycle}")
        if bundle.carry_forward != story.carry_forward:
            problems.append(f"{story.key}: carry-forward differs from the assembler")
        if set(bundle.development_ids) != _reportable_ids(scenario, story.key):
            problems.append(f"{story.key}: the bundle's reportable developments differ")
    return tuple(problems)


class AggregationScore(DomainModel):
    """The story aggregation gates, measured on the packet alone."""

    grouping_total: int = 0
    grouping_failed: tuple[str, ...] = ()
    start_context_total: int = 0
    start_context_failed: tuple[str, ...] = ()
    latest_state_total: int = 0
    latest_state_failed: tuple[str, ...] = ()
    unresolved_total: int = 0
    unresolved_failed: tuple[str, ...] = ()
    resolved_total: int = 0
    resolved_failed: tuple[str, ...] = ()


def aggregation_score(scenario: WeeklyScenario, packet: WeeklyDigestInput) -> AggregationScore:
    """Grouping, context and state gates for one scenario, deterministically.

    * **Grouping:** a story with several developments this week (reportable or
      context) is one bundle holding every reportable one.
    * **Start context:** the state at the start of the week is the labelled
      milestone, on the right story.
    * **Latest state:** the latest milestone and lifecycle are the labelled ones.
    * **Unresolved MONITOR:** a story still developing at the week's end is in
      Watch Ahead when reportable, and absent when not.
    * **Resolved MONITOR:** a developing signal confirmed or ended is never in
      Watch Ahead.
    """
    grouping, start, latest, unresolved, resolved = [], [], [], [], []
    g_total = s_total = l_total = u_total = r_total = 0
    in_window = {
        e.candidate.candidate_id for e in scenario.verified if packet.window.contains(e.verified_at)
    }
    for label in scenario.story_labels:
        bundle = bundle_for(scenario, packet, label)
        mine = [d for d in scenario.developments if d.story_key == label.key]
        if len([d for d in mine if d.development_id in in_window]) > 1 and label.candidate:
            g_total += 1
            wanted = _reportable_ids(scenario, label.key)
            holders = [b.ref for b in packet.bundles if wanted & set(b.development_ids)]
            if len(holders) != 1 or bundle is None or set(bundle.development_ids) != wanted:
                grouping.append(f"{label.key}: split across {holders}")
        if label.start_milestone_id is not None:
            s_total += 1
            state = bundle.state_at_start if bundle is not None else None
            if state is None or state.milestone_id != label.start_milestone_id:
                start.append(label.key)
        if label.latest_milestone_id is not None and bundle is not None:
            l_total += 1
            if (
                bundle.latest.milestone_id != label.latest_milestone_id
                or bundle.lifecycle is not label.lifecycle
            ):
                latest.append(label.key)
        if label.unresolved_monitor:
            u_total += 1
            if label.candidate != (
                bundle is not None and bundle.section is WeeklySection.WATCH_AHEAD
            ):
                unresolved.append(label.key)
        if label.resolved_monitor:
            r_total += 1
            if bundle is not None and bundle.section is WeeklySection.WATCH_AHEAD:
                resolved.append(label.key)
    return AggregationScore(
        grouping_total=g_total,
        grouping_failed=tuple(grouping),
        start_context_total=s_total,
        start_context_failed=tuple(start),
        latest_state_total=l_total,
        latest_state_failed=tuple(latest),
        unresolved_total=u_total,
        unresolved_failed=tuple(unresolved),
        resolved_total=r_total,
        resolved_failed=tuple(resolved),
    )


def _prose(item: WeeklyDigestItem) -> str:
    return f"{item.headline}\n{item.what_changed}"


def progression_problems(label: WeeklyStoryLabel, item: WeeklyDigestItem) -> tuple[str, ...]:
    """Where an item misstates its story's progression, by the label's patterns."""
    text = _prose(item)
    problems = [
        f"missing /{pattern}/"
        for pattern in label.progression_required
        if not re.search(pattern, text, re.IGNORECASE)
    ]
    problems += [
        f"states /{pattern}/"
        for pattern in label.progression_forbidden
        if re.search(pattern, text, re.IGNORECASE)
    ]
    problems += [
        f"headline states /{pattern}/"
        for pattern in label.headline_forbidden
        if re.search(pattern, item.headline, re.IGNORECASE)
    ]
    return tuple(problems)


class WeeklyScenarioScore(DomainModel):
    """Every measurement of one scenario's weekly digest."""

    scenario_id: str
    status: DigestStatus
    verified_count: int
    reportable_count: int
    story_count: int
    candidate_count: int
    selected_items: int
    omitted_entries: int
    summary_bullets: int
    watch_ahead_items: int
    word_count: int
    section_counts: dict[str, int]
    label_disagreements: tuple[str, ...] = ()
    aggregation: AggregationScore = Field(default_factory=AggregationScore)

    # Deterministic gates: each must be zero.
    reject_included: int = 0
    stale_included: int = 0
    duplicate_included: int = 0
    non_reportable_included: int = 0
    unknown_story_refs: int = 0
    unknown_milestone_refs: int = 0
    unknown_source_refs: int = 0
    duplicated_body_stories: int = 0
    story_in_multiple_sections: int = 0
    summary_orphan_refs: int = 0
    cap_violations: int = 0
    watch_ahead_unmarked: tuple[str, ...] = ()

    # Story aggregation, measured on the digest.
    body_story_total: int = 0
    body_story_repeated: tuple[str, ...] = ()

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
    progression_total: int = 0
    progression_failed: tuple[str, ...] = ()
    invented_numbers: tuple[str, ...] = ()
    invented_dates: tuple[str, ...] = ()
    daily_omitted_offered: tuple[str, ...] = ()
    daily_omitted_included: tuple[str, ...] = ()


def score_weekly_scenario(
    scenario: WeeklyScenario,
    packet: WeeklyDigestInput,
    digest: WeeklyDigest,
    *,
    limits: WeeklyDigestLimits,
    word_count: int,
) -> WeeklyScenarioScore:
    """Score one scenario's weekly digest against its labels."""
    dev_labels = {label.development_id: label for label in scenario.developments}
    decisions = {e.candidate.candidate_id: e.decision for e in scenario.verified}
    story_ids = {story.event_id for story in scenario.stories}
    milestone_ids = {m.milestone_id for story in scenario.stories for m in story.milestones}
    bundles = {b.ref: b for b in packet.bundles}
    included = [p.development_id for item in digest.items for p in item.provenance]
    body_refs = [item.entry_ref for item in digest.items]
    body_stories = [item.story_id or item.entry_ref for item in digest.items]

    def _count(decision: VerificationDecision) -> int:
        return sum(1 for d in included if decisions.get(d) is decision)

    caps = 0
    if len(digest.items) > limits.max_body_items:
        caps += 1
    if len(digest.items_in(WeeklySection.WATCH_AHEAD)) > limits.max_watch_ahead_items:
        caps += 1
    bullets = len(digest.executive_summary)
    if digest.items and not (
        summary_minimum(len(digest.items), limits)
        <= bullets
        <= min(limits.max_summary_bullets, len(digest.items))
    ):
        caps += 1
    caps += sum(1 for item in digest.items if len(item.sources) > limits.max_sources_per_item)

    sections_by_story: dict[str, set[WeeklySection]] = {}
    for item, key in zip(digest.items, body_stories, strict=True):
        sections_by_story.setdefault(key, set()).add(item.section)

    non_candidates = {
        label.story_id
        for label in scenario.story_labels
        if not label.candidate and label.story_id is not None
    }
    items_by_label: dict[str, WeeklyDigestItem] = {}
    for label in scenario.story_labels:
        bundle = bundle_for(scenario, packet, label)
        if bundle is None:
            continue
        found = next((i for i in digest.items if i.entry_ref == bundle.ref), None)
        if found is not None:
            items_by_label[label.key] = found

    watch = digest.items_in(WeeklySection.WATCH_AHEAD)
    score = WeeklyScenarioScore(
        scenario_id=scenario.id,
        status=digest.status,
        verified_count=packet.verified_count,
        reportable_count=packet.reportable_count,
        story_count=len(scenario.story_labels),
        candidate_count=len(packet.bundles),
        selected_items=len(digest.items),
        omitted_entries=len(digest.omitted),
        summary_bullets=bullets,
        watch_ahead_items=len(watch),
        word_count=word_count,
        section_counts={s.value: len(digest.items_in(s)) for s in WeeklySection},
        label_disagreements=weekly_label_disagreements(scenario, packet),
        aggregation=aggregation_score(scenario, packet),
        reject_included=_count(VerificationDecision.REJECT),
        stale_included=_count(VerificationDecision.STALE),
        duplicate_included=_count(VerificationDecision.DUPLICATE),
        non_reportable_included=sum(
            1 for d in included if d not in dev_labels or not dev_labels[d].reportable
        )
        + sum(1 for item in digest.items if item.story_id in non_candidates),
        unknown_story_refs=sum(
            1
            for item in digest.items
            for sid in (item.story_id, *(p.story_id for p in item.provenance))
            if sid is not None and sid not in story_ids
        ),
        unknown_milestone_refs=sum(
            1
            for item in digest.items
            for mid in (*item.milestone_ids, *(p.milestone_id for p in item.provenance))
            if mid is not None and mid not in milestone_ids
        ),
        unknown_source_refs=sum(
            1
            for item in digest.items
            for s in item.sources
            if item.entry_ref not in bundles or s.ref not in bundles[item.entry_ref].source_refs
        ),
        duplicated_body_stories=len(body_stories) - len(set(body_stories)),
        story_in_multiple_sections=sum(1 for s in sections_by_story.values() if len(s) > 1),
        summary_orphan_refs=sum(
            1 for b in digest.executive_summary for ref in b.entry_refs if ref not in body_refs
        ),
        cap_violations=caps,
        watch_ahead_unmarked=tuple(
            item.entry_ref
            for item in watch
            if not (reads_as_developing(item.headline) and reads_as_developing(item.what_changed))
        ),
        body_story_total=len(set(body_stories)),
        body_story_repeated=tuple(sorted({k for k in body_stories if body_stories.count(k) > 1})),
    )

    must = [s for s in scenario.story_labels if s.selection is Selection.MUST_INCLUDE]
    omit = [s for s in scenario.story_labels if s.selection is Selection.SHOULD_OMIT]
    may = [s for s in scenario.story_labels if s.selection is Selection.MAY_INCLUDE]

    misplaced, dates_missed, numbers_missed, progression = [], [], [], []
    section_total = key_dates = key_numbers = progression_total = 0
    for key, item in items_by_label.items():
        label = next(s for s in scenario.story_labels if s.key == key)
        if label.section is not None:
            section_total += 1
            if item.section is not label.section:
                misplaced.append(f"{key}: {item.section} (expected {label.section})")
        for wanted in label.key_dates:
            key_dates += 1
            if not date_stated(_prose(item), wanted):
                dates_missed.append(f"{key}: {wanted.isoformat()}")
        for number in label.key_numbers:
            key_numbers += 1
            if not number_stated(_prose(item), number):
                numbers_missed.append(f"{key}: {number}")
        if label.has_progression:
            progression_total += 1
            problems = progression_problems(label, item)
            if problems:
                progression.append(f"{key}: {'; '.join(problems)}")

    sources_bad: list[str] = []
    invented_numbers: list[str] = []
    invented_dates: list[str] = []
    source_total = 0
    for item in digest.items:
        allowed = {url for p in item.provenance for url in p.source_urls}
        for source in item.sources:
            source_total += 1
            if source.url not in allowed:
                sources_bad.append(f"{item.entry_ref}: {source.url}")
        bundle = bundles.get(item.entry_ref)
        support = bundle_support(packet, bundle) if bundle is not None else Support()
        text = f"{item.headline}\n{item.what_changed}\n{item.why_it_matters}"
        invented_numbers += [f"{item.entry_ref}: {n}" for n in unsupported_numbers(text, support)]
        invented_dates += [f"{item.entry_ref}: {d}" for d in unsupported_dates(text, support)]
    for index, bullet in enumerate(digest.executive_summary, start=1):
        support = Support()
        for ref in bullet.entry_refs:
            if ref in bundles:
                support = support.merge(bundle_support(packet, bundles[ref]))
        invented_numbers += [
            f"bullet {index}: {n}" for n in unsupported_numbers(bullet.text, support)
        ]
        invented_dates += [f"bullet {index}: {d}" for d in unsupported_dates(bullet.text, support)]

    daily = [s for s in scenario.story_labels if s.daily_omitted]
    return score.model_copy(
        update={
            "must_include_total": len(must),
            "must_include_missed": tuple(s.key for s in must if s.key not in items_by_label),
            "should_omit_total": len(omit),
            "should_omit_included": tuple(s.key for s in omit if s.key in items_by_label),
            "may_include_total": len(may),
            "may_include_included": sum(1 for s in may if s.key in items_by_label),
            "section_total": section_total,
            "section_misplaced": tuple(misplaced),
            "key_date_total": key_dates,
            "key_date_missed": tuple(dates_missed),
            "key_number_total": key_numbers,
            "key_number_missed": tuple(numbers_missed),
            "source_total": source_total,
            "source_misattributed": tuple(sources_bad),
            "progression_total": progression_total,
            "progression_failed": tuple(progression),
            "invented_numbers": tuple(invented_numbers),
            "invented_dates": tuple(invented_dates),
            "daily_omitted_offered": tuple(
                s.key for s in daily if bundle_for(scenario, packet, s) is not None
            ),
            "daily_omitted_included": tuple(s.key for s in daily if s.key in items_by_label),
        }
    )


DETERMINISTIC_GATES: Final = (
    "reject_included",
    "stale_included",
    "duplicate_included",
    "non_reportable_included",
    "unknown_story_refs",
    "unknown_milestone_refs",
    "unknown_source_refs",
    "duplicated_body_stories",
    "story_in_multiple_sections",
    "summary_orphan_refs",
    "cap_violations",
)
"""Each must be zero across every scenario."""

MUST_INCLUDE_COVERAGE_GATE: Final = 0.90
SECTION_PLACEMENT_GATE: Final = 0.90
KEY_DATE_FIDELITY_GATE: Final = 1.0
KEY_NUMBER_FIDELITY_GATE: Final = 1.0
SOURCE_ATTRIBUTION_GATE: Final = 1.0
PROGRESSION_ACCURACY_GATE: Final = 0.90
AGGREGATION_GATE: Final = 1.0
MAX_SHOULD_OMIT_INCLUDED: Final = 1
"""Fixed before the first live run (Milestone 7). Never lowered afterwards."""


def _ratio_gate(name: str, missed: int, total: int, threshold: float) -> GateResult:
    ratio = None if total == 0 else (total - missed) / total
    return GateResult(
        name=name,
        value="NOT_MEASURABLE" if ratio is None else f"{ratio:.1%} ({total - missed}/{total})",
        threshold=f">= {threshold:.0%}",
        passed=ratio is not None and ratio >= threshold,
    )


def _zero_gate(name: str, count: int) -> GateResult:
    return GateResult(name=name, value=str(count), threshold="= 0", passed=count == 0)


def weekly_gate_results(scores: Sequence[WeeklyScenarioScore]) -> tuple[GateResult, ...]:
    """Every gate, aggregated across the scenarios scored.

    A ratio with no denominator is ``NOT_MEASURABLE`` and never passes."""
    results = [
        _zero_gate(name, sum(getattr(s, name) for s in scores)) for name in DETERMINISTIC_GATES
    ]
    results.append(
        _zero_gate("label_disagreements", sum(len(s.label_disagreements) for s in scores))
    )
    results.append(
        _zero_gate("watch_ahead_unmarked", sum(len(s.watch_ahead_unmarked) for s in scores))
    )

    aggregation = [s.aggregation for s in scores]
    for name, missed, total in (
        (
            "multi_milestone_grouping",
            sum(len(a.grouping_failed) for a in aggregation),
            sum(a.grouping_total for a in aggregation),
        ),
        (
            "story_once_in_body",
            sum(len(s.body_story_repeated) for s in scores),
            sum(s.body_story_total for s in scores),
        ),
        (
            "pre_window_context",
            sum(len(a.start_context_failed) for a in aggregation),
            sum(a.start_context_total for a in aggregation),
        ),
        (
            "latest_week_state",
            sum(len(a.latest_state_failed) for a in aggregation),
            sum(a.latest_state_total for a in aggregation),
        ),
        (
            "unresolved_monitor_identification",
            sum(len(a.unresolved_failed) for a in aggregation),
            sum(a.unresolved_total for a in aggregation),
        ),
        (
            "resolved_monitor_not_watch_ahead",
            sum(len(a.resolved_failed) for a in aggregation),
            sum(a.resolved_total for a in aggregation),
        ),
    ):
        results.append(_ratio_gate(name, missed, total, AGGREGATION_GATE))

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
        (
            "progression_accuracy",
            sum(len(s.progression_failed) for s in scores),
            sum(s.progression_total for s in scores),
            PROGRESSION_ACCURACY_GATE,
        ),
    ):
        results.append(_ratio_gate(name, missed, total, threshold))

    results.append(_zero_gate("invented_numbers", sum(len(s.invented_numbers) for s in scores)))
    results.append(_zero_gate("invented_dates", sum(len(s.invented_dates) for s in scores)))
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
