"""Macroeconomic & Trade Releases: registry, taxonomy, profile and contracts (Milestone 5.7).

Pins the curated indicator registry (``config/economic_indicators.yaml``), the
four release-stage event types, the domain's profile and query set, and the
release contracts that give a release story its identity: one indicator (which
fixes the geography) for one reference period (ADR-0024).
"""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from daily_digest.collection.queries import build_domain_queries
from daily_digest.config import (
    EconomicIndicatorsConfig,
    EventTypesConfig,
    load_app_config,
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_indicators_config,
    load_economic_zones_config,
    load_event_types_config,
    load_materiality_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.models.enums import (
    IntelligenceDomain,
    MonitoringDomain,
    QueryKind,
    ReleaseKind,
)
from daily_digest.models.release import (
    IndicatorFigure,
    IndicatorRelease,
    ReleaseIdentity,
    earlier_comparable,
    period_granularity,
    valid_reference_period,
)
from tests.factories import make_candidate, make_milestone, make_story

MT = MonitoringDomain.MACROECONOMICS_TRADE


def _issuer(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "id": "stats",
        "name": "Example Statistics Office",
        "official_domains": ["stats.example.gov"],
        "issuer_type": "statistics_office",
        "tier": "TIER_1",
        "source_type": "GOVERNMENT",
        "reason": "Test issuer.",
    }
    return fields | overrides


def _indicator(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "id": "example-gdp",
        "name": "Example GDP",
        "query": "Example GDP growth",
        "geography": "Example",
        "geography_level": "country",
        "periods": ["year", "quarter"],
        "measures": [{"id": "real-growth-yoy-pct", "label": "Real growth", "unit": "percent"}],
        "issuers": ["stats"],
        "release_kinds": ["ACTUAL"],
        "reason": "Test indicator.",
    }
    return fields | overrides


def _registry(**overrides: Any) -> EconomicIndicatorsConfig:
    fields: dict[str, Any] = {"issuers": [_issuer()], "indicators": [_indicator()]}
    return EconomicIndicatorsConfig.model_validate(fields | overrides)


# --- the shipped registry ------------------------------------------------------


class TestShippedRegistry:
    def test_loads_a_compact_curated_universe(self, config_dir: Path) -> None:
        registry = load_economic_indicators_config(config_dir)

        assert 15 <= len(registry.indicators) <= 25
        assert len(registry.indicators) == 20

    def test_covers_regional_country_and_emirate_levels(self, config_dir: Path) -> None:
        registry = load_economic_indicators_config(config_dir)
        by_level: dict[str, set[str]] = {
            level: set() for level in ("regional", "country", "emirate")
        }
        for indicator in registry.indicators:
            by_level[indicator.geography_level].add(indicator.geography)

        assert by_level["regional"] == {"GCC"}
        assert by_level["country"] == {
            "United Arab Emirates",
            "Saudi Arabia",
            "Oman",
            "Qatar",
            "Bahrain",
            "Kuwait",
        }
        assert by_level["emirate"] == {"Dubai", "Abu Dhabi"}

    def test_every_forecast_capable_indicator_names_a_forecaster(self, config_dir: Path) -> None:
        registry = load_economic_indicators_config(config_dir)
        forecasters = {"imf", "world-bank", "cbuae", "saudi-mof", "gccstat"}

        for indicator in registry.indicators:
            if ReleaseKind.FORECAST in indicator.release_kinds:
                assert forecasters & set(indicator.issuers), indicator.id

    def test_pmis_are_published_once_by_their_named_compiler(self, config_dir: Path) -> None:
        registry = load_economic_indicators_config(config_dir)
        pmis = [i for i in registry.indicators if i.id.endswith("-pmi")]

        assert {i.id for i in pmis} == {"uae-pmi", "dubai-pmi", "saudi-pmi", "qatar-pmi"}
        for indicator in pmis:
            assert indicator.release_kinds == (ReleaseKind.ACTUAL,)
            assert indicator.periods == ("month",)
            issuer = registry.issuer(indicator.issuers[0])
            assert issuer is not None and issuer.issuer_type == "survey_compiler"

    def test_no_commercial_forecaster_is_an_issuer(self, config_dir: Path) -> None:
        registry = load_economic_indicators_config(config_dir)
        names = " ".join(n.casefold() for issuer in registry.issuers for n in issuer.names())

        for commercial in ("oxford economics", "emirates nbd", "fitch", "goldman", "icaew"):
            assert commercial not in names

    def test_every_indicator_has_its_own_plain_query(self, config_dir: Path) -> None:
        registry = load_economic_indicators_config(config_dir)

        for indicator in registry.indicators:
            assert '"' not in indicator.query and " OR " not in indicator.query, indicator.id

    def test_measure_ids_encode_basis_and_unit(self, config_dir: Path) -> None:
        registry = load_economic_indicators_config(config_dir)
        gdp = registry.get("uae-gdp")
        assert gdp is not None

        assert gdp.measure("real-growth-yoy-pct") is not None
        assert gdp.measure("non-oil-real-growth-yoy-pct") is not None
        assert gdp.measure("headline-index") is None
        assert "real-growth-yoy-pct" in registry.measure_ids()

    def test_classify_finds_an_issuers_own_domain(self, config_dir: Path) -> None:
        registry = load_economic_indicators_config(config_dir)

        gastat = registry.classify("stats.gov.sa")
        assert gastat is not None and gastat.id == "gastat"
        assert registry.classify("example.com") is None


class TestRegistryValidation:
    def test_a_duplicate_issuer_id_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="duplicate issuer ids: stats"):
            _registry(issuers=[_issuer(), _issuer()])

    def test_a_duplicate_indicator_id_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="duplicate indicator ids: example-gdp"):
            _registry(indicators=[_indicator(), _indicator(name="Other GDP")])

    def test_an_unconfigured_issuer_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="unconfigured issuers: imf"):
            _registry(indicators=[_indicator(issuers=["stats", "imf"])])

    def test_two_indicators_may_not_share_a_name(self) -> None:
        with pytest.raises(ValidationError, match="not unique: Example GDP"):
            _registry(
                indicators=[_indicator(), _indicator(id="other-gdp", aliases=["Example GDP"])]
            )

    def test_a_repeated_measure_is_rejected(self) -> None:
        measure = {"id": "real-growth-yoy-pct", "label": "Real growth", "unit": "percent"}
        with pytest.raises(ValidationError, match="repeats a measure id"):
            _registry(indicators=[_indicator(measures=[measure, measure])])

    def test_an_issuer_domain_must_be_bare(self) -> None:
        with pytest.raises(ValidationError, match="bare domains"):
            _registry(issuers=[_issuer(official_domains=["https://stats.example.gov"])])

    def test_lookups_miss_cleanly(self) -> None:
        registry = _registry()

        assert registry.get("missing") is None
        assert registry.issuer("missing") is None


# --- the taxonomy ----------------------------------------------------------------


class TestReleaseTaxonomy:
    def test_four_types_one_per_stage_and_no_fallback(self, config_dir: Path) -> None:
        types = load_event_types_config(config_dir).for_domains(
            (IntelligenceDomain.MACROECONOMICS_TRADE,)
        )

        assert {d.id: d.release_kind for d in types.event_types} == {
            "INDICATOR_FORECAST": ReleaseKind.FORECAST,
            "INDICATOR_ESTIMATE": ReleaseKind.ESTIMATE,
            "INDICATOR_ACTUAL": ReleaseKind.ACTUAL,
            "INDICATOR_REVISION": ReleaseKind.REVISION,
        }
        assert types.fallback() is None
        definition = types.for_release_kind(ReleaseKind.REVISION)
        assert definition is not None and definition.id == "INDICATOR_REVISION"

    def test_no_other_type_carries_a_release_kind(self, config_dir: Path) -> None:
        others = [
            d
            for d in load_event_types_config(config_dir).event_types
            if d.domain is not IntelligenceDomain.MACROECONOMICS_TRADE
        ]

        assert others and all(d.release_kind is None for d in others)

    def test_a_revised_forecast_is_defined_as_a_forecast(self, config_dir: Path) -> None:
        types = load_event_types_config(config_dir)
        forecast, revision = types.get("INDICATOR_FORECAST"), types.get("INDICATOR_REVISION")
        assert forecast is not None and revision is not None

        assert "revised forecast" in (forecast.description or "")
        assert "A revised forecast is INDICATOR_FORECAST" in (revision.description or "")

    @pytest.mark.parametrize(
        ("definition", "message"),
        [
            (
                {"id": "A", "label": "A", "domain": "OCEAN_CARRIERS", "release_kind": "ACTUAL"},
                "release_kind is required on every MACROECONOMICS_TRADE type",
            ),
            (
                {"id": "A", "label": "A", "domain": "MACROECONOMICS_TRADE"},
                "release_kind is required on every MACROECONOMICS_TRADE type",
            ),
        ],
    )
    def test_a_release_kind_belongs_only_to_release_types(
        self, definition: dict[str, Any], message: str
    ) -> None:
        with pytest.raises(ValidationError, match=message):
            EventTypesConfig.model_validate({"event_types": [definition]})

    def test_one_type_per_release_kind(self) -> None:
        types = [
            {
                "id": f"T{i}",
                "label": "T",
                "domain": "MACROECONOMICS_TRADE",
                "release_kind": "ACTUAL",
            }
            for i in range(2)
        ]
        with pytest.raises(ValidationError, match="more than one event type for release kind"):
            EventTypesConfig.model_validate({"event_types": types})


# --- profile, materiality and queries ---------------------------------------------


class TestProfile:
    def test_the_domain_tracks_the_registry(self, config_dir: Path) -> None:
        domains = load_monitoring_domains_config(config_dir)
        registry = load_economic_indicators_config(config_dir)
        profile = domains.get(MT)

        assert profile.intelligence_domains == (IntelligenceDomain.MACROECONOMICS_TRADE,)
        assert profile.extraction_prompt == "macroeconomics_trade_extraction.md"
        assert profile.indicators_for(registry) is registry

    def test_no_other_domain_sees_the_registry(self, config_dir: Path) -> None:
        domains = load_monitoring_domains_config(config_dir)
        registry = load_economic_indicators_config(config_dir)

        for domain in MonitoringDomain:
            if domain is not MT:
                assert domains.get(domain).indicators_for(registry) is None, domain

    def test_materiality_makes_the_registry_the_threshold(self, config_dir: Path) -> None:
        guidance = load_materiality_config(config_dir).for_domain(MT)
        reportable = " ".join(guidance.normally_reportable)
        trackable = " ".join(guidance.normally_trackable)

        assert "whatever the size of the change" in reportable
        assert "UPDATE to that story" in trackable
        assert "different reference period" in trackable
        assert guidance.source_hierarchy[0].startswith("The issuer's own release")


def _queries(config_dir: Path, domain: MonitoringDomain, *, indicators: bool = True) -> Any:
    return build_domain_queries(
        domain,
        domains=load_monitoring_domains_config(config_dir),
        sources=load_sources_config(config_dir),
        carriers=load_carriers_config(config_dir),
        corridors=load_corridors_config(config_dir),
        competitors=load_competitors_config(config_dir),
        zones=load_economic_zones_config(config_dir),
        indicators=load_economic_indicators_config(config_dir) if indicators else None,
        max_queries=load_app_config(config_dir).collection.max_queries_per_run,
    )


class TestQueries:
    def test_sweeps_then_one_query_per_indicator_then_themes(self, config_dir: Path) -> None:
        queries = _queries(config_dir, MT)
        kinds = [q.kind for q in queries]

        assert len(queries) == 28
        assert kinds == (
            [QueryKind.MANDATORY_SOURCE] * 5 + [QueryKind.INDICATOR] * 20 + [QueryKind.THEMATIC] * 3
        )
        assert [q.subject for q in queries[:5]] == [
            "wam.ae",
            "mediaoffice.ae",
            "thenationalnews.com",
            "gulfnews.com",
            "spa.gov.sa",
        ]
        assert queries[5].query_id == "indicator:gcc-gdp"
        assert queries[5].text == "GCC GDP growth forecast"

    def test_no_combinatorial_expansion(self, config_dir: Path) -> None:
        queries = _queries(config_dir, MT)

        assert len({q.query_id for q in queries}) == len(queries)
        assert sum(1 for q in queries if q.kind is QueryKind.INDICATOR) == len(
            load_economic_indicators_config(config_dir).indicators
        )

    def test_without_the_registry_there_are_no_indicator_queries(self, config_dir: Path) -> None:
        queries = _queries(config_dir, MT, indicators=False)

        assert not any(q.kind is QueryKind.INDICATOR for q in queries)

    @pytest.mark.parametrize("domain", [d for d in MonitoringDomain if d is not MT])
    def test_no_other_domains_query_set_moves(
        self, config_dir: Path, domain: MonitoringDomain
    ) -> None:
        assert _queries(config_dir, domain) == _queries(config_dir, domain, indicators=False)


# --- the release contracts --------------------------------------------------------


class TestReferencePeriods:
    @pytest.mark.parametrize(
        ("period", "granularity"),
        [
            ("2026", "year"),
            ("2025/26", "fiscal_year"),
            ("2026-H1", "half"),
            ("2026-9M", "nine_months"),
            ("2026-Q2", "quarter"),
            ("2026-08", "month"),
        ],
    )
    def test_each_form_names_its_granularity(self, period: str, granularity: str) -> None:
        assert valid_reference_period(period)
        assert period_granularity(period) == granularity

    @pytest.mark.parametrize(
        "period", ["2026-Q5", "2026-13", "26", "Q2 2026", "2026-H3", "2025/27", "2026-8"]
    )
    def test_malformed_periods_are_invalid(self, period: str) -> None:
        assert not valid_reference_period(period)

    def test_granularity_of_an_invalid_period_raises(self) -> None:
        with pytest.raises(ValueError, match="not a reference period"):
            period_granularity("August 2026")

    @pytest.mark.parametrize(
        ("previous", "current", "expected"),
        [
            ("2026-07", "2026-08", True),
            ("2025-Q2", "2026-Q2", True),
            ("2025-H1", "2026-H1", True),
            ("2024/25", "2025/26", True),
            ("2025", "2026-Q2", False),
            ("2026-08", "2026-08", False),
            ("2026-09", "2026-08", False),
            ("bad", "2026-08", False),
        ],
    )
    def test_earlier_comparable(self, previous: str, current: str, expected: bool) -> None:
        assert earlier_comparable(previous, current) is expected


def _release(**overrides: Any) -> IndicatorRelease:
    fields: dict[str, Any] = {
        "indicator_id": "uae-gdp",
        "reference_period": "2026-Q1",
        "kind": ReleaseKind.ACTUAL,
        "issuer_id": "fcsc",
        "figures": [{"measure": "real-growth-yoy-pct", "value": 3.0}],
    }
    return IndicatorRelease.model_validate(fields | overrides)


class TestReleaseContracts:
    def test_identity_is_indicator_and_period(self) -> None:
        release = _release()

        assert release.identity == ReleaseIdentity(
            indicator_id="uae-gdp", reference_period="2026-Q1"
        )
        assert release.identity.key == "uae-gdp|2026-Q1"
        assert release.identity != _release(reference_period="2026-Q2").identity
        assert release.identity != _release(reference_period="2026").identity

    def test_a_previous_period_needs_a_previous_value(self) -> None:
        with pytest.raises(ValidationError, match="previous_value is not"):
            IndicatorFigure(measure="headline-index", value=55.3, previous_period="2026-07")

    def test_a_previous_period_must_be_an_earlier_period_of_the_same_kind(self) -> None:
        figure = {
            "measure": "real-growth-yoy-pct",
            "value": 3.0,
            "previous_value": 3.8,
            "previous_period": "2025",
        }
        with pytest.raises(ValidationError, match="not an earlier quarter"):
            _release(figures=[figure])

    def test_a_measure_is_stated_once(self) -> None:
        figure = {"measure": "real-growth-yoy-pct", "value": 3.0}
        with pytest.raises(ValidationError, match="more than once"):
            _release(figures=[figure, figure])

    @pytest.mark.parametrize("period", ["2025/27", "2026-Q9"])
    def test_an_invalid_period_is_rejected(self, period: str) -> None:
        with pytest.raises(ValidationError):
            _release(reference_period=period)
        with pytest.raises(ValidationError):
            ReleaseIdentity(indicator_id="uae-gdp", reference_period=period)

    def test_figure_lookup(self) -> None:
        release = _release()

        assert release.figure("real-growth-yoy-pct") is not None
        assert release.figure("headline-index") is None


class TestSerialisation:
    def test_records_without_a_release_are_unchanged(self) -> None:
        candidate = make_candidate()
        story = make_story(milestones=(make_milestone(),))

        assert "release" not in candidate.model_dump_json()
        assert "release" not in story.model_dump_json()
        assert "release_identity" not in story.model_dump()

    def test_release_fields_round_trip(self) -> None:
        release = _release()
        milestone = make_milestone(release=release)
        story = make_story(release_identity=release.identity, milestones=(milestone,))
        candidate = make_candidate(release=release)

        assert type(story).model_validate_json(story.model_dump_json()) == story
        assert type(candidate).model_validate_json(candidate.model_dump_json()) == candidate
        assert '"release_identity"' in story.model_dump_json()

    def test_a_story_refuses_another_periods_stage(self) -> None:
        other = _release(reference_period="2026-Q2")
        with pytest.raises(ValidationError, match="not of this story's release"):
            make_story(
                release_identity=_release().identity,
                milestones=(make_milestone(release=other),),
            )

    def test_a_non_release_story_refuses_a_release_stage(self) -> None:
        with pytest.raises(ValidationError, match="not of this story's release"):
            make_story(milestones=(make_milestone(release=_release()),))
