"""The manual proof-of-concept command, driven without touching the network.

The command itself is run by a person against a real key. These tests cover
its logic - query selection, reporting, exit codes, artefact writing - so a
mistake surfaces here rather than after spending API quota.
"""

from pathlib import Path

import httpx
import pytest

from daily_digest.collection import poc
from daily_digest.collection.queries import build_shipping_queries
from daily_digest.config import (
    Settings,
    load_carriers_config,
    load_corridors_config,
    load_sources_config,
)
from daily_digest.models.enums import MonitoringDomain, QueryKind
from daily_digest.models.search import SearchQuery
from tests.factories_search import (
    API_SECRET,
    brave_payload,
    brave_result,
    json_response,
    make_carriers,
    make_corridors,
    make_sources,
)

POC_QUERY_COUNT = 3


@pytest.fixture
def real_queries(config_dir: Path) -> tuple[SearchQuery, ...]:
    return build_shipping_queries(
        carriers=load_carriers_config(config_dir),
        corridors=load_corridors_config(config_dir),
        sources=load_sources_config(config_dir).for_domain(MonitoringDomain.SHIPPING_MARITIME),
    )


class TestQuerySelection:
    def test_picks_the_three_demonstration_queries(
        self, real_queries: tuple[SearchQuery, ...]
    ) -> None:
        chosen = poc.select_poc_queries(real_queries)

        assert [q.query_id for q in chosen] == list(
            poc.POC_QUERY_IDS[MonitoringDomain.SHIPPING_MARITIME]
        )

    def test_covers_one_carrier_one_theme_one_mandatory_source(
        self, real_queries: tuple[SearchQuery, ...]
    ) -> None:
        # Exactly what the acceptance test asks to see demonstrated.
        kinds = [q.kind for q in poc.select_poc_queries(real_queries)]

        assert kinds == [QueryKind.CARRIER, QueryKind.THEMATIC, QueryKind.MANDATORY_SOURCE]

    def test_is_small_to_limit_api_spend(self, real_queries: tuple[SearchQuery, ...]) -> None:
        assert len(poc.select_poc_queries(real_queries)) == POC_QUERY_COUNT

    def test_falls_back_by_kind_when_named_ids_are_absent(self) -> None:
        # Renaming a carrier in config must not break the command.
        queries = build_shipping_queries(
            carriers=make_carriers("Some Other Carrier"),
            corridors=make_corridors("Gulf-Asia"),
            sources=make_sources("example.ae"),
        )

        chosen = poc.select_poc_queries(queries)

        assert [q.kind for q in chosen] == [
            QueryKind.CARRIER,
            QueryKind.THEMATIC,
            QueryKind.MANDATORY_SOURCE,
        ]


class TestMain:
    def _patch_provider(self, monkeypatch: pytest.MonkeyPatch, *responses: httpx.Response) -> None:
        """Replace the Brave provider with one on a scripted transport."""
        from daily_digest.providers.brave import BraveSearchProvider

        queue = list(responses)

        def handler(request: httpx.Request) -> httpx.Response:
            return queue.pop(0) if len(queue) > 1 else queue[0]

        def factory(name: str, **kwargs: object) -> BraveSearchProvider:
            self.requested_providers.append(name)
            return BraveSearchProvider(
                API_SECRET,
                client=httpx.Client(transport=httpx.MockTransport(handler)),
                capture_raw=bool(kwargs.get("capture_raw")),
                sleep=lambda _s: None,
            )

        self.requested_providers: list[str] = []
        monkeypatch.setattr(poc, "build_search_provider", factory)

    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def test_missing_api_key_exits_with_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
        # Ignore any real .env a developer may have, so the assertion is
        # about the code path and not about the machine it runs on.
        monkeypatch.setattr(poc, "Settings", lambda: Settings(_env_file=None))

        assert poc.main([]) == 2
        assert "BRAVE_SEARCH_API_KEY" in capsys.readouterr().err

    def test_successful_run_reports_and_exits_zero(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.setattr(poc, "write_run_artifacts", lambda *a, **k: tmp_path)
        self._patch_provider(monkeypatch, json_response(brave_payload(brave_result())))

        exit_code = poc.main(["--max-results", "2"])

        out = capsys.readouterr().out
        assert exit_code == 0
        assert "=== QUERIES (3) ===" in out
        assert "=== NORMALISED RESULTS" in out
        assert "=== MANDATORY SOURCE COVERAGE ===" in out
        assert "=== USAGE TELEMETRY ===" in out
        assert "provider      : brave" in out

    def test_brave_is_the_default_provider(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(poc, "write_run_artifacts", lambda *a, **k: tmp_path)
        self._patch_provider(monkeypatch, json_response(brave_payload(brave_result())))

        poc.main([])

        assert self.requested_providers == ["brave"]

    def test_provider_can_be_selected_explicitly(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(poc, "write_run_artifacts", lambda *a, **k: tmp_path)
        self._patch_provider(monkeypatch, json_response(brave_payload(brave_result())))

        poc.main(["--provider", "exa"])

        assert self.requested_providers == ["exa"]

    def test_missing_exa_key_exits_with_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.delenv("EXA_API_KEY", raising=False)
        monkeypatch.setattr(poc, "Settings", lambda: Settings(_env_file=None))

        assert poc.main(["--provider", "exa"]) == 2
        assert "EXA_API_KEY" in capsys.readouterr().err

    def test_an_unknown_provider_is_refused_by_the_parser(self) -> None:
        with pytest.raises(SystemExit):
            poc.main(["--provider", "both"])

    def test_reports_coverage_for_every_mandatory_source(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.setattr(poc, "write_run_artifacts", lambda *a, **k: tmp_path)
        self._patch_provider(monkeypatch, json_response(brave_payload()))

        poc.main([])

        out = capsys.readouterr().out
        # Only one of four mandatory sources is queried by the tiny PoC set;
        # the other three must still appear, explicitly excluded from this
        # deliberately scoped run rather than reported as failed.
        assert out.count("NO_NEW_CONTENT") == 1
        assert out.count("NOT_ATTEMPTED") == 3
        assert out.count("SOURCE_FAILED") == 0

    def test_failing_queries_exit_non_zero(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.setattr(poc, "write_run_artifacts", lambda *a, **k: tmp_path)
        self._patch_provider(monkeypatch, httpx.Response(401, text="{}"))

        assert poc.main([]) == 1
        assert "=== ERRORS ===" in capsys.readouterr().out

    def test_writes_artefacts_to_the_runs_directory(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        captured: dict[str, object] = {}

        def fake_write(result: object, **kwargs: object) -> Path:
            captured.update(kwargs)
            return tmp_path

        monkeypatch.setattr(poc, "write_run_artifacts", fake_write)
        self._patch_provider(monkeypatch, json_response(brave_payload(brave_result())))

        poc.main([])

        assert str(captured["runs_dir"]) == "runs"
        assert captured["research_run"] is not None
