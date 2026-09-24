"""Government & Regulation through the one shared pipeline (Milestone 5).

No new collector, extractor, verifier or evidence gatherer exists for the
domain. These tests drive the shared ones with the real Government & Regulation
configuration and pin what differs: the queries and coverage, the prompt and
event types offered to extraction, the guidance handed to the verifier, and
where the primary-source verification query is aimed.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.collection.queries import build_domain_queries
from daily_digest.collection.runner import Collector
from daily_digest.config import (
    load_app_config,
    load_carriers_config,
    load_corridors_config,
    load_event_types_config,
    load_materiality_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.extraction.extractor import CandidateExtractor
from daily_digest.models import IntelligenceDomain, MonitoringDomain, SourceTier, SourceType
from daily_digest.models.enums import QueryKind, SourceCheckStatus
from daily_digest.models.search import SearchQuery
from daily_digest.verification.context import build_input as build_verification_input
from daily_digest.verification.evidence import build_verification_queries
from tests.factories import make_candidate
from tests.factories_extraction import make_carriers_config, make_search_result
from tests.factories_openai import mock_model_provider, openai_output_text, openai_response
from tests.factories_search import (
    brave_payload,
    brave_result,
    json_response,
    make_collection_config,
    mock_provider,
)
from tests.factories_verification import make_packet

GR = MonitoringDomain.GOVERNMENT_REGULATION
GR_TYPES = {
    "REGULATION_PROPOSED",
    "REGULATION_ADOPTED",
    "REGULATION_EFFECTIVE",
    "IMPLEMENTATION_TIMELINE_CHANGE",
    "SANCTIONS_CHANGE",
    "TRADE_AGREEMENT",
    "INCENTIVE_PROGRAMME",
    "OTHER_REGULATORY_DEVELOPMENT",
}


def _gr_queries(config_dir: Path) -> tuple[SearchQuery, ...]:
    return build_domain_queries(
        GR,
        domains=load_monitoring_domains_config(config_dir),
        sources=load_sources_config(config_dir),
        carriers=load_carriers_config(config_dir),
        corridors=load_corridors_config(config_dir),
        max_queries=load_app_config(config_dir).collection.max_queries_per_run,
    )


# --- collection and coverage -------------------------------------------------


class TestCoverage:
    def test_every_government_regulation_source_gets_a_row(self, config_dir: Path) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))
        sources = load_sources_config(config_dir).for_domain(GR)

        result = Collector(provider, collection=make_collection_config()).collect(
            _gr_queries(config_dir), sources=sources
        )

        assert [str(row.source_url).rstrip("/") for row in result.coverage] == [
            f"https://{domain}" for domain in sources.domains()
        ]
        assert {row.status for row in result.coverage} == {SourceCheckStatus.CHECKED}

    def test_empty_failed_and_checked_sources_stay_distinguishable(self, config_dir: Path) -> None:
        # Sweeps run first, so the first three responses answer the first
        # three mandatory sources: one checked, one empty, one failed.
        provider, _ = mock_provider(
            json_response(brave_payload(brave_result())),
            json_response(brave_payload()),
            httpx.Response(401, text="{}"),
            json_response(brave_payload(brave_result())),
        )
        sources = load_sources_config(config_dir).for_domain(GR)

        result = Collector(provider, collection=make_collection_config()).collect(
            _gr_queries(config_dir), sources=sources
        )

        statuses = [row.status for row in result.coverage[:3]]
        assert statuses == [
            SourceCheckStatus.CHECKED,
            SourceCheckStatus.NO_NEW_CONTENT,
            SourceCheckStatus.SOURCE_FAILED,
        ]

    def test_a_scoped_run_marks_unswept_sources_not_attempted(self, config_dir: Path) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))
        sources = load_sources_config(config_dir).for_domain(GR)
        one_theme = tuple(q for q in _gr_queries(config_dir) if q.kind is QueryKind.THEMATIC)[:1]

        result = Collector(provider, collection=make_collection_config()).collect(
            one_theme, sources=sources, scoped=True
        )

        assert len(result.coverage) == 20
        assert {row.status for row in result.coverage} == {SourceCheckStatus.NOT_ATTEMPTED}

    def test_a_full_run_never_reports_not_attempted(self, config_dir: Path) -> None:
        provider, _ = mock_provider(json_response(brave_payload()))
        sources = load_sources_config(config_dir).for_domain(GR)

        result = Collector(provider, collection=make_collection_config()).collect(
            _gr_queries(config_dir), sources=sources
        )

        assert SourceCheckStatus.NOT_ATTEMPTED not in {row.status for row in result.coverage}


# --- extraction --------------------------------------------------------------


def _outcome(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "is_candidate": True,
        "headline": "Dubai Customs adopts new re-export clearance rules",
        "summary": "Dubai Customs approved new clearance rules for re-exports.",
        "possible_event_date": "2026-03-02",
        "entities": ["Dubai Customs"],
        "countries": ["United Arab Emirates"],
        "business_lines": ["PORTS", "LOGISTICS"],
        "event_type": "REGULATION_ADOPTED",
        "corridors": [],
        "reason_for_candidate": "A binding customs rule change affecting Jebel Ali trade.",
    }
    return fields | overrides


def _gr_extractor(
    config_dir: Path, repo_root: Path, *responses: httpx.Response
) -> tuple[CandidateExtractor, list[httpx.Request]]:
    provider, requests = mock_model_provider(*responses)
    extractor = CandidateExtractor(
        provider,
        profile=load_monitoring_domains_config(config_dir).get(GR),
        event_types=load_event_types_config(config_dir),
        corridors=load_corridors_config(config_dir),
        sources=load_sources_config(config_dir),
        prompts_dir=repo_root / "prompts",
    )
    return extractor, requests


def _reply(**overrides: Any) -> httpx.Response:
    return json_response(openai_response(output=[openai_output_text(_outcome(**overrides))]))


class TestExtraction:
    def test_only_government_regulation_types_are_offered(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, requests = _gr_extractor(config_dir, repo_root, _reply())

        extractor.extract_one(make_search_result())

        body = json.loads(requests[0].content)
        branches = body["text"]["format"]["schema"]["properties"]["event_type"]["anyOf"]
        offered = next(b["enum"] for b in branches if b.get("type") == "string")
        assert set(offered) == GR_TYPES
        assert "SERVICE_LAUNCH" not in body["input"]

    def test_the_government_regulation_prompt_and_geographies_are_sent(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, requests = _gr_extractor(config_dir, repo_root, _reply())

        extractor.extract_one(make_search_result())

        body = json.loads(requests[0].content)
        assert body["instructions"].startswith("# Government & Regulation candidate extraction")
        assert "Priority geographies: United Arab Emirates, Saudi Arabia" in body["input"]

    def test_candidates_are_classified_into_the_government_regulation_domain(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _gr_extractor(config_dir, repo_root, _reply())

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.intelligence_domain is IntelligenceDomain.GOVERNMENT_REGULATION
        assert decision.candidate.event_type == "REGULATION_ADOPTED"

    def test_an_unknown_type_falls_back_to_the_domains_own_catch_all(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _gr_extractor(config_dir, repo_root, _reply(event_type="SERVICE_LAUNCH"))

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.used_fallback_event_type
        assert decision.candidate is not None
        assert decision.candidate.event_type == "OTHER_REGULATORY_DEVELOPMENT"

    def test_an_official_source_is_classified_by_its_configured_tier(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _gr_extractor(config_dir, repo_root, _reply())
        result = make_search_result(url="https://www.dubaicustoms.gov.ae/en/news/rules")

        decision, _ = extractor.extract_one(result)

        assert decision.candidate is not None
        source = decision.candidate.sources[0]
        assert source.tier is SourceTier.TIER_1
        assert source.source_type is SourceType.GOVERNMENT


class TestExtractionPrompt:
    @pytest.fixture
    def prompt(self, repo_root: Path) -> str:
        # Whitespace-normalised, so a phrase wrapped across lines still matches.
        text = (repo_root / "prompts" / "government_regulation_extraction.md").read_text(
            encoding="utf-8"
        )
        return " ".join(text.lower().split())

    def test_rejects_what_the_milestone_names(self, prompt: str) -> None:
        for phrase in ("speeches", "public relations", "explainers", "forecasts", "diplomatic"):
            assert phrase in prompt, phrase

    def test_distinguishes_the_stages(self, prompt: str) -> None:
        for stage in ("proposal", "consultation", "enactment", "amendment", "repeal"):
            assert stage in prompt, stage
        assert "entering into force" in prompt
        assert "postponement" in prompt

    def test_never_asks_for_verification_questions(self, prompt: str) -> None:
        assert "do not attempt any of these" in prompt
        assert "whether it is worth tracking over time" in prompt

    def test_states_that_a_future_effective_date_is_not_the_adoption_date(
        self, prompt: str
    ) -> None:
        assert "future effective date is not" in prompt
        assert "never substitute the publication date" in prompt


# --- verification ------------------------------------------------------------


class TestVerifierContext:
    def test_government_regulation_guidance_and_hierarchy_are_supplied(
        self, config_dir: Path
    ) -> None:
        text = build_verification_input(
            make_packet(),
            event_types=load_event_types_config(config_dir),
            guidance=load_materiality_config(config_dir).for_domain(GR),
            domain_label="Government & Regulation",
        )

        assert "## Materiality guidance (Government & Regulation)" in text
        assert "## Source hierarchy (Government & Regulation)" in text
        assert "1. The text of the law" in text
        assert "does not override official text" in text

    def test_no_hierarchy_section_without_configured_hierarchy(self, config_dir: Path) -> None:
        text = build_verification_input(
            make_packet(),
            event_types=load_event_types_config(config_dir),
            guidance=load_materiality_config(config_dir).for_domain(
                MonitoringDomain.SHIPPING_MARITIME
            ),
            domain_label="Shipping & Maritime",
        )

        assert "Source hierarchy" not in text

    def test_only_the_verified_domains_guidance_is_sent(self, config_dir: Path) -> None:
        text = build_verification_input(
            make_packet(),
            event_types=load_event_types_config(config_dir),
            guidance=load_materiality_config(config_dir).for_domain(GR),
            domain_label="Government & Regulation",
        )

        assert "Jebel Ali" not in text.split("## Materiality guidance")[1]


class TestEvidenceQueries:
    def test_a_named_authority_gets_a_primary_source_query(self, config_dir: Path) -> None:
        candidate = make_candidate(
            headline="Dubai Customs adopts new re-export clearance rules",
            entities=("Dubai Customs",),
            intelligence_domain=IntelligenceDomain.GOVERNMENT_REGULATION,
            event_type="REGULATION_ADOPTED",
        )

        queries = build_verification_queries(
            candidate,
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            max_queries=3,
        )

        assert (
            queries[1]
            == "site:dubaicustoms.gov.ae Dubai Customs adopts new re-export clearance rules"
        )

    def test_an_alias_finds_the_authority(self, config_dir: Path) -> None:
        candidate = make_candidate(entities=("ZATCA",), event_type="REGULATION_ADOPTED")

        queries = build_verification_queries(
            candidate,
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            max_queries=3,
        )

        assert any(query.startswith("site:zatca.gov.sa ") for query in queries)

    def test_a_carrier_still_takes_precedence(self, config_dir: Path) -> None:
        # Shipping candidates aim exactly where they did before Milestone 5.
        candidate = make_candidate(entities=("Dubai Customs", "Maersk"))

        queries = build_verification_queries(
            candidate,
            carriers=make_carriers_config(),
            sources=load_sources_config(config_dir),
            max_queries=3,
        )

        assert queries[1].startswith("site:maersk.com ")

    def test_an_unconfigured_authority_gets_no_primary_query(self, config_dir: Path) -> None:
        candidate = make_candidate(entities=("Some Ministry Nobody Configured",))

        queries = build_verification_queries(
            candidate,
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            max_queries=3,
        )

        assert not any(query.startswith("site:") for query in queries)


# --- frozen fixtures ---------------------------------------------------------

EXTRACTION_FIXTURE = "evals/cases/government_regulation_extraction_v1.jsonl"
VERIFICATION_FIXTURE = "evals/cases/government_regulation_verification_v1.jsonl"


class TestExtractionFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        from daily_digest.extraction.evaluation import load_cases

        return load_cases(repo_root / EXTRACTION_FIXTURE)

    def test_fifteen_to_twenty_cases(self, cases: tuple[Any, ...]) -> None:
        assert 15 <= len(cases) <= 20

    def test_every_expected_type_is_a_government_regulation_type(
        self, cases: tuple[Any, ...]
    ) -> None:
        expected = {c.expected_event_type for c in cases if c.expected_is_candidate}

        assert expected <= GR_TYPES
        assert len(expected) >= 6

    def test_candidates_and_non_candidates_are_both_present(self, cases: tuple[Any, ...]) -> None:
        assert any(c.expected_is_candidate for c in cases)
        assert sum(not c.expected_is_candidate for c in cases) >= 5

    def test_it_asserts_absent_dates_on_candidates(self, cases: tuple[Any, ...]) -> None:
        # Invented dates are only measurable where a candidate has no date.
        assert any(c.expected_is_candidate and c.expected_event_date is None for c in cases)

    def test_it_covers_the_milestone_categories(self, cases: tuple[Any, ...]) -> None:
        categories = {c.category for c in cases}

        for required in (
            "enacted_rule",
            "draft_rule",
            "rule_amendment",
            "effective_date",
            "customs_change",
            "sanctions_change",
            "trade_agreement",
            "industrial_incentive",
            "free_zone_policy",
            "republished_explainer",
            "speech_no_action",
            "generic_political_news",
            "ambiguous_thin_snippet",
            "implementation_delay",
        ):
            assert required in categories, required


class TestVerificationFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        from daily_digest.verification.evaluation import load_verification_cases

        return load_verification_cases(repo_root / VERIFICATION_FIXTURE)

    def test_twelve_to_fifteen_cases(self, cases: tuple[Any, ...]) -> None:
        assert 12 <= len(cases) <= 15

    def test_every_decision_is_represented(self, cases: tuple[Any, ...]) -> None:
        from daily_digest.models.enums import VerificationDecision

        assert {c.expected_decision for c in cases} == set(VerificationDecision)

    def test_every_candidate_is_government_regulation(self, cases: tuple[Any, ...]) -> None:
        assert all(
            c.candidate.intelligence_domain is IntelligenceDomain.GOVERNMENT_REGULATION
            and c.candidate.event_type in GR_TYPES
            for c in cases
        )

    def test_every_expected_match_is_reachable_through_the_shortlist(
        self, cases: tuple[Any, ...]
    ) -> None:
        for case in cases:
            expected = case.expected_matched_story_id
            assert expected is None or expected in case.packet().shortlist_ids, case.case_id

    def test_both_asymmetric_reporting_and_tracking_combinations(
        self, cases: tuple[Any, ...]
    ) -> None:
        pairs = {(c.expected_report_eligible, c.expected_should_track) for c in cases}

        assert (True, False) in pairs
        assert (False, True) in pairs

    def test_it_asserts_absent_dates_as_well_as_present_ones(self, cases: tuple[Any, ...]) -> None:
        assert any(c.expects_no_date for c in cases)
        assert any(c.expected_event_date is not None for c in cases)
