"""Competitors & Infrastructure through the one shared pipeline (Milestone 5.3).

No competitor collector, extractor, verifier or evidence gatherer exists. These
tests drive the shared ones with the real configuration and pin what differs:
the query set (sweeps, one query per competitor, themes), the prompt and event
types offered to extraction, first-party classification of a competitor's own
pages, where the primary-source verification query is aimed, and the guidance
handed to the verifier.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.collection.queries import build_configured_queries, build_domain_queries
from daily_digest.collection.runner import Collector
from daily_digest.config import (
    CompetitorsConfig,
    load_app_config,
    load_carriers_config,
    load_competitors_config,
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
from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.verification.context import build_input as build_verification_input
from daily_digest.verification.evidence import EvidenceGatherer, build_verification_queries
from tests.factories import make_candidate, make_story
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

CI = MonitoringDomain.COMPETITORS_INFRASTRUCTURE
PORTS = IntelligenceDomain.PORTS_TERMINALS
CI_TYPES = {
    "CONCESSION_TENDER",
    "CONCESSION_AWARDED",
    "CONCESSION_EXTENDED",
    "CONCESSION_ENDED",
    "OWNERSHIP_TRANSACTION",
    "NEW_TERMINAL_PROJECT",
    "CAPACITY_EXPANSION",
    "CONSTRUCTION_MILESTONE",
    "OPERATIONS_START",
    "TERMINAL_AUTOMATION",
    "PARTNERSHIP_AGREEMENT",
    "OTHER_PORT_TERMINAL_DEVELOPMENT",
}


@pytest.fixture
def competitors(config_dir: Path) -> CompetitorsConfig:
    return load_competitors_config(config_dir)


def _ci_queries(config_dir: Path, max_queries: int | None = None) -> tuple[SearchQuery, ...]:
    return build_domain_queries(
        CI,
        domains=load_monitoring_domains_config(config_dir),
        sources=load_sources_config(config_dir),
        carriers=load_carriers_config(config_dir),
        corridors=load_corridors_config(config_dir),
        competitors=load_competitors_config(config_dir),
        max_queries=(
            max_queries
            if max_queries is not None
            else load_app_config(config_dir).collection.max_queries_per_run
        ),
    )


# --- profile, taxonomy, materiality -------------------------------------------


class TestProfile:
    def test_maps_to_the_ports_and_terminals_intelligence_domain(self, config_dir: Path) -> None:
        profile = load_monitoring_domains_config(config_dir).get(CI)

        assert profile.label == "Competitors & Infrastructure"
        assert profile.intelligence_domains == (PORTS,)
        assert profile.priority_geographies[:6] == (
            "United Arab Emirates",
            "Saudi Arabia",
            "Oman",
            "Qatar",
            "Bahrain",
            "Kuwait",
        )

    def test_the_taxonomy_is_compact_with_one_fallback(self, config_dir: Path) -> None:
        types = load_event_types_config(config_dir).for_domains((PORTS,))

        assert types.ids() == CI_TYPES
        assert types.fallback() is not None
        assert types.fallback().id == "OTHER_PORT_TERMINAL_DEVELOPMENT"  # type: ignore[union-attr]

    def test_every_type_has_a_description(self, config_dir: Path) -> None:
        for definition in load_event_types_config(config_dir).for_domains((PORTS,)).event_types:
            assert definition.description, definition.id

    def test_rejected_catch_all_names_are_absent(self, config_dir: Path) -> None:
        ids = load_event_types_config(config_dir).ids()

        assert not ids & {"PORT_NEWS", "COMPETITOR_UPDATE", "PORT_INVESTMENT"}

    def test_precedence_rules_are_stated_in_the_descriptions(self, config_dir: Path) -> None:
        types = load_event_types_config(config_dir)

        awarded = types.get("CONCESSION_AWARDED")
        partnership = types.get("PARTNERSHIP_AGREEMENT")
        expansion = types.get("CAPACITY_EXPANSION")
        assert awarded is not None and "build and operate a new terminal" in (
            awarded.description or ""
        )
        assert partnership is not None and "OWNERSHIP_TRANSACTION" in (
            partnership.description or ""
        )
        assert expansion is not None and "NEW_TERMINAL_PROJECT" in (expansion.description or "")

    def test_materiality_guidance_is_qualitative_with_a_hierarchy(self, config_dir: Path) -> None:
        guidance = load_materiality_config(config_dir).for_domain(CI)

        assert any("concession" in item for item in guidance.normally_reportable)
        assert any("awaiting" in item for item in guidance.normally_trackable)
        assert any("memorandum" in item for item in guidance.normally_below_threshold)
        assert len(guidance.source_hierarchy) == 5


# --- queries and coverage -------------------------------------------------------


class TestQueries:
    def test_sweeps_then_one_query_per_competitor_then_themes(self, config_dir: Path) -> None:
        queries = _ci_queries(config_dir)

        kinds = [q.kind for q in queries]
        assert kinds.count(QueryKind.MANDATORY_SOURCE) == 5
        assert kinds.count(QueryKind.COMPETITOR) == 13
        assert kinds.count(QueryKind.THEMATIC) == 8
        assert kinds == sorted(
            kinds,
            key=[QueryKind.MANDATORY_SOURCE, QueryKind.COMPETITOR, QueryKind.THEMATIC].index,
        )
        assert len(queries) <= load_app_config(config_dir).collection.max_queries_per_run

    def test_the_mandatory_sources_are_the_shared_four_and_mawani(self, config_dir: Path) -> None:
        swept = [q.subject for q in _ci_queries(config_dir) if q.kind is QueryKind.MANDATORY_SOURCE]

        assert swept == [
            "wam.ae",
            "mediaoffice.ae",
            "thenationalnews.com",
            "gulfnews.com",
            "mawani.gov.sa",
        ]

    def test_a_competitor_query_ors_its_name_and_aliases(self, config_dir: Path) -> None:
        by_id = {q.query_id: q for q in _ci_queries(config_dir)}

        ad_ports = by_id["competitor:ad-ports-group"]
        assert ad_ports.subject == "AD Ports Group"
        assert ad_ports.text.startswith(
            '("AD Ports Group" OR "AD Ports" OR "Abu Dhabi Ports" OR "Abu Dhabi Ports Group") '
            "(terminal OR port"
        )
        assert by_id["competitor:qterminals"].text.startswith('"QTerminals" (terminal')

    def test_no_competitor_x_event_type_explosion(self, config_dir: Path) -> None:
        queries = _ci_queries(config_dir)

        assert len({q.query_id for q in queries}) == len(queries)
        assert sum(q.kind is QueryKind.COMPETITOR for q in queries) == len(
            load_competitors_config(config_dir)
            .for_domain(MonitoringDomain.COMPETITORS_INFRASTRUCTURE)
            .competitors
        )

    def test_the_cap_trims_themes_before_competitors_and_never_sweeps(
        self, config_dir: Path
    ) -> None:
        kinds = [q.kind for q in _ci_queries(config_dir, max_queries=20)]

        assert kinds.count(QueryKind.MANDATORY_SOURCE) == 5
        assert kinds.count(QueryKind.COMPETITOR) == 13
        assert kinds.count(QueryKind.THEMATIC) == 2

        tight = [q.kind for q in _ci_queries(config_dir, max_queries=8)]
        assert tight.count(QueryKind.MANDATORY_SOURCE) == 5
        assert tight.count(QueryKind.COMPETITOR) == 3
        assert QueryKind.THEMATIC not in tight

    def test_a_domain_without_competitor_terms_issues_no_competitor_queries(
        self, config_dir: Path, competitors: CompetitorsConfig
    ) -> None:
        profile = load_monitoring_domains_config(config_dir).get(
            MonitoringDomain.GOVERNMENT_REGULATION
        )

        queries = build_configured_queries(
            profile, sources=load_sources_config(config_dir), competitors=competitors
        )

        assert QueryKind.COMPETITOR not in {q.kind for q in queries}

    def test_competitor_terms_without_a_competitor_set_issue_none(self, config_dir: Path) -> None:
        profile = load_monitoring_domains_config(config_dir).get(CI)

        queries = build_configured_queries(profile, sources=load_sources_config(config_dir))

        assert QueryKind.COMPETITOR not in {q.kind for q in queries}


class TestCoverage:
    def test_every_source_the_domain_checks_gets_a_row(self, config_dir: Path) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))
        sources = load_sources_config(config_dir).for_domain(CI)

        result = Collector(provider, collection=make_collection_config()).collect(
            _ci_queries(config_dir), sources=sources
        )

        assert len(result.coverage) == 5
        assert {row.status for row in result.coverage} == {SourceCheckStatus.CHECKED}


# --- extraction ---------------------------------------------------------------


def _outcome(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "is_candidate": True,
        "headline": "AD Ports Group wins 30-year concession for Port of Example",
        "summary": "AD Ports Group signed a 30-year concession to operate the Port of Example.",
        "possible_event_date": "2026-03-02",
        "entities": ["AD Ports Group", "Port of Example", "Example Port Authority"],
        "countries": ["Egypt"],
        "business_lines": ["PORTS"],
        "event_type": "CONCESSION_AWARDED",
        "corridors": [],
        "reason_for_candidate": "A competitor wins a terminal concession on a monitored corridor.",
    }
    return fields | overrides


def _reply(**overrides: Any) -> httpx.Response:
    return json_response(openai_response(output=[openai_output_text(_outcome(**overrides))]))


def _extractor(
    config_dir: Path,
    repo_root: Path,
    *responses: httpx.Response,
    competitors: CompetitorsConfig | None = None,
) -> tuple[CandidateExtractor, list[httpx.Request]]:
    provider, requests = mock_model_provider(*responses)
    extractor = CandidateExtractor(
        provider,
        profile=load_monitoring_domains_config(config_dir).get(CI),
        event_types=load_event_types_config(config_dir),
        corridors=load_corridors_config(config_dir),
        sources=load_sources_config(config_dir),
        prompts_dir=repo_root / "prompts",
        competitors=competitors,
    )
    return extractor, requests


class TestExtraction:
    def test_only_ports_and_terminals_types_are_offered(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, requests = _extractor(config_dir, repo_root, _reply())

        extractor.extract_one(make_search_result())

        body = json.loads(requests[0].content)
        branches = body["text"]["format"]["schema"]["properties"]["event_type"]["anyOf"]
        offered = next(b["enum"] for b in branches if b.get("type") == "string")
        assert set(offered) == CI_TYPES
        assert "SERVICE_LAUNCH" not in body["input"]
        assert "REGULATION_ADOPTED" not in body["input"]

    def test_the_domain_prompt_geographies_and_query_kind_are_sent(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, requests = _extractor(config_dir, repo_root, _reply())
        query = SearchQuery(
            query_id="competitor:ad-ports-group",
            text="AD Ports",
            kind=QueryKind.COMPETITOR,
            subject="AD Ports Group",
        )

        extractor.extract_one(make_search_result(), query=query)

        body = json.loads(requests[0].content)
        assert body["instructions"].startswith(
            "# Competitors & Infrastructure candidate extraction"
        )
        assert "Priority geographies: United Arab Emirates, Saudi Arabia" in body["input"]
        assert "returned by a COMPETITOR search (AD Ports Group)" in body["input"]

    def test_candidates_are_classified_into_ports_and_terminals(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply())

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.intelligence_domain is PORTS
        assert decision.candidate.event_type == "CONCESSION_AWARDED"
        # The model's entity strings are kept as given, never canonicalised.
        assert decision.candidate.entities[0] == "AD Ports Group"

    def test_an_unknown_type_falls_back_to_the_domains_own_catch_all(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply(event_type="REGULATION_ADOPTED"))

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.used_fallback_event_type
        assert decision.candidate is not None
        assert decision.candidate.event_type == "OTHER_PORT_TERMINAL_DEVELOPMENT"

    @pytest.mark.parametrize(
        "url",
        ["https://www.adportsgroup.com/en/news/concession", "https://adports.ae/news/x"],
    )
    def test_a_competitors_own_page_is_first_party(
        self, config_dir: Path, repo_root: Path, competitors: CompetitorsConfig, url: str
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply(), competitors=competitors)

        decision, _ = extractor.extract_one(make_search_result(url=url))

        assert decision.candidate is not None
        source = decision.candidate.sources[0]
        assert source.tier is SourceTier.TIER_1
        assert source.source_type is SourceType.COMPANY_NEWSROOM

    def test_without_competitors_the_page_stays_unclassified(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply())

        decision, _ = extractor.extract_one(
            make_search_result(url="https://www.adportsgroup.com/en/news/concession")
        )

        assert decision.candidate is not None
        assert decision.candidate.sources[0].tier is SourceTier.TIER_3

    def test_a_configured_mandatory_source_keeps_its_own_classification(
        self, config_dir: Path, repo_root: Path, competitors: CompetitorsConfig
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply(), competitors=competitors)

        decision, _ = extractor.extract_one(
            make_search_result(url="https://mawani.gov.sa/en/news/1")
        )

        assert decision.candidate is not None
        assert decision.candidate.sources[0].source_type is SourceType.GOVERNMENT


class TestExtractionPrompt:
    @pytest.fixture
    def prompt(self, repo_root: Path) -> str:
        text = (repo_root / "prompts" / "competitors_infrastructure_extraction.md").read_text(
            encoding="utf-8"
        )
        return " ".join(text.lower().split())

    def test_rejects_what_the_milestone_names(self, prompt: str) -> None:
        for phrase in (
            "public relations",
            "esg",
            "executive appointments",
            "conference participation",
            "rankings",
            "routine throughput",
            "memorandum of understanding",
            "small equipment",
            "no material milestone",
            "old project",
        ):
            assert phrase in prompt, phrase

    def test_is_not_general_port_or_construction_news(self, prompt: str) -> None:
        assert "this is not general construction news or general port news" in prompt
        assert "do not treat general port news from anywhere in the world as relevant" in prompt

    def test_defines_entity_order_without_canonicalising(self, prompt: str) -> None:
        assert "entities, in this order" in prompt
        assert "do not add a parent or alternative company name" in prompt

    def test_never_asks_for_verification_questions(self, prompt: str) -> None:
        assert "do not attempt any of these" in prompt
        assert "whether it is worth tracking over time" in prompt

    def test_dates_follow_the_stage_and_are_never_substituted(self, prompt: str) -> None:
        assert "a planned completion or opening date is never the date" in prompt
        assert "never substitute the publication date" in prompt


# --- verification ---------------------------------------------------------------


class TestVerifierContext:
    def test_the_domains_guidance_and_hierarchy_are_supplied(self, config_dir: Path) -> None:
        text = build_verification_input(
            make_packet(),
            event_types=load_event_types_config(config_dir),
            guidance=load_materiality_config(config_dir).for_domain(CI),
            domain_label="Competitors & Infrastructure",
        )

        assert "## Materiality guidance (Competitors & Infrastructure)" in text
        assert "## Source hierarchy (Competitors & Infrastructure)" in text
        assert "1. The granting port authority" in text
        assert "not its wider commercial consequence" in text


def _ci_candidate(*entities: str) -> Any:
    return make_candidate(
        headline="Abu Dhabi Ports wins concession for Port of Example",
        entities=entities,
        intelligence_domain=PORTS,
        event_type="CONCESSION_AWARDED",
        corridors=(),
    )


class TestEvidenceQueries:
    def test_a_named_competitor_gets_a_primary_source_query(
        self, config_dir: Path, competitors: CompetitorsConfig
    ) -> None:
        queries = build_verification_queries(
            _ci_candidate("Abu Dhabi Ports", "Port of Example"),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            competitors=competitors,
            max_queries=3,
        )

        assert queries[1] == ("site:adportsgroup.com Abu Dhabi Ports wins concession Port Example")

    def test_a_competitor_precedes_a_named_authority(
        self, config_dir: Path, competitors: CompetitorsConfig
    ) -> None:
        queries = build_verification_queries(
            _ci_candidate("Mawani", "Red Sea Gateway Terminal"),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            competitors=competitors,
            max_queries=3,
        )

        assert queries[1].startswith("site:rsgt.com ")

    def test_an_authority_is_used_when_no_competitor_is_named(
        self, config_dir: Path, competitors: CompetitorsConfig
    ) -> None:
        queries = build_verification_queries(
            _ci_candidate("Mawani", "Unconfigured Terminals Co"),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            competitors=competitors,
            max_queries=3,
        )

        assert queries[1].startswith("site:mawani.gov.sa ")

    def test_a_carrier_still_takes_precedence(
        self, config_dir: Path, competitors: CompetitorsConfig
    ) -> None:
        # Shipping candidates aim exactly where they did before Milestone 5.3.
        queries = build_verification_queries(
            make_candidate(entities=("APM Terminals", "Maersk")),
            carriers=make_carriers_config(),
            sources=load_sources_config(config_dir),
            competitors=competitors,
            max_queries=3,
        )

        assert queries[1].startswith("site:maersk.com ")


class _NoResults(SearchProvider):
    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        return SearchResponse(results=(), provider="fake", query_id=query_id, elapsed_seconds=0.0)


class TestEvidenceGatherer:
    def test_the_shortlist_resolves_competitor_aliases(
        self, config_dir: Path, competitors: CompetitorsConfig
    ) -> None:
        story = make_story(
            canonical_title="Earlier development",
            event_date=None,
            entities=("AD Ports Group",),
            geographies=("Kazakhstan",),
            intelligence_domains=(PORTS,),
            event_type="NEW_TERMINAL_PROJECT",
            corridors=(),
        )
        candidate = make_candidate(
            headline="Something else entirely",
            possible_event_date=None,
            entities=("Abu Dhabi Ports",),
            countries=("Egypt",),
            intelligence_domain=PORTS,
            event_type="CONCESSION_AWARDED",
            corridors=(),
        )

        def gather(with_competitors: CompetitorsConfig | None) -> Any:
            return EvidenceGatherer(
                _NoResults(),
                carriers=load_carriers_config(config_dir),
                sources=load_sources_config(config_dir),
                config=load_app_config(config_dir).verification,
                competitors=with_competitors,
            ).gather(candidate, stories=[story])

        assert gather(None).shortlist == ()
        assert [m.story.event_id for m in gather(competitors).shortlist] == [story.event_id]


# --- frozen fixtures ------------------------------------------------------------

EXTRACTION_FIXTURE = "evals/cases/competitors_infrastructure_extraction_v1.jsonl"
VERIFICATION_FIXTURE = "evals/cases/competitors_infrastructure_verification_v1.jsonl"


class TestExtractionFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        from daily_digest.extraction.evaluation import load_cases

        return load_cases(repo_root / EXTRACTION_FIXTURE)

    def test_eighteen_to_twenty_two_cases(self, cases: tuple[Any, ...]) -> None:
        assert 18 <= len(cases) <= 22

    def test_every_expected_type_is_a_ports_and_terminals_type(
        self, cases: tuple[Any, ...]
    ) -> None:
        expected = {c.expected_event_type for c in cases if c.expected_is_candidate}

        assert expected <= CI_TYPES
        assert len(expected) >= 9

    def test_negatives_and_absent_dates_are_measurable(self, cases: tuple[Any, ...]) -> None:
        assert sum(not c.expected_is_candidate for c in cases) >= 8
        assert any(c.expected_is_candidate and c.expected_event_date is None for c in cases)

    def test_it_covers_the_milestone_categories(self, cases: tuple[Any, ...]) -> None:
        categories = {c.category for c in cases}

        for required in (
            "concession_award",
            "concession_extension",
            "terminal_acquisition",
            "terminal_divestment",
            "capacity_expansion",
            "greenfield_terminal",
            "automation_programme",
            "commissioning",
            "construction_milestone",
            "project_announcement",
            "project_restatement",
            "routine_throughput",
            "generic_mou",
            "executive_appointment",
            "small_equipment_delivery",
            "old_project_repeated",
            "ambiguous_thin_snippet",
            "same_operator_unrelated_development",
            "first_party_release",
            "secondary_report_same_event",
        ):
            assert required in categories, required


class TestVerificationFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        from daily_digest.verification.evaluation import load_verification_cases

        return load_verification_cases(repo_root / VERIFICATION_FIXTURE)

    def test_fourteen_to_eighteen_cases(self, cases: tuple[Any, ...]) -> None:
        assert 14 <= len(cases) <= 18

    def test_every_decision_is_exercised(self, cases: tuple[Any, ...]) -> None:
        decisions = {c.expected_decision.value for c in cases}

        assert decisions == {"NEW", "UPDATE", "DUPLICATE", "STALE", "MONITOR", "REJECT"}

    def test_every_expected_match_is_shortlisted_under_the_competitor_key(
        self, cases: tuple[Any, ...], competitors: CompetitorsConfig
    ) -> None:
        from daily_digest.verification.shortlist import competitor_entity_key

        key = competitor_entity_key(competitors)
        for case in cases:
            shortlisted = case.packet(entity_key=key).shortlist_ids
            if case.expected_matched_story_id is not None:
                assert case.expected_matched_story_id in shortlisted, case.case_id

    def test_the_false_match_traps_put_a_same_operator_or_port_story_in_front(
        self, cases: tuple[Any, ...], competitors: CompetitorsConfig
    ) -> None:
        from daily_digest.verification.shortlist import competitor_entity_key

        key = competitor_entity_key(competitors)
        traps = {
            "civ-01-new-concession-same-operator-elsewhere",
            "civ-05-stale-old-project-same-operator",
            "civ-09-same-competitor-different-asset",
            "civ-10-same-port-different-terminal",
        }
        for case in cases:
            if case.case_id in traps:
                assert case.expected_matched_story_id is None
                assert case.packet(entity_key=key).shortlist, case.case_id

    def test_alias_pairs_are_present(self, cases: tuple[Any, ...]) -> None:
        entities = {e for c in cases for e in c.candidate.entities}

        assert {"Abu Dhabi Ports", "RSGT", "APMT", "SGP"} <= entities

    def test_it_covers_the_milestone_categories(self, cases: tuple[Any, ...]) -> None:
        categories = {c.category for c in cases}

        for required in (
            "new_concession",
            "update_construction_milestone",
            "update_project_commissioning",
            "duplicate_media_coverage",
            "stale_old_project",
            "monitor_early_stage_concession",
            "reject_vague_mou",
            "reject_routine_throughput",
            "same_competitor_different_asset",
            "same_port_unrelated_terminal",
            "acquisition_to_close",
            "reportable_not_trackable",
            "old_concession_as_new",
            "first_party_conflicts_with_secondary",
        ):
            assert required in categories, required
        assert any(not c.expected_report_eligible and c.expected_should_track for c in cases)
