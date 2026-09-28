"""Shadow run identity, windows and durable run records (Milestone 9A, ADR-0029).

A scheduled job can be retried, and M8 showed that re-applying a verified
batch to the Story Ledger is not idempotent. So every shadow run has a
deterministic identity, and its outcome is recorded durably on the shadow
state branch before anything else may rely on it:

* **Daily:** ``shadow-daily-<local date>-<timezone>``, e.g.
  ``shadow-daily-2026-10-01-asia-dubai`` - one per local day. Its window
  starts where the last completed daily window ended (or
  ``first_window_hours`` before its end, the first time) and ends when the
  run has finished verifying. Coverage therefore has no gaps and no
  overlaps, and every verdict the run produced lies inside its own window:
  a development belongs to a digest when it was *verified* inside
  ``[start, end)`` (ADR-0025), and verification reads the wall clock.
* **Weekly:** ``shadow-weekly-<start>-<end>-<timezone>`` on a fixed grid,
  local midnight to local midnight, ending on ``week_ends_on``.

``record.json`` under ``shadow_runs/<run_id>/`` answers the one question a
retried job must ask - has this exact window already completed? - and keeps
every attempt. Durable statuses are deliberately few: COMPLETED, BLOCKED,
FAILED, and ABANDONED (an operator's resolution of a BLOCKED run).
"""

import json
import os
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, Literal
from zoneinfo import ZoneInfo

from pydantic import Field

from daily_digest.config.schema import WEEKDAYS, Weekday
from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.digest import ReportingWindow
from daily_digest.models.enums import MonitoringDomain

SHADOW_MODE: Final = "shadow"
RECORDS_DIRNAME: Final = "shadow_runs"
RECORD_FILENAME: Final = "record.json"
REVIEW_FILENAME: Final = "review.md"


class RunKind(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"


class RunStatus(StrEnum):
    """What the shadow state durably says about a run."""

    COMPLETED = "COMPLETED"
    """Every stage succeeded; its state and digest were promoted. Never rerun."""

    BLOCKED = "BLOCKED"
    """The CREATE-collision preflight refused a batch. Nothing reached the
    shadow ledger and no digest was written. Waits for a person."""

    FAILED = "FAILED"
    """A stage failed. Nothing was promoted, so a retry starts clean."""

    ABANDONED = "ABANDONED"
    """A person closed a BLOCKED run without completing it. Never rerun."""


class Outcome(StrEnum):
    """What one invocation did. Shown in the run summary and the exit code."""

    COMPLETED = "COMPLETED"
    ALREADY_COMPLETED = "ALREADY_COMPLETED"
    ABANDONED = "ABANDONED"
    BLOCKED_COLLISION = "BLOCKED_COLLISION"
    WAITING_ON_BLOCKED = "WAITING_ON_BLOCKED"
    FAILED_PROVIDER = "FAILED_PROVIDER"
    FAILED_CONFIG = "FAILED_CONFIG"
    FAILED_VALIDATION = "FAILED_VALIDATION"
    FAILED_STATE_PERSISTENCE = "FAILED_STATE_PERSISTENCE"
    FAILED_PIPELINE = "FAILED_PIPELINE"


EXIT_CODES: Final[dict[Outcome, int]] = {
    Outcome.COMPLETED: 0,
    Outcome.ALREADY_COMPLETED: 0,
    Outcome.ABANDONED: 0,
    Outcome.FAILED_PIPELINE: 1,
    Outcome.FAILED_CONFIG: 2,
    Outcome.BLOCKED_COLLISION: 3,
    Outcome.WAITING_ON_BLOCKED: 4,
    Outcome.FAILED_PROVIDER: 5,
    Outcome.FAILED_VALIDATION: 6,
    Outcome.FAILED_STATE_PERSISTENCE: 7,
}
"""Success is 0: a completed run, or a no-op on a window already settled."""


STATUS_OF: Final[dict[Outcome, RunStatus]] = {
    Outcome.COMPLETED: RunStatus.COMPLETED,
    Outcome.BLOCKED_COLLISION: RunStatus.BLOCKED,
    Outcome.FAILED_PROVIDER: RunStatus.FAILED,
    Outcome.FAILED_VALIDATION: RunStatus.FAILED,
    Outcome.FAILED_PIPELINE: RunStatus.FAILED,
}
"""The durable status an attempt with this outcome leaves. Outcomes absent
here (no-ops, refusals, configuration and persistence failures) record
nothing."""


def timezone_slug(timezone: str) -> str:
    """``Asia/Dubai`` -> ``asia-dubai``: safe in a path, branch or artefact name."""
    return timezone.lower().replace("/", "-").replace("_", "-")


def daily_run_id(day: date, *, timezone: str) -> str:
    return f"{SHADOW_MODE}-{RunKind.DAILY}-{day.isoformat()}-{timezone_slug(timezone)}"


def weekly_run_id(window: ReportingWindow) -> str:
    start = window.local(window.start).date().isoformat()
    end = window.local(window.end).date().isoformat()
    return f"{SHADOW_MODE}-{RunKind.WEEKLY}-{start}-{end}-{timezone_slug(window.timezone)}"


def local_date(moment: datetime, *, timezone: str) -> date:
    return moment.astimezone(ZoneInfo(timezone)).date()


def weekly_window(end_day: date, *, timezone: str, week_ends_on: Weekday) -> ReportingWindow:
    """The seven days before local midnight at the start of ``end_day``.

    Raises:
        ValueError: ``end_day`` is not the configured week-end day.
    """
    if end_day.weekday() != WEEKDAYS.index(week_ends_on):
        raise ValueError(
            f"a weekly window ends on a {week_ends_on}; {end_day.isoformat()} is a "
            f"{WEEKDAYS[end_day.weekday()]}"
        )
    end = datetime.combine(end_day, time(0), tzinfo=ZoneInfo(timezone))
    return ReportingWindow(start=end - timedelta(days=7), end=end, timezone=timezone)


def latest_closed_week_end(now: datetime, *, timezone: str, week_ends_on: Weekday) -> date:
    """The most recent week-end day whose local midnight has passed."""
    today = local_date(now, timezone=timezone)
    back = (today.weekday() - WEEKDAYS.index(week_ends_on)) % 7
    return today - timedelta(days=back)


class DomainRunRef(DomainModel):
    """One monitoring domain's run inside a daily shadow run."""

    domain: MonitoringDomain
    run_dir: str = Field(min_length=1)
    """Relative to the shadow state directory: ``runs/<run_id>``."""

    preflight: Literal["clear", "blocked"]


class Attempt(DomainModel):
    """One invocation that did pipeline work for a run."""

    number: int = Field(ge=1)
    started_at: UtcDatetime
    finished_at: UtcDatetime
    outcome: Outcome
    error: str | None = None
    error_classification: str | None = None
    base_commit: str | None = None
    """The shadow-state commit the attempt started from."""

    domain_runs: tuple[DomainRunRef, ...] = ()


class RunRecord(DomainModel):
    """The durable record of one shadow run. Written last, after everything
    it points at."""

    run_id: str = Field(min_length=1)
    kind: RunKind
    mode: Literal["shadow"] = SHADOW_MODE
    timezone: str
    run_date: date
    """Daily: the local date the run belongs to. Weekly: the digest date, the
    local date at the window's end."""

    status: RunStatus
    window: ReportingWindow | None = None
    """Set once the window is known: always for a COMPLETED run."""

    domain_runs: tuple[DomainRunRef, ...] = ()
    """The latest attempt's domain runs. For a COMPLETED daily these are the
    verdicts the Weekly Digest reads; nothing else is."""

    digest_dir: str | None = None
    code_version: str | None = None
    config_fingerprint: str
    shadow_ledger_before: str | None = None
    shadow_ledger_after: str | None = None
    canonical_ledger: str | None = None
    """The canonical ledger's sha256, identical before and after the run."""

    summary: dict[str, Any] = Field(default_factory=dict)
    attempts: tuple[Attempt, ...] = Field(min_length=1)
    resolution: str | None = None
    resolved_at: UtcDatetime | None = None


def record_path(state_dir: Path, run_id: str) -> Path:
    return state_dir / RECORDS_DIRNAME / run_id / RECORD_FILENAME


def load_records(state_dir: Path) -> dict[str, RunRecord]:
    """Every run record on the shadow state, by run id."""
    root = state_dir / RECORDS_DIRNAME
    records = {}
    for path in sorted(root.glob(f"*/{RECORD_FILENAME}")):
        record = RunRecord.model_validate_json(path.read_text(encoding="utf-8"))
        records[record.run_id] = record
    return records


def write_record(state_dir: Path, record: RunRecord) -> Path:
    """Write the record atomically: a reader sees the old one or the new one."""
    path = record_path(state_dir, record.run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    payload = json.dumps(json.loads(record.model_dump_json()), indent=2, sort_keys=True)
    temp.write_text(payload + "\n", encoding="utf-8")
    os.replace(temp, path)
    return path


def blocked_dailies(records: dict[str, RunRecord], *, other_than: str) -> list[RunRecord]:
    """Unresolved BLOCKED daily runs, excluding ``other_than``."""
    return sorted(
        (
            r
            for r in records.values()
            if r.kind is RunKind.DAILY and r.status is RunStatus.BLOCKED and r.run_id != other_than
        ),
        key=lambda r: r.run_date,
    )


def completed_dailies(records: dict[str, RunRecord]) -> list[RunRecord]:
    """COMPLETED daily runs in window order."""
    done = [
        r
        for r in records.values()
        if r.kind is RunKind.DAILY and r.status is RunStatus.COMPLETED and r.window is not None
    ]
    return sorted(done, key=lambda r: r.window.end if r.window else r.run_date)
