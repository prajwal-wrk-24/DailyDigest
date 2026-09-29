"""Monitoring domains: one pipeline, configured per domain (Milestone 5, ADR-0014).

Covers the configuration that distinguishes a monitoring domain - its profile,
its mandatory sources, its materiality guidance and its query set - and pins
that adding Government & Regulation left Shipping & Maritime's model inputs
byte-identical to what Milestone 4 accepted.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from daily_digest.collection.queries import (
    QueryBudgetError,
    build_configured_queries,
    build_domain_queries,
)
from daily_digest.config import (
    ConfigError,
    MaterialityConfig,
    MonitoringDomainConfig,
    MonitoringDomainsConfig,
    SourcesConfig,
    load_app_config,
    load_carriers_config,
    load_corridors_config,
    load_event_types_config,
    load_materiality_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.extraction.context import build_input as build_extraction_input
from daily_digest.extraction.schema import schema_for_event_types
from daily_digest.models import IntelligenceDomain, MonitoringDomain, SourceTier, SourceType
from daily_digest.models.enums import QueryKind
from daily_digest.models.search import SearchQuery, SearchResult
from daily_digest.verification import context as verification_context
from daily_digest.verification.evaluation import load_verification_cases

GR = MonitoringDomain.GOVERNMENT_REGULATION
SHIPPING = MonitoringDomain.SHIPPING_MARITIME
GOLDEN = Path(__file__).parent / "golden"


def _source(domain: str, **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "name": domain,
        "domain": domain,
        "tier": "TIER_1",
        "source_type": "GOVERNMENT",
        "monitored_by": ["GOVERNMENT_REGULATION"],
    }
    return fields | overrides


def _profile(**overrides: Any) -> MonitoringDomainConfig:
    fields: dict[str, Any] = {
        "label": "Government & Regulation",
        "intelligence_domains": ["GOVERNMENT_REGULATION"],
        "extraction_prompt": "government_regulation_extraction.md",
        "priority_geographies": ["United Arab Emirates"],
        "source_sweep_terms": "(customs OR tariff)",
        "thematic_queries": [
            {"id": "one", "text": "first theme"},
            {"id": "two", "text": "second theme"},
            {"id": "three", "text": "third theme"},
        ],
    }
    return MonitoringDomainConfig.model_validate(fields | overrides)


# --- profile -----------------------------------------------------------------


class TestShippedProfiles:
    def test_real_file_loads_every_domain(self, config_dir: Path) -> None:
        config = load_monitoring_domains_config(config_dir)

        assert set(config.domains) == set(MonitoringDomain)

    def test_every_domain_has_an_extraction_prompt_on_disk(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        for domain in MonitoringDomain:
            prompt = load_monitoring_domains_config(config_dir).get(domain).extraction_prompt
            assert (repo_root / "prompts" / prompt).is_file(), prompt

    def test_every_domain_offers_at_least_one_configured_type(self, config_dir: Path) -> None:
        event_types = load_event_types_config(config_dir)
        for domain in MonitoringDomain:
            profile = load_monitoring_domains_config(config_dir).get(domain)
            assert event_types.for_domains(profile.intelligence_domains).event_types

    def test_government_regulation_maps_to_one_intelligence_domain(self, config_dir: Path) -> None:
        profile = load_monitoring_domains_config(config_dir).get(GR)

        assert profile.intelligence_domains == (IntelligenceDomain.GOVERNMENT_REGULATION,)
        assert profile.priority_geographies[0] == "United Arab Emirates"
        assert {"Saudi Arabia", "Oman", "Qatar", "Bahrain", "Kuwait"} <= set(
            profile.priority_geographies
        )

    def test_shipping_keeps_its_milestone_4_geographies(self, config_dir: Path) -> None:
        profile = load_monitoring_domains_config(config_dir).get(SHIPPING)

        assert profile.priority_geographies == (
            "United Arab Emirates",
            "Jebel Ali",
            "GCC",
            "Red Sea / Suez",
            "India-GCC flows",
            "Gulf-Europe flows",
        )
        assert profile.thematic_queries == ()


class TestProfileValidation:
    def test_an_unconfigured_domain_is_rejected(self) -> None:
        with pytest.raises(
            ValueError,
            match="not configured: COMPETITORS_INFRASTRUCTURE, ECONOMIC_ZONES_INDUSTRIAL_CITIES",
        ):
            MonitoringDomainsConfig.model_validate(
                {"domains": {"GOVERNMENT_REGULATION": _profile().model_dump(mode="json")}}
            )

    def test_an_unknown_domain_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="MARKETS_OF_MARS"):
            MonitoringDomainsConfig.model_validate(
                {"domains": {"MARKETS_OF_MARS": _profile().model_dump(mode="json")}}
            )

    def test_prompt_must_be_a_bare_markdown_file_name(self) -> None:
        with pytest.raises(ValueError, match="extraction_prompt"):
            _profile(extraction_prompt="../secrets.md")

    def test_duplicate_theme_ids_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="duplicate thematic query ids: one"):
            _profile(thematic_queries=[{"id": "one", "text": "a"}, {"id": "one", "text": "b"}])

    def test_theme_ids_must_be_slugs(self) -> None:
        with pytest.raises(ValueError, match="id"):
            _profile(thematic_queries=[{"id": "Not A Slug", "text": "a"}])

    def test_at_least_one_intelligence_domain(self) -> None:
        with pytest.raises(ValueError, match="intelligence_domains"):
            _profile(intelligence_domains=[])

    def test_missing_file_raises_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not found"):
            load_monitoring_domains_config(tmp_path)


# --- sources -----------------------------------------------------------------


class TestShippedGovernmentRegulationSources:
    def test_twenty_sources_with_the_uae_deepest(self, config_dir: Path) -> None:
        domains = load_sources_config(config_dir).for_domain(GR).domains()
        uae_official = [d for d in domains if d.endswith(".ae")]

        assert len(domains) == 20
        # Nine UAE official sources, plus The National and Gulf News.
        assert len(uae_official) == 9
        assert {"thenationalnews.com", "gulfnews.com"} <= set(domains)

    def test_every_gcc_market_has_an_official_source(self, config_dir: Path) -> None:
        domains = load_sources_config(config_dir).for_domain(GR).domains()

        for suffix in (".ae", ".sa", ".om", ".qa", ".bh", ".kw"):
            assert any(domain.endswith(suffix) for domain in domains), suffix

    def test_government_only_sources_are_not_swept_by_shipping(self, config_dir: Path) -> None:
        sources = load_sources_config(config_dir)

        assert "dubaicustoms.gov.ae" in sources.for_domain(GR).domains()
        assert "dubaicustoms.gov.ae" not in sources.for_domain(SHIPPING).domains()

    def test_general_media_stays_discovery_not_authority(self, config_dir: Path) -> None:
        by_domain = {s.domain: s for s in load_sources_config(config_dir).mandatory}

        for domain in ("thenationalnews.com", "gulfnews.com"):
            assert by_domain[domain].tier is SourceTier.TIER_2
            assert by_domain[domain].source_type is SourceType.NEWS_MEDIA

    def test_the_ministry_of_economy_uses_its_successor_domain(self, config_dir: Path) -> None:
        domains = load_sources_config(config_dir).domains()

        assert "moet.gov.ae" in domains
        assert "moec.gov.ae" not in domains

    def test_authorities_are_found_by_alias(self, config_dir: Path) -> None:
        sources = load_sources_config(config_dir)

        found = sources.find("zatca")
        assert found is not None
        assert found.domain == "zatca.gov.sa"
        assert sources.find("Ministry of Finance") is None  # ambiguous across the GCC


class TestSourceValidation:
    def test_monitored_by_is_required(self) -> None:
        source = _source("wam.ae")
        del source["monitored_by"]

        with pytest.raises(ValueError, match="monitored_by"):
            SourcesConfig.model_validate({"mandatory": [source]})

    def test_monitored_by_cannot_be_empty(self) -> None:
        with pytest.raises(ValueError, match="monitored_by"):
            SourcesConfig.model_validate({"mandatory": [_source("wam.ae", monitored_by=[])]})

    def test_for_domain_keeps_file_order(self) -> None:
        config = SourcesConfig.model_validate(
            {
                "mandatory": [
                    _source("a.ae"),
                    _source("b.ae", monitored_by=["SHIPPING_MARITIME"]),
                    _source("c.ae", monitored_by=["SHIPPING_MARITIME", "GOVERNMENT_REGULATION"]),
                ]
            }
        )

        assert config.for_domain(GR).domains() == ("a.ae", "c.ae")
        assert config.for_domain(SHIPPING).domains() == ("b.ae", "c.ae")

    def test_matching_is_case_insensitive_on_name_and_alias(self) -> None:
        config = SourcesConfig.model_validate(
            {"mandatory": [_source("x.ae", name="Dubai Customs", aliases=["DC Authority"])]}
        )

        assert config.find("dubai customs") is not None
        assert config.find("DC AUTHORITY") is not None
        assert config.find("Dubai") is None


# --- materiality -------------------------------------------------------------


class TestMateriality:
    def test_government_regulation_has_its_own_guidance(self, config_dir: Path) -> None:
        guidance = load_materiality_config(config_dir).for_domain(GR)

        text = " ".join(guidance.normally_reportable).lower()
        assert "customs" in text
        assert "sanctions" in text
        assert "trade-agreement" in text

    def test_only_government_regulation_supplies_a_source_hierarchy(self, config_dir: Path) -> None:
        config = load_materiality_config(config_dir)

        assert config.for_domain(SHIPPING).source_hierarchy == ()
        hierarchy = config.for_domain(GR).source_hierarchy
        assert "law" in hierarchy[0].lower()
        assert "does not override official text" in hierarchy[-1]

    def test_guidance_is_prose_not_scores(self, config_dir: Path) -> None:
        raw = (config_dir / "materiality.yaml").read_text(encoding="utf-8")

        assert "score" not in raw.lower().replace("no scores", "")
        assert "weight:" not in raw

    def test_a_missing_domain_raises(self) -> None:
        config = MaterialityConfig.model_validate(
            {
                "domains": {
                    "SHIPPING_MARITIME": {
                        "normally_reportable": ["a"],
                        "normally_trackable": ["b"],
                        "normally_below_threshold": ["c"],
                    }
                }
            }
        )

        with pytest.raises(KeyError, match="GOVERNMENT_REGULATION"):
            config.for_domain(GR)

    def test_an_unknown_domain_key_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="NOT_A_DOMAIN"):
            MaterialityConfig.model_validate(
                {
                    "domains": {
                        "NOT_A_DOMAIN": {
                            "normally_reportable": ["a"],
                            "normally_trackable": ["b"],
                            "normally_below_threshold": ["c"],
                        }
                    }
                }
            )


# --- queries -----------------------------------------------------------------


def _sources(*domains: str) -> SourcesConfig:
    return SourcesConfig.model_validate({"mandatory": [_source(d) for d in domains]})


class TestConfiguredQueries:
    def test_sweeps_come_first_and_carry_the_terms(self) -> None:
        queries = build_configured_queries(_profile(), sources=_sources("a.ae", "b.sa"))

        assert [q.query_id for q in queries[:2]] == ["source:a-ae", "source:b-sa"]
        assert queries[0].text == "site:a.ae (customs OR tariff)"
        assert queries[0].kind is QueryKind.MANDATORY_SOURCE
        assert queries[0].subject == "a.ae"

    def test_themes_follow_in_configured_order(self) -> None:
        queries = build_configured_queries(_profile(), sources=_sources("a.ae"))

        themes = [q for q in queries if q.kind is QueryKind.THEMATIC]
        assert [q.query_id for q in themes] == ["theme:one", "theme:two", "theme:three"]
        assert themes[0].text == "first theme"

    def test_the_cap_trims_themes_never_sweeps(self) -> None:
        # Brief section 8: a mandatory check is never dropped because the
        # discretionary budget ran out.
        queries = build_configured_queries(
            _profile(), sources=_sources("a.ae", "b.ae", "c.ae"), max_queries=4
        )

        assert [q.kind for q in queries].count(QueryKind.MANDATORY_SOURCE) == 3
        assert [q.query_id for q in queries if q.kind is QueryKind.THEMATIC] == ["theme:one"]

    def test_a_cap_equal_to_the_sweeps_runs_no_themes(self) -> None:
        queries = build_configured_queries(_profile(), sources=_sources("a.ae"), max_queries=1)

        assert [q.query_id for q in queries] == ["source:a-ae"]

    def test_sweeps_exceeding_the_cap_fail_loudly(self) -> None:
        with pytest.raises(QueryBudgetError, match="2 mandatory-source sweeps exceed"):
            build_configured_queries(_profile(), sources=_sources("a.ae", "b.ae"), max_queries=1)

    def test_no_sweep_terms_means_a_bare_site_query(self) -> None:
        queries = build_configured_queries(
            _profile(source_sweep_terms=None), sources=_sources("a.ae")
        )

        assert queries[0].text == "site:a.ae"


class TestShippedGovernmentRegulationQueries:
    @pytest.fixture
    def queries(self, config_dir: Path) -> tuple[SearchQuery, ...]:
        return build_domain_queries(
            GR,
            domains=load_monitoring_domains_config(config_dir),
            sources=load_sources_config(config_dir),
            carriers=load_carriers_config(config_dir),
            corridors=load_corridors_config(config_dir),
            max_queries=load_app_config(config_dir).collection.max_queries_per_run,
        )

    def test_twenty_sweeps_and_ten_themes_within_the_cap(
        self, queries: tuple[SearchQuery, ...], config_dir: Path
    ) -> None:
        kinds = [q.kind for q in queries]

        assert kinds.count(QueryKind.MANDATORY_SOURCE) == 20
        assert kinds.count(QueryKind.THEMATIC) == 10
        assert len(queries) <= load_app_config(config_dir).collection.max_queries_per_run

    def test_no_carrier_or_corridor_queries(self, queries: tuple[SearchQuery, ...]) -> None:
        assert not {q.kind for q in queries} & {QueryKind.CARRIER, QueryKind.CORRIDOR}

    def test_query_ids_are_unique(self, queries: tuple[SearchQuery, ...]) -> None:
        ids = [q.query_id for q in queries]

        assert len(ids) == len(set(ids))

    def test_every_theme_the_milestone_names_is_present(
        self, queries: tuple[SearchQuery, ...]
    ) -> None:
        text = " ".join(q.text for q in queries if q.kind is QueryKind.THEMATIC).lower()

        for term in (
            "customs",
            "tariff",
            "sanctions",
            "foreign ownership",
            "free zone",
            "economic zone",
            "incentives",
            "logistics",
            "maritime",
            "trade agreement",
            "enters into force",
            "postponed",
        ):
            assert term in text, term

    def test_same_configuration_yields_identical_queries(
        self, queries: tuple[SearchQuery, ...], config_dir: Path
    ) -> None:
        again = build_domain_queries(
            GR,
            domains=load_monitoring_domains_config(config_dir),
            sources=load_sources_config(config_dir),
            carriers=load_carriers_config(config_dir),
            corridors=load_corridors_config(config_dir),
            max_queries=30,
        )

        assert again == queries


# --- Shipping & Maritime unchanged -------------------------------------------


class TestShippingInputsAreUnchanged:
    """Golden files captured from the Milestone 4.1 code before Milestone 5.

    Adding a domain must not move what Shipping & Maritime sends to either
    model, or what it searches for. A diff here is a Shipping behaviour change
    and needs its own justification and re-evaluation.
    """

    def test_shipping_query_set(self, config_dir: Path) -> None:
        queries = build_domain_queries(
            SHIPPING,
            domains=load_monitoring_domains_config(config_dir),
            sources=load_sources_config(config_dir),
            carriers=load_carriers_config(config_dir),
            corridors=load_corridors_config(config_dir),
            max_queries=load_app_config(config_dir).collection.max_queries_per_run,
        )

        rendered = json.dumps([q.model_dump(mode="json") for q in queries], indent=2) + "\n"
        assert rendered == (GOLDEN / "shipping_queries.json").read_text(encoding="utf-8")

    def test_shipping_extraction_input_and_schema(self, config_dir: Path) -> None:
        profile = load_monitoring_domains_config(config_dir).get(SHIPPING)
        event_types = load_event_types_config(config_dir).for_domains(profile.intelligence_domains)
        result = SearchResult(
            title="Maersk to launch new weekly Jebel Ali-North Europe service",
            url="https://www.example.com/a",
            publisher="Example",
            snippet="Maersk announced a service from 15 March 2026.",
            publication_date="2026-02-20",
            retrieved_at="2026-03-01T09:00:00Z",
            provider="brave",
            query_id="carrier:maersk",
        )
        query = SearchQuery(
            query_id="carrier:maersk", text="x", kind=QueryKind.CARRIER, subject="Maersk"
        )

        text = build_extraction_input(
            result,
            query=query,
            event_types=event_types,
            corridors=load_corridors_config(config_dir).for_domain(SHIPPING),
            priority_geographies=profile.priority_geographies,
        )
        schema = json.dumps(schema_for_event_types(tuple(event_types.ids())), indent=2) + "\n"

        assert text == (GOLDEN / "shipping_extraction_input.txt").read_text(encoding="utf-8")
        assert json.loads(schema) == json.loads(
            (GOLDEN / "shipping_extraction_schema.json").read_text(encoding="utf-8")
        )

    def test_shipping_extraction_prompt_is_untouched(self, repo_root: Path) -> None:
        """Moved once, deliberately, by the Milestone 9A early-signal calibration
        (the shared "credible developing signals" rule), with the Shipping
        extraction baselines rerun against their accepted gates."""
        import hashlib

        digest = hashlib.sha256((repo_root / "prompts" / "shipping_extraction.md").read_bytes())

        assert digest.hexdigest() == (
            "c9567554d409253efaf20a4a1ec4eb5cff4563b4b153efd26849b202df229d4d"
        )

    def test_shipping_verification_input(self, config_dir: Path, repo_root: Path) -> None:
        case = load_verification_cases(
            repo_root / "evals" / "cases" / "shipping_verification_v2.jsonl"
        )[1]

        text = verification_context.build_input(
            case.packet(),
            event_types=load_event_types_config(config_dir),
            guidance=load_materiality_config(config_dir).for_domain(SHIPPING),
            domain_label=load_monitoring_domains_config(config_dir).get(SHIPPING).label,
        )

        assert text == (GOLDEN / "shipping_verification_input.txt").read_text(encoding="utf-8")
