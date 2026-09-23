"""ExtractionOutcome: strict-mode compatible schema, and the event-type patch."""

import pytest
from pydantic import ValidationError

from daily_digest.extraction.schema import ExtractionOutcome, schema_for_event_types


def _valid(**overrides: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "is_candidate": True,
        "headline": "Maersk adds Jebel Ali call",
        "summary": "A weekly service change.",
        "possible_event_date": "2026-03-01",
        "entities": ("Maersk",),
        "countries": ("United Arab Emirates",),
        "business_lines": (),
        "event_type": "SERVICE_LAUNCH",
        "corridors": (),
        "reason_for_candidate": "Concrete service change announced.",
    }
    return fields | overrides


class TestExtractionOutcome:
    def test_valid_construction(self) -> None:
        outcome = ExtractionOutcome.model_validate(_valid())

        assert outcome.is_candidate is True
        assert outcome.event_type == "SERVICE_LAUNCH"

    def test_no_candidate_with_null_fields_is_valid(self) -> None:
        outcome = ExtractionOutcome.model_validate(
            _valid(
                is_candidate=False,
                headline=None,
                summary=None,
                possible_event_date=None,
                event_type=None,
                reason_for_candidate=None,
            )
        )

        assert outcome.is_candidate is False
        assert outcome.headline is None

    def test_unknown_key_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ExtractionOutcome.model_validate(_valid(extra_field="x"))

    def test_is_frozen(self) -> None:
        outcome = ExtractionOutcome.model_validate(_valid())

        with pytest.raises(ValidationError):
            outcome.headline = "changed"  # type: ignore[misc]

    def test_missing_required_key_rejected(self) -> None:
        payload = _valid()
        del payload["is_candidate"]

        with pytest.raises(ValidationError):
            ExtractionOutcome.model_validate(payload)


class TestStrictModeCompatibility:
    """Confirms the schema needs no post-processing beyond the event-type
    patch: additionalProperties:false throughout, and every key required
    regardless of nullability - what OpenAI's strict mode needs."""

    def test_additional_properties_is_false(self) -> None:
        schema = ExtractionOutcome.model_json_schema()

        assert schema["additionalProperties"] is False

    def test_every_field_is_required_even_when_nullable(self) -> None:
        schema = ExtractionOutcome.model_json_schema()

        assert set(schema["required"]) == set(ExtractionOutcome.model_fields)

    def test_nullable_fields_use_anyof_with_null(self) -> None:
        schema = ExtractionOutcome.model_json_schema()

        headline_schema = schema["properties"]["headline"]
        assert {"type": "null"} in headline_schema["anyOf"]


class TestSchemaForEventTypes:
    def test_patches_only_the_event_type_property(self) -> None:
        schema = schema_for_event_types(("SERVICE_LAUNCH", "BLANK_SAILING"))

        event_type_schema = schema["properties"]["event_type"]
        string_branch = next(b for b in event_type_schema["anyOf"] if b.get("type") == "string")
        assert string_branch["enum"] == ["BLANK_SAILING", "SERVICE_LAUNCH"]

    def test_null_branch_is_untouched(self) -> None:
        schema = schema_for_event_types(("SERVICE_LAUNCH",))

        event_type_schema = schema["properties"]["event_type"]
        null_branch = next(b for b in event_type_schema["anyOf"] if b.get("type") == "null")
        assert "enum" not in null_branch

    def test_other_properties_are_unaffected(self) -> None:
        patched = schema_for_event_types(("SERVICE_LAUNCH",))
        baseline = ExtractionOutcome.model_json_schema()

        assert patched["properties"]["headline"] == baseline["properties"]["headline"]
        assert patched["additionalProperties"] is False
        assert patched["required"] == baseline["required"]

    def test_empty_taxonomy_rejected(self) -> None:
        # An empty taxonomy is a configuration error the loader already
        # rejects before extraction runs; this is a defensive backstop.
        with pytest.raises(ValueError, match="must not be empty"):
            schema_for_event_types(())

    def test_ids_are_sorted_for_determinism(self) -> None:
        schema = schema_for_event_types(("ZEBRA_EVENT", "ALPHA_EVENT"))

        string_branch = next(
            b for b in schema["properties"]["event_type"]["anyOf"] if b.get("type") == "string"
        )
        assert string_branch["enum"] == ["ALPHA_EVENT", "ZEBRA_EVENT"]
