"""The PostgreSQL sink for provider-call telemetry (ADR-0032).

One append-only ``INSERT`` per actual provider request, on **its own connection**: never
the ``PostgresRuntimeStore`` advisory-lock session, whose loss would void a run. The
connection is autocommit (each insert is its own transaction, so nothing is ever left
open), opened lazily on the first record (a command that makes no provider call opens
none), short in connect and statement time, closed with the sink, and not pooled.

**Fail-open.** A record that cannot be written is lost and never raises. The first failure
disables the sink for the rest of the command (one concise warning, no DSN or password),
every later record is counted as dropped without touching the database, and ``close()``
logs one summary line if anything was lost. A failing telemetry database is therefore asked
once, not on every request.
"""

from collections.abc import Callable
from types import TracebackType
from typing import Any, Final, Self

from psycopg.types.json import Jsonb

from daily_digest.db.connection import Connection, connect
from daily_digest.logging_setup import get_logger
from daily_digest.telemetry.records import ProviderCallRecord

logger = get_logger(__name__)

TELEMETRY_APPLICATION_NAME: Final = "daily-digest-telemetry"
CONNECT_TIMEOUT_SECONDS: Final = 3
STATEMENT_TIMEOUT_MS: Final = 2000

_INSERT: Final = """
INSERT INTO dailydigest.provider_calls (
    logical_call_id, retry_number, invocation_id, run_id, run_kind, attempt_number,
    domain, stage, provider, operation, model, served_model, service_tier,
    reasoning_effort, started_at, latency_ms, success, http_status, error_type,
    error_code, provider_request_id, input_tokens, cached_input_tokens,
    cache_write_tokens, output_tokens, reasoning_tokens, request_units, raw_usage,
    estimated_cost_usd, pricing_version, pricing_basis
) VALUES (
    %(logical_call_id)s, %(retry_number)s, %(invocation_id)s, %(run_id)s, %(run_kind)s,
    %(attempt_number)s, %(domain)s, %(stage)s, %(provider)s, %(operation)s, %(model)s,
    %(served_model)s, %(service_tier)s, %(reasoning_effort)s, %(started_at)s,
    %(latency_ms)s, %(success)s, %(http_status)s, %(error_type)s, %(error_code)s,
    %(provider_request_id)s, %(input_tokens)s, %(cached_input_tokens)s,
    %(cache_write_tokens)s, %(output_tokens)s, %(reasoning_tokens)s, %(request_units)s,
    %(raw_usage)s, %(estimated_cost_usd)s, %(pricing_version)s, %(pricing_basis)s
)
"""


def _open(dsn: str) -> Connection:
    return connect(
        dsn,
        application_name=TELEMETRY_APPLICATION_NAME,
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS}",
    )


def _parameters(call: ProviderCallRecord) -> dict[str, Any]:
    row = call.model_dump()
    for name in ("raw_usage", "pricing_basis"):
        if row[name] is not None:
            row[name] = Jsonb(row[name])
    return row


class PostgresTelemetrySink:
    """Writes provider-call records to ``dailydigest.provider_calls``. See the module docstring."""

    def __init__(self, dsn: str, *, opener: Callable[[str], Connection] = _open) -> None:
        self._dsn = dsn
        self._open = opener
        self._conn: Connection | None = None
        self._disabled = False
        self._closed = False
        self._dropped = 0
        self._summarised = False

    @property
    def dropped(self) -> int:
        """Records lost: the one whose write failed, and every record after it."""
        return self._dropped

    @property
    def disabled(self) -> bool:
        return self._disabled

    def record(self, call: ProviderCallRecord) -> None:
        if self._disabled or self._closed:
            self._dropped += 1
            return
        try:
            if self._conn is None:
                self._conn = self._open(self._dsn)
            self._conn.execute(_INSERT, _parameters(call))
        except Exception as exc:  # fail open, whatever went wrong
            self._dropped += 1
            self._disabled = True
            self._discard()
            logger.warning(
                "provider-call telemetry disabled for the rest of this command",
                extra={"error": type(exc).__name__, "sqlstate": getattr(exc, "sqlstate", None)},
            )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True
        self._discard()
        if self._dropped and not self._summarised:
            self._summarised = True
            logger.warning(
                "provider-call telemetry lost records", extra={"records_lost": self._dropped}
            )

    def _discard(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # closing a broken session may itself fail
                logger.debug("provider-call telemetry connection did not close cleanly")
