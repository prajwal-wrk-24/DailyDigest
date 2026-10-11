"""The observation and the row it becomes: the null semantics and the invariants (ADR-0032)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from daily_digest.models.identifiers import new_invocation_id, new_logical_call_id
from daily_digest.telemetry.records import Observation, ProviderCallRecord


def observation(**changes: Any) -> Observation:
    fields: dict[str, Any] = {
        "provider": "openai",
        "operation": "responses",
        "success": True,
        "http_status": 200,
    }
    return Observation(**(fields | changes))


def record(**changes: Any) -> ProviderCallRecord:
    fields: dict[str, Any] = {
        **observation().model_dump(),
        "logical_call_id": new_logical_call_id(),
        "retry_number": 0,
        "invocation_id": new_invocation_id(),
        "run_id": "shadow-daily-2026-10-01-asia-dubai",
        "run_kind": "daily",
        "attempt_number": 1,
        "stage": "verification",
        "started_at": datetime(2026, 10, 2, tzinfo=UTC),
        "latency_ms": 12,
    }
    return ProviderCallRecord(**(fields | changes))


class TestObservation:
    def test_unknown_usage_stays_unknown(self) -> None:
        seen = observation()
        assert seen.input_tokens is None and seen.output_tokens is None
        assert seen.request_units is None and seen.raw_usage is None

    def test_a_reported_zero_is_zero(self) -> None:
        assert observation(cached_input_tokens=0, input_tokens=5).cached_input_tokens == 0

    def test_a_success_was_answered(self) -> None:
        with pytest.raises(ValidationError, match="HTTP status"):
            observation(http_status=None)

    def test_a_failure_names_its_error(self) -> None:
        with pytest.raises(ValidationError, match="error_type"):
            observation(success=False)
        assert observation(success=False, error_type="timeout").error_type == "timeout"

    def test_a_code_needs_a_type(self) -> None:
        with pytest.raises(ValidationError, match="error_code"):
            observation(error_code="insufficient_quota")

    def test_cache_tokens_are_parts_of_the_input(self) -> None:
        with pytest.raises(ValidationError, match="parts of the input"):
            observation(input_tokens=10, cached_input_tokens=8, cache_write_tokens=3)
        assert observation(input_tokens=10, cached_input_tokens=8, cache_write_tokens=2)

    def test_cache_tokens_without_a_total_are_not_checked(self) -> None:
        assert observation(cached_input_tokens=8, cache_write_tokens=3).input_tokens is None

    def test_reasoning_is_part_of_the_output(self) -> None:
        with pytest.raises(ValidationError, match="part of the output"):
            observation(output_tokens=5, reasoning_tokens=6)
        assert observation(output_tokens=5, reasoning_tokens=5)

    def test_counts_are_never_negative(self) -> None:
        with pytest.raises(ValidationError):
            observation(input_tokens=-1)


class TestTheRecord:
    def test_a_record_is_an_observation_with_its_context(self) -> None:
        row = record()
        assert row.logical_call_id.startswith("pcl_") and row.invocation_id.startswith("inv_")
        assert row.estimated_cost_usd is None and row.pricing_version is None

    def test_cost_and_snapshot_are_all_set_or_all_unset(self) -> None:
        with pytest.raises(ValidationError, match="all set or all unset"):
            record(estimated_cost_usd=Decimal("0.01"))
        with pytest.raises(ValidationError, match="all set or all unset"):
            record(pricing_version="v", pricing_basis={})
        priced = record(estimated_cost_usd=Decimal("0"), pricing_version="v", pricing_basis={})
        assert priced.estimated_cost_usd == 0  # a known zero is priced, not unpriced

    def test_the_stage_is_an_identifier_not_an_enum(self) -> None:
        assert record(stage="some_future_stage").stage == "some_future_stage"
        with pytest.raises(ValidationError):
            record(stage="Not A Stage")

    def test_identifiers_have_their_prefixes(self) -> None:
        with pytest.raises(ValidationError):
            record(logical_call_id="abc")
        with pytest.raises(ValidationError):
            record(invocation_id="pcl_" + new_logical_call_id()[4:])

    def test_a_run_kind_is_daily_or_weekly(self) -> None:
        with pytest.raises(ValidationError):
            record(run_kind="monthly")

    def test_an_attempt_is_at_least_one(self) -> None:
        with pytest.raises(ValidationError):
            record(attempt_number=0)

    def test_the_time_is_utc(self) -> None:
        with pytest.raises(ValidationError):
            record(started_at=datetime(2026, 10, 2))
