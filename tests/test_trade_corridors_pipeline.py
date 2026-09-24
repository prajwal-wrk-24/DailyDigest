"""Trade Corridors through the one shared pipeline (Milestone 5.4).

No corridor collector, extractor, verifier or evidence gatherer exists. These
tests drive the shared ones with the real configuration and pin what differs:
the query set (sweeps, one query per corridor, themes), the prompt, event
types and corridors offered to extraction, where the primary-source
verification query is aimed, the corridor-aware shortlist, and the guidance
handed to the verifier. They also pin that the other three domains did not
move.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.collection.queries import build_configured_queries, build_domain_queries
from daily_digest.collection.runner import Collector
from daily_digest.config import (
    CorridorsConfig,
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
from daily_digest.models.verification import MatchReason
from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.verification.context import build_input as build_verification_input
from daily_digest.verification.evaluation import VerificationCase, load_verification_cases
from daily_digest.verification.evidence import EvidenceGatherer, build_verification_queries
from daily_digest.verification.shortlist import (
    competitor_entity_key,
    corridor_key,
    shortlist_stories,
)
from tests.factories import make_candidate, make_story
from tests.factories_extraction import make_search_result
from tests.factories_openai import mock_model_provider, openai_output_text, openai_response
from tests.factories_search import (
    brave_payload,
    brave_result,
    json_response,
    make_collection_config,
    mock_provider,
)
from tests.factories_verification import make_packet

TC = MonitoringDomain.TRADE_CORRIDORS
CORRIDORS_DOMAIN = IntelligenceDomain.TRADE_CORRIDORS
TC_TYPES = {
    "CORRIDOR_AGREEMENT",
    "CORRIDOR_INFRASTRUCTURE_MILESTONE",
    "CORRIDOR_SERVICE_LAUNCH",
    "CORRIDOR_CAPACITY_CHANGE",
    "BORDER_CUSTOMS_FACILITATION",
    "CORRIDOR_DISRUPTION",
    "ROUTE_REALIGNMENT",
    "OTHER_TRADE_CORRIDOR_DEVELOPMENT",
}
BRAVE_QUERY_LIMIT = 400
"""Brave's documented maximum query length, in characters."""


@pytest.fixture
def corridors(config_dir: Path) -> CorridorsConfig:
    return load_corridors_config(config_dir)


def _tc_queries(config_dir: Path, max_queries: int | None = None) -> tuple[SearchQuery, ...]:
    return build_domain_queries(
        TC,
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
    def test_maps_to_the_trade_corridors_intelligence_domain(self, config_dir: Path) -> None:
        profile = load_monitoring_domains_config(config_dir).get(TC)

        assert profile.label == "Trade Corridors"
        assert profile.intelligence_domains == (CORRIDORS_DOMAIN,)
        assert profile.extraction_prompt == "trade_corridors_extraction.md"
        assert profile.priority_geographies[:3] == (
            "United Arab Emirates",
            "Saudi Arabia",
            "Oman",
        )
        assert {"Iraq", "Türkiye", "India", "East Africa"} <= set(profile.priority_geographies)

    def test_the_taxonomy_is_compact_with_one_fallback(self, config_dir: Path) -> None:
        types = load_event_types_config(config_dir).for_domains((CORRIDORS_DOMAIN,))

        assert set(types.ids()) == TC_TYPES
        assert [t.id for t in types.event_types if t.is_fallback] == [
            "OTHER_TRADE_CORRIDOR_DEVELOPMENT"
        ]

    def test_every_type_states_its_event_date(self, config_dir: Path) -> None:
        types = load_event_types_config(config_dir).for_domains((CORRIDORS_DOMAIN,))

        for definition in types.event_types:
            assert definition.description, definition.id
            if not definition.is_fallback:
                assert "event date" in definition.description.lower(), definition.id

    def test_domain_boundaries_are_stated_in_the_descriptions(self, config_dir: Path) -> None:
        by_id = {
            d.id: d.description or ""
            for d in load_event_types_config(config_dir)
            .for_domains((CORRIDORS_DOMAIN,))
            .event_types
        }

        assert "Shipping event" in by_id["CORRIDOR_SERVICE_LAUNCH"]
        assert "Shipping event" in by_id["CORRIDOR_DISRUPTION"]
        assert "Shipping event" in by_id["ROUTE_REALIGNMENT"]
        assert "Government & Regulation" in by_id["BORDER_CUSTOMS_FACILITATION"]
        assert "CORRIDOR_INFRASTRUCTURE_MILESTONE" in by_id["CORRIDOR_AGREEMENT"]
        assert "first commercial" in by_id["CORRIDOR_SERVICE_LAUNCH"]

    def test_the_ids_do_not_reuse_another_domains_names(self, config_dir: Path) -> None:
        # CAPACITY_EXPANSION and SERVICE_LAUNCH already mean ports and carriers.
        registry = load_event_types_config(config_dir)

        for type_id in TC_TYPES:
            definition = registry.get(type_id)
            assert definition is not None
            assert definition.domain is CORRIDORS_DOMAIN

    def test_materiality_guidance_is_qualitative_with_a_hierarchy(self, config_dir: Path) -> None:
        guidance = load_materiality_config(config_dir).for_domain(TC)

        reportable = " ".join(guidance.normally_reportable).lower()
        trackable = " ".join(guidance.normally_trackable)
        below = " ".join(guidance.normally_below_threshold).lower()
        assert "commercial operation" in reportable
        assert "border" in reportable
        assert "IMEC" in trackable
        assert "Development Road" in trackable
        assert "memorandum of understanding" in below
        assert "feasibility study" in below
        assert guidance.source_hierarchy[0].startswith("The governments")
        assert "rely on the official or operator source" in guidance.source_hierarchy[-1]


# --- queries ------------------------------------------------------------------


class TestQueries:
    def test_sweeps_then_one_query_per_corridor_then_themes(
        self, config_dir: Path, corridors: CorridorsConfig
    ) -> None:
        queries = _tc_queries(config_dir)
        kinds = [q.kind for q in queries]

        assert kinds == (
            [QueryKind.MANDATORY_SOURCE] * 8 + [QueryKind.CORRIDOR] * 8 + [QueryKind.THEMATIC] * 6
        )
        assert [q.subject for q in queries if q.kind is QueryKind.CORRIDOR] == [
            c.name for c in corridors.for_domain(TC).corridors
        ]

    def test_the_mandatory_sources_are_the_shared_four_and_four_rail_bodies(
        self, config_dir: Path
    ) -> None:
        domains = load_sources_config(config_dir).for_domain(TC).domains()

        assert domains == (
            "wam.ae",
            "mediaoffice.ae",
            "thenationalnews.com",
            "gulfnews.com",
            "etihadrail.ae",
            "hafeetrail.com",
            "sar.com.sa",
            "middlecorridor.com",
        )

    def test_the_new_sources_are_checked_only_by_trade_corridors(self, config_dir: Path) -> None:
        sources = load_sources_config(config_dir)
        new = {"etihadrail.ae", "hafeetrail.com", "sar.com.sa", "middlecorridor.com"}

        for domain in MonitoringDomain:
            if domain is not TC:
                assert not new & set(sources.for_domain(domain).domains()), domain

    def test_a_corridor_query_ors_its_name_and_aliases(self, config_dir: Path) -> None:
        query = next(q for q in _tc_queries(config_dir) if q.query_id == "corridor:middle-corridor")

        assert query.text.startswith(
            '("Middle Corridor" OR "Trans-Caspian International Transport Route" OR "TITR"'
        )
        assert query.text.endswith("(freight OR cargo OR rail OR logistics OR trade OR route)")

    def test_no_corridor_x_event_type_explosion(self, config_dir: Path) -> None:
        queries = _tc_queries(config_dir)

        assert len(queries) == 22
        assert len(queries) <= load_app_config(config_dir).collection.max_queries_per_run
        assert len({q.query_id for q in queries}) == len(queries)

    def test_every_query_fits_the_search_providers_limit(self, config_dir: Path) -> None:
        for query in _tc_queries(config_dir):
            assert len(query.text) <= BRAVE_QUERY_LIMIT, query.query_id

    def test_the_cap_trims_themes_before_corridors_and_never_sweeps(self, config_dir: Path) -> None:
        queries = _tc_queries(config_dir, max_queries=12)
        kinds = [q.kind for q in queries]

        assert kinds.count(QueryKind.MANDATORY_SOURCE) == 8
        assert kinds.count(QueryKind.CORRIDOR) == 4
        assert QueryKind.THEMATIC not in kinds

    def test_a_domain_without_corridor_terms_issues_no_corridor_queries(
        self, config_dir: Path, corridors: CorridorsConfig
    ) -> None:
        profile = load_monitoring_domains_config(config_dir).get(
            MonitoringDomain.GOVERNMENT_REGULATION
        )

        queries = build_configured_queries(
            profile,
            sources=load_sources_config(config_dir).for_domain(
                MonitoringDomain.GOVERNMENT_REGULATION
            ),
            corridors=corridors,
        )

        assert QueryKind.CORRIDOR not in {q.kind for q in queries}

    def test_corridor_terms_without_a_corridor_set_issue_none(self, config_dir: Path) -> None:
        queries = build_configured_queries(
            load_monitoring_domains_config(config_dir).get(TC),
            sources=load_sources_config(config_dir).for_domain(TC),
        )

        assert QueryKind.CORRIDOR not in {q.kind for q in queries}

    def test_no_competitor_or_carrier_queries(self, config_dir: Path) -> None:
        kinds = {q.kind for q in _tc_queries(config_dir)}

        assert not kinds & {QueryKind.COMPETITOR, QueryKind.CARRIER}


class TestCoverage:
    def test_every_source_the_domain_checks_gets_a_row(self, config_dir: Path) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))
        sources = load_sources_config(config_dir).for_domain(TC)

        result = Collector(provider, collection=make_collection_config()).collect(
            _tc_queries(config_dir), sources=sources
        )

        assert len(result.coverage) == 8
        assert {row.status for row in result.coverage} == {SourceCheckStatus.CHECKED}


# --- extraction ---------------------------------------------------------------


def _outcome(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "is_candidate": True,
        "headline": "Etihad Rail and AD Ports launch rail freight service to Fujairah",
        "summary": "A rail freight service linking Fujairah Terminals to the UAE network began.",
        "possible_event_date": "2026-06-02",
        "entities": ["Etihad Rail", "AD Ports Group", "Fujairah Terminals"],
        "countries": ["United Arab Emirates"],
        "business_lines": ["LOGISTICS"],
        "event_type": "CORRIDOR_SERVICE_LAUNCH",
        "corridors": ["Etihad Rail network"],
        "reason_for_candidate": "A port-to-inland rail freight service began operating.",
    }
    return fields | overrides


def _reply(**overrides: Any) -> httpx.Response:
    return json_response(openai_response(output=[openai_output_text(_outcome(**overrides))]))


def _extractor(
    config_dir: Path, repo_root: Path, *responses: httpx.Response
) -> tuple[CandidateExtractor, list[httpx.Request]]:
    provider, requests = mock_model_provider(*responses)
    extractor = CandidateExtractor(
        provider,
        profile=load_monitoring_domains_config(config_dir).get(TC),
        event_types=load_event_types_config(config_dir),
        corridors=load_corridors_config(config_dir).for_domain(TC),
        sources=load_sources_config(config_dir),
        prompts_dir=repo_root / "prompts",
        competitors=load_competitors_config(config_dir),
    )
    return extractor, requests


class TestExtraction:
    def test_only_trade_corridors_types_are_offered(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, requests = _extractor(config_dir, repo_root, _reply())

        extractor.extract_one(make_search_result())

        body = json.loads(requests[0].content)
        branches = body["text"]["format"]["schema"]["properties"]["event_type"]["anyOf"]
        offered = next(b["enum"] for b in branches if b.get("type") == "string")
        assert set(offered) == TC_TYPES
        assert "- SERVICE_LAUNCH:" not in body["input"]
        assert "- CAPACITY_EXPANSION:" not in body["input"]

    def test_the_domain_prompt_corridors_and_query_kind_are_sent(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, requests = _extractor(config_dir, repo_root, _reply())
        query = SearchQuery(
            query_id="corridor:middle-corridor",
            text="Middle Corridor",
            kind=QueryKind.CORRIDOR,
            subject="Middle Corridor",
        )

        extractor.extract_one(make_search_result(), query=query)

        body = json.loads(requests[0].content)
        assert body["instructions"].startswith("# Trade Corridors candidate extraction")
        assert (
            "Configured trade corridors: India-Middle East-Europe Economic Corridor, "
            "Middle Corridor, Iraq Development Road" in body["input"]
        )
        assert "Red Sea-Suez" not in body["input"]
        assert "returned by a CORRIDOR search (Middle Corridor)" in body["input"]

    def test_candidates_keep_the_models_corridor_wording(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply(corridors=["TITR"]))

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.intelligence_domain is CORRIDORS_DOMAIN
        assert decision.candidate.event_type == "CORRIDOR_SERVICE_LAUNCH"
        # Identity is resolved at comparison time; the stored string is the
        # source's own wording.
        assert decision.candidate.corridors == ("TITR",)

    def test_an_unknown_type_falls_back_to_the_domains_own_catch_all(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply(event_type="CAPACITY_EXPANSION"))

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.used_fallback_event_type
        assert decision.candidate is not None
        assert decision.candidate.event_type == "OTHER_TRADE_CORRIDOR_DEVELOPMENT"

    def test_a_rail_operators_own_page_is_first_party(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply())

        decision, _ = extractor.extract_one(
            make_search_result(url="https://etihadrail.ae/en/post/freight-service")
        )

        assert decision.candidate is not None
        source = decision.candidate.sources[0]
        assert source.tier is SourceTier.TIER_1
        assert source.source_type is SourceType.COMPANY_NEWSROOM


class TestExtractionPrompt:
    @pytest.fixture
    def prompt(self, repo_root: Path) -> str:
        return (repo_root / "prompts" / "trade_corridors_extraction.md").read_text(encoding="utf-8")

    def test_rejects_what_the_milestone_names(self, prompt: str) -> None:
        for phrase in (
            "Belt and Road",
            "political support",
            "Conference speeches",
            "memorandum of understanding",
            "old corridor concept",
            "Speculative maps",
            "Routine freight or trade statistics",
        ):
            assert phrase in prompt, phrase

    def test_distinguishes_a_corridor_development_from_an_infrastructure_project(
        self, prompt: str
    ) -> None:
        assert "## A corridor development, not an infrastructure project" in prompt
        assert "new railway station" in prompt
        assert "missing link" in prompt

    def test_states_which_domain_owns_what(self, prompt: str) -> None:
        assert "**Shipping & Maritime:**" in prompt
        assert "**Competitors & Infrastructure:**" in prompt
        assert "**Government & Regulation:**" in prompt
        assert "Choose by the central development, not by the companies involved." in prompt

    def test_corridors_are_named_as_the_source_names_them(self, prompt: str) -> None:
        assert "Use the result's own wording" in prompt
        assert "Do not translate it into another name" in prompt

    def test_never_asks_for_verification_questions(self, prompt: str) -> None:
        assert "whether it is worth tracking over time" in prompt
        assert "Do not attempt any of these." in prompt

    def test_dates_follow_the_stage_and_are_never_substituted(self, prompt: str) -> None:
        assert "Never substitute the publication date" in prompt
        assert "A planned opening or completion date is never the date" in prompt


class TestVerifierContext:
    def test_the_domains_guidance_and_hierarchy_are_supplied(self, config_dir: Path) -> None:
        text = build_verification_input(
            make_packet(),
            event_types=load_event_types_config(config_dir),
            guidance=load_materiality_config(config_dir).for_domain(TC),
            domain_label="Trade Corridors",
        )

        assert "## Materiality guidance (Trade Corridors)" in text
        assert "## Source hierarchy (Trade Corridors)" in text
        assert "1. The governments, ministries or corridor authorities" in text


# --- evidence and the shortlist -------------------------------------------------


def _tc_candidate(
    *entities: str, corridors: tuple[str, ...] = (), countries: tuple[str, ...] = ()
) -> Any:
    return make_candidate(
        headline="Etihad Rail launches freight service to Example Hub",
        possible_event_date=None,
        entities=entities,
        countries=countries,
        intelligence_domain=CORRIDORS_DOMAIN,
        event_type="CORRIDOR_SERVICE_LAUNCH",
        corridors=corridors,
    )


def _tc_story(
    *, corridors: tuple[str, ...] = (), geographies: tuple[str, ...] = (), **fields: Any
) -> Any:
    return make_story(
        canonical_title=fields.pop("canonical_title", "Unrelated earlier development"),
        event_date=None,
        entities=fields.pop("entities", ()),
        geographies=geographies,
        intelligence_domains=(CORRIDORS_DOMAIN,),
        event_type=fields.pop("event_type", "CORRIDOR_AGREEMENT"),
        corridors=corridors,
    )


class TestEvidenceQueries:
    @pytest.mark.parametrize(
        ("entity", "domain"),
        [
            ("Etihad Rail", "etihadrail.ae"),
            ("Hafeet Rail", "hafeetrail.com"),
            ("SAR", "sar.com.sa"),
            ("TITR Association", "middlecorridor.com"),
        ],
    )
    def test_a_named_rail_operator_gets_a_primary_source_query(
        self, config_dir: Path, entity: str, domain: str
    ) -> None:
        queries = build_verification_queries(
            _tc_candidate(entity, "Example Hub"),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            competitors=load_competitors_config(config_dir),
            max_queries=3,
        )

        assert queries[1].startswith(f"site:{domain} ")

    def test_a_competitor_still_precedes_a_rail_operator(self, config_dir: Path) -> None:
        queries = build_verification_queries(
            _tc_candidate("Etihad Rail", "AD Ports Group"),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            competitors=load_competitors_config(config_dir),
            max_queries=3,
        )

        assert queries[1].startswith("site:adportsgroup.com ")


class TestCorridorShortlist:
    def test_an_alias_pair_is_a_shared_corridor(self, corridors: CorridorsConfig) -> None:
        story = _tc_story(corridors=("Middle Corridor",))
        candidate = _tc_candidate(corridors=("Trans-Caspian International Transport Route",))

        assert shortlist_stories(candidate, [story]) == ()
        matches = shortlist_stories(candidate, [story], corridor_key=corridor_key(corridors))
        assert [m.story.event_id for m in matches] == [story.event_id]
        assert matches[0].reasons == (MatchReason.SHARED_CORRIDOR,)

    def test_development_road_variants_are_one_corridor(self, corridors: CorridorsConfig) -> None:
        story = _tc_story(corridors=("Iraq-Türkiye Development Road",))
        candidate = _tc_candidate(corridors=("Development Road",))

        matches = shortlist_stories(candidate, [story], corridor_key=corridor_key(corridors))

        assert MatchReason.SHARED_CORRIDOR in matches[0].reasons

    def test_same_geography_different_corridor_is_not_a_shared_corridor(
        self, corridors: CorridorsConfig
    ) -> None:
        # Hafeet Rail and the UAE national network both run through the UAE;
        # the shared country is a reason to compare, never a shared corridor.
        story = _tc_story(corridors=("Hafeet Rail",), geographies=("United Arab Emirates",))
        candidate = _tc_candidate(
            corridors=("Etihad Rail network",), countries=("United Arab Emirates",)
        )

        matches = shortlist_stories(candidate, [story], corridor_key=corridor_key(corridors))

        assert matches[0].reasons == (MatchReason.SHARED_GEOGRAPHY,)

    def test_same_operator_different_route_is_only_a_shared_entity(
        self, corridors: CorridorsConfig
    ) -> None:
        story = _tc_story(entities=("Etihad Rail",), corridors=("Hafeet Rail",))
        candidate = _tc_candidate("Etihad Rail", corridors=("GCC Railway",))

        matches = shortlist_stories(candidate, [story], corridor_key=corridor_key(corridors))

        assert MatchReason.SHARED_CORRIDOR not in matches[0].reasons
        assert MatchReason.SHARED_ENTITY in matches[0].reasons

    def test_the_gatherer_resolves_corridor_aliases(
        self, config_dir: Path, corridors: CorridorsConfig
    ) -> None:
        story = _tc_story(corridors=("IMEC",))
        candidate = _tc_candidate(corridors=("India-Middle East-Europe Economic Corridor",))

        def gather(with_corridors: CorridorsConfig | None) -> Any:
            return EvidenceGatherer(
                _NoResults(),
                carriers=load_carriers_config(config_dir),
                sources=load_sources_config(config_dir),
                config=load_app_config(config_dir).verification,
                corridors=with_corridors,
            ).gather(candidate, stories=[story])

        assert gather(None).shortlist == ()
        assert [m.story.event_id for m in gather(corridors).shortlist] == [story.event_id]


class _NoResults(SearchProvider):
    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        return SearchResponse(results=(), provider="fake", query_id=query_id, elapsed_seconds=0.0)


# --- the other domains did not move --------------------------------------------

EXISTING_VERIFICATION_FIXTURES = (
    "evals/cases/shipping_verification_v2.jsonl",
    "evals/cases/government_regulation_verification_v1.jsonl",
    "evals/cases/competitors_infrastructure_verification_v1.jsonl",
)


class TestExistingDomainsUnchanged:
    @pytest.mark.parametrize("fixture", EXISTING_VERIFICATION_FIXTURES)
    def test_every_existing_shortlist_is_identical_with_the_corridor_key(
        self, repo_root: Path, config_dir: Path, corridors: CorridorsConfig, fixture: str
    ) -> None:
        entity_key = competitor_entity_key(load_competitors_config(config_dir))
        for case in load_verification_cases(repo_root / fixture):
            before = case.packet(entity_key=entity_key).shortlist
            after = case.packet(entity_key=entity_key, corridor_key=corridor_key(corridors))
            assert after.shortlist == before, case.case_id

    @pytest.mark.parametrize("fixture", EXISTING_VERIFICATION_FIXTURES)
    def test_no_existing_candidate_names_a_trade_corridors_only_source(
        self, repo_root: Path, config_dir: Path, fixture: str
    ) -> None:
        # So no existing domain's primary-source verification query moves.
        sources = load_sources_config(config_dir)
        for case in load_verification_cases(repo_root / fixture):
            for entity in case.candidate.entities:
                found = sources.find(entity)
                assert found is None or found.monitored_by != (TC,), (case.case_id, entity)


# --- frozen fixtures ------------------------------------------------------------

EXTRACTION_FIXTURE = "evals/cases/trade_corridors_extraction_v1.jsonl"
VERIFICATION_FIXTURE = "evals/cases/trade_corridors_verification_v1.jsonl"


class TestExtractionFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        from daily_digest.extraction.evaluation import load_cases

        return load_cases(repo_root / EXTRACTION_FIXTURE)

    def test_twenty_to_twenty_four_cases(self, cases: tuple[Any, ...]) -> None:
        assert 20 <= len(cases) <= 24

    def test_every_expected_type_is_a_trade_corridors_type(self, cases: tuple[Any, ...]) -> None:
        for case in cases:
            if case.expected_is_candidate:
                assert case.expected_event_type in TC_TYPES, case.case_id
            else:
                assert case.expected_event_type is None, case.case_id

    def test_every_non_fallback_type_is_exercised(self, cases: tuple[Any, ...]) -> None:
        exercised = {c.expected_event_type for c in cases if c.expected_is_candidate}

        assert exercised == TC_TYPES - {"OTHER_TRADE_CORRIDOR_DEVELOPMENT"}

    def test_negatives_and_absent_dates_are_measurable(self, cases: tuple[Any, ...]) -> None:
        assert sum(not c.expected_is_candidate for c in cases) >= 6
        assert any(c.expected_is_candidate and c.expected_event_date is None for c in cases)

    def test_the_cross_domain_routing_cases_are_negatives(self, cases: tuple[Any, ...]) -> None:
        by_category = {c.category: c for c in cases}

        for category in (
            "port_expansion_belongs_to_competitors",
            "carrier_service_belongs_to_shipping",
            "national_customs_rule_belongs_to_government",
        ):
            assert not by_category[category].expected_is_candidate, category
        assert by_category["rail_sea_service_launch"].expected_is_candidate

    def test_it_covers_the_milestone_categories(self, cases: tuple[Any, ...]) -> None:
        categories = {c.category for c in cases}

        for required in (
            "rail_sea_service_launch",
            "multimodal_corridor_launch",
            "corridor_expansion",
            "construction_milestone",
            "first_commercial_freight_movement",
            "new_border_crossing",
            "corridor_customs_facilitation",
            "corridor_disruption",
            "capacity_increase",
            "transit_time_reduction",
            "route_realignment",
            "rail_port_connection",
            "vague_corridor_mou",
            "political_support_statement",
            "old_corridor_explainer",
            "generic_infrastructure_construction",
            "port_expansion_belongs_to_competitors",
            "carrier_service_belongs_to_shipping",
            "national_customs_rule_belongs_to_government",
            "unconfigured_corridor",
            "same_project_second_outlet",
            "publication_vs_event_date",
            "port_inland_rail_service_m53_case",
        ):
            assert required in categories, required


class TestVerificationFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        return load_verification_cases(repo_root / VERIFICATION_FIXTURE)

    def test_sixteen_to_twenty_cases(self, cases: tuple[Any, ...]) -> None:
        assert 16 <= len(cases) <= 20

    def test_every_decision_is_exercised(self, cases: tuple[Any, ...]) -> None:
        decisions = {c.expected_decision.value for c in cases}

        assert decisions == {"NEW", "UPDATE", "DUPLICATE", "STALE", "MONITOR", "REJECT"}

    def test_every_expected_match_is_shortlisted_under_the_corridor_key(
        self, cases: tuple[Any, ...], config_dir: Path, corridors: CorridorsConfig
    ) -> None:
        entity_key = competitor_entity_key(load_competitors_config(config_dir))
        for case in cases:
            packet = case.packet(entity_key=entity_key, corridor_key=corridor_key(corridors))
            if case.expected_matched_story_id is not None:
                assert case.expected_matched_story_id in packet.shortlist_ids, case.case_id

    def test_alias_pairs_only_share_a_corridor_under_the_corridor_key(
        self, cases: tuple[Any, ...], corridors: CorridorsConfig
    ) -> None:
        # The candidate names the corridor differently from the story it matches.
        for case_id in (
            "tcv-02-update-construction-milestone-alias",
            "tcv-03-update-first-commercial-movement",
            "tcv-10-same-corridor-new-milestone-alias",
            "tcv-13-capacity-expansion-alias",
            "tcv-15-update-commercial-service-launch",
        ):
            case = next(c for c in cases if c.case_id == case_id)

            def reasons(key: Any, case: VerificationCase = case) -> tuple[MatchReason, ...]:
                match = next(
                    m
                    for m in case.packet(corridor_key=key, limit=10).shortlist
                    if m.story.event_id == case.expected_matched_story_id
                )
                return match.reasons

            assert MatchReason.SHARED_CORRIDOR not in reasons(str.casefold), case_id
            assert MatchReason.SHARED_CORRIDOR in reasons(corridor_key(corridors)), case_id

    def test_the_false_match_traps_put_a_related_story_in_front(
        self, cases: tuple[Any, ...], corridors: CorridorsConfig
    ) -> None:
        traps = {
            "tcv-05-stale-explainer",
            "tcv-06-monitor-pre-operational-same-corridor",
            "tcv-09-same-countries-unrelated-corridor",
            "tcv-11-same-operator-different-route",
            "tcv-14-mixed-corridor-and-port-article",
            "tcv-16-same-ports-different-service",
            "tcv-17-monitor-unconfirmed-spur",
        }
        for case in cases:
            if case.case_id in traps:
                assert case.expected_matched_story_id is None, case.case_id
                assert case.packet(corridor_key=corridor_key(corridors)).shortlist, case.case_id

    def test_it_covers_the_milestone_categories(self, cases: tuple[Any, ...]) -> None:
        categories = {c.category for c in cases}

        for required in (
            "new_corridor_project",
            "update_construction_milestone",
            "update_commercial_service_launch",
            "update_first_commercial_movement",
            "duplicate_secondary_coverage",
            "stale_explainer",
            "monitor_pre_operational_same_corridor_different_project",
            "reject_political_statement",
            "reject_vague_mou",
            "same_countries_unrelated_corridor",
            "same_corridor_new_milestone",
            "same_operator_different_route_reportable_not_trackable",
            "corridor_disruption",
            "trackable_programme_not_reportable",
            "corridor_capacity_expansion",
            "mixed_corridor_and_port_project",
            "same_ports_different_service",
        ):
            assert required in categories, required
        assert any(c.expected_report_eligible and not c.expected_should_track for c in cases)
        assert any(not c.expected_report_eligible and c.expected_should_track for c in cases)
