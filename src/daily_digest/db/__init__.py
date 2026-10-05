"""PostgreSQL support for the V2 runtime (ADR-0031): connections and migrations.

This is the foundation layer only. Nothing in the pipeline imports it yet: the
runtime still runs on the JSONL ledger and the Git shadow state.
"""

from daily_digest.db.connection import Connection, connect
from daily_digest.db.runner import (
    SCHEMA,
    AppliedMigration,
    Migration,
    MigrationError,
    MigrationStatus,
    check,
    discover,
    migrate,
    status,
)

__all__ = [
    "SCHEMA",
    "AppliedMigration",
    "Connection",
    "Migration",
    "MigrationError",
    "MigrationStatus",
    "check",
    "connect",
    "discover",
    "migrate",
    "status",
]
