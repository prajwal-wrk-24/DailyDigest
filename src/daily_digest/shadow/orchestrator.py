"""Daily and Weekly shadow runs, end to end (Milestone 9A, ADR-0029).

The production-intended path M9B will schedule. Nothing here re-implements a
stage: a daily run is seven :func:`~daily_digest.shadow.pipeline.run_domain`
calls followed by the existing Daily Digest steps, and a weekly run is the
existing Weekly Digest steps over the retained daily runs.

Daily::

    run id -> its fixed window [D-1 00:00, D 00:00) -> refuse if settled,
      out of order, or waiting on a BLOCKED run
      -> stage a copy of the shadow ledger
      -> all seven domains (verdicts stamped with the run's logical time;
         plans applied to the staged copy only)
      -> assemble (from the domain runs' verdicts) -> writer -> validate -> render
      -> artefacts -> promote the staged ledger -> record (last) -> commit + push

Promotion is the only point the durable ledger changes, and only a COMPLETED
run reaches it. A BLOCKED or FAILED run records what happened and keeps its
diagnostics, but its staged ledger is thrown away and it writes no digest, so
the previous durable state stays authoritative and a retry starts clean.

Windows follow from run ids alone, never from when a run executes or how long
it takes (``records``). The orchestrator reads the clock only to refuse a
window that has not closed and to stamp ``generated_at``; the reporting layer
never reads it.
"""

import hashlib
import os
import subprocess
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from daily_digest.ledger.store import default_ledger_path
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
from daily_digest.reporting.daily import BlockedRunError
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
from daily_digest.shadow.gitstate import (
    PersistenceOutcomeUncertainError,
    RuntimeBusyError,
    StatePersistenceError,
)
from daily_digest.shadow.outcome import RunOutcome, daily_outcome, weekly_outcome
from daily_digest.shadow.pipeline import DomainRun, Registries, StageFailedError, run_domain
from daily_digest.shadow.providers import (
    FailFastModelProvider,
    FailFastSearchProvider,
    RunAbortedError,
)
from daily_digest.shadow.records import (
    EXIT_CODES,
    STATUS_OF,
    Attempt,
    CollisionDecision,
    DomainRunRef,
    Outcome,
    RunIdentityError,
    RunKind,
    RunRecord,
    RunStatus,
    blocked_dailies,
    completed_dailies,
    daily_run_id,
    daily_window,
    latest_closed_week_end,
    local_date,
    logical_stamps,
    week_days,
    weekly_run_id,
    weekly_window,
    window_for,
)
from daily_digest.shadow.review import (
    daily_digest_summary,
    daily_review,
    pipeline_summary,
    weekly_digest_summary,
    weekly_review,
)
from daily_digest.shadow.runtime import SHADOW_LEDGER_DIRNAME, RuntimeStore, sha256_of
from daily_digest.telemetry.context import Stage, command_scope, domain_scope
from daily_digest.verification.consolidation import ConsolidationInvariantError

DOMAIN_ORDER: Final[tuple[MonitoringDomain, ...]] = tuple(MonitoringDomain)
"""All seven V1 domains, in their configured order, every daily run."""

RUNS_DIRNAME: Final = "runs"
DIGESTS_DIRNAME: Final = "digests"


class IsolationError(Exception):
    """The shadow state would touch the canonical Story Ledger."""


@dataclass
class Providers:
    """The live (or, in tests, replayed) providers one run uses."""

    search: SearchProvider | None = None
    extraction: ModelProvider | None = None
    adjudication: ModelProvider | None = None
    verification: ModelProvider | None = None
    daily_writer: ModelProvider | None = None
    weekly_writer: ModelProvider | None = None


@dataclass
class ShadowContext:
    """Everything a run needs that is not a provider."""

    registries: Registries
    store: RuntimeStore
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
    records = ctx.store.records()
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


def _verify_refused(run_id: str, exc: IsolationError | StatePersistenceError) -> RunResult:
    """What a failed ``verify`` is. A busy runtime is not a failure: another command holds the
    lock, nothing was run, and the same command can simply be run again later."""
    if isinstance(exc, RuntimeBusyError):
        return RunResult(
            Outcome.RUNTIME_BUSY,
            run_id,
            f"runtime busy: another DailyDigest command is running against this database "
            f"({exc}). Nothing was run or written; run this command again when it has finished",
        )
    return RunResult(Outcome.FAILED_STATE_PERSISTENCE, run_id, str(exc))


def _uncertain_message(result: RunResult, exc: StatePersistenceError) -> str:
    """What to tell an operator when the commit's fate is unknown. What a rerun does depends
    on what was being committed, so the advice is per outcome: only a COMPLETED window is
    certain to come back as ``ALREADY_COMPLETED`` (no provider spend)."""
    head = f"Persistence outcome is UNCERTAIN ({exc})."
    if result.outcome is Outcome.COMPLETED:
        return (
            f"{head} The completed run may already be durable. Re-run the same command; if it "
            "committed, the rerun will return ALREADY_COMPLETED without provider spend."
        )
    if result.outcome in (Outcome.DECISION_RECORDED, Outcome.ABANDONED):
        return (
            f"{head} The control change may already be durable. Inspect status before "
            "repeating the command."
        )
    return (
        f"{head} The attempt may already be durable. Inspect status before rerunning; a "
        "rerun may legitimately perform provider and model work again."
    )


def _not_durable(result: RunResult, exc: StatePersistenceError) -> RunResult:
    """A run whose final write failed. A connection lost *during the commit* is not a known
    failure: the commit may have reached the server, so the outcome is described as uncertain
    (never retried here) and the operator is told how to find out."""
    if isinstance(exc, PersistenceOutcomeUncertainError):
        message = _uncertain_message(result, exc)
    else:
        message = f"{result.outcome} could not be made durable: {exc}"
    return RunResult(
        Outcome.FAILED_STATE_PERSISTENCE, result.run_id, message, result.record, result.summary
    )


def _persist(
    ctx: ShadowContext, result: RunResult, base: str | None, facts: RunOutcome | None = None
) -> RunResult:
    """Make the run's outcome durable; a failure to do so is the outcome. ``facts`` is the
    attempt's outcome for a store that needs one (``wants_outcome``), else ``None``."""
    status = result.record.status if result.record else "-"
    try:
        ctx.store.persist(
            f"shadow: {result.run_id} {result.outcome} ({status})", base=base, outcome=facts
        )
    except StatePersistenceError as exc:
        return _not_durable(result, exc)
    return result


def _unbuildable_outcome(
    outcome: Outcome, run_id: str, record: RunRecord, summary: dict[str, Any], exc: ValueError
) -> RunResult:
    """The attempt's facts could not be assembled for a store that needs them (an
    inconsistent pipeline result, refused by ``RunOutcome``'s validation). Nothing was
    saved or persisted, so nothing is durable: the result is a persistence failure, as if
    the store had refused the write."""
    return RunResult(
        Outcome.FAILED_STATE_PERSISTENCE,
        run_id,
        f"{outcome} could not be made durable: the run's outcome could not be assembled "
        f"({type(exc).__name__}: {exc}); nothing was recorded",
        record,
        summary,
    )


def _refuse_blocked(records: Sequence[RunRecord]) -> None:
    """Refuse to report a run whose mutation batch the CREATE-collision preflight
    refused (ADR-0019). The run record's domain runs say so; the diagnostic
    ``mutation_preflight.json`` beside the artefacts is never consulted.

    A COMPLETED run cannot have a blocked domain run, so this only fires on a
    record that was altered; it keeps Weekly from reporting such a run.

    Raises:
        BlockedRunError: a run's batch was refused.
    """
    for record in records:
        for ref in record.domain_runs:
            if ref.preflight == "blocked":
                raise BlockedRunError(
                    f"{ref.run_dir} was refused by the CREATE-collision preflight: nothing "
                    "from it reached the Story Ledger, and it cannot be reported until it "
                    "is reviewed"
                )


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


def run_daily(
    ctx: ShadowContext,
    providers: Callable[[], Providers],
    *,
    run_date: date | None = None,
    retry_blocked: bool = False,
) -> RunResult:
    """One Daily shadow run: run date ``D`` (default: today, Asia/Dubai)
    reports the completed day ``[D-1 00:00, D 00:00)``."""
    started = ctx.clock()
    started_clock = time.monotonic()
    day = run_date or local_date(started, timezone=ctx.timezone)
    run_id = daily_run_id(day, timezone=ctx.timezone)
    window = daily_window(day, timezone=ctx.timezone)
    if window.end > started:
        return RunResult(
            Outcome.FAILED_CONFIG,
            run_id,
            f"{run_id} reports {window.local(window.start):%Y-%m-%d}, which has not ended yet",
        )
    try:
        ctx.check_isolation()
        base = ctx.store.verify()
    except (IsolationError, StatePersistenceError) as exc:
        return _verify_refused(run_id, exc)

    if (refused := _refusal(ctx, run_id)) is not None:
        return refused
    records = ctx.store.records()
    existing = records.get(run_id)
    if existing is not None and existing.status is RunStatus.BLOCKED and not retry_blocked:
        return RunResult(
            Outcome.BLOCKED_COLLISION,
            run_id,
            f"{run_id} is BLOCKED by the CREATE-collision preflight and waits for review; "
            "record a reviewed decision and retry it with --retry-blocked, or close it with "
            "`resolve --abandon` (docs/operations/shadow_runbook.md)",
            existing,
        )
    if waiting := blocked_dailies(records, other_than=run_id):
        return RunResult(
            Outcome.WAITING_ON_BLOCKED,
            run_id,
            f"{run_id} waits on {', '.join(r.run_id for r in waiting)}: resolve the BLOCKED "
            "run first (docs/operations/shadow_runbook.md)",
        )
    if later := [r for r in completed_dailies(records) if r.run_date >= day]:
        return RunResult(
            Outcome.FAILED_CONFIG,
            run_id,
            f"{run_id} is out of order: {later[-1].run_id} already completed, and the shadow "
            "ledger's history must stay in window order",
        )
    allowed = frozenset(ctx.store.decisions())

    canonical = sha256_of(ctx.canonical_ledger)
    ledger_before = ctx.store.ledger_version()
    ctx.store.stage_ledger()

    work = _DailyWork()
    outcome, error, classification = Outcome.COMPLETED, None, None
    try:
        with command_scope(
            run_id=run_id, run_kind="daily", attempt_number=len(_attempts(existing)) + 1
        ):
            outcome, error = _daily_work(ctx, providers, work, window=window, allowed=allowed)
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
        ctx.store.promote_staged_ledger()
    else:
        work.digest_dir = None
    ctx.store.discard_staged_ledger()
    if outcome not in STATUS_OF:
        return RunResult(outcome, run_id, error or str(outcome))

    finished = ctx.clock()
    refs = tuple(
        DomainRunRef(
            domain=r.domain,
            run_dir=_relative(ctx, r.run_dir),
            preflight="blocked" if r.blocked else "flagged" if r.possible_duplicates else "clear",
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
        waivers_used=tuple(fp for r in work.runs for fp in r.waived),
    )
    record = RunRecord(
        run_id=run_id,
        kind=RunKind.DAILY,
        timezone=ctx.timezone,
        run_date=day,
        status=STATUS_OF[outcome],
        window=window,
        domain_runs=refs,
        digest_dir=_relative(ctx, work.digest_dir) if work.digest_dir else None,
        code_version=ctx.code_version,
        config_fingerprint=ctx.config_fingerprint,
        shadow_ledger_before=ledger_before,
        shadow_ledger_after=ctx.store.ledger_version(),
        canonical_ledger=canonical,
        summary=summary,
        attempts=(*_attempts(existing), attempt),
    )
    review = daily_review(
        record, outcome=str(outcome), packet=work.packet, digest=work.digest, runs=work.runs
    )
    facts = None
    if ctx.store.wants_outcome:
        completed = outcome is Outcome.COMPLETED
        try:
            facts = daily_outcome(
                root=ctx.state_dir,
                run_id=run_id,
                attempt=attempt,
                runs=work.runs,
                refs=refs,
                digest=work.digest if completed else None,
                markdown=work.markdown if completed else None,
                digest_dir=work.digest_dir,
            )
        except ValueError as exc:
            return _unbuildable_outcome(outcome, run_id, record, summary, exc)
    ctx.store.save_record(record, review=review)
    message = error or f"{run_id} completed"
    return _persist(ctx, RunResult(outcome, run_id, message, record, summary), base, facts)


def _daily_work(
    ctx: ShadowContext,
    providers: Callable[[], Providers],
    work: _DailyWork,
    *,
    window: ReportingWindow,
    allowed: frozenset[str],
) -> tuple[Outcome, str | None]:
    """The pipeline and the digest. Raises on failure; returns BLOCKED."""
    reg = ctx.registries
    live = providers()
    assert live.search and live.extraction and live.verification and live.daily_writer
    assert live.adjudication
    search = FailFastSearchProvider(live.search, stage="search", call_stage=Stage.COLLECTION)
    # The targeted verification searches share the collection provider; only their
    # telemetry label differs (ADR-0032). A failure still aborts as a "search" failure.
    evidence = FailFastSearchProvider(
        live.search, stage="search", call_stage=Stage.VERIFICATION_EVIDENCE
    )
    extraction = FailFastModelProvider(
        live.extraction, stage="extraction", call_stage=Stage.CANDIDATE_EXTRACTION
    )
    adjudication = FailFastModelProvider(
        live.adjudication,
        stage="duplicate_adjudication",
        call_stage=Stage.DUPLICATE_ADJUDICATION,
    )
    # Earlier decisions live on the shadow branch, so the exact same pair of
    # pages is never adjudicated twice (ADR-0030).
    cache = ctx.store.adjudication_cache()
    verification = FailFastModelProvider(
        live.verification, stage="verification", call_stage=Stage.VERIFICATION
    )
    ledger = ctx.store.open_staged_ledger(reg.event_types)
    runs_dir = ctx.state_dir / RUNS_DIRNAME
    stamps: Iterator[datetime] = logical_stamps(window)
    for domain in DOMAIN_ORDER:
        with domain_scope(str(domain)):
            run = run_domain(
                domain,
                registries=reg,
                search=search,
                extraction_model=extraction,
                verification_model=verification,
                ledger=ledger,
                runs_dir=runs_dir,
                stamps=stamps,
                allowed=allowed,
                adjudication_model=adjudication,
                adjudication_cache=cache,
                evidence_search=evidence,
            )
        work.runs.append(run)
        if run.blocked:
            return (
                Outcome.BLOCKED_COLLISION,
                f"{domain}: the CREATE-collision preflight refused the batch "
                f"({len(run.collisions)} possible duplicate pair(s)); nothing was applied",
            )

    verified = tuple(event for run in work.runs for event in run.verified)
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
            FailFastModelProvider(
                live.daily_writer, stage="daily_writer", call_stage=Stage.DAILY_WRITER
            ),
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
    """One Weekly shadow run over the seven daily runs whose windows make up
    its week. No search, no verification, no ledger write."""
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
        return _verify_refused(run_id, exc)
    if (refused := _refusal(ctx, run_id)) is not None:
        return refused
    records = ctx.store.records()
    existing = records.get(run_id)
    # A blocked day the week covers, or an earlier one, leaves its picture
    # incomplete; a day blocked after the week's end is the next week's concern.
    waiting = [r for r in blocked_dailies(records, other_than=run_id) if r.run_date <= end_day]
    if waiting:
        return RunResult(
            Outcome.WAITING_ON_BLOCKED,
            run_id,
            f"{run_id} waits on {', '.join(r.run_id for r in waiting)}: the week's picture "
            "is incomplete until the BLOCKED run is resolved",
        )
    days = {day: records.get(daily_run_id(day, timezone=ctx.timezone)) for day in week_days(window)}
    unsettled = [
        daily_run_id(day, timezone=ctx.timezone)
        for day, record in days.items()
        if record is None or record.status not in (RunStatus.COMPLETED, RunStatus.ABANDONED)
    ]
    if unsettled:
        return RunResult(
            Outcome.WAITING_ON_DAILY,
            run_id,
            f"{run_id} is made of seven daily windows, and {', '.join(unsettled)} has not "
            "completed: run or retry it, or abandon it (runbook section 5)",
        )
    dailies = [r for r in completed_dailies(records) if r.run_date <= end_day]
    canonical = sha256_of(ctx.canonical_ledger)
    ledger_hash = ctx.store.ledger_version()

    packet: WeeklyDigestInput | None = None
    digest: WeeklyDigest | None = None
    markdown: str | None = None
    digest_dir: Path | None = None
    outcome, error, classification = Outcome.COMPLETED, None, None
    try:
        _refuse_blocked(dailies)
        packet = assemble_weekly_input(
            ctx.store.verified_developments(dailies),
            stories=ctx.store.stories(),
            window=window,
            event_types=reg.event_types,
            domains=reg.domains,
            indicators=reg.indicators,
            limits=reg.app.reporting.weekly,
        )
        with command_scope(
            run_id=run_id, run_kind="weekly", attempt_number=len(_attempts(existing)) + 1
        ):
            writer = None
            if packet.bundles:
                live = providers()
                assert live.weekly_writer is not None
                writer = WeeklyDigestWriter(
                    FailFastModelProvider(
                        live.weekly_writer, stage="weekly_writer", call_stage=Stage.WEEKLY_WRITER
                    ),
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

    if sha256_of(ctx.canonical_ledger) != canonical or ctx.store.ledger_version() != ledger_hash:
        return RunResult(
            Outcome.FAILED_STATE_PERSISTENCE,
            run_id,
            "a ledger changed during a weekly run, which never writes one; nothing was recorded",
        )
    kept = digest_dir if outcome is Outcome.COMPLETED else None
    summary: dict[str, Any] = {
        "run_id": run_id,
        "outcome": str(outcome),
        "days": {
            day.isoformat(): str(record.status) if record else "none"
            for day, record in days.items()
        },
        "daily_runs_read": [r.run_id for r in dailies],
        "domain_runs_read": sum(len(r.domain_runs) for r in dailies),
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
    facts = None
    if ctx.store.wants_outcome:
        completed = outcome is Outcome.COMPLETED
        try:
            facts = weekly_outcome(
                root=ctx.state_dir,
                run_id=run_id,
                attempt=attempt,
                digest=digest if completed else None,
                markdown=markdown if completed else None,
                digest_dir=kept,
            )
        except ValueError as exc:
            return _unbuildable_outcome(outcome, run_id, record, summary, exc)
    ctx.store.save_record(record, review=review)
    return _persist(
        ctx,
        RunResult(outcome, run_id, error or f"{run_id} completed", record, summary),
        base,
        facts,
    )


# ---------------------------------------------------------------------------
# Operator decisions
# ---------------------------------------------------------------------------


def _operator_base(ctx: ShadowContext, run_id: str) -> tuple[str | None, RunResult | None]:
    try:
        ctx.check_isolation()
        return ctx.store.verify(), None
    except (IsolationError, StatePersistenceError) as exc:
        return None, _verify_refused(run_id, exc)


def abandon(ctx: ShadowContext, run_id: str, *, reason: str) -> RunResult:
    """Close a daily run that cannot complete - BLOCKED, FAILED, or a closed
    day that never ran - releasing later runs.

    Safe because such a day applied nothing: the shadow ledger is exactly as
    it was, and the next daily run's search (7-day freshness) finds the day's
    news again, reporting it in its own window.
    """
    base, refused = _operator_base(ctx, run_id)
    if refused is not None:
        return refused
    try:
        window = window_for(run_id, timezone=ctx.timezone)
    except RunIdentityError as exc:
        return RunResult(Outcome.FAILED_CONFIG, run_id, str(exc))
    if not run_id.startswith("shadow-daily-"):
        return RunResult(Outcome.FAILED_CONFIG, run_id, "only a daily run can be abandoned")
    if not reason.strip():
        return RunResult(Outcome.FAILED_CONFIG, run_id, "an abandonment needs a reason")
    record = ctx.store.records().get(run_id)
    now = ctx.clock()
    if record is not None and record.status in (RunStatus.COMPLETED, RunStatus.ABANDONED):
        return RunResult(
            Outcome.FAILED_CONFIG, run_id, f"{run_id} is {record.status}; nothing to abandon"
        )
    if record is None:
        if window.end > now:
            return RunResult(Outcome.FAILED_CONFIG, run_id, f"{run_id} has not ended yet")
        record = RunRecord(
            run_id=run_id,
            kind=RunKind.DAILY,
            timezone=ctx.timezone,
            run_date=window.local(window.end).date(),
            status=RunStatus.ABANDONED,
            window=window,
            config_fingerprint=ctx.config_fingerprint,
            code_version=ctx.code_version,
        )
    closed = record.model_copy(
        update={"status": RunStatus.ABANDONED, "resolution": reason, "resolved_at": now}
    )
    ctx.store.save_record(closed)
    return _persist(
        ctx, RunResult(Outcome.ABANDONED, run_id, f"{run_id} abandoned: {reason}", closed), base
    )


def allow_distinct(
    ctx: ShadowContext, run_id: str, *, fingerprint: str, reviewer: str, reason: str
) -> RunResult:
    """Record a person's reviewed decision that one collision pair is two
    distinct developments.

    Only a pair a BLOCKED run actually reported can be decided, one pair per
    decision, identified by its fingerprint. The decision changes nothing
    else: the run stays BLOCKED until it is retried, and every other pair
    still blocks.
    """
    base, refused = _operator_base(ctx, run_id)
    if refused is not None:
        return refused
    record = ctx.store.records().get(run_id)
    if record is None or record.status is not RunStatus.BLOCKED:
        status = record.status if record else "no record"
        return RunResult(
            Outcome.FAILED_CONFIG, run_id, f"only a BLOCKED run's pair can be decided ({status})"
        )
    pairs = record.collision_pairs()
    pair = pairs.get(fingerprint)
    if pair is None:
        return RunResult(
            Outcome.FAILED_CONFIG,
            run_id,
            f"{fingerprint} is not a pair {run_id} reported: {', '.join(sorted(pairs)) or 'none'}",
        )
    if pair.hard:
        return RunResult(
            Outcome.FAILED_CONFIG,
            run_id,
            f"{fingerprint} is a hard release-identity collision ({', '.join(pair.reasons)}): "
            "one indicator release and reference period is one story (ADR-0024), so no "
            "reviewer can allow two. Nothing was recorded. The run stays BLOCKED; close it "
            f"with `resolve --run {run_id} --abandon --reason ...` "
            "(docs/operations/shadow_runbook.md)",
        )
    if not reviewer.strip() or not reason.strip():
        return RunResult(Outcome.FAILED_CONFIG, run_id, "a decision needs a reviewer and a reason")
    if fingerprint in ctx.store.decisions():
        return RunResult(Outcome.FAILED_CONFIG, run_id, f"{fingerprint} is already decided")
    decision = CollisionDecision(
        fingerprint=fingerprint,
        run_id=run_id,
        reviewer=reviewer,
        reason=reason,
        decided_at=ctx.clock(),
        headlines=pair.headlines,
        sources=pair.sources,
        collision_reasons=pair.reasons,
    )
    ctx.store.save_decision(decision)
    result = RunResult(
        Outcome.DECISION_RECORDED,
        run_id,
        f"{fingerprint} recorded ALLOW_DISTINCT by {reviewer}; retry {run_id} with --retry-blocked",
        record,
    )
    status = "ALLOW_DISTINCT"
    try:
        ctx.store.persist(f"shadow: {status} {fingerprint} for {run_id}", base=base)
    except StatePersistenceError as exc:
        return _not_durable(result, exc)
    return result
