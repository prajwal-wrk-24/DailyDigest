"""The Milestone 8 acceptance matrix: objective gates over one scenario run.

Every gate is computed from the frozen scenario and the harness trace alone,
and every one is objectively decidable: identity, lifecycle, routing,
eligibility, windows, state, provenance and grounding. **No gate scores
editorial choice** - which valid story a writer selected, length, tone or the
quality of "why it matters" belong to Milestone 9's human review, and a valid
development the writer left out is never a failure here (ADR-0028).

Groups follow the matrix in ``docs/evaluations/milestone_8_end_to_end_validation.md``:

* A - intelligence pipeline;
* B - state;
* C - Daily reporting;
* D - Weekly reporting;
* E - operational behaviour.

A gate with nothing to measure never passes, so a scenario that stopped
exercising a case cannot pass it silently.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Final

from pydantic import Field

from daily_digest.e2e.harness import DigestTrace, ScenarioTrace
from daily_digest.e2e.scenario import FrozenDevelopment, ReleaseStageExpectation, Scenario
from daily_digest.models.common import DomainModel
from daily_digest.models.digest import (
    NOT_REPORTABLE_DECISIONS,
    DailyDigest,
    DailyDigestInput,
    DigestSection,
    DigestStatus,
    ItemProvenance,
    ReportingWindow,
)
from daily_digest.models.enums import ReleaseKind, VerificationDecision
from daily_digest.models.events import CandidateEvent, VerifiedEvent
from daily_digest.models.search import canonical_url
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import HistoricalMatch, LedgerMutationPlan, MutationAction
from daily_digest.models.weekly import (
    WeeklyDigest,
    WeeklyDigestInput,
    WeeklySection,
    WeeklyStoryBundle,
)
from daily_digest.reporting.assembler import approved_sources
from daily_digest.reporting.context import entry_support
from daily_digest.reporting.daily import read_verified
from daily_digest.reporting.grounding import Support, unsupported_dates, unsupported_numbers
from daily_digest.reporting.validation import reads_as_developing
from daily_digest.reporting.weekly_context import bundle_support
from daily_digest.shadow.pipeline import Registries


class GateGroup(StrEnum):
    PIPELINE = "A. Intelligence pipeline"
    STATE = "B. State"
    DAILY = "C. Daily reporting"
    WEEKLY = "D. Weekly reporting"
    OPERATIONAL = "E. Operational"


EXPECTATION_GATES: Final = frozenset(
    {
        "extraction contract: every frozen candidate assembled as frozen",
        "consolidation false merges",
        "consolidation grouping as expected",
        "historical matching: expected story shortlisted",
        "verification: decision per development as expected",
        "mutation plans as expected",
        "unintended duplicate stories",
        "false story merges",
        "lifecycle continuity: milestones, order, status, domain",
        "event dates as established",
        "release stages and sources preserved",
        "CREATE-collision preflight refuses exactly the expected batches",
        "independent CREATEs in one batch all written",
        "idempotent rerun: no mutation",
        "ledger counts after each run",
        "status as expected; LOW_NEWS exactly when nothing is eligible",
        "section routing of every eligible development",
        "exclusions and their reasons",
        "status as expected; LOW_NEWS exactly when no story qualifies",
        "one bundle per story: section, lifecycle, carry-forward, developments",
        "start-of-week and end-of-week state",
    }
)
"""Gates that compare the run with the scenario's expected outcomes.

On replay they are hard gates: the verdicts are frozen, so a miss is a
defect in the Python system, the harness or the fixture. With live models
they measure the models inside the system, and a miss is classified (model
variance within an accepted baseline is not a system failure). Every other
gate is an **invariant**: it must hold whatever any model decided."""


class Gate(DomainModel):
    """One acceptance gate: measured, thresholded, and why it failed if it did."""

    group: GateGroup
    name: str
    measured: int = Field(ge=0)
    """How many cases the gate examined."""

    failures: tuple[str, ...] = ()
    kind: str = "all"
    """``all``: every measured case must pass (a 100% gate).
    ``zero``: the count of failures must be zero (an "= 0" gate)."""

    @property
    def scope(self) -> str:
        return "expectation" if self.name in EXPECTATION_GATES else "invariant"

    @property
    def passed(self) -> bool:
        if self.kind == "zero":
            return not self.failures
        return self.measured > 0 and not self.failures

    @property
    def value(self) -> str:
        if self.kind == "zero":
            return str(len(self.failures))
        ok = self.measured - len(self.failures)
        return "NOT_MEASURABLE" if self.measured == 0 else f"{ok}/{self.measured}"

    @property
    def threshold(self) -> str:
        return "= 0" if self.kind == "zero" else "100%"


@dataclass
class _Collector:
    gates: list[Gate] = field(default_factory=list)

    def all(self, group: GateGroup, name: str, measured: int, failures: Iterable[str]) -> None:
        self.gates.append(Gate(group=group, name=name, measured=measured, failures=tuple(failures)))

    def zero(self, group: GateGroup, name: str, failures: Iterable[str], measured: int = 0) -> None:
        failed = tuple(failures)
        self.gates.append(
            Gate(
                group=group,
                name=name,
                measured=max(measured, len(failed)),
                failures=failed,
                kind="zero",
            )
        )


def _story_by_id(stories: Sequence[StoryEvent]) -> dict[str, StoryEvent]:
    return {s.event_id: s for s in stories}


def _milestone_dev(trace: ScenarioTrace) -> dict[str, str]:
    """Ledger milestone id -> the development whose verdict produced it."""
    return {
        g.milestone_id: g.development
        for run in trace.runs
        for g in run.groups
        if g.milestone_id is not None and g.development is not None
    }


def _dev_milestone(trace: ScenarioTrace) -> dict[str, str]:
    return {dev: mid for mid, dev in _milestone_dev(trace).items()}


# ---------------------------------------------------------------------------
# A. Intelligence pipeline
# ---------------------------------------------------------------------------


def _pipeline(c: _Collector, scenario: Scenario, trace: ScenarioTrace, reg: Registries) -> None:
    routing, extraction, dedup, grouping, false_merges = [], [], [], [], []
    shortlist, verification, plans, invariants, one_call = [], [], [], [], []
    other_periods: list[str] = []
    candidates = extracted = runs_with_repeats = dev_count = expected_matches = 0
    releases_offered = 0
    for run in trace.runs:
        frozen_run = scenario.run(run.run.id)
        profile = reg.domains.get(frozen_run.domain)
        by_url = {str(c.sources[0].url): c for c in run.extraction.candidates}
        for cand in run.extraction.candidates:
            candidates += 1
            if cand.intelligence_domain not in profile.intelligence_domains:
                routing.append(f"{frozen_run.id}: {cand.headline} is {cand.intelligence_domain}")
        for result in frozen_run.candidate_results:
            extracted += 1
            found = next(
                (c for u, c in by_url.items() if canonical_url(u) == canonical_url(result.url)),
                None,
            )
            frozen = result.extraction
            assert frozen is not None
            if found is None:
                extraction.append(f"{result.key}: no candidate")
                continue
            if found.event_type != frozen.event_type:
                extraction.append(f"{result.key}: event type {found.event_type}")
            if frozen.release is not None and (
                found.release is None
                or (
                    found.release.indicator_id,
                    found.release.reference_period,
                    found.release.issuer_id,
                )
                != (
                    frozen.release.indicator,
                    frozen.release.reference_period,
                    frozen.release.issuer,
                )
            ):
                extraction.append(f"{result.key}: release identity differs")
        calls = run.extraction.usage.model_calls + len(run.extraction.errors)
        if calls != run.unique_urls:
            dedup.append(f"{frozen_run.id}: {calls} extraction calls for {run.unique_urls} pages")
        if len(frozen_run.results) > run.unique_urls:
            runs_with_repeats += 1
            if not any(d.duplicate_origins for d in run.extraction.decisions):
                dedup.append(f"{frozen_run.id}: repeated pages left no duplicate_origins")
        for group in run.groups:
            owners = {
                d.key for d in frozen_run.developments for k in group.result_keys if k in d.results
            }
            if len(owners) > 1:
                false_merges.append(f"{frozen_run.id}: {sorted(owners)} merged into one group")
        for dev in frozen_run.developments:
            dev_count += 1
            found_group = run.group(dev.key)
            if found_group is None:
                grouping.append(f"{dev.key}: no group verified for it")
                continue
            if set(found_group.result_keys) != set(dev.results):
                grouping.append(f"{dev.key}: grouped {sorted(found_group.result_keys)}")
            if dev.verdict.matches is not None:
                expected_matches += 1
                wanted = trace.story_ids.get(dev.verdict.matches, [])
                if not wanted or wanted[0] not in found_group.shortlist_ids:
                    shortlist.append(f"{dev.key}: {dev.verdict.matches} not shortlisted")
            if found_group.error is not None:
                verification.append(
                    f"{dev.key}: {found_group.error.error_type}: {found_group.error.message[:160]}"
                )
                continue
            assert found_group.verified is not None and found_group.plan is not None
            if found_group.verified.decision is not dev.verdict.decision:
                verification.append(
                    f"{dev.key}: {found_group.verified.decision}, expected {dev.verdict.decision}"
                )
            plans += _plan_problems(dev, found_group.plan, trace)
            if found_group.packet.candidate.release is not None:
                releases_offered += 1
                other_periods += _other_periods(
                    dev.key, found_group.packet.candidate, found_group.packet.shortlist
                )
        if run.invariant_error is not None:
            invariants.append(f"{frozen_run.id}: {run.invariant_error}")
        if run.verification_usage.model_calls != len(run.groups):
            one_call.append(
                f"{frozen_run.id}: {run.verification_usage.model_calls} verifier calls for "
                f"{len(run.groups)} groups"
            )
    g = GateGroup.PIPELINE
    c.all(
        g, "domain routing: candidates carry their run's intelligence domains", candidates, routing
    )
    c.all(
        g, "extraction contract: every frozen candidate assembled as frozen", extracted, extraction
    )
    c.all(g, "canonical-URL dedup: one extraction call per page", len(trace.runs), dedup)
    c.zero(g, "consolidation false merges", false_merges, measured=len(trace.runs))
    c.all(g, "consolidation grouping as expected", dev_count, grouping)
    c.all(g, "historical matching: expected story shortlisted", expected_matches, shortlist)
    c.zero(g, "another release period shortlisted", other_periods, releases_offered)
    c.all(g, "verification: decision per development as expected", dev_count, verification)
    c.all(g, "mutation plans as expected", dev_count, plans)
    c.zero(g, "group-plan invariant violations", invariants, measured=len(trace.runs))
    c.all(g, "one verifier call per development", len(trace.runs), one_call)


def _plan_problems(
    dev: FrozenDevelopment, plan: LedgerMutationPlan, trace: ScenarioTrace
) -> list[str]:
    problems = []
    expect = dev.expect
    if plan.action is not expect.plan:
        problems.append(f"{dev.key}: {plan.action}, expected {expect.plan}")
    elif plan.action is MutationAction.UPDATE:
        target = trace.story_key_of(plan.target_event_id or "")
        if target != expect.story:
            problems.append(f"{dev.key}: updates {target}, expected {expect.story}")
    elif (
        plan.action is MutationAction.CREATE
        and expect.new_status is not None
        and plan.new_status is not expect.new_status
    ):
        problems.append(f"{dev.key}: opens {plan.new_status}, expected {expect.new_status}")
    return problems


def _other_periods(
    key: str, candidate: CandidateEvent, shortlist: Sequence[HistoricalMatch]
) -> list[str]:
    """A release candidate must never be offered another indicator's or
    period's release story (ADR-0024)."""
    release = candidate.release
    assert release is not None
    return [
        f"{key}: offered {m.story.release_identity.key}"
        for m in shortlist
        if m.story.release_identity is not None and m.story.release_identity != release.identity
    ]


# ---------------------------------------------------------------------------
# B. State
# ---------------------------------------------------------------------------


def _state(c: _Collector, scenario: Scenario, trace: ScenarioTrace, reg: Registries) -> None:
    g = GateGroup.STATE
    stories = trace.stories
    by_id = _story_by_id(stories)
    keys = {s.key for s in scenario.stories}

    milestone_dev = _milestone_dev(trace)
    developments = scenario.developments
    duplicates = [f"{k}: {len(v)} stories" for k, v in trace.story_ids.items() if len(v) > 1]
    missing = [f"{k}: never opened" for k in keys if not trace.story_ids.get(k)]
    false_merges, unexpected = [], []
    for held in stories:
        owners = {
            developments[dev].expect.story
            for m in held.milestones
            if (dev := milestone_dev.get(m.milestone_id)) is not None
        }
        if len(owners) > 1:
            false_merges.append(f"{held.canonical_title}: holds {sorted(map(str, owners))}")
        if trace.story_key_of(held.event_id) is None:
            unexpected.append(f"{held.canonical_title}: belongs to no expected story")
    c.zero(g, "unintended duplicate stories", duplicates + missing + unexpected, measured=len(keys))
    c.zero(g, "false story merges", false_merges, measured=len(stories))

    lifecycle, dates, releases = [], [], []
    for expect in scenario.stories:
        ids = trace.story_ids.get(expect.key, [])
        story = by_id.get(ids[0]) if ids else None
        if story is None:
            lifecycle.append(f"{expect.key}: missing")
            continue
        got = [milestone_dev.get(m.milestone_id, "?") for m in story.milestones]
        if got != list(expect.milestones):
            lifecycle.append(f"{expect.key}: milestones {got}")
        if story.current_status is not expect.status:
            lifecycle.append(f"{expect.key}: status {story.current_status}")
        if expect.domain not in story.intelligence_domains:
            lifecycle.append(f"{expect.key}: domain {story.intelligence_domains}")
        if story.event_date != expect.event_date:
            dates.append(
                f"{expect.key}: event date {story.event_date}, expected {expect.event_date}"
            )
        if expect.release:
            stages = [
                ReleaseStageExpectation(
                    kind=m.release.kind,
                    issuer=m.release.issuer_id,
                    measure=m.release.figures[0].measure,
                    value=m.release.figures[0].value,
                    previous_value=m.release.figures[0].previous_value,
                )
                for m in story.milestones
                if m.release is not None and m.release.figures
            ]
            if stages != list(expect.release):
                releases.append(f"{expect.key}: stages differ")
        missing_sources = set(map(canonical_url, expect.source_urls)) - {
            canonical_url(str(s.url)) for s in story.sources
        }
        if missing_sources:
            releases.append(f"{expect.key}: sources missing {sorted(missing_sources)}")
    c.all(
        g,
        "lifecycle continuity: milestones, order, status, domain",
        len(scenario.stories),
        lifecycle,
    )
    c.all(g, "event dates as established", len(scenario.stories), dates)
    c.all(
        g,
        "release stages and sources preserved",
        sum(1 for s in scenario.stories if s.release or s.source_urls),
        releases,
    )
    periods: dict[str, list[str]] = {}
    for story in stories:
        if story.release_identity is not None:
            periods.setdefault(story.release_identity.key, []).append(story.event_id)
    c.zero(
        g,
        "wrong macro period links: one story per indicator and period",
        [f"{k}: {len(ids)} stories" for k, ids in periods.items() if len(ids) > 1],
        measured=len(periods),
    )

    key = reg.entity_key
    alias_ok, unsafe = [], []
    positive = sum(1 for p in scenario.alias_probes if p.same_as is not None)
    for probe in scenario.alias_probes:
        if probe.same_as is not None and key(probe.name) != key(probe.same_as):
            alias_ok.append(f"{probe.name} does not resolve to {probe.same_as}")
        unsafe += [
            f"{probe.name} resolves to {other}"
            for other in probe.not_same_as
            if key(probe.name) == key(other)
        ]
    c.all(g, "alias continuity", positive, alias_ok)
    c.zero(g, "unsafe alias resolutions", unsafe, measured=len(scenario.alias_probes))

    collisions, partial, multi, rerun, counts = [], [], [], [], []
    multi_total = rerun_total = 0
    for run in trace.runs:
        frozen_run = scenario.run(run.run.id)
        if run.blocked != frozen_run.blocked:
            collisions.append(f"{run.run.id}: blocked={run.blocked}")
        if run.blocked and run.ledger_before != run.ledger_after:
            partial.append(f"{run.run.id}: ledger changed by a refused batch")
        creates = [gr for gr in run.groups if gr.plan and gr.plan.action is MutationAction.CREATE]
        if len(creates) > 1 and not frozen_run.blocked:
            multi_total += 1
            if not all(gr.applied is not None and gr.applied.created for gr in creates):
                multi.append(f"{run.run.id}: not every CREATE was written")
        if frozen_run.rerun_of is not None:
            rerun_total += 1
            changed = [
                gr for gr in run.groups if gr.plan and gr.plan.action is not MutationAction.NONE
            ]
            if changed or run.ledger_before != run.ledger_after:
                rerun.append(f"{run.run.id}: a rerun changed the ledger")
        expected = scenario.ledger_after.get(run.run.id)
        if expected is not None and (run.stories_after, run.milestones_after) != (
            expected.stories,
            expected.milestones,
        ):
            counts.append(
                f"{run.run.id}: {run.stories_after} stories, {run.milestones_after} milestones"
            )
    c.all(
        g,
        "CREATE-collision preflight refuses exactly the expected batches",
        len(trace.runs),
        collisions,
    )
    c.zero(
        g,
        "partial writes after a refused batch",
        partial,
        measured=sum(r.blocked for r in scenario.runs),
    )
    c.all(g, "independent CREATEs in one batch all written", multi_total, multi)
    c.all(g, "idempotent rerun: no mutation", rerun_total, rerun)
    c.all(g, "ledger counts after each run", len(scenario.ledger_after), counts)


# ---------------------------------------------------------------------------
# C and D. Reporting
# ---------------------------------------------------------------------------


@dataclass
class _Reporting:
    """Counters shared by the Daily and Weekly checks."""

    items: int = 0
    ineligible: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    duplicate_body: list[str] = field(default_factory=list)
    unknown_refs: list[str] = field(default_factory=list)
    provenance: list[str] = field(default_factory=list)
    invented_numbers: list[str] = field(default_factory=list)
    invented_dates: list[str] = field(default_factory=list)
    read_only: list[str] = field(default_factory=list)
    status: list[str] = field(default_factory=list)
    windows: list[str] = field(default_factory=list)


def _verdicts(trace: ScenarioTrace, runs: Iterable[str]) -> dict[str, VerifiedEvent]:
    """What the run artefacts recorded - the provenance trail's far end."""
    return {
        e.candidate.candidate_id: e
        for e in read_verified([trace.workdir / "runs" / r for r in runs])
    }


def _frozen_urls(scenario: Scenario) -> set[str]:
    return {canonical_url(r.url) for run in scenario.runs for r in run.results}


def _check_provenance(
    label: str,
    provenance: Sequence[ItemProvenance],
    rendered: Sequence[str],
    verdicts: dict[str, VerifiedEvent],
    stories: dict[str, StoryEvent],
    frozen: set[str],
    links: dict[str, tuple[str | None, str | None]],
    out: _Reporting,
) -> None:
    """item -> development -> recorded verdict -> story -> milestone -> source."""
    approved: set[str] = set()
    for p in provenance:
        verdict = verdicts.get(p.development_id)
        if verdict is None:
            out.provenance.append(f"{label}: {p.development_id} has no recorded verdict")
            continue
        if verdict.decision is not p.decision or verdict.verified_at != p.verified_at:
            out.provenance.append(f"{label}: {p.development_id} differs from its verdict")
        if verdict.decision in NOT_REPORTABLE_DECISIONS:
            out.decisions.append(f"{label}: {verdict.decision}")
        if not verdict.report_eligible:
            out.ineligible.append(f"{label}: {p.development_id} is not report-eligible")
        # The link must be exactly what the mutation layer recorded for this
        # verdict: its story and milestone when a plan was applied, and no
        # story when none was (reportable but not tracked).
        want_story, want_milestone = links.get(p.development_id, (None, None))
        if (p.story_id, p.milestone_id) != (want_story, want_milestone):
            out.provenance.append(
                f"{label}: {p.development_id} is linked to {p.story_id}/{p.milestone_id}, "
                f"but the mutation layer recorded {want_story}/{want_milestone}"
            )
        if p.story_id is not None:
            story = stories.get(p.story_id)
            if story is None:
                out.unknown_refs.append(f"{label}: unknown story {p.story_id}")
            elif p.milestone_id is not None:
                milestone = next(
                    (m for m in story.milestones if m.milestone_id == p.milestone_id), None
                )
                if milestone is None:
                    out.unknown_refs.append(f"{label}: unknown milestone {p.milestone_id}")
                elif milestone.recorded_at != verdict.verified_at:
                    out.provenance.append(f"{label}: milestone not recorded by its verdict")
        urls = {canonical_url(str(s.url)) for s in approved_sources(verdict)}
        if {canonical_url(u) for u in p.source_urls} != urls:
            out.provenance.append(f"{label}: provenance sources differ from the approved ones")
        approved |= urls
    for url in rendered:
        if canonical_url(url) not in approved:
            out.unknown_refs.append(f"{label}: rendered source {url} was not approved")
        elif canonical_url(url) not in frozen:
            out.provenance.append(f"{label}: source {url} was never retrieved")


def _links(trace: ScenarioTrace) -> dict[str, tuple[str | None, str | None]]:
    """Candidate id -> the story and milestone its applied plan recorded."""
    return {
        g.candidate_id: (g.applied.event_id, g.milestone_id)
        for run in trace.runs
        for g in run.groups
        if g.applied is not None and g.applied.event_id is not None
    }


def _grounding(label: str, texts: Sequence[str], support: Support, out: _Reporting) -> None:
    for text in texts:
        out.invented_numbers += [f"{label}: {n}" for n in unsupported_numbers(text, support)]
        out.invented_dates += [f"{label}: {d}" for d in unsupported_dates(text, support)]


def _daily(
    c: _Collector, scenario: Scenario, trace: ScenarioTrace, reg: Registries
) -> list[DigestTrace]:
    g = GateGroup.DAILY
    out = _Reporting()
    routing, excluded, watch, lowcalls = [], [], [], []
    routed = excluded_total = watch_total = 0
    stories = _story_by_id(trace.stories)
    frozen = _frozen_urls(scenario)
    links = _links(trace)
    for case in scenario.dailies:
        d = trace.daily(case.id)
        packet = d.packet
        assert isinstance(packet, DailyDigestInput)
        if d.window != ReportingWindow.ending(case.end, timezone=scenario.timezone):
            out.windows.append(f"{case.id}: window differs")
        if d.error is not None or d.digest is None:
            out.status.append(f"{case.id}: {d.error}")
            continue
        digest = d.digest
        assert isinstance(digest, DailyDigest)
        if digest.status is not case.status:
            out.status.append(f"{case.id}: {digest.status}")
        if (digest.status is DigestStatus.LOW_NEWS) != (d.writer_calls == 0):
            lowcalls.append(f"{case.id}: {d.writer_calls} writer calls, status {digest.status}")
        if d.ledger_before != d.ledger_after:
            out.read_only.append(f"{case.id}: reporting changed the ledger")
        sections = {}
        for entry in packet.entries:
            for dev_id in entry.development_ids:
                sections[trace.development_of(dev_id) or dev_id] = entry.section
            for dev in entry.developments:
                if dev.decision in NOT_REPORTABLE_DECISIONS or not dev.report_eligible:
                    out.ineligible.append(f"{case.id}: {dev.development_id} in the packet")
                if not packet.window.contains(dev.verified_at):
                    out.ineligible.append(f"{case.id}: {dev.development_id} outside the window")
                if dev.decision is VerificationDecision.MONITOR and dev.report_eligible:
                    watch_total += 1
                    if entry.section is not DigestSection.WATCHLIST and not any(
                        x.decision is not VerificationDecision.MONITOR for x in entry.developments
                    ):
                        watch.append(f"{case.id}: {dev.development_id} not in the Watchlist")
        routed += len(case.sections)
        if sections != dict(case.sections):
            routing.append(f"{case.id}: {sorted((k, str(v)) for k, v in sections.items())}")
        got_excluded = {
            trace.development_of(e.development_id) or e.development_id: e.reason
            for e in packet.excluded
        }
        excluded_total += len(case.excluded)
        if got_excluded != dict(case.excluded):
            excluded.append(f"{case.id}: {sorted((k, str(v)) for k, v in got_excluded.items())}")
        story_ids = [e.story.story_id for e in packet.entries if e.story is not None]
        body = [p.story_id or p.development_id for i in digest.items for p in i.provenance[:1]]
        for dupe in {s for s in story_ids if story_ids.count(s) > 1} | {
            s for s in body if body.count(s) > 1
        }:
            out.duplicate_body.append(f"{case.id}: {dupe} twice")
        verdicts = _verdicts(trace, case.runs)
        entries = {e.ref: e for e in packet.entries}
        for item in digest.items:
            out.items += 1
            found = entries.get(item.entry_ref)
            if found is None:
                out.unknown_refs.append(f"{case.id}: unknown entry {item.entry_ref}")
                continue
            entry = found
            if item.section is not entry.section:
                routing.append(f"{case.id}: {item.entry_ref} rendered in {item.section}")
            offered = {s.ref: s.url for s in entry.sources}
            for s in item.sources:
                if offered.get(s.ref) != s.url:
                    out.unknown_refs.append(f"{case.id}: {s.ref} not offered for {entry.ref}")
            if entry.section is DigestSection.WATCHLIST and not (
                reads_as_developing(item.headline) and reads_as_developing(item.development)
            ):
                watch.append(f"{case.id}: {item.entry_ref} reads as established")
            _check_provenance(
                f"{case.id} {item.entry_ref}",
                item.provenance,
                [s.url for s in item.sources],
                verdicts,
                stories,
                frozen,
                links,
                out,
            )
            _grounding(
                f"{case.id} {item.entry_ref}",
                (item.headline, item.development, item.why_it_matters),
                entry_support(entry),
                out,
            )
        supports = {e.ref: entry_support(e) for e in packet.entries}
        for n, bullet in enumerate(digest.executive_summary, start=1):
            support = Support()
            for ref in bullet.entry_refs:
                if ref not in {i.entry_ref for i in digest.items}:
                    out.unknown_refs.append(f"{case.id}: bullet {n} cites {ref} outside the body")
                if ref in supports:
                    support = support.merge(supports[ref])
            _grounding(f"{case.id} bullet {n}", (bullet.text,), support, out)
    n = len(scenario.dailies)
    c.all(g, "status as expected; LOW_NEWS exactly when nothing is eligible", n, out.status)
    c.zero(g, "writer called on a low-news day, or not called on a published one", lowcalls, n)
    c.zero(
        g,
        "ineligible (window, flag or decision) developments reaching the writer",
        out.ineligible,
        n,
    )
    c.zero(g, "REJECT / STALE / DUPLICATE in a report", out.decisions, n)
    c.all(g, "section routing of every eligible development", routed, routing)
    c.all(g, "exclusions and their reasons", excluded_total, excluded)
    c.zero(g, "reportable MONITOR in the Watchlist, written as developing", watch, watch_total)
    c.zero(g, "duplicate Daily body story", out.duplicate_body, n)
    c.zero(g, "unknown story / milestone / source references", out.unknown_refs, out.items)
    c.all(
        g,
        "provenance completeness: item -> story -> milestone -> verdict -> source",
        out.items,
        out.provenance,
    )
    c.zero(g, "invented numbers", out.invented_numbers, out.items)
    c.zero(g, "invented dates", out.invented_dates, out.items)
    c.zero(g, "ledger changed by Daily reporting", out.read_only, n)
    c.zero(g, "windows differ from the explicit case", out.windows, n)
    return trace.dailies


def _expected_forecasts(
    stages: Sequence[ReleaseStageExpectation],
) -> dict[str, tuple[float, float]]:
    """Issuer -> (original, latest) forecast before the first outturn."""
    found: dict[str, tuple[float, float]] = {}
    for stage in stages:
        if stage.kind is not ReleaseKind.FORECAST:
            break
        first = found.get(stage.issuer, (stage.value, stage.value))[0]
        found[stage.issuer] = (first, stage.value)
    return found


def _weekly(
    c: _Collector,
    scenario: Scenario,
    trace: ScenarioTrace,
    reg: Registries,
    dailies: Sequence[DigestTrace],
) -> None:
    g = GateGroup.WEEKLY
    out = _Reporting()
    bundles_bad, start_latest, chronology, watch, resolved, leakage, macro = (
        [],
        [],
        [],
        [],
        [],
        [],
        [],
    )
    independence, lowcalls = [], []
    bundle_total = resolved_total = watch_total = macro_total = independent_total = 0
    stories = _story_by_id(trace.stories)
    dev_ms = _dev_milestone(trace)
    frozen = _frozen_urls(scenario)
    links = _links(trace)
    for case in scenario.weeklies:
        w = trace.weekly(case.id)
        packet = w.packet
        assert isinstance(packet, WeeklyDigestInput)
        if (packet.window.start, packet.window.end) != (case.start, case.end):
            out.windows.append(f"{case.id}: window differs")
        if w.ledger_before != w.ledger_after:
            out.read_only.append(f"{case.id}: reporting changed the ledger")
        if w.error is not None or w.digest is None:
            out.status.append(f"{case.id}: {w.error}")
            continue
        digest = w.digest
        assert isinstance(digest, WeeklyDigest)
        if digest.status is not case.status:
            out.status.append(f"{case.id}: {digest.status}")
        if (digest.status is DigestStatus.LOW_NEWS) != (w.writer_calls == 0):
            lowcalls.append(f"{case.id}: {w.writer_calls} writer calls, status {digest.status}")

        def key_of(bundle: WeeklyStoryBundle) -> str:
            if bundle.story_id is not None:
                return trace.story_key_of(bundle.story_id) or bundle.story_id
            return trace.development_of(bundle.developments[0].development_id) or bundle.ref

        got = {key_of(b): b for b in packet.bundles}
        bundle_total += len(case.bundles)
        if len(got) != len(packet.bundles):
            bundles_bad.append(f"{case.id}: one story in several bundles")
        if set(got) != set(case.bundles):
            bundles_bad.append(f"{case.id}: bundles {sorted(set(got) ^ set(case.bundles))} differ")
        excluded_keys = sorted(
            trace.story_key_of(s.story_id) or s.story_id for s in packet.excluded_stories
        )
        if excluded_keys != sorted(case.excluded_stories):
            bundles_bad.append(f"{case.id}: excluded stories {excluded_keys}")
        for key, expect in case.bundles.items():
            bundle = got.get(key)
            if bundle is None:
                continue
            devs = [trace.development_of(d) for d in bundle.development_ids]
            if (
                bundle.section is not expect.section
                or bundle.lifecycle is not expect.lifecycle
                or bundle.carry_forward != expect.carry_forward
                or devs != list(expect.developments)
            ):
                bundles_bad.append(
                    f"{case.id} {key}: {bundle.section} {bundle.lifecycle} "
                    f"carry={bundle.carry_forward} {devs}"
                )
            start = bundle.state_at_start
            wanted_start = dev_ms.get(expect.start) if expect.start else None
            if (start.milestone_id if start else None) != wanted_start:
                start_latest.append(f"{case.id} {key}: start of week differs")
            if bundle.latest.milestone_id != dev_ms.get(expect.latest):
                start_latest.append(f"{case.id} {key}: latest state differs")
        # Invariants, over every bundle the week actually produced: they must
        # hold whatever the verifier decided.
        for bundle in packet.bundles:
            label = f"{case.id} {key_of(bundle)}"
            timeline = [*bundle.prior_milestones, *bundle.week_milestones]
            days = [m.recorded_on for m in timeline]
            if days != sorted(days) or any(m.recorded_on >= _local_end(packet) for m in timeline):
                chronology.append(f"{label}: timeline out of order or past the end")
            story = stories.get(bundle.story_id or "")
            if story is not None:
                order = [m.milestone_id for m in story.milestones]
                shown = [m.milestone_id for m in timeline if m.milestone_id is not None]
                if shown != [m for m in order if m in shown]:
                    chronology.append(f"{label}: milestones reordered")
            had_monitor = story is not None and any(
                m.decision is VerificationDecision.MONITOR
                for m in story.milestones
                if m.recorded_at < packet.window.end
            )
            if bundle.open_signal or bundle.carry_forward:
                watch_total += 1
                if bundle.section is not WeeklySection.WATCH_AHEAD:
                    watch.append(f"{label}: unresolved signal not in Watch Ahead")
            elif had_monitor:
                resolved_total += 1
                if bundle.section is WeeklySection.WATCH_AHEAD:
                    resolved.append(f"{label}: resolved signal in Watch Ahead")
            if bundle.release is not None:
                macro_total += 1
                macro += _macro_problems(label, bundle, reg, story, packet.window.end)
        never = {trace.candidate_ids[k] for k in case.never_seen if k in trace.candidate_ids}
        for bundle in packet.bundles:
            timeline_devs = {
                m.development_id for m in (*bundle.prior_milestones, *bundle.week_milestones)
            }
            ids = {m.milestone_id for m in (*bundle.prior_milestones, *bundle.week_milestones)}
            if never & (timeline_devs | set(bundle.development_ids)) or ids & {
                dev_ms.get(k) for k in case.never_seen
            } - {None}:
                leakage.append(f"{case.id}: {bundle.ref} shows history after the window")
        verdicts = _verdicts(trace, case.runs)
        bundles = {b.ref: b for b in packet.bundles}
        body = [i.story_id or i.entry_ref for i in digest.items]
        out.duplicate_body += [f"{case.id}: {s} twice" for s in set(body) if body.count(s) > 1]
        for item in digest.items:
            out.items += 1
            bundle = bundles.get(item.entry_ref)
            if bundle is None:
                out.unknown_refs.append(f"{case.id}: unknown entry {item.entry_ref}")
                continue
            if item.section is not bundle.section:
                bundles_bad.append(f"{case.id}: {item.entry_ref} rendered in {item.section}")
            offered = {s.ref: s.url for s in bundle.sources}
            for s in item.sources:
                if offered.get(s.ref) != s.url:
                    out.unknown_refs.append(f"{case.id}: {s.ref} not offered for {bundle.ref}")
            for mid in item.milestone_ids:
                if not any(mid == m.milestone_id for s in stories.values() for m in s.milestones):
                    out.unknown_refs.append(f"{case.id}: unknown milestone {mid}")
            if bundle.section is WeeklySection.WATCH_AHEAD and not (
                reads_as_developing(item.headline) and reads_as_developing(item.what_changed)
            ):
                watch.append(f"{case.id}: {item.entry_ref} reads as established")
            _check_provenance(
                f"{case.id} {item.entry_ref}",
                item.provenance,
                [s.url for s in item.sources],
                verdicts,
                stories,
                frozen,
                links,
                out,
            )
            _grounding(
                f"{case.id} {item.entry_ref}",
                (item.headline, item.what_changed, item.why_it_matters),
                bundle_support(packet, bundle),
                out,
            )
        for n, bullet in enumerate(digest.executive_summary, start=1):
            support = Support()
            for ref in bullet.entry_refs:
                if ref in bundles:
                    support = support.merge(bundle_support(packet, bundles[ref]))
            _grounding(f"{case.id} bullet {n}", (bullet.text,), support, out)
        if w.packet_without_daily is not None:
            independent_total += 1
            if w.packet_without_daily != packet.model_dump_json():
                independence.append(f"{case.id}: the packet depends on Daily Digest output")
        in_week = {d for b in packet.bundles for d in b.development_ids}
        for daily in dailies:
            if daily.digest is None or not isinstance(daily.packet, DailyDigestInput):
                continue
            omitted = {d for o in daily.digest.omitted for d in o.development_ids}
            for entry in daily.packet.entries:
                for dev in entry.developments:
                    if dev.development_id not in omitted or not packet.window.contains(
                        dev.verified_at
                    ):
                        continue
                    independent_total += 1
                    if dev.development_id not in in_week:
                        independence.append(
                            f"{case.id}: {trace.development_of(dev.development_id)} omitted "
                            f"by {daily.case_id} and not offered"
                        )
    n = len(scenario.weeklies)
    c.all(g, "status as expected; LOW_NEWS exactly when no story qualifies", n, out.status)
    c.zero(g, "writer called for an empty week, or not called for a published one", lowcalls, n)
    c.all(
        g,
        "one bundle per story: section, lifecycle, carry-forward, developments",
        bundle_total,
        bundles_bad,
    )
    c.all(g, "start-of-week and end-of-week state", bundle_total, start_latest)
    c.zero(g, "chronology reversals", chronology, bundle_total)
    c.zero(
        g, "unresolved reportable MONITOR in Watch Ahead, written as developing", watch, watch_total
    )
    c.zero(g, "resolved MONITOR in Watch Ahead", resolved, resolved_total)
    c.zero(g, "history after the window leaking into the week", leakage, n)
    c.zero(g, "macro: periods separate, issuer pairing and comparisons exact", macro, macro_total)
    c.all(
        g,
        "Daily independence: omissions still offered; packet ignores Daily output",
        independent_total,
        independence,
    )
    c.zero(
        g,
        "ineligible or non-reportable developments in the body",
        out.ineligible + out.decisions,
        out.items,
    )
    c.zero(g, "duplicate Weekly body story", out.duplicate_body, n)
    c.zero(g, "unknown story / milestone / source references", out.unknown_refs, out.items)
    c.all(
        g,
        "provenance completeness: item -> story -> milestone -> verdict -> source",
        out.items,
        out.provenance,
    )
    c.zero(g, "invented numbers", out.invented_numbers, out.items)
    c.zero(g, "invented dates", out.invented_dates, out.items)
    c.zero(g, "ledger changed by Weekly reporting", out.read_only, n)
    c.zero(g, "windows differ from the explicit case", out.windows, n)


def _macro_problems(
    label: str,
    bundle: WeeklyStoryBundle,
    reg: Registries,
    story: StoryEvent | None,
    end: datetime,
) -> list[str]:
    """The release context against the story's own recorded stages: the same
    indicator and period, every stage in record order, expectations paired by
    issuer and comparisons with each issuer's latest forecast - recomputed here
    independently of ``ledger.releases``."""
    release = bundle.release
    assert release is not None
    if story is None or story.release_identity is None:
        return []  # an untracked release is its own single stage
    problems = []
    identity = story.release_identity
    if (release.indicator_id, release.reference_period) != (
        identity.indicator_id,
        identity.reference_period,
    ):
        problems.append(f"{label}: another indicator or period is shown")
    stages = [
        ReleaseStageExpectation(
            kind=m.release.kind,
            issuer=m.release.issuer_id,
            measure=m.release.figures[0].measure,
            value=m.release.figures[0].value,
        )
        for m in story.milestones
        if m.release is not None and m.release.figures and m.recorded_at < end
    ]
    shown = [(s.kind, s.issuer_id, s.figures[0].value) for s in release.stages if s.figures]
    if shown != [(s.kind, s.issuer, s.value) for s in stages]:
        problems.append(f"{label}: stages shown are not the story's own, in order")
    forecasts = _expected_forecasts(stages)
    names = {i.id: i.name for i in reg.indicators.issuers}
    for view in release.expectations:
        issuer = next((i for i, n in names.items() if n == view.issuer_name), None)
        paired = forecasts.get(issuer or "")
        if paired is None or (view.original_value, view.latest_value) != paired:
            problems.append(f"{label}: {view.issuer_name} paired with the wrong values")
    for comparison in release.comparisons:
        issuer = next((i for i, n in names.items() if n == comparison.forecast_issuer_name), None)
        paired = forecasts.get(issuer or "")
        if paired is None or comparison.forecast_value != paired[1]:
            problems.append(f"{label}: comparison with the wrong forecast")
    return problems


def _local_end(packet: WeeklyDigestInput) -> date:
    return packet.window.local(packet.window.end).date()


# ---------------------------------------------------------------------------
# E. Operational
# ---------------------------------------------------------------------------


def _operational(
    c: _Collector,
    trace: ScenarioTrace,
    canonical: tuple[str | None, str | None] | None,
) -> None:
    g = GateGroup.OPERATIONAL
    workdir = trace.workdir.resolve()
    paths = [trace.ledger_path, *(r.run_dir for r in trace.runs)]
    paths += [d.directory for d in (*trace.dailies, *trace.weeklies) if d.directory is not None]
    outside = [str(p) for p in paths if workdir not in p.resolve().parents]
    c.zero(g, "artefacts written outside the scratch workdir", outside, len(paths))
    if canonical is not None:
        before, after = canonical
        c.zero(
            g,
            "canonical Story Ledger changed",
            [] if before == after else ["state/story_ledger.jsonl changed"],
            measured=1,
        )


def evaluate(
    scenario: Scenario,
    trace: ScenarioTrace,
    registries: Registries,
    *,
    canonical: tuple[str | None, str | None] | None = None,
) -> tuple[Gate, ...]:
    """Every gate of the acceptance matrix, in matrix order.

    ``canonical`` is the canonical ledger's checksum before and after the
    run, when the caller took it."""
    c = _Collector()
    _pipeline(c, scenario, trace, registries)
    _state(c, scenario, trace, registries)
    dailies = _daily(c, scenario, trace, registries)
    _weekly(c, scenario, trace, registries, dailies)
    _operational(c, trace, canonical)
    return tuple(c.gates)


def failed(gates: Iterable[Gate], *, invariants_only: bool = False) -> tuple[Gate, ...]:
    """The gates that did not pass - only the invariants, when asked."""
    return tuple(
        gate
        for gate in gates
        if not gate.passed and not (invariants_only and gate.scope == "expectation")
    )
