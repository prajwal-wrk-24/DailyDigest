"""The manual evaluation command, driven without touching the network.

Covers the command's plumbing - argument handling, failure classification,
exit codes, results files - against a small custom fixture. The real
fixture's own content is covered by ``test_verification_evaluation.py``.
"""

import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from daily_digest.config import Settings
from daily_digest.verification import evaluate
from daily_digest.verification.verifier import CandidateVerifier
from tests.factories_openai import openai_output_text, openai_response
from tests.factories_search import json_response
from tests.factories_verification import API_SECRET, verification_outcome

STORY_ID = "evt_01a0cd23-b1c9-73ef-9e68-e5b79ac7c08f"


def _case_row(
    case_id: str,
    *,
    decision: str = "NEW",
    matched: str | None = None,
    event_date: str | None = None,
    report_eligible: bool = True,
    should_track: bool = True,
    stories: list[dict[str, object]] | None = None,
    event_date_scored: bool = True,
) -> dict[str, object]:
    return {
        "id": case_id,
        "category": "test",
        "candidate": {
            "candidate_id": "cnd_01a0cd23-b1c9-73fb-b5ba-687b15a9e60f",
            "headline": "A shipping development",
            "summary": "Something concrete happened in Gulf shipping.",
            "publication_date": "2026-03-18",
            "possible_event_date": "2026-03-15",
            "entities": ["Maersk"],
            "countries": ["United Arab Emirates"],
            "business_lines": ["PORTS"],
            "intelligence_domain": "OCEAN_CARRIERS",
            "event_type": "SERVICE_LAUNCH",
            "corridors": [],
            "sources": [
                {
                    "url": "https://www.example-shipping-news.com/a",
                    "title": "A shipping development",
                    "publisher": "Example Shipping News",
                    "publication_date": "2026-03-18",
                    "tier": "TIER_2",
                    "source_type": "TRADE_PRESS",
                    "retrieved_at": "2026-03-20T09:00:00Z",
                }
            ],
            "reason_for_candidate": "A concrete Gulf shipping development.",
            "collection_method": "SEARCH",
        },
        "evidence": [],
        "stories": stories or [],
        "expected": {
            "decision": decision,
            "matched_story_id": matched,
            "event_date": event_date,
            "report_eligible": report_eligible,
            "should_track": should_track,
            "event_date_scored": event_date_scored,
        },
    }


def _write_fixture(tmp_path: Path, *rows: dict[str, object]) -> Path:
    path = tmp_path / "fixture.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


class TestEvaluateCommand:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def _patch_provider(
        self, monkeypatch: pytest.MonkeyPatch, *responses: httpx.Response
    ) -> list[httpx.Request]:
        from daily_digest.providers.openai import OpenAIProvider

        requests: list[httpx.Request] = []
        queue = list(responses)

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return queue.pop(0) if len(queue) > 1 else queue[0]

        def factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model=str(kwargs.get("model", "gpt-6-sol")),
                client=httpx.Client(transport=httpx.MockTransport(handler)),
                reasoning_effort=kwargs.get("reasoning_effort"),  # type: ignore[arg-type]
                sleep=lambda _seconds: None,
            )

        monkeypatch.setattr(evaluate, "OpenAIProvider", factory)
        return requests

    def test_missing_api_key_exits_cleanly(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(evaluate, "Settings", lambda: Settings(_env_file=None))
        fixture = _write_fixture(tmp_path, _case_row("c1"))

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        assert code == 2
        assert "OPENAI_API_KEY" in capsys.readouterr().err

    def test_all_gates_passing_exits_zero(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(verification_outcome(confirmed_event_date="2026-03-15"))
                    ]
                )
            ),
            json_response(
                openai_response(
                    output=[openai_output_text(verification_outcome(confirmed_event_date=None))]
                )
            ),
        )
        # Every gate needs a denominator, the invented-date gate included.
        fixture = _write_fixture(
            tmp_path, _case_row("c1", event_date="2026-03-15"), _case_row("c2", event_date=None)
        )

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert code == 0
        assert "Verification decision accuracy" in out
        assert "Invented dates               : 0 (of 1 cases" in out
        results = list(tmp_path.glob("fixture_*.json"))
        payload = json.loads(results[0].read_text())
        assert payload["verification_decision_accuracy"]["passed"] is True
        rows = payload["cases"]
        assert len(rows) == payload["total_cases"]
        for row in rows:
            assert row["verdict"]["decision"] == row["expected"]["decision"]
            assert set(row["verdict"]) >= {"reporting_rationale", "tracking_rationale"}

    def test_a_wrong_decision_fails_the_gate(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(openai_response(output=[openai_output_text(verification_outcome())])),
        )
        fixture = _write_fixture(
            tmp_path, _case_row("c1", decision="REJECT", report_eligible=False, should_track=False)
        )

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert code == 1
        assert "FAILED CASES" in out
        assert "decision NEW != REJECT" in out

    def test_a_provider_failure_is_classified_and_never_scored(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(monkeypatch, httpx.Response(401, text="{}"))
        fixture = _write_fixture(tmp_path, _case_row("c1"))

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert code == 1
        assert "Provider failures            : 1" in out
        assert "NOT_MEASURABLE" in out

    def test_a_contradictory_answer_is_its_own_bucket(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        # Two identical contradictory answers: the repair attempt fails too.
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(
                            verification_outcome(
                                decision="REJECT", report_eligible=True, should_track=True
                            )
                        )
                    ]
                )
            ),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1"))

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "Semantic (contradiction)     : 1" in out
        assert "Provider failures            : 0" in out

    def test_a_malformed_response_is_a_schema_failure(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(monkeypatch, httpx.Response(200, text="not json"))
        fixture = _write_fixture(tmp_path, _case_row("c1"))

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "Schema failures              : 1" in out

    def test_reasoning_effort_from_configuration_reaches_the_request(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests = self._patch_provider(
            monkeypatch,
            json_response(openai_response(output=[openai_output_text(verification_outcome())])),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1"))

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        assert json.loads(requests[0].content)["reasoning"] == {"effort": "high"}

    def test_plans_are_produced_but_never_applied(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(openai_response(output=[openai_output_text(verification_outcome())])),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1"))

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        assert "Mutation plans produced (not applied): 1" in capsys.readouterr().out

    def test_usage_is_reported_and_written(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[openai_output_text(verification_outcome())],
                    usage={
                        "input_tokens": 800,
                        "output_tokens": 250,
                        "input_tokens_details": {"cached_tokens": 40},
                        "output_tokens_details": {"reasoning_tokens": 180},
                    },
                )
            ),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1"))

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "Total input tokens   : 800" in out
        assert "of which reasoning : 180" in out
        payload = json.loads(next(tmp_path.glob("fixture_*.json")).read_text())
        assert payload["usage"]["total_reasoning_tokens"] == 180
        assert payload["usage"]["reasoning_effort"] == "high"

    def test_the_model_override_is_honoured(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests = self._patch_provider(
            monkeypatch,
            json_response(openai_response(output=[openai_output_text(verification_outcome())])),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1"))

        evaluate.main(
            [
                "--fixture",
                str(fixture),
                "--results-dir",
                str(tmp_path),
                "--model",
                "gpt-6-astra",
            ]
        )

        assert json.loads(requests[0].content)["model"] == "gpt-6-astra"

    def test_a_shortlist_miss_is_attributed_to_retrieval(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        # The case expects a match against a story the shortlist cannot
        # surface, because the pool contains nothing related.
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(openai_response(output=[openai_output_text(verification_outcome())])),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1", decision="NEW", matched=STORY_ID))

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "of which shortlist misses  : 1" in out
        assert "[not shortlisted]" in out

    def test_an_out_of_range_confidence_is_caught_before_assembly(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        # The wire schema carries no bounds (strict mode rejects them), so
        # semantic validation is what catches this - and it gets the repair
        # attempt rather than dying as a schema error.
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(output=[openai_output_text(verification_outcome(confidence=-1.0))])
            ),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1"))

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        assert "Semantic (contradiction)     : 1" in capsys.readouterr().out

    def test_an_unexpected_validation_error_does_not_abort_the_run(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        # A live run is long and expensive; one unanticipated bad case must
        # be recorded and stepped over, not take the other 25 with it.
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(openai_response(output=[openai_output_text(verification_outcome())])),
        )

        def explode(self: object, packet: object) -> None:
            raise ValidationError.from_exception_data("VerifiedEvent", [])

        monkeypatch.setattr(CandidateVerifier, "verify_one", explode)
        fixture = _write_fixture(tmp_path, _case_row("c1"), _case_row("c2"))

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert code == 1
        assert "Schema failures              : 2" in out

    def test_a_wrong_event_date_is_named_in_the_failure_list(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(verification_outcome(confirmed_event_date="2026-01-01"))
                    ]
                )
            ),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1", event_date="2026-03-15"))

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        assert code == 1
        assert "date 2026-01-01 != 2026-03-15" in capsys.readouterr().out

    def test_an_invented_date_fails_the_run_and_is_named(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(verification_outcome(confirmed_event_date="2026-03-18"))
                    ]
                )
            ),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1", event_date=None))

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert code == 1
        assert "invented date 2026-03-18 (evidence supports none)" in out
        assert "[gate = 0: FAIL]" in out
        payload = json.loads(next(tmp_path.glob("fixture_*.json")).read_text())
        assert payload["invented_dates"]["count"] == 1
        assert payload["invented_dates"]["passed"] is False

    def test_an_unlabelled_date_is_never_called_invented(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(verification_outcome(confirmed_event_date="2026-03-15"))
                    ]
                )
            ),
        )
        fixture = _write_fixture(
            tmp_path, _case_row("c1", event_date=None, event_date_scored=False)
        )

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "invented date" not in out
        assert "[gate = 0: NOT_MEASURABLE]" in out

    def test_imperfect_schema_reliability_fails_the_run(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        # Accuracy gates score only verdicts that were produced, so without
        # this a run could pass while most cases failed validation.
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        good = [
            json_response(
                openai_response(
                    output=[
                        openai_output_text(verification_outcome(confirmed_event_date="2026-03-15"))
                    ]
                )
            ),
            json_response(
                openai_response(
                    output=[openai_output_text(verification_outcome(confirmed_event_date=None))]
                )
            ),
        ]
        contradictory = json_response(
            openai_response(
                output=[
                    openai_output_text(
                        verification_outcome(
                            decision="REJECT", report_eligible=True, should_track=False
                        )
                    )
                ]
            )
        )
        self._patch_provider(monkeypatch, *good, contradictory, contradictory)
        fixture = _write_fixture(
            tmp_path,
            _case_row("c1", event_date="2026-03-15"),
            _case_row("c2", event_date=None),
            _case_row("c3", decision="REJECT", report_eligible=False, should_track=False),
        )

        code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        assert code == 1
        assert "Semantic (contradiction)     : 1" in capsys.readouterr().out

    def test_a_wrong_eligibility_or_tracking_flag_is_named(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(openai_response(output=[openai_output_text(verification_outcome())])),
        )
        fixture = _write_fixture(
            tmp_path, _case_row("c1", report_eligible=False, should_track=False)
        )

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "report_eligible True" in out
        assert "should_track True" in out


class TestDomainSelection:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def test_government_regulation_guidance_reaches_the_shared_verifier(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests = TestEvaluateCommand()._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(verification_outcome(confirmed_event_date="2026-03-15"))
                    ]
                )
            ),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1", event_date="2026-03-15"))

        evaluate.main(
            [
                "--domain",
                "GOVERNMENT_REGULATION",
                "--fixture",
                str(fixture),
                "--results-dir",
                str(tmp_path),
            ]
        )

        body = json.loads(requests[0].content)
        assert body["instructions"].startswith("# Candidate verification")
        assert "## Materiality guidance (Government & Regulation)" in body["input"]
        assert "## Source hierarchy (Government & Regulation)" in body["input"]
        assert "(Government & Regulation)" in capsys.readouterr().out

    def test_each_domain_has_a_default_fixture(self, repo_root: Path) -> None:
        from daily_digest.models.enums import MonitoringDomain

        assert set(evaluate.DEFAULT_FIXTURES) == set(MonitoringDomain)
