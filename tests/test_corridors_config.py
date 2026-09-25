"""The corridor registry: deterministic identity, scoped per domain (Milestone 5.4).

``config/corridors.yaml`` serves Shipping & Maritime's lane queries and Trade
Corridors' corridor identities (ADR-0018). These tests pin that aliases
resolve to one canonical corridor, that an alias naming two corridors is a
configuration error, and that the corridors every other domain sees did not
move when Trade Corridors' corridors were added.
"""

from pathlib import Path
from typing import Any

import pytest

from daily_digest.config import CorridorsConfig, load_corridors_config
from daily_digest.models import MonitoringDomain

TC = MonitoringDomain.TRADE_CORRIDORS
MARITIME_LANES = ["Gulf-North Europe", "Gulf-Indian Subcontinent", "Red Sea-Suez"]


def _corridor(name: str, **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {"name": name, "reason": "r", "monitored_by": ["TRADE_CORRIDORS"]}
    return fields | overrides


@pytest.fixture
def corridors(config_dir: Path) -> CorridorsConfig:
    return load_corridors_config(config_dir)


class TestShippedCorridors:
    def test_trade_corridors_monitors_a_compact_set(self, corridors: CorridorsConfig) -> None:
        names = [c.name for c in corridors.for_domain(TC).corridors]

        assert names == [
            "India-Middle East-Europe Economic Corridor",
            "Middle Corridor",
            "Iraq Development Road",
            "GCC Railway",
            "Hafeet Rail",
            "UAE National Rail Network",
            "Saudi Landbridge",
            "Berbera Corridor",
        ]

    @pytest.mark.parametrize(
        "domain",
        [
            MonitoringDomain.SHIPPING_MARITIME,
            MonitoringDomain.GOVERNMENT_REGULATION,
            MonitoringDomain.COMPETITORS_INFRASTRUCTURE,
        ],
    )
    def test_every_other_domain_still_sees_only_the_maritime_lanes(
        self, corridors: CorridorsConfig, domain: MonitoringDomain
    ) -> None:
        # Their extraction context lists these names; adding Trade Corridors
        # must not move it (the Shipping golden input pins the same line).
        assert [c.name for c in corridors.for_domain(domain).corridors] == MARITIME_LANES

    def test_the_maritime_lanes_are_not_trade_corridors_targets(
        self, corridors: CorridorsConfig
    ) -> None:
        tc = {c.name for c in corridors.for_domain(TC).corridors}

        assert not tc & set(MARITIME_LANES)

    def test_every_corridor_has_a_reason_and_trade_corridors_ones_have_geographies(
        self, corridors: CorridorsConfig
    ) -> None:
        for corridor in corridors.corridors:
            assert corridor.reason
        for corridor in corridors.for_domain(TC).corridors:
            assert corridor.geographies, corridor.name
            assert corridor.modes, corridor.name

    @pytest.mark.parametrize(
        ("alias", "canonical"),
        [
            ("Middle Corridor", "Middle Corridor"),
            ("TITR", "Middle Corridor"),
            ("Trans-Caspian International Transport Route", "Middle Corridor"),
            ("trans-caspian route", "Middle Corridor"),
            ("Development Road", "Iraq Development Road"),
            ("Iraq-Türkiye Development Road", "Iraq Development Road"),
            ("Iraq-Turkey Development Road", "Iraq Development Road"),
            ("IMEC", "India-Middle East-Europe Economic Corridor"),
            ("GCC Rail", "GCC Railway"),
            ("Oman-Etihad Rail", "Hafeet Rail"),
            ("Etihad Rail network", "UAE National Rail Network"),
            ("Saudi Land Bridge", "Saudi Landbridge"),
            ("Berbera-Ethiopia corridor", "Berbera Corridor"),
        ],
    )
    def test_aliases_resolve_to_one_canonical_corridor(
        self, corridors: CorridorsConfig, alias: str, canonical: str
    ) -> None:
        assert corridors.canonical_key(alias) == canonical.casefold()
        assert corridors.canonical_key(f"  {alias.upper()} ") == canonical.casefold()

    @pytest.mark.parametrize(
        "text",
        [
            "Trans-Caspian International Transport Route (TITR)",
            "Middle Corridor (TITR)",
            "Trans-Caspian route (Middle Corridor)",
        ],
    )
    def test_a_name_with_a_parenthesised_alias_resolves(
        self, corridors: CorridorsConfig, text: str
    ) -> None:
        # Seen in the Milestone 5.4 extraction run: sources write "Name (ACRONYM)".
        assert corridors.canonical_key(text) == "middle corridor"

    def test_an_alias_in_parentheses_does_not_resolve_an_unknown_name(
        self, corridors: CorridorsConfig
    ) -> None:
        # Both parts must name the corridor (ADR-0022); before Milestone 5.6.1
        # one known part was enough.
        assert corridors.find("Unconfigured wording (TITR)") is None
        assert corridors.canonical_key("Unconfigured wording (TITR)") == (
            "unconfigured wording (titr)"
        )

    def test_parentheses_naming_two_corridors_resolve_to_neither(
        self, corridors: CorridorsConfig
    ) -> None:
        assert corridors.find("Middle Corridor (IMEC)") is None
        assert corridors.canonical_key("Middle Corridor (IMEC)") == "middle corridor (imec)"

    def test_parentheses_naming_no_corridor_are_just_casefolded(
        self, corridors: CorridorsConfig
    ) -> None:
        assert corridors.find("Lobito Corridor (Angola)") is None

    def test_an_unconfigured_corridor_is_compared_by_its_own_name(
        self, corridors: CorridorsConfig
    ) -> None:
        assert corridors.find("Lobito Corridor") is None
        assert corridors.canonical_key("Lobito Corridor") == "lobito corridor"

    def test_a_maritime_lane_keeps_its_casefolded_name(self, corridors: CorridorsConfig) -> None:
        # No lane has an alias, so Shipping's corridor comparisons are exactly
        # the casefold comparisons they were before Milestone 5.4.
        for name in MARITIME_LANES:
            assert corridors.canonical_key(name) == name.casefold()
            lane = corridors.find(name)
            assert lane is not None
            assert lane.aliases == ()

    def test_a_country_or_operator_is_not_a_corridor(self, corridors: CorridorsConfig) -> None:
        # Same geography or same operator is never the same corridor.
        for text in ("Iraq", "Türkiye", "Etihad Rail", "Saudi Arabia", "Oman", "Kazakhstan"):
            assert corridors.find(text) is None, text


class TestCorridorValidation:
    def test_an_alias_naming_two_corridors_is_rejected(self) -> None:
        with pytest.raises(ValueError, match=r"(?i)not unique: development road"):
            CorridorsConfig.model_validate(
                {
                    "corridors": [
                        _corridor("Iraq Development Road", aliases=["Development Road"]),
                        _corridor("Other Road", aliases=["development road"]),
                    ]
                }
            )

    def test_an_alias_equal_to_another_corridors_name_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="not unique"):
            CorridorsConfig.model_validate(
                {"corridors": [_corridor("A"), _corridor("B", aliases=["a"])]}
            )

    def test_a_repeated_alias_within_one_corridor_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="not unique: A"):
            CorridorsConfig.model_validate({"corridors": [_corridor("A", aliases=["X", "x"])]})

    def test_monitored_by_is_required_and_non_empty(self) -> None:
        with pytest.raises(ValueError, match="monitored_by"):
            CorridorsConfig.model_validate({"corridors": [_corridor("A", monitored_by=[])]})

    def test_a_reason_is_required(self) -> None:
        fields = _corridor("A")
        del fields["reason"]

        with pytest.raises(ValueError, match="reason"):
            CorridorsConfig.model_validate({"corridors": [fields]})

    def test_a_shipping_lane_needs_terms(self) -> None:
        with pytest.raises(ValueError, match="monitored by Shipping and needs terms"):
            CorridorsConfig.model_validate(
                {"corridors": [_corridor("A", monitored_by=["SHIPPING_MARITIME"])]}
            )

    def test_a_trade_corridor_needs_no_terms(self) -> None:
        config = CorridorsConfig.model_validate({"corridors": [_corridor("A")]})

        assert config.corridors[0].terms == ()

    def test_an_unknown_mode_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="modes"):
            CorridorsConfig.model_validate({"corridors": [_corridor("A", modes=["air"])]})

    def test_for_domain_keeps_file_order(self) -> None:
        config = CorridorsConfig.model_validate(
            {
                "corridors": [
                    _corridor("A"),
                    _corridor("B", monitored_by=["GOVERNMENT_REGULATION"]),
                    _corridor("C", monitored_by=["GOVERNMENT_REGULATION", "TRADE_CORRIDORS"]),
                ]
            }
        )

        assert [c.name for c in config.for_domain(TC).corridors] == ["A", "C"]
