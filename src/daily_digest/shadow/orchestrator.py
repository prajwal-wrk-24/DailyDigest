"""Daily and Weekly shadow runs, end to end (Milestone 9A, ADR-0029).

The production-intended path M9B will schedule. Nothing here re-implements a
stage: a daily run is seven :func:`~daily_digest.shadow.pipeline.run_domain`
calls followed by the existing Daily Digest steps, and a weekly run is the
existing Weekly Digest steps over the retained daily runs.

Daily::

    resolve identity -> refuse if settled or waiting on a BLOCKED run
      -> stage a copy of the shadow ledger
      -> all seven domains (plans applied to the staged copy only)
      -> window -> read_verified -> assemble -> writer -> validate -> render
      -> artefacts -> promote the staged ledger -> record (last) -> commit + push

Promotion is the only point the durable ledger changes, and only a COMPLETED
run reaches it. A BLOCKED or FAILED run records what happened and keeps its
diagnostics, but its staged ledger is thrown away and it writes no digest, so
the previous durable state stays authoritative and a retry starts clean.

The orchestrator is the only clock: the reporting layer never reads it.
"""

import hashlib
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from daily_digest.ledger.store import StoryLedger, default_ledger_path
from daily_digest.models.digest import DailyDigest, DailyDigestInput, ReportingWindow
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.identifiers import new_digest_id
from daily_digest.models.weekly import WeeklyDigest, WeeklyDigestInput
from daily_digest.providers.base import SearchProvider
from daily_digest.providers.errors import ProviderError
from daily_digest.providers.model import ModelProvider
from daily_digest.reporting.artifacts import write_digest_artifacts, write_weekly_artifacts
from daily_digest.reporting.assembler import DigestInputError, assemble_daily_input
from daily_digest.reporting.compose import generate_daily_digest
from daily_digest.reporting.context import load_instructions
from daily_digest.reporting.daily import BlockedRunError, read_verified
from daily_digest.reporting.render import render_markdown
from daily_digest.reporting.weekly_assembler import assemble_weekly_input
from daily_digest.reporting.weekly_compose import generate_weekly_digest
from daily_digest.reporting.weekly_context import load_weekly_instructions
from daily_digest.reporting.weekly_render import render_weekly_markdown
from daily_digest.reporting.weekly_writer import WEEKLY_WRITER_STAGE, WeeklyDigestWriter
from daily_digest.reporting.writer import (
    DAILY_WRITER_STAGE,
    DailyDigestWriter,
    DraftValidationError,
    InvalidPacketError,
)
from daily_digest.shadow.gitstate import STAGING_DIRNAME, StatePersistenceError, StateStore
from daily_digest.shadow.pipeline import DomainRun, Registries, StageFailedError, run_domain
from daily_digest.shadow.providers import (
    FailFastModelProvider,
    FailFastSearchProvider,
    RunAbortedError,
)
from daily_digest.shadow.records import (
    EXIT_CODES,
    REVIEW_FILENAME,
    STATUS_OF,
    Attempt,
    DomainRunRef,
    Outcome,
    RunKind,
    RunRecord,
    RunStatus,
    blocked_dailies,
    completed_dailies,
    daily_run_id,
    latest_closed_week_end,
    load_records,
    local_date,
    record_path,
    weekly_run_id,
    weekly_window,
    write_record,
)
from daily_digest.shadow.review import (
    daily_digest_summary,
    daily_review,
    pipeline_summary,
    weekly_digest_summary,
    weekly_review,
)
from daily_digest.verification.consolidation import ConsolidationInvariantError

DOMAIN_ORDER: Final[tuple[MonitoringDomain, ...]] = tuple(MonitoringDomain)
"""All seven V1 domains, in their configured order, every daily run."""

SHADOW_LEDGER_DIRNAME: Final = "state"
RUNS_DIRNAME: Final = "runs"
DIGESTS_DIRNAME: Final = "digests"


class IsolationError(Exception):
    """The shadow state would touch the canonical Story Ledger."""


@dataclass
class Providers:
    """The live (or, in tests, replayed) providers one run uses."""

    search: SearchProvider | None = None
    extraction: ModelProvider | None = None
    verification: ModelProvider | None = None
    daily_writer: ModelProvider | None = None
    weekly_writer: ModelProvider | None = None


@dataclass
class ShadowContext:
    """Everything a run needs that is not a provider."""

    registries: Registries
    store: StateStore
    canonical_ledger: Path
    config_fingerprint: str
    code_version: str | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    """The only clock a run reads. Injected in tests."""

    @property
    def state_dir(self) -> Path:
        return self.store.root

    @property
    def timezone(self) -> str:
        return self.registries.app.reporting.timezone

    @property
    def shadow_ledger(self) -> Path:
        return default_ledger_path(self.state_dir / SHADOW_LEDGER_DIRNAME)

    def check_isolation(self) -> None:
        """Refuse any shadow state that is, contains or sits inside the
        canonical state directory."""
        state = self.state_dir.resolve()
        canonical_dir = self.canonical_ledger.parent.resolve()
        if self.shadow_ledger.resolve() == self.canonical_ledger.resolve():
            raise IsolationError(f"{state} would use the canonical Story Ledger")
        if state == canonical_dir or canonical_dir in state.parents:
            raise IsolationError(f"{state} is inside the canonical state directory")
        if state in canonical_dir.parents:
            raise IsolationError(f"{state} contains the canonical state directory")


@dataclass(frozen=True)
class RunResult:
    """What one invocation did."""

    outcome: Outcome
    run_id: str
    message: str
    record: RunRecord | None = None
    summary: dict[str, Any] = field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.outcome]


def sha256_of(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def config_fingerprint(config_dir: Path, prompts_dir: Path) -> str:
    """One digest over every configuration and prompt file, so a record says
    exactly which behaviour produced it."""
    digest = hashlib.sha256()
    for path in sorted([*config_dir.glob("*.yaml"), *prompts_dir.glob("*.md")]):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def code_version(repo: Path) -> str | None:
    """The code commit: ``GITHUB_SHA`` in Actions, else the checkout's HEAD."""
    if sha := os.environ.get("GITHUB_SHA"):
        return sha
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    return result.stdout.strip() or None


def _relative(ctx: ShadowContext, path: Path) -> str:
    return path.resolve().relative_to(ctx.state_dir.resolve()).as_posix()


def _refusal(ctx: ShadowContext, run_id: str) -> RunResult | None:
    """The no-op or refusal a settled or waiting run gets, before any work."""
    records = load_records(ctx.state_dir)
    existing = records.get(run_id)
    if existing is not None and existing.status is RunStatus.COMPLETED:
        return RunResult(
            Outcome.ALREADY_COMPLETED,
            run_id,
            f"{run_id} already completed; nothing was processed again",
            existing,
            existing.summary,
        )
    if existing is not None and existing.status is RunStatus.ABANDONED:
        return RunResult(
            Outcome.ABANDONED, run_id, f"{run_id} was abandoned by an operator; nothing to do",
            existing,
        )  # fmt: skip
    return None


def _persist(ctx: ShadowContext, result: RunResult, base: str | None) -> RunResult:
    """Make the run's outcome durable; a failure to do so is the outcome."""
    status = result.record.status if result.record else "-"
    try:
        ctx.store.persist(f"shadow: {result.run_id} {result.outcome} ({status})", base=base)
    except StatePersistenceError as exc:
        return RunResult(
            Outcome.FAILED_STATE_PERSISTENCE,
            result.run_id,
            f"{result.outcome} could not be made durable: {exc}",
            result.record,
            result.summary,
        )
    return result


def _attempts(existing: RunRecord | None) -> tuple[Attempt, ...]:
    return existing.attempts if existing is not None else ()


# ---------------------------------------------------------------------------
# Daily
# ---------------------------------------------------------------------------


@dataclass
class _DailyWork:
    runs: list[DomainRun] = field(default_factory=list)
    packet: DailyDigestInput | None = None
    digest: DailyDigest | None = None
    markdown: str | None = None
    digest_dir: Path | None = None
    window: ReportingWindow | None = None


def run_daily(
    ctx: ShadowContext,
    providers: Callable[[], Providers],
    *,
    run_date: date | None = None,
    retry_blocked: bool = False,
) -> RunResult:
    """One Daily shadow run for today's local date."""
    started = ctx.clock()
    started_clock = time.monotonic()
    today = local_date(started, timezone=ctx.timezone)
    run_id = daily_run_id(today, timezone=ctx.timezone)
    if run_date is not None and run_date != today:
        return RunResult(
            Outcome.FAILED_CONFIG,
            run_id,
            f"--date {run_date} is not today ({today}, {ctx.timezone}): a daily run can only "
            "report the day it runs on",
        )
    try:
        ctx.check_isolation()
        base = ctx.store.verify()
    except (IsolationError, StatePersistenceError) as exc:
        return RunResult(Outcome.FAILED_STATE_PERSISTENCE, run_id, str(exc))

    if (refused := _refusal(ctx, run_id)) is not None:
        return refused
    records = load_records(ctx.state_dir)
    existing = records.get(run_id)
    if existing is not None and existing.status is RunStatus.BLOCKED and not retry_blocked:
        return RunResult(
            Outcome.BLOCKED_COLLISION,
            run_id,
            f"{run_id} is BLOCKED by the CREATE-collision preflight and waits for review; "
            "retry it with --retry-blocked or close it with `resolve --abandon` "
            "(docs/operations/shadow_runbook.md)",
            existing,
        )
    if waiting := blocked_dailies(records, other_than=run_id):
        return RunResult(
            Outcome.WAITING_ON_BLOCKED,
            run_id,
            f"{run_id} waits on {', '.join(r.run_id for r in waiting)}: resolve the BLOCKED "
            "run first (docs/operations/shadow_runbook.md)",
        )
    previous = completed_dailies(records)
    start = previous[-1].window.end if previous and previous[-1].window else None

    canonical = sha256_of(ctx.canonical_ledger)
    ledger_before = sha256_of(ctx.shadow_ledger)
    staging = ctx.state_dir / STAGING_DIRNAME
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    staged = default_ledger_path(staging)
    if ctx.shadow_ledger.exists():
        shutil.copy2(ctx.shadow_ledger, staged)

    work = _DailyWork()
    outcome, error, classification = Outcome.COMPLETED, None, None
    try:
        outcome, error = _daily_work(ctx, providers, work, staged=staged, start=start, today=today)
        classification = "collision" if outcome is Outcome.BLOCKED_COLLISION else None
    except RunAbortedError as exc:
        outcome, error, classification = Outcome.FAILED_PROVIDER, str(exc), exc.classification
    except StageFailedError as exc:
        outcome, error, classification = Outcome.FAILED_PROVIDER, str(exc), "stage_failed"
    except ProviderError as exc:
        outcome, error, classification = Outcome.FAILED_PROVIDER, str(exc), exc.classification
    except (ConsolidationInvariantError, DraftValidationError, InvalidPacketError) as exc:
        outcome, error = Outcome.FAILED_VALIDATION, f"{type(exc).__name__}: {exc}"
        classification = "validation"
    except Exception as exc:  # the record must still say the run failed
        outcome, error = Outcome.FAILED_PIPELINE, f"{type(exc).__name__}: {exc}"
        classification = "pipeline"

    if outcome is Outcome.COMPLETED and sha256_of(ctx.canonical_ledger) != canonical:
        outcome, error, classification = (
            Outcome.FAILED_STATE_PERSISTENCE,
            "the canonical Story Ledger changed during a shadow run; nothing was promoted",
            "isolation",
        )
    if outcome is Outcome.COMPLETED:
        if staged.exists():
            os.replace(staged, ctx.shadow_ledger)
    else:
        work.digest_dir = None
    shutil.rmtree(staging, ignore_errors=True)
    if outcome not in STATUS_OF:
        return RunResult(outcome, run_id, error or str(outcome))

    finished = ctx.clock()
    refs = tuple(
        DomainRunRef(
            domain=r.domain,
            run_dir=_relative(ctx, r.run_dir),
            preflight="blocked" if r.blocked else "clear",
        )
        for r in work.runs
    )
    summary: dict[str, Any] = {"run_id": run_id, "outcome": str(outcome)}
    summary |= pipeline_summary(work.runs)
    summary["domains_not_run"] = [
        str(d) for d in DOMAIN_ORDER if d not in {r.domain for r in work.runs}
    ]
    if work.packet is not None and work.digest is not None and work.markdown is not None:
        summary["daily"] = daily_digest_summary(work.packet, work.digest, work.markdown)
    summary["runtime_seconds"] = round(time.monotonic() - started_clock, 1)
    attempt = Attempt(
        number=len(_attempts(existing)) + 1,
        started_at=started,
        finished_at=finished,
        outcome=outcome,
        error=error,
        error_classification=classification,
        base_commit=base,
        domain_runs=refs,
    )
    record = RunRecord(
        run_id=run_id,
        kind=RunKind.DAILY,
        timezone=ctx.timezone,
        run_date=today,
        status=STATUS_OF[outcome],
        window=work.window if outcome is Outcome.COMPLETED else None,
        domain_runs=refs,
        digest_dir=_relative(ctx, work.digest_dir) if work.digest_dir else None,
        code_version=ctx.code_version,
        config_fingerprint=ctx.config_fingerprint,
        shadow_ledger_before=ledger_before,
        shadow_ledger_after=sha256_of(ctx.shadow_ledger),
        canonical_ledger=canonical,
        summary=summary,
        attempts=(*_attempts(existing), attempt),
    )
    review = daily_review(
        record, outcome=str(outcome), packet=work.packet, digest=work.digest, runs=work.runs
    )
    path = record_path(ctx.state_dir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.parent / REVIEW_FILENAME).write_text(review, encoding="utf-8")
    write_record(ctx.state_dir, record)
    message = error or f"{run_id} completed"
    return _persist(ctx, RunResult(outcome, run_id, message, record, summary), base)


def _daily_work(
    ctx: ShadowContext,
    providers: Callable[[], Providers],
    work: _DailyWork,
    *,
    staged: Path,
    start: datetime | None,
    today: date,
) -> tuple[Outcome, str | None]:
    """The pipeline and the digest. Raises on failure; returns BLOCKED."""
    reg = ctx.registries
    live = providers()
    assert live.search and live.extraction and live.verification and live.daily_writer
    search = FailFastSearchProvider(live.search, stage="search")
    extraction = FailFastModelProvider(live.extraction, stage="extraction")
    verification = FailFastModelProvider(live.verification, stage="verification")
    ledger = StoryLedger(staged, event_types=reg.event_types)
    runs_dir = ctx.state_dir / RUNS_DIRNAME
    for domain in DOMAIN_ORDER:
        run = run_domain(
            domain,
            registries=reg,
            search=search,
            extraction_model=extraction,
            verification_model=verification,
            ledger=ledger,
            runs_dir=runs_dir,
        )
        work.runs.append(run)
        if run.blocked:
            return (
                Outcome.BLOCKED_COLLISION,
                f"{domain}: the CREATE-collision preflight refused the batch "
                f"({len(run.collisions)} possible duplicate pair(s)); nothing was applied",
            )

    end = ctx.clock()
    window = ReportingWindow(
        start=start or end - timedelta(hours=reg.app.shadow.first_window_hours),
        end=end,
        timezone=ctx.timezone,
    )
    if window.digest_date != today:
        raise DigestWindowError(
            f"the run finished on {window.digest_date}, after its day {today} ended; its "
            "verdicts belong to the next daily run"
        )
    verified = read_verified([r.run_dir for r in work.runs])
    outside = [e for r in work.runs for e in r.verified if not window.contains(e.verified_at)]
    if outside:
        raise DigestWindowError(f"{len(outside)} verdict(s) fall outside the run's own window")
    work.window = window
    try:
        packet = assemble_daily_input(
            verified,
            stories=ledger.list_stories(),
            window=window,
            event_types=reg.event_types,
            domains=reg.domains,
            indicators=reg.indicators,
            limits=reg.app.reporting.daily,
        )
    except (DigestInputError, ValidationError) as exc:
        raise DigestWindowError(f"{type(exc).__name__}: {exc}") from exc
    work.packet = packet
    writer = None
    if packet.entries:
        writer = DailyDigestWriter(
            FailFastModelProvider(live.daily_writer, stage="daily_writer"),
            instructions=load_instructions(reg.app.paths.prompts_dir),
            limits=reg.app.reporting.daily,
            pricing=reg.models.stages[DAILY_WRITER_STAGE],
        )
    digest = generate_daily_digest(
        packet,
        writer=writer,
        limits=reg.app.reporting.daily,
        digest_id=new_digest_id(),
        generated_at=ctx.clock(),
    )
    markdown = render_markdown(digest)
    work.digest, work.markdown = digest, markdown
    work.digest_dir = write_digest_artifacts(
        digest,
        packet=packet,
        markdown=markdown,
        digests_dir=ctx.state_dir / DIGESTS_DIRNAME,
    )
    return Outcome.COMPLETED, None


class DigestWindowError(InvalidPacketError):
    """The run's verdicts cannot be reported in its own window."""

    def __init__(self, message: str) -> None:
        super().__init__((message,))


# ---------------------------------------------------------------------------
# Weekly
# ---------------------------------------------------------------------------


def run_weekly(
    ctx: ShadowContext,
    providers: Callable[[], Providers],
    *,
    week_ending: date | None = None,
) -> RunResult:
    """One Weekly shadow run over the retained daily runs. No search, no
    verification, no ledger write."""
    reg = ctx.registries
    started = ctx.clock()
    started_clock = time.monotonic()
    shadow = reg.app.shadow
    end_day = week_ending or latest_closed_week_end(
        started, timezone=ctx.timezone, week_ends_on=shadow.week_ends_on
    )
    try:
        window = weekly_window(end_day, timezone=ctx.timezone, week_ends_on=shadow.week_ends_on)
    except ValueError as exc:
        return RunResult(Outcome.FAILED_CONFIG, f"weekly-{end_day}", str(exc))
    run_id = weekly_run_id(window)
    if window.end > started:
        return RunResult(
            Outcome.FAILED_CONFIG, run_id, f"{run_id} has not closed yet (ends {window.end})"
        )
    try:
        ctx.check_isolation()
        base = ctx.store.verify()
    except (IsolationError, StatePersistenceError) as exc:
        return RunResult(Outcome.FAILED_STATE_PERSISTENCE, run_id, str(exc))
    if (refused := _refusal(ctx, run_id)) is not None:
        return refused
    records = load_records(ctx.state_dir)
    existing = records.get(run_id)
    # Only a blocked day the week covers (or an earlier one) leaves its picture
    # incomplete; a day blocked after the week's end is the next week's concern.
    waiting = [
        r for r in blocked_dailies(records, other_than=run_id) if r.run_date < window.digest_date
    ]
    if waiting:
        return RunResult(
            Outcome.WAITING_ON_BLOCKED,
            run_id,
            f"{run_id} waits on {', '.join(r.run_id for r in waiting)}: the week's picture "
            "is incomplete until the BLOCKED run is resolved",
        )
    dailies = [r for r in completed_dailies(records) if r.window and r.window.start < window.end]
    run_dirs = [ctx.state_dir / ref.run_dir for r in dailies for ref in r.domain_runs]
    canonical = sha256_of(ctx.canonical_ledger)
    ledger_hash = sha256_of(ctx.shadow_ledger)

    packet: WeeklyDigestInput | None = None
    digest: WeeklyDigest | None = None
    markdown: str | None = None
    digest_dir: Path | None = None
    outcome, error, classification = Outcome.COMPLETED, None, None
    try:
        packet = assemble_weekly_input(
            read_verified(run_dirs),
            stories=StoryLedger(ctx.shadow_ledger).list_stories(),
            window=window,
            event_types=reg.event_types,
            domains=reg.domains,
            indicators=reg.indicators,
            limits=reg.app.reporting.weekly,
        )
        writer = None
        if packet.bundles:
            live = providers()
            assert live.weekly_writer is not None
            writer = WeeklyDigestWriter(
                FailFastModelProvider(live.weekly_writer, stage="weekly_writer"),
                instructions=load_weekly_instructions(reg.app.paths.prompts_dir),
                limits=reg.app.reporting.weekly,
                pricing=reg.models.stages[WEEKLY_WRITER_STAGE],
            )
        digest = generate_weekly_digest(
            packet,
            writer=writer,
            limits=reg.app.reporting.weekly,
            digest_id=new_digest_id(),
            generated_at=ctx.clock(),
        )
        markdown = render_weekly_markdown(digest)
        digest_dir = write_weekly_artifacts(
            digest, packet=packet, markdown=markdown, digests_dir=ctx.state_dir / DIGESTS_DIRNAME
        )
    except RunAbortedError as exc:
        outcome, error, classification = Outcome.FAILED_PROVIDER, str(exc), exc.classification
    except ProviderError as exc:
        outcome, error, classification = Outcome.FAILED_PROVIDER, str(exc), exc.classification
    except (
        BlockedRunError,
        DigestInputError,
        DraftValidationError,
        InvalidPacketError,
        ValidationError,
    ) as exc:
        outcome, error = Outcome.FAILED_VALIDATION, f"{type(exc).__name__}: {exc}"
        classification = "validation"
    except Exception as exc:  # the record must still say the run failed
        outcome, error = Outcome.FAILED_PIPELINE, f"{type(exc).__name__}: {exc}"
        classification = "pipeline"

    if sha256_of(ctx.canonical_ledger) != canonical or sha256_of(ctx.shadow_ledger) != ledger_hash:
        return RunResult(
            Outcome.FAILED_STATE_PERSISTENCE,
            run_id,
            "a ledger changed during a weekly run, which never writes one; nothing was recorded",
        )
    kept = digest_dir if outcome is Outcome.COMPLETED else None
    summary: dict[str, Any] = {
        "run_id": run_id,
        "outcome": str(outcome),
        "daily_runs_read": [r.run_id for r in dailies],
        "domain_runs_read": len(run_dirs),
    }
    if packet is not None and digest is not None and markdown is not None:
        summary["weekly"] = weekly_digest_summary(packet, digest, markdown)
    summary["runtime_seconds"] = round(time.monotonic() - started_clock, 1)
    attempt = Attempt(
        number=len(_attempts(existing)) + 1,
        started_at=started,
        finished_at=ctx.clock(),
        outcome=outcome,
        error=error,
        error_classification=classification,
        base_commit=base,
    )
    record = RunRecord(
        run_id=run_id,
        kind=RunKind.WEEKLY,
        timezone=ctx.timezone,
        run_date=window.digest_date,
        status=STATUS_OF[outcome],
        window=window,
        digest_dir=_relative(ctx, kept) if kept else None,
        code_version=ctx.code_version,
        config_fingerprint=ctx.config_fingerprint,
        shadow_ledger_before=ledger_hash,
        shadow_ledger_after=ledger_hash,
        canonical_ledger=canonical,
        summary=summary,
        attempts=(*_attempts(existing), attempt),
    )
    review = weekly_review(record, outcome=str(outcome), packet=packet, digest=digest)
    path = record_path(ctx.state_dir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.parent / REVIEW_FILENAME).write_text(review, encoding="utf-8")
    write_record(ctx.state_dir, record)
    return _persist(
        ctx, RunResult(outcome, run_id, error or f"{run_id} completed", record, summary), base
    )


# ---------------------------------------------------------------------------
# Operator resolution
# ---------------------------------------------------------------------------


def abandon(ctx: ShadowContext, run_id: str, *, reason: str) -> RunResult:
    """Close a BLOCKED run without completing it, releasing later runs.

    Safe because a BLOCKED run applied nothing: abandoning it leaves the
    shadow ledger exactly as it was, and the next daily window starts where
    the last *completed* one ended, so its period is still covered.
    """
    try:
        ctx.check_isolation()
        base = ctx.store.verify()
    except (IsolationError, StatePersistenceError) as exc:
        return RunResult(Outcome.FAILED_STATE_PERSISTENCE, run_id, str(exc))
    record = load_records(ctx.state_dir).get(run_id)
    if record is None or record.status is not RunStatus.BLOCKED:
        status = record.status if record else "no record"
        return RunResult(
            Outcome.FAILED_CONFIG, run_id, f"only a BLOCKED run can be abandoned ({status})"
        )
    if not reason.strip():
        return RunResult(Outcome.FAILED_CONFIG, run_id, "an abandonment needs a reason")
    closed = record.model_copy(
        update={"status": RunStatus.ABANDONED, "resolution": reason, "resolved_at": ctx.clock()}
    )
    write_record(ctx.state_dir, closed)
    return _persist(
        ctx, RunResult(Outcome.ABANDONED, run_id, f"{run_id} abandoned: {reason}", closed), base
    )
