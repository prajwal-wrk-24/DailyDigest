"""The telemetry sinks (ADR-0032): fail-open, lazy, and never noisy.

``PostgresTelemetrySink`` is driven here through a stub connection - the SQL itself is
proved against a real server in ``test_postgres_telemetry.py``. These tests are about the
policy: one lazy connection, one warning, disabled after the first failure, a count of what
was lost, and no DSN in any message.
"""

import logging
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from daily_digest.db import telemetry as sink_module
from daily_digest.db.telemetry import PostgresTelemetrySink
from daily_digest.models.identifiers import new_invocation_id, new_logical_call_id
from daily_digest.telemetry.records import ProviderCallRecord
from daily_digest.telemetry.sink import NoopTelemetrySink

DSN = "postgresql://dailydigest_app:hunter2-secret@db.internal:5432/dailydigest_shadow"


def row(**changes: Any) -> ProviderCallRecord:
    fields: dict[str, Any] = {
        "provider": "openai",
        "operation": "responses",
        "model": "gpt-6-sol",
        "success": True,
        "http_status": 200,
        "input_tokens": 10,
        "output_tokens": 5,
        "raw_usage": {"input_tokens": 10, "output_tokens": 5},
        "estimated_cost_usd": Decimal("0.00007000"),
        "pricing_version": "openai/gpt-6-sol/default/short@2026-10-06",
        "pricing_basis": {"kind": "tokens"},
        "logical_call_id": new_logical_call_id(),
        "retry_number": 0,
        "invocation_id": new_invocation_id(),
        "run_id": "shadow-daily-2026-10-01-asia-dubai",
        "run_kind": "daily",
        "attempt_number": 1,
        "stage": "verification",
        "started_at": datetime(2026, 10, 2, tzinfo=UTC),
        "latency_ms": 40,
    }
    return ProviderCallRecord(**(fields | changes))


class FakeConnection:
    def __init__(self, fail: Exception | None = None, close_fails: bool = False) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail
        self.close_fails = close_fails
        self.closed = False

    def execute(self, query: str, params: dict[str, Any]) -> None:
        if self.fail is not None:
            raise self.fail
        self.executed.append((query, params))

    def close(self) -> None:
        self.closed = True
        if self.close_fails:
            raise psycopg.OperationalError("already gone")


class Opener:
    def __init__(self, *connections: FakeConnection | Exception) -> None:
        self.queue = list(connections)
        self.calls = 0

    def __call__(self, dsn: str) -> Any:
        self.calls += 1
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class TestTheNoopSink:
    def test_it_keeps_nothing_and_closes_quietly(self) -> None:
        sink = NoopTelemetrySink()
        sink.record(row())
        sink.close()
        sink.close()


class TestARecordIsOneInsert:
    def test_the_connection_is_opened_lazily_and_reused(self) -> None:
        conn = FakeConnection()
        opener = Opener(conn)
        sink = PostgresTelemetrySink(DSN, opener=opener)
        assert opener.calls == 0  # a command that makes no provider call opens nothing

        sink.record(row())
        sink.record(row(retry_number=1))

        assert opener.calls == 1 and len(conn.executed) == 2
        assert sink.dropped == 0 and not sink.disabled

    def test_every_column_has_a_parameter_and_json_is_wrapped(self) -> None:
        conn = FakeConnection()
        sink = PostgresTelemetrySink(DSN, opener=Opener(conn))

        sink.record(row())
        sink.record(
            row(raw_usage=None, pricing_basis=None, estimated_cost_usd=None, pricing_version=None)
        )

        (query, params), (_, bare) = conn.executed
        placeholders = set(re.findall(r"%\((\w+)\)s", query))
        assert set(params) == placeholders == set(ProviderCallRecord.model_fields)
        assert isinstance(params["raw_usage"], Jsonb) and isinstance(params["pricing_basis"], Jsonb)
        assert params["estimated_cost_usd"] == Decimal("0.00007000")
        assert bare["raw_usage"] is None and bare["pricing_basis"] is None

    def test_the_table_and_columns_are_schema_qualified_inserts_only(self) -> None:
        assert sink_module._INSERT.lstrip().startswith("INSERT INTO dailydigest.provider_calls")
        for forbidden in ("UPDATE", "DELETE", "TRUNCATE", "ON CONFLICT"):
            assert forbidden not in sink_module._INSERT

    def test_the_default_session_is_short_and_named(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: dict[str, Any] = {}

        def fake_connect(dsn: str, **kwargs: Any) -> FakeConnection:
            seen["dsn"], seen["kwargs"] = dsn, kwargs
            return FakeConnection()

        monkeypatch.setattr(sink_module, "connect", fake_connect)

        PostgresTelemetrySink(DSN).record(row())

        assert seen["dsn"] == DSN
        assert seen["kwargs"] == {
            "application_name": "daily-digest-telemetry",
            "connect_timeout": 3,
            "options": "-c statement_timeout=2000",
        }


class TestItFailsOpen:
    def test_a_connection_failure_loses_the_record_and_disables_the_sink(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        opener = Opener(psycopg.OperationalError(f"could not connect to {DSN}"))
        sink = PostgresTelemetrySink(DSN, opener=opener)

        with caplog.at_level(logging.WARNING):
            sink.record(row())  # does not raise
            sink.record(row())
            sink.record(row())

        assert sink.disabled and sink.dropped == 3
        assert opener.calls == 1  # asked once, never hammered
        warnings = [r for r in caplog.records if "disabled" in r.getMessage()]
        assert len(warnings) == 1 and warnings[0].error == "OperationalError"  # type: ignore[attr-defined]

    def test_an_insert_failure_disables_the_sink_and_discards_the_connection(self) -> None:
        conn = FakeConnection(fail=psycopg.errors.InsufficientPrivilege("denied"))
        opener = Opener(conn)
        sink = PostgresTelemetrySink(DSN, opener=opener)

        sink.record(row())
        sink.record(row())

        assert sink.disabled and sink.dropped == 2 and conn.closed and opener.calls == 1

    def test_the_failure_records_the_sqlstate_but_never_the_dsn_or_a_password(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        conn = FakeConnection(fail=psycopg.errors.QueryCanceled(f"canceling statement on {DSN}"))
        sink = PostgresTelemetrySink(DSN, opener=Opener(conn))

        with caplog.at_level(logging.DEBUG):
            sink.record(row())
            sink.close()

        text = " ".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
        assert "hunter2-secret" not in text and "db.internal" not in text
        assert "57014" in text  # the sqlstate is enough to diagnose

    def test_a_non_database_failure_is_also_swallowed(self) -> None:
        sink = PostgresTelemetrySink(DSN, opener=Opener(RuntimeError("anything at all")))
        sink.record(row())
        assert sink.disabled and sink.dropped == 1


class TestClosing:
    def test_close_logs_one_summary_of_what_was_lost(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        sink = PostgresTelemetrySink(DSN, opener=Opener(RuntimeError("x")))
        sink.record(row())
        sink.record(row())

        with caplog.at_level(logging.WARNING):
            sink.close()
            sink.close()

        lost = [r for r in caplog.records if "lost records" in r.getMessage()]
        assert len(lost) == 1 and lost[0].records_lost == 2  # type: ignore[attr-defined]

    def test_a_clean_run_logs_no_summary(self, caplog: pytest.LogCaptureFixture) -> None:
        conn = FakeConnection()
        sink = PostgresTelemetrySink(DSN, opener=Opener(conn))
        sink.record(row())

        with caplog.at_level(logging.WARNING):
            sink.close()
            sink.close()

        assert conn.closed and not caplog.records

    def test_a_sink_that_never_connected_closes_quietly(self) -> None:
        PostgresTelemetrySink(DSN, opener=Opener()).close()

    def test_a_record_after_close_is_dropped_and_never_reconnects(self) -> None:
        opener = Opener(FakeConnection())
        sink = PostgresTelemetrySink(DSN, opener=opener)
        sink.close()

        sink.record(row())

        assert sink.dropped == 1 and opener.calls == 0

    def test_a_connection_that_will_not_close_cleanly_is_ignored(self) -> None:
        conn = FakeConnection(close_fails=True)
        sink = PostgresTelemetrySink(DSN, opener=Opener(conn))
        sink.record(row())
        sink.close()
        assert conn.closed

    def test_as_a_context_manager_it_closes_once_even_when_the_block_raises(self) -> None:
        conn = FakeConnection()
        opener = Opener(conn)

        with (
            pytest.raises(RuntimeError, match="the command failed"),
            PostgresTelemetrySink(DSN, opener=opener) as sink,
        ):
            sink.record(row())
            raise RuntimeError("the command failed")

        assert conn.closed
        sink.record(row())  # closed: dropped, never reconnected
        assert sink.dropped == 1 and opener.calls == 1
        sink.close()  # and closing again is harmless
