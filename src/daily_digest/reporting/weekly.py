"""Developer command: write one Weekly Executive Digest from verified runs.

    python -m daily_digest.reporting.weekly \
        --run-dir runs/<run_id> [--run-dir runs/<other_run_id> ...] \
        --window-end 2026-09-27T00:00:00+04:00 [--window-start ...] \
        [--ledger-dir <dir>] [--input-only]

Reads each run's ``verification_results.jsonl`` - the validated verdicts the
week's verification runs wrote - and a read-only snapshot of the Story Ledger,
builds the story-level input packet for the explicit window (seven days before
``--window-end`` unless ``--window-start`` says otherwise), has the configured
writer draft the digest (no call for an empty week), validates it, renders it,
and writes the artefacts under ``digests/weekly/``.

Pass runs from before the window too if a report-eligible developing signal
from an earlier week should be considered for carry-forward; everything
verified outside the window is otherwise excluded.

It never reads a Daily Digest, never searches, never verifies and never writes
the ledger. Scheduling and delivery are later milestones.
"""

import argparse
import sys
from datetime import UTC, datetime, timedelta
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
from daily_digest.models.digest import ReportingWindow
from daily_digest.models.identifiers import new_digest_id
from daily_digest.models.weekly import WeeklyDigestInput
from daily_digest.providers.errors import ProviderError, ProviderNotConfiguredError
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.reporting.artifacts import WEEKLY_DIRNAME, write_weekly_artifacts
from daily_digest.reporting.assembler import DigestInputError
from daily_digest.reporting.daily import (
    EXIT_FAILED,
    EXIT_OK,
    EXIT_USAGE,
    BlockedRunError,
    read_verified,
)
from daily_digest.reporting.render import word_count
from daily_digest.reporting.weekly_assembler import assemble_weekly_input
from daily_digest.reporting.weekly_compose import generate_weekly_digest
from daily_digest.reporting.weekly_context import load_weekly_instructions
from daily_digest.reporting.weekly_render import render_weekly_markdown
from daily_digest.reporting.weekly_writer import WEEKLY_WRITER_STAGE, WeeklyDigestWriter
from daily_digest.reporting.writer import DraftValidationError, InvalidPacketError

WEEK = timedelta(days=7)
WRITER_TIMEOUT_SECONDS = 300.0


def _aware(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError(f"{text!r} needs a UTC offset, e.g. +04:00")
    return value


def _report(packet: WeeklyDigestInput) -> None:
    sections: dict[str, int] = {}
    for bundle in packet.bundles:
        sections[bundle.section] = sections.get(bundle.section, 0) + 1
    print(
        f"verified developments: {packet.verified_count}, in the window: "
        f"{packet.in_window_count}, reportable: {packet.reportable_count}, "
        f"stories offered to the writer: {len(packet.bundles)} {sections}"
    )
    for story in packet.excluded_stories:
        print(f"  story excluded ({story.reason}): [{story.latest_decision}] {story.title}")
    for excluded in packet.excluded:
        print(f"  excluded ({excluded.reason}): [{excluded.decision}] {excluded.headline}")


def main(argv: list[str] | None = None) -> int:
    """Write one Weekly Digest. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.reporting.weekly",
        description="Write a Weekly Executive Digest from verified runs.",
    )
    parser.add_argument("--run-dir", type=Path, action="append", required=True)
    parser.add_argument("--window-end", type=_aware, required=True)
    parser.add_argument(
        "--window-start", type=_aware, default=None, help="default: seven days before the end"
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
    limits = reporting.weekly
    stage = load_models_config(settings.config_dir).stages[WEEKLY_WRITER_STAGE]

    try:
        window = ReportingWindow(
            start=args.window_start or args.window_end - WEEK,
            end=args.window_end,
            timezone=reporting.timezone,
        )
        verified = read_verified(args.run_dir)
        ledger_dir = args.ledger_dir or app_config.paths.state_dir
        stories = StoryLedger(default_ledger_path(ledger_dir)).list_stories()
        packet = assemble_weekly_input(
            verified,
            stories=stories,
            window=window,
            event_types=load_event_types_config(settings.config_dir),
            domains=load_monitoring_domains_config(settings.config_dir),
            indicators=load_economic_indicators_config(settings.config_dir),
            limits=limits,
        )
    except (BlockedRunError, FileNotFoundError, DigestInputError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    _report(packet)

    if args.input_only:
        path = Path(app_config.paths.digests_dir) / WEEKLY_DIRNAME / packet.digest_date.isoformat()
        path.mkdir(parents=True, exist_ok=True)
        (path / "weekly_input.json").write_text(packet.model_dump_json(indent=2) + "\n", "utf-8")
        print(f"input packet written to {path / 'weekly_input.json'}")
        return EXIT_OK

    writer = None
    if packet.bundles:
        try:
            provider = OpenAIProvider(
                settings.openai_api_key,
                model=args.model or stage.model,
                reasoning_effort=stage.reasoning_effort,
                timeout_seconds=WRITER_TIMEOUT_SECONDS,
            )
        except ProviderNotConfiguredError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_USAGE
        writer = WeeklyDigestWriter(
            provider,
            instructions=load_weekly_instructions(app_config.paths.prompts_dir),
            limits=limits,
            pricing=stage,
        )

    try:
        digest = generate_weekly_digest(
            packet,
            writer=writer,
            limits=limits,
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

    markdown = render_weekly_markdown(digest)
    directory = write_weekly_artifacts(
        digest, packet=packet, markdown=markdown, digests_dir=app_config.paths.digests_dir
    )
    print(f"\n{markdown}")
    print(
        f"status: {digest.status}, body stories: {len(digest.items)}, words: {word_count(markdown)}"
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
