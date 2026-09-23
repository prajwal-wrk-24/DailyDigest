"""The configured event-type taxonomy and its registry behaviour."""

from pathlib import Path

import pytest

from daily_digest.config import ConfigError, EventTypesConfig, load_event_types_config
from daily_digest.models import IntelligenceDomain

_VALID = {
    "event_types": [{"id": "SERVICE_LAUNCH", "label": "Service Launch", "domain": "OCEAN_CARRIERS"}]
}


class TestShippedTaxonomy:
    def test_real_file_loads(self, config_dir: Path) -> None:
        config = load_event_types_config(config_dir)

        assert len(config.event_types) == 16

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

    def test_scoped_to_shipping_domains_only(self, config_dir: Path) -> None:
        # Other domains get their types when they enter Milestone 5.
        domains = {d.domain for d in load_event_types_config(config_dir).event_types}

        assert domains == {
            IntelligenceDomain.OCEAN_CARRIERS,
            IntelligenceDomain.FREIGHT_SHIPPING_MARKETS,
        }

    def test_no_lifecycle_or_format_types_leaked_in(self, config_dir: Path) -> None:
        # NEW/UPDATE are verification decisions, not event types.
        ids = load_event_types_config(config_dir).ids()

        assert not ids & {"NEW", "UPDATE", "ANNOUNCEMENT", "NEWS"}

    def test_has_exactly_one_fallback(self, config_dir: Path) -> None:
        config = load_event_types_config(config_dir)

        fallback = config.fallback()
        assert fallback is not None
        assert fallback.id == "OTHER_SHIPPING_EVENT"
        assert sum(1 for d in config.event_types if d.is_fallback) == 1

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
