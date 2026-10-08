"""Scoped context for provider-call telemetry (ADR-0032): who is asking, and nothing global."""

import pytest

from daily_digest.collection.runner import COLLECTION_STAGE
from daily_digest.extraction.extractor import EXTRACTION_STAGE
from daily_digest.reporting.weekly_writer import WEEKLY_WRITER_STAGE
from daily_digest.reporting.writer import DAILY_WRITER_STAGE
from daily_digest.telemetry.context import (
    UNSCOPED,
    Stage,
    call_scope,
    command_scope,
    current_call,
    current_command,
    current_domain,
    domain_scope,
)
from daily_digest.verification.adjudication import ADJUDICATION_STAGE
from daily_digest.verification.verifier import VERIFICATION_STAGE


class TestStages:
    def test_the_stage_names_are_the_pipelines_own(self) -> None:
        assert Stage.COLLECTION == COLLECTION_STAGE
        assert Stage.CANDIDATE_EXTRACTION == EXTRACTION_STAGE
        assert str(Stage.DUPLICATE_ADJUDICATION) == ADJUDICATION_STAGE
        assert Stage.VERIFICATION == VERIFICATION_STAGE
        assert Stage.DAILY_WRITER == DAILY_WRITER_STAGE
        assert Stage.WEEKLY_WRITER == WEEKLY_WRITER_STAGE
        assert str(Stage.VERIFICATION_EVIDENCE) == "verification_evidence"

    def test_every_stage_is_an_identifier_the_database_accepts(self) -> None:
        import re

        for stage in [*Stage, UNSCOPED]:
            assert re.fullmatch(r"[a-z][a-z0-9_]*", stage)


class TestTheCommandScope:
    def test_nothing_is_open_outside_a_scope(self) -> None:
        assert current_command() is None
        assert current_domain() is None
        assert current_call() is None

    def test_a_command_carries_its_run_attempt_and_a_fresh_invocation(self) -> None:
        with command_scope(run_id="shadow-daily-x", run_kind="daily", attempt_number=2) as first:
            assert current_command() is first
            assert (first.run_id, first.run_kind, first.attempt_number) == (
                "shadow-daily-x",
                "daily",
                2,
            )
            assert first.invocation_id.startswith("inv_")
        assert current_command() is None
        with command_scope(run_id="shadow-daily-x", run_kind="daily", attempt_number=2) as second:
            # The same run and the same not-yet-durable attempt, but another execution.
            assert second.invocation_id != first.invocation_id

    def test_an_invocation_id_can_be_given(self) -> None:
        with command_scope(
            run_id="r", run_kind="weekly", attempt_number=1, invocation_id="inv_given"
        ) as context:
            assert context.invocation_id == "inv_given"

    def test_a_scope_restores_the_one_it_replaced_even_when_the_block_raises(self) -> None:
        with command_scope(run_id="outer", run_kind="daily", attempt_number=1):
            try:
                with command_scope(run_id="inner", run_kind="weekly", attempt_number=3):
                    seen = current_command()
                    assert seen is not None and seen.run_id == "inner"
                    raise RuntimeError("boom")
            except RuntimeError:
                pass
            restored = current_command()
            assert restored is not None and restored.run_id == "outer"
        assert current_command() is None


class TestTheDomainScope:
    def test_a_domain_is_set_and_restored(self) -> None:
        with domain_scope("LOGISTICS"):
            assert current_domain() == "LOGISTICS"
            with domain_scope("SHIPPING_MARITIME"):
                assert current_domain() == "SHIPPING_MARITIME"
            assert current_domain() == "LOGISTICS"
        assert current_domain() is None


class TestTheCallScope:
    def test_requests_in_one_call_are_numbered_from_zero_under_one_logical_id(self) -> None:
        with call_scope(Stage.VERIFICATION) as call:
            assert current_call() is call
            assert call.stage == "verification" and call.logical_call_id.startswith("pcl_")
            assert [call.next_request() for _ in range(3)] == [0, 1, 2]
        assert current_call() is None

    def test_each_call_is_its_own_logical_call(self) -> None:
        with call_scope(Stage.VERIFICATION) as first:
            first.next_request()
        with call_scope(Stage.VERIFICATION) as repair:
            assert repair.logical_call_id != first.logical_call_id
            assert repair.next_request() == 0

    def test_a_call_scope_restores_on_error(self) -> None:
        with pytest.raises(ValueError), call_scope("collection"):
            raise ValueError("x")
        assert current_call() is None
