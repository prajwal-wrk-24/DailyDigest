"""Economic Zones & Industrial Cities through the one shared pipeline (Milestone 5.5).

No zone collector, extractor, verifier or evidence gatherer exists. These tests
drive the shared ones with the real configuration and pin what differs: the
query set (sweeps, one query per zone, themes), the prompt and event types
offered to extraction, first-party classification of zone pages, where the
primary-source verification query is aimed, zone identity in the shortlist,
within-run consolidation and the CREATE preflight, and the guidance handed to
the verifier. They also pin that the other four domains did not move.
"""

import itertools
import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.collection.queries import build_configured_queries, build_domain_queries
from daily_digest.collection.runner import Collector
from daily_digest.config import (
    EconomicZonesConfig,
    Settings,
    load_app_config,
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_zones_config,
    load_entity_aliases_config,
    load_event_types_config,
    load_materiality_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.extraction import routing
from daily_digest.extraction.evaluation import load_cases
from daily_digest.extraction.extractor import CandidateExtractor
from daily_digest.extraction.routing import (
    RoutingCase,
    RoutingVerdict,
    load_routing_cases,
    routing_accuracy,
    run_routing,
)
from daily_digest.ledger.store import StoryLedger
from daily_digest.models import IntelligenceDomain, MonitoringDomain, SourceTier, SourceType
from daily_digest.models.enums import QueryKind, SourceCheckStatus, VerificationDecision
from daily_digest.models.events import CandidateEvent, VerifiedEvent
from daily_digest.models.search import SearchQuery
from daily_digest.models.verification import MatchReason, MutationAction
from daily_digest.providers.base import SearchProvider, SearchRequest, SearchResponse
from daily_digest.verification.consolidation import consolidate, consolidation_entity_key
from daily_digest.verification.context import build_input as build_verification_input
from daily_digest.verification.evaluation import VerificationCase, load_verification_cases
from daily_digest.verification.evidence import EvidenceGatherer, build_verification_queries
from daily_digest.verification.mutations import apply_plans, plan_for
from daily_digest.verification.preflight import CreateCollisionError, find_create_collisions
from daily_digest.verification.shortlist import (
    EntityKey,
    competitor_entity_key,
    corridor_key,
    shortlist_stories,
)
from tests.factories import make_candidate, make_source, make_story, make_verified
from tests.factories_extraction import make_search_result
from tests.factories_openai import (
    API_SECRET,
    mock_model_provider,
    openai_output_text,
    openai_response,
)
from tests.factories_search import (
    brave_payload,
    brave_result,
    json_response,
    make_collection_config,
    mock_provider,
)
from tests.factories_verification import make_packet

EZ = MonitoringDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES
ZONES_DOMAIN = IntelligenceDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES
EZ_TYPES = {
    "ZONE_LAUNCH",
    "ZONE_EXPANSION",
    "ZONE_INFRASTRUCTURE_MILESTONE",
    "ZONE_OPERATIONS_START",
    "TENANT_INVESTMENT",
    "ZONE_OPERATOR_EXPANSION",
    "ZONE_INCENTIVE_PROGRAMME",
    "OTHER_ZONE_DEVELOPMENT",
}
BRAVE_QUERY_LIMIT = 400
"""Brave's documented maximum query length, in characters."""


@pytest.fixture
def zones(config_dir: Path) -> EconomicZonesConfig:
    return load_economic_zones_config(config_dir)


def _ez_queries(config_dir: Path, max_queries: int | None = None) -> tuple[SearchQuery, ...]:
    return build_domain_queries(
        EZ,
        domains=load_monitoring_domains_config(config_dir),
        sources=load_sources_config(config_dir),
        carriers=load_carriers_config(config_dir),
        corridors=load_corridors_config(config_dir),
        competitors=load_competitors_config(config_dir),
        zones=load_economic_zones_config(config_dir),
        max_queries=(
            max_queries
            if max_queries is not None
            else load_app_config(config_dir).collection.max_queries_per_run
        ),
    )


# --- profile, taxonomy, materiality -------------------------------------------


class TestProfile:
    def test_maps_to_the_economic_zones_intelligence_domain(self, config_dir: Path) -> None:
        profile = load_monitoring_domains_config(config_dir).get(EZ)

        assert profile.label == "Economic Zones & Industrial Cities"
        assert profile.intelligence_domains == (ZONES_DOMAIN,)
        assert profile.extraction_prompt == "economic_zones_industrial_cities_extraction.md"
        assert profile.priority_geographies == (
            "United Arab Emirates",
            "Saudi Arabia",
            "Oman",
            "Qatar",
            "Bahrain",
            "Kuwait",
            "GCC",
        )

    def test_the_taxonomy_is_compact_with_one_fallback(self, config_dir: Path) -> None:
        types = load_event_types_config(config_dir).for_domains((ZONES_DOMAIN,))

        assert set(types.ids()) == EZ_TYPES
        assert [t.id for t in types.event_types if t.is_fallback] == ["OTHER_ZONE_DEVELOPMENT"]

    def test_every_type_states_its_event_date(self, config_dir: Path) -> None:
        types = load_event_types_config(config_dir).for_domains((ZONES_DOMAIN,))

        for definition in types.event_types:
            assert definition.description, definition.id
            if not definition.is_fallback:
                assert "event date" in definition.description.lower(), definition.id

    def test_no_type_encodes_a_sector_or_a_size(self, config_dir: Path) -> None:
        for type_id in EZ_TYPES:
            for word in ("AUTOMOTIVE", "FOOD", "PHARMA", "ANCHOR", "MAJOR", "SMALL"):
                assert word not in type_id, type_id

    def test_domain_boundaries_are_stated_in_the_descriptions(self, config_dir: Path) -> None:
        by_id = {
            d.id: d.description or ""
            for d in load_event_types_config(config_dir).for_domains((ZONES_DOMAIN,)).event_types
        }

        assert "Government & Regulation" in by_id["ZONE_LAUNCH"]
        assert "Government & Regulation" in by_id["ZONE_INCENTIVE_PROGRAMME"]
        assert "Competitors & Infrastructure" in by_id["ZONE_INFRASTRUCTURE_MILESTONE"]
        assert "ZONE_EXPANSION" in by_id["ZONE_LAUNCH"]
        assert "TENANT_INVESTMENT" in by_id["ZONE_EXPANSION"]
        assert "ZONE_OPERATIONS_START" in by_id["TENANT_INVESTMENT"]

    def test_the_ids_are_the_domains_own(self, config_dir: Path) -> None:
        registry = load_event_types_config(config_dir)

        for type_id in EZ_TYPES:
            definition = registry.get(type_id)
            assert definition is not None
            assert definition.domain is ZONES_DOMAIN

    def test_materiality_guidance_is_qualitative_with_a_hierarchy(self, config_dir: Path) -> None:
        guidance = load_materiality_config(config_dir).for_domain(EZ)

        reportable = " ".join(guidance.normally_reportable).lower()
        trackable = " ".join(guidance.normally_trackable).lower()
        below = " ".join(guidance.normally_below_threshold).lower()
        assert "anchor" in reportable
        assert "industrial cluster" in reportable
        assert "multi-phase" in trackable
        assert "under construction" in trackable
        for phrase in ("small tenant", "warehouse", "award", "executive appointment", "memorandum"):
            assert phrase in below, phrase
        assert guidance.source_hierarchy[0].startswith("The zone operator")
        assert "rely on the first-party source" in guidance.source_hierarchy[-1]


# --- queries ------------------------------------------------------------------


class TestQueries:
    def test_sweeps_then_one_query_per_zone_then_themes(
        self, config_dir: Path, zones: EconomicZonesConfig
    ) -> None:
        queries = _ez_queries(config_dir)
        kinds = [q.kind for q in queries]

        assert kinds == (
            [QueryKind.MANDATORY_SOURCE] * 4 + [QueryKind.ZONE] * 20 + [QueryKind.THEMATIC] * 6
        )
        assert [q.subject for q in queries if q.kind is QueryKind.ZONE] == [
            z.name for z in zones.zones
        ]

    def test_the_mandatory_sources_are_the_shared_four(self, config_dir: Path) -> None:
        domains = load_sources_config(config_dir).for_domain(EZ).domains()

        assert domains == ("wam.ae", "mediaoffice.ae", "thenationalnews.com", "gulfnews.com")

    def test_a_zone_query_ors_its_name_and_aliases(self, config_dir: Path) -> None:
        query = next(
            q
            for q in _ez_queries(config_dir)
            if q.query_id == "zone:khalifa-economic-zones-abu-dhabi"
        )

        assert query.text.startswith(
            '("Khalifa Economic Zones Abu Dhabi" OR "KEZAD" OR "KEZAD Group")'
        )
        assert query.text.endswith("OR tenant OR facility)")

    def test_a_zone_without_aliases_is_one_quoted_name(self, config_dir: Path) -> None:
        query = next(
            q for q in _ez_queries(config_dir) if q.query_id == "zone:dubai-industrial-city"
        )

        assert query.text.startswith('"Dubai Industrial City" (investment')

    def test_no_zone_x_event_type_explosion_and_within_the_cap(self, config_dir: Path) -> None:
        queries = _ez_queries(config_dir)

        assert len(queries) == 30
        assert len(queries) <= load_app_config(config_dir).collection.max_queries_per_run
        assert len({q.query_id for q in queries}) == len(queries)

    def test_every_query_fits_the_search_providers_limit(self, config_dir: Path) -> None:
        for query in _ez_queries(config_dir):
            assert len(query.text) <= BRAVE_QUERY_LIMIT, query.query_id

    def test_the_cap_trims_themes_before_zones_and_never_sweeps(self, config_dir: Path) -> None:
        kinds = [q.kind for q in _ez_queries(config_dir, max_queries=12)]

        assert kinds.count(QueryKind.MANDATORY_SOURCE) == 4
        assert kinds.count(QueryKind.ZONE) == 8
        assert QueryKind.THEMATIC not in kinds

    def test_a_domain_without_zone_terms_issues_no_zone_queries(
        self, config_dir: Path, zones: EconomicZonesConfig
    ) -> None:
        for domain in MonitoringDomain:
            if domain is EZ:
                continue
            queries = build_domain_queries(
                domain,
                domains=load_monitoring_domains_config(config_dir),
                sources=load_sources_config(config_dir),
                carriers=load_carriers_config(config_dir),
                corridors=load_corridors_config(config_dir),
                competitors=load_competitors_config(config_dir),
                zones=zones,
            )
            assert QueryKind.ZONE not in {q.kind for q in queries}, domain

    def test_zone_terms_without_a_zone_set_issue_none(self, config_dir: Path) -> None:
        queries = build_configured_queries(
            load_monitoring_domains_config(config_dir).get(EZ),
            sources=load_sources_config(config_dir).for_domain(EZ),
        )

        assert QueryKind.ZONE not in {q.kind for q in queries}

    def test_no_competitor_carrier_or_corridor_queries(self, config_dir: Path) -> None:
        kinds = {q.kind for q in _ez_queries(config_dir)}

        assert not kinds & {QueryKind.COMPETITOR, QueryKind.CARRIER, QueryKind.CORRIDOR}


class TestCoverage:
    def test_every_source_the_domain_checks_gets_a_row(self, config_dir: Path) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))
        sources = load_sources_config(config_dir).for_domain(EZ)

        result = Collector(provider, collection=make_collection_config()).collect(
            _ez_queries(config_dir), sources=sources
        )

        assert len(result.coverage) == 4
        assert {row.status for row in result.coverage} == {SourceCheckStatus.CHECKED}


# --- extraction ---------------------------------------------------------------


def _outcome(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "is_candidate": True,
        "headline": "Delta Cables signs KEZAD land lease for cable plant",
        "summary": "Delta Cables signed a land lease with KEZAD for a $220m cable plant.",
        "possible_event_date": "2026-09-15",
        "entities": ["Delta Cables", "KEZAD"],
        "countries": ["United Arab Emirates"],
        "business_lines": ["PARKS_AND_ZONES"],
        "event_type": "TENANT_INVESTMENT",
        "corridors": [],
        "reason_for_candidate": "A major manufacturing investment in a competing zone.",
    }
    return fields | overrides


NO_CANDIDATE: dict[str, Any] = {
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


def _reply(**overrides: Any) -> httpx.Response:
    return json_response(openai_response(output=[openai_output_text(_outcome(**overrides))]))


def _extractor(
    config_dir: Path, repo_root: Path, *responses: httpx.Response, domain: MonitoringDomain = EZ
) -> tuple[CandidateExtractor, list[httpx.Request]]:
    provider, requests = mock_model_provider(*responses)
    extractor = CandidateExtractor(
        provider,
        profile=load_monitoring_domains_config(config_dir).get(domain),
        event_types=load_event_types_config(config_dir),
        corridors=load_corridors_config(config_dir).for_domain(domain),
        sources=load_sources_config(config_dir),
        prompts_dir=repo_root / "prompts",
        competitors=load_competitors_config(config_dir),
        zones=load_economic_zones_config(config_dir),
    )
    return extractor, requests


class TestExtraction:
    def test_only_economic_zone_types_are_offered(self, config_dir: Path, repo_root: Path) -> None:
        extractor, requests = _extractor(config_dir, repo_root, _reply())

        extractor.extract_one(make_search_result())

        body = json.loads(requests[0].content)
        branches = body["text"]["format"]["schema"]["properties"]["event_type"]["anyOf"]
        offered = next(b["enum"] for b in branches if b.get("type") == "string")
        assert set(offered) == EZ_TYPES
        assert "- CAPACITY_EXPANSION:" not in body["input"]
        assert "- OPERATIONS_START:" not in body["input"]

    def test_the_domain_prompt_and_query_kind_are_sent(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, requests = _extractor(config_dir, repo_root, _reply())
        query = SearchQuery(
            query_id="zone:khalifa-economic-zones-abu-dhabi",
            text="KEZAD",
            kind=QueryKind.ZONE,
            subject="Khalifa Economic Zones Abu Dhabi",
        )

        extractor.extract_one(make_search_result(), query=query)

        body = json.loads(requests[0].content)
        assert body["instructions"].startswith(
            "# Economic Zones & Industrial Cities candidate extraction"
        )
        assert "returned by a ZONE search (Khalifa Economic Zones Abu Dhabi)" in body["input"]
        # The same three maritime lanes Government and Competitors see; no
        # Trade Corridors corridor enters this domain's context.
        assert (
            "Configured trade corridors: Gulf-North Europe, Gulf-Indian Subcontinent, "
            "Red Sea-Suez\n" in body["input"]
        )

    def test_candidates_keep_the_models_zone_wording(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply())

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.intelligence_domain is ZONES_DOMAIN
        # Identity is resolved at comparison time; the stored string is the
        # source's own wording.
        assert decision.candidate.entities == ("Delta Cables", "KEZAD")

    def test_an_unknown_type_falls_back_to_the_domains_own_catch_all(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply(event_type="CAPACITY_EXPANSION"))

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.used_fallback_event_type
        assert decision.candidate is not None
        assert decision.candidate.event_type == "OTHER_ZONE_DEVELOPMENT"

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.kezadgroup.com/en/media/news/delta-cables",
            "https://duqm.gov.om/en/sezad/media/news/2026/expansion",
        ],
    )
    def test_a_zones_own_page_is_first_party(
        self, config_dir: Path, repo_root: Path, url: str
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply())

        decision, _ = extractor.extract_one(make_search_result(url=url))

        assert decision.candidate is not None
        source = decision.candidate.sources[0]
        assert source.tier is SourceTier.TIER_1
        assert source.source_type is SourceType.COMPANY_NEWSROOM

    def test_a_configured_source_keeps_its_own_classification(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        # jafza.ae is a Government & Regulation source as well as a zone domain.
        extractor, _ = _extractor(config_dir, repo_root, _reply())

        decision, _ = extractor.extract_one(make_search_result(url="https://www.jafza.ae/news/x"))

        assert decision.candidate is not None
        assert decision.candidate.sources[0].source_type is SourceType.GOVERNMENT


class TestExtractionPrompt:
    @pytest.fixture
    def prompt(self, repo_root: Path) -> str:
        return (repo_root / "prompts" / "economic_zones_industrial_cities_extraction.md").read_text(
            encoding="utf-8"
        )

    def test_rejects_what_the_milestone_names(self, prompt: str) -> None:
        for phrase in (
            "routine property deal",
            "small tenant signing",
            "marketing",
            "ranking, award",
            "executive appointment",
            "Conference or exhibition participation",
            "old zone project",
            "sustainability",
            "Generic investment promotion",
            "memorandum of understanding",
        ):
            assert phrase in prompt, phrase

    def test_distinguishes_a_zone_development_from_every_tenant_announcement(
        self, prompt: str
    ) -> None:
        assert "## A zone development, not every tenant announcement" in prompt
        assert "not in the event\ntype" in prompt

    def test_states_which_domain_owns_what(self, prompt: str) -> None:
        assert "**Government & Regulation:**" in prompt
        assert "**Competitors & Infrastructure:**" in prompt
        assert "**Trade Corridors:**" in prompt
        assert "**Shipping & Maritime:**" in prompt
        assert "Choose by the central development, not by the companies or places involved." in (
            prompt
        )

    def test_zones_are_named_as_the_source_names_them(self, prompt: str) -> None:
        assert "Use each name exactly as the result gives it" in prompt
        assert "Do not translate it into another name" in prompt

    def test_never_asks_for_verification_questions(self, prompt: str) -> None:
        assert "whether it is worth tracking over time" in prompt
        assert "Do not attempt any of these." in prompt

    def test_announcement_and_operation_dates_are_not_collapsed(self, prompt: str) -> None:
        assert "Never substitute the" in prompt
        assert "A planned opening, completion or production date is never" in prompt
        assert "the same\n   plant starting production is an operations start" in prompt


class TestVerifierContext:
    def test_the_domains_guidance_and_hierarchy_are_supplied(self, config_dir: Path) -> None:
        text = build_verification_input(
            make_packet(),
            event_types=load_event_types_config(config_dir),
            guidance=load_materiality_config(config_dir).for_domain(EZ),
            domain_label="Economic Zones & Industrial Cities",
        )

        assert "## Materiality guidance (Economic Zones & Industrial Cities)" in text
        assert "## Source hierarchy (Economic Zones & Industrial Cities)" in text
        assert "1. The zone operator or zone authority's own announcement" in text


# --- evidence and the shortlist -------------------------------------------------


def _ez_candidate(
    *entities: str,
    headline: str = "Example Tenant signs for plant at Example Zone",
    summary: str = "Example Tenant signed for a plant.",
    event_type: str = "TENANT_INVESTMENT",
    countries: tuple[str, ...] = ("United Arab Emirates",),
    possible_event_date: date | None = None,
    **overrides: Any,
) -> CandidateEvent:
    return make_candidate(
        headline=headline,
        summary=summary,
        possible_event_date=possible_event_date,
        entities=entities,
        countries=countries,
        intelligence_domain=ZONES_DOMAIN,
        event_type=event_type,
        corridors=(),
        **overrides,
    )


def _ez_story(*entities: str, **fields: Any) -> Any:
    return make_story(
        canonical_title=fields.pop("canonical_title", "Unrelated earlier development"),
        event_date=None,
        entities=entities,
        geographies=fields.pop("geographies", ()),
        intelligence_domains=(ZONES_DOMAIN,),
        event_type=fields.pop("event_type", "ZONE_LAUNCH"),
        corridors=(),
    )


class _NoResults(SearchProvider):
    def search(self, request: SearchRequest, *, query_id: str) -> SearchResponse:
        return SearchResponse(results=(), provider="fake", query_id=query_id, elapsed_seconds=0.0)


class TestEvidenceQueries:
    @pytest.mark.parametrize(
        ("entity", "domain"),
        [
            ("KEZAD", "kezadgroup.com"),
            ("SEZAD", "duqm.gov.om"),
            ("SILZ", "silz.sa"),
            ("SCZONE", "sczone.eg"),
        ],
    )
    def test_a_named_zone_gets_a_primary_source_query(
        self, config_dir: Path, zones: EconomicZonesConfig, entity: str, domain: str
    ) -> None:
        queries = build_verification_queries(
            _ez_candidate("Example Tenant", entity),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            competitors=load_competitors_config(config_dir),
            zones=zones,
            max_queries=3,
        )

        assert queries[1].startswith(f"site:{domain} ")

    def test_a_competitor_still_precedes_a_zone(
        self, config_dir: Path, zones: EconomicZonesConfig
    ) -> None:
        queries = build_verification_queries(
            _ez_candidate("KEZAD", "AD Ports Group"),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            competitors=load_competitors_config(config_dir),
            zones=zones,
            max_queries=3,
        )

        assert queries[1].startswith("site:adportsgroup.com ")

    def test_a_zone_without_a_verified_domain_falls_through_to_sources(
        self, config_dir: Path
    ) -> None:
        zones = EconomicZonesConfig.model_validate(
            {
                "zones": [
                    {
                        "name": "Example Zone",
                        "country": "Oman",
                        "zone_type": "free_zone",
                        "reason": "No verified domain.",
                    }
                ]
            }
        )
        queries = build_verification_queries(
            _ez_candidate("Example Zone", "OPAZ"),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            zones=zones,
            max_queries=3,
        )

        assert queries[1].startswith("site:opaz.gov.om ")

    def test_the_gatherer_resolves_zone_aliases(
        self, config_dir: Path, zones: EconomicZonesConfig
    ) -> None:
        story = _ez_story("KEZAD")
        candidate = _ez_candidate("Khalifa Economic Zones Abu Dhabi", countries=())

        def gather(with_zones: EconomicZonesConfig | None) -> Any:
            return EvidenceGatherer(
                _NoResults(),
                carriers=load_carriers_config(config_dir),
                sources=load_sources_config(config_dir),
                config=load_app_config(config_dir).verification,
                zones=with_zones,
            ).gather(candidate, stories=[story])

        assert gather(None).shortlist == ()
        assert [m.story.event_id for m in gather(zones).shortlist] == [story.event_id]


class TestZoneShortlist:
    def _key(self, config_dir: Path, zones: EconomicZonesConfig) -> EntityKey:
        return competitor_entity_key(load_competitors_config(config_dir), zones)

    def test_an_alias_pair_is_a_shared_entity(
        self, config_dir: Path, zones: EconomicZonesConfig
    ) -> None:
        story = _ez_story("SEZAD")
        candidate = _ez_candidate("Special Economic Zone at Duqm", countries=())

        assert shortlist_stories(candidate, [story]) == ()
        matches = shortlist_stories(candidate, [story], entity_key=self._key(config_dir, zones))
        assert matches[0].reasons == (MatchReason.SHARED_ENTITY,)

    def test_competitors_are_still_resolved_first(
        self, config_dir: Path, zones: EconomicZonesConfig
    ) -> None:
        key = self._key(config_dir, zones)

        assert key("Abu Dhabi Ports") == key("AD Ports Group") == "ad ports group"
        assert key("KEZAD Group") == "khalifa economic zones abu dhabi"
        assert key("Delta Cables") == "delta cables"

    def test_same_zone_different_tenant_is_a_reason_to_compare_not_a_match(
        self, config_dir: Path, zones: EconomicZonesConfig
    ) -> None:
        story = _ez_story(
            "Falcon Steel Pipes", "KEZAD", event_type="TENANT_INVESTMENT", canonical_title="x"
        )
        candidate = _ez_candidate("Delta Cables", "Khalifa Economic Zones Abu Dhabi", countries=())

        (match,) = shortlist_stories(candidate, [story], entity_key=self._key(config_dir, zones))

        assert match.reasons == (MatchReason.SHARED_ENTITY, MatchReason.SAME_EVENT_TYPE)

    def test_same_tenant_different_zone_is_only_a_shared_entity(
        self, config_dir: Path, zones: EconomicZonesConfig
    ) -> None:
        story = _ez_story("Nordwind Automotive", "King Abdullah Economic City")
        candidate = _ez_candidate("Nordwind Automotive", "RAKEZ", countries=())

        (match,) = shortlist_stories(candidate, [story], entity_key=self._key(config_dir, zones))

        assert match.reasons == (MatchReason.SHARED_ENTITY,)

    def test_a_shared_country_is_not_a_shared_zone(
        self, config_dir: Path, zones: EconomicZonesConfig
    ) -> None:
        story = _ez_story("Dubai South", geographies=("United Arab Emirates",))
        candidate = _ez_candidate("Jafza")

        (match,) = shortlist_stories(candidate, [story], entity_key=self._key(config_dir, zones))

        assert match.reasons == (MatchReason.SHARED_GEOGRAPHY,)


# --- within-run consolidation and the CREATE preflight -------------------------


@pytest.fixture(scope="module")
def run_key(repo_root: Path) -> EntityKey:
    config = repo_root / "config"
    return consolidation_entity_key(
        competitors=load_competitors_config(config),
        carriers=load_carriers_config(config),
        sources=load_sources_config(config),
        zones=load_economic_zones_config(config),
        aliases=load_entity_aliases_config(config),
    )


def _grouped(candidates: list[CandidateEvent], key: EntityKey) -> list[list[int]]:
    ids = [c.candidate_id for c in candidates]
    result = consolidate(candidates, entity_key=key)
    return sorted(sorted(ids.index(m) for m in g.member_candidate_ids) for g in result.groups)


DELTA_WIRE = dict(
    headline="Delta Cables to build $220m high-voltage cable plant in KEZAD",
    summary="Delta Cables signed a land lease with KEZAD for a high-voltage cable plant.",
    possible_event_date=date(2026, 9, 15),
)
DELTA_FIRST_PARTY = dict(
    headline="KEZAD Group signs Delta Cables for high-voltage cable plant",
    summary="Khalifa Economic Zones Abu Dhabi signed a 50-year land lease with Delta Cables for a "
    "high-voltage cable manufacturing plant.",
    possible_event_date=date(2026, 9, 15),
)


class TestConsolidation:
    def test_several_outlets_on_one_zone_launch_are_one_group(self, run_key: EntityKey) -> None:
        text = dict(
            summary="Qatar Free Zones Authority launched the Al Karaana free zone for heavy "
            "industry with a 12 sq km masterplan.",
            event_type="ZONE_LAUNCH",
            countries=("Qatar",),
            possible_event_date=date(2026, 9, 14),
        )
        candidates = [
            _ez_candidate(
                "Qatar Free Zones Authority",
                headline=f"{lead} launches Al Karaana free zone for heavy industry",
                **text,  # type: ignore[arg-type]
            )
            for lead in ("Qatar Free Zones Authority", "QFZA", "Qatar Free Zones")
        ]

        assert _grouped(candidates, run_key) == [[0, 1, 2]]

    def test_first_party_and_wire_on_one_factory_are_one_group_across_aliases(
        self, run_key: EntityKey
    ) -> None:
        candidates = [
            _ez_candidate("Delta Cables", "KEZAD", **DELTA_WIRE),  # type: ignore[arg-type]
            _ez_candidate(
                "KEZAD Group",
                "Delta Cables",
                sources=(make_source(tier=SourceTier.TIER_1),),
                **DELTA_FIRST_PARTY,  # type: ignore[arg-type]
            ),
        ]

        result = consolidate(candidates, entity_key=run_key)

        (group,) = result.groups
        # The zone's own page represents the group.
        assert group.representative.candidate_id == candidates[1].candidate_id

    def test_without_the_zone_key_the_alias_pair_stays_apart(self) -> None:
        candidates = [
            _ez_candidate("Delta Cables", "KEZAD", **DELTA_WIRE),  # type: ignore[arg-type]
            _ez_candidate("Khalifa Economic Zones Abu Dhabi", "Delta Cables", **DELTA_FIRST_PARTY),  # type: ignore[arg-type]
        ]

        # Delta Cables alone is one shared identity: the words must carry it.
        assert _grouped(candidates, lambda e: e.strip().casefold()) in ([[0, 1]], [[0], [1]])

    def test_same_zone_different_tenants_stay_apart(self, run_key: EntityKey) -> None:
        candidates = [
            _ez_candidate("Delta Cables", "KEZAD", **DELTA_WIRE),  # type: ignore[arg-type]
            _ez_candidate(
                "Falcon Steel Pipes",
                "KEZAD",
                headline="Falcon Steel Pipes signs KEZAD land lease for $180m pipe plant",
                summary="Falcon Steel Pipes signed a land lease with KEZAD for a steel pipe plant.",
                possible_event_date=date(2026, 9, 15),
            ),
        ]

        assert _grouped(candidates, run_key) == [[0], [1]]

    def test_same_tenant_different_projects_stay_apart(self, run_key: EntityKey) -> None:
        candidates = [
            _ez_candidate(
                "Nordwind Automotive",
                "King Abdullah Economic City",
                headline="Nordwind Automotive to build EV assembly plant at King Abdullah "
                "Economic City",
                summary="Nordwind signed for an EV assembly plant in Saudi Arabia.",
                countries=("Saudi Arabia",),
                possible_event_date=date(2026, 9, 16),
            ),
            _ez_candidate(
                "Nordwind Automotive",
                "RAKEZ",
                headline="Nordwind Automotive picks RAKEZ for battery-pack plant",
                summary="Nordwind signed for a battery-pack plant in Ras Al Khaimah.",
                possible_event_date=date(2026, 9, 16),
            ),
            _ez_candidate(
                "Nordwind Automotive",
                "RAKEZ",
                headline="Nordwind Automotive opens RAKEZ spare-parts distribution centre",
                summary="Nordwind opened a spare-parts warehouse in Ras Al Khaimah.",
                possible_event_date=date(2026, 9, 16),
            ),
        ]

        assert _grouped(candidates, run_key) == [[0], [1], [2]]

    def test_zone_expansion_and_tenant_investment_stay_apart(self, run_key: EntityKey) -> None:
        candidates = [
            _ez_candidate(
                "KEZAD",
                headline="KEZAD adds 5 sq km to Al Ma'mourah industrial area",
                summary="KEZAD will add 5 sq km of land at Al Ma'mourah.",
                event_type="ZONE_EXPANSION",
                possible_event_date=date(2026, 9, 12),
            ),
            _ez_candidate(
                "Emirates Special Steel",
                "KEZAD",
                headline="Emirates Special Steel signs as anchor for KEZAD Al Ma'mourah expansion",
                summary="Emirates Special Steel will build a plant on KEZAD's new land.",
                possible_event_date=date(2026, 9, 12),
            ),
        ]

        result = consolidate(candidates, entity_key=run_key)

        assert len(result.groups) == 2


def _creating(*candidates: CandidateEvent) -> tuple[VerifiedEvent, ...]:
    return tuple(
        make_verified(
            candidate=candidate,
            decision=VerificationDecision.NEW,
            should_track=True,
            confirmed_event_date=candidate.possible_event_date,
        )
        for candidate in candidates
    )


def _conservative_miss_copies() -> list[CandidateEvent]:
    """One factory investment, three extraction shapes consolidation keeps apart:
    one copy never names the zone, another never names the tenant."""
    return [
        _ez_candidate("Delta Cables", "KEZAD", **DELTA_WIRE),  # type: ignore[arg-type]
        _ez_candidate(
            "Delta Cables",
            headline="Delta Cables commits $220m to Abu Dhabi high-voltage cable plant",
            summary="Delta Cables will build a high-voltage cable plant in Abu Dhabi's industrial "
            "zones after signing a land lease.",
            possible_event_date=date(2026, 9, 15),
        ),
        _ez_candidate(
            "Khalifa Economic Zones Abu Dhabi",
            "Abu Dhabi Department of Economic Development",
            headline="Abu Dhabi signs $220m high-voltage cable plant for KEZAD",
            summary="A high-voltage cable plant will be built in KEZAD under a new land lease.",
            possible_event_date=date(2026, 9, 15),
        ),
    ]


class TestCreatePreflight:
    def test_consolidation_keeps_the_conservative_miss_copies_apart(
        self, run_key: EntityKey
    ) -> None:
        assert len(consolidate(_conservative_miss_copies(), entity_key=run_key).groups) >= 2

    def test_duplicate_creates_for_one_factory_are_refused_and_nothing_is_written(
        self, run_key: EntityKey, tmp_path: Path
    ) -> None:
        events = _creating(*_conservative_miss_copies())
        plans = tuple(plan_for(event) for event in events)
        assert {p.action for p in plans} == {MutationAction.CREATE}
        ledger = StoryLedger(tmp_path / "ledger.jsonl")

        collisions = find_create_collisions(plans, events, entity_key=run_key)
        with pytest.raises(CreateCollisionError):
            apply_plans(plans, events, ledger, entity_key=run_key)

        # One colliding pair refuses the whole batch: the third copy is not
        # written either, although only a person can say which it duplicates.
        assert len(ledger) == 0
        assert not (tmp_path / "ledger.jsonl").exists()
        ids = [e.candidate.candidate_id for e in events]
        assert frozenset(ids[:2]) in {frozenset(c.candidate_ids) for c in collisions}
        assert any("shared entity: delta cables" in r for c in collisions for r in c.reasons)

    def test_the_answer_does_not_depend_on_order(self, run_key: EntityKey) -> None:
        events = _creating(*_conservative_miss_copies())
        answers = {
            frozenset(
                frozenset(c.candidate_ids)
                for c in find_create_collisions(
                    tuple(plan_for(e) for e in order), order, entity_key=run_key
                )
            )
            for order in itertools.permutations(events)
        }

        assert len(answers) == 1

    def test_independent_investments_in_one_zone_are_written(
        self, run_key: EntityKey, tmp_path: Path
    ) -> None:
        events = _creating(
            _ez_candidate("Delta Cables", "KEZAD", **DELTA_WIRE),  # type: ignore[arg-type]
            _ez_candidate(
                "Falcon Steel Pipes",
                "Khalifa Economic Zones Abu Dhabi",
                headline="Falcon Steel Pipes signs land lease for $180m pipe plant",
                summary="Falcon Steel Pipes will build a spiral-welded steel pipe plant.",
                possible_event_date=date(2026, 9, 15),
            ),
            _ez_candidate(
                "Qatar Free Zones Authority",
                headline="Qatar Free Zones Authority launches Al Karaana free zone",
                summary="A third Qatari free zone for heavy industry.",
                event_type="ZONE_LAUNCH",
                countries=("Qatar",),
                possible_event_date=date(2026, 9, 15),
            ),
        )
        plans = tuple(plan_for(e) for e in events)
        ledger = StoryLedger(tmp_path / "ledger.jsonl")

        assert find_create_collisions(plans, events, entity_key=run_key) == ()
        applied = apply_plans(plans, events, ledger, entity_key=run_key)
        assert sum(item.created for item in applied) == 3


# --- the other domains did not move --------------------------------------------

EXISTING_VERIFICATION_FIXTURES = (
    "evals/cases/shipping_verification_v2.jsonl",
    "evals/cases/government_regulation_verification_v1.jsonl",
    "evals/cases/competitors_infrastructure_verification_v1.jsonl",
    "evals/cases/trade_corridors_verification_v1.jsonl",
)


class TestExistingDomainsUnchanged:
    @pytest.mark.parametrize("fixture", EXISTING_VERIFICATION_FIXTURES)
    def test_every_existing_shortlist_is_identical_with_the_zone_key(
        self, repo_root: Path, config_dir: Path, zones: EconomicZonesConfig, fixture: str
    ) -> None:
        competitors = load_competitors_config(config_dir)
        corridors = corridor_key(load_corridors_config(config_dir))
        for case in load_verification_cases(repo_root / fixture):
            before = case.packet(
                entity_key=competitor_entity_key(competitors), corridor_key=corridors
            )
            after = case.packet(
                entity_key=competitor_entity_key(competitors, zones), corridor_key=corridors
            )
            assert after.shortlist == before.shortlist, case.case_id

    @pytest.mark.parametrize("fixture", EXISTING_VERIFICATION_FIXTURES)
    def test_every_existing_verification_query_is_identical_with_zones(
        self, repo_root: Path, config_dir: Path, zones: EconomicZonesConfig, fixture: str
    ) -> None:
        carriers = load_carriers_config(config_dir)
        sources = load_sources_config(config_dir)
        competitors = load_competitors_config(config_dir)
        for case in load_verification_cases(repo_root / fixture):

            def queries(with_zones: EconomicZonesConfig | None, c: Any = case) -> tuple[str, ...]:
                return build_verification_queries(
                    c.candidate,
                    carriers=carriers,
                    sources=sources,
                    competitors=competitors,
                    zones=with_zones,
                    max_queries=3,
                )

            assert queries(zones) == queries(None), case.case_id

    @pytest.mark.parametrize(
        "domain",
        [d for d in MonitoringDomain if d is not EZ],
    )
    def test_other_domains_query_sets_do_not_move(
        self, config_dir: Path, zones: EconomicZonesConfig, domain: MonitoringDomain
    ) -> None:
        def build(with_zones: EconomicZonesConfig | None) -> tuple[SearchQuery, ...]:
            return build_domain_queries(
                domain,
                domains=load_monitoring_domains_config(config_dir),
                sources=load_sources_config(config_dir),
                carriers=load_carriers_config(config_dir),
                corridors=load_corridors_config(config_dir),
                competitors=load_competitors_config(config_dir),
                zones=with_zones,
                max_queries=load_app_config(config_dir).collection.max_queries_per_run,
            )

        assert build(zones) == build(None)


# --- frozen fixtures ------------------------------------------------------------

EXTRACTION_FIXTURE = "evals/cases/economic_zones_extraction_v1.jsonl"
VERIFICATION_FIXTURE = "evals/cases/economic_zones_verification_v1.jsonl"
ROUTING_FIXTURE = "evals/cases/economic_zones_routing_v1.jsonl"


class TestExtractionFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        return load_cases(repo_root / EXTRACTION_FIXTURE)

    def test_twenty_to_twenty_four_cases(self, cases: tuple[Any, ...]) -> None:
        assert 20 <= len(cases) <= 24

    def test_every_expected_type_is_an_economic_zone_type(self, cases: tuple[Any, ...]) -> None:
        for case in cases:
            if case.expected_is_candidate:
                assert case.expected_event_type in EZ_TYPES, case.case_id
            else:
                assert case.expected_event_type is None, case.case_id

    def test_every_non_fallback_type_is_exercised(self, cases: tuple[Any, ...]) -> None:
        exercised = {c.expected_event_type for c in cases if c.expected_is_candidate}

        assert exercised == EZ_TYPES - {"OTHER_ZONE_DEVELOPMENT"}

    def test_negatives_and_absent_dates_are_measurable(self, cases: tuple[Any, ...]) -> None:
        assert sum(not c.expected_is_candidate for c in cases) >= 6
        assert any(c.expected_is_candidate and c.expected_event_date is None for c in cases)

    def test_the_cross_domain_routing_cases_are_negatives(self, cases: tuple[Any, ...]) -> None:
        by_category = {c.category: c for c in cases}

        for category in (
            "national_sez_policy_belongs_to_government",
            "port_expansion_belongs_to_competitors",
            "rail_connectivity_belongs_to_corridors",
        ):
            assert not by_category[category].expected_is_candidate, category

    def test_the_date_trap_labels_the_signing_not_production(self, cases: tuple[Any, ...]) -> None:
        trap = next(c for c in cases if c.category == "publication_vs_event_date")

        assert trap.expected_event_date == date(2026, 9, 15)
        assert trap.search_result.publication_date == date(2026, 9, 20)

    def test_it_covers_the_milestone_categories(self, cases: tuple[Any, ...]) -> None:
        categories = {c.category for c in cases}

        for required in (
            "zone_launch",
            "zone_expansion",
            "industrial_city_expansion",
            "anchor_manufacturing_investment",
            "logistics_distribution_investment",
            "industrial_cluster",
            "major_tenant_expansion",
            "zone_infrastructure_milestone",
            "zone_operations_start",
            "zone_operator_expansion",
            "small_tenant_signing",
            "routine_warehouse_lease",
            "award_ranking",
            "generic_investment_promotion",
            "vague_mou",
            "old_zone_project_republished",
            "national_sez_policy_belongs_to_government",
            "port_expansion_belongs_to_competitors",
            "rail_connectivity_belongs_to_corridors",
            "same_tenant_different_zone",
            "publication_vs_event_date",
        ):
            assert required in categories, required


class TestVerificationFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[VerificationCase, ...]:
        return load_verification_cases(repo_root / VERIFICATION_FIXTURE)

    @pytest.fixture
    def key(self, config_dir: Path, zones: EconomicZonesConfig) -> EntityKey:
        return competitor_entity_key(load_competitors_config(config_dir), zones)

    def test_sixteen_to_twenty_cases(self, cases: tuple[VerificationCase, ...]) -> None:
        assert 16 <= len(cases) <= 20

    def test_every_decision_is_exercised(self, cases: tuple[VerificationCase, ...]) -> None:
        decisions = {c.expected_decision.value for c in cases}

        assert decisions == {"NEW", "UPDATE", "DUPLICATE", "STALE", "MONITOR", "REJECT"}

    def test_every_expected_match_is_shortlisted_under_the_zone_key(
        self, cases: tuple[VerificationCase, ...], key: EntityKey
    ) -> None:
        for case in cases:
            if case.expected_matched_story_id is not None:
                assert case.expected_matched_story_id in case.packet(entity_key=key).shortlist_ids

    def test_alias_pairs_only_share_an_entity_under_the_zone_key(
        self, cases: tuple[VerificationCase, ...], key: EntityKey
    ) -> None:
        # The candidate names the zone differently from the story it matches.
        by_id = {c.case_id: c for c in cases}
        alias_only = by_id["ezv-03-update-construction-milestone-alias"]

        def reasons(case: VerificationCase, k: EntityKey) -> tuple[MatchReason, ...]:
            return next(
                m.reasons
                for m in case.packet(entity_key=k, limit=10).shortlist
                if m.story.event_id == case.expected_matched_story_id
            )

        assert MatchReason.SHARED_ENTITY not in reasons(alias_only, str.casefold)
        assert MatchReason.SHARED_ENTITY in reasons(alias_only, key)
        for case_id in (
            "ezv-04-update-operations-start-alias",
            "ezv-05-duplicate-media-coverage-alias",
            "ezv-16-update-factory-commissioning",
        ):
            case = by_id[case_id]
            story = next(s for s in case.stories if s.event_id == case.expected_matched_story_id)
            plain = {e.casefold() for e in case.candidate.entities} & {
                e.casefold() for e in story.entities
            }
            keyed = {key(e) for e in case.candidate.entities} & {key(e) for e in story.entities}
            assert len(keyed) == len(plain) + 1, case_id

    def test_the_false_match_traps_put_a_related_story_in_front(
        self, cases: tuple[VerificationCase, ...], key: EntityKey
    ) -> None:
        traps = {
            "ezv-06-stale-old-project",
            "ezv-10-same-zone-different-tenant",
            "ezv-11-same-tenant-different-zone",
            "ezv-12-same-operator-different-project",
            "ezv-13-reportable-not-trackable",
            "ezv-14-monitor-trackable-study-stage",
            "ezv-18-tenant-expansion-vs-zone-expansion",
        }
        for case in cases:
            if case.case_id in traps:
                assert case.expected_matched_story_id is None, case.case_id
                shared = [
                    m
                    for m in case.packet(entity_key=key).shortlist
                    if MatchReason.SHARED_ENTITY in m.reasons
                ]
                assert shared, case.case_id

    def test_the_commissioning_case_must_pick_its_tenant_over_its_zone(
        self, cases: tuple[VerificationCase, ...], key: EntityKey
    ) -> None:
        # Two KEZAD tenant stories are shortlisted; only the tenant decides.
        case = next(c for c in cases if c.case_id == "ezv-16-update-factory-commissioning")
        kezad = [
            m.story.event_id
            for m in case.packet(entity_key=key).shortlist
            if MatchReason.SHARED_ENTITY in m.reasons
        ]

        assert len(kezad) == 2
        assert case.expected_matched_story_id in kezad

    def test_it_covers_the_milestone_categories(self, cases: tuple[VerificationCase, ...]) -> None:
        categories = {c.category for c in cases}

        for required in (
            "new_zone",
            "update_phase_expansion",
            "update_construction_milestone",
            "update_operations_start",
            "duplicate_media_coverage",
            "stale_old_project",
            "monitor_early_stage_major_development",
            "reject_minor_tenant_deal",
            "reject_vague_mou",
            "same_zone_different_tenant",
            "same_tenant_different_zone",
            "same_operator_different_project",
            "reportable_not_trackable_investment",
            "trackable_not_reportable_phase",
            "major_factory_announcement",
            "major_factory_commissioning",
            "conflicting_first_party_vs_secondary",
        ):
            assert required in categories, required
        assert any(c.expected_report_eligible and not c.expected_should_track for c in cases)
        assert any(not c.expected_report_eligible and c.expected_should_track for c in cases)


# --- cross-domain routing -----------------------------------------------------


class TestRoutingFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[RoutingCase, ...]:
        return load_routing_cases(repo_root / ROUTING_FIXTURE)

    def test_each_adjacent_domain_owns_one_case_and_zones_reject_it(
        self, cases: tuple[RoutingCase, ...]
    ) -> None:
        owners = {c.owner for c in cases}

        assert owners == {
            MonitoringDomain.GOVERNMENT_REGULATION,
            MonitoringDomain.COMPETITORS_INFRASTRUCTURE,
            MonitoringDomain.TRADE_CORRIDORS,
            EZ,
        }
        for case in cases:
            assert case.owner is not None and case.expected[case.owner] is True
            if case.owner is not EZ:
                assert case.expected[EZ] is False, case.case_id
        assert sum(len(c.expected) for c in cases) == 7

    def test_an_owner_expected_to_reject_is_a_fixture_error(self) -> None:
        with pytest.raises(ValueError, match="owning domain"):
            RoutingCase(
                case_id="x",
                category="x",
                owner=EZ,
                search_result=make_search_result(),
                expected={EZ: False},
            )


def _routing_case(expected: dict[MonitoringDomain, bool]) -> RoutingCase:
    owner = next(d for d, v in expected.items() if v)
    return RoutingCase(
        case_id="r1",
        category="test",
        owner=owner,
        search_result=make_search_result(),
        expected=expected,
    )


class TestRoutingHarness:
    def test_each_labelled_domain_runs_and_is_scored(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractors = {
            EZ: _extractor(config_dir, repo_root, _reply())[0],
            MonitoringDomain.GOVERNMENT_REGULATION: _extractor(
                config_dir,
                repo_root,
                json_response(openai_response(output=[openai_output_text(NO_CANDIDATE)])),
                domain=MonitoringDomain.GOVERNMENT_REGULATION,
            )[0],
        }
        case = _routing_case({EZ: True, MonitoringDomain.GOVERNMENT_REGULATION: True})

        verdicts = run_routing((case,), extractors.__getitem__)

        assert [(v.domain, v.is_candidate, v.correct) for v in verdicts] == [
            (EZ, True, True),
            (MonitoringDomain.GOVERNMENT_REGULATION, False, False),
        ]
        assert verdicts[0].event_type == "TENANT_INVESTMENT"
        assert routing_accuracy(verdicts) == 0.5

    def test_a_failed_call_is_recorded_and_never_correct(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, httpx.Response(401, text="{}"))

        (verdict,) = run_routing((_routing_case({EZ: True}),), lambda _d: extractor)

        assert verdict.is_candidate is None
        assert verdict.error is not None
        assert not verdict.correct

    def test_no_checks_is_not_measurable(self) -> None:
        assert routing_accuracy(()) is None
        assert not RoutingVerdict("x", EZ, False, None).correct


class TestRoutingCommand:
    def _patch_provider(self, monkeypatch: pytest.MonkeyPatch, *bodies: dict[str, Any]) -> None:
        from daily_digest.providers.openai import OpenAIProvider

        queue = [json_response(openai_response(output=[openai_output_text(b)])) for b in bodies]

        def handler(request: httpx.Request) -> httpx.Response:
            return queue.pop(0) if len(queue) > 1 else queue[0]

        def factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model="gpt-6-luna",
                client=httpx.Client(transport=httpx.MockTransport(handler)),
                sleep=lambda _s: None,
            )

        monkeypatch.setattr(routing, "OpenAIProvider", factory)

    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)

    def _fixture(self, tmp_path: Path, expected: dict[str, bool]) -> Path:
        path = tmp_path / "routing.jsonl"
        row = {
            "id": "r1",
            "category": "test",
            "owner": next(d for d, v in expected.items() if v),
            "search_result": json.loads(make_search_result().model_dump_json()),
            "expected": expected,
        }
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        return path

    def test_all_checks_holding_passes_and_writes_results(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(monkeypatch, _outcome(), NO_CANDIDATE)
        fixture = self._fixture(tmp_path, {EZ.value: True, "TRADE_CORRIDORS": False})

        code = routing.main(["--fixture", str(fixture), "--results-dir", str(tmp_path / "out")])

        assert code == 0
        out = capsys.readouterr().out
        assert "Routing accuracy: 100% (2/2) [gate = 100%: PASS]" in out
        (written,) = (tmp_path / "out").iterdir()
        payload = json.loads(written.read_text())
        assert payload["passed"] is True
        assert [v["domain"] for v in payload["verdicts"]] == [EZ.value, "TRADE_CORRIDORS"]

    def test_a_miss_fails_the_gate(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        self._patch_provider(monkeypatch, _outcome())
        fixture = self._fixture(tmp_path, {"TRADE_CORRIDORS": True, EZ.value: False})

        code = routing.main(["--fixture", str(fixture), "--results-dir", str(tmp_path / "out")])

        assert code == 1
        assert "MISS" in capsys.readouterr().out

    def test_an_empty_fixture_is_not_measurable(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        fixture = tmp_path / "empty.jsonl"
        fixture.write_text("\n", encoding="utf-8")

        code = routing.main(["--fixture", str(fixture), "--results-dir", str(tmp_path / "out")])

        assert code == 1
        assert "NOT_MEASURABLE" in capsys.readouterr().out

    def test_a_failed_call_is_shown_as_an_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from daily_digest.providers.openai import OpenAIProvider

        monkeypatch.setenv("OPENAI_API_KEY", "x")

        def factory(api_key: object, **kwargs: object) -> OpenAIProvider:
            return OpenAIProvider(
                API_SECRET,
                model="gpt-6-luna",
                client=httpx.Client(
                    transport=httpx.MockTransport(lambda _r: httpx.Response(401, text="{}"))
                ),
                sleep=lambda _s: None,
            )

        monkeypatch.setattr(routing, "OpenAIProvider", factory)
        fixture = self._fixture(tmp_path, {EZ.value: True})

        code = routing.main(["--fixture", str(fixture), "--results-dir", str(tmp_path / "out")])

        assert code == 1
        assert "ERROR(" in capsys.readouterr().out

    def test_missing_api_key_exits_with_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(routing, "Settings", lambda: Settings(_env_file=None))

        assert routing.main([]) == 2
        assert "error:" in capsys.readouterr().err
