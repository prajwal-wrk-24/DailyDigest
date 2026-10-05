"""Row builders and helpers for the PostgreSQL schema tests.

Each ``*_row`` is the smallest valid row of its table; a test overrides only what it is
about. ``insert`` (``postgres_support``) writes one, as whichever role the test holds.
Nothing here connects to a database.
"""

import uuid
from datetime import UTC, date, datetime
from typing import Any

import psycopg
import pytest

from daily_digest.db.connection import Connection
from daily_digest.models.identifiers import (
    new_candidate_id,
    new_digest_id,
    new_milestone_id,
    new_research_run_id,
    new_story_event_id,
)
from tests.postgres_support import insert

NOW = datetime(2026, 10, 1, 1, 0, tzinfo=UTC)
RUN_ID = "shadow-daily-2026-10-01-asia-dubai"

# Weekly reads verdicts in exactly this order (docs/operations/database.md, "Reading
# verdicts back"): the runs as the caller lists them, then each attempt's domains in the
# order they ran (domain_runs.position), then verification order (ordinal). Never the
# domain name, a timestamp or an enum.
VERDICTS_IN_ORDER = """\
SELECT v.candidate_id
FROM unnest(%(run_ids)s::text[]) WITH ORDINALITY AS wanted(run_id, n)
JOIN dailydigest.verified_developments v ON v.run_id = wanted.run_id
JOIN dailydigest.domain_runs d
  ON d.research_run_id = v.research_run_id AND d.run_id = v.run_id
ORDER BY wanted.n, d.attempt_number, d.position, v.ordinal"""


def scalar(conn: Connection, query: str, params: Any = None) -> Any:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def refused(conn: Connection, error: type[psycopg.Error], query: str, **diag: str) -> None:
    """The statement fails with ``error`` (and the named constraint), leaving no trace."""
    with pytest.raises(error) as caught, conn.transaction():
        conn.execute(query)
    for key, value in diag.items():
        assert getattr(caught.value.diag, key) == value


def violates(conn: Connection, table: str, constraint: str, **row: Any) -> None:
    """Inserting ``row`` breaks the named constraint, leaving no trace."""
    with pytest.raises(psycopg.Error) as caught, conn.transaction():
        insert(conn, table, **row)
    assert caught.value.diag.constraint_name == constraint, caught.value


def run_row(run_id: str = RUN_ID, **o: Any) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "kind": "daily",
        "mode": "shadow",
        "timezone": "Asia/Dubai",
        "run_date": date(2026, 10, 1),
        "window_start": datetime(2026, 9, 29, 20, 0, tzinfo=UTC),
        "window_end": datetime(2026, 9, 30, 20, 0, tzinfo=UTC),
        "status": "COMPLETED",
        "config_fingerprint": "f",
    } | o


def attempt_row(run_id: str = RUN_ID, **o: Any) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "number": 1,
        "started_at": NOW,
        "finished_at": NOW,
        "outcome": "COMPLETED",
    } | o


def domain_row(research_run_id: str, run_id: str = RUN_ID, **o: Any) -> dict[str, Any]:
    return {
        "research_run_id": research_run_id,
        "run_id": run_id,
        "attempt_number": 1,
        "domain": "LOGISTICS",
        "position": 0,
        "preflight": "clear",
        "started_at": NOW,
        "finished_at": NOW,
    } | o


def story_row(event_id: str, **o: Any) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "canonical_title": "A development",
        "first_seen": NOW,
        "last_material_update": NOW,
        "current_status": "ACTIVE",
        "event_type": "SERVICE_LAUNCH",
        "current_summary": "It happened.",
        "intelligence_domains": ["OCEAN_CARRIERS"],
    } | o


def milestone_row(milestone_id: str, event_id: str, **o: Any) -> dict[str, Any]:
    return {
        "milestone_id": milestone_id,
        "event_id": event_id,
        "seq": 0,
        "recorded_at": NOW,
        "description": "It happened.",
        "decision": "NEW",
    } | o


def verified_row(candidate_id: str, research_run_id: str, **o: Any) -> dict[str, Any]:
    return {
        "candidate_id": candidate_id,
        "research_run_id": research_run_id,
        "run_id": RUN_ID,
        "ordinal": 0,
        "verified_at": NOW,
        "decision": "NEW",
        "report_eligible": True,
        "should_track": True,
        "confidence": 0.9,
        "material_change": True,
        "intelligence_domain": "OCEAN_CARRIERS",
        "event_type": "SERVICE_LAUNCH",
        "headline": "A development",
        "plan_action": "NONE",
        "plan_reason": "no story",
        "payload": {"candidate": {}},
    } | o


def digest_row(digest_id: str, run_id: str = RUN_ID, **o: Any) -> dict[str, Any]:
    return {
        "digest_id": digest_id,
        "run_id": run_id,
        "digest_type": "DAILY",
        "digest_date": date(2026, 10, 1),
        "window_start": datetime(2026, 9, 29, 20, 0, tzinfo=UTC),
        "window_end": datetime(2026, 9, 30, 20, 0, tzinfo=UTC),
        "status": "PUBLISHED",
        "generated_at": NOW,
        "item_count": 1,
        "digest": {"items": []},
        "markdown_sha256": "a" * 64,
    } | o


def artifact_row(**o: Any) -> dict[str, Any]:
    return {
        "run_id": RUN_ID,
        "attempt_number": 1,
        "kind": "digest_markdown",
        "relative_path": f"digests/{uuid.uuid4()}.md",
        "sha256": "b" * 64,
        "bytes": 10,
        "retention_class": "permanent",
    } | o


class Chain:
    """One completed run and everything a completion writes, all valid."""

    def __init__(self, conn: Connection) -> None:
        self.research_run_id = new_research_run_id()
        self.event_id = new_story_event_id()
        self.milestone_id = new_milestone_id()
        self.candidate_id = new_candidate_id()
        self.digest_id = new_digest_id()
        insert(conn, "runs", **run_row())
        insert(conn, "run_attempts", **attempt_row())
        insert(conn, "domain_runs", **domain_row(self.research_run_id))
        insert(conn, "stories", **story_row(self.event_id, created_run_id=RUN_ID))
        insert(conn, "story_milestones", **milestone_row(self.milestone_id, self.event_id))
        insert(
            conn,
            "verified_developments",
            **verified_row(
                self.candidate_id,
                self.research_run_id,
                plan_action="CREATE",
                plan_new_status="ACTIVE",
                applied_event_id=self.event_id,
                applied_milestone_id=self.milestone_id,
            ),
        )
        insert(conn, "digests", **digest_row(self.digest_id))
        insert(conn, "artifacts", **artifact_row(digest_id=self.digest_id))
