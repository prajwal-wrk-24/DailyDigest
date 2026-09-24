"""What is actually sent to the extraction model.

Milestone 3.1: event-type descriptions must reach the model, and the
configured taxonomy - not a copy embedded in this module or the prompt -
must be the source of truth for them.
"""

from pathlib import Path

from daily_digest.extraction.context import build_input, load_instructions
from tests.factories_extraction import make_corridors_config, make_event_types, make_search_result

GEOGRAPHIES = ("United Arab Emirates", "Jebel Ali")


class TestEventTypeContext:
    def test_a_description_is_included_when_configured(self) -> None:
        event_types = make_event_types(
            extra=[
                {
                    "id": "SERVICE_SUSPENSION",
                    "label": "Service Suspension",
                    "domain": "OCEAN_CARRIERS",
                    "description": "A carrier-specific decision to suspend a service.",
                }
            ]
        )

        text = build_input(
            make_search_result(),
            query=None,
            event_types=event_types,
            corridors=make_corridors_config(),
            priority_geographies=GEOGRAPHIES,
        )

        assert "SERVICE_SUSPENSION" in text
        assert "A carrier-specific decision to suspend a service." in text

    def test_a_type_without_a_description_is_still_listed(self) -> None:
        # description is optional - absence must not break context building.
        event_types = make_event_types()

        text = build_input(
            make_search_result(),
            query=None,
            event_types=event_types,
            corridors=make_corridors_config(),
            priority_geographies=GEOGRAPHIES,
        )

        assert "SERVICE_LAUNCH: Service Launch" in text

    def test_the_configured_taxonomy_is_the_source_of_truth(self) -> None:
        # Changing configuration - not this module - changes what the model
        # sees: nothing here hardcodes a definition for any event type.
        event_types_a = make_event_types(
            extra=[
                {
                    "id": "SERVICE_SUSPENSION",
                    "label": "Service Suspension",
                    "domain": "OCEAN_CARRIERS",
                    "description": "Definition A.",
                }
            ]
        )
        event_types_b = make_event_types(
            extra=[
                {
                    "id": "SERVICE_SUSPENSION",
                    "label": "Service Suspension",
                    "domain": "OCEAN_CARRIERS",
                    "description": "Definition B.",
                }
            ]
        )

        text_a = build_input(
            make_search_result(),
            query=None,
            event_types=event_types_a,
            corridors=make_corridors_config(),
            priority_geographies=GEOGRAPHIES,
        )
        text_b = build_input(
            make_search_result(),
            query=None,
            event_types=event_types_b,
            corridors=make_corridors_config(),
            priority_geographies=GEOGRAPHIES,
        )

        assert "Definition A." in text_a
        assert "Definition A." not in text_b
        assert "Definition B." in text_b
        assert "Definition B." not in text_a

    def test_fallback_marker_and_description_can_both_appear(self) -> None:
        event_types = make_event_types(
            extra=[
                {
                    "id": "OTHER_EVENT",
                    "label": "Other",
                    # Another intelligence domain: at most one fallback each.
                    "domain": "FREIGHT_SHIPPING_MARKETS",
                    "description": "Anything that fits no other type.",
                    "is_fallback": True,
                }
            ]
        )

        text = build_input(
            make_search_result(),
            query=None,
            event_types=event_types,
            corridors=make_corridors_config(),
            priority_geographies=GEOGRAPHIES,
        )

        assert "Anything that fits no other type." in text
        assert "fallback - use only if nothing else fits" in text


class TestPromptInstructions:
    def test_the_retrospective_background_rule_is_present(self, repo_root: Path) -> None:
        text = load_instructions(repo_root / "prompts", "shipping_extraction.md")

        lowered = text.lower()
        assert "retrospective" in lowered
        assert "roundup" in lowered
        assert "no candidate" in lowered

    def test_the_geography_precision_rule_is_present(self, repo_root: Path) -> None:
        text = load_instructions(repo_root / "prompts", "shipping_extraction.md")

        lowered = text.lower()
        assert "directly involved" in lowered
        assert "countries" in lowered
