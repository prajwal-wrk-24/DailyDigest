"""The M5.4 live failure shape, reproduced offline through the real smoke pipeline.

In the Milestone 5.4 live run, two rail-flavoured Trade Corridors queries
returned the same Fujairah-ICAD launch from many outlets, several pages twice.
Every page was extracted, every copy verified NEW against the empty ledger,
and two copies would have opened two stories. Here the same shape - repeated
pages across queries, several outlets, one launch - is driven through
``verification.smoke.main`` with mocked transports that count every call, and
must come out as one extraction per page, one verification and at most one
CREATE.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.collection.poc import select_poc_queries
from daily_digest.collection.queries import build_domain_queries
from daily_digest.config import (
    load_app_config,
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.ledger.store import STORY_LEDGER_FILENAME, StoryLedger
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.verification import ConsolidationResult, EventTypeDisagreement
from daily_digest.verification import artifacts, smoke
from daily_digest.verification.consolidation import ConsolidationInvariantError
from tests.factories import make_candidate
from tests.factories_openai import API_SECRET, openai_output_text, openai_response
from tests.factories_search import brave_payload, brave_result, json_response
from tests.factories_verification import verification_outcome

ZAWYA = "https://www.zawya.com/en/business/transport/etihad-rail-fujairah-icad"
ZAWYA_TRACKED = f"{ZAWYA}?utm_source=rss&utm_medium=feed"
GULF_BUSINESS = "https://www.gulfbusiness.com/ad-ports-etihad-rail-inland-connection"
INDEXBOX = "https://www.indexbox.io/blog/etihad-rail-fujairah-icad-link/"
COMMENTARY = "https://www.example-think-tank.com/uae-rail-outlook"

_NO_CANDIDATE: dict[str, object] = {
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


def _launch(headline: str, summary: str, entities: list[str]) -> dict[str, object]:
    return {
        "is_candidate": True,
        "headline": headline,
        "summary": summary,
        "possible_event_date": None,
        "entities": entities,
        "countries": ["United Arab Emirates"],
        "business_lines": ["LOGISTICS"],
        "event_type": "CORRIDOR_SERVICE_LAUNCH",
        "corridors": [],
        "reason_for_candidate": "A new port-to-inland rail service in the UAE.",
    }


# What Luna says about each page: three outlets, one launch, three wordings.
EXTRACTIONS: dict[str, dict[str, object]] = {
    ZAWYA: _launch(
        "Etihad Rail and AD Ports launch rail service connecting Fujairah Terminals to ICAD",
        "Etihad Rail and AD Ports Group launched a rail freight service linking Fujairah "
        "Terminals with the Industrial City of Abu Dhabi (ICAD).",
        ["Etihad Rail", "AD Ports Group", "Fujairah Terminals", "ICAD"],
    ),
    GULF_BUSINESS: _launch(
        "AD Ports and Etihad Rail begin new inland rail connection from Fujairah",
        "AD Ports and Etihad Rail began an inland rail connection linking Fujairah "
        "Terminals with ICAD for container traffic.",
        ["AD Ports", "Etihad Rail"],
    ),
    INDEXBOX: _launch(
        "UAE's Etihad Rail opens Fujairah-ICAD container rail link",
        "Etihad Rail opened a container rail link between Fujairah and ICAD in partnership "
        "with AD Ports Group.",
        ["Etihad Rail", "AD Ports Group"],
    ),
    COMMENTARY: _NO_CANDIDATE,
}


def _page(url: str, title: str) -> dict[str, Any]:
    return brave_result(url=url, title=title, description=title, page_age=None)


class TestTheM54FailureShape:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.setenv("OPENAI_API_KEY", "x")

    @pytest.fixture
    def calls(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
        """Wire both providers to counting mocks and return the call log."""
        from daily_digest.providers.brave import BraveSearchProvider
        from daily_digest.providers.openai import OpenAIProvider

        config = repo_root / "config"
        plan = select_poc_queries(
            build_domain_queries(
                MonitoringDomain.TRADE_CORRIDORS,
                domains=load_monitoring_domains_config(config),
                sources=load_sources_config(config),
                carriers=load_carriers_config(config),
                corridors=load_corridors_config(config),
                competitors=load_competitors_config(config),
                max_queries=load_app_config(config).collection.max_queries_per_run,
            ),
            MonitoringDomain.TRADE_CORRIDORS,
        )
        texts = {query.query_id: query.text for query in plan}
        # The two rail themes return the same story, one page of it twice
        # (once with tracking parameters); a corridor query returns commentary.
        pages = {
            texts["theme:etihad-rail-freight"]: [
                _page(ZAWYA, "Etihad Rail and AD Ports launch Fujairah-ICAD service"),
                _page(GULF_BUSINESS, "AD Ports and Etihad Rail begin inland rail connection"),
            ],
            texts["theme:rail-sea-intermodal"]: [
                _page(ZAWYA_TRACKED, "Etihad Rail and AD Ports launch Fujairah-ICAD service"),
                _page(INDEXBOX, "Etihad Rail opens Fujairah-ICAD container rail link"),
            ],
            texts["corridor:middle-corridor"]: [_page(COMMENTARY, "The outlook for UAE rail")],
        }
        log: dict[str, list[str]] = {"discovery": [], "evidence": [], "luna": [], "sol": []}

        def brave_handler(request: httpx.Request) -> httpx.Response:
            q = request.url.params["q"]
            log["discovery" if q in texts.values() else "evidence"].append(q)
            return json_response(brave_payload(*pages.get(q, [])))

        def openai_handler(request: httpx.Request) -> httpx.Response:
            body = request.content.decode()
            if "VerificationOutcome" in body:
                log["sol"].append(body)
                payload: dict[str, object] = verification_outcome(
                    confirmed_event_date=None, verified_source_urls=[]
                )
            else:
                url = next(u for u in EXTRACTIONS if f"URL: {u}" in body)
                log["luna"].append(url)
                payload = EXTRACTIONS[url]
            return json_response(openai_response(output=[openai_output_text(payload)]))

        def brave_factory(api_key: object, **kwargs: object) -> BraveSearchProvider:
            return BraveSearchProvider(
                API_SECRET,
                client=httpx.Client(transport=httpx.MockTransport(brave_handler)),
                sleep=lambda _seconds: None,
            )

        def openai_factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model=str(kwargs.get("model", "gpt-6-luna")),
                client=httpx.Client(transport=httpx.MockTransport(openai_handler)),
                reasoning_effort=kwargs.get("reasoning_effort"),  # type: ignore[arg-type]
                sleep=lambda _seconds: None,
            )

        monkeypatch.setattr(smoke, "BraveSearchProvider", brave_factory)
        monkeypatch.setattr(smoke, "OpenAIProvider", openai_factory)
        return log

    @pytest.fixture
    def runs(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """Send every artefact to a temporary runs directory."""
        runs_dir = tmp_path / "runs"
        for name in (
            "write_run_artifacts",
            "write_extraction_artifacts",
            "write_verification_artifacts",
            "write_consolidation_artifacts",
        ):
            original = getattr(smoke, name)

            def redirected(*args: Any, _original: Any = original, **kwargs: Any) -> Path:
                return _original(*args, **(kwargs | {"runs_dir": runs_dir}))  # type: ignore[no-any-return]

            monkeypatch.setattr(smoke, name, redirected)
        return runs_dir

    def _run(self, *extra: str) -> int:
        return smoke.main(["--domain", "TRADE_CORRIDORS", "--max-candidates", "10", *extra])

    def test_a_page_found_by_two_queries_is_extracted_once(
        self, calls: dict[str, list[str]], runs: Path
    ) -> None:
        assert self._run() == 0

        # Five hits, four distinct pages: the tracked Zawya link is a repeat.
        assert sorted(calls["luna"]) == sorted([ZAWYA, GULF_BUSINESS, INDEXBOX, COMMENTARY])

    def test_one_development_is_verified_once_and_planned_once(
        self, calls: dict[str, list[str]], runs: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._run() == 0

        out = capsys.readouterr().out
        assert "3 candidates -> 1 developments" in out
        assert len(calls["sol"]) == 1
        # Three members, well corroborated: two evidence searches, not three
        # for each of three candidates.
        assert len(calls["evidence"]) == 2
        mutations = (next(runs.iterdir()) / "ledger_mutations.jsonl").read_text().splitlines()
        assert [json.loads(line)["action"] for line in mutations] == ["CREATE"]

    def test_the_verifier_sees_every_outlet(self, calls: dict[str, list[str]], runs: Path) -> None:
        self._run()

        (body,) = calls["sol"]
        for url in (ZAWYA, GULF_BUSINESS, INDEXBOX):
            assert url in body

    def test_applying_creates_one_story(
        self, calls: dict[str, list[str]], runs: Path, tmp_path: Path
    ) -> None:
        scratch = tmp_path / "scratch"
        scratch.mkdir()

        assert self._run("--apply-to", str(scratch)) == 0

        (story,) = StoryLedger(scratch / STORY_LEDGER_FILENAME).list_stories()
        assert {str(s.url) for s in story.sources} == {ZAWYA, GULF_BUSINESS, INDEXBOX}

    def test_every_query_and_url_survives_in_the_artefacts(
        self, calls: dict[str, list[str]], runs: Path
    ) -> None:
        self._run()

        run = next(runs.iterdir())
        groups = [
            json.loads(line) for line in (run / "consolidation.jsonl").read_text().splitlines()
        ]
        (launch,) = [g for g in groups if g["member_count"] == 3]
        assert set(launch["query_ids"]) == {
            "theme:etihad-rail-freight",
            "theme:rail-sea-intermodal",
        }
        assert set(launch["urls"]) == {ZAWYA, ZAWYA_TRACKED, GULF_BUSINESS, INDEXBOX}
        assert launch["decision"] == "NEW"
        assert launch["plan_action"] == "CREATE"
        assert all(m["grouped_because"] for m in launch["members"][1:])

        summary = json.loads((run / "consolidation_summary.json").read_text())
        assert summary["search_results"] == 5
        assert summary["unique_canonical_urls"] == 4
        assert summary["luna_calls_avoided"] == 1
        assert summary["candidates"] == 3
        assert summary["groups"] == 1
        assert summary["sol_verifications_avoided"] == 2
        assert summary["evidence_searches_issued"] == 2
        assert summary["evidence_searches_without_consolidation"] == 9
        assert summary["plans"] == {"NONE": 0, "CREATE": 1, "UPDATE": 0}
        assert summary["groups_with_more_than_one_create"] == 0

        decisions = [
            json.loads(line) for line in (run / "candidates.jsonl").read_text().splitlines()
        ]
        (repeated,) = [d for d in decisions if d["duplicate_origins"]]
        assert repeated["duplicate_origins"] == [
            {"query_id": "theme:rail-sea-intermodal", "url": ZAWYA_TRACKED}
        ]

    def _use_the_live_conservative_misses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make the three pages the three Fujairah-ICAD paths the M5.4.1 live
        run could not safely merge."""
        from tests.test_mutation_preflight import fujairah_paths

        for url, candidate in zip((ZAWYA, GULF_BUSINESS, INDEXBOX), fujairah_paths(), strict=True):
            outcome = _launch(candidate.headline, candidate.summary, list(candidate.entities))
            outcome["possible_event_date"] = (
                candidate.possible_event_date.isoformat() if candidate.possible_event_date else None
            )
            outcome["corridors"] = list(candidate.corridors)
            monkeypatch.setitem(EXTRACTIONS, url, outcome)

    def test_unmergeable_copies_judged_trackable_are_never_written_twice(
        self,
        calls: dict[str, list[str]],
        runs: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The key regression: three verification paths, each NEW and worth
        tracking (the mocked verifier says so), three CREATE plans - and not
        one story written."""
        self._use_the_live_conservative_misses(monkeypatch)
        scratch = tmp_path / "scratch"
        scratch.mkdir()

        assert self._run("--apply-to", str(scratch)) == 1

        captured = capsys.readouterr()
        assert "3 candidates -> 3 developments" in captured.out
        assert len(calls["sol"]) == 3
        assert "MUTATION PREFLIGHT (BLOCKED: 3 possible duplicate CREATEs)" in captured.out
        assert "nothing was applied" in captured.err
        assert list(scratch.iterdir()) == []
        run = next(runs.iterdir())
        plans = (run / "ledger_mutations.jsonl").read_text().splitlines()
        assert [json.loads(line)["action"] for line in plans] == ["CREATE"] * 3
        preflight = json.loads((run / "mutation_preflight.json").read_text())
        assert preflight["status"] == "blocked"
        assert len(preflight["collisions"]) == 3

    def test_a_plan_only_run_reports_what_would_be_refused(
        self,
        calls: dict[str, list[str]],
        runs: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self._use_the_live_conservative_misses(monkeypatch)

        assert self._run() == 0

        assert "MUTATION PREFLIGHT (BLOCKED" in capsys.readouterr().out

    def test_a_single_development_passes_the_preflight(
        self, calls: dict[str, list[str]], runs: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._run()

        assert "MUTATION PREFLIGHT (clear: 0 possible duplicate CREATEs)" in capsys.readouterr().out
        preflight = json.loads((next(runs.iterdir()) / "mutation_preflight.json").read_text())
        assert preflight == {"collisions": [], "status": "clear"}

    def test_a_broken_invariant_stops_the_run_before_anything_is_applied(
        self,
        calls: dict[str, list[str]],
        runs: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        def refuse(*_args: object) -> None:
            raise ConsolidationInvariantError("grp_x has 2 ledger-changing plans")

        monkeypatch.setattr(smoke, "check_group_plans", refuse)
        scratch = tmp_path / "scratch"
        scratch.mkdir()

        assert self._run("--apply-to", str(scratch)) == 1

        assert "refusing to continue" in capsys.readouterr().err
        assert not (scratch / STORY_LEDGER_FILENAME).exists()


def test_the_report_shows_disagreements_and_issues(capsys: pytest.CaptureFixture[str]) -> None:
    first, second = make_candidate(), make_candidate()
    result = ConsolidationResult(
        event_type_disagreements=(
            EventTypeDisagreement(
                candidate_ids=(first.candidate_id, second.candidate_id),
                event_types=("CORRIDOR_SERVICE_LAUNCH", "CORRIDOR_CAPACITY_CHANGE"),
            ),
        ),
        issues=("cnd_a vs cnd_b: not comparable; kept separate",),
    )

    smoke._report_consolidation(result, verifying=0)

    out = capsys.readouterr().out
    assert "kept apart on event type: CORRIDOR_SERVICE_LAUNCH vs CORRIDOR_CAPACITY_CHANGE" in out
    assert "issue: cnd_a vs cnd_b" in out


def test_consolidation_artefacts_without_verification(tmp_path: Path) -> None:
    candidate = make_candidate()
    from daily_digest.verification.consolidation import consolidate

    directory = artifacts.write_consolidation_artifacts(
        consolidate([candidate]), runs_dir=tmp_path, run_id="run"
    )

    (line,) = (directory / "consolidation.jsonl").read_text().splitlines()
    record = json.loads(line)
    assert record["decision"] is None
    assert record["plan_action"] is None
    summary = json.loads((directory / "consolidation_summary.json").read_text())
    assert summary == {"candidates": 1, "event_type_disagreements": [], "groups": 1, "issues": []}
