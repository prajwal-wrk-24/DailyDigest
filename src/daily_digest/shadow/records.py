"""Shadow run identity, windows and durable run records (Milestone 9A, ADR-0029).

A scheduled job can be retried, and M8 showed that re-applying a verified
batch to the Story Ledger is not idempotent. So every shadow run has a
deterministic identity, its reporting window follows from that identity
alone, and its outcome is recorded durably on the shadow state branch before
anything else may rely on it:

* **Daily:** ``shadow-daily-<D>-<timezone>``, e.g.
  ``shadow-daily-2026-10-01-asia-dubai``, reports the completed calendar day
  before ``D``: ``[D-1 00:00, D 00:00)`` in the reporting timezone. The window
  is fixed before any search or model call and never depends on when the run
  executes, how long it takes or when it is retried.
* **Weekly:** ``shadow-weekly-<start>-<end>-<timezone>``, ``[start 00:00,
  end 00:00)`` ending on ``week_ends_on``. It is exactly the union of the
  seven daily windows of the days ``start+1 .. end``.

A daily run executes after its window has closed (M9B plans 05:00 for the day
before). A development belongs to a digest when it was *verified* inside the
window (ADR-0025), so a shadow run stamps its verdicts with its **logical
time**: the last hour of its window, one second apart in verification order
(:func:`logical_stamps`), exactly as the M8 harness stamps its scenario times.
The real execution times are kept in the run record's attempts.

``record.json`` under ``shadow_runs/<run_id>/`` answers the one question a
retried job must ask - has this exact window already completed? - and keeps
every attempt. Durable statuses are deliberately few: COMPLETED, BLOCKED,
FAILED, and ABANDONED (an operator's closure of a day that cannot complete).
"""

import json
import os
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator

from daily_digest.config.schema import WEEKDAYS, Weekday
from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.digest import ReportingWindow
from daily_digest.models.enums import MonitoringDomain
from daily_digest.verification.preflight import reasons_are_hard

SHADOW_MODE: Final = "shadow"
RECORDS_DIRNAME: Final = "shadow_runs"
RECORD_FILENAME: Final = "record.json"
DECISIONS_DIRNAME: Final = "collision_decisions"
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
    WAITING_ON_DAILY = "WAITING_ON_DAILY"
    DECISION_RECORDED = "DECISION_RECORDED"
    FAILED_PROVIDER = "FAILED_PROVIDER"
    FAILED_CONFIG = "FAILED_CONFIG"
    FAILED_VALIDATION = "FAILED_VALIDATION"
    FAILED_STATE_PERSISTENCE = "FAILED_STATE_PERSISTENCE"
    FAILED_PIPELINE = "FAILED_PIPELINE"
    RUNTIME_BUSY = "RUNTIME_BUSY"
    """Another state-changing command holds the runtime lock (PostgreSQL runtime). Nothing
    was run, no provider was built and nothing was written: wait for it and run again."""


EXIT_CODES: Final[dict[Outcome, int]] = {
    Outcome.COMPLETED: 0,
    Outcome.ALREADY_COMPLETED: 0,
    Outcome.ABANDONED: 0,
    Outcome.DECISION_RECORDED: 0,
    Outcome.FAILED_PIPELINE: 1,
    Outcome.FAILED_CONFIG: 2,
    Outcome.BLOCKED_COLLISION: 3,
    Outcome.WAITING_ON_BLOCKED: 4,
    Outcome.FAILED_PROVIDER: 5,
    Outcome.FAILED_VALIDATION: 6,
    Outcome.FAILED_STATE_PERSISTENCE: 7,
    Outcome.WAITING_ON_DAILY: 8,
    Outcome.RUNTIME_BUSY: 9,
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


LOGICAL_SPAN: Final = timedelta(hours=1)
"""Verdicts are stamped inside the last hour of their run's window."""


class RunIdentityError(ValueError):
    """A run id that does not name a shadow run, or a window that does not
    match its run id."""


def _midnight(day: date, timezone: str) -> datetime:
    return datetime.combine(day, time(0), tzinfo=ZoneInfo(timezone))


def daily_run_id(day: date, *, timezone: str) -> str:
    return f"{SHADOW_MODE}-{RunKind.DAILY}-{day.isoformat()}-{timezone_slug(timezone)}"


def daily_window(day: date, *, timezone: str) -> ReportingWindow:
    """The completed calendar day before ``day``: ``[day-1 00:00, day 00:00)``."""
    end = _midnight(day, timezone)
    return ReportingWindow(start=_midnight(day - timedelta(days=1), timezone), end=end,
                           timezone=timezone)  # fmt: skip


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
    end = _midnight(end_day, timezone)
    return ReportingWindow(start=end - timedelta(days=7), end=end, timezone=timezone)


def week_days(window: ReportingWindow) -> tuple[date, ...]:
    """The seven daily run dates whose windows make up ``window``, in order."""
    end = window.local(window.end).date()
    return tuple(end - timedelta(days=offset) for offset in range(6, -1, -1))


def window_for(run_id: str, *, timezone: str) -> ReportingWindow:
    """The one window a run id names.

    Raises:
        RunIdentityError: not a shadow run id for this timezone.
    """
    slug = timezone_slug(timezone)
    prefix = f"{SHADOW_MODE}-"
    if not (run_id.startswith(prefix) and run_id.endswith(f"-{slug}")):
        raise RunIdentityError(f"{run_id!r} is not a shadow run id for {timezone}")
    body = run_id[len(prefix) : -len(slug) - 1]
    kind, _, dates = body.partition("-")
    try:
        if kind == RunKind.DAILY:
            day = date.fromisoformat(dates)
            if daily_run_id(day, timezone=timezone) == run_id:
                return daily_window(day, timezone=timezone)
        elif kind == RunKind.WEEKLY and len(dates) == 21:
            start, end = date.fromisoformat(dates[:10]), date.fromisoformat(dates[11:])
            window = ReportingWindow(
                start=_midnight(start, timezone), end=_midnight(end, timezone), timezone=timezone
            )
            if end - start == timedelta(days=7) and weekly_run_id(window) == run_id:
                return window
    except ValueError as exc:
        raise RunIdentityError(f"{run_id!r} does not name a window: {exc}") from exc
    raise RunIdentityError(f"{run_id!r} does not name a shadow window")


def logical_stamps(window: ReportingWindow) -> Iterator[datetime]:
    """The verification times a run stamps its verdicts with: one second apart
    from an hour before the window's end. Deterministic in the window alone.

    Raises:
        RunIdentityError: more verdicts than seconds in the span.
    """
    first = window.end - LOGICAL_SPAN
    for offset in range(int(LOGICAL_SPAN.total_seconds())):
        yield first + timedelta(seconds=offset)
    raise RunIdentityError("more verdicts in one run than logical stamps in its window")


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

    preflight: Literal["clear", "flagged", "blocked"]
    """``flagged``: possible duplicates were applied as separate stories and
    reported, not refused (ADR-0030)."""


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
    waivers_used: tuple[str, ...] = ()
    """Reviewed ALLOW_DISTINCT collision fingerprints this attempt relied on."""


class CollisionPair(DomainModel):
    """One pair of CREATE plans a BLOCKED run's preflight refused.

    The structured form of an entry in ``summary["collision"]["pairs"]``, which
    stays the serialised record as it always was. ``fingerprint`` is
    ``collision_fingerprint``: the one thing a person may record a decision
    against (ADR-0029).
    """

    fingerprint: str = Field(pattern=r"^cfp_[0-9a-f]{32}$")
    headlines: tuple[str, str]
    reasons: tuple[str, ...]
    sources: tuple[tuple[str, ...], tuple[str, ...]]
    """Each side's source URLs."""

    @property
    def hard(self) -> bool:
        """Whether this is a release-identity collision (two stories for one indicator and
        period), which no decision may waive. Read from the stored ``reasons``, so it holds
        for a record written before this rule existed."""
        return reasons_are_hard(self.reasons)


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
    attempts: tuple[Attempt, ...] = ()
    """Every attempt that did pipeline work. Empty only for a day an operator
    abandoned without it ever running."""

    resolution: str | None = None
    resolved_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _identity(self) -> "RunRecord":
        """The run id fixes the window: a record may never claim another."""
        expected = window_for(self.run_id, timezone=self.timezone)
        if not self.run_id.startswith(f"{SHADOW_MODE}-{self.kind}-"):
            raise ValueError(f"{self.run_id} is not a {self.kind} run id")
        if self.window is not None and self.window != expected:
            raise ValueError(f"{self.run_id} names {expected}, not {self.window}")
        if not self.attempts and self.status is not RunStatus.ABANDONED:
            raise ValueError("only an abandoned run may have no attempts")
        return self

    def collision_pairs(self) -> dict[str, CollisionPair]:
        """The pairs this run's preflight refused, by fingerprint; empty unless
        the run reported a collision."""
        pairs = (
            CollisionPair.model_validate(p)
            for p in self.summary.get("collision", {}).get("pairs", [])
        )
        return {pair.fingerprint: pair for pair in pairs}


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


class CollisionDecision(DomainModel):
    """A person's reviewed decision that one collision pair is two distinct
    developments (ADR-0019 amendment, ADR-0029).

    It names exactly one pair, by the fingerprint of both sides' source URLs,
    never an entity, a word or a domain. It is recorded from a BLOCKED run
    that reported that exact pair, and it is never created automatically.
    """

    fingerprint: str = Field(pattern=r"^cfp_[0-9a-f]{32}$")
    decision: Literal["ALLOW_DISTINCT"] = "ALLOW_DISTINCT"
    run_id: str = Field(min_length=1)
    """The BLOCKED run whose collision was reviewed."""

    reviewer: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    decided_at: UtcDatetime
    headlines: tuple[str, str]
    sources: tuple[tuple[str, ...], tuple[str, ...]]
    collision_reasons: tuple[str, ...]


def decision_path(state_dir: Path, fingerprint: str) -> Path:
    return state_dir / DECISIONS_DIRNAME / f"{fingerprint}.json"


def load_decisions(state_dir: Path) -> dict[str, CollisionDecision]:
    """Every recorded collision decision, by fingerprint."""
    decisions = {}
    for path in sorted((state_dir / DECISIONS_DIRNAME).glob("cfp_*.json")):
        decision = CollisionDecision.model_validate_json(path.read_text(encoding="utf-8"))
        decisions[decision.fingerprint] = decision
    return decisions


def write_decision(state_dir: Path, decision: CollisionDecision) -> Path:
    path = decision_path(state_dir, decision.fingerprint)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(json.loads(decision.model_dump_json()), indent=2, sort_keys=True)
    path.write_text(payload + "\n", encoding="utf-8")
    return path
