"""The competitor universe (config/competitors.yaml, Milestone 5.3).

Competitors are to Competitors & Infrastructure what carriers are to Shipping:
queries, a primary-source domain, and deterministic identity. These tests pin
the identity rules - aliases resolve to one canonical name, never to two
companies, and never by asking a model.
"""

from pathlib import Path
from typing import Any

import pytest

from daily_digest.config import (
    Competitor,
    CompetitorsConfig,
    ConfigError,
    load_competitors_config,
)
from daily_digest.models.enums import MonitoringDomain


def _competitor(name: str, **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "name": name,
        "official_domains": [f"{name.lower().replace(' ', '')}.com"],
        "headquarters": "United Arab Emirates",
        "reason": "A test competitor.",
        "monitored_by": ["COMPETITORS_INFRASTRUCTURE"],
    }
    return fields | overrides


def _config(*competitors: dict[str, Any]) -> CompetitorsConfig:
    return CompetitorsConfig.model_validate({"competitors": list(competitors)})


AD_PORTS = _competitor(
    "AD Ports Group",
    aliases=["AD Ports", "Abu Dhabi Ports"],
    official_domains=["adportsgroup.com", "adports.ae"],
)


class TestShippedUniverse:
    def test_real_file_loads(self, config_dir: Path) -> None:
        config = load_competitors_config(config_dir)

        assert len(config.competitors) == 20
        assert len(config.for_domain(MonitoringDomain.COMPETITORS_INFRASTRUCTURE).competitors) == 13
        assert len(config.for_domain(MonitoringDomain.LOGISTICS).competitors) == 9

    def test_the_priority_competitors_are_configured(self, config_dir: Path) -> None:
        names = {c.name for c in load_competitors_config(config_dir).competitors}

        assert {
            "AD Ports Group",
            "PSA International",
            "Hutchison Ports",
            "ICTSI",
            "APM Terminals",
            "Terminal Investment Limited",
            "COSCO Shipping Ports",
            "China Merchants Port",
            "Saudi Global Ports",
            "Red Sea Gateway Terminal",
        } <= names

    def test_every_competitor_says_why_it_is_here(self, config_dir: Path) -> None:
        for competitor in load_competitors_config(config_dir).competitors:
            assert len(competitor.reason.split()) >= 5, competitor.name

    def test_the_verified_ad_ports_domains(self, config_dir: Path) -> None:
        ad_ports = load_competitors_config(config_dir).find("AD Ports")

        assert ad_ports is not None
        assert ad_ports.official_domains == ("adportsgroup.com", "adports.ae")

    def test_a_missing_file_is_a_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not found"):
            load_competitors_config(tmp_path)


class TestValidation:
    def test_empty_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one competitor"):
            _config()

    def test_an_alias_naming_two_companies_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="not unique: PSA"):
            _config(
                _competitor("PSA International", aliases=["PSA"]),
                _competitor("Port Services Authority", aliases=["PSA"]),
            )

    def test_an_alias_equal_to_another_companys_name_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="not unique: gulftainer"):
            _config(_competitor("Gulftainer"), _competitor("Other", aliases=["gulftainer"]))

    def test_a_case_only_duplicate_within_one_company_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="not unique: Terminal Investment Limited"):
            _config(_competitor("Terminal Investment Limited", aliases=["TiL", "TIL"]))

    def test_official_domains_must_be_bare(self) -> None:
        with pytest.raises(ValueError, match="bare domains"):
            _config(_competitor("X", official_domains=["https://x.com/news"]))

    def test_a_competitor_needs_a_domain_and_a_reason(self) -> None:
        with pytest.raises(ValueError):
            Competitor.model_validate(_competitor("X", official_domains=[]))
        with pytest.raises(ValueError):
            Competitor.model_validate(_competitor("X", reason=""))

    def test_unknown_keys_fail_loudly(self) -> None:
        with pytest.raises(ValueError):
            _config(_competitor("X", website="x.com"))


class TestIdentity:
    def test_every_alias_finds_the_same_competitor(self) -> None:
        config = _config(AD_PORTS)

        found = {config.find(name) for name in ("AD Ports Group", "AD Ports", "abu dhabi ports")}

        assert len(found) == 1
        assert next(iter(found)) is config.competitors[0]

    def test_alias_matching_is_exact_not_partial(self) -> None:
        config = _config(AD_PORTS)

        assert config.find("AD Ports Group Logistics") is None
        assert config.find("Ports") is None

    def test_canonical_key_resolves_aliases_to_the_canonical_name(self) -> None:
        config = _config(AD_PORTS)

        keys = {config.canonical_key(n) for n in ("AD Ports", "Abu Dhabi Ports", "AD PORTS GROUP")}

        assert keys == {"ad ports group"}

    def test_an_unconfigured_entity_is_only_casefolded(self) -> None:
        config = _config(AD_PORTS)

        assert config.canonical_key("Khalifa Port") == "khalifa port"
        assert config.canonical_key("Mawani") == "mawani"

    def test_names_lead_with_the_canonical_name(self) -> None:
        competitor = _config(AD_PORTS).competitors[0]

        assert competitor.names() == ("AD Ports Group", "AD Ports", "Abu Dhabi Ports")

    def test_official_domains_cover_every_competitor(self) -> None:
        config = _config(AD_PORTS, _competitor("Gulftainer"))

        assert config.official_domains() == {"adportsgroup.com", "adports.ae", "gulftainer.com"}
