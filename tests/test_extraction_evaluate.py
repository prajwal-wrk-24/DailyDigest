"""The manual evaluation command, driven without touching the network.

Uses a small custom fixture, not the real 26-case one - the real fixture's
own content is covered by ``test_evaluation.py``; this file covers the
command's plumbing: argument handling, exit codes, results-file writing.
"""

import json
from pathlib import Path

import httpx
import pytest

from daily_digest.config import Settings
from daily_digest.extraction import evaluate
from tests.factories_openai import API_SECRET, openai_output_text, openai_response
from tests.factories_search import json_response


def _write_fixture(tmp_path: Path, *rows: dict[str, object]) -> Path:
    path = tmp_path / "fixture.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _case_row(
    case_id: str, *, is_candidate: bool, event_type: str | None = None
) -> dict[str, object]:
    return {
        "id": case_id,
        "category": "test",
        "search_result": {
            "title": "A shipping headline",
            "url": "https://www.example-shipping-news.com/a",
            "publisher": "Example Shipping News",
            "snippet": "Some snippet.",
            "publication_date": "2026-02-25",
            "retrieved_at": "2026-03-01T09:00:00Z",
            "provider": "brave",
            "query_id": case_id,
        },
        "expected": {
            "is_candidate": is_candidate,
            "event_type": event_type,
            "entities": [],
            "event_date": None,
        },
    }


class TestEvaluate:
    def _patch_provider(self, monkeypatch: pytest.MonkeyPatch, *responses: httpx.Response) -> None:
        from daily_digest.providers.openai import OpenAIProvider

        queue = list(responses)

        def handler(request: httpx.Request) -> httpx.Response:
            return queue.pop(0) if len(queue) > 1 else queue[0]

        def factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model=kwargs.get("model", "gpt-6-luna"),  # type: ignore[arg-type]
                client=httpx.Client(transport=httpx.MockTransport(handler)),
                sleep=lambda _s: None,
            )

        monkeypatch.setattr(evaluate, "OpenAIProvider", factory)

    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def test_missing_api_key_exits_with_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(evaluate, "Settings", lambda: Settings(_env_file=None))
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=True))

        exit_code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        assert exit_code == 2
        assert "OPENAI_API_KEY" in capsys.readouterr().err

    def test_gates_pass_reports_and_writes_results(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(
                            {
                                "is_candidate": True,
                                "headline": "h",
                                "summary": "s",
                                "possible_event_date": None,
                                "entities": [],
                                "countries": [],
                                "business_lines": [],
                                "event_type": "SERVICE_LAUNCH",
                                "corridors": [],
                                "reason_for_candidate": "r",
                            }
                        )
                    ]
                )
            ),
        )
        fixture = _write_fixture(
            tmp_path, _case_row("c1", is_candidate=True, event_type="SERVICE_LAUNCH")
        )

        exit_code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert exit_code == 0
        assert "Relevant-event recall" in out
        assert "Candidate precision" in out
        assert "Event-type accuracy" in out
        results = list(tmp_path.glob("fixture_*.json"))
        assert len(results) == 1
        payload = json.loads(results[0].read_text())
        assert payload["relevant_event_recall"]["passed"] is True
        assert payload["cases"] == [
            {
                "case_id": "c1",
                "category": "test",
                "expected_is_candidate": True,
                "expected_event_type": "SERVICE_LAUNCH",
                "expected_event_date": None,
                "is_candidate": True,
                "event_type": "SERVICE_LAUNCH",
                "event_date": None,
                "corridors": [],
                "error": None,
            }
        ]

    def test_gate_failure_exits_non_zero(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        # The model always says no, but every case expects a candidate -
        # recall is 0%, well under the 90% gate.
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(
                            {
                                "is_candidate": False,
                                "headline": None,
                                "summary": None,
                                "possible_event_date": None,
                                "entities": [],
                                "countries": [],
                                "business_lines": [],
                                "event_type": None,
                                "corridors": [],
                                "reason_for_candidate": None,
                            }
                        )
                    ]
                )
            ),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=True))

        exit_code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        assert exit_code == 1
        assert "FAIL" in capsys.readouterr().out

    def test_auth_failure_is_counted_as_a_provider_failure_not_a_crash(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(monkeypatch, httpx.Response(401, text="{}"))
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=True))

        exit_code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert exit_code == 1
        assert "Provider execution failures  : 1" in out
        assert "Schema/validation failures   : 0" in out
        # Zero successful responses to evaluate: every quality gate must be
        # reported as NOT_MEASURABLE, never as a passing or failing rate.
        assert "NOT_MEASURABLE" in out
        results = list(tmp_path.glob("fixture_*.json"))
        payload = json.loads(results[0].read_text())
        assert payload["relevant_event_recall"]["status"] == "NOT_MEASURABLE"
        assert payload["relevant_event_recall"]["passed"] is False
        assert payload["schema_reliability"]["status"] == "NOT_MEASURABLE"

    def test_malformed_response_is_counted_as_a_schema_failure(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(monkeypatch, httpx.Response(200, text="not json"))
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=True))

        exit_code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert exit_code == 1
        assert "Provider execution failures  : 0" in out
        assert "Schema/validation failures   : 1" in out

    def test_blank_candidate_fields_are_counted_as_a_schema_failure(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        # is_candidate=True with no headline: ExtractionOutcome itself is
        # schema-valid, but assembling a CandidateEvent from it fails
        # (headline requires at least one character) - a ValidationError,
        # not a provider failure.
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(
                            {
                                "is_candidate": True,
                                "headline": None,
                                "summary": None,
                                "possible_event_date": None,
                                "entities": [],
                                "countries": [],
                                "business_lines": [],
                                "event_type": "SERVICE_LAUNCH",
                                "corridors": [],
                                "reason_for_candidate": None,
                            }
                        )
                    ]
                )
            ),
        )
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=True))

        exit_code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert exit_code == 1
        assert "Provider execution failures  : 0" in out
        assert "Schema/validation failures   : 1" in out

    def test_usage_is_aggregated_and_written_to_results(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(
            monkeypatch,
            json_response(
                openai_response(
                    output=[
                        openai_output_text(
                            {
                                "is_candidate": True,
                                "headline": "h",
                                "summary": "s",
                                "possible_event_date": None,
                                "entities": [],
                                "countries": [],
                                "business_lines": [],
                                "event_type": "SERVICE_LAUNCH",
                                "corridors": [],
                                "reason_for_candidate": "r",
                            }
                        )
                    ],
                    usage={
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "input_tokens_details": {"cached_tokens": 5},
                    },
                )
            ),
        )
        fixture = _write_fixture(
            tmp_path, _case_row("c1", is_candidate=True, event_type="SERVICE_LAUNCH")
        )

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "Total input tokens   : 100" in out
        assert "Total output tokens  : 20" in out
        assert "Total cached tokens  : 5" in out
        results = list(tmp_path.glob("fixture_*.json"))
        payload = json.loads(results[0].read_text())
        assert payload["usage"]["total_input_tokens"] == 100
        assert payload["usage"]["total_output_tokens"] == 20
        assert payload["usage"]["total_cached_tokens"] == 5

    def test_a_failed_call_contributes_no_usage(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(monkeypatch, httpx.Response(401, text="{}"))
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=True))

        evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "Total input tokens   : 0" in out
        assert "Average latency/call : 0.00s" in out

    def test_model_override_is_used_instead_of_configured_model(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        captured: dict[str, object] = {}

        def factory(api_key: object, **kwargs: object) -> object:
            captured.update(kwargs)
            from daily_digest.providers.openai import OpenAIProvider

            return OpenAIProvider(
                API_SECRET,
                model=kwargs["model"],  # type: ignore[arg-type]
                client=httpx.Client(
                    transport=httpx.MockTransport(
                        lambda r: json_response(
                            openai_response(
                                output=[
                                    openai_output_text(
                                        {
                                            "is_candidate": False,
                                            "headline": None,
                                            "summary": None,
                                            "possible_event_date": None,
                                            "entities": [],
                                            "countries": [],
                                            "business_lines": [],
                                            "event_type": None,
                                            "corridors": [],
                                            "reason_for_candidate": None,
                                        }
                                    )
                                ]
                            )
                        )
                    )
                ),
                sleep=lambda _s: None,
            )

        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.setattr(evaluate, "OpenAIProvider", factory)
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=False))

        evaluate.main(
            [
                "--fixture",
                str(fixture),
                "--results-dir",
                str(tmp_path),
                "--model",
                "some-other-model",
            ]
        )

        assert captured["model"] == "some-other-model"


class TestDomainSelection:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def test_government_regulation_uses_its_own_prompt_and_types(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from daily_digest.providers.openai import OpenAIProvider

        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return json_response(openai_response(output=[openai_output_text(_no_candidate())]))

        def factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model="gpt-6-luna",
                client=httpx.Client(transport=httpx.MockTransport(handler)),
                sleep=lambda _s: None,
            )

        monkeypatch.setattr(evaluate, "OpenAIProvider", factory)
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=False))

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
        assert body["instructions"].startswith("# Government & Regulation candidate extraction")
        assert "REGULATION_ADOPTED" in body["input"]
        assert "SERVICE_LAUNCH" not in body["input"]
        assert "(Government & Regulation)" in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("domain", "corridor_line"),
        [
            (
                "SHIPPING_MARITIME",
                "Configured trade corridors: Gulf-North Europe, Gulf-Indian Subcontinent, "
                "Red Sea-Suez\n",
            ),
            (
                "GOVERNMENT_REGULATION",
                "Configured trade corridors: Gulf-North Europe, Gulf-Indian Subcontinent, "
                "Red Sea-Suez\n",
            ),
            (
                "COMPETITORS_INFRASTRUCTURE",
                "Configured trade corridors: Gulf-North Europe, Gulf-Indian Subcontinent, "
                "Red Sea-Suez\n",
            ),
            (
                "TRADE_CORRIDORS",
                "Configured trade corridors: India-Middle East-Europe Economic Corridor, "
                "Middle Corridor, Iraq Development Road, GCC Railway, Hafeet Rail, "
                "UAE National Rail Network, Saudi Landbridge, Berbera Corridor\n",
            ),
        ],
    )
    def test_each_domain_is_given_only_its_own_corridors(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        domain: str,
        corridor_line: str,
    ) -> None:
        # Through the real entry point: the corridor list a domain's model sees
        # is the one the golden Shipping input pins, whatever corridors.yaml
        # holds for other domains.
        from daily_digest.providers.openai import OpenAIProvider

        monkeypatch.setenv("OPENAI_API_KEY", "x")
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return json_response(openai_response(output=[openai_output_text(_no_candidate())]))

        def factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model="gpt-6-luna",
                client=httpx.Client(transport=httpx.MockTransport(handler)),
                sleep=lambda _s: None,
            )

        monkeypatch.setattr(evaluate, "OpenAIProvider", factory)
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=False))

        evaluate.main(
            ["--domain", domain, "--fixture", str(fixture), "--results-dir", str(tmp_path)]
        )

        assert corridor_line in json.loads(requests[0].content)["input"]

    def test_each_domain_has_a_default_fixture(self) -> None:
        from daily_digest.models.enums import MonitoringDomain

        assert set(evaluate.DEFAULT_FIXTURES) == set(MonitoringDomain)


def _no_candidate() -> dict[str, object]:
    return {
        "is_candidate": False,
        "headline": None,
        "summary": None,
        "possible_event_date": None,
        "entities": [],
        "countries": [],
        "business_lines": [],
        "event_type": None,
        "corridors": [],
        "reason_for_candidate": None,
    }
