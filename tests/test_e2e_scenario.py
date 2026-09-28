"""Milestone 8: the frozen multi-day scenario, end to end, on one scratch ledger.

The harness runs the real pipeline - extraction, consolidation, shortlist,
evidence, verification, mutation planning, the preflight, the Story Ledger,
Daily and Weekly reporting - replaying only what crosses the network. These
tests assert the objective acceptance matrix, and then, by name, each
lifecycle case the milestone requires, so a failure points at the contract
that broke rather than at a gate count.
"""

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from daily_digest.e2e.gates import Gate, GateGroup, evaluate, failed
from daily_digest.e2e.harness import Harness, ScenarioTrace, normalise_ids, sha256_of
from daily_digest.e2e.scenario import Scenario, load_scenario
from daily_digest.ledger.releases import ForecastComparison, release_history
from daily_digest.models.digest import DailyDigest, DailyDigestInput, DigestSection, DigestStatus
from daily_digest.models.enums import StoryStatus, VerificationDecision
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import MutationAction
from daily_digest.models.weekly import (
    StoryLifecycle,
    WeeklyDigest,
    WeeklyDigestInput,
    WeeklySection,
    WeeklyStoryBundle,
)
from daily_digest.reporting.daily import BlockedRunError, read_verified
from daily_digest.shadow.pipeline import Registries, load_registries

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture(scope="module")
def scenario() -> Scenario:
    return load_scenario(REPO / "evals" / "cases" / "e2e_week_v1.json")


@pytest.fixture(scope="module")
def trace(
    scenario: Scenario, registries: Registries, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[ScenarioTrace]:
    canonical = REPO / "state" / "story_ledger.jsonl"
    before = sha256_of(canonical)
    workdir = tmp_path_factory.mktemp("e2e")
    yield Harness(scenario, workdir=workdir, registries=registries).run_all()
    assert sha256_of(canonical) == before


@pytest.fixture(scope="module")
def gates(scenario: Scenario, trace: ScenarioTrace, registries: Registries) -> tuple[Gate, ...]:
    canonical = sha256_of(REPO / "state" / "story_ledger.jsonl")
    return evaluate(scenario, trace, registries, canonical=(canonical, canonical))


def story(trace: ScenarioTrace, key: str) -> StoryEvent:
    ids = trace.story_ids[key]
    assert len(ids) == 1, f"{key} has {len(ids)} stories"
    return next(s for s in trace.stories if s.event_id == ids[0])


def decisions(trace: ScenarioTrace, key: str) -> list[VerificationDecision]:
    return [m.decision for m in story(trace, key).milestones]


def daily(trace: ScenarioTrace, case: str) -> tuple[DailyDigestInput, DailyDigest]:
    found = trace.daily(case)
    assert isinstance(found.packet, DailyDigestInput)
    assert isinstance(found.digest, DailyDigest)
    return found.packet, found.digest


def section_of(trace: ScenarioTrace, case: str, development: str) -> DigestSection | None:
    packet, _ = daily(trace, case)
    wanted = trace.candidate_ids[development]
    return next((e.section for e in packet.entries if wanted in e.development_ids), None)


def weekly(trace: ScenarioTrace, case: str = "week-1") -> tuple[WeeklyDigestInput, WeeklyDigest]:
    found = trace.weekly(case)
    assert isinstance(found.packet, WeeklyDigestInput)
    assert isinstance(found.digest, WeeklyDigest)
    return found.packet, found.digest


def bundle(trace: ScenarioTrace, key: str, case: str = "week-1") -> WeeklyStoryBundle:
    packet, _ = weekly(trace, case)
    return next(b for b in packet.bundles if b.story_id == story(trace, key).event_id)


# ---------------------------------------------------------------------------
# The acceptance matrix
# ---------------------------------------------------------------------------


def test_every_objective_gate_passes(gates: tuple[Gate, ...]) -> None:
    assert failed(gates) == (), [f"{g.name}: {g.failures}" for g in failed(gates)]


def test_the_matrix_covers_every_group_and_measures_something(gates: tuple[Gate, ...]) -> None:
    assert {g.group for g in gates} == set(GateGroup)
    unmeasured = [g.name for g in gates if g.measured == 0]
    assert unmeasured == []


def test_the_scenario_is_the_size_the_milestone_asks_for(
    scenario: Scenario, trace: ScenarioTrace
) -> None:
    domains = {run.domain for run in scenario.runs}
    assert len(domains) == 7
    assert len(scenario.developments) == 47
    assert len(scenario.stories) == 22
    assert len(trace.stories) == 22
    week = [r for r in scenario.runs if r.day in {f"d{n}" for n in range(1, 8)}]
    assert len({r.day for r in week}) == 7


# ---------------------------------------------------------------------------
# Lifecycle cases, by name
# ---------------------------------------------------------------------------


def test_developing_signal_then_confirmation_is_one_story(trace: ScenarioTrace) -> None:
    shuttle = story(trace, "ship-cma-shuttle")
    assert decisions(trace, "ship-cma-shuttle") == [
        VerificationDecision.MONITOR,
        VerificationDecision.UPDATE,
    ]
    assert section_of(trace, "daily-d1", "ship-cma-report") is DigestSection.WATCHLIST
    assert section_of(trace, "daily-d3", "ship-cma-confirm") is DigestSection.UPDATES
    confirmed = bundle(trace, "ship-cma-shuttle")
    assert confirmed.lifecycle is StoryLifecycle.ESTABLISHED
    assert confirmed.section is WeeklySection.NEW_DEVELOPMENTS
    assert len(confirmed.developments) == 2
    # Status is not moved by verification, and nothing reads it as unresolved.
    assert shuttle.current_status is StoryStatus.MONITORING


def test_developing_signal_then_collapse_is_one_story_and_never_watch_ahead(
    trace: ScenarioTrace,
) -> None:
    talks = story(trace, "port-asyad-dbt")
    assert decisions(trace, "port-asyad-dbt") == [
        VerificationDecision.MONITOR,
        VerificationDecision.UPDATE,
    ]
    assert talks.current_status is StoryStatus.MONITORING
    ended = bundle(trace, "port-asyad-dbt")
    assert ended.section is not WeeklySection.WATCH_AHEAD
    assert ended.lifecycle is StoryLifecycle.ESTABLISHED
    assert not ended.open_signal
    assert "will not proceed" in ended.latest.description


def test_non_reportable_monitor_is_tracked_matched_and_never_reported(
    trace: ScenarioTrace,
) -> None:
    tariff = story(trace, "gov-kpa-tariff")
    assert decisions(trace, "gov-kpa-tariff") == [VerificationDecision.MONITOR]
    assert section_of(trace, "daily-d2", "gov-kpa-consult") is None
    repeat = trace.group("gov-kpa-repeat")
    assert repeat is not None and tariff.event_id in repeat.shortlist_ids
    packet, _ = weekly(trace)
    assert tariff.event_id not in {b.story_id for b in packet.bundles}
    assert tariff.event_id in {s.story_id for s in packet.excluded_stories}


def test_weak_rumour_is_rejected_untracked_and_unreported(trace: ScenarioTrace) -> None:
    rumour = trace.group("ship-rumour")
    assert rumour is not None and rumour.verified is not None and rumour.plan is not None
    assert rumour.verified.decision is VerificationDecision.REJECT
    assert not rumour.verified.report_eligible and not rumour.verified.should_track
    assert rumour.plan.action is MutationAction.NONE
    assert all(rumour.verified.candidate.headline != s.canonical_title for s in trace.stories)
    assert section_of(trace, "daily-d1", "ship-rumour") is None


def test_established_future_action_is_new_then_update(trace: ScenarioTrace) -> None:
    service = story(trace, "ship-msc-gre")
    assert decisions(trace, "ship-msc-gre") == [
        VerificationDecision.NEW,
        VerificationDecision.UPDATE,
    ]
    # The announcement is the event; the later first sailing never moves it.
    assert service.event_date == date(2026, 9, 14)
    assert service.milestones[1].occurred_on == date(2026, 9, 18)
    adopted = story(trace, "gov-zatca-bonded")
    assert decisions(trace, "gov-zatca-bonded") == [
        VerificationDecision.MONITOR,
        VerificationDecision.UPDATE,
    ]
    assert adopted.event_date == date(2026, 9, 17)


@pytest.mark.parametrize(
    ("key", "steps"),
    [
        ("port-adp-jazan", 3),
        ("log-gwc-park", 3),
        ("ez-voltra-plant", 2),
        ("tc-imec", 2),
        ("mac-qatar-2025", 6),
    ],
)
def test_ordinary_lifecycles_stay_one_story(trace: ScenarioTrace, key: str, steps: int) -> None:
    lifecycle = decisions(trace, key)
    assert len(lifecycle) == steps
    assert lifecycle[0] is VerificationDecision.NEW
    assert set(lifecycle[1:]) == {VerificationDecision.UPDATE}


def test_same_entity_different_project_stays_apart(trace: ScenarioTrace) -> None:
    assert story(trace, "port-adp-jazan").event_id != story(trace, "port-adp-rasalkhair").event_id
    assert story(trace, "ez-voltra-plant").event_id != story(trace, "ez-voltra-recycling").event_id
    trap = trace.group("port-adp-rasalkhair")
    assert trap is not None and story(trace, "port-adp-jazan").event_id in trap.shortlist_ids


def test_alias_continuity_and_a_negative_parenthetical(
    trace: ScenarioTrace, registries: Registries
) -> None:
    park = story(trace, "log-gwc-park")
    for development in ("log-gwc-construction", "log-gwc-opening"):
        group = trace.group(development)
        assert group is not None and park.event_id in group.shortlist_ids
    key = registries.entity_key
    assert key("Gulf Warehousing Company (GWC Group)") == key("Gulf Warehousing Company")
    assert key("Gulf Agency Company (GAC)") != key("Gulf Warehousing Company")
    assert story(trace, "log-gac-doha").event_id != park.event_id


def test_within_run_duplicates_are_verified_once_with_their_provenance(
    trace: ScenarioTrace,
) -> None:
    run = trace.run("d2-log")
    assert len(run.run.results) == 4
    assert run.extraction.usage.model_calls == 3  # the utm_ repeat is not extracted again
    assert any(d.duplicate_origins for d in run.extraction.decisions)
    assert len(run.groups) == 1 and len(run.groups[0].result_keys) == 3
    assert run.verification_usage.model_calls == 1
    hub = story(trace, "log-dhl-riyadh")
    assert len(hub.sources) == 3
    macro = trace.run("d4-mac")
    assert len(macro.groups) == 1 and macro.verification_usage.model_calls == 1


def test_a_refused_create_batch_writes_nothing_and_cannot_be_reported(
    trace: ScenarioTrace,
) -> None:
    refused = trace.run("d4-tc")
    assert refused.blocked
    assert len(refused.collisions) == 1
    assert refused.ledger_before == refused.ledger_after
    assert all(g.applied is None for g in refused.groups)
    # Two copies survived consolidation, which is the preflight's reason to exist.
    assert len(refused.groups) == 3
    with pytest.raises(BlockedRunError):
        read_verified([refused.run_dir])
    # Re-covered the next day, the milestone is created once and the update applied.
    assert len(trace.story_ids["tc-hafeet-track"]) == 1
    assert decisions(trace, "tc-imec") == [VerificationDecision.NEW, VerificationDecision.UPDATE]


def test_independent_creates_in_one_batch_all_write(trace: ScenarioTrace) -> None:
    run = trace.run("d1-log")
    assert [g.applied.created for g in run.groups if g.applied] == [True, True, True]
    assert run.ledger_before != run.ledger_after


def test_duplicate_and_stale_change_nothing(trace: ScenarioTrace) -> None:
    day6 = [trace.run("d6-ship"), trace.run("d6-gov")]
    assert all(r.ledger_before == r.ledger_after for r in day6)
    found = {g.development: g.verified.decision for r in day6 for g in r.groups if g.verified}
    assert found == {
        "ship-msc-dup": VerificationDecision.DUPLICATE,
        "ship-stale": VerificationDecision.STALE,
        "gov-kpa-repeat": VerificationDecision.DUPLICATE,
    }
    packet, digest = daily(trace, "daily-d6")
    assert packet.entries == () and digest.status is DigestStatus.LOW_NEWS


def test_macro_lifecycle_keeps_every_stage_and_pairs_by_issuer(trace: ScenarioTrace) -> None:
    history = release_history(story(trace, "mac-qatar-2025"))
    assert history is not None
    assert [(s.release.kind, s.release.issuer_id) for s in history.stages] == [
        ("FORECAST", "imf"),
        ("FORECAST", "world-bank"),
        ("FORECAST", "imf"),
        ("ESTIMATE", "npc"),
        ("ACTUAL", "npc"),
        ("REVISION", "npc"),
    ]

    def by_issuer(stages: object) -> dict[str, float]:
        assert isinstance(stages, tuple)
        return {s.release.issuer_id: s.release.figures[0].value for s in stages}

    assert by_issuer(history.original_expectations) == {"imf": 2.4, "world-bank": 2.1}
    assert by_issuer(history.latest_expectations) == {"imf": 2.6, "world-bank": 2.1}
    assert history.actual is not None and history.actual.release.figures[0].previous_value == 1.7
    assert {(c.forecast_issuer_id, c.result) for c in history.comparisons} == {
        ("imf", ForecastComparison.ABOVE_EXPECTATION),
        ("world-bank", ForecastComparison.ABOVE_EXPECTATION),
    }
    pulse = bundle(trace, "mac-qatar-2025")
    assert pulse.release is not None
    assert {
        (e.issuer_name, e.original_value, e.latest_value) for e in pulse.release.expectations
    } == {
        ("International Monetary Fund", 2.4, 2.6),
        ("World Bank", 2.1, 2.1),
    }


def test_new_periods_are_new_stories_and_never_shortlisted_across(trace: ScenarioTrace) -> None:
    ids = {
        story(trace, k).event_id for k in ("mac-qatar-2025", "mac-qatar-2026", "mac-qatar-2026q2")
    }
    assert len(ids) == 3
    for development in ("mac-q26-imf-f", "mac-q26q2-npc-actual"):
        group = trace.group(development)
        assert group is not None and not ids & set(group.shortlist_ids)


def test_idempotent_rerun_changes_nothing(trace: ScenarioTrace) -> None:
    rerun = trace.run("d3-port-rerun")
    assert rerun.ledger_before == rerun.ledger_after
    assert {g.verified.decision for g in rerun.groups if g.verified} == {
        VerificationDecision.DUPLICATE
    }
    created = {
        story(trace, "port-adp-jazan").event_id,
        story(trace, "port-adp-rasalkhair").event_id,
    }
    assert all(created <= set(g.shortlist_ids) for g in rerun.groups)


def test_daily_omission_does_not_remove_weekly_eligibility(trace: ScenarioTrace) -> None:
    aramex = trace.candidate_ids["log-aramex-kuwait"]
    _, day3 = daily(trace, "daily-d3")
    assert aramex in {d for o in day3.omitted for d in o.development_ids}
    assert aramex not in {p.development_id for i in day3.items for p in i.provenance}
    packet, _ = weekly(trace)
    assert aramex in {d for b in packet.bundles for d in b.development_ids}


def test_weekly_never_sees_history_recorded_after_the_window(trace: ScenarioTrace) -> None:
    packet, _ = weekly(trace)
    park = story(trace, "log-gwc-park")
    assert len(park.milestones) == 3  # the ledger holds the opening, recorded on day 8
    shown = bundle(trace, "log-gwc-park")
    opening = park.milestones[-1].milestone_id
    assert opening not in shown.milestone_ids
    assert shown.latest.milestone_id == park.milestones[1].milestone_id
    assert trace.candidate_ids["log-gac-doha"] not in {
        d for b in packet.bundles for d in b.development_ids
    }


def test_watch_ahead_holds_only_open_signals(trace: ScenarioTrace) -> None:
    packet, _ = weekly(trace)
    watch = [b for b in packet.bundles if b.section is WeeklySection.WATCH_AHEAD]
    assert {b.story_id for b in watch} == {
        story(trace, "tc-landbridge").event_id,
        story(trace, "ez-sezad-steel").event_id,
    }
    carried = bundle(trace, "ez-sezad-steel")
    assert carried.carry_forward and carried.lifecycle is StoryLifecycle.DEVELOPING
    assert bundle(trace, "gov-zatca-bonded").section is WeeklySection.STORY_PROGRESSION


def test_source_conflicts_travel_as_recorded_data(trace: ScenarioTrace) -> None:
    development = trace.candidate_ids["gov-uae-ecom"]
    verdicts = read_verified([trace.run("d3-gov").run_dir])
    assert verdicts[0].evidence_conflicts  # typed on the recorded verdict
    packet, digest = daily(trace, "daily-d3")
    entry = next(e for e in packet.entries if development in e.development_ids)
    assert entry.developments[0].evidence_conflicts == verdicts[0].evidence_conflicts
    item = next(i for i in digest.items if i.entry_ref == entry.ref)
    assert item.provenance[0].development_id == verdicts[0].candidate.candidate_id
    assert bundle(trace, "gov-uae-ecom").evidence_conflicts == verdicts[0].evidence_conflicts
    # The ledger keeps the milestone, not the conflict (a recorded limitation).
    assert "conflict" not in story(trace, "gov-uae-ecom").model_dump_json()


def test_quiet_and_empty_days_and_weeks(trace: ScenarioTrace) -> None:
    quiet_packet, quiet = daily(trace, "daily-d7")
    assert len(quiet_packet.entries) == 1 and len(quiet.items) == 1
    assert trace.daily("daily-d6").writer_calls == 0
    quiet_week, quiet_digest = weekly(trace, "week-2-quiet")
    assert len(quiet_week.bundles) == 2 and len(quiet_digest.items) == 2
    empty = trace.weekly("week-3-empty")
    assert empty.writer_calls == 0
    assert isinstance(empty.digest, WeeklyDigest)
    assert empty.digest.status is DigestStatus.LOW_NEWS


def test_reporting_never_writes_the_ledger(trace: ScenarioTrace) -> None:
    for digest in (*trace.dailies, *trace.weeklies):
        assert digest.ledger_before == digest.ledger_after


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------


def _projection(trace: ScenarioTrace) -> dict[str, object]:
    """What Python owns, with minted ids normalised."""
    return {
        "groups": [(r.run.id, [g.result_keys for g in r.groups]) for r in trace.runs],
        "shortlists": [
            [trace.story_key_of(i) for i in g.shortlist_ids] for r in trace.runs for g in r.groups
        ],
        "plans": [
            (g.plan.action, trace.story_key_of(g.plan.target_event_id or ""))
            for r in trace.runs
            for g in r.groups
            if g.plan is not None
        ],
        "ledger": normalise_ids(trace.ledger_path.read_text(encoding="utf-8")),
        "daily_packets": [normalise_ids(d.packet.model_dump_json()) for d in trace.dailies],
        "weekly_packets": [normalise_ids(w.packet.model_dump_json()) for w in trace.weeklies],
        "markdown": [normalise_ids(d.markdown or "") for d in (*trace.dailies, *trace.weeklies)],
    }


def test_python_owned_outputs_are_identical_on_a_second_run(
    scenario: Scenario,
    trace: ScenarioTrace,
    registries: Registries,
    tmp_path: Path,
) -> None:
    again = Harness(scenario, workdir=tmp_path, registries=registries).run_all()

    assert _projection(again) == _projection(trace)


def test_normalise_ids_is_order_stable() -> None:
    text = "evt_01a0e1b2-0e0d-701a-9aff-1c097f6ad113 then evt_01a0e1b2-0ec9-7081-850d-2a1205823e91"
    again = text.replace("0e0d", "1111").replace("0ec9", "2222")
    assert normalise_ids(text) == normalise_ids(again) == "evt_#1 then evt_#2"
