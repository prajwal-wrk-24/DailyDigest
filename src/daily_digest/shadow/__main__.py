"""The shadow operation command (Milestone 9A, ADR-0029).

    python -m daily_digest.shadow init    --state-dir shadow-state
    python -m daily_digest.shadow daily   --state-dir shadow-state [--date D]
                                          [--retry-blocked]
        # reports [D-1 00:00, D 00:00) Asia/Dubai; D defaults to today
    python -m daily_digest.shadow weekly  --state-dir shadow-state [--week-ending YYYY-MM-DD]
    python -m daily_digest.shadow status  --state-dir shadow-state
    python -m daily_digest.shadow resolve --state-dir shadow-state --run <run_id>
                                          --abandon --reason "..."
    python -m daily_digest.shadow allow-distinct --state-dir shadow-state --run <run_id>
                                          --fingerprint cfp_... --reviewer NAME --reason "..."

**The runtime is chosen explicitly** with ``--runtime``. ``git`` (the default, and the only
one the scheduled M9B workflow uses) keeps state on the shadow branch: ``--state-dir`` is a
checkout of it (``shadow.state_branch`` in ``config/app.yaml``) and every outcome is committed
and pushed from it. ``--local-only`` runs on a plain directory and pushes nothing -
development only, never the scheduled path.

``--runtime postgres`` keeps state in PostgreSQL (ADR-0031). The database is named by
``DAILYDIGEST_RUNTIME_DATABASE_URL`` (a DSN with no password: libpq finds it in ``~/.pgpass``;
use the runtime role, not the migration role), ``--state-dir`` is only where run artefacts
and review packets are written, and the database must already be migrated
(``python -m daily_digest.db migrate``): a command never migrates. Daily and Weekly then
record provider-call telemetry (ADR-0032) on a second connection; ``status`` is a read that
does not wait for, or take, the runtime lock.

    python -m daily_digest.shadow import-state  --source-dir DIR [--dry-run]
    python -m daily_digest.shadow verify-import --source-dir DIR

``import-state`` copies a prepared Git state directory (a clean checkout of one ``shadow-state``
commit, whose top level is DIR) into an EMPTY PostgreSQL runtime database in one transaction, and
commits only if the result reconciles with the source row by row; ``--dry-run`` does all of it
and rolls back instead of committing. ``verify-import`` re-checks a database against its source
and changes nothing. A directory that is not a Git checkout is refused unless
``--allow-plain-directory`` is given. Both use ``DAILYDIGEST_RUNTIME_DATABASE_URL`` (the runtime
role: no owner privilege is needed). Neither fetches a remote, and neither is part of a Daily or
a Weekly. Exit: 0 done; 2 the source or the target is not importable, or arguments are wrong; 7
the database failed, or does not hold the source's state; 9 runtime busy.

Exit codes: 0 COMPLETED, ALREADY_COMPLETED, ABANDONED or DECISION_RECORDED;
1 FAILED_PIPELINE; 2 FAILED_CONFIG; 3 BLOCKED_COLLISION; 4 WAITING_ON_BLOCKED;
5 FAILED_PROVIDER; 6 FAILED_VALIDATION; 7 FAILED_STATE_PERSISTENCE;
8 WAITING_ON_DAILY; 9 RUNTIME_BUSY (another command holds the PostgreSQL runtime lock:
nothing ran, run it again). Nothing is delivered to
anyone: digests are written for human review only.
"""

import argparse
import json
import os
from collections.abc import Callable
from contextlib import ExitStack
from datetime import date
from pathlib import Path

import httpx
import psycopg
from pydantic import SecretStr, ValidationError

from daily_digest.config import Settings, load_pricing_config
from daily_digest.config.errors import ConfigError
from daily_digest.config.schema import PricingConfig
from daily_digest.db.telemetry import PostgresTelemetrySink
from daily_digest.extraction.extractor import EXTRACTION_STAGE
from daily_digest.ledger.store import default_ledger_path
from daily_digest.logging_setup import configure_logging
from daily_digest.providers.brave import BraveSearchProvider
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.reporting.context import PROMPT_FILENAME
from daily_digest.reporting.weekly_context import WEEKLY_PROMPT_FILENAME
from daily_digest.reporting.weekly_writer import WEEKLY_WRITER_STAGE
from daily_digest.reporting.writer import DAILY_WRITER_STAGE
from daily_digest.shadow.equivalence import InputConfig
from daily_digest.shadow.gitstate import (
    GitStateStore,
    LocalStateStore,
    StatePersistenceError,
    write_layout,
)
from daily_digest.shadow.import_postgres import (
    ImportBusyError,
    ImportRefusedError,
    ImportReport,
    describe_target,
    import_state,
    verify_import,
)
from daily_digest.shadow.importer import SourceStateError
from daily_digest.shadow.orchestrator import (
    Providers,
    RunResult,
    ShadowContext,
    abandon,
    allow_distinct,
    code_version,
    config_fingerprint,
    run_daily,
    run_weekly,
)
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.postgres import PostgresRuntimeStore
from daily_digest.shadow.records import EXIT_CODES, Outcome
from daily_digest.shadow.runtime import RuntimeStore
from daily_digest.telemetry.client import Observer, TelemetryClient
from daily_digest.telemetry.observe import brave_observation, openai_observation
from daily_digest.telemetry.sink import TelemetrySink
from daily_digest.verification.adjudication import ADJUDICATION_STAGE
from daily_digest.verification.adjudication import PROMPT_FILENAME as ADJUDICATION_PROMPT_FILENAME
from daily_digest.verification.verifier import VERIFICATION_STAGE

RUNTIME_DSN_ENV = "DAILYDIGEST_RUNTIME_DATABASE_URL"
"""The PostgreSQL runtime's DSN (``--runtime postgres``). Not ``DAILYDIGEST_DATABASE_URL``,
which is the migration role's, and never ``DAILYDIGEST_TEST_DATABASE_URL``, which is tests'."""
RUNTIMES = ("git", "postgres")
IMPORT_COMMANDS = ("import-state", "verify-import")
SOL_TIMEOUT_SECONDS = 300.0
FLEX_SOL_TIMEOUT_SECONDS = 900.0
"""Per-request timeout for a Sol stage on Flex, which may queue before it starts. OpenAI's
Flex guide advises raising the timeout and uses 15 minutes in its examples."""
MODEL_TIMEOUT_SECONDS = 30.0
"""``OpenAIProvider``'s own default timeout, which the Luna stages use. Stated here only so a
telemetry client, which replaces the provider's own, can be given the same value."""
"""Per-request timeout for every Sol stage: verification at high reasoning effort
and both writers. The provider default (30 s) is sized for Luna; the M9A live
readiness run showed one verification call exceed it three times. The Daily
and Weekly commands already give their Sol writer the same 300 s."""
REQUIRED_STAGES = (
    EXTRACTION_STAGE,
    ADJUDICATION_STAGE,
    VERIFICATION_STAGE,
    DAILY_WRITER_STAGE,
    WEEKLY_WRITER_STAGE,
)


def _set(secret: SecretStr | None) -> bool:
    return secret is not None and bool(secret.get_secret_value())


def preflight(kind: str, settings: Settings, registries: Registries) -> list[str]:
    """What a run lacks, checked locally before any paid call. Secrets are
    checked for presence only and never printed."""
    problems = []
    if kind == "daily" and not _set(settings.brave_search_api_key):
        problems.append("BRAVE_SEARCH_API_KEY is not set")
    if not _set(settings.openai_api_key):
        problems.append("OPENAI_API_KEY is not set")
    app = registries.app
    if kind == "daily" and app.collection.search_provider != "brave":
        problems.append(
            f"collection.search_provider is {app.collection.search_provider!r}; shadow runs "
            "use the production default, brave"
        )
    for stage in REQUIRED_STAGES:
        configured = registries.models.stages.get(stage)
        if configured is None:
            problems.append(f"config/models.yaml has no {stage!r} stage")
        elif configured.provider != "openai":
            problems.append(f"stage {stage!r} is not served by openai (ADR-0013)")
    prompts = Path(app.paths.prompts_dir)
    needed = [PROMPT_FILENAME, WEEKLY_PROMPT_FILENAME, "verification.md"]
    needed.append(ADJUDICATION_PROMPT_FILENAME)
    needed += [profile.extraction_prompt for profile in registries.domains.domains.values()]
    problems += [
        f"prompt {prompts / name} is missing" for name in needed if not (prompts / name).exists()
    ]
    return problems


def live_providers(
    settings: Settings,
    registries: Registries,
    telemetry: TelemetrySink | None = None,
    pricing: PricingConfig | None = None,
    *,
    stack: ExitStack | None = None,
) -> Callable[[], Providers]:
    """Build the real providers, only when a run needs them.

    With no ``telemetry`` sink (the only way a command runs today) the providers are built
    exactly as before, and no pricing configuration is read or needed. With one, each is
    given an ``httpx`` client that reports every actual request to the sink (ADR-0032),
    constructed with the timeout the provider would have used itself; the providers and
    their retry loops are otherwise the same.

    Telemetry needs the estimated list prices, and the caller loads them
    (``load_pricing_config``) only when it enables telemetry, so a malformed ``pricing.yaml``
    stops a telemetry-enabled command before any provider call and never touches a command
    that has no sink. A sink without prices, or prices without a sink, is a programming
    error and raises here rather than silently running unpriced or unobserved.

    **Ownership.** A provider closes only an ``httpx`` client it made itself, so the telemetry
    clients this function creates are owned by the caller's ``stack``: each is entered on it
    when the providers are built, and closed (once) when the stack unwinds, before the sink
    and the store that were entered earlier. Providers built without telemetry are exactly
    as they were and own their clients.
    """
    if (telemetry is None) != (pricing is None):
        raise ValueError("telemetry needs both a sink and a pricing configuration, or neither")
    if telemetry is not None and stack is None:
        raise ValueError("telemetry clients need an ExitStack that will close them")

    def build() -> Providers:
        app, stages = registries.app, registries.models.stages
        verification = stages[VERIFICATION_STAGE]
        daily, weekly = stages[DAILY_WRITER_STAGE], stages[WEEKLY_WRITER_STAGE]

        def client(observe: Observer, timeout: float) -> httpx.Client | None:
            if telemetry is None:
                return None
            assert pricing is not None and stack is not None  # checked together above
            return stack.enter_context(
                TelemetryClient(sink=telemetry, observe=observe, pricing=pricing, timeout=timeout)
            )

        def openai(
            model: str, timeout: float, effort: str | None = None, tier: str | None = None
        ) -> OpenAIProvider:
            return OpenAIProvider(
                settings.openai_api_key,
                model=model,
                reasoning_effort=effort,
                service_tier=tier,
                timeout_seconds=timeout,
                client=client(openai_observation, timeout),
            )

        brave_timeout = app.collection.request_timeout_seconds
        return Providers(
            search=BraveSearchProvider(
                settings.brave_search_api_key,
                timeout_seconds=brave_timeout,
                max_attempts=app.collection.max_retry_attempts,
                client=client(brave_observation, brave_timeout),
            ),
            extraction=openai(stages[EXTRACTION_STAGE].model, MODEL_TIMEOUT_SECONDS),
            adjudication=openai(stages[ADJUDICATION_STAGE].model, MODEL_TIMEOUT_SECONDS),
            verification=openai(
                verification.model,
                FLEX_SOL_TIMEOUT_SECONDS
                if verification.service_tier == "flex"
                else SOL_TIMEOUT_SECONDS,
                verification.reasoning_effort,
                "flex" if verification.service_tier == "flex" else None,
            ),
            daily_writer=openai(daily.model, SOL_TIMEOUT_SECONDS, daily.reasoning_effort),
            weekly_writer=openai(weekly.model, SOL_TIMEOUT_SECONDS, weekly.reasoning_effort),
        )

    return build


def summary_markdown(result: RunResult) -> str:
    """The run summary a person reads first: in the job summary and on stdout."""
    s = result.summary
    lines = [
        f"## Shadow run `{result.run_id}`: **{result.outcome}** (exit {result.exit_code})",
        "",
        result.message,
        "",
    ]
    record = result.record
    if record is not None and record.window is not None:
        w = record.window
        lines.append(
            f"- window ({w.timezone}): {w.local(w.start):%Y-%m-%d %H:%M} to "
            f"{w.local(w.end):%Y-%m-%d %H:%M}"
        )
    for key in (
        "domains_run", "domains_not_run", "searches", "raw_results", "luna_candidates",
        "developments_verified", "verdicts", "plans", "ledger_created", "ledger_updated",
        "reportable", "errors", "collision", "duplicate_adjudication", "retries", "usage",
        "daily_runs_read",
        "daily", "weekly", "runtime_seconds",
    ):  # fmt: skip
        if key in s:
            lines.append(f"- {key}: {json.dumps(s[key], sort_keys=True)}")
    if record is not None:
        lines.append(f"- record: `shadow_runs/{record.run_id}/record.json`")
        lines.append(f"- review: `shadow_runs/{record.run_id}/review.md`")
        if record.digest_dir:
            lines.append(f"- digest: `{record.digest_dir}/`")
    return "\n".join(lines) + "\n"


def _report(result: RunResult) -> int:
    text = summary_markdown(result)
    print(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"outcome={result.outcome}\nrun_id={result.run_id}\n")
    return result.exit_code


def _failed(outcome: Outcome, run_id: str, message: str) -> int:
    return _report(RunResult(outcome, run_id, message))


def _store_for(args: argparse.Namespace, app_branch: str, stack: ExitStack) -> RuntimeStore:
    """The runtime the command selected, owned (and closed) by ``stack``."""
    if args.runtime == "postgres":
        return stack.enter_context(PostgresRuntimeStore(args.runtime_dsn, args.state_dir))
    if args.local_only:
        return LocalStateStore(args.state_dir)
    return GitStateStore(args.state_dir, branch=app_branch, remote=args.remote)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.shadow",
        description="Scheduled shadow operation: persistent shadow state, never delivered.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "daily", "weekly", "status", "resolve", "allow-distinct"):
        sub = commands.add_parser(name)
        sub.add_argument("--state-dir", type=Path, required=True)
        sub.add_argument(
            "--runtime",
            choices=RUNTIMES,
            default="git",
            help=f"where run state lives (default: git; postgres needs ${RUNTIME_DSN_ENV})",
        )
        sub.add_argument(
            "--local-only",
            action="store_true",
            help="a plain directory, nothing pushed: development only",
        )
        if name == "init":
            sub.add_argument("--remote", default="origin")
        if name in ("daily", "weekly", "resolve", "allow-distinct"):
            sub.add_argument("--remote", default="origin")
        if name == "daily":
            sub.add_argument("--date", type=date.fromisoformat, default=None)
            sub.add_argument("--retry-blocked", action="store_true")
        if name == "weekly":
            sub.add_argument("--week-ending", type=date.fromisoformat, default=None)
        if name == "resolve":
            sub.add_argument("--run", required=True)
            sub.add_argument("--abandon", action="store_true", required=True)
            sub.add_argument("--reason", required=True)
        if name == "allow-distinct":
            sub.add_argument("--run", required=True)
            sub.add_argument("--fingerprint", required=True)
            sub.add_argument("--reviewer", required=True)
            sub.add_argument("--reason", required=True)
    for name in IMPORT_COMMANDS:
        sub = commands.add_parser(name)
        sub.add_argument(
            "--source-dir",
            type=Path,
            required=True,
            help="a prepared shadow state: a clean Git checkout of one commit (its top level)",
        )
        sub.add_argument(
            "--allow-plain-directory",
            action="store_true",
            help="accept a source directory that is not a Git checkout (never assumed)",
        )
        if name == "import-state":
            sub.add_argument(
                "--dry-run",
                action="store_true",
                help="do everything in the same transaction, then roll back: nothing is imported",
            )
    return parser


def _import_command(args: argparse.Namespace, registries: Registries) -> int:
    """``import-state`` and ``verify-import``: explicit, operator-driven, never part of a run."""
    dsn = os.environ.get(RUNTIME_DSN_ENV)
    if not dsn:
        return _failed(
            Outcome.FAILED_CONFIG,
            args.command,
            f"{args.command} needs {RUNTIME_DSN_ENV} (the runtime role; libpq reads ~/.pgpass)",
        )
    config = InputConfig.of(registries)
    dry_run = bool(getattr(args, "dry_run", False))
    mode = "DRY RUN (nothing will be committed)" if dry_run else "EXECUTE"
    print(
        f"{args.command}: {mode if args.command == 'import-state' else 'read only'}\n"
        f"  source: {args.source_dir.resolve()}\n"
        f"  target: {describe_target(dsn)}"
    )
    try:
        if args.command == "verify-import":
            problems = verify_import(
                dsn, args.source_dir, config=config, allow_plain=args.allow_plain_directory
            )
            if problems:
                lines = "\n".join(f"  {problem}" for problem in problems[:50])
                return _failed(
                    Outcome.FAILED_STATE_PERSISTENCE,
                    args.command,
                    f"the database does not hold the source's state ({len(problems)} "
                    f"difference(s)):\n{lines}",
                )
            print("verify-import: the database holds exactly the source's logical state")
            return 0
        report = import_state(
            dsn,
            args.source_dir,
            config=config,
            allow_plain=args.allow_plain_directory,
            dry_run=dry_run,
        )
    except SourceStateError as exc:
        return _failed(Outcome.FAILED_CONFIG, args.command, f"the source: {exc}")
    except ImportBusyError as exc:
        return _failed(Outcome.RUNTIME_BUSY, args.command, str(exc))
    except ImportRefusedError as exc:
        return _failed(Outcome.FAILED_CONFIG, args.command, str(exc))
    except psycopg.Error as exc:
        return _failed(
            Outcome.FAILED_STATE_PERSISTENCE,
            args.command,
            f"{type(exc).__name__}: {exc}"
            + (
                ""
                if dry_run
                else "\n  if the connection was lost at the commit, run verify-import to see "
                "whether the import landed (a second import is refused either way)"
            ),
        )
    _print_import(report)
    return 0


def _print_import(report: ImportReport) -> None:
    where = f"commit {report.commit}, tree {report.tree}" if report.commit else "not a Git checkout"
    versions = f"version {report.version}, ledger_version {report.ledger_version}"
    if report.dry_run:
        print(
            f"import-state --dry-run: WOULD import {report.source} ({versions}); nothing was "
            "committed and the database is unchanged (its import id sequence may have advanced)"
        )
    else:
        print(f"import-state: imported {report.source} as import {report.import_id} ({versions})")
    print(f"  source: {where}\n  fingerprint: {report.fingerprint}")
    if report.inputs is not None:
        inputs = report.inputs
        print(
            f"  compared the Daily input of {inputs.daily_inputs} completed day(s) and the "
            f"Weekly input of {len(inputs.weekly_inputs)} week(s) "
            f"({len(inputs.weekly_with_stories)} with stories), equal on both sides"
        )
    print(json.dumps(report.counts, sort_keys=True))


def _runtime_problem(args: argparse.Namespace) -> str | None:
    """Why the selected runtime cannot serve this command, checked before anything is opened."""
    if args.runtime != "postgres":
        return None
    if args.local_only:
        return "--local-only is for the git runtime; it cannot be combined with --runtime postgres"
    if args.command == "init":
        return (
            "init prepares git shadow state; the PostgreSQL runtime is prepared with "
            "`python -m daily_digest.db migrate`"
        )
    if not os.environ.get(RUNTIME_DSN_ENV):
        return (
            f"--runtime postgres needs {RUNTIME_DSN_ENV} (a DSN for the runtime role; "
            "libpq reads the password from ~/.pgpass)"
        )
    return None


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    settings = Settings()
    try:
        registries = load_registries(settings.config_dir)
    except (ConfigError, ValidationError, OSError) as exc:
        return _failed(Outcome.FAILED_CONFIG, args.command, f"configuration: {exc}")
    app = registries.app
    configure_logging(app.logging.level, app.logging.format)

    if args.command in IMPORT_COMMANDS:
        return _import_command(args, registries)
    if problem := _runtime_problem(args):
        return _failed(Outcome.FAILED_CONFIG, args.command, problem)
    args.runtime_dsn = os.environ.get(RUNTIME_DSN_ENV) if args.runtime == "postgres" else None

    # Everything a command opens is entered on this stack and closed, in reverse, however it
    # ends: provider clients, then the telemetry sink, then the store (which releases the
    # PostgreSQL runtime lock). Nothing here connects to anything until a run needs it.
    with ExitStack() as stack:
        store = _store_for(args, app.shadow.state_branch, stack)
        if args.command == "init":
            try:
                if isinstance(store, GitStateStore):
                    commit = store.initialise()
                else:
                    write_layout(args.state_dir, branch=app.shadow.state_branch)
                    commit = None
            except StatePersistenceError as exc:
                return _failed(Outcome.FAILED_STATE_PERSISTENCE, "init", str(exc))
            print(f"shadow state initialised in {args.state_dir} ({commit or 'local only'})")
            return 0

        ctx = ShadowContext(
            registries=registries,
            store=store,
            canonical_ledger=default_ledger_path(app.paths.state_dir),
            config_fingerprint=config_fingerprint(
                Path(settings.config_dir), Path(app.paths.prompts_dir)
            ),
            code_version=code_version(Path.cwd()),
        )
        if args.command == "status":
            return _status(store)
        if args.command == "resolve":
            return _report(abandon(ctx, args.run, reason=args.reason))
        if args.command == "allow-distinct":
            return _report(
                allow_distinct(
                    ctx,
                    args.run,
                    fingerprint=args.fingerprint,
                    reviewer=args.reviewer,
                    reason=args.reason,
                )
            )

        if problems := preflight(args.command, settings, registries):
            return _failed(Outcome.FAILED_CONFIG, args.command, "; ".join(problems))
        if args.runtime_dsn is None:
            providers = live_providers(settings, registries)
        else:
            # Telemetry is enabled for a PostgreSQL run, and only then is pricing needed: a
            # malformed price file stops the command here, before any provider exists.
            try:
                pricing = load_pricing_config(settings.config_dir)
            except (ConfigError, ValidationError, OSError) as exc:
                return _failed(Outcome.FAILED_CONFIG, args.command, f"pricing configuration: {exc}")
            sink = stack.enter_context(PostgresTelemetrySink(args.runtime_dsn))
            providers = live_providers(settings, registries, sink, pricing, stack=stack)
        if args.command == "daily":
            result = run_daily(ctx, providers, run_date=args.date, retry_blocked=args.retry_blocked)
        else:
            result = run_weekly(ctx, providers, week_ending=args.week_ending)
        return _report(result)


def _status(store: RuntimeStore) -> int:
    """List the runs. A read: on PostgreSQL it takes no runtime lock, so it works while
    another command is running."""
    try:
        records = store.records()
    except StatePersistenceError as exc:
        return _failed(Outcome.FAILED_STATE_PERSISTENCE, "status", str(exc))
    for record in sorted(records.values(), key=lambda r: r.run_id):
        last = record.attempts[-1].outcome if record.attempts else "-"
        print(f"{record.run_id:48} {record.status:10} attempts={len(record.attempts)} "
              f"last={last}")  # fmt: skip
    return 0


assert set(EXIT_CODES) == set(Outcome)

if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
