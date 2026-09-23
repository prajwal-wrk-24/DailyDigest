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
        results = list(tmp_path.glob("shipping_extraction_v1_*.json"))
        assert len(results) == 1
        payload = json.loads(results[0].read_text())
        assert payload["relevant_event_recall"]["passed"] is True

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

    def test_model_call_failure_is_counted_as_a_schema_failure_not_a_crash(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(monkeypatch, httpx.Response(401, text="{}"))
        fixture = _write_fixture(tmp_path, _case_row("c1", is_candidate=True))

        exit_code = evaluate.main(["--fixture", str(fixture), "--results-dir", str(tmp_path)])

        assert exit_code == 1
        assert "Schema/call failures        : 1" in capsys.readouterr().out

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
