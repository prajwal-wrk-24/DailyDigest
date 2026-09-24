"""Shipping configuration: the shipped files and their validation."""

from pathlib import Path

import pytest

from daily_digest.config import (
    CarriersConfig,
    CollectionConfig,
    ConfigError,
    CorridorsConfig,
    SourcesConfig,
    load_app_config,
    load_carriers_config,
    load_corridors_config,
    load_sources_config,
)
from daily_digest.models import MonitoringDomain, SourceTier, SourceType

BRIEF_MANDATORY_DOMAINS = {"wam.ae", "mediaoffice.ae", "thenationalnews.com", "gulfnews.com"}


class TestShippedSources:
    def test_real_file_loads(self, config_dir: Path) -> None:
        assert len(load_sources_config(config_dir).mandatory) == 24

    def test_covers_the_four_sources_the_brief_names(self, config_dir: Path) -> None:
        assert set(load_sources_config(config_dir).domains()) >= BRIEF_MANDATORY_DOMAINS

    def test_the_brief_sources_are_checked_by_every_domain(self, config_dir: Path) -> None:
        sources = load_sources_config(config_dir)

        for domain in MonitoringDomain:
            assert set(sources.for_domain(domain).domains()) >= BRIEF_MANDATORY_DOMAINS

    def test_shipping_still_checks_exactly_the_four_brief_sources(self, config_dir: Path) -> None:
        # Milestone 5 must not change Shipping & Maritime's coverage.
        shipping = load_sources_config(config_dir).for_domain(MonitoringDomain.SHIPPING_MARITIME)

        assert shipping.domains() == (
            "wam.ae",
            "mediaoffice.ae",
            "thenationalnews.com",
            "gulfnews.com",
        )

    def test_government_sources_are_tier_one(self, config_dir: Path) -> None:
        sources = load_sources_config(config_dir)

        government = [s for s in sources.mandatory if s.source_type is SourceType.GOVERNMENT]
        assert government
        assert all(s.tier is SourceTier.TIER_1 for s in government)


class TestShippedCarriersAndCorridors:
    def test_carriers_load(self, config_dir: Path) -> None:
        names = [c.name for c in load_carriers_config(config_dir).carriers]

        assert "Maersk" in names
        assert len(names) == 5

    def test_carrier_aliases_are_available_for_later_matching(self, config_dir: Path) -> None:
        maersk = next(c for c in load_carriers_config(config_dir).carriers if c.name == "Maersk")

        assert "A.P. Moller-Maersk" in maersk.aliases

    def test_shipping_lanes_load_with_terms(self, config_dir: Path) -> None:
        corridors = (
            load_corridors_config(config_dir)
            .for_domain(MonitoringDomain.SHIPPING_MARITIME)
            .corridors
        )

        assert [c.name for c in corridors] == [
            "Gulf-North Europe",
            "Gulf-Indian Subcontinent",
            "Red Sea-Suez",
        ]
        assert all(c.terms for c in corridors)


class TestCollectionCaps:
    def test_real_app_config_has_collection_caps(self, config_dir: Path) -> None:
        collection = load_app_config(config_dir).collection

        assert collection.max_queries_per_run == 30
        assert collection.max_results_per_query == 10
        assert collection.freshness_days == 7

    def test_defaults_apply_when_the_block_is_absent(self) -> None:
        from daily_digest.config import AppConfig

        assert AppConfig.model_validate({"environment": "ci"}).collection.max_retry_attempts == 3

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("max_queries_per_run", 0),
            ("max_queries_per_run", 500),
            ("max_results_per_query", 0),
            ("max_retry_attempts", 0),
            ("request_timeout_seconds", 0.0),
            ("freshness_days", 0),
        ],
    )
    def test_out_of_range_values_rejected(self, field: str, value: object) -> None:
        with pytest.raises(ValueError, match=field):
            CollectionConfig.model_validate({field: value})

    def test_unknown_key_rejected(self) -> None:
        with pytest.raises(ValueError, match="parallelism"):
            CollectionConfig.model_validate({"parallelism": 8})


class TestSourcesValidation:
    def test_empty_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one mandatory source"):
            SourcesConfig.model_validate({"mandatory": []})

    def test_duplicate_domains_rejected(self) -> None:
        with pytest.raises(ValueError, match=r"duplicate mandatory source domains: wam\.ae"):
            SourcesConfig.model_validate(
                {
                    "mandatory": [
                        {
                            "name": "A",
                            "domain": "wam.ae",
                            "tier": "TIER_1",
                            "source_type": "GOVERNMENT",
                            "monitored_by": ["SHIPPING_MARITIME"],
                        },
                        {
                            "name": "B",
                            "domain": "wam.ae",
                            "tier": "TIER_1",
                            "source_type": "GOVERNMENT",
                            "monitored_by": ["SHIPPING_MARITIME"],
                        },
                    ]
                }
            )

    @pytest.mark.parametrize("domain", ["https://wam.ae", "wam", "WAM.AE", "wam.ae/news"])
    def test_malformed_domains_rejected(self, domain: str) -> None:
        # A domain here goes straight into a site: query; a URL would silently
        # produce a query that matches nothing.
        with pytest.raises(ValueError, match="domain"):
            SourcesConfig.model_validate(
                {
                    "mandatory": [
                        {
                            "name": "X",
                            "domain": domain,
                            "tier": "TIER_1",
                            "source_type": "GOVERNMENT",
                            "monitored_by": ["SHIPPING_MARITIME"],
                        }
                    ]
                }
            )

    def test_unknown_tier_rejected(self) -> None:
        with pytest.raises(ValueError, match="tier"):
            SourcesConfig.model_validate(
                {
                    "mandatory": [
                        {
                            "name": "X",
                            "domain": "x.ae",
                            "tier": "TIER_9",
                            "source_type": "GOVERNMENT",
                            "monitored_by": ["SHIPPING_MARITIME"],
                        }
                    ]
                }
            )

    def test_missing_file_raises_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not found"):
            load_sources_config(tmp_path)


class TestCarriersValidation:
    def test_empty_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one carrier"):
            CarriersConfig.model_validate({"carriers": []})

    def test_duplicate_names_rejected(self) -> None:
        with pytest.raises(ValueError, match="duplicate carrier names: Maersk"):
            CarriersConfig.model_validate({"carriers": [{"name": "Maersk"}, {"name": "Maersk"}]})

    def test_blank_name_rejected(self) -> None:
        with pytest.raises(ValueError, match="name"):
            CarriersConfig.model_validate({"carriers": [{"name": ""}]})

    def test_missing_file_raises_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not found"):
            load_carriers_config(tmp_path)


class TestCorridorsValidation:
    def test_empty_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one corridor"):
            CorridorsConfig.model_validate({"corridors": []})

    def test_corridor_without_terms_rejected(self) -> None:
        with pytest.raises(ValueError, match="terms"):
            CorridorsConfig.model_validate(
                {
                    "corridors": [
                        {
                            "name": "X",
                            "terms": [],
                            "reason": "r",
                            "monitored_by": ["SHIPPING_MARITIME"],
                        }
                    ]
                }
            )

    def test_duplicate_names_rejected(self) -> None:
        with pytest.raises(ValueError, match="duplicate corridor names"):
            CorridorsConfig.model_validate(
                {
                    "corridors": [
                        {"name": "X", "reason": "r", "monitored_by": ["TRADE_CORRIDORS"]},
                        {"name": "X", "reason": "r", "monitored_by": ["TRADE_CORRIDORS"]},
                    ]
                }
            )

    def test_missing_file_raises_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not found"):
            load_corridors_config(tmp_path)


class TestSecretsStayOutOfYaml:
    @pytest.mark.parametrize(
        "filename", ["app.yaml", "sources.yaml", "carriers.yaml", "corridors.yaml", "models.yaml"]
    )
    def test_no_config_file_mentions_an_api_key(self, config_dir: Path, filename: str) -> None:
        # Credentials live in the environment only. A key committed here
        # would be published to everyone with repository access.
        text = (config_dir / filename).read_text(encoding="utf-8").casefold()

        assert "api_key" not in text
        assert "subscription-token" not in text
