"""The economic-zone registry (Milestone 5.5, ADR-0020): shipped universe and validation."""

from pathlib import Path
from typing import Any

import pytest

from daily_digest.config import (
    ConfigError,
    EconomicZonesConfig,
    load_carriers_config,
    load_competitors_config,
    load_economic_zones_config,
    load_sources_config,
)


@pytest.fixture
def zones(config_dir: Path) -> EconomicZonesConfig:
    return load_economic_zones_config(config_dir)


def _zone(name: str, *aliases: str, **fields: Any) -> dict[str, Any]:
    return {
        "name": name,
        "aliases": list(aliases),
        "country": "United Arab Emirates",
        "zone_type": "free_zone",
        "reason": "Test zone.",
    } | fields


class TestShippedZones:
    def test_a_compact_gcc_first_universe(self, zones: EconomicZonesConfig) -> None:
        countries = [z.country for z in zones.zones]

        assert len(zones.zones) == 20
        assert countries.count("United Arab Emirates") == 7
        assert countries.count("Saudi Arabia") == 6
        assert countries.count("Oman") == 4
        assert set(countries) - {"United Arab Emirates", "Saudi Arabia", "Oman"} == {
            "Qatar",
            "Bahrain",
            "Egypt",
        }

    def test_every_zone_says_why_it_is_here(self, zones: EconomicZonesConfig) -> None:
        for zone in zones.zones:
            assert len(zone.reason) > 40, zone.name

    def test_dp_world_and_its_closest_competitors_are_configured(
        self, zones: EconomicZonesConfig
    ) -> None:
        jafza = zones.find("Jafza")
        kezad = zones.find("KEZAD")

        assert jafza is not None and jafza.operator == "DP World"
        assert kezad is not None and kezad.operator == "AD Ports Group"

    @pytest.mark.parametrize(
        ("alias", "canonical"),
        [
            ("KEZAD", "Khalifa Economic Zones Abu Dhabi"),
            ("KEZAD Group", "Khalifa Economic Zones Abu Dhabi"),
            ("SEZAD", "Special Economic Zone at Duqm"),
            ("Duqm Special Economic Zone", "Special Economic Zone at Duqm"),
            ("DAFZA", "Dubai Airport Freezone"),
            ("SAIF Zone", "Sharjah Airport International Free Zone"),
            ("MODON", "Saudi Authority for Industrial Cities and Technology Zones"),
            ("Sohar Free Zone", "SOHAR Freezone"),
            ("jafza", "Jebel Ali Free Zone"),
        ],
    )
    def test_aliases_resolve_to_one_canonical_key(
        self, zones: EconomicZonesConfig, alias: str, canonical: str
    ) -> None:
        assert zones.canonical_key(alias) == canonical.casefold()
        assert zones.canonical_key(f" {alias} ") == canonical.casefold()

    def test_an_unconfigured_zone_is_casefolded(self, zones: EconomicZonesConfig) -> None:
        assert zones.find("Khazaen Economic City") is None
        assert zones.canonical_key("Khazaen Economic City") == "khazaen economic city"

    @pytest.mark.parametrize(
        "place", ["Jebel Ali", "Sohar", "Duqm", "Jazan", "Khalifa", "Salalah", "DIC"]
    )
    def test_a_bare_place_name_is_never_a_zone(
        self, zones: EconomicZonesConfig, place: str
    ) -> None:
        # "Jebel Ali" is a port as well as a free zone; a port story must never
        # be folded into the zone.
        assert zones.find(place) is None
        assert place.casefold() in {n.casefold() for n in zones.reserved_names}

    def test_a_sub_zone_is_not_its_parent(self, zones: EconomicZonesConfig) -> None:
        for sub_zone in ("ICAD", "Industrial City of Abu Dhabi", "Ras Bufontas", "Umm Alhoul"):
            assert zones.find(sub_zone) is None, sub_zone

    def test_every_official_domain_is_bare(self, zones: EconomicZonesConfig) -> None:
        assert "kezadgroup.com" in zones.official_domains()
        assert all("/" not in d and not d.startswith("www.") for d in zones.official_domains())

    def test_no_zone_name_is_a_competitor_or_carrier(self, config_dir: Path) -> None:
        # Otherwise the competitor-first key would silently swallow a zone.
        competitors = load_competitors_config(config_dir)
        carriers = load_carriers_config(config_dir)
        for zone in load_economic_zones_config(config_dir).zones:
            for name in zone.names():
                assert competitors.find(name) is None, name
                assert carriers.find(name) is None, name

    def test_a_zone_that_is_also_a_source_resolves_to_the_same_name(self, config_dir: Path) -> None:
        # Jafza and OPAZ are Government & Regulation sources too; consolidation
        # folds sources, so both lookups must agree on one canonical name.
        sources = load_sources_config(config_dir)
        shared = 0
        for zone in load_economic_zones_config(config_dir).zones:
            for name in zone.names():
                source = sources.find(name)
                if source is not None:
                    shared += 1
                    assert source.name == zone.name, name
        assert shared >= 2


class TestZoneValidation:
    def _load(self, tmp_path: Path, **data: Any) -> EconomicZonesConfig:
        import yaml

        (tmp_path / "economic_zones.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        return load_economic_zones_config(tmp_path)

    def test_an_alias_naming_two_zones_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not unique: KZ"):
            self._load(tmp_path, zones=[_zone("Zone One", "KZ"), _zone("Zone Two", "KZ")])

    def test_a_case_variant_of_its_own_alias_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not unique: Zone One"):
            self._load(tmp_path, zones=[_zone("Zone One", "ZONE ONE")])

    def test_a_reserved_place_name_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="reserved: Jebel Ali"):
            self._load(
                tmp_path,
                reserved_names=["Jebel Ali"],
                zones=[_zone("Jebel Ali Free Zone", "Jebel Ali")],
            )

    @pytest.mark.parametrize("alias", ["Free Zone", "Industrial City", "the Economic Zone"])
    def test_a_generic_alias_is_rejected(self, tmp_path: Path, alias: str) -> None:
        with pytest.raises(ConfigError, match="names a kind of zone"):
            self._load(tmp_path, zones=[_zone("Zone One", alias)])

    def test_a_url_is_not_an_official_domain(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="bare domains"):
            self._load(
                tmp_path, zones=[_zone("Zone One", official_domains=["https://zone.example"])]
            )

    def test_an_unknown_zone_type_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="zone_type"):
            self._load(tmp_path, zones=[_zone("Zone One", zone_type="theme_park")])

    def test_at_least_one_zone(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="at least one zone"):
            self._load(tmp_path, zones=[])

    def test_unknown_keys_are_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="tenants"):
            self._load(tmp_path, zones=[_zone("Zone One", tenants=["A"])])
