"""Developer command: write one Daily Executive Digest from verified runs.

    python -m daily_digest.reporting.daily \
        --run-dir runs/<run_id> [--run-dir runs/<other_run_id> ...] \
        --window-end 2026-09-25T06:00:00+04:00 [--window-start ...] \
        [--ledger-dir <dir>] [--input-only]

Reads each run's ``verification_results.jsonl`` - the validated verdicts a
verification run wrote - and a read-only snapshot of the Story Ledger, builds
the deterministic input packet for the explicit reporting window, has the
configured writer draft the digest (no call on a quiet day), validates it,
renders it, and writes the artefacts under ``digests/daily/``.

This is the digest step only. It never searches, never verifies, and never
writes the ledger - pass ``--ledger-dir`` to read a scratch ledger that a smoke
run applied its plans to. Scheduling and delivery are later milestones.
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from daily_digest.config import (
    Settings,
    load_app_config,
    load_economic_indicators_config,
    load_event_types_config,
    load_models_config,
    load_monitoring_domains_config,
)
from daily_digest.ledger.store import StoryLedger, default_ledger_path
from daily_digest.logging_setup import configure_logging
from daily_digest.models.digest import DailyDigestInput, ReportingWindow
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.identifiers import new_digest_id
from daily_digest.providers.errors import ProviderError, ProviderNotConfiguredError
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.reporting.artifacts import write_digest_artifacts
from daily_digest.reporting.assembler import DigestInputError, assemble_daily_input
from daily_digest.reporting.compose import generate_daily_digest
from daily_digest.reporting.context import load_instructions
from daily_digest.reporting.render import render_markdown, word_count
from daily_digest.reporting.writer import (
    DAILY_WRITER_STAGE,
    DailyDigestWriter,
    DraftValidationError,
    InvalidPacketError,
)
from daily_digest.verification.artifacts import PREFLIGHT_FILENAME, RESULTS_FILENAME

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


class BlockedRunError(Exception):
    """A run whose mutation batch the CREATE-collision preflight refused.

    Nothing from it reached the ledger; it waits for a person to review it
    (ADR-0019). Reporting its verdicts would publish each colliding
    development more than once, and updates the ledger never recorded."""


def read_verified(run_dirs: list[Path]) -> tuple[VerifiedEvent, ...]:
    """Every validated verdict the given runs recorded.

    Raises:
        FileNotFoundError: a run directory has no verification results.
        BlockedRunError: a run's batch was refused by the CREATE-collision
            preflight; leave it out until it has been reviewed.
    """
    events: list[VerifiedEvent] = []
    for run_dir in run_dirs:
        path = run_dir / RESULTS_FILENAME
        if not path.exists():
            raise FileNotFoundError(f"{path} does not exist; is {run_dir} a verified run?")
        preflight = run_dir / PREFLIGHT_FILENAME
        if (
            preflight.exists()
            and json.loads(preflight.read_text(encoding="utf-8")).get("status") == "blocked"
        ):
            raise BlockedRunError(
                f"{run_dir} was refused by the CREATE-collision preflight: nothing from it "
                "reached the Story Ledger, and it cannot be reported until it is reviewed"
            )
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(VerifiedEvent.model_validate_json(line))
    return tuple(events)


def _aware(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError(f"{text!r} needs a UTC offset, e.g. +04:00")
    return value


def _report(packet: DailyDigestInput) -> None:
    print(
        f"verified developments: {packet.verified_count}, eligible: {packet.eligible_count}, "
        f"entries offered to the writer: {len(packet.entries)}"
    )
    for excluded in packet.excluded:
        print(f"  excluded ({excluded.reason}): [{excluded.decision}] {excluded.headline}")


def main(argv: list[str] | None = None) -> int:
    """Write one Daily Digest. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.reporting.daily",
        description="Write a Daily Executive Digest from verified runs.",
    )
    parser.add_argument("--run-dir", type=Path, action="append", required=True)
    parser.add_argument("--window-end", type=_aware, required=True)
    parser.add_argument(
        "--window-start", type=_aware, default=None, help="default: 24 hours before the end"
    )
    parser.add_argument(
        "--ledger-dir", type=Path, default=None, help="read the ledger here (default: state/)"
    )
    parser.add_argument("--model", default=None, help="override the configured writer model")
    parser.add_argument(
        "--input-only",
        action="store_true",
        help="assemble and write the input packet only; no model call",
    )
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)
    reporting = app_config.reporting
    stage = load_models_config(settings.config_dir).stages[DAILY_WRITER_STAGE]

    window = (
        ReportingWindow(start=args.window_start, end=args.window_end, timezone=reporting.timezone)
        if args.window_start is not None
        else ReportingWindow.ending(args.window_end, timezone=reporting.timezone)
    )
    ledger_dir = args.ledger_dir or app_config.paths.state_dir
    try:
        verified = read_verified(args.run_dir)
        stories = StoryLedger(default_ledger_path(ledger_dir)).list_stories()
        packet = assemble_daily_input(
            verified,
            stories=stories,
            window=window,
            event_types=load_event_types_config(settings.config_dir),
            domains=load_monitoring_domains_config(settings.config_dir),
            indicators=load_economic_indicators_config(settings.config_dir),
            limits=reporting.daily,
        )
    except (BlockedRunError, FileNotFoundError, DigestInputError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    _report(packet)

    writer = None
    if packet.entries and not args.input_only:
        try:
            provider = OpenAIProvider(
                settings.openai_api_key,
                model=args.model or stage.model,
                reasoning_effort=stage.reasoning_effort,
                timeout_seconds=300.0,
            )
        except ProviderNotConfiguredError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_USAGE
        writer = DailyDigestWriter(
            provider,
            instructions=load_instructions(app_config.paths.prompts_dir),
            limits=reporting.daily,
            pricing=stage,
        )
    if args.input_only and packet.entries:
        path = Path(app_config.paths.digests_dir) / "daily" / packet.digest_date.isoformat()
        path.mkdir(parents=True, exist_ok=True)
        (path / "digest_input.json").write_text(packet.model_dump_json(indent=2) + "\n", "utf-8")
        print(f"input packet written to {path / 'digest_input.json'}")
        return EXIT_OK

    try:
        digest = generate_daily_digest(
            packet,
            writer=writer,
            limits=reporting.daily,
            digest_id=new_digest_id(),
            generated_at=datetime.now(UTC),
        )
    except (DraftValidationError, InvalidPacketError) as exc:
        print("error: the draft was refused; nothing was published:", file=sys.stderr)
        for conflict in exc.conflicts:
            print(f"  - {conflict}", file=sys.stderr)
        return EXIT_FAILED
    except ProviderError as exc:
        print(f"error: the writer call failed; nothing was published: {exc}", file=sys.stderr)
        return EXIT_FAILED

    markdown = render_markdown(digest)
    directory = write_digest_artifacts(
        digest, packet=packet, markdown=markdown, digests_dir=app_config.paths.digests_dir
    )
    print(f"\n{markdown}")
    print(
        f"status: {digest.status}, body items: {len(digest.items)}, words: {word_count(markdown)}"
    )
    if digest.writer_usage is not None:
        usage = digest.writer_usage
        print(
            f"writer: model={usage.model} calls={usage.model_calls} in={usage.input_tokens} "
            f"out={usage.output_tokens} reasoning={usage.reasoning_tokens} "
            f"{usage.duration_seconds:.1f}s"
        )
    print(f"artefacts written to {directory}")
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
