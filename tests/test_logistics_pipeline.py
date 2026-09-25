"""Logistics through the one shared pipeline (Milestone 5.6).

No logistics collector, extractor, verifier or evidence gatherer exists. These
tests drive the shared ones with the real configuration and pin what differs:
the query set (sweeps, one query per logistics competitor, themes), the prompt
and event types offered to extraction, first-party classification of provider
pages, where the primary-source verification query is aimed, logistics
identity in the shortlist, within-run consolidation and the CREATE preflight,
the facility and acquisition lifecycles, and the guidance handed to the
verifier. They also pin that the other five domains did not move.
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from daily_digest.collection.queries import build_domain_queries
from daily_digest.collection.runner import Collector
from daily_digest.config import (
    CompetitorsConfig,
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
from daily_digest.extraction.evaluation import load_cases
from daily_digest.extraction.extractor import CandidateExtractor
from daily_digest.extraction.routing import RoutingCase, load_routing_cases
from daily_digest.ledger.store import StoryLedger
from daily_digest.models import IntelligenceDomain, MonitoringDomain, SourceTier, SourceType
from daily_digest.models.enums import (
    BusinessLine,
    QueryKind,
    SourceCheckStatus,
    VerificationDecision,
)
from daily_digest.models.events import CandidateEvent, VerifiedEvent
from daily_digest.models.search import SearchQuery
from daily_digest.models.verification import MatchReason, MutationAction
from daily_digest.verification.consolidation import consolidate, consolidation_entity_key
from daily_digest.verification.context import build_input as build_verification_input
from daily_digest.verification.evaluation import load_verification_cases
from daily_digest.verification.evidence import build_verification_queries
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
from tests.factories_openai import mock_model_provider, openai_output_text, openai_response
from tests.factories_search import (
    brave_payload,
    brave_result,
    json_response,
    make_collection_config,
    mock_provider,
)
from tests.factories_verification import make_packet

LOG = MonitoringDomain.LOGISTICS
CI = MonitoringDomain.COMPETITORS_INFRASTRUCTURE
LOGISTICS_DOMAIN = IntelligenceDomain.LOGISTICS
LOGISTICS_TYPES = {
    "LOGISTICS_FACILITY_PROJECT",
    "LOGISTICS_FACILITY_OPENING",
    "LOGISTICS_CONTRACT",
    "LOGISTICS_ACQUISITION",
    "LOGISTICS_PARTNERSHIP",
    "LOGISTICS_MARKET_EXPANSION",
    "LOGISTICS_AUTOMATION",
    "OTHER_LOGISTICS_DEVELOPMENT",
}
LOGISTICS_COMPETITORS = (
    "AD Ports Group",
    "Asyad Group",
    "DHL Group",
    "Kuehne+Nagel",
    "DSV",
    "CEVA Logistics",
    "Aramex",
    "Agility Global",
    "Gulf Warehousing Company",
)
ADDED_IN_5_6 = LOGISTICS_COMPETITORS[2:]
BRAVE_QUERY_LIMIT = 400
"""Brave's documented maximum query length, in characters."""


@pytest.fixture
def competitors(config_dir: Path) -> CompetitorsConfig:
    return load_competitors_config(config_dir)


def _queries(
    config_dir: Path,
    domain: MonitoringDomain = LOG,
    *,
    competitors: CompetitorsConfig | None = None,
    max_queries: int | None = None,
) -> tuple[SearchQuery, ...]:
    return build_domain_queries(
        domain,
        domains=load_monitoring_domains_config(config_dir),
        sources=load_sources_config(config_dir),
        carriers=load_carriers_config(config_dir),
        corridors=load_corridors_config(config_dir),
        competitors=competitors or load_competitors_config(config_dir),
        zones=load_economic_zones_config(config_dir),
        max_queries=(
            max_queries
            if max_queries is not None
            else load_app_config(config_dir).collection.max_queries_per_run
        ),
    )


def _without_logistics(competitors: CompetitorsConfig) -> CompetitorsConfig:
    """The registry as it was before Milestone 5.6: its thirteen port operators,
    each searched only by Competitors & Infrastructure."""
    return CompetitorsConfig(
        competitors=tuple(
            c.model_copy(update={"monitored_by": (CI,)})
            for c in competitors.competitors
            if c.name not in ADDED_IN_5_6
        )
    )


def _description(config_dir: Path, event_type: str) -> str:
    definition = load_event_types_config(config_dir).get(event_type)
    assert definition is not None and definition.description is not None, event_type
    return definition.description


# --- profile, taxonomy, materiality -------------------------------------------


class TestProfile:
    def test_maps_to_the_logistics_intelligence_domain(self, config_dir: Path) -> None:
        profile = load_monitoring_domains_config(config_dir).get(LOG)

        assert profile.label == "Logistics"
        assert profile.intelligence_domains == (LOGISTICS_DOMAIN,)
        assert profile.extraction_prompt == "logistics_extraction.md"
        assert profile.competitor_query_terms is not None
        assert profile.corridor_query_terms is None
        assert profile.zone_query_terms is None

    def test_the_taxonomy_is_compact_with_one_fallback(self, config_dir: Path) -> None:
        subset = load_event_types_config(config_dir).for_domains((LOGISTICS_DOMAIN,))

        assert {d.id for d in subset.event_types} == LOGISTICS_TYPES
        assert [d.id for d in subset.event_types if d.is_fallback] == [
            "OTHER_LOGISTICS_DEVELOPMENT"
        ]

    def test_every_type_states_its_event_date(self, config_dir: Path) -> None:
        subset = load_event_types_config(config_dir).for_domains((LOGISTICS_DOMAIN,))

        for definition in subset.event_types:
            if not definition.is_fallback:
                assert "The event date is" in _description(config_dir, definition.id)

    def test_no_type_encodes_a_sector_a_size_or_marine_services(self, config_dir: Path) -> None:
        ids = load_event_types_config(config_dir).ids()

        for word in (
            "COLD",
            "PHARMA",
            "AUTOMOTIVE",
            "ECOMMERCE",
            "MAJOR",
            "SMALL",
            "TOWAGE",
            "BUNKER",
            "PILOTAGE",
            "MARINE",
        ):
            assert not any(word in i for i in ids if i.startswith("LOGISTICS")), word
        assert IntelligenceDomain.MARINE_SERVICES not in {
            d.domain for d in load_event_types_config(config_dir).event_types
        }

    def test_the_facility_lifecycle_types_date_different_steps(self, config_dir: Path) -> None:
        project = _description(config_dir, "LOGISTICS_FACILITY_PROJECT")
        opening = _description(config_dir, "LOGISTICS_FACILITY_OPENING")

        assert "never a planned opening" in project
        assert "not when the project was announced" in opening

    def test_precedence_between_adjacent_types_is_stated(self, config_dir: Path) -> None:
        partnership = _description(config_dir, "LOGISTICS_PARTNERSHIP")

        assert "LOGISTICS_CONTRACT" in partnership
        assert "LOGISTICS_ACQUISITION" in partnership
        assert "calls it a partnership" in _description(config_dir, "LOGISTICS_CONTRACT")
        assert "no specific facility, contract or acquisition" in _description(
            config_dir, "LOGISTICS_MARKET_EXPANSION"
        )
        assert "facility type" in _description(config_dir, "LOGISTICS_AUTOMATION")

    def test_materiality_guidance_is_qualitative_with_a_hierarchy(self, config_dir: Path) -> None:
        guidance = load_materiality_config(config_dir).for_domain(LOG)
        below = " ".join(guidance.normally_below_threshold)

        assert len(guidance.normally_reportable) >= 8
        assert len(guidance.normally_trackable) >= 6
        for phrase in (
            "small warehouse lease",
            "routine contract renewal",
            "individual shipment",
            "Executive appointments",
            "Marine services",
            "last-mile",
        ):
            assert phrase in below, phrase
        assert guidance.source_hierarchy[-1].startswith("General media")
        assert not any(ch.isdigit() for ch in " ".join(guidance.normally_reportable))


# --- the competitor registry, scoped by domain (ADR-0021) ----------------------


class TestLogisticsCompetitors:
    def test_the_domain_searches_its_own_companies(self, competitors: CompetitorsConfig) -> None:
        assert tuple(c.name for c in competitors.for_domain(LOG).competitors) == (
            LOGISTICS_COMPETITORS
        )

    def test_competitors_and_infrastructure_keeps_exactly_its_thirteen(
        self, competitors: CompetitorsConfig
    ) -> None:
        ci = competitors.for_domain(CI).competitors

        assert len(ci) == 13
        assert not {c.name for c in ci} & set(ADDED_IN_5_6)
        assert tuple(c.name for c in _without_logistics(competitors).competitors) == tuple(
            c.name for c in ci
        )

    def test_every_new_alias_cites_https_evidence(self, competitors: CompetitorsConfig) -> None:
        for name in ADDED_IN_5_6:
            competitor = competitors.find(name)
            assert competitor is not None, name
            assert competitor.reason
            if competitor.aliases:
                assert competitor.alias_evidence, name
                assert all(u.startswith("https://") for u in competitor.alias_evidence)

    @pytest.mark.parametrize(
        "alias",
        [
            "DHL",
            "DHL Supply Chain",
            "DHL Global Forwarding",
            "DHL Express",
            "deutsche post dhl group",
        ],
    )
    def test_divisions_trading_under_the_brand_are_the_group(
        self, competitors: CompetitorsConfig, alias: str
    ) -> None:
        assert competitors.canonical_key(alias) == "dhl group"

    def test_the_names_gwc_uses_for_itself_are_one_company(
        self, competitors: CompetitorsConfig
    ) -> None:
        # Its own releases say "Gulf Warehousing Company Q.P.S.C. (GWC Group)";
        # the M5.6 smoke run found one development reported under both names.
        for name in ("GWC", "GWC Group", "Gulf Warehousing Company Q.P.S.C."):
            assert competitors.canonical_key(name) == "gulf warehousing company", name
        # The combined form resolves because both parts are GWC's (ADR-0022).
        assert competitors.canonical_key("Gulf Warehousing Company (GWC Group)") == (
            "gulf warehousing company"
        )

    @pytest.mark.parametrize(
        ("name", "separate_from"),
        [
            ("CEVA", "CEVA Logistics"),
            ("CMA CGM", "CEVA Logistics"),
            ("Schenker", "DSV"),
            ("DB Schenker", "DSV"),
            ("Noatum Logistics", "AD Ports Group"),
            ("Menzies Aviation", "Agility Global"),
            ("ADQ", "Aramex"),
            ("Kuehne Nagel Logistics", "Kuehne+Nagel"),
        ],
    )
    def test_separately_branded_or_unlisted_names_are_not_aliases(
        self, competitors: CompetitorsConfig, name: str, separate_from: str
    ) -> None:
        assert competitors.find(name) is None
        assert competitors.canonical_key(name) != competitors.canonical_key(separate_from)

    def test_every_new_official_domain_is_bare_and_unique(
        self, competitors: CompetitorsConfig
    ) -> None:
        domains = [d for c in competitors.competitors for d in c.official_domains]

        assert len(domains) == len(set(domains))
        assert {"dhl.com", "kuehne-nagel.com", "dsv.com", "gwclogistics.com"} <= set(domains)

    def test_no_logistics_name_is_a_carrier_zone_source_or_known_alias(
        self, config_dir: Path, competitors: CompetitorsConfig
    ) -> None:
        carriers = load_carriers_config(config_dir)
        zones = load_economic_zones_config(config_dir)
        sources = load_sources_config(config_dir)
        aliases = load_entity_aliases_config(config_dir)
        for name in ADDED_IN_5_6:
            competitor = competitors.find(name)
            assert competitor is not None
            for each in competitor.names():
                assert carriers.find(each) is None, each
                assert zones.find(each) is None, each
                assert sources.find(each) is None, each
                assert aliases.find(each) is None, each

    def test_alias_evidence_must_be_https(self) -> None:
        with pytest.raises(ValueError, match="https"):
            CompetitorsConfig.model_validate(
                {
                    "competitors": [
                        {
                            "name": "X",
                            "aliases": ["X Co"],
                            "official_domains": ["x.com"],
                            "headquarters": "Qatar",
                            "reason": "A test competitor.",
                            "monitored_by": ["LOGISTICS"],
                            "alias_evidence": ["http://x.com/about"],
                        }
                    ]
                }
            )

    def test_monitored_by_is_required(self) -> None:
        with pytest.raises(ValueError, match="monitored_by"):
            CompetitorsConfig.model_validate(
                {
                    "competitors": [
                        {
                            "name": "X",
                            "official_domains": ["x.com"],
                            "headquarters": "Qatar",
                            "reason": "A test competitor.",
                        }
                    ]
                }
            )

    def test_a_domain_with_no_competitor_is_an_error(self, competitors: CompetitorsConfig) -> None:
        with pytest.raises(ValueError, match="at least one competitor"):
            competitors.for_domain(MonitoringDomain.TRADE_CORRIDORS)


# --- queries and coverage -----------------------------------------------------


class TestQueries:
    def test_sweeps_then_one_query_per_company_then_themes(self, config_dir: Path) -> None:
        queries = _queries(config_dir)
        kinds = [q.kind for q in queries]

        assert kinds == (
            [QueryKind.MANDATORY_SOURCE] * 4
            + [QueryKind.COMPETITOR] * 9
            + [QueryKind.THEMATIC] * 10
        )
        assert [q.subject for q in queries if q.kind is QueryKind.COMPETITOR] == list(
            LOGISTICS_COMPETITORS
        )

    def test_the_mandatory_sources_are_the_shared_four(self, config_dir: Path) -> None:
        subjects = [q.subject for q in _queries(config_dir) if q.kind is QueryKind.MANDATORY_SOURCE]

        assert subjects == ["wam.ae", "mediaoffice.ae", "thenationalnews.com", "gulfnews.com"]

    def test_a_company_query_ors_its_names_and_is_scoped_to_the_gulf(
        self, config_dir: Path
    ) -> None:
        by_id = {q.query_id: q for q in _queries(config_dir)}
        dhl = by_id["competitor:dhl-group"].text

        assert dhl.startswith('("DHL Group" OR "DHL" OR "Deutsche Post DHL Group" OR ')
        assert '"DHL Supply Chain"' in dhl
        assert '"Middle East")' in dhl
        assert by_id["competitor:ceva-logistics"].text.startswith('"CEVA Logistics" (logistics')

    def test_no_company_x_event_type_explosion_and_within_the_cap(self, config_dir: Path) -> None:
        queries = _queries(config_dir)

        assert len(queries) == 23
        assert len(queries) <= load_app_config(config_dir).collection.max_queries_per_run
        assert len({q.query_id for q in queries}) == len(queries)

    def test_every_query_fits_the_search_providers_limit(self, config_dir: Path) -> None:
        for query in _queries(config_dir):
            assert len(query.text) <= BRAVE_QUERY_LIMIT, query.query_id

    def test_the_cap_trims_themes_before_companies_and_never_sweeps(self, config_dir: Path) -> None:
        kinds = [q.kind for q in _queries(config_dir, max_queries=15)]

        assert kinds.count(QueryKind.MANDATORY_SOURCE) == 4
        assert kinds.count(QueryKind.COMPETITOR) == 9
        assert kinds.count(QueryKind.THEMATIC) == 2

    def test_no_zone_carrier_or_corridor_queries(self, config_dir: Path) -> None:
        kinds = {q.kind for q in _queries(config_dir)}

        assert not kinds & {QueryKind.ZONE, QueryKind.CARRIER, QueryKind.CORRIDOR}

    def test_marine_services_are_never_searched(self, config_dir: Path) -> None:
        text = " ".join(q.text.casefold() for q in _queries(config_dir))

        for word in ("towage", "pilotage", "bunker", "ship agency", "dredging"):
            assert word not in text, word


class TestCoverage:
    def test_every_source_the_domain_checks_gets_a_row(self, config_dir: Path) -> None:
        provider, _ = mock_provider(json_response(brave_payload(brave_result())))
        sources = load_sources_config(config_dir).for_domain(LOG)

        result = Collector(provider, collection=make_collection_config()).collect(
            _queries(config_dir), sources=sources
        )

        assert [row.source_name for row in result.coverage] == [s.name for s in sources.mandatory]
        assert {row.status for row in result.coverage} == {SourceCheckStatus.CHECKED}


# --- extraction ---------------------------------------------------------------


def _outcome(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "is_candidate": True,
        "headline": "DSV opens regional pharmaceutical distribution hub in Dubai",
        "summary": "DSV opened a 40,000 sqm GDP-certified pharmaceutical distribution hub.",
        "possible_event_date": "2026-09-15",
        "entities": ["DSV"],
        "countries": ["United Arab Emirates"],
        "business_lines": ["LOGISTICS"],
        "event_type": "LOGISTICS_FACILITY_OPENING",
        "corridors": [],
        "reason_for_candidate": "A major regional pharmaceutical logistics facility.",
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
        profile=load_monitoring_domains_config(config_dir).get(LOG),
        event_types=load_event_types_config(config_dir),
        corridors=load_corridors_config(config_dir).for_domain(LOG),
        sources=load_sources_config(config_dir),
        prompts_dir=repo_root / "prompts",
        competitors=load_competitors_config(config_dir),
        zones=load_economic_zones_config(config_dir),
    )
    return extractor, requests


class TestExtraction:
    def test_only_logistics_types_are_offered(self, config_dir: Path, repo_root: Path) -> None:
        extractor, requests = _extractor(config_dir, repo_root, _reply())

        extractor.extract_one(make_search_result())

        body = json.loads(requests[0].content)
        branches = body["text"]["format"]["schema"]["properties"]["event_type"]["anyOf"]
        offered = next(b["enum"] for b in branches if b.get("type") == "string")
        assert set(offered) == LOGISTICS_TYPES
        assert "- TENANT_INVESTMENT:" not in body["input"]
        assert "- SERVICE_LAUNCH:" not in body["input"]

    def test_the_domain_prompt_and_query_kind_are_sent(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, requests = _extractor(config_dir, repo_root, _reply())
        query = SearchQuery(
            query_id="competitor:dsv", text="DSV", kind=QueryKind.COMPETITOR, subject="DSV"
        )

        extractor.extract_one(make_search_result(), query=query)

        body = json.loads(requests[0].content)
        assert body["instructions"].startswith("# Logistics candidate extraction")
        assert "returned by a COMPETITOR search (DSV)" in body["input"]
        assert (
            "Configured trade corridors: Gulf-North Europe, Gulf-Indian Subcontinent, "
            "Red Sea-Suez\n" in body["input"]
        )

    def test_candidates_keep_the_models_company_wording(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(
            config_dir, repo_root, _reply(entities=["DHL Supply Chain", "Lucid Motors"])
        )

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.intelligence_domain is LOGISTICS_DOMAIN
        assert decision.candidate.business_lines == (BusinessLine.LOGISTICS,)
        assert decision.candidate.entities == ("DHL Supply Chain", "Lucid Motors")

    def test_an_unknown_type_falls_back_to_the_domains_own_catch_all(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply(event_type="TENANT_INVESTMENT"))

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.used_fallback_event_type
        assert decision.candidate is not None
        assert decision.candidate.event_type == "OTHER_LOGISTICS_DEVELOPMENT"

    @pytest.mark.parametrize(
        "url",
        [
            "https://group.dhl.com/en/media-relations/press-releases/2026/riyadh-hub.html",
            "https://www.dhl.com/ae-en/home/press/press-archive/2026/dubai.html",
            "https://newsroom.kuehne-nagel.com/kuehne-nagel-opens-riyadh-hub/",
            "https://investor.dsv.com/news-releases/x",
            "https://www.gwclogistics.com/news/x/",
        ],
    )
    def test_a_providers_own_page_is_first_party(
        self, config_dir: Path, repo_root: Path, url: str
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply())

        decision, _ = extractor.extract_one(make_search_result(url=url))

        assert decision.candidate is not None
        source = decision.candidate.sources[0]
        assert source.tier is SourceTier.TIER_1
        assert source.source_type is SourceType.COMPANY_NEWSROOM

    def test_trade_press_stays_unclassified(self, config_dir: Path, repo_root: Path) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _reply())

        decision, _ = extractor.extract_one(
            make_search_result(url="https://www.logisticsmiddleeast.com/news/dsv-hub")
        )

        assert decision.candidate is not None
        assert decision.candidate.sources[0].tier is SourceTier.TIER_3


class TestExtractionPrompt:
    @pytest.fixture
    def prompt(self, repo_root: Path) -> str:
        return (repo_root / "prompts" / "logistics_extraction.md").read_text(encoding="utf-8")

    def test_rejects_what_the_milestone_names(self, prompt: str) -> None:
        for phrase in (
            "small warehouse lease",
            "routine renewal",
            "individual shipment",
            "routine fleet addition",
            "minor software roll-out",
            "marketing",
            "executive appointment",
            "Conference or exhibition participation",
            "memorandum of understanding",
            "An old facility, contract or deal described again",
        ):
            assert phrase in prompt, phrase

    def test_marine_services_are_excluded_by_name(self, prompt: str) -> None:
        assert "## Marine services are out of scope" in prompt
        for service in (
            "towage",
            "pilotage",
            "ship agency",
            "bunker supply",
            "marine\nfuel",
            "offshore support vessels",
            "dredging",
            "harbour craft",
        ):
            assert service in prompt, service

    def test_states_which_domain_owns_what(self, prompt: str) -> None:
        for owner in (
            "**Shipping & Maritime:**",
            "**Trade Corridors:**",
            "**Competitors & Infrastructure:**",
            "**Economic Zones & Industrial Cities:**",
            "**Government & Regulation:**",
        ):
            assert owner in prompt, owner
        assert "classify what happened, not who did it" in prompt
        assert "A logistics provider's own facility\n  in a zone is a logistics development" in (
            prompt
        )

    def test_names_are_kept_as_the_source_gives_them(self, prompt: str) -> None:
        assert "Use each name exactly as the result gives it" in prompt
        assert "do not name a\n    parent company the result does not mention" in prompt

    def test_never_asks_for_verification_questions(self, prompt: str) -> None:
        assert "whether it is worth tracking over time" in prompt
        assert "Do not attempt any of these." in prompt

    def test_announcement_and_opening_dates_are_not_collapsed(self, prompt: str) -> None:
        assert "Never substitute the" in prompt
        assert "A planned opening, completion or go-live date is never the" in prompt


class TestVerifierContext:
    def test_the_domains_guidance_and_hierarchy_are_supplied(self, config_dir: Path) -> None:
        text = build_verification_input(
            make_packet(),
            event_types=load_event_types_config(config_dir),
            guidance=load_materiality_config(config_dir).for_domain(LOG),
            domain_label="Logistics",
        )

        assert "## Materiality guidance (Logistics)" in text
        assert "## Source hierarchy (Logistics)" in text
        assert "the customer's own announcement establishes" in text


# --- evidence and the shortlist -------------------------------------------------


def _log_candidate(
    *entities: str,
    headline: str = "Example provider opens logistics hub",
    summary: str = "Example provider opened a logistics hub.",
    event_type: str = "LOGISTICS_FACILITY_PROJECT",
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
        business_lines=(BusinessLine.LOGISTICS,),
        intelligence_domain=LOGISTICS_DOMAIN,
        event_type=event_type,
        corridors=(),
        **overrides,
    )


def _log_story(*entities: str, **fields: Any) -> Any:
    return make_story(
        canonical_title=fields.pop("canonical_title", "Unrelated earlier development"),
        event_date=fields.pop("event_date", None),
        entities=entities,
        geographies=fields.pop("geographies", ()),
        business_lines=(BusinessLine.LOGISTICS,),
        intelligence_domains=(LOGISTICS_DOMAIN,),
        event_type=fields.pop("event_type", "LOGISTICS_FACILITY_PROJECT"),
        corridors=(),
    )


class TestEvidenceQueries:
    @pytest.mark.parametrize(
        ("entity", "domain"),
        [
            ("DHL Supply Chain", "dhl.com"),
            ("Kuehne + Nagel", "kuehne-nagel.com"),
            ("DSV A/S", "dsv.com"),
            ("CEVA Logistics", "cevalogistics.com"),
            ("Agility Logistics Parks", "agility.com"),
            ("GWC", "gwclogistics.com"),
        ],
    )
    def test_a_named_provider_gets_a_primary_source_query(
        self, config_dir: Path, competitors: CompetitorsConfig, entity: str, domain: str
    ) -> None:
        queries = build_verification_queries(
            _log_candidate(entity, "Example Customer"),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            competitors=competitors,
            zones=load_economic_zones_config(config_dir),
            max_queries=3,
        )

        assert queries[1].startswith(f"site:{domain} ")

    def test_a_carrier_still_precedes_a_logistics_provider(
        self, config_dir: Path, competitors: CompetitorsConfig
    ) -> None:
        queries = build_verification_queries(
            _log_candidate("CEVA Logistics", "CMA CGM"),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            competitors=competitors,
            max_queries=3,
        )

        assert queries[1].startswith("site:cma-cgm.com ")


class TestLogisticsShortlist:
    @pytest.fixture
    def key(self, config_dir: Path, competitors: CompetitorsConfig) -> EntityKey:
        return competitor_entity_key(
            competitors,
            load_economic_zones_config(config_dir),
            load_entity_aliases_config(config_dir),
        )

    def test_a_division_and_its_group_are_a_shared_entity(self, key: EntityKey) -> None:
        story = _log_story("DHL Supply Chain", event_type="LOGISTICS_CONTRACT")
        candidate = _log_candidate("DHL", countries=())

        assert shortlist_stories(candidate, [story]) == ()
        (match,) = shortlist_stories(candidate, [story], entity_key=key)
        assert match.reasons == (MatchReason.SHARED_ENTITY,)

    def test_same_company_different_customer_is_a_reason_to_compare_not_a_match(
        self, key: EntityKey
    ) -> None:
        story = _log_story(
            "CEVA Logistics", "Lucid Motors", event_type="LOGISTICS_CONTRACT", canonical_title="x"
        )
        candidate = _log_candidate(
            "CEVA Logistics", "Hyundai Motor", event_type="LOGISTICS_CONTRACT", countries=()
        )

        (match,) = shortlist_stories(candidate, [story], entity_key=key)

        assert match.reasons == (MatchReason.SHARED_ENTITY, MatchReason.SAME_EVENT_TYPE)

    def test_same_customer_different_provider_is_only_a_shared_entity(self, key: EntityKey) -> None:
        story = _log_story("DHL Supply Chain", "Lucid Motors", event_type="LOGISTICS_CONTRACT")
        candidate = _log_candidate("CEVA Logistics", "Lucid Motors", countries=())

        (match,) = shortlist_stories(candidate, [story], entity_key=key)

        assert match.reasons == (MatchReason.SHARED_ENTITY,)

    def test_a_port_operator_is_one_entity_in_both_domains(self, key: EntityKey) -> None:
        # AD Ports Group is searched by two domains, and is one identity in both.
        assert key("AD Ports") == key("AD Ports Group") == "ad ports group"
        assert key("Noatum Logistics") == "noatum logistics"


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


RIYADH_HUB = dict(
    event_type="LOGISTICS_FACILITY_PROJECT",
    countries=("Saudi Arabia",),
    possible_event_date=date(2026, 9, 14),
)
LUCID_CONTRACT = dict(
    event_type="LOGISTICS_CONTRACT",
    countries=("Saudi Arabia",),
    possible_event_date=date(2026, 9, 10),
)


class TestConsolidation:
    def test_one_hub_from_company_government_and_trade_press_is_one_group(
        self, run_key: EntityKey
    ) -> None:
        candidates = [
            _log_candidate(
                "DHL Supply Chain",
                headline="DHL Supply Chain to build 80,000 sqm multi-user hub in Riyadh's "
                "Sulay district",
                summary="DHL Supply Chain will invest SAR 560 million in an 80,000 sqm "
                "multi-user logistics hub in Sulay, Riyadh.",
                sources=(make_source(tier=SourceTier.TIER_1),),
                **RIYADH_HUB,  # type: ignore[arg-type]
            ),
            _log_candidate(
                "DHL",
                "Saudi Ministry of Transport and Logistic Services",
                headline="DHL commits SAR 560 million to Sulay logistics hub in Riyadh",
                summary="The Ministry of Transport and Logistic Services welcomed DHL's SAR 560 "
                "million multi-user hub in Riyadh's Sulay district.",
                **RIYADH_HUB,  # type: ignore[arg-type]
            ),
            _log_candidate(
                "DHL Group",
                headline="DHL to invest SAR 560 million in Riyadh multi-user hub",
                summary="DHL Group will build an 80,000 sqm multi-user logistics hub in Sulay.",
                **RIYADH_HUB,  # type: ignore[arg-type]
            ),
        ]

        result = consolidate(candidates, entity_key=run_key)

        assert _grouped(candidates, run_key) == [[0, 1, 2]]
        # The provider's own release represents the group.
        assert result.groups[0].representative.candidate_id == candidates[0].candidate_id

    def test_one_contract_from_customer_and_provider_is_one_group(self, run_key: EntityKey) -> None:
        candidates = [
            _log_candidate(
                "Lucid Motors",
                "CEVA Logistics",
                headline="Lucid Motors picks CEVA Logistics for King Abdullah Economic City "
                "inbound logistics",
                summary="Lucid Motors awarded CEVA Logistics a five-year inbound and aftermarket "
                "logistics contract for its AMP-2 plant.",
                **LUCID_CONTRACT,  # type: ignore[arg-type]
            ),
            _log_candidate(
                "CEVA Logistics",
                "Lucid Motors",
                headline="CEVA Logistics wins Lucid Motors inbound logistics contract for AMP-2 "
                "plant",
                summary="CEVA Logistics will run inbound and aftermarket logistics for Lucid "
                "Motors' AMP-2 plant at King Abdullah Economic City for five years.",
                **LUCID_CONTRACT,  # type: ignore[arg-type]
            ),
        ]

        assert _grouped(candidates, run_key) == [[0, 1]]

    def test_aliases_of_one_provider_are_one_group(self, run_key: EntityKey) -> None:
        text = dict(
            summary="The forwarder opened a 25,000 sqm cold-chain facility at Jebel Ali for "
            "pharmaceutical and food customers.",
            event_type="LOGISTICS_FACILITY_OPENING",
            possible_event_date=date(2026, 9, 18),
        )
        candidates = [
            _log_candidate(
                name,
                headline=f"{name} opens 25,000 sqm cold-chain facility at Jebel Ali",
                **text,  # type: ignore[arg-type]
            )
            for name in ("Kuehne+Nagel", "Kuehne + Nagel")
        ]

        assert _grouped(candidates, run_key) == [[0, 1]]
        # Without the registry the spellings are two parties and never merge.
        assert _grouped(candidates, lambda e: e.strip().casefold()) == [[0], [1]]

    def test_same_provider_different_facilities_stay_apart(self, run_key: EntityKey) -> None:
        candidates = [
            _log_candidate(
                "DHL Supply Chain",
                headline="DHL Supply Chain to build multi-user hub in Riyadh's Sulay district",
                summary="DHL Supply Chain will invest in an 80,000 sqm multi-user logistics hub.",
                **RIYADH_HUB,  # type: ignore[arg-type]
            ),
            _log_candidate(
                "DHL Supply Chain",
                headline="DHL Supply Chain to build pharmaceutical warehouse in Dammam",
                summary="DHL Supply Chain will invest in a 30,000 sqm pharmaceutical warehouse.",
                **RIYADH_HUB,  # type: ignore[arg-type]
            ),
            _log_candidate(
                "DHL Express",
                headline="DHL Express to build Riyadh gateway at King Khalid airport",
                summary="DHL Express will invest in a new air gateway hub in Riyadh.",
                **RIYADH_HUB,  # type: ignore[arg-type]
            ),
        ]

        assert _grouped(candidates, run_key) == [[0], [1], [2]]

    def test_same_customer_different_contracts_stay_apart(self, run_key: EntityKey) -> None:
        candidates = [
            _log_candidate(
                "CEVA Logistics",
                "Lucid Motors",
                headline="CEVA Logistics wins Lucid Motors inbound logistics contract",
                summary="CEVA Logistics will run inbound logistics for Lucid Motors in Saudi "
                "Arabia.",
                **LUCID_CONTRACT,  # type: ignore[arg-type]
            ),
            _log_candidate(
                "DHL Supply Chain",
                "Lucid Motors",
                headline="DHL Supply Chain wins Lucid Motors aftermarket parts contract",
                summary="DHL Supply Chain will run Lucid Motors' aftermarket parts warehouse in "
                "Saudi Arabia.",
                **LUCID_CONTRACT,  # type: ignore[arg-type]
            ),
        ]

        assert _grouped(candidates, run_key) == [[0], [1]]

    def test_same_provider_same_day_different_customers_stay_apart(
        self, run_key: EntityKey
    ) -> None:
        candidates = [
            _log_candidate(
                "Aramex",
                "Noon",
                headline="Aramex signs Noon for Saudi e-commerce fulfilment",
                summary="Aramex will run fulfilment for Noon across Saudi Arabia.",
                **LUCID_CONTRACT,  # type: ignore[arg-type]
            ),
            _log_candidate(
                "Aramex",
                "Nahdi Medical",
                headline="Aramex signs Nahdi Medical for Saudi pharmacy distribution",
                summary="Aramex will run pharmacy distribution for Nahdi Medical in Saudi Arabia.",
                **LUCID_CONTRACT,  # type: ignore[arg-type]
            ),
        ]

        assert _grouped(candidates, run_key) == [[0], [1]]

    def test_an_acquisition_and_its_completion_are_different_developments(
        self, run_key: EntityKey
    ) -> None:
        candidates = [
            _log_candidate(
                "AD Ports Group",
                "MBS Logistics",
                headline="AD Ports Group agrees to acquire MBS Logistics",
                summary="AD Ports Group signed an agreement to acquire MBS Logistics.",
                event_type="LOGISTICS_ACQUISITION",
                countries=("Germany",),
                possible_event_date=date(2026, 5, 18),
            ),
            _log_candidate(
                "AD Ports Group",
                "MBS Logistics",
                headline="AD Ports Group completes MBS Logistics acquisition",
                summary="AD Ports Group completed its acquisition of MBS Logistics.",
                event_type="LOGISTICS_ACQUISITION",
                countries=("Germany",),
                possible_event_date=date(2026, 9, 12),
            ),
        ]

        assert _grouped(candidates, run_key) == [[0], [1]]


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


class TestCreatePreflight:
    def test_two_creates_for_one_hub_are_refused_and_nothing_is_written(
        self, run_key: EntityKey, tmp_path: Path
    ) -> None:
        # One hub, two copies consolidation keeps apart: one never names the
        # district, the other is a government account naming the ministry.
        copies = [
            _log_candidate(
                "DHL Supply Chain",
                headline="DHL Supply Chain to build SAR 560 million Riyadh logistics hub",
                summary="DHL Supply Chain will build a multi-user logistics hub in Riyadh.",
                **RIYADH_HUB,  # type: ignore[arg-type]
            ),
            _log_candidate(
                "DHL",
                "Saudi Ministry of Transport and Logistic Services",
                headline="Ministry welcomes DHL's SAR 560 million Riyadh logistics hub",
                summary="A SAR 560 million DHL multi-user logistics hub will be built in Riyadh.",
                **RIYADH_HUB,  # type: ignore[arg-type]
            ),
        ]
        events = _creating(*copies)
        plans = tuple(plan_for(event) for event in events)
        ledger = StoryLedger(tmp_path / "ledger.jsonl")

        collisions = find_create_collisions(plans, events, entity_key=run_key)
        with pytest.raises(CreateCollisionError):
            apply_plans(plans, events, ledger, entity_key=run_key)

        assert collisions
        assert any("shared entity: dhl group" in r for c in collisions for r in c.reasons)
        assert len(ledger) == 0

    def test_independent_developments_of_one_provider_are_written(
        self, run_key: EntityKey, tmp_path: Path
    ) -> None:
        events = _creating(
            _log_candidate(
                "Aramex",
                "Noon",
                headline="Aramex signs Noon for Saudi e-commerce fulfilment",
                summary="Aramex will run fulfilment for Noon across Saudi Arabia.",
                **LUCID_CONTRACT,  # type: ignore[arg-type]
            ),
            _log_candidate(
                "Aramex",
                headline="Aramex opens Dammam cold-chain warehouse",
                summary="Aramex opened a temperature-controlled warehouse in Dammam.",
                event_type="LOGISTICS_FACILITY_OPENING",
                countries=("Saudi Arabia",),
                possible_event_date=date(2026, 9, 10),
            ),
        )
        plans = tuple(plan_for(e) for e in events)
        ledger = StoryLedger(tmp_path / "ledger.jsonl")

        assert find_create_collisions(plans, events, entity_key=run_key) == ()
        applied = apply_plans(plans, events, ledger, entity_key=run_key)
        assert sum(item.created for item in applied) == 2


# --- facility and acquisition lifecycles -----------------------------------------


def _verdict(
    candidate: CandidateEvent,
    decision: VerificationDecision,
    *,
    stage: str,
    target: str | None = None,
    at: int = 0,
) -> VerifiedEvent:
    return make_verified(
        candidate=candidate,
        decision=decision,
        canonical_event_id=target,
        confirmed_event_date=candidate.possible_event_date,
        new_state=stage,
        should_track=True,
        report_eligible=True,
        verified_at=datetime(2026, 9, 24, 9, at, tzinfo=UTC),
    )


def _apply(ledger: StoryLedger, verdict: VerifiedEvent, key: EntityKey) -> str:
    (applied,) = apply_plans((plan_for(verdict),), (verdict,), ledger, entity_key=key)
    assert applied.event_id is not None
    return applied.event_id


def _stage(headline: str, *entities: str, event_type: str, on: date, url: str) -> CandidateEvent:
    return _log_candidate(
        *entities,
        headline=headline,
        summary=headline + ".",
        event_type=event_type,
        countries=("Saudi Arabia",),
        possible_event_date=on,
        sources=(make_source(url=f"https://example.com/{url}"),),
    )


FACILITY = (
    _stage(
        "DHL Supply Chain to build multi-user logistics hub in Riyadh",
        "DHL Supply Chain",
        event_type="LOGISTICS_FACILITY_PROJECT",
        on=date(2025, 11, 24),
        url="announcement",
    ),
    _stage(
        "DHL breaks ground on Riyadh multi-user logistics hub",
        "DHL",
        event_type="LOGISTICS_FACILITY_PROJECT",
        on=date(2026, 2, 3),
        url="construction",
    ),
    _stage(
        "DHL Group completes Riyadh multi-user logistics hub",
        "DHL Group",
        event_type="LOGISTICS_FACILITY_OPENING",
        on=date(2026, 8, 20),
        url="completion",
    ),
    _stage(
        "DHL Supply Chain begins operations at Riyadh multi-user hub",
        "DHL Supply Chain",
        event_type="LOGISTICS_FACILITY_OPENING",
        on=date(2026, 9, 1),
        url="operations",
    ),
    _stage(
        "DHL to add second phase to Riyadh multi-user logistics hub",
        "DHL",
        event_type="LOGISTICS_FACILITY_PROJECT",
        on=date(2026, 9, 20),
        url="expansion",
    ),
)
ACQUISITION = (
    _stage(
        "AD Ports Group agrees to acquire Saudi freight forwarder Example Cargo",
        "AD Ports Group",
        "Example Cargo",
        event_type="LOGISTICS_ACQUISITION",
        on=date(2026, 3, 2),
        url="agreed",
    ),
    _stage(
        "GAC approves AD Ports' acquisition of Example Cargo",
        "AD Ports",
        "Example Cargo",
        "General Authority for Competition",
        event_type="LOGISTICS_ACQUISITION",
        on=date(2026, 6, 15),
        url="approved",
    ),
    _stage(
        "Abu Dhabi Ports completes Example Cargo acquisition",
        "Abu Dhabi Ports",
        "Example Cargo",
        event_type="LOGISTICS_ACQUISITION",
        on=date(2026, 7, 1),
        url="completed",
    ),
)


class TestLifecycles:
    @pytest.mark.parametrize(("stages", "count"), [(FACILITY, 5), (ACQUISITION, 3)])
    def test_one_create_then_updates_to_one_story(
        self,
        tmp_path: Path,
        run_key: EntityKey,
        stages: tuple[CandidateEvent, ...],
        count: int,
    ) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        first, *later = stages
        story_id = _apply(
            ledger, _verdict(first, VerificationDecision.NEW, stage="Opened."), run_key
        )
        other = _apply(
            ledger,
            _verdict(
                _log_candidate("DHL Supply Chain", "Lucid Motors", event_type="LOGISTICS_CONTRACT"),
                VerificationDecision.NEW,
                stage="Contract.",
                at=1,
            ),
            run_key,
        )

        for minute, candidate in enumerate(later, start=2):
            shortlist = shortlist_stories(candidate, ledger.list_stories(), entity_key=run_key)
            match = next(m for m in shortlist if m.story.event_id == story_id)
            # The provider, under whichever of its names, links the stage.
            assert MatchReason.SHARED_ENTITY in match.reasons, candidate.headline
            verdict = _verdict(
                candidate,
                VerificationDecision.UPDATE,
                stage=candidate.headline,
                target=story_id,
                at=minute,
            )
            assert plan_for(verdict).action is MutationAction.UPDATE
            assert _apply(ledger, verdict, run_key) == story_id

        story = ledger.get(story_id)
        assert len(ledger) == 2
        assert story.canonical_title == first.headline
        assert story.event_type == first.event_type
        assert story.event_date == first.possible_event_date
        assert story.current_summary == stages[-1].headline
        assert [m.occurred_on for m in story.milestones] == [c.possible_event_date for c in stages]
        assert len(story.milestones) == count
        assert len(ledger.get(other).milestones) == 1


# --- the other domains did not move --------------------------------------------

# The domains that existed before Logistics (Milestone 5.6 pins them).
EXISTING_DOMAINS = [
    d for d in MonitoringDomain if d not in (LOG, MonitoringDomain.MACROECONOMICS_TRADE)
]
EXISTING_VERIFICATION_FIXTURES = (
    "evals/cases/shipping_verification_v2.jsonl",
    "evals/cases/government_regulation_verification_v1.jsonl",
    "evals/cases/competitors_infrastructure_verification_v1.jsonl",
    "evals/cases/trade_corridors_verification_v1.jsonl",
    "evals/cases/economic_zones_verification_v1.jsonl",
    "evals/cases/economic_zones_tenant_lifecycle_v1.jsonl",
)
EXISTING_EXTRACTION_FIXTURES: dict[MonitoringDomain, tuple[str, ...]] = {
    MonitoringDomain.SHIPPING_MARITIME: (
        "shipping_extraction_v1",
        "shipping_extraction_regression_v1",
    ),
    MonitoringDomain.GOVERNMENT_REGULATION: ("government_regulation_extraction_v1",),
    MonitoringDomain.COMPETITORS_INFRASTRUCTURE: ("competitors_infrastructure_extraction_v1",),
    MonitoringDomain.TRADE_CORRIDORS: ("trade_corridors_extraction_v1",),
    MonitoringDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES: ("economic_zones_extraction_v1",),
}


def _entity_key(competitors: CompetitorsConfig, config_dir: Path) -> EntityKey:
    return competitor_entity_key(
        competitors,
        load_economic_zones_config(config_dir),
        load_entity_aliases_config(config_dir),
    )


class TestExistingDomainsUnchanged:
    @pytest.mark.parametrize("fixture", EXISTING_VERIFICATION_FIXTURES)
    def test_every_existing_shortlist_is_identical_with_the_logistics_entries(
        self, repo_root: Path, config_dir: Path, competitors: CompetitorsConfig, fixture: str
    ) -> None:
        corridors = corridor_key(load_corridors_config(config_dir))
        before_key = _entity_key(_without_logistics(competitors), config_dir)
        after_key = _entity_key(competitors, config_dir)
        for case in load_verification_cases(repo_root / fixture):
            before = case.packet(entity_key=before_key, corridor_key=corridors)
            after = case.packet(entity_key=after_key, corridor_key=corridors)
            assert after.shortlist == before.shortlist, case.case_id

    @pytest.mark.parametrize("fixture", EXISTING_VERIFICATION_FIXTURES)
    def test_every_existing_verification_query_is_identical(
        self, repo_root: Path, config_dir: Path, competitors: CompetitorsConfig, fixture: str
    ) -> None:
        carriers = load_carriers_config(config_dir)
        sources = load_sources_config(config_dir)
        zones = load_economic_zones_config(config_dir)
        for case in load_verification_cases(repo_root / fixture):

            def queries(registry: CompetitorsConfig, c: Any = case) -> tuple[str, ...]:
                return build_verification_queries(
                    c.candidate,
                    carriers=carriers,
                    sources=sources,
                    competitors=registry,
                    zones=zones,
                    max_queries=3,
                )

            assert queries(competitors) == queries(_without_logistics(competitors)), case.case_id

    @pytest.mark.parametrize("domain", EXISTING_DOMAINS)
    def test_existing_query_sets_do_not_move(
        self, config_dir: Path, competitors: CompetitorsConfig, domain: MonitoringDomain
    ) -> None:
        assert _queries(config_dir, domain, competitors=competitors) == _queries(
            config_dir, domain, competitors=_without_logistics(competitors)
        )

    @pytest.mark.parametrize("domain", EXISTING_DOMAINS)
    def test_existing_extraction_inputs_and_source_tiers_do_not_move(
        self,
        repo_root: Path,
        config_dir: Path,
        competitors: CompetitorsConfig,
        domain: MonitoringDomain,
    ) -> None:
        profile = load_monitoring_domains_config(config_dir).get(domain)
        corridors = load_corridors_config(config_dir).for_domain(domain)

        def extractor(registry: CompetitorsConfig) -> CandidateExtractor:
            provider, _ = mock_model_provider()
            return CandidateExtractor(
                provider,
                profile=profile,
                event_types=load_event_types_config(config_dir),
                corridors=corridors,
                sources=load_sources_config(config_dir),
                prompts_dir=repo_root / "prompts",
                competitors=registry,
                zones=load_economic_zones_config(config_dir),
            )

        before, after = extractor(_without_logistics(competitors)), extractor(competitors)
        for name in EXISTING_EXTRACTION_FIXTURES[domain]:
            for case in load_cases(repo_root / "evals" / "cases" / f"{name}.jsonl"):
                url = str(case.search_result.url)
                assert after._classify_source(url) == before._classify_source(url), case.case_id

    def test_the_shipping_golden_query_set_still_matches(
        self, repo_root: Path, config_dir: Path
    ) -> None:
        golden = json.loads((repo_root / "tests" / "golden" / "shipping_queries.json").read_text())
        queries = _queries(config_dir, MonitoringDomain.SHIPPING_MARITIME)

        assert [q.query_id for q in queries] == [q["query_id"] for q in golden]


# --- frozen fixtures ------------------------------------------------------------

EXTRACTION_FIXTURE = "evals/cases/logistics_extraction_v1.jsonl"
VERIFICATION_FIXTURE = "evals/cases/logistics_verification_v3.jsonl"
FIRST_RUN_VERIFICATION_FIXTURE = "evals/cases/logistics_verification_v1.jsonl"
REJECTED_V2_FIXTURE = "evals/cases/logistics_verification_v2.jsonl"
ADJUDICATED_CASES = (
    "lgv-15-reportable-not-trackable-contract",
    "lgv-16-trackable-phased-campus",
    "lgv-17-first-party-conflicts-with-secondary",
    "lgv-19-same-customer-new-contract",
)
"""The four v1 misses adjudicated at the M5.6 closeout. Each was a fixture-label
defect under the policy that existed before the run: lone secondary reports are
credible but insufficient (MONITOR), and a claim contradicted by the company's
own announcement is REJECT. v3 corrects only their labels and keeps every v1
input; v2's post-run evidence strengthening was rejected."""
ROUTING_FIXTURE = "evals/cases/logistics_routing_v1.jsonl"


class TestExtractionFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        return load_cases(repo_root / EXTRACTION_FIXTURE)

    def test_twenty_two_to_twenty_six_cases(self, cases: tuple[Any, ...]) -> None:
        assert 22 <= len(cases) <= 26

    def test_every_expected_type_is_a_logistics_type(self, cases: tuple[Any, ...]) -> None:
        for case in cases:
            if case.expected_is_candidate:
                assert case.expected_event_type in LOGISTICS_TYPES, case.case_id
            else:
                assert case.expected_event_type is None, case.case_id

    def test_every_non_fallback_type_is_exercised(self, cases: tuple[Any, ...]) -> None:
        exercised = {c.expected_event_type for c in cases if c.expected_is_candidate}

        assert exercised == LOGISTICS_TYPES - {"OTHER_LOGISTICS_DEVELOPMENT"}

    def test_negatives_and_absent_dates_are_measurable(self, cases: tuple[Any, ...]) -> None:
        assert sum(not c.expected_is_candidate for c in cases) >= 8
        assert any(c.expected_is_candidate and c.expected_event_date is None for c in cases)

    def test_the_out_of_domain_cases_are_negatives(self, cases: tuple[Any, ...]) -> None:
        by_category = {c.category: c for c in cases}

        for category in (
            "marine_service_outside_domain",
            "shipping_service_outside_domain",
            "corridor_development_outside_domain",
            "zone_expansion_outside_domain",
        ):
            assert not by_category[category].expected_is_candidate, category

    def test_a_carriers_warehouse_is_a_logistics_development(self, cases: tuple[Any, ...]) -> None:
        case = next(c for c in cases if c.category == "contract_logistics_launch")

        assert case.expected_entities == ("Maersk",)
        assert case.expected_event_type == "LOGISTICS_FACILITY_OPENING"

    def test_the_date_trap_labels_the_signing_not_the_go_live(self, cases: tuple[Any, ...]) -> None:
        trap = next(c for c in cases if c.category == "publication_vs_event_date")

        assert trap.expected_event_date == date(2026, 9, 12)
        assert trap.search_result.publication_date == date(2026, 9, 20)

    def test_it_covers_the_milestone_categories(self, cases: tuple[Any, ...]) -> None:
        categories = {c.category for c in cases}

        for required in (
            "new_logistics_hub",
            "facility_expansion",
            "contract_logistics_launch",
            "acquisition",
            "major_customer_contract",
            "cold_chain_capability",
            "automotive_logistics",
            "pharma_logistics",
            "fulfilment_centre",
            "market_entry",
            "logistics_automation",
            "construction_milestone",
            "operations_start",
            "small_warehouse_lease",
            "routine_contract_renewal",
            "ordinary_shipment",
            "executive_appointment",
            "marketing_article",
            "marine_service_outside_domain",
            "shipping_service_outside_domain",
            "corridor_development_outside_domain",
            "zone_expansion_outside_domain",
            "stale_project_article",
            "publication_vs_event_date",
        ):
            assert required in categories, required


class TestVerificationFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        return load_verification_cases(repo_root / VERIFICATION_FIXTURE)

    @pytest.fixture
    def key(self, config_dir: Path, competitors: CompetitorsConfig) -> EntityKey:
        return _entity_key(competitors, config_dir)

    def test_eighteen_to_twenty_two_cases(self, cases: tuple[Any, ...]) -> None:
        assert 18 <= len(cases) <= 22

    def test_every_decision_is_exercised(self, cases: tuple[Any, ...]) -> None:
        decisions = {c.expected_decision.value for c in cases}

        assert decisions == {"NEW", "UPDATE", "DUPLICATE", "STALE", "MONITOR", "REJECT"}

    def test_every_expected_match_is_shortlisted_under_the_production_key(
        self, cases: tuple[Any, ...], key: EntityKey
    ) -> None:
        for case in cases:
            if case.expected_matched_story_id is not None:
                assert case.expected_matched_story_id in case.packet(entity_key=key).shortlist_ids

    def test_alias_matches_share_an_entity_only_through_the_registry(
        self, cases: tuple[Any, ...], key: EntityKey
    ) -> None:
        by_id = {c.case_id: c for c in cases}
        for case_id in (
            "lgv-02-update-construction-alias",
            "lgv-03-update-operations-start-alias",
            "lgv-06-duplicate-secondary-coverage-alias",
        ):
            case = by_id[case_id]
            story = next(s for s in case.stories if s.event_id == case.expected_matched_story_id)
            plain = {e.casefold() for e in case.candidate.entities} & {
                e.casefold() for e in story.entities
            }
            keyed = {key(e) for e in case.candidate.entities} & {key(e) for e in story.entities}
            assert not plain, case_id
            assert keyed, case_id

    def test_the_false_match_traps_put_a_related_story_in_front(
        self, cases: tuple[Any, ...], key: EntityKey
    ) -> None:
        traps = {
            "lgv-04-new-acquisition-announcement",
            "lgv-07-stale-project-recap",
            "lgv-09-reject-small-contract",
            "lgv-10-reject-routine-warehouse-deal",
            "lgv-11-same-company-different-customer",
            "lgv-12-same-company-different-facility",
            "lgv-14-same-company-different-acquisition",
            "lgv-15-reportable-not-trackable-contract",
            "lgv-18-reject-routine-renewal",
            "lgv-19-same-customer-new-contract",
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

    def test_the_cross_domain_case_updates_an_economic_zones_story(
        self, cases: tuple[Any, ...]
    ) -> None:
        case = next(c for c in cases if c.category == "same_facility_later_milestone")
        story = next(s for s in case.stories if s.event_id == case.expected_matched_story_id)

        assert case.expected_decision is VerificationDecision.UPDATE
        assert story.intelligence_domains == (IntelligenceDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES,)
        assert case.candidate.intelligence_domain is LOGISTICS_DOMAIN

    def test_it_covers_the_milestone_categories(self, cases: tuple[Any, ...]) -> None:
        categories = {c.category for c in cases}

        for required in (
            "new_facility",
            "update_construction_milestone",
            "update_operations_start",
            "acquisition_announcement",
            "acquisition_completion",
            "duplicate_secondary_coverage",
            "stale_project_recap",
            "monitor_proposed_facility",
            "reject_small_contract",
            "reject_routine_warehouse_deal",
            "same_company_different_customer",
            "same_company_different_facility",
            "same_facility_later_milestone",
            "reportable_not_trackable_contract",
            "trackable_phased_facility",
            "conflicting_first_party_vs_secondary",
            "renewal_vs_new_contract",
        ):
            assert required in categories, required
        # lgv-15 was meant to be reportable and not trackable; its lone
        # secondary report makes it MONITOR, so no case covers that pair now.
        assert any(not c.expected_report_eligible and c.expected_should_track for c in cases)


class TestAdjudication:
    @staticmethod
    def _rows(repo_root: Path, name: str) -> list[dict[str, Any]]:
        text = (repo_root / name).read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def test_v3_keeps_every_v1_input_and_changes_only_four_labels(self, repo_root: Path) -> None:
        first = self._rows(repo_root, FIRST_RUN_VERIFICATION_FIXTURE)
        final = self._rows(repo_root, VERIFICATION_FIXTURE)

        def inputs(row: dict[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in row.items() if k != "expected"}

        assert [inputs(r) for r in first] == [inputs(r) for r in final]
        changed = tuple(a["id"] for a, b in zip(first, final, strict=True) if a != b)
        assert changed == ADJUDICATED_CASES

    def test_the_corrected_labels_follow_the_pre_existing_policy(self, repo_root: Path) -> None:
        final = {r["id"]: r["expected"] for r in self._rows(repo_root, VERIFICATION_FIXTURE)}

        for case_id in (ADJUDICATED_CASES[0], ADJUDICATED_CASES[1], ADJUDICATED_CASES[3]):
            assert final[case_id]["decision"] == "MONITOR", case_id
            assert final[case_id]["report_eligible"] is False, case_id
        rejected = final[ADJUDICATED_CASES[2]]
        assert rejected["decision"] == "REJECT"
        assert rejected["event_date"] is None
        assert rejected["should_track"] is False

    def test_the_rejected_v2_is_kept_only_as_a_record(self, repo_root: Path) -> None:
        # v2 strengthened evidence after the first run; it is never a default.
        v2 = self._rows(repo_root, REJECTED_V2_FIXTURE)

        assert [r["expected"] for r in v2] == [
            r["expected"] for r in self._rows(repo_root, FIRST_RUN_VERIFICATION_FIXTURE)
        ]
        assert "v2" not in VERIFICATION_FIXTURE


class TestRoutingFixture:
    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[RoutingCase, ...]:
        return load_routing_cases(repo_root / ROUTING_FIXTURE)

    def test_each_adjacent_owner_accepts_and_logistics_rejects(
        self, cases: tuple[RoutingCase, ...]
    ) -> None:
        owners = {c.owner for c in cases}

        assert owners == {
            MonitoringDomain.SHIPPING_MARITIME,
            MonitoringDomain.TRADE_CORRIDORS,
            MonitoringDomain.COMPETITORS_INFRASTRUCTURE,
            MonitoringDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES,
            LOG,
            None,
        }
        for case in cases:
            if case.owner is not None:
                assert case.expected[case.owner] is True
            if case.owner is not LOG:
                assert case.expected[LOG] is False, case.case_id
        assert sum(len(c.expected) for c in cases) == 10

    def test_marine_services_have_no_owner_and_are_rejected(
        self, cases: tuple[RoutingCase, ...]
    ) -> None:
        (marine,) = [c for c in cases if c.owner is None]

        assert marine.expected == {LOG: False}
        assert "towage" in (marine.search_result.snippet or "")

    def test_an_unowned_case_expected_to_be_accepted_is_a_fixture_error(self) -> None:
        with pytest.raises(ValueError, match="unowned"):
            RoutingCase(
                case_id="x",
                category="x",
                owner=None,
                search_result=make_search_result(),
                expected={LOG: True},
            )
