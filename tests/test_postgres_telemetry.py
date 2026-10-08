"""Provider-call telemetry against real PostgreSQL (ADR-0032), only on ``dailydigest_test``.

Three things are proved here that a stub cannot: the table (its shape, its CHECKs, its
append-only grants), the real sink (a second session, short timeouts, fail-open) and the
isolation from the runtime store (telemetry rides its own connection while the advisory-lock
session runs a Daily, and nothing it does can fail that Daily).

``pytest -m postgres`` runs these.
"""

import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from daily_digest.db import telemetry as sink_module
from daily_digest.db.connection import Connection, connect
from daily_digest.db.telemetry import PostgresTelemetrySink
from daily_digest.models.identifiers import new_invocation_id, new_logical_call_id
from daily_digest.providers.errors import ProviderAuthError
from daily_digest.shadow.orchestrator import run_daily
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.postgres import ADVISORY_LOCK_KEY, PostgresRuntimeStore
from daily_digest.shadow.records import Outcome, daily_run_id
from daily_digest.telemetry.pricing import estimate
from daily_digest.telemetry.records import Observation, ProviderCallRecord
from tests.factories_shadow import Clock, capture_packets, context, dubai
from tests.factories_telemetry import (
    STANDARD_PRICING,
    pricing,
    scripted_pipeline_spends,
    token_price,
)
from tests.postgres_rows import refused, scalar, violates
from tests.postgres_support import APP_ROLE, app_dsn, insert
from tests.test_postgres_runtime_store import held_locks, three_stories
from tests.test_shadow_orchestrator import DAY1

pytestmark = pytest.mark.postgres

REPO = Path(__file__).resolve().parent.parent
TABLE = "dailydigest.provider_calls"
NOW = datetime(2026, 10, 2, 8, 0, tzinfo=UTC)
RUN = daily_run_id(DAY1, timezone="Asia/Dubai")


def call_row(**changes: Any) -> dict[str, Any]:
    """The columns an insert must supply; everything else is NULL or defaulted."""
    row: dict[str, Any] = {
        "logical_call_id": new_logical_call_id(),
        "retry_number": 0,
        "invocation_id": new_invocation_id(),
        "run_id": RUN,
        "run_kind": "daily",
        "attempt_number": 1,
        "stage": "verification",
        "provider": "openai",
        "operation": "responses",
        "started_at": NOW,
        "latency_ms": 12,
        "success": True,
        "http_status": 200,
    }
    return row | changes


def record(**changes: Any) -> ProviderCallRecord:
    fields: dict[str, Any] = {
        **Observation(
            provider="openai",
            operation="responses",
            model="gpt-6-sol",
            service_tier="default",
            success=True,
            http_status=200,
            input_tokens=100_000,
            cached_input_tokens=0,  # reported: an unreported cache count leaves a call unpriced
            output_tokens=100_000,
        ).model_dump(),
        "logical_call_id": new_logical_call_id(),
        "retry_number": 0,
        "invocation_id": new_invocation_id(),
        "run_id": RUN,
        "run_kind": "daily",
        "attempt_number": 1,
        "stage": "verification",
        "started_at": NOW,
        "latency_ms": 40,
    }
    return ProviderCallRecord(**(fields | changes))


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture
def clock() -> Clock:
    return Clock(dubai(DAY1))


@pytest.fixture
def canonical(tmp_path: Path) -> Path:
    path = tmp_path / "canonical" / "state" / "story_ledger.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def database(clean_database: Connection) -> Connection:
    """Every test starts with empty runtime tables (a row left behind would skew the next)."""
    return clean_database


@pytest.fixture
def make_store(
    test_dsn: str, database: Connection, tmp_path: Path
) -> Iterator[Callable[..., PostgresRuntimeStore]]:
    opened: list[PostgresRuntimeStore] = []

    def make(name: str = "shadow") -> PostgresRuntimeStore:
        store = PostgresRuntimeStore(app_dsn(test_dsn), tmp_path / name)
        opened.append(store)
        return store

    yield make
    for store in opened:
        store.close()


@pytest.fixture
def make_sink(test_dsn: str, database: Connection) -> Iterator[Callable[[], PostgresTelemetrySink]]:
    opened: list[PostgresTelemetrySink] = []

    def make() -> PostgresTelemetrySink:
        sink = PostgresTelemetrySink(app_dsn(test_dsn))
        opened.append(sink)
        return sink

    yield make
    for sink in opened:
        sink.close()


def rows(db: Connection, where: str = "true") -> list[tuple[Any, ...]]:
    return db.execute(
        f"SELECT * FROM {TABLE} WHERE {where} ORDER BY started_at, retry_number"
    ).fetchall()


def count(db: Connection, table: str = "provider_calls") -> int:
    return int(scalar(db, f"SELECT count(*) FROM dailydigest.{table}"))


def telemetry_sessions(db: Connection) -> int:
    return int(
        scalar(
            db,
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE application_name = 'daily-digest-telemetry' AND datname = current_database()",
        )
    )


def wait_for_no_telemetry_session(db: Connection, seconds: float = 5.0) -> None:
    """A closed session leaves ``pg_stat_activity`` a moment later: wait for it, so a zero
    afterwards can only mean a later command opened none."""
    deadline = time.monotonic() + seconds
    while telemetry_sessions(db) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert telemetry_sessions(db) == 0


# ---------------------------------------------------------------------------
# The table
# ---------------------------------------------------------------------------

EXPECTED_COLUMNS = {
    "logical_call_id": ("text", "NO"),
    "retry_number": ("smallint", "NO"),
    "invocation_id": ("text", "NO"),
    "run_id": ("text", "NO"),
    "run_kind": ("text", "NO"),
    "attempt_number": ("integer", "NO"),
    "domain": ("text", "YES"),
    "stage": ("text", "NO"),
    "provider": ("text", "NO"),
    "operation": ("text", "NO"),
    "model": ("text", "YES"),
    "served_model": ("text", "YES"),
    "service_tier": ("text", "YES"),
    "reasoning_effort": ("text", "YES"),
    "started_at": ("timestamp with time zone", "NO"),
    "latency_ms": ("integer", "NO"),
    "success": ("boolean", "NO"),
    "http_status": ("smallint", "YES"),
    "error_type": ("text", "YES"),
    "error_code": ("text", "YES"),
    "provider_request_id": ("text", "YES"),
    "input_tokens": ("integer", "YES"),
    "cached_input_tokens": ("integer", "YES"),
    "cache_write_tokens": ("integer", "YES"),
    "output_tokens": ("integer", "YES"),
    "reasoning_tokens": ("integer", "YES"),
    "request_units": ("integer", "YES"),
    "raw_usage": ("jsonb", "YES"),
    "estimated_cost_usd": ("numeric", "YES"),
    "pricing_version": ("text", "YES"),
    "pricing_basis": ("jsonb", "YES"),
    "created_at": ("timestamp with time zone", "NO"),
}


class TestTheTable:
    def test_it_has_exactly_these_columns_types_and_nullability(self, owner: Connection) -> None:
        found = {
            name: (kind, nullable)
            for name, kind, nullable in owner.execute(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_schema = 'dailydigest' AND table_name = 'provider_calls'"
            ).fetchall()
        }
        assert found == EXPECTED_COLUMNS

    def test_the_cost_is_numeric_to_eight_places(self, owner: Connection) -> None:
        assert owner.execute(
            "SELECT numeric_precision, numeric_scale FROM information_schema.columns "
            "WHERE table_name = 'provider_calls' AND column_name = 'estimated_cost_usd'"
        ).fetchone() == (14, 8)

    def test_the_key_is_the_logical_call_and_the_request_within_it(self, owner: Connection) -> None:
        key = owner.execute(
            """
            SELECT array_agg(a.attname ORDER BY k.ord) FROM pg_constraint c
            CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(num, ord)
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.num
            WHERE c.conrelid = 'dailydigest.provider_calls'::regclass AND c.contype = 'p'
            """
        ).fetchone()
        assert key == (["logical_call_id", "retry_number"],)
        assert "id" not in EXPECTED_COLUMNS  # no surrogate key

    def test_it_has_no_foreign_key_either_way(self, owner: Connection) -> None:
        keys = owner.execute(
            "SELECT conrelid::regclass::text, confrelid::regclass::text FROM pg_constraint "
            "WHERE contype = 'f' AND (conrelid = 'dailydigest.provider_calls'::regclass "
            "OR confrelid = 'dailydigest.provider_calls'::regclass)"
        ).fetchall()
        assert keys == []

    def test_it_has_the_key_and_exactly_two_indexes(self, owner: Connection) -> None:
        names = {
            name
            for (name,) in owner.execute(
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname = 'dailydigest' AND tablename = 'provider_calls'"
            ).fetchall()
        }
        assert names == {
            "provider_calls_pkey",
            "provider_calls_run_idx",
            "provider_calls_started_idx",
        }

    def test_the_table_and_its_cost_column_say_what_they_are(self, owner: Connection) -> None:
        table = scalar(owner, "SELECT obj_description('dailydigest.provider_calls'::regclass)")
        cost = scalar(
            owner,
            "SELECT col_description('dailydigest.provider_calls'::regclass, "
            "(SELECT attnum FROM pg_attribute "
            "WHERE attrelid = 'dailydigest.provider_calls'::regclass "
            "AND attname = 'estimated_cost_usd'))",
        )
        assert "Non-authoritative" in table and "no foreign keys" in table
        assert "Not billed" in cost or "not billed" in cost.lower()

    def test_the_runtime_role_owns_nothing_here(self, owner: Connection) -> None:
        assert (
            scalar(
                owner,
                "SELECT pg_get_userbyid(relowner) FROM pg_class "
                "WHERE oid = 'dailydigest.provider_calls'::regclass",
            )
            != APP_ROLE
        )


class TestTheChecks:
    def test_a_row_with_only_what_it_must_have_is_accepted_and_unknowns_stay_null(
        self, app: Connection
    ) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "provider_calls", **call_row())
            stored = app.execute(
                "SELECT input_tokens, cached_input_tokens, cache_write_tokens, output_tokens, "
                "reasoning_tokens, request_units, raw_usage, estimated_cost_usd, pricing_version, "
                "pricing_basis, error_type, domain, created_at IS NOT NULL "
                f"FROM {TABLE}"
            ).fetchone()
        assert stored == (None,) * 12 + (True,)

    def test_a_reported_zero_is_kept_as_zero(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(
                app,
                "provider_calls",
                **call_row(cached_input_tokens=0, request_units=0, input_tokens=5),
            )
            assert app.execute(
                f"SELECT cached_input_tokens, request_units FROM {TABLE}"
            ).fetchone() == (0, 0)

    def test_the_boundaries_that_are_allowed(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(
                app,
                "provider_calls",
                **call_row(input_tokens=10, cached_input_tokens=6, cache_write_tokens=4),
            )
            insert(app, "provider_calls", **call_row(output_tokens=7, reasoning_tokens=7))
            insert(app, "provider_calls", **call_row(cached_input_tokens=99))  # no total known
            insert(app, "provider_calls", **call_row(reasoning_tokens=99))  # no total known
            assert count(app) == 4

    @pytest.mark.parametrize(
        ("constraint", "row"),
        [
            ("provider_calls_retry_number_check", {"retry_number": -1}),
            ("provider_calls_attempt_number_check", {"attempt_number": 0}),
            ("provider_calls_latency_ms_check", {"latency_ms": -1}),
            ("provider_calls_run_kind_check", {"run_kind": "monthly"}),
            ("provider_calls_run_id_check", {"run_id": ""}),
            ("provider_calls_domain_check", {"domain": ""}),
            ("provider_calls_stage_check", {"stage": "Not A Stage"}),
            ("provider_calls_stage_check", {"stage": "1st"}),
            ("provider_calls_provider_check", {"provider": "Open AI"}),
            ("provider_calls_operation_check", {"operation": "web search"}),
            ("provider_calls_logical_call_id_check", {"logical_call_id": "pcl_nope"}),
            ("provider_calls_invocation_id_check", {"invocation_id": new_logical_call_id()}),
            ("provider_calls_http_status_check", {"http_status": 99}),
            ("provider_calls_http_status_check", {"http_status": 600}),
            ("provider_calls_cached_input_tokens_check", {"cached_input_tokens": -1}),
            ("provider_calls_cache_write_tokens_check", {"cache_write_tokens": -1}),
            ("provider_calls_output_tokens_check", {"output_tokens": -1}),
            ("provider_calls_reasoning_tokens_check", {"reasoning_tokens": -1}),
            ("provider_calls_request_units_check", {"request_units": -1}),
            ("provider_calls_raw_usage_check", {"raw_usage": Jsonb([])}),
            (
                "provider_calls_estimated_cost_usd_check",
                {
                    "estimated_cost_usd": Decimal("-0.01"),
                    "pricing_version": "v",
                    "pricing_basis": {},
                },
            ),
            ("provider_calls_model_check", {"model": ""}),
            ("provider_calls_answered_has_status", {"success": True, "http_status": None}),
            ("provider_calls_failure_names_error", {"success": False}),
            ("provider_calls_code_needs_error", {"error_code": "x"}),
            (
                "provider_calls_cached_within_input",
                {"input_tokens": 10, "cached_input_tokens": 8, "cache_write_tokens": 3},
            ),
            ("provider_calls_cached_within_input", {"input_tokens": 3, "cached_input_tokens": 4}),
            ("provider_calls_reasoning_within_output", {"output_tokens": 5, "reasoning_tokens": 6}),
            ("provider_calls_priced_together", {"estimated_cost_usd": Decimal("1")}),
            ("provider_calls_priced_together", {"pricing_version": "v"}),
            ("provider_calls_priced_together", {"pricing_basis": {"a": 1}}),
            (
                "provider_calls_priced_together",
                {"estimated_cost_usd": Decimal("1"), "pricing_version": "v"},
            ),
        ],
    )
    def test_a_row_that_breaks_a_rule_is_refused(
        self, app: Connection, constraint: str, row: dict[str, Any]
    ) -> None:
        violates(app, "provider_calls", constraint, **call_row(**row))

    def test_a_negative_input_count_is_refused(self, app: Connection) -> None:
        with pytest.raises(psycopg.errors.CheckViolation), app.transaction():
            insert(app, "provider_calls", **call_row(input_tokens=-1))

    def test_a_failure_may_have_no_http_status_and_a_success_may_carry_an_error_type(
        self, app: Connection
    ) -> None:
        # Timeouts have no status; the schema deliberately does not force
        # success = (error_type IS NULL), so an answered-but-flagged response is storable.
        with app.transaction(force_rollback=True):
            insert(
                app,
                "provider_calls",
                **call_row(success=False, http_status=None, error_type="timeout"),
            )
            insert(
                app, "provider_calls", **call_row(success=True, error_type="response_incomplete")
            )
            insert(
                app,
                "provider_calls",
                **call_row(
                    success=False,
                    error_type="response_incomplete",
                    error_code="max_output_tokens",
                    input_tokens=900,
                ),
            )
            assert count(app) == 3

    def test_the_same_logical_call_and_request_cannot_be_recorded_twice(
        self, app: Connection
    ) -> None:
        row = call_row()
        with app.transaction(force_rollback=True):
            insert(app, "provider_calls", **row)
            insert(app, "provider_calls", **(row | {"retry_number": 1}))  # the next request: fine
        insert_twice = pytest.raises(psycopg.errors.UniqueViolation)
        with insert_twice, app.transaction():
            insert(app, "provider_calls", **row)
            insert(app, "provider_calls", **row)

    def test_cost_keeps_eight_decimal_places_exactly(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(
                app,
                "provider_calls",
                **call_row(
                    estimated_cost_usd=Decimal("0.00000010"), pricing_version="v", pricing_basis={}
                ),
            )
            assert scalar(app, f"SELECT estimated_cost_usd FROM {TABLE}") == Decimal("0.00000010")

    def test_nothing_refers_to_a_run_so_spend_can_exist_without_one(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "provider_calls", **call_row(run_id="a-run-that-never-existed"))
            assert count(app) == 1 and count(app, "runs") == 0


class TestAppendOnly:
    def test_the_runtime_role_can_read_and_add_and_nothing_else(self, app: Connection) -> None:
        denied = psycopg.errors.InsufficientPrivilege
        with app.transaction(force_rollback=True):
            insert(app, "provider_calls", **call_row())
            assert count(app) == 1  # SELECT
        refused(app, denied, f"UPDATE {TABLE} SET stage = 'edited'")
        refused(app, denied, f"DELETE FROM {TABLE}")
        refused(app, denied, f"TRUNCATE {TABLE}")
        refused(app, denied, f"ALTER TABLE {TABLE} ADD COLUMN extra integer")
        refused(app, denied, f"DROP TABLE {TABLE}")

    def test_the_grants_are_select_and_insert_only(self, owner: Connection) -> None:
        held = {
            privilege
            for privilege in (
                "SELECT",
                "INSERT",
                "UPDATE",
                "DELETE",
                "TRUNCATE",
                "REFERENCES",
                "TRIGGER",
            )
            if scalar(owner, "SELECT has_table_privilege(%s, %s, %s)", (APP_ROLE, TABLE, privilege))
        }
        assert held == {"SELECT", "INSERT"}


# ---------------------------------------------------------------------------
# The real sink
# ---------------------------------------------------------------------------


class TestTheRealSink:
    def test_a_record_round_trips_exactly(
        self, database: Connection, make_sink: Callable[[], PostgresTelemetrySink]
    ) -> None:
        sink = make_sink()
        priced = estimate(STANDARD_PRICING, record(), at=NOW)
        assert priced is not None
        given = record(
            domain="LOGISTICS",
            cached_input_tokens=1000,
            cache_write_tokens=500,
            reasoning_tokens=42,
            served_model="gpt-6-sol-2026-10-01",
            reasoning_effort="high",
            provider_request_id="req_1",
            raw_usage={"input_tokens": 100_000, "input_tokens_details": {"cached_tokens": 1000}},
            estimated_cost_usd=priced.cost,
            pricing_version=priced.version,
            pricing_basis=priced.basis,
        )

        sink.record(given)

        (stored,) = database.execute(
            "SELECT logical_call_id, retry_number, invocation_id, run_id, run_kind, "
            "attempt_number, domain, stage, provider, operation, model, served_model, "
            "service_tier, reasoning_effort, started_at, latency_ms, success, http_status, "
            "provider_request_id, input_tokens, cached_input_tokens, cache_write_tokens, "
            "output_tokens, reasoning_tokens, request_units, raw_usage, estimated_cost_usd, "
            f"pricing_version, pricing_basis FROM {TABLE}"
        ).fetchall()
        assert stored[:6] == (
            given.logical_call_id,
            0,
            given.invocation_id,
            RUN,
            "daily",
            1,
        )
        assert stored[6:14] == (
            "LOGISTICS",
            "verification",
            "openai",
            "responses",
            "gpt-6-sol",
            "gpt-6-sol-2026-10-01",
            "default",
            "high",
        )
        assert stored[14:19] == (NOW, 40, True, 200, "req_1")
        assert stored[19:26] == (100_000, 1000, 500, 100_000, 42, None, given.raw_usage)
        assert stored[26] == priced.cost == Decimal("1.20000000")
        assert stored[27:] == (priced.version, priced.basis)
        assert sink.dropped == 0

    def test_the_session_is_its_own_short_autocommit_one_as_the_runtime_role(
        self, database: Connection, make_sink: Callable[[], PostgresTelemetrySink]
    ) -> None:
        sink = make_sink()
        assert telemetry_sessions(database) == 0  # nothing opens until a record arrives

        sink.record(record())

        assert telemetry_sessions(database) == 1
        conn = sink._conn
        assert conn is not None
        assert conn.info.transaction_status is psycopg.pq.TransactionStatus.IDLE
        assert conn.execute("SHOW statement_timeout").fetchone() == ("2s",)
        assert conn.execute("SELECT current_user").fetchone() == (APP_ROLE,)
        assert conn.execute("SELECT pg_try_advisory_lock(%s)", (ADVISORY_LOCK_KEY,)).fetchone() == (
            True,
        )  # it can take the runtime lock: so it certainly does not hold it
        conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
        sink.close()
        deadline = time.monotonic() + 5
        while telemetry_sessions(database) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert telemetry_sessions(database) == 0

    def test_a_rejected_insert_loses_the_record_and_disables_the_sink(
        self, database: Connection, make_sink: Callable[[], PostgresTelemetrySink]
    ) -> None:
        sink = make_sink()
        first = record()
        sink.record(first)
        sink.record(first)  # the same key again: the database refuses it
        sink.record(record(logical_call_id=new_logical_call_id()))  # dropped, never sent

        assert count(database) == 1
        assert sink.disabled and sink.dropped == 2

    def test_a_dead_database_is_asked_once_and_never_raises(self) -> None:
        sink = PostgresTelemetrySink(
            "postgresql://nobody@127.0.0.1:1/dailydigest_test", opener=lambda dsn: sink_open(dsn)
        )
        started = time.monotonic()
        for _ in range(5):
            sink.record(record())
        assert sink.disabled and sink.dropped == 5
        assert time.monotonic() - started < 10  # one short attempt, not five


def sink_open(dsn: str) -> Connection:
    return sink_module._open(dsn)


# ---------------------------------------------------------------------------
# Through the real runtime store
# ---------------------------------------------------------------------------


def run(
    registries: Registries,
    store: PostgresRuntimeStore,
    clock: Clock,
    canonical: Path,
    world: Any,
    monkeypatch: pytest.MonkeyPatch,
    sink: Any,
) -> Any:
    capture_packets(monkeypatch, world)
    with scripted_pipeline_spends(monkeypatch, sink):
        return run_daily(context(registries, store, clock, canonical), world.providers)


class TestWhileTheRuntimeHoldsItsLock:
    def test_telemetry_rides_a_second_session_while_the_store_holds_the_lock(
        self,
        registries: Registries,
        database: Connection,
        make_store: Callable[..., PostgresRuntimeStore],
        make_sink: Callable[[], PostgresTelemetrySink],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store, sink = make_store(), make_sink()
        seen: list[tuple[int, int, bool]] = []
        real = PostgresTelemetrySink.record

        def watch(self: PostgresTelemetrySink, call: ProviderCallRecord) -> None:
            real(self, call)
            assert self._conn is not None
            theirs, mine = self._conn.info.backend_pid, store.connection.info.backend_pid
            seen.append(
                (
                    theirs,
                    mine,
                    bool(held_locks(database, mine)) and not held_locks(database, theirs),
                )
            )

        monkeypatch.setattr(PostgresTelemetrySink, "record", watch)

        result = run(
            registries, store, clock, canonical, three_stories(registries), monkeypatch, sink
        )

        assert result.outcome is Outcome.COMPLETED, result.message
        assert len(seen) > 20 and sink.dropped == 0
        assert {theirs != mine for theirs, mine, _ in seen} == {True}
        assert {only_the_store for _, _, only_the_store in seen} == {True}
        assert count(database) == len(seen)
        assert scalar(database, "SELECT version FROM dailydigest.runtime_state") == 1

    def test_the_rows_name_the_run_attempt_and_one_invocation(
        self,
        registries: Registries,
        database: Connection,
        make_store: Callable[..., PostgresRuntimeStore],
        make_sink: Callable[[], PostgresTelemetrySink],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        result = run(
            registries,
            make_store(),
            clock,
            canonical,
            three_stories(registries),
            monkeypatch,
            make_sink(),
        )

        assert result.outcome is Outcome.COMPLETED
        assert database.execute(
            f"SELECT run_id, run_kind, attempt_number, count(DISTINCT invocation_id), count(*) "
            f"FROM {TABLE} GROUP BY 1, 2, 3"
        ).fetchall() == [(RUN, "daily", 1, 1, count(database))]
        stages = {s for (s,) in database.execute(f"SELECT DISTINCT stage FROM {TABLE}").fetchall()}
        assert stages >= {
            "collection",
            "candidate_extraction",
            "verification_evidence",
            "verification",
            "daily_writer",
        }

    def test_killing_the_telemetry_session_mid_run_leaves_the_daily_and_its_lock_intact(
        self,
        test_dsn: str,
        registries: Registries,
        database: Connection,
        make_store: Callable[..., PostgresRuntimeStore],
        make_sink: Callable[[], PostgresTelemetrySink],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store, sink = make_store(), make_sink()
        real = PostgresTelemetrySink.record
        killed: list[int] = []
        lock_held_after: list[bool] = []

        def kill_on_the_fifth(self: PostgresTelemetrySink, call: ProviderCallRecord) -> None:
            if len(killed) == 0 and self.dropped == 0 and count(database) == 5:
                assert self._conn is not None
                pid = self._conn.info.backend_pid
                with connect(app_dsn(test_dsn)) as killer:  # same role: allowed to signal it
                    killer.execute("SELECT pg_terminate_backend(%s)", (pid,))
                killed.append(pid)
            real(self, call)
            if killed:
                lock_held_after.append(
                    bool(held_locks(database, store.connection.info.backend_pid))
                )

        monkeypatch.setattr(PostgresTelemetrySink, "record", kill_on_the_fifth)

        result = run(
            registries, store, clock, canonical, three_stories(registries), monkeypatch, sink
        )

        assert killed
        assert result.outcome is Outcome.COMPLETED and result.exit_code == 0
        assert sink.disabled and sink.dropped > 0
        assert count(database) == 5  # what was written before the kill stands
        assert set(lock_held_after) == {True}  # the runtime's lock session was never touched
        assert count(database, "runs") == 1 and count(database, "stories") == 3
        assert count(database, "digests") == 1
        assert scalar(database, "SELECT version FROM dailydigest.runtime_state") == 1

    def test_a_rejected_telemetry_insert_does_not_fail_the_daily(
        self,
        registries: Registries,
        database: Connection,
        make_store: Callable[..., PostgresRuntimeStore],
        make_sink: Callable[[], PostgresTelemetrySink],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(sink_module, "_INSERT", "INSERT INTO dailydigest.nowhere VALUES (1)")
        sink = make_sink()

        result = run(
            registries, make_store(), clock, canonical, three_stories(registries), monkeypatch, sink
        )

        assert result.outcome is Outcome.COMPLETED
        assert count(database) == 0 and sink.disabled
        assert count(database, "stories") == 3 and count(database, "digests") == 1

    def test_a_stuck_telemetry_table_costs_one_short_wait_not_the_run(
        self,
        registries: Registries,
        database: Connection,
        make_store: Callable[..., PostgresRuntimeStore],
        make_sink: Callable[[], PostgresTelemetrySink],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        sink = make_sink()
        started = time.monotonic()

        with database.transaction():  # someone holds the table: every insert would wait
            database.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
            result = run(
                registries,
                make_store(),
                clock,
                canonical,
                three_stories(registries),
                monkeypatch,
                sink,
            )
        elapsed = time.monotonic() - started

        assert result.outcome is Outcome.COMPLETED
        assert sink.disabled and sink.dropped > 20 and count(database) == 0
        assert elapsed < 60  # the 2 s statement timeout was paid once, then the sink stopped asking
        assert count(database, "stories") == 3


class TestSpendOutlivesTheCanonicalRun:
    def test_a_run_whose_persistence_failed_leaves_its_spend_and_a_retry_is_another_invocation(
        self,
        registries: Registries,
        database: Connection,
        make_store: Callable[..., PostgresRuntimeStore],
        make_sink: Callable[[], PostgresTelemetrySink],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        real_apply = PostgresRuntimeStore._apply

        def refuse(self: PostgresRuntimeStore, *args: Any, **kwargs: Any) -> None:
            raise psycopg.OperationalError("the database went away")

        monkeypatch.setattr(PostgresRuntimeStore, "_apply", refuse)
        first_sink = make_sink()
        failed_store = make_store("one")
        failed = run(registries, failed_store, clock, canonical, world, monkeypatch, first_sink)
        monkeypatch.setattr(PostgresRuntimeStore, "_apply", real_apply)

        assert failed.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert count(database, "runs") == 0 and count(database, "stories") == 0  # nothing canonical
        assert scalar(database, "SELECT version FROM dailydigest.runtime_state") == 0
        spent = count(database)
        assert spent > 20  # ...but the money was spent, and it shows

        failed_store.close()  # releases the lock the failed command still held
        retried = run(
            registries, make_store("two"), clock, canonical, world, monkeypatch, make_sink()
        )

        assert retried.outcome is Outcome.COMPLETED
        both = database.execute(
            f"SELECT attempt_number, count(DISTINCT invocation_id) FROM {TABLE} GROUP BY 1"
        ).fetchall()
        # The failed command's attempt number was never consumed, so the retry made the same
        # attempt - and only the invocation id tells the two executions apart.
        assert both == [(1, 2)]
        assert count(database, "run_attempts") == 1 and count(database) > spent

    def test_the_spend_of_a_domain_that_aborted_the_run_has_no_domain_run_to_join(
        self,
        registries: Registries,
        database: Connection,
        make_store: Callable[..., PostgresRuntimeStore],
        make_sink: Callable[[], PostgresTelemetrySink],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        world.model_failures["extraction"] = ProviderAuthError("401")

        result = run(registries, make_store(), clock, canonical, world, monkeypatch, make_sink())

        assert result.outcome is Outcome.FAILED_PROVIDER
        assert database.execute("SELECT status FROM dailydigest.runs").fetchall() == [("FAILED",)]
        spent_in = {
            d for (d,) in database.execute(f"SELECT DISTINCT domain FROM {TABLE}").fetchall()
        }
        ran = {
            d for (d,) in database.execute("SELECT domain FROM dailydigest.domain_runs").fetchall()
        }
        aborted = spent_in - ran
        assert aborted  # a domain that spent money and never became a domain run
        assert (
            scalar(
                database,
                f"SELECT count(*) FROM {TABLE} WHERE domain = ANY(%s) AND stage = 'collection'",
                (sorted(aborted),),
            )
            > 0
        )
        assert count(database, "stories") == 0 and count(database, "verified_developments") == 0

    def test_a_completed_window_makes_no_telemetry_connection_and_no_row(
        self,
        registries: Registries,
        database: Connection,
        make_store: Callable[..., PostgresRuntimeStore],
        make_sink: Callable[[], PostgresTelemetrySink],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        first_sink = make_sink()
        first = make_store("one")
        done = run(registries, first, clock, canonical, world, monkeypatch, first_sink)
        assert done.outcome is Outcome.COMPLETED
        first.close()
        first_sink.close()
        spent = count(database)
        # The control: this very arrangement (real providers path, real sink) does spend and
        # does record when a window is run, so a silent rerun below means something.
        assert spent > 20 and first_sink.dropped == 0
        wait_for_no_telemetry_session(database)

        # The rerun is wired exactly as a telemetry-enabled command would be: scripted
        # providers that send real requests through a TelemetryClient into a real sink.
        quiet = make_sink()
        built: list[int] = []

        def provider_factory() -> Any:
            built.append(1)
            return world.providers()

        capture_packets(monkeypatch, world)
        with scripted_pipeline_spends(monkeypatch, quiet) as rerun_spend:
            again = run_daily(
                context(registries, make_store("two"), clock, canonical), provider_factory
            )

        assert again.outcome is Outcome.ALREADY_COMPLETED
        assert built == []  # the provider factory was never called
        assert rerun_spend.brave_requests == [] and rerun_spend.openai_requests == []
        assert count(database) == spent  # no new provider_calls row
        assert quiet._conn is None and quiet.dropped == 0 and not quiet.disabled
        assert telemetry_sessions(database) == 0  # no telemetry session was opened for it


# ---------------------------------------------------------------------------
# Cost history
# ---------------------------------------------------------------------------


class TestCostHistory:
    def test_a_stored_estimate_is_a_snapshot_a_later_price_change_cannot_touch(
        self, database: Connection, make_sink: Callable[[], PostgresTelemetrySink]
    ) -> None:
        sink = make_sink()
        old = estimate(STANDARD_PRICING, record(), at=NOW)
        assert old is not None
        sink.record(
            record(
                estimated_cost_usd=old.cost, pricing_version=old.version, pricing_basis=old.basis
            )
        )
        stored = rows(database)

        repriced = pricing(
            token_price(effective_from="2020-01-01"),
            token_price(
                effective_from="2026-10-02",
                bands=[
                    {
                        "name": "short",
                        "tokens": {"input_per_million": "9", "output_per_million": "9"},
                    }
                ],
            ),
        )
        new = estimate(repriced, record(), at=NOW)
        assert new is not None and new.cost != old.cost  # the file's price really did change

        assert rows(database) == stored  # nothing recomputes an old row from a new file
        assert scalar(database, f"SELECT estimated_cost_usd FROM {TABLE}") == old.cost

    def test_the_raw_table_answers_the_questions_it_was_built_for(
        self, database: Connection, make_sink: Callable[[], PostgresTelemetrySink]
    ) -> None:
        sink = make_sink()
        invocation = new_invocation_id()
        retried = new_logical_call_id()

        def priced(**changes: Any) -> ProviderCallRecord:
            made = record(invocation_id=invocation, **changes)
            found = estimate(STANDARD_PRICING, made, at=NOW)
            assert found is not None
            return made.model_copy(
                update={
                    "estimated_cost_usd": found.cost,
                    "pricing_version": found.version,
                    "pricing_basis": found.basis,
                }
            )

        sink.record(priced(domain="LOGISTICS", stage="verification"))
        sink.record(priced(domain="LOGISTICS", stage="candidate_extraction", model="gpt-6-sol"))
        sink.record(priced(logical_call_id=retried, retry_number=0, domain="SHIPPING_MARITIME"))
        sink.record(priced(logical_call_id=retried, retry_number=1, domain="SHIPPING_MARITIME"))
        sink.record(
            priced(
                stage="collection",
                provider="brave",
                operation="web_search",
                model=None,
                service_tier=None,
                input_tokens=None,
                output_tokens=None,
                request_units=1,
                domain="LOGISTICS",
            )
        )
        assert sink.dropped == 0

        def one(query: str, *params: Any) -> Any:
            return database.execute(query, params).fetchall()

        total = one(
            f"SELECT sum(estimated_cost_usd) FROM {TABLE} WHERE run_id = %s AND attempt_number = 1",
            RUN,
        )
        assert total == [(Decimal("4.80000000") + Decimal("0.00500000"),)]  # 4 x 1.20 + one search
        by_domain = dict(one(f"SELECT domain, sum(estimated_cost_usd) FROM {TABLE} GROUP BY 1"))
        assert by_domain["LOGISTICS"] == Decimal("2.40500000")
        by_stage = dict(one(f"SELECT stage, count(*) FROM {TABLE} GROUP BY 1"))
        assert by_stage["verification"] == 3 and by_stage["collection"] == 1
        by_model = dict(
            one(f"SELECT model, sum(input_tokens) FROM {TABLE} WHERE model IS NOT NULL GROUP BY 1")
        )
        assert by_model == {"gpt-6-sol": 400_000}
        retry_spend = one(f"SELECT sum(estimated_cost_usd) FROM {TABLE} WHERE retry_number > 0")
        assert retry_spend == [(Decimal("1.20000000"),)]
        trend = one(f"SELECT started_at::date, count(*) FROM {TABLE} GROUP BY 1")
        assert trend == [(NOW.date(), 5)]
        # Brave has no tokens: NULL, not 0, so token analytics never counts it.
        assert one(f"SELECT input_tokens, request_units FROM {TABLE} WHERE provider = 'brave'") == [
            (None, 1)
        ]
