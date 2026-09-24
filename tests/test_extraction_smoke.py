"""The manual collection-then-extraction smoke test, driven without touching
the network. Real running requires both API keys; these tests cover the
command's plumbing so a mistake surfaces here rather than after spending
quota on both providers.
"""

from pathlib import Path

import httpx
import pytest

from daily_digest.config import Settings
from daily_digest.extraction import smoke
from tests.factories_openai import API_SECRET, openai_output_text, openai_response
from tests.factories_search import brave_payload, brave_result, json_response

_NO_CANDIDATE_OUTCOME: dict[str, object] = {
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


class TestSmoke:
    def _patch_providers(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        brave_responses: tuple[httpx.Response, ...],
        openai_responses: tuple[httpx.Response, ...],
    ) -> None:
        from daily_digest.providers.brave import BraveSearchProvider
        from daily_digest.providers.openai import OpenAIProvider

        brave_queue = list(brave_responses)

        def brave_handler(request: httpx.Request) -> httpx.Response:
            return brave_queue.pop(0) if len(brave_queue) > 1 else brave_queue[0]

        def brave_factory(name: str, **kwargs: object) -> BraveSearchProvider:
            self.requested_providers.append(name)
            return BraveSearchProvider(
                API_SECRET,
                client=httpx.Client(transport=httpx.MockTransport(brave_handler)),
                sleep=lambda _s: None,
            )

        openai_queue = list(openai_responses)

        def openai_handler(request: httpx.Request) -> httpx.Response:
            return openai_queue.pop(0) if len(openai_queue) > 1 else openai_queue[0]

        def openai_factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model=kwargs.get("model", "gpt-6-luna"),  # type: ignore[arg-type]
                client=httpx.Client(transport=httpx.MockTransport(openai_handler)),
                sleep=lambda _s: None,
            )

        self.requested_providers: list[str] = []
        monkeypatch.setattr(smoke, "build_search_provider", brave_factory)
        monkeypatch.setattr(smoke, "OpenAIProvider", openai_factory)

    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def test_missing_brave_key_exits_with_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.setattr(smoke, "Settings", lambda: Settings(_env_file=None))

        assert smoke.main([]) == 2
        assert "BRAVE_SEARCH_API_KEY" in capsys.readouterr().err

    def test_missing_openai_key_exits_with_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(smoke, "Settings", lambda: Settings(_env_file=None))

        assert smoke.main([]) == 2
        assert "OPENAI_API_KEY" in capsys.readouterr().err

    def test_missing_exa_key_exits_with_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.delenv("EXA_API_KEY", raising=False)
        monkeypatch.setattr(smoke, "Settings", lambda: Settings(_env_file=None))

        assert smoke.main(["--provider", "exa"]) == 2
        assert "EXA_API_KEY" in capsys.readouterr().err

    def test_provider_selection_reaches_collection(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.setattr(smoke, "write_run_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_extraction_artifacts", lambda *a, **k: tmp_path)
        self._patch_providers(
            monkeypatch,
            brave_responses=(json_response(brave_payload()),),
            openai_responses=(json_response(openai_response(output=[])),),
        )

        smoke.main([])
        smoke.main(["--provider", "exa"])

        assert self.requested_providers == ["brave", "exa"]

    def test_successful_run_reports_both_stages_and_exits_zero(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.setattr(smoke, "write_run_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_extraction_artifacts", lambda *a, **k: tmp_path)
        self._patch_providers(
            monkeypatch,
            brave_responses=(json_response(brave_payload(brave_result())),),
            openai_responses=(
                json_response(
                    openai_response(
                        output=[openai_output_text(_NO_CANDIDATE_OUTCOME | {"is_candidate": False})]
                    )
                ),
            ),
        )

        exit_code = smoke.main([])

        out = capsys.readouterr().out
        assert exit_code == 0
        assert "=== COLLECTED" in out
        assert "=== EXTRACTION DECISIONS" in out
        assert "repeated pages were not extracted again" in out
        assert "=== EXTRACTION USAGE TELEMETRY ===" in out
        assert "artefacts written to" in out

    def test_a_real_candidate_is_reported(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.setattr(smoke, "write_run_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_extraction_artifacts", lambda *a, **k: tmp_path)
        self._patch_providers(
            monkeypatch,
            brave_responses=(json_response(brave_payload(brave_result())),),
            openai_responses=(
                json_response(
                    openai_response(
                        output=[
                            openai_output_text(
                                {
                                    "is_candidate": True,
                                    "headline": "Maersk adds Jebel Ali call",
                                    "summary": "A weekly service change.",
                                    "possible_event_date": None,
                                    "entities": ["Maersk"],
                                    "countries": [],
                                    "business_lines": [],
                                    "event_type": "SERVICE_LAUNCH",
                                    "corridors": [],
                                    "reason_for_candidate": "Concrete change.",
                                }
                            )
                        ]
                    )
                ),
            ),
        )

        exit_code = smoke.main([])

        out = capsys.readouterr().out
        assert exit_code == 0
        assert "CANDIDATE" in out
        assert "Maersk adds Jebel Ali call" in out

    def test_extraction_failures_exit_non_zero(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.setattr(smoke, "write_run_artifacts", lambda *a, **k: tmp_path)
        monkeypatch.setattr(smoke, "write_extraction_artifacts", lambda *a, **k: tmp_path)
        self._patch_providers(
            monkeypatch,
            brave_responses=(json_response(brave_payload(brave_result())),),
            openai_responses=(httpx.Response(401, text="{}"),),
        )

        exit_code = smoke.main([])

        assert exit_code == 1
        assert "=== EXTRACTION ERRORS ===" in capsys.readouterr().out
