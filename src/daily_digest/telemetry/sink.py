"""Where finished provider-call records go (ADR-0032).

A sink is deliberately tiny: take a record, and close. It is *fail-open* by contract: a
sink must never raise into the code that made the provider request, and a sink that cannot
write simply loses the record (and says so). Telemetry is an operational record, not an
audit ledger, and it never gates a run.
"""

from typing import Protocol

from daily_digest.telemetry.records import ProviderCallRecord


class TelemetrySink(Protocol):
    """A destination for :class:`ProviderCallRecord`."""

    def record(self, call: ProviderCallRecord) -> None:
        """Keep one record. Never raises."""
        ...

    def close(self) -> None:
        """Release whatever the sink holds. Safe to call twice."""
        ...


class NoopTelemetrySink:
    """Keeps nothing. The behaviour without telemetry, spelled as a sink."""

    def record(self, call: ProviderCallRecord) -> None:
        return None

    def close(self) -> None:
        return None
