"""Developing signals may be reported (ADR-0026).

MONITOR describes how established a development is, not whether executives
should hear about it. These tests pin the frozen relabelling of the existing
domain fixtures (made before any live rerun), the focused cross-domain MONITOR
fixture, and the evaluation harness's MONITOR measurements.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.config import (
    load_competitors_config,
    load_corridors_config,
    load_economic_zones_config,
    load_entity_aliases_config,
)
from daily_digest.models.enums import MonitoringDomain, VerificationDecision
from daily_digest.verification import evaluate
from daily_digest.verification.evaluation import (
    CaseOutcome,
    load_verification_cases,
    score,
)
from daily_digest.verification.shortlist import competitor_entity_key, corridor_key
from tests.factories import make_verified
from tests.factories_openai import openai_output_text, openai_response
from tests.factories_search import json_response
from tests.factories_verification import verification_outcome

CASES = Path(__file__).resolve().parent.parent / "evals" / "cases"
FOCUSED = CASES / "monitor_semantics_v2.jsonl"
FOCUSED_V1 = CASES / "monitor_semantics_v1.jsonl"

RELABELLED = {
    ("shipping_verification_v2", "shipping_verification_v3"): {"vcase-21-monitor-pending-approval"},
    ("government_regulation_verification_v1", "government_regulation_verification_v2"): {
        "grv-07-monitor-consultation"
    },
    (
        "competitors_infrastructure_verification_v1",
        "competitors_infrastructure_verification_v2",
    ): {"civ-06-monitor-concession-tender", "civ-14-first-party-conflicts-with-secondary"},
    ("logistics_verification_v3", "logistics_verification_v4"): {
        "lgv-20-monitor-acquisition-talks"
    },
}


# Every MONITOR is tracked (ADR-0026 amendment): the one existing label that
# said otherwise changes its tracking only, frozen before the final rerun.
RETRACKED = {
    ("logistics_verification_v4", "logistics_verification_v5"): {
        "lgv-15-reportable-not-trackable-contract"
    },
}


def _rows(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (CASES / f"{name}.jsonl").read_text().splitlines()]


class TestAdjudicatedRelabelling:
    @pytest.mark.parametrize(("pair", "changed"), list(RELABELLED.items()))
    def test_only_report_eligibility_of_adjudicated_monitors_changes(
        self, pair: tuple[str, str], changed: set[str]
    ) -> None:
        old, new = (_rows(name) for name in pair)
        assert [r["id"] for r in old] == [r["id"] for r in new]
        for before, after in zip(old, new, strict=True):
            if before["id"] not in changed:
                assert before == after
                continue
            assert {k: v for k, v in before.items() if k != "expected"} == {
                k: v for k, v in after.items() if k != "expected"
            }
            assert before["expected"] | {"report_eligible": True} == after["expected"]
            assert after["expected"]["decision"] == "MONITOR"
            assert after["expected"]["should_track"] is True

    @pytest.mark.parametrize(("pair", "changed"), list(RETRACKED.items()))
    def test_only_tracking_of_an_untracked_monitor_changes(
        self, pair: tuple[str, str], changed: set[str]
    ) -> None:
        old, new = (_rows(name) for name in pair)
        assert [r["id"] for r in old] == [r["id"] for r in new]
        for before, after in zip(old, new, strict=True):
            if before["id"] not in changed:
                assert before == after
                continue
            assert {k: v for k, v in before.items() if k != "expected"} == {
                k: v for k, v in after.items() if k != "expected"
            }
            assert before["expected"]["decision"] == "MONITOR"
            assert before["expected"]["should_track"] is False
            assert before["expected"] | {"should_track": True} == after["expected"]

    def test_the_harness_runs_the_adjudicated_versions(self) -> None:
        names = {path.name for path in evaluate.DEFAULT_FIXTURES.values()}
        versions = {new for _, new in RELABELLED} | {new for _, new in RETRACKED}
        latest = versions - {old for old, _ in RETRACKED}
        assert {f"{name}.jsonl" for name in latest} <= names

    def test_every_monitor_in_every_fixture_is_tracked(self) -> None:
        for path in (*evaluate.DEFAULT_FIXTURES.values(), FOCUSED):
            for case in load_verification_cases(path):
                if case.expected_decision is VerificationDecision.MONITOR:
                    assert case.expected_should_track, case.case_id


class TestFocusedFixture:
    def test_v2_keeps_every_v1_case_unchanged(self) -> None:
        v1 = FOCUSED_V1.read_text().splitlines()
        assert FOCUSED.read_text().splitlines()[: len(v1)] == v1

    def test_established_future_actions_are_new_whatever_the_domain(self) -> None:
        # State D: decided and announced today, taking effect later.
        future = [c for c in load_verification_cases(FOCUSED) if c.is_established_future_action]
        assert {c.domain for c in future} == set(MonitoringDomain) - {
            MonitoringDomain.MACROECONOMICS_TRADE  # the macro fixture's forecasts cover it
        }
        for case in future:
            assert case.expected_decision is VerificationDecision.NEW
            assert case.expected_report_eligible and case.expected_should_track
            assert case.expected_event_date is not None
            assert not case.stories

    def test_it_spans_every_v1_domain(self) -> None:
        cases = load_verification_cases(FOCUSED)
        assert {case.domain for case in cases} == set(MonitoringDomain)

    def test_it_holds_reportable_and_non_reportable_signals_and_traps(self) -> None:
        cases = load_verification_cases(FOCUSED)
        monitors = [c for c in cases if c.expected_decision is VerificationDecision.MONITOR]
        assert sum(c.expected_report_eligible for c in monitors) >= 6
        assert sum(not c.expected_report_eligible for c in monitors) >= 3
        rumours = [c for c in cases if c.is_weak_rumour]
        assert len(rumours) >= 4
        assert all(c.expected_decision is VerificationDecision.REJECT for c in rumours)

    def test_the_lifecycle_cases_are_offered_their_tracked_story(self) -> None:
        entity_key = competitor_entity_key(
            load_competitors_config("config"),
            load_economic_zones_config("config"),
            load_entity_aliases_config("config"),
        )
        corridors = corridor_key(load_corridors_config("config"))
        matched = [
            c for c in load_verification_cases(FOCUSED) if c.expected_matched_story_id is not None
        ]
        assert {c.expected_decision for c in matched} == {
            VerificationDecision.UPDATE,
            VerificationDecision.MONITOR,
            VerificationDecision.DUPLICATE,
        }
        for case in matched:
            packet = case.packet(entity_key=entity_key, corridor_key=corridors)
            assert case.expected_matched_story_id in packet.shortlist_ids, case.case_id
            assert all(s.current_status == "MONITORING" for s in case.stories)


class TestMonitorScoring:
    def _outcome(self, case_id: str, **verdict: object) -> CaseOutcome:
        case = next(c for c in load_verification_cases(FOCUSED) if c.case_id == case_id)
        fields: dict[str, object] = {
            "candidate": case.candidate,
            "decision": case.expected_decision,
            "canonical_event_id": case.expected_matched_story_id,
            "report_eligible": case.expected_report_eligible,
            "should_track": case.expected_should_track,
        } | verdict
        return CaseOutcome(case=case, verified=make_verified(**fields))

    def test_monitor_measurements(self) -> None:
        report = score(
            (
                self._outcome("mon-01-gov-draft-regulation"),
                self._outcome("mon-07-ez-early-study", report_eligible=True),
                self._outcome(
                    "mon-09-ci-social-media-claim",
                    decision=VerificationDecision.MONITOR,
                    should_track=True,
                ),
                self._outcome("mon-18-ci-first-party-award", decision=VerificationDecision.MONITOR),
                self._outcome(
                    "mon-20-sh-announced-future-service", decision=VerificationDecision.MONITOR
                ),
                self._outcome("mon-22-ci-awarded-later-operations"),
            )
        )
        assert (report.monitor_expected, report.monitor_decision_correct) == (2, 2)
        assert report.monitor_report_eligible_correct == 1
        assert report.monitor_tracking_correct == 2
        assert (report.weak_rumour_total, report.weak_rumour_as_monitor) == (1, 1)
        assert (report.confirmed_total, report.confirmed_left_monitor) == (3, 2)
        assert (report.future_action_total, report.future_action_as_monitor) == (2, 1)
        assert report.as_dict()["monitor"]["weak_rumours_as_monitor"] == 1
        assert report.as_dict()["monitor"]["established_future_actions_as_monitor"] == 1


class TestCrossDomainCommand:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def test_each_case_is_verified_with_its_own_domain_guidance(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from daily_digest.providers.openai import OpenAIProvider
        from tests.factories_openai import API_SECRET

        rows = [json.loads(line) for line in FOCUSED.read_text().splitlines()]
        fixture = tmp_path / "focused.jsonl"
        # a Government signal, a Competitors rumour, an announced Shipping service
        chosen = [rows[0], rows[8], rows[19]]
        fixture.write_text("".join(json.dumps(r) + "\n" for r in chosen))
        bodies: list[dict[str, object]] = []
        replies = [
            verification_outcome(
                decision="MONITOR", confirmed_event_date="2026-09-21", report_eligible=True
            ),
            verification_outcome(
                decision="MONITOR", confirmed_event_date=None, report_eligible=False
            ),
            verification_outcome(
                decision="NEW", confirmed_event_date="2026-11-02", report_eligible=True
            ),
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            reply = replies[len(bodies) - 1]
            return json_response(openai_response(output=[openai_output_text(reply)]))

        def factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model=str(kwargs["model"]),
                client=httpx.Client(transport=httpx.MockTransport(handler)),
                sleep=lambda _seconds: None,
            )

        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.setattr(evaluate, "OpenAIProvider", factory)

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "Materiality guidance (Government & Regulation)" in str(bodies[0]["input"])
        assert "Materiality guidance (Competitors & Infrastructure)" in str(bodies[1]["input"])
        assert "Weak rumour -> MONITOR       : 1 (of 1)  [gate = 0: FAIL]" in out
        assert "Future action -> MONITOR     : 0 (of 1)  [gate = 0: PASS]" in out
        assert code == 1
