"""Brave vs Exa shadow evaluation (Milestone 5.2).

The metric and matching functions are pure and tested directly. The orchestration
runs against fake search providers and scripted OpenAI transports - nothing here
reaches Brave, Exa or OpenAI.
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.config import (
    Settings,
    load_app_config,
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_event_types_config,
    load_materiality_config,
    load_models_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.models.enums import MonitoringDomain, VerificationDecision
from daily_digest.models.search import SearchResult
from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.providers.errors import ProviderTransientError
from daily_digest.verification import shadow
from daily_digest.verification.shadow import (
    ExtractionRecord,
    QueryRun,
    ShadowConfig,
    ShadowQuery,
    ShadowRun,
    ShadowWindow,
    VerificationRecord,
    build_report,
    build_shadow_plan,
    extraction_metrics,
    first_party_domains,
    headline_overlap,
    host_of,
    is_first_party,
    normalise_url,
    official_source_metrics,
    provider_unique_findings,
    retrieval_metrics,
    run_shadow,
    verification_metrics,
)
from tests.factories import make_candidate, make_source, make_verified
from tests.factories_openai import mock_model_provider, openai_output_text, openai_response
from tests.factories_search import json_response
from tests.factories_verification import verification_outcome

RUN_NOW = datetime(2026, 9, 24, 6, 30, tzinfo=UTC)
WINDOW = ShadowWindow(run_now=RUN_NOW, freshness_days=7)


def result(
    url: str, *, published: date | None = None, title: str = "Headline", query_id: str = "q"
) -> SearchResult:
    return SearchResult(
        title=title,
        url=url,
        publisher=host_of(url),
        snippet="snippet",
        publication_date=published,
        retrieved_at=RUN_NOW,
        provider="test",
        query_id=query_id,
    )


def query(
    query_id: str = "theme:x",
    *,
    suite: shadow.Suite = "SHIPPING_MARITIME",
    target: str | None = None,
) -> ShadowQuery:
    domain = (
        MonitoringDomain.SHIPPING_MARITIME
        if suite == "SHIPPING_MARITIME"
        else MonitoringDomain.GOVERNMENT_REGULATION
    )
    request = SearchRequest(query=query_id, max_results=10, freshness_days=7)
    return ShadowQuery(
        suite=suite,
        domain=domain,
        query_id=query_id,
        requests={"brave": request, "exa": request},
        target_domain=target,
    )


def candidate_with(url: str, headline: str) -> Any:
    return make_candidate(headline=headline, sources=(make_source(url=url),))


# --- window -------------------------------------------------------------------


class TestWindow:
    def test_start_is_pinned_to_the_run(self) -> None:
        assert WINDOW.start == datetime(2026, 9, 17, 6, 30, tzinfo=UTC)

    def test_a_page_dated_exactly_seven_days_ago_is_inside(self) -> None:
        # The boundary a clock-time comparison gets wrong: 17 Sep 00:00 is
        # earlier than 17 Sep 06:30, but the page is dated that day.
        assert WINDOW.classify(date(2026, 9, 17)) == "inside"

    def test_the_day_before_the_window_is_outside(self) -> None:
        assert WINDOW.classify(date(2026, 9, 16)) == "outside"

    def test_undated_is_never_guessed(self) -> None:
        assert WINDOW.classify(None) == "undated"


# --- plan ---------------------------------------------------------------------


class TestPlan:
    @pytest.fixture
    def plan(self, config_dir: Path) -> tuple[ShadowQuery, ...]:
        return build_shadow_plan(
            domains=load_monitoring_domains_config(config_dir),
            sources=load_sources_config(config_dir),
            carriers=load_carriers_config(config_dir),
            corridors=load_corridors_config(config_dir),
            freshness_days=7,
            max_results=10,
        )

    def test_the_controlled_subset_sizes(self, plan: tuple[ShadowQuery, ...]) -> None:
        suites = [q.suite for q in plan]

        assert suites.count("SHIPPING_MARITIME") == 6
        assert suites.count("GOVERNMENT_REGULATION") == 7
        assert suites.count("OFFICIAL_SOURCES") == 6

    def test_thematic_queries_are_the_configured_text_for_both_providers(
        self, plan: tuple[ShadowQuery, ...]
    ) -> None:
        for q in plan:
            if q.suite != "OFFICIAL_SOURCES":
                assert q.requests["brave"] == q.requests["exa"]
                assert q.requests["brave"].freshness_days == 7
                assert q.requests["brave"].max_results == 10

    def test_official_sources_use_site_for_brave_and_domains_for_exa(
        self, plan: tuple[ShadowQuery, ...]
    ) -> None:
        official = [q for q in plan if q.suite == "OFFICIAL_SOURCES"]

        for q in official:
            assert q.requests["brave"].query.startswith(f"site:{q.target_domain} ")
            assert q.requests["brave"].include_domains == ()
            assert q.requests["exa"].include_domains == (q.target_domain,)
            assert "site:" not in q.requests["exa"].query
        assert {q.target_domain for q in official} == set(shadow.OFFICIAL_SOURCE_DOMAINS)

    def test_the_official_sub_test_can_be_skipped(self, config_dir: Path) -> None:
        plan = build_shadow_plan(
            domains=load_monitoring_domains_config(config_dir),
            sources=load_sources_config(config_dir),
            carriers=load_carriers_config(config_dir),
            corridors=load_corridors_config(config_dir),
            freshness_days=7,
            max_results=10,
            include_official=False,
        )

        assert "OFFICIAL_SOURCES" not in {q.suite for q in plan}

    def test_the_competitor_sub_test_uses_configured_competitor_queries(
        self, config_dir: Path
    ) -> None:
        plan = build_shadow_plan(
            domains=load_monitoring_domains_config(config_dir),
            sources=load_sources_config(config_dir),
            carriers=load_carriers_config(config_dir),
            corridors=load_corridors_config(config_dir),
            freshness_days=7,
            max_results=10,
            include_official=False,
            competitors=load_competitors_config(config_dir),
            suites=("COMPETITORS_INFRASTRUCTURE",),
        )

        assert [q.query_id for q in plan] == list(shadow.COMPETITORS_INFRASTRUCTURE_QUERY_IDS)
        assert all(q.domain is MonitoringDomain.COMPETITORS_INFRASTRUCTURE for q in plan)
        assert plan[0].requests["brave"].query.startswith('("AD Ports Group" OR "AD Ports"')
        assert plan[0].requests["brave"] == plan[0].requests["exa"]


# --- deterministic helpers ----------------------------------------------------


class TestHelpers:
    def test_host_of_drops_www(self) -> None:
        assert host_of("https://www.wam.ae/en/x") == "wam.ae"
        assert host_of("no-host") == "no-host"

    def test_normalise_url_ignores_scheme_www_query_and_trailing_slash(self) -> None:
        assert normalise_url("https://www.WAM.ae/en/a/?x=1") == normalise_url("http://wam.ae/en/a")

    def test_first_party_includes_subdomains_only_of_configured_domains(self) -> None:
        assert is_first_party("zatca.gov.sa", {"zatca.gov.sa"})
        assert is_first_party("news.zatca.gov.sa", {"zatca.gov.sa"})
        assert not is_first_party("notzatca.gov.sa", {"zatca.gov.sa"})

    def test_first_party_comes_from_configuration_not_media(self, config_dir: Path) -> None:
        domains = first_party_domains(
            load_sources_config(config_dir), load_carriers_config(config_dir)
        )

        assert {"zatca.gov.sa", "wam.ae", "maersk.com"} <= domains
        assert "gulfnews.com" not in domains
        assert "thenationalnews.com" not in domains

    def test_competitor_domains_are_first_party_when_configured(self, config_dir: Path) -> None:
        domains = first_party_domains(
            load_sources_config(config_dir),
            load_carriers_config(config_dir),
            load_competitors_config(config_dir),
        )

        assert {"adportsgroup.com", "adports.ae", "rsgt.com", "maersk.com"} <= domains

    def test_headline_overlap(self) -> None:
        assert headline_overlap(
            "ZATCA new customs rule", "ZATCA customs rule adopted"
        ) == pytest.approx(3 / 4)
        assert headline_overlap("", "anything") == 0.0


# --- metrics ------------------------------------------------------------------


class TestRetrievalMetrics:
    def test_counts_dates_concentration_and_first_party(self) -> None:
        runs = [
            QueryRun(
                provider="exa",
                query=query("a"),
                results=(
                    result("https://zatca.gov.sa/1", published=date(2026, 9, 20)),
                    result("https://zatca.gov.sa/2", published=date(2026, 9, 1)),
                    result("https://news.example.com/3"),
                ),
                elapsed_seconds=1.0,
                retries=1,
                reported_cost_usd=0.007,
            ),
            QueryRun(
                provider="exa",
                query=query("b"),
                results=(result("https://www.zatca.gov.sa/1/", published=date(2026, 9, 17)),),
                elapsed_seconds=3.0,
                reported_cost_usd=0.005,
            ),
            QueryRun(provider="exa", query=query("c"), error="ProviderTransientError: down"),
        ]

        m = retrieval_metrics(runs, window=WINDOW, first_party=frozenset({"zatca.gov.sa"}))

        assert m["queries_executed"] == 3
        assert m["successful_queries"] == 2
        assert m["errors"] == ["c: ProviderTransientError: down"]
        assert m["search_requests"] == 4
        assert m["total_results"] == 4
        assert (m["dated_results"], m["undated_results"]) == (3, 1)
        assert (m["inside_window"], m["outside_window"]) == (2, 1)
        assert m["unique_urls"] == 3
        assert m["repeated_urls"] == 1
        assert m["unique_domains"] == 2
        assert m["average_results_per_query"] == 2.0
        assert m["latency_seconds_mean"] == 2.0
        assert m["top_domains"][0] == {"domain": "zatca.gov.sa", "results": 3}
        assert m["top_domain_share"] == 0.75
        assert m["top3_domain_share"] == 1.0
        assert (m["first_party_results"], m["first_party_share"]) == (3, 0.75)
        assert m["provider_reported_cost_usd"] == 0.012

    def test_no_results_reads_not_available_not_zero(self) -> None:
        m = retrieval_metrics(
            [QueryRun(provider="brave", query=query(), error="boom")],
            window=WINDOW,
            first_party=frozenset(),
        )

        assert m["top_domain_share"] is None
        assert m["first_party_share"] is None
        assert m["average_results_per_query"] is None
        assert m["latency_seconds_mean"] is None
        assert m["provider_reported_cost_usd"] is None


class TestOfficialSourceMetrics:
    def test_precision_is_the_share_on_the_targeted_domain(self) -> None:
        runs = [
            QueryRun(
                provider="exa",
                query=query("source:zatca", suite="OFFICIAL_SOURCES", target="zatca.gov.sa"),
                results=(
                    result("https://zatca.gov.sa/a", published=date(2026, 9, 20)),
                    result("https://other.com/b"),
                ),
            )
        ]

        row = official_source_metrics(runs, window=WINDOW)["zatca.gov.sa"]

        assert row["results"] == 2
        assert (row["dated"], row["inside_window"], row["undated"]) == (1, 1, 1)
        assert row["first_party_precision"] == 0.5


class TestModelMetrics:
    def test_extraction_counts(self) -> None:
        records = [
            ExtractionRecord("brave", "SHIPPING_MARITIME", "u1", candidate=make_candidate()),
            ExtractionRecord("brave", "SHIPPING_MARITIME", "u2"),
            ExtractionRecord("brave", "SHIPPING_MARITIME", "u3", error="bad"),
        ]

        m = extraction_metrics(records, results=4)

        assert (m["luna_calls"], m["candidates"]) == (3, 1)
        assert m["candidates_per_10_results"] == 2.5
        assert (m["no_candidate_results"], m["extraction_errors"]) == (1, 1)
        assert extraction_metrics([], results=0)["candidates_per_10_results"] is None

    def test_verification_distribution_and_useful_yield(self) -> None:
        records = [
            VerificationRecord(
                "exa",
                "GOVERNMENT_REGULATION",
                make_candidate(),
                verified=make_verified(report_eligible=True, should_track=True),
                model_calls=1,
            ),
            VerificationRecord(
                "exa",
                "GOVERNMENT_REGULATION",
                make_candidate(),
                verified=make_verified(decision=VerificationDecision.STALE),
                model_calls=2,
            ),
            VerificationRecord(
                "exa", "GOVERNMENT_REGULATION", make_candidate(), error="x", model_calls=1
            ),
        ]

        m = verification_metrics(records, results=10)

        assert m["sol_calls"] == 4
        assert m["repair_attempts"] == 1
        assert m["errors"] == 1
        assert m["decisions"]["NEW"] == 1
        assert m["decisions"]["STALE"] == 1
        assert set(m["decisions"]) == {d.value for d in VerificationDecision}
        assert (m["report_eligible"], m["trackable"]) == (1, 1)
        assert (m["useful_developments"], m["useful_report_eligible"]) == (1, 1)
        assert m["useful_per_search_result"] == 0.1
        assert m["useful_per_sol_call"] == 0.25


class TestUniqueFindings:
    def test_same_url_verified_useful_on_both_sides_is_both(self) -> None:
        mine = make_verified(candidate=candidate_with("https://wam.ae/a", "UAE cuts duty"))
        theirs = candidate_with("https://www.wam.ae/a/", "Different wording entirely")

        [finding] = provider_unique_findings(
            [mine],
            provider="brave",
            other_candidates=[theirs],
            other_useful_ids=frozenset({theirs.candidate_id}),
        )

        assert finding.bucket == "both"
        assert finding.overlap == 1.0

    def test_a_match_the_other_side_did_not_find_useful_is_for_review(self) -> None:
        mine = make_verified(
            candidate=candidate_with("https://a.com/1", "ZATCA adopts customs rule")
        )
        theirs = candidate_with("https://b.com/2", "ZATCA adopts new customs rule")

        [finding] = provider_unique_findings(
            [mine], provider="exa", other_candidates=[theirs], other_useful_ids=frozenset()
        )

        assert finding.bucket == "review"
        assert finding.matched_headline == "ZATCA adopts new customs rule"

    def test_a_weak_headline_overlap_is_for_review(self) -> None:
        mine = make_verified(
            candidate=candidate_with("https://a.com/1", "Oman free zone law amended for exporters")
        )
        theirs = candidate_with("https://b.com/2", "Oman free zone opens logistics park")

        [finding] = provider_unique_findings(
            [mine],
            provider="exa",
            other_candidates=[theirs],
            other_useful_ids=frozenset({theirs.candidate_id}),
        )

        assert finding.bucket == "review"

    def test_nothing_similar_is_only_this_provider(self) -> None:
        mine = make_verified(candidate=candidate_with("https://a.com/1", "Maersk adds Jebel Ali"))

        [finding] = provider_unique_findings(
            [mine],
            provider="brave",
            other_candidates=[candidate_with("https://b.com/2", "Qatar sanctions update")],
            other_useful_ids=frozenset(),
        )

        assert finding.bucket == "only"
        assert finding.matched_headline is None

    def test_no_other_candidates_is_only_this_provider(self) -> None:
        [finding] = provider_unique_findings(
            [make_verified()], provider="exa", other_candidates=[], other_useful_ids=frozenset()
        )

        assert finding.bucket == "only"


# --- orchestration --------------------------------------------------------------


class FakeSearch(SearchProvider):
    def __init__(self, name: str, urls: list[str], *, failing: set[str] | None = None) -> None:
        self.name = name
        self._urls = urls
        self._failing = failing or set()
        self.requests: list[SearchRequest] = []

    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        self.requests.append(request)
        if query_id in self._failing:
            raise ProviderTransientError("down")
        return SearchResponse(
            provider=self.name,
            query_id=query_id,
            results=tuple(
                result(url, published=date(2026, 9, 20), query_id=query_id) for url in self._urls
            ),
            elapsed_seconds=0.1,
            reported_cost_usd=0.007 if self.name == "exa" else None,
        )


def extraction_reply(is_candidate: bool = True) -> httpx.Response:
    outcome: dict[str, Any] = {
        "is_candidate": is_candidate,
        "headline": "Carrier adds Jebel Ali call" if is_candidate else None,
        "summary": "A weekly service change." if is_candidate else None,
        "possible_event_date": None,
        "entities": ["Maersk"] if is_candidate else [],
        "countries": [],
        "business_lines": [],
        "event_type": "PORT_CALL_CHANGE" if is_candidate else None,
        "corridors": [],
        "reason_for_candidate": "Concrete change." if is_candidate else None,
    }
    return json_response(openai_response(output=[openai_output_text(outcome)]))


def verification_reply(**overrides: Any) -> httpx.Response:
    outcome = verification_outcome(verified_source_urls=[], **overrides)
    return json_response(openai_response(output=[openai_output_text(outcome)]))


@pytest.fixture
def shadow_config(config_dir: Path, repo_root: Path) -> ShadowConfig:
    app = load_app_config(config_dir)
    models = load_models_config(config_dir)
    return ShadowConfig(
        domains=load_monitoring_domains_config(config_dir),
        sources=load_sources_config(config_dir),
        carriers=load_carriers_config(config_dir),
        corridors=load_corridors_config(config_dir),
        event_types=load_event_types_config(config_dir),
        materiality=load_materiality_config(config_dir),
        verification=app.verification,
        prompts_dir=repo_root / "prompts",
        extraction_stage=models.stages["candidate_extraction"],
        verification_stage=models.stages["verification"],
    )


class TestRunShadow:
    def test_providers_stay_separate_through_extraction_and_verification(
        self, shadow_config: ShadowConfig
    ) -> None:
        plan = [query("theme:a"), query("theme:b"), query("theme:g", suite="GOVERNMENT_REGULATION")]
        brave = FakeSearch("brave", ["https://b.com/1", "https://b.com/2"])
        exa = FakeSearch("exa", ["https://e.com/1"], failing={"theme:b"})
        evidence = FakeSearch("brave", [])
        luna, luna_requests = mock_model_provider(extraction_reply())
        sol, _ = mock_model_provider(verification_reply(), model="gpt-6-sol")

        run = run_shadow(
            plan,
            window=WINDOW,
            search={"brave": brave, "exa": exa},
            evidence_search=evidence,
            extraction_model=luna,
            verification_model=sol,
            config=shadow_config,
            max_verify=1,
        )

        # Every query through both providers, results never pooled.
        assert len(run.queries) == 6
        assert {q.provider for q in run.queries} == {"brave", "exa"}
        failed = [q for q in run.queries if q.error]
        assert [(q.provider, q.query.query_id) for q in failed] == [("exa", "theme:b")]
        # Deduplicated by URL within a provider and suite: brave repeats its two
        # URLs across two shipping queries but each is extracted once there.
        brave_shipping = [
            x for x in run.extractions if x.provider == "brave" and x.suite == "SHIPPING_MARITIME"
        ]
        assert len(brave_shipping) == 2
        assert len(luna_requests) == len(run.extractions) == 2 + 2 + 1 + 1
        # Bounded verification: at most one candidate per provider per domain.
        assert len(run.verifications) == 4
        assert {(v.provider, v.suite) for v in run.verifications} == {
            ("brave", "SHIPPING_MARITIME"),
            ("brave", "GOVERNMENT_REGULATION"),
            ("exa", "SHIPPING_MARITIME"),
            ("exa", "GOVERNMENT_REGULATION"),
        }
        assert all(v.verified is not None for v in run.verifications)
        # Evidence for both arms comes from the one Brave evidence provider.
        assert sum(run.evidence_searches.values()) == len(evidence.requests) > 0
        assert run.luna["brave"].calls == 4
        assert run.sol["exa"].calls == 2

    def test_model_failures_are_recorded_not_raised(self, shadow_config: ShadowConfig) -> None:
        luna, _ = mock_model_provider(
            httpx.Response(401, text="{}"), extraction_reply(), max_attempts=1
        )
        sol, _ = mock_model_provider(
            verification_reply(decision="DUPLICATE", matched_story_id=None, report_eligible=True),
            model="gpt-6-sol",
        )

        run = run_shadow(
            [query("theme:a")],
            window=WINDOW,
            search={
                "brave": FakeSearch("brave", ["https://b.com/1"]),
                "exa": FakeSearch("exa", ["https://e.com/1"]),
            },
            evidence_search=FakeSearch("brave", []),
            extraction_model=luna,
            verification_model=sol,
            config=shadow_config,
            max_verify=5,
        )

        assert [x.error is not None for x in run.extractions] == [True, False]
        [verification] = run.verifications
        assert verification.error is not None
        assert verification.error.startswith("semantic:")
        assert verification.model_calls == 2

    def test_a_verifier_provider_failure_is_recorded(self, shadow_config: ShadowConfig) -> None:
        luna, _ = mock_model_provider(extraction_reply())
        sol, _ = mock_model_provider(httpx.Response(401, text="{}"), model="gpt-6-sol")

        run = run_shadow(
            [query("theme:a")],
            window=WINDOW,
            search={
                "brave": FakeSearch("brave", ["https://b.com/1"]),
                "exa": FakeSearch("exa", []),
            },
            evidence_search=FakeSearch("brave", []),
            extraction_model=luna,
            verification_model=sol,
            config=shadow_config,
            max_verify=5,
        )

        [verification] = run.verifications
        assert verification.error is not None
        assert "ProviderAuthError" in verification.error
        assert verification.model_calls == 1


class TestReport:
    def test_report_carries_every_suite_usage_and_unique_findings(
        self, shadow_config: ShadowConfig, capsys: pytest.CaptureFixture[str]
    ) -> None:
        luna, _ = mock_model_provider(extraction_reply())
        sol, _ = mock_model_provider(verification_reply(), model="gpt-6-sol")
        plan = [
            query("theme:a"),
            query("theme:g", suite="GOVERNMENT_REGULATION"),
            query("source:zatca", suite="OFFICIAL_SOURCES", target="zatca.gov.sa"),
        ]
        run = run_shadow(
            plan,
            window=WINDOW,
            search={
                "brave": FakeSearch("brave", ["https://zatca.gov.sa/1"]),
                "exa": FakeSearch("exa", ["https://www.zatca.gov.sa/1/"]),
            },
            evidence_search=FakeSearch("brave", []),
            extraction_model=luna,
            verification_model=sol,
            config=shadow_config,
            max_verify=5,
        )

        report = build_report(run, first_party=frozenset({"zatca.gov.sa"}))
        shadow._print_report(report)

        suites = report["suites"]
        assert set(suites) == {"SHIPPING_MARITIME", "GOVERNMENT_REGULATION", "OFFICIAL_SOURCES"}
        official = suites["OFFICIAL_SOURCES"]["exa"]
        assert official["official_sources"]["zatca.gov.sa"]["first_party_precision"] == 1.0
        assert "sol" not in official
        shipping = suites["SHIPPING_MARITIME"]
        assert shipping["brave"]["sol"]["useful_developments"] == 1
        # Same normalised URL, useful on both sides.
        assert shipping["unique_findings"]["found_by_both"] == 1
        assert shipping["unique_findings"]["only_exa"] == 0
        # Every verified candidate's verdict is kept, not only the useful ones.
        verdicts = shipping["verdicts"]
        assert {v["provider"] for v in verdicts} <= {"brave", "exa"}
        assert all({"headline", "decision", "report_eligible", "url"} <= set(v) for v in verdicts)
        assert len(verdicts) == sum(1 for r in run.verifications if r.suite == "SHIPPING_MARITIME")
        assert report["usage"]["exa"]["provider_reported_search_cost_usd"] == 0.021
        assert report["usage"]["brave"]["provider_reported_search_cost_usd"] is None
        out = capsys.readouterr().out
        assert "=== OFFICIAL_SOURCES ===" in out
        assert "unique: both=1" in out


# --- the command ----------------------------------------------------------------


class TestMain:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def test_a_missing_key_exits_with_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.delenv("EXA_API_KEY", raising=False)
        monkeypatch.setattr(shadow, "Settings", lambda: Settings(_env_file=None))

        assert shadow.main([]) == 2
        assert "EXA_API_KEY" in capsys.readouterr().err

    def test_a_run_writes_its_report(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
    ) -> None:
        for name in ("BRAVE_SEARCH_API_KEY", "EXA_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.setenv(name, "x")
        monkeypatch.setattr(shadow, "Settings", lambda: Settings(_env_file=None))
        seen: dict[str, Any] = {}

        def fake_run(plan: Any, **kwargs: Any) -> ShadowRun:
            seen["plan"] = plan
            seen.update(kwargs)
            return ShadowRun(window=kwargs["window"])

        monkeypatch.setattr(shadow, "run_shadow", fake_run)

        code = shadow.main(["--skip-official", "--max-verify", "3", "--results-dir", str(tmp_path)])

        assert code == 0
        assert seen["max_verify"] == 3
        assert {q.suite for q in seen["plan"]} == {"SHIPPING_MARITIME", "GOVERNMENT_REGULATION"}
        assert seen["search"]["exa"].name == "exa"
        assert seen["evidence_search"].name == "brave"
        [written] = list(tmp_path.glob("brave_vs_exa_shadow_*.json"))
        payload = json.loads(written.read_text())
        assert payload["max_verify"] == 3
        assert payload["freshness_days"] == 7
        assert len(payload["plan"]) == 13
        assert "Results written to" in capsys.readouterr().out

    def test_domain_selects_the_competitor_suite(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        for name in ("BRAVE_SEARCH_API_KEY", "EXA_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.setenv(name, "x")
        monkeypatch.setattr(shadow, "Settings", lambda: Settings(_env_file=None))
        seen: dict[str, Any] = {}

        def fake_run(plan: Any, **kwargs: Any) -> ShadowRun:
            seen["plan"] = plan
            seen["config"] = kwargs["config"]
            return ShadowRun(window=kwargs["window"])

        monkeypatch.setattr(shadow, "run_shadow", fake_run)

        code = shadow.main(
            [
                "--skip-official",
                "--domain",
                "COMPETITORS_INFRASTRUCTURE",
                "--results-dir",
                str(tmp_path),
            ]
        )

        assert code == 0
        assert {q.suite for q in seen["plan"]} == {"COMPETITORS_INFRASTRUCTURE"}
        assert seen["config"].competitors is not None
