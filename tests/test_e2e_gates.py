"""Negative controls: every Milestone 8 gate fails when its contract breaks.

A gate that cannot fail proves nothing. Each test here breaks one contract -
in the frozen expectations or in a copy of the harness trace - and asserts
the gate guarding it reports the break. The real trace is never modified.
"""

import copy
import json
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from daily_digest.e2e.gates import Gate, evaluate, failed
from daily_digest.e2e.harness import Harness, ScenarioTrace
from daily_digest.e2e.scenario import Scenario, load_scenario
from daily_digest.models.digest import (
    DailyDigest,
    DailyDigestInput,
    DigestDevelopment,
    DigestSection,
    ReportingWindow,
)
from daily_digest.models.enums import IntelligenceDomain, VerificationDecision
from daily_digest.models.identifiers import new_candidate_id, new_milestone_id, new_story_event_id
from daily_digest.models.verification import (
    HistoricalMatch,
    MatchReason,
    MutationAction,
    VerificationError,
)
from daily_digest.models.weekly import WeeklyDigest, WeeklyDigestInput, WeeklySection
from daily_digest.shadow.pipeline import Registries, load_registries

REPO = Path(__file__).resolve().parent.parent
FIXTURE = REPO / "evals" / "cases" / "e2e_week_v1.json"


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture(scope="module")
def scenario() -> Scenario:
    return load_scenario(FIXTURE)


@pytest.fixture(scope="module")
def base(
    scenario: Scenario, registries: Registries, tmp_path_factory: pytest.TempPathFactory
) -> ScenarioTrace:
    workdir = tmp_path_factory.mktemp("e2e-gates")
    return Harness(scenario, workdir=workdir, registries=registries).run_all()


@pytest.fixture
def trace(base: ScenarioTrace) -> Iterator[ScenarioTrace]:
    yield copy.deepcopy(base)


def broken(
    scenario: Scenario, trace: ScenarioTrace, registries: Registries, **kwargs: Any
) -> dict[str, Gate]:
    return {g.name: g for g in failed(evaluate(scenario, trace, registries, **kwargs))}


def expecting(mutate: Callable[[dict[str, Any]], None]) -> Scenario:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    mutate(raw)
    return Scenario.model_validate(raw)


def fails(gates: dict[str, Gate], *fragments: str) -> None:
    for fragment in fragments:
        assert any(fragment in name for name in gates), f"no failing gate matches {fragment!r}"


def _run(raw: dict[str, Any], run_id: str) -> dict[str, Any]:
    return next(r for r in raw["runs"] if r["id"] == run_id)


def _dev(raw: dict[str, Any], key: str) -> dict[str, Any]:
    return next(d for r in raw["runs"] for d in r["developments"] if d["key"] == key)


def _story(raw: dict[str, Any], key: str) -> dict[str, Any]:
    return next(s for s in raw["stories"] if s["key"] == key)


def _case(raw: dict[str, Any], kind: str, case_id: str) -> dict[str, Any]:
    return next(c for c in raw[kind] if c["id"] == case_id)


def test_the_unbroken_trace_passes(
    scenario: Scenario, trace: ScenarioTrace, registries: Registries
) -> None:
    assert broken(scenario, trace, registries) == {}


def test_expectation_gates_are_separated_from_invariants(
    scenario: Scenario, trace: ScenarioTrace, registries: Registries
) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        _case(raw, "dailies", "daily-d1")["sections"]["log-gwc-park"] = "UPDATES"

    gates = evaluate(expecting(mutate), trace, registries)
    missed = failed(gates)
    assert [g.scope for g in missed] == ["expectation"]
    assert failed(gates, invariants_only=True) == ()
    assert {g.scope for g in gates} == {"expectation", "invariant"}


def test_a_gate_with_nothing_measured_never_passes() -> None:
    from daily_digest.e2e.gates import GateGroup

    empty = Gate(group=GateGroup.STATE, name="x", measured=0)
    assert not empty.passed and empty.value == "NOT_MEASURABLE" and empty.threshold == "100%"
    zero = Gate(group=GateGroup.STATE, name="y", measured=3, failures=("a",), kind="zero")
    assert not zero.passed and zero.value == "1" and zero.threshold == "= 0"


# ---------------------------------------------------------------------------
# Broken expectations
# ---------------------------------------------------------------------------


def test_pipeline_expectations(trace: ScenarioTrace, registries: Registries) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        dsv = _dev(raw, "log-dsv-dammam")
        dsv["expect"]["plan"] = "UPDATE"
        _dev(raw, "port-jazan-quay")["expect"]["story"] = "port-adp-rasalkhair"
        _dev(raw, "log-gwc-park")["expect"]["new_status"] = "MONITORING"
        _dev(raw, "ship-rumour")["verdict"]["decision"] = "STALE"
        _dev(raw, "ship-cma-confirm")["verdict"]["matches"] = "log-dsv-dammam"
        result = _run(raw, "d1-ez")["results"][0]
        result["extraction"]["event_type"] = "ZONE_LAUNCH"
        macro = _run(raw, "d1-mac")["results"][0]["extraction"]["release"]
        macro["reference_period"] = "2024"

    gates = broken(expecting(mutate), trace, registries)

    fails(gates, "mutation plans", "verification", "historical matching", "extraction contract")


def test_state_expectations(trace: ScenarioTrace, registries: Registries) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        jazan = _story(raw, "port-adp-jazan")
        jazan["milestones"] = list(reversed(jazan["milestones"]))
        jazan["status"] = "MONITORING"
        jazan["domain"] = "LOGISTICS"
        jazan["event_date"] = "2026-01-01"
        _story(raw, "mac-qatar-2025")["release"][0]["value"] = 9.9
        _story(raw, "log-dhl-riyadh")["source_urls"].append("https://example.com/missing")
        raw["ledger_after"]["d1-log"]["stories"] = 99
        raw["alias_probes"] += [
            {"name": "GWC", "not_same_as": ["Gulf Warehousing Company"]},
            {"name": "Gulf Agency Company (GAC)", "same_as": "Gulf Warehousing Company"},
        ]
        _run(raw, "d4-tc")["blocked"] = False

    gates = broken(expecting(mutate), trace, registries)

    fails(
        gates,
        "lifecycle continuity",
        "event dates",
        "release stages",
        "ledger counts",
        "alias continuity",
        "unsafe alias",
        "refuses exactly the expected batches",
    )


def test_daily_expectations(trace: ScenarioTrace, registries: Registries) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        day1 = _case(raw, "dailies", "daily-d1")
        day1["sections"]["log-gwc-park"] = "UPDATES"
        day1["excluded"]["ship-rumour"] = "NOT_REPORT_ELIGIBLE"
        _case(raw, "dailies", "daily-d6")["status"] = "PUBLISHED"

    gates = broken(expecting(mutate), trace, registries)

    fails(gates, "section routing", "exclusions", "LOW_NEWS exactly when nothing")


def test_weekly_expectations(trace: ScenarioTrace, registries: Registries) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        week = _case(raw, "weeklies", "week-1")
        jazan = week["bundles"]["port-adp-jazan"]
        jazan["section"] = "NEW_DEVELOPMENTS"
        jazan["start"] = "port-jazan-quay"
        jazan["latest"] = "port-jazan-quay"
        week["bundles"]["ship-cma-shuttle"]["lifecycle"] = "DEVELOPING"
        del week["bundles"]["tc-imec"]
        week["excluded_stories"] = []
        week["never_seen"].append("tc-landbridge-shortlist")
        _case(raw, "weeklies", "week-3-empty")["status"] = "PUBLISHED"
        del _story(raw, "mac-qatar-2026")["release"]
        _story(raw, "mac-qatar-2025")["release"][1]["value"] = 1.1

    gates = broken(expecting(mutate), trace, registries)

    fails(
        gates,
        "one bundle per story",
        "start-of-week",
        "leaking into the week",
        "LOW_NEWS exactly when no story",
    )


# ---------------------------------------------------------------------------
# A broken trace
# ---------------------------------------------------------------------------


def test_a_broken_pipeline_trace(
    scenario: Scenario, trace: ScenarioTrace, registries: Registries
) -> None:
    dhl = trace.run("d2-log")
    merged = trace.run("d1-log")
    merged.groups[0].result_keys = (*merged.groups[0].result_keys, "log-dsv-dammam")
    dhl.invariant_error = "grp_x has 2 ledger-changing plans"
    dhl.verification_usage = dhl.verification_usage.model_copy(update={"model_calls": 9})
    dhl.extraction = dhl.extraction.model_copy(
        update={
            "decisions": tuple(
                d.model_copy(update={"duplicate_origins": ()}) for d in dhl.extraction.decisions
            ),
            "usage": dhl.extraction.usage.model_copy(update={"model_calls": 7}),
        }
    )
    ship = trace.run("d1-ship")
    candidate = ship.extraction.decisions[0].candidate
    assert candidate is not None
    moved = candidate.model_copy(update={"intelligence_domain": IntelligenceDomain.LOGISTICS})
    ship.extraction = ship.extraction.model_copy(
        update={
            "decisions": (
                ship.extraction.decisions[0].model_copy(update={"candidate": moved}),
                *ship.extraction.decisions[1:],
            )
        }
    )
    ship.groups[1].error = VerificationError(
        candidate_id=ship.groups[1].candidate_id, error_type="ProviderError", message="down"
    )
    gov = trace.run("d2-gov")
    gov.groups.clear()
    macro = trace.group("mac-q26-imf-f")
    assert macro is not None
    other = next(s for s in trace.stories if s.release_identity is not None)
    macro.packet = macro.packet.model_copy(
        update={"shortlist": (HistoricalMatch(story=other, reasons=(MatchReason.SHARED_ENTITY,)),)}
    )

    gates = broken(scenario, trace, registries)

    fails(
        gates,
        "consolidation false merges",
        "consolidation grouping",
        "group-plan invariant",
        "one verifier call",
        "canonical-URL dedup",
        "domain routing",
        "verification: decision",
        "another release period",
    )


def test_a_broken_state_trace(
    scenario: Scenario, trace: ScenarioTrace, registries: Registries, tmp_path: Path
) -> None:
    trace.story_ids["tc-imec"].append(new_story_event_id())
    del trace.story_ids["gov-uae-ecom"]
    quay = trace.group("port-jazan-quay")
    assert quay is not None
    quay.development = "port-adp-rasalkhair"
    refused = trace.run("d4-tc")
    refused.ledger_after = "changed"
    creates = trace.run("d1-log")
    creates.groups[0].applied = None
    rerun = trace.run("d3-port-rerun")
    assert rerun.groups[0].plan is not None
    rerun.groups[0].plan = rerun.groups[0].plan.model_copy(update={"action": MutationAction.UPDATE})
    lines = trace.ledger_path.read_text(encoding="utf-8").splitlines()
    macro = next(line for line in lines if '"release_identity"' in line)
    twin = json.loads(macro)
    twin["event_id"] = new_story_event_id()
    for m in twin["milestones"]:
        m["milestone_id"] = new_milestone_id()
    copy_path = tmp_path / "story_ledger.jsonl"
    copy_path.write_text("\n".join([*lines, json.dumps(twin)]) + "\n", encoding="utf-8")
    trace.ledger_path = copy_path

    gates = broken(scenario, trace, registries)

    fails(
        gates,
        "unintended duplicate stories",
        "false story merges",
        "partial writes",
        "independent CREATEs",
        "idempotent rerun",
        "one story per indicator and period",
    )


def test_a_broken_daily_trace(
    scenario: Scenario, trace: ScenarioTrace, registries: Registries
) -> None:
    day3 = trace.daily("daily-d3")
    assert isinstance(day3.digest, DailyDigest) and isinstance(day3.packet, DailyDigestInput)
    items = list(day3.digest.items)
    first, second = items[0], items[1]
    stranger = new_story_event_id()
    items[0] = first.model_copy(
        update={
            "headline": f"{first.headline} up 99.9% by 31 March 2031",
            "section": DigestSection.WATCHLIST,
            "sources": (
                first.sources[0].model_copy(update={"url": "https://example.com/unoffered"}),
            ),
            "provenance": (
                first.provenance[0].model_copy(
                    update={"story_id": stranger, "source_urls": ("https://example.com/x",)}
                ),
                first.provenance[0].model_copy(update={"development_id": new_candidate_id()}),
                first.provenance[0].model_copy(
                    update={"development_id": trace.candidate_ids["port-jazan-quay-rerun"]}
                ),
            ),
        }
    )
    items[1] = second.model_copy(
        update={
            "provenance": (
                second.provenance[0].model_copy(
                    update={
                        "milestone_id": new_milestone_id(),
                        "decision": VerificationDecision.DUPLICATE,
                    }
                ),
            )
        }
    )
    items.append(items[1])
    items.append(second.model_copy(update={"entry_ref": "E99"}))
    bullets = (day3.digest.executive_summary[0].model_copy(update={"entry_refs": ("E77",)}),)
    day3.digest = day3.digest.model_copy(
        update={"items": tuple(items), "executive_summary": bullets}
    )
    day3.writer_calls = 0
    day3.ledger_after = "changed"
    day3.window = ReportingWindow.ending(
        day3.window.end + timedelta(hours=1), timezone="Asia/Dubai"
    )
    entry = day3.packet.entries[0]
    ineligible = DigestDevelopment.model_construct(
        **(entry.developments[0].model_dump() | {"report_eligible": False})
    )
    day3.packet = day3.packet.model_copy(
        update={
            "entries": (
                entry.model_copy(update={"developments": (ineligible,)}),
                *day3.packet.entries[1:],
                entry,
            )
        }
    )
    watch_day = trace.daily("daily-d1")
    assert isinstance(watch_day.packet, DailyDigestInput)
    watch_day.packet = watch_day.packet.model_copy(
        update={
            "entries": tuple(
                e.model_copy(update={"section": DigestSection.UPDATES})
                if e.section is DigestSection.WATCHLIST
                else e
                for e in watch_day.packet.entries
            )
        }
    )
    failing_day = trace.daily("daily-d2")
    failing_day.digest, failing_day.error = None, "ProviderError: down"

    gates = broken(scenario, trace, registries)

    daily = {name: gate for name, gate in gates.items() if gate.group.value.startswith("C")}
    fails(
        daily,
        "status as expected",
        "writer called",
        "ineligible",
        "REJECT / STALE / DUPLICATE",
        "section routing",
        "reportable MONITOR",
        "duplicate Daily body story",
        "unknown story / milestone / source",
        "provenance completeness",
        "invented numbers",
        "invented dates",
        "ledger changed",
        "windows differ",
    )


def test_a_broken_weekly_trace(
    scenario: Scenario, trace: ScenarioTrace, registries: Registries
) -> None:
    week = trace.weekly("week-1")
    assert isinstance(week.digest, WeeklyDigest) and isinstance(week.packet, WeeklyDigestInput)
    bundles = list(week.packet.bundles)
    asyad = next(b for b in bundles if b.developments[0].headline.startswith("Asyad Group in"))
    jazan = next(b for b in bundles if b.prior_milestones and len(b.week_milestones) > 1)
    macro = next(b for b in bundles if b.release is not None and b.release.expectations)
    assert macro.release is not None
    rebuilt = []
    landbridge = next(b for b in bundles if b.open_signal and not b.carry_forward)
    for b in bundles:
        if b is landbridge:
            b = b.model_copy(update={"section": WeeklySection.NEW_DEVELOPMENTS})
        if b is asyad:
            b = b.model_copy(update={"section": WeeklySection.WATCH_AHEAD})
        if b is jazan:
            b = b.model_copy(update={"week_milestones": tuple(reversed(b.week_milestones))})
        if b is macro:
            wrong = tuple(
                e.model_copy(update={"latest_value": 0.1}) for e in macro.release.expectations
            )
            b = b.model_copy(
                update={
                    "release": macro.release.model_copy(
                        update={
                            "expectations": wrong,
                            "stages": tuple(reversed(macro.release.stages)),
                            "reference_period": "2019",
                            "comparisons": tuple(
                                c.model_copy(update={"forecast_value": 0.2})
                                for c in macro.release.comparisons
                            ),
                        }
                    )
                }
            )
        rebuilt.append(b)
    rebuilt.append(rebuilt[-1])
    week.packet = week.packet.model_copy(update={"bundles": tuple(rebuilt)})
    items = list(week.digest.items)
    watch = next(i for i in items if i.section is WeeklySection.WATCH_AHEAD and i.carry_forward)
    items[items.index(watch)] = watch.model_copy(
        update={
            "headline": "Signed and completed on 31 March 2031",
            "what_changed": "Completed.",
            "milestone_ids": (new_milestone_id(),),
            "section": WeeklySection.NEW_DEVELOPMENTS,
        }
    )
    items.append(items[0])
    items.append(items[0].model_copy(update={"entry_ref": "E99"}))
    week.digest = week.digest.model_copy(update={"items": tuple(items)})
    week.packet_without_daily = "{}"
    week.writer_calls = 0
    week.ledger_after = "changed"
    day3 = trace.daily("daily-d3")
    assert isinstance(day3.digest, DailyDigest) and isinstance(day3.packet, DailyDigestInput)
    rumour_free = day3.packet.entries[0]
    day3.digest = day3.digest.model_copy(
        update={
            "omitted": (
                *day3.digest.omitted,
                day3.digest.omitted[0].model_copy(update={"development_ids": ("cnd_x",)}),
            )
        }
    )
    day3.packet = day3.packet.model_copy(
        update={
            "entries": (
                *day3.packet.entries,
                rumour_free.model_copy(
                    update={
                        "developments": (
                            rumour_free.developments[0].model_copy(
                                update={"development_id": "cnd_x"}
                            ),
                        )
                    }
                ),
            )
        }
    )
    quiet = trace.weekly("week-2-quiet")
    quiet.window = quiet.window.model_copy(update={"end": quiet.window.end + timedelta(days=1)})
    assert isinstance(quiet.packet, WeeklyDigestInput)
    quiet.packet = quiet.packet.model_copy(update={"window": quiet.window})
    empty = trace.weekly("week-3-empty")
    empty.digest, empty.error = None, "ProviderError: down"

    gates = broken(scenario, trace, registries)

    weekly = {name: gate for name, gate in gates.items() if gate.group.value.startswith("D")}
    fails(
        weekly,
        "status as expected",
        "writer called",
        "one bundle per story",
        "chronology reversals",
        "resolved MONITOR in Watch Ahead",
        "unresolved reportable MONITOR",
        "macro:",
        "Daily independence",
        "duplicate Weekly body story",
        "unknown story / milestone / source",
        "invented dates",
        "ledger changed",
        "windows differ",
    )


def test_a_broken_operational_trace(
    scenario: Scenario, trace: ScenarioTrace, registries: Registries
) -> None:
    trace.dailies[0].directory = Path("/elsewhere/digest")

    gates = broken(scenario, trace, registries, canonical=("before", "after"))

    fails(gates, "outside the scratch workdir", "canonical Story Ledger changed")


def test_further_broken_links(
    scenario: Scenario, trace: ScenarioTrace, registries: Registries
) -> None:
    # A frozen candidate that extraction never produced.
    park = trace.run("d1-log")
    park.extraction = park.extraction.model_copy(
        update={"decisions": park.extraction.decisions[1:]}
    )
    # A tracked item that lost its story link; one whose milestone is another verdict's.
    day1 = trace.daily("daily-d1")
    assert isinstance(day1.digest, DailyDigest) and isinstance(day1.packet, DailyDigestInput)
    items = list(day1.digest.items)
    new_items = next(i for i in items if i.section is DigestSection.NEW_DEVELOPMENTS)
    items[items.index(new_items)] = new_items.model_copy(
        update={"provenance": (new_items.provenance[0].model_copy(update={"story_id": None}),)}
    )
    watch = next(i for i in items if i.section is DigestSection.WATCHLIST)
    items[items.index(watch)] = watch.model_copy(
        update={"headline": "Carrier launches shuttle", "development": "It launched."}
    )
    day1.digest = day1.digest.model_copy(update={"items": tuple(items)})
    day3 = trace.daily("daily-d3")
    assert isinstance(day3.digest, DailyDigest) and isinstance(day3.packet, DailyDigestInput)
    quay_id = trace.candidate_ids["port-jazan-quay"]
    quay = next(i for i in day3.digest.items if i.provenance[0].development_id == quay_id)
    jazan = next(s for s in trace.stories if s.event_id == quay.provenance[0].story_id)
    award = jazan.milestones[0].milestone_id
    day3.digest = day3.digest.model_copy(
        update={
            "items": tuple(
                i.model_copy(
                    update={
                        "provenance": (i.provenance[0].model_copy(update={"milestone_id": award}),)
                    }
                )
                if i is quay
                else i
                for i in day3.digest.items
            )
        }
    )
    entry = day3.packet.entries[0]
    late = entry.developments[0].model_copy(
        update={"verified_at": day3.packet.window.end + timedelta(days=1)}
    )
    day3.packet = day3.packet.model_copy(
        update={
            "entries": (
                entry.model_copy(update={"developments": (late,)}),
                *day3.packet.entries[1:],
            )
        }
    )
    # A weekly item citing a source its bundle never offered.
    week = trace.weekly("week-1")
    assert isinstance(week.digest, WeeklyDigest)
    first = week.digest.items[0]
    wrong = first.sources[0].model_copy(update={"ref": "E99-S9"})
    week.digest = week.digest.model_copy(
        update={"items": (first.model_copy(update={"sources": (wrong,)}), *week.digest.items[1:])}
    )
    assert trace.group("no-such-development") is None

    gates = broken(scenario, trace, registries)

    fails(
        gates, "extraction contract", "provenance completeness", "reportable MONITOR", "ineligible"
    )
    weekly = {n: g for n, g in gates.items() if g.group.value.startswith("D")}
    fails(weekly, "unknown story / milestone / source")


def test_a_source_that_was_never_retrieved(trace: ScenarioTrace, registries: Registries) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        for run in raw["runs"]:
            for result in run["results"]:
                if result["key"] == "log-dsv-dammam":
                    result["url"] = "https://www.dsv.com/elsewhere"

    gates = broken(expecting(mutate), trace, registries)

    fails(gates, "provenance completeness")
    assert any("never retrieved" in f for g in gates.values() for f in g.failures)


def test_an_untracked_release_has_only_its_own_stage(
    trace: ScenarioTrace, registries: Registries
) -> None:
    from daily_digest.e2e.gates import _macro_problems

    packet = trace.weekly("week-1").packet
    assert isinstance(packet, WeeklyDigestInput)
    macro = next(b for b in packet.bundles if b.release is not None)
    assert _macro_problems("x", macro, registries, None, packet.window.end) == []
