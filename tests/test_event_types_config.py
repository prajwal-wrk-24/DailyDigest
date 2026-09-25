"""The configured event-type taxonomy and its registry behaviour."""

from pathlib import Path

import pytest

from daily_digest.config import (
    ConfigError,
    EventTypesConfig,
    load_event_types_config,
    load_monitoring_domains_config,
)
from daily_digest.models import IntelligenceDomain, MonitoringDomain

SHIPPING_DOMAINS = (
    IntelligenceDomain.OCEAN_CARRIERS,
    IntelligenceDomain.FREIGHT_SHIPPING_MARKETS,
)
SHIPPING_TYPES = [
    "SERVICE_LAUNCH",
    "SERVICE_SUSPENSION",
    "PORT_CALL_CHANGE",
    "SERVICE_ROTATION_CHANGE",
    "ALLIANCE_CHANGE",
    "VESSEL_SHARING_AGREEMENT",
    "SURCHARGE_CHANGE",
    "INSURANCE_CHANGE",
    "FLEET_ORDER",
    "FLEET_DELIVERY",
    "CAPACITY_DEPLOYMENT",
    "BLANK_SAILING",
    "ROUTE_DISRUPTION",
    "PORT_CONGESTION",
    "OPERATING_RESTRICTION",
    "OTHER_SHIPPING_EVENT",
]
GOVERNMENT_REGULATION_TYPES = [
    "REGULATION_PROPOSED",
    "REGULATION_ADOPTED",
    "REGULATION_EFFECTIVE",
    "IMPLEMENTATION_TIMELINE_CHANGE",
    "SANCTIONS_CHANGE",
    "TRADE_AGREEMENT",
    "INCENTIVE_PROGRAMME",
    "OTHER_REGULATORY_DEVELOPMENT",
]

_VALID = {
    "event_types": [{"id": "SERVICE_LAUNCH", "label": "Service Launch", "domain": "OCEAN_CARRIERS"}]
}


class TestShippedTaxonomy:
    def test_real_file_loads(self, config_dir: Path) -> None:
        config = load_event_types_config(config_dir)

        assert len(config.event_types) == 64

    def test_shipping_taxonomy_is_unchanged_by_milestone_5(self, config_dir: Path) -> None:
        shipping = load_event_types_config(config_dir).for_domains(SHIPPING_DOMAINS)

        assert [d.id for d in shipping.event_types] == SHIPPING_TYPES

    def test_covers_the_shipping_events_milestones_2_to_4_need(self, config_dir: Path) -> None:
        ids = load_event_types_config(config_dir).ids()

        assert {
            "SERVICE_LAUNCH",
            "SERVICE_SUSPENSION",
            "PORT_CALL_CHANGE",
            "BLANK_SAILING",
            "SURCHARGE_CHANGE",
            "ALLIANCE_CHANGE",
        } <= ids

    def test_includes_one_controlled_fallback(self, config_dir: Path) -> None:
        assert load_event_types_config(config_dir).is_known("OTHER_SHIPPING_EVENT")

    def test_scoped_to_the_domains_built_so_far(self, config_dir: Path) -> None:
        # Other domains get their types when they enter Milestone 5.
        domains = {d.domain for d in load_event_types_config(config_dir).event_types}

        assert domains == {
            IntelligenceDomain.OCEAN_CARRIERS,
            IntelligenceDomain.FREIGHT_SHIPPING_MARKETS,
            IntelligenceDomain.GOVERNMENT_REGULATION,
            IntelligenceDomain.PORTS_TERMINALS,
            IntelligenceDomain.TRADE_CORRIDORS,
            IntelligenceDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES,
            IntelligenceDomain.LOGISTICS,
            IntelligenceDomain.MACROECONOMICS_TRADE,
        }

    def test_no_lifecycle_or_format_types_leaked_in(self, config_dir: Path) -> None:
        # NEW/UPDATE are verification decisions, not event types.
        ids = load_event_types_config(config_dir).ids()

        assert not ids & {"NEW", "UPDATE", "ANNOUNCEMENT", "NEWS"}

    @pytest.mark.parametrize(
        ("domains", "expected"),
        [
            (SHIPPING_DOMAINS, "OTHER_SHIPPING_EVENT"),
            ((IntelligenceDomain.GOVERNMENT_REGULATION,), "OTHER_REGULATORY_DEVELOPMENT"),
        ],
    )
    def test_each_monitoring_domain_has_exactly_one_fallback(
        self, config_dir: Path, domains: tuple[IntelligenceDomain, ...], expected: str
    ) -> None:
        subset = load_event_types_config(config_dir).for_domains(domains)

        fallback = subset.fallback()
        assert fallback is not None
        assert fallback.id == expected
        assert sum(1 for d in subset.event_types if d.is_fallback) == 1

    def test_every_monitoring_domain_subset_has_one_fallback(self, config_dir: Path) -> None:
        # The extractor substitutes its own domain's catch-all, so every
        # configured monitoring domain must have exactly one among its types.
        event_types = load_event_types_config(config_dir)
        domains = load_monitoring_domains_config(config_dir)

        for domain in MonitoringDomain:
            subset = event_types.for_domains(domains.get(domain).intelligence_domains)
            fallbacks = sum(1 for d in subset.event_types if d.is_fallback)
            # Macroeconomic & Trade Releases' four types are the four closed
            # release stages, with nothing to fall back to (ADR-0024).
            expected = 0 if domain is MonitoringDomain.MACROECONOMICS_TRADE else 1
            assert fallbacks == expected, domain

    def test_every_shipped_type_has_a_description(self, config_dir: Path) -> None:
        # Milestone 3.1: descriptions are what let extraction distinguish
        # adjacent event types - every shipped type should carry one, not
        # just the four the calibration named explicitly.
        config = load_event_types_config(config_dir)

        assert all(d.description for d in config.event_types)

    def test_overlapping_types_are_distinguished_by_description(self, config_dir: Path) -> None:
        config = load_event_types_config(config_dir)

        suspension = config.get("SERVICE_SUSPENSION")
        rotation = config.get("SERVICE_ROTATION_CHANGE")
        disruption = config.get("ROUTE_DISRUPTION")
        alliance = config.get("ALLIANCE_CHANGE")
        assert suspension is not None
        assert rotation is not None
        assert disruption is not None
        assert alliance is not None

        # A carrier's own suspension decision is distinguished from a
        # corridor-wide disruption it might be responding to.
        assert suspension.description is not None
        assert "carrier" in suspension.description.lower()
        assert disruption.description is not None
        assert (
            "corridor" in disruption.description.lower()
            or "route" in disruption.description.lower()
        )

        # An alliance's own network redesign is distinguished from a single
        # carrier's own rotation tweak, even when expressed via loops.
        assert alliance.description is not None
        assert "loop" in alliance.description.lower() or "rotation" in alliance.description.lower()
        assert rotation.description is not None


class TestGovernmentRegulationTaxonomy:
    """Milestone 5 (ADR-0015): typed by the kind of government action."""

    def test_the_government_regulation_types(self, config_dir: Path) -> None:
        subset = load_event_types_config(config_dir).for_domains(
            (IntelligenceDomain.GOVERNMENT_REGULATION,)
        )

        assert [d.id for d in subset.event_types] == GOVERNMENT_REGULATION_TYPES

    def test_no_vague_or_subject_only_types(self, config_dir: Path) -> None:
        # A news-shaped or subject-only type would overlap the stage types and
        # make one article fit two of them.
        ids = load_event_types_config(config_dir).ids()

        assert not ids & {
            "GOVERNMENT_NEWS",
            "REGULATION_ANNOUNCEMENT",
            "CUSTOMS_RULE_CHANGE",
            "FREE_ZONE_POLICY_CHANGE",
        }

    def test_date_semantics_live_in_the_descriptions(self, config_dir: Path) -> None:
        # The type names which date is the event date; the description says so.
        config = load_event_types_config(config_dir)

        adopted = config.get("REGULATION_ADOPTED")
        effective = config.get("REGULATION_EFFECTIVE")
        timeline = config.get("IMPLEMENTATION_TIMELINE_CHANGE")
        assert adopted is not None and adopted.description is not None
        assert effective is not None and effective.description is not None
        assert timeline is not None and timeline.description is not None
        assert "never its future effective date" in adopted.description
        assert "the date it takes effect" in effective.description
        assert "not the new deadline" in timeline.description

    def test_precedence_rules_are_stated(self, config_dir: Path) -> None:
        config = load_event_types_config(config_dir)

        sanctions = config.get("SANCTIONS_CHANGE")
        agreement = config.get("TRADE_AGREEMENT")
        assert sanctions is not None and sanctions.description is not None
        assert agreement is not None and agreement.description is not None
        assert "REGULATION_ADOPTED" in sanctions.description
        assert "in preference to the" in agreement.description


class TestSubsets:
    def test_for_domains_keeps_file_order(self) -> None:
        config = EventTypesConfig.model_validate(
            {
                "event_types": [
                    {"id": "A_EVENT", "label": "A", "domain": "OCEAN_CARRIERS"},
                    {"id": "B_EVENT", "label": "B", "domain": "GOVERNMENT_REGULATION"},
                    {"id": "C_EVENT", "label": "C", "domain": "OCEAN_CARRIERS"},
                ]
            }
        )

        subset = config.for_domains((IntelligenceDomain.OCEAN_CARRIERS,))

        assert [d.id for d in subset.event_types] == ["A_EVENT", "C_EVENT"]

    def test_an_empty_subset_is_an_error(self) -> None:
        with pytest.raises(ValueError, match="at least one event type"):
            EventTypesConfig.model_validate(_VALID).for_domains(
                (IntelligenceDomain.GOVERNMENT_REGULATION,)
            )

    def test_two_fallbacks_in_one_domain_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="more than one fallback event type for: OCEAN"):
            EventTypesConfig.model_validate(
                {
                    "event_types": [
                        {"id": "A", "label": "A", "domain": "OCEAN_CARRIERS", "is_fallback": True},
                        {"id": "B", "label": "B", "domain": "OCEAN_CARRIERS", "is_fallback": True},
                    ]
                }
            )

    def test_one_fallback_per_domain_is_allowed(self) -> None:
        config = EventTypesConfig.model_validate(
            {
                "event_types": [
                    {"id": "A", "label": "A", "domain": "OCEAN_CARRIERS", "is_fallback": True},
                    {
                        "id": "B",
                        "label": "B",
                        "domain": "GOVERNMENT_REGULATION",
                        "is_fallback": True,
                    },
                ]
            }
        )

        subset = config.for_domains((IntelligenceDomain.GOVERNMENT_REGULATION,))
        fallback = subset.fallback()
        assert fallback is not None
        assert fallback.id == "B"


class TestRegistry:
    def test_is_known(self) -> None:
        config = EventTypesConfig.model_validate(_VALID)

        assert config.is_known("SERVICE_LAUNCH")
        assert not config.is_known("PORT_CONCESSION")

    def test_get_returns_definition_or_none(self) -> None:
        config = EventTypesConfig.model_validate(_VALID)

        definition = config.get("SERVICE_LAUNCH")
        assert definition is not None
        assert definition.label == "Service Launch"
        assert config.get("NOPE") is None

    def test_ids(self) -> None:
        assert EventTypesConfig.model_validate(_VALID).ids() == frozenset({"SERVICE_LAUNCH"})

    def test_description_defaults_to_none(self) -> None:
        config = EventTypesConfig.model_validate(_VALID)
        definition = config.get("SERVICE_LAUNCH")

        assert definition is not None
        assert definition.description is None

    def test_description_loads_when_present(self) -> None:
        config = EventTypesConfig.model_validate(
            {
                "event_types": [
                    {
                        "id": "SERVICE_LAUNCH",
                        "label": "Service Launch",
                        "domain": "OCEAN_CARRIERS",
                        "description": "A carrier introduces a new service.",
                    }
                ]
            }
        )
        definition = config.get("SERVICE_LAUNCH")

        assert definition is not None
        assert definition.description == "A carrier introduces a new service."

    def test_is_fallback_defaults_to_false(self) -> None:
        config = EventTypesConfig.model_validate(_VALID)
        definition = config.get("SERVICE_LAUNCH")

        assert definition is not None
        assert definition.is_fallback is False
        assert config.fallback() is None

    def test_fallback_returns_the_marked_definition(self) -> None:
        config = EventTypesConfig.model_validate(
            {
                "event_types": [
                    {"id": "SERVICE_LAUNCH", "label": "Service Launch", "domain": "OCEAN_CARRIERS"},
                    {
                        "id": "OTHER_SHIPPING_EVENT",
                        "label": "Other",
                        "domain": "OCEAN_CARRIERS",
                        "is_fallback": True,
                    },
                ]
            }
        )

        fallback = config.fallback()
        assert fallback is not None
        assert fallback.id == "OTHER_SHIPPING_EVENT"

    def test_fallback_is_none_when_taxonomy_has_none(self) -> None:
        assert EventTypesConfig.model_validate(_VALID).fallback() is None


class TestValidation:
    def test_empty_taxonomy_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one event type"):
            EventTypesConfig.model_validate({"event_types": []})

    def test_duplicate_ids_rejected(self) -> None:
        with pytest.raises(ValueError, match="duplicate event type ids: SERVICE_LAUNCH"):
            EventTypesConfig.model_validate(
                {
                    "event_types": [
                        {"id": "SERVICE_LAUNCH", "label": "One", "domain": "OCEAN_CARRIERS"},
                        {"id": "SERVICE_LAUNCH", "label": "Two", "domain": "OCEAN_CARRIERS"},
                    ]
                }
            )

    @pytest.mark.parametrize("bad_id", ["service_launch", "Service Launch", "1_LAUNCH", ""])
    def test_malformed_ids_rejected(self, bad_id: str) -> None:
        with pytest.raises(ValueError, match="id"):
            EventTypesConfig.model_validate(
                {"event_types": [{"id": bad_id, "label": "X", "domain": "OCEAN_CARRIERS"}]}
            )

    def test_unknown_domain_rejected(self) -> None:
        with pytest.raises(ValueError, match="domain"):
            EventTypesConfig.model_validate(
                {"event_types": [{"id": "X_EVENT", "label": "X", "domain": "SPACE_FREIGHT"}]}
            )

    def test_unknown_key_rejected(self) -> None:
        with pytest.raises(ValueError, match="weight"):
            EventTypesConfig.model_validate(
                {
                    "event_types": [
                        {
                            "id": "X_EVENT",
                            "label": "X",
                            "domain": "OCEAN_CARRIERS",
                            "weight": 3,
                        }
                    ]
                }
            )

    def test_missing_file_raises_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not found"):
            load_event_types_config(tmp_path)

    def test_validation_failure_names_the_field(self, tmp_path: Path) -> None:
        (tmp_path / "event_types.yaml").write_text(
            "event_types:\n  - id: SERVICE_LAUNCH\n    domain: OCEAN_CARRIERS\n",
            encoding="utf-8",
        )

        with pytest.raises(ConfigError, match="label"):
            load_event_types_config(tmp_path)
