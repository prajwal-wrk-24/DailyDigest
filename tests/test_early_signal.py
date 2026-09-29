"""The early-signal extraction readiness check (Milestone 9A).

Scoring and the fixture's own integrity are pure and tested here; the command
is driven with a mocked OpenAI transport, never the network.
"""

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.config import Settings, load_monitoring_domains_config
from daily_digest.extraction import early_signal
from daily_digest.extraction.early_signal import (
    DEFAULT_FIXTURE,
    GATES,
    EarlySignalCase,
    EarlySignalFixtureError,
    load_early_signal_cases,
    score_early_signals,
)
from daily_digest.extraction.evaluation import CaseOutcome, LabelledCase
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.extraction import ExtractionDecision
from tests.factories import make_candidate
from tests.factories_extraction import make_search_result
from tests.factories_openai import API_SECRET, openai_output_text, openai_response
from tests.factories_search import json_response

REPO = Path(__file__).resolve().parent.parent


def _case(signal: str, *, event_date: date | None = None, case_id: str = "c") -> EarlySignalCase:
    return EarlySignalCase(
        case=LabelledCase(
            case_id=case_id,
            category="test",
            search_result=make_search_result(),
            expected_is_candidate=signal != "weak",
            expected_event_type=None,
            expected_entities=(),
            expected_event_date=event_date,
        ),
        domain=MonitoringDomain.SHIPPING_MARITIME,
        signal=signal,  # type: ignore[arg-type]
    )


def _admitted(item: EarlySignalCase, *, event_date: date | None = None) -> CaseOutcome:
    return CaseOutcome(
        case=item.case,
        decision=ExtractionDecision(
            query_id="q",
            is_candidate=True,
            candidate=make_candidate(possible_event_date=event_date),
        ),
    )


def _declined(item: EarlySignalCase) -> CaseOutcome:
    return CaseOutcome(
        case=item.case, decision=ExtractionDecision(query_id="q", is_candidate=False)
    )


class TestFixture:
    def test_the_frozen_fixture_covers_every_class_and_domain(self) -> None:
        cases = load_early_signal_cases(REPO / DEFAULT_FIXTURE)

        signals = [c.signal for c in cases]
        assert len(cases) == 26
        assert signals.count("developing") == 13
        assert signals.count("established_future") == 6
        assert signals.count("weak") == 7
        assert {c.domain for c in cases} == set(MonitoringDomain)
        assert len({c.case.case_id for c in cases}) == len(cases)

    def test_every_case_names_a_configured_domain(self) -> None:
        domains = load_monitoring_domains_config(REPO / "config")
        for item in load_early_signal_cases(REPO / DEFAULT_FIXTURE):
            assert domains.get(item.domain).label

    def test_every_labelled_date_appears_in_its_snippet(self) -> None:
        """A date label the text does not state would hide an invented date."""
        for item in load_early_signal_cases(REPO / DEFAULT_FIXTURE):
            expected = item.case.expected_event_date
            if expected is not None:
                text = item.case.search_result.snippet or ""
                assert f"{expected.day} " in text and str(expected.year) in text, item.case.case_id

    def _write(self, tmp_path: Path, **changes: Any) -> Path:
        row = json.loads((REPO / DEFAULT_FIXTURE).read_text("utf-8").splitlines()[0])
        row.update(changes)
        path = tmp_path / "fixture.jsonl"
        path.write_text("\n" + json.dumps(row) + "\n", "utf-8")
        return path

    def test_an_unknown_signal_class_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(EarlySignalFixtureError, match="unknown signal class"):
            load_early_signal_cases(self._write(tmp_path, signal="maybe"))

    def test_a_label_contradicting_its_class_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(EarlySignalFixtureError, match="must be labelled"):
            load_early_signal_cases(self._write(tmp_path, signal="weak"))


class TestScoring:
    def test_all_gates_pass_when_signals_are_admitted_and_traps_declined(self) -> None:
        dev, est, weak = _case("developing"), _case("established_future"), _case("weak")
        report = score_early_signals(
            [(dev, _admitted(dev)), (est, _admitted(est)), (weak, _declined(weak))]
        )

        assert report.passed
        assert report.developing_recall == 1.0
        assert report.established_future_recall == 1.0
        assert report.weak_false_positives == 0
        assert set(report.gates()) == set(GATES)

    def test_a_weak_trap_admitted_fails_the_false_positive_gate(self) -> None:
        dev, est, weak = _case("developing"), _case("established_future"), _case("weak")
        report = score_early_signals(
            [(dev, _admitted(dev)), (est, _admitted(est)), (weak, _admitted(weak))]
        )

        assert report.weak_false_positives == 1
        assert report.gates()["weak_false_positives"] == (1, False)
        assert not report.passed

    def test_developing_recall_below_ninety_percent_fails(self) -> None:
        developing = [_case("developing", case_id=f"d{i}") for i in range(10)]
        est, weak = _case("established_future"), _case("weak")
        results = [(c, _admitted(c)) for c in developing[:8]]
        results += [(c, _declined(c)) for c in developing[8:]]
        results += [(est, _admitted(est)), (weak, _declined(weak))]

        report = score_early_signals(results)

        assert report.developing_recall == 0.8
        assert not report.gates()["developing_recall"][1]

    def test_one_declined_established_future_action_fails(self) -> None:
        dev, est, weak = _case("developing"), _case("established_future"), _case("weak")
        report = score_early_signals(
            [(dev, _admitted(dev)), (est, _declined(est)), (weak, _declined(weak))]
        )

        assert not report.gates()["established_future_recall"][1]

    def test_an_invented_date_fails(self) -> None:
        dev, est, weak = _case("developing"), _case("established_future"), _case("weak")
        report = score_early_signals(
            [
                (dev, _admitted(dev, event_date=date(2026, 9, 1))),
                (est, _admitted(est)),
                (weak, _declined(weak)),
            ]
        )

        assert report.gates()["invented_dates"] == (1, False)

    def test_failures_and_unmeasurable_classes_never_pass(self) -> None:
        dev = _case("developing")
        failed = CaseOutcome(case=dev.case, decision=None, failure_stage="provider", error="x")
        report = score_early_signals([(dev, failed)])

        gates = report.gates()
        assert gates["developing_recall"] == (None, False)
        assert gates["established_future_recall"] == (None, False)
        assert gates["weak_false_positives"] == (0, False)
        assert gates["provider_failures"] == (1, False)


def _reply(is_candidate: bool) -> httpx.Response:
    return json_response(
        openai_response(
            output=[
                openai_output_text(
                    {
                        "is_candidate": is_candidate,
                        "headline": "h" if is_candidate else None,
                        "summary": "s" if is_candidate else None,
                        "possible_event_date": None,
                        "entities": [],
                        "countries": [],
                        "business_lines": [],
                        "event_type": "SERVICE_LAUNCH" if is_candidate else None,
                        "corridors": [],
                        "reason_for_candidate": "r" if is_candidate else None,
                    }
                )
            ]
        )
    )


class TestCommand:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def _fixture(self, tmp_path: Path) -> Path:
        rows = []
        for case_id, signal in (("d", "developing"), ("e", "established_future"), ("w", "weak")):
            rows.append(
                {
                    "id": case_id,
                    "domain": "SHIPPING_MARITIME",
                    "signal": signal,
                    "category": "test",
                    "search_result": {
                        "title": "A shipping headline",
                        "url": f"https://www.example-shipping-news.com/{case_id}",
                        "retrieved_at": "2026-09-27T09:00:00Z",
                        "provider": "brave",
                        "query_id": case_id,
                    },
                    "expected": {"is_candidate": signal != "weak"},
                }
            )
        path = tmp_path / "fixture.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), "utf-8")
        return path

    def _patch(self, monkeypatch: pytest.MonkeyPatch, *responses: httpx.Response) -> None:
        from daily_digest.providers.openai import OpenAIProvider

        queue = list(responses)

        def factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model=str(kwargs["model"]),
                client=httpx.Client(transport=httpx.MockTransport(lambda _r: queue.pop(0))),
                sleep=lambda _s: None,
            )

        monkeypatch.setattr(early_signal, "OpenAIProvider", factory)

    def test_a_passing_run_exits_zero_and_writes_results(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._patch(monkeypatch, _reply(True), _reply(True), _reply(False))

        code = early_signal.main(
            ["--fixture", str(self._fixture(tmp_path)), "--results-dir", str(tmp_path / "out")]
        )

        assert code == 0
        written = json.loads(next((tmp_path / "out").glob("*.json")).read_text("utf-8"))
        assert all(g["passed"] for g in written["gates"].values())
        signals = [c["signal"] for c in written["cases"]]
        assert signals == ["developing", "established_future", "weak"]
        assert "PASS" in capsys.readouterr().out

    def test_a_failing_run_exits_one(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._patch(monkeypatch, _reply(False), _reply(True), _reply(True))

        code = early_signal.main(
            ["--fixture", str(self._fixture(tmp_path)), "--results-dir", str(tmp_path / "out")]
        )

        assert code == 1

    def test_a_provider_error_is_reported_per_case(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._patch(monkeypatch, *(httpx.Response(401, text="{}") for _ in range(3)))

        code = early_signal.main(
            ["--fixture", str(self._fixture(tmp_path)), "--results-dir", str(tmp_path / "out")]
        )

        assert code == 1
        assert "ERROR(provider)" in capsys.readouterr().out

    def test_a_missing_key_exits_two(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(early_signal, "Settings", lambda: Settings(_env_file=None))

        assert early_signal.main(["--fixture", str(self._fixture(tmp_path))]) == 2
