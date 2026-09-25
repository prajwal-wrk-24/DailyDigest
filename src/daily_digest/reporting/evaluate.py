"""Run the frozen Daily Digest evaluation through the configured writer.

Live: one writer call per scenario that has eligible entries (a quiet-day
scenario never calls the model). Not part of the automated suite - the scoring
in ``reporting/evaluation.py`` is unit-tested directly; this is what a person
runs deliberately.

    export OPENAI_API_KEY=...
    python -m daily_digest.reporting.evaluate [--scenario full_day ...]

**No search runs and nothing touches the Story Ledger.** Each scenario carries
its own ledger snapshot and verified developments, frozen in the fixture, so a
change in a score means the writer, its prompt or the deterministic layer
changed - not the web. Results, including every rendered digest, go to
``evals/results/`` (gitignored).
"""

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from daily_digest.config import (
    Settings,
    load_app_config,
    load_economic_indicators_config,
    load_event_types_config,
    load_models_config,
    load_monitoring_domains_config,
)
from daily_digest.logging_setup import configure_logging
from daily_digest.models.identifiers import new_digest_id
from daily_digest.providers.errors import ProviderError, ProviderNotConfiguredError
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.reporting.compose import generate_daily_digest
from daily_digest.reporting.context import load_instructions
from daily_digest.reporting.evaluation import (
    DEFAULT_FIXTURE,
    ScenarioScore,
    assemble_scenario,
    gate_results,
    load_scenarios,
    score_scenario,
)
from daily_digest.reporting.render import render_markdown, word_count
from daily_digest.reporting.writer import (
    DAILY_WRITER_STAGE,
    DailyDigestWriter,
    DraftValidationError,
)

WRITER_TIMEOUT_SECONDS = 300.0


def _print_score(score: ScenarioScore) -> None:
    print(f"\n=== {score.scenario_id} ({score.status}) ===")
    print(
        f"  verified {score.verified_count} -> eligible {score.eligible_count} -> entries "
        f"{score.entry_count} -> body {score.selected_items}, omitted {score.omitted_entries}, "
        f"summary bullets {score.summary_bullets}, words {score.word_count}"
    )
    print(f"  sections: {score.section_counts}")
    print(
        f"  MUST_INCLUDE missed {len(score.must_include_missed)}/{score.must_include_total}"
        f" {list(score.must_include_missed)}; MAY_INCLUDE included "
        f"{score.may_include_included}/{score.may_include_total}; SHOULD_OMIT included "
        f"{len(score.should_omit_included)}/{score.should_omit_total} "
        f"{list(score.should_omit_included)}"
    )
    for name, values in (
        ("label disagreements", score.label_disagreements),
        ("misplaced", score.section_misplaced),
        ("key dates missed", score.key_date_missed),
        ("key numbers missed", score.key_number_missed),
        ("sources misattributed", score.source_misattributed),
        ("invented numbers", score.invented_numbers),
        ("invented dates", score.invented_dates),
        ("Watchlist items reading as established", score.watchlist_unmarked),
        ("MONITOR items outside the Watchlist", score.monitor_outside_watchlist),
    ):
        if values:
            print(f"  {name}: {list(values)}")


def main(argv: list[str] | None = None) -> int:
    """Run the evaluation. Returns 0 only when every automated gate passes."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.reporting.evaluate",
        description="Score the Daily Digest writer on the frozen fixture.",
    )
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--scenario", action="append", default=None)
    parser.add_argument("--results-dir", type=Path, default=Path("evals/results"))
    parser.add_argument("--model", default=None, help="override the configured writer model")
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)
    limits = app_config.reporting.daily
    stage = load_models_config(settings.config_dir).stages[DAILY_WRITER_STAGE]
    event_types = load_event_types_config(settings.config_dir)
    domains = load_monitoring_domains_config(settings.config_dir)
    indicators = load_economic_indicators_config(settings.config_dir)

    scenarios = load_scenarios(args.fixture)
    if args.scenario:
        scenarios = tuple(s for s in scenarios if s.id in args.scenario)

    try:
        provider = OpenAIProvider(
            settings.openai_api_key,
            model=args.model or stage.model,
            reasoning_effort=stage.reasoning_effort,
            timeout_seconds=WRITER_TIMEOUT_SECONDS,
        )
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    writer = DailyDigestWriter(
        provider,
        instructions=load_instructions(app_config.paths.prompts_dir),
        limits=limits,
        pricing=stage,
    )

    scores: list[ScenarioScore] = []
    rows: list[dict[str, object]] = []
    failures: list[str] = []
    with provider:
        for scenario in scenarios:
            packet = assemble_scenario(
                scenario,
                event_types=event_types,
                domains=domains,
                indicators=indicators,
                limits=limits,
            )
            started = time.monotonic()
            try:
                digest = generate_daily_digest(
                    packet,
                    writer=writer,
                    limits=limits,
                    digest_id=new_digest_id(),
                    generated_at=datetime.now(UTC),
                )
            except (DraftValidationError, ProviderError) as exc:
                failures.append(f"{scenario.id}: {type(exc).__name__}: {exc}")
                rows.append({"scenario": scenario.id, "error": f"{type(exc).__name__}: {exc}"})
                print(f"\n=== {scenario.id}: FAILED - {type(exc).__name__}: {exc}")
                continue
            latency = time.monotonic() - started
            markdown = render_markdown(digest)
            score = score_scenario(
                scenario, packet, digest, limits=limits, word_count=word_count(markdown)
            )
            scores.append(score)
            _print_score(score)
            usage = digest.writer_usage
            if usage is not None:
                print(
                    f"  writer: calls={usage.model_calls} in={usage.input_tokens} "
                    f"out={usage.output_tokens} reasoning={usage.reasoning_tokens} "
                    f"cached={usage.cached_tokens} latency={latency:.1f}s"
                )
            rows.append(
                {
                    "scenario": scenario.id,
                    "latency_seconds": latency,
                    "score": json.loads(score.model_dump_json()),
                    "digest": json.loads(digest.model_dump_json()),
                    "markdown": markdown,
                }
            )

    gates = gate_results(scores)
    print("\n=== GATES ===")
    for gate in gates:
        print(
            f"  {'PASS' if gate.passed else 'FAIL'}  {gate.name:30} {gate.value} ({gate.threshold})"
        )
    passed = not failures and all(gate.passed for gate in gates)

    args.results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = args.results_dir / f"daily_digest_{stamp}.json"
    path.write_text(
        json.dumps(
            {
                "fixture": str(args.fixture),
                "model": args.model or stage.model,
                "passed": passed,
                "failures": failures,
                "gates": [json.loads(g.model_dump_json()) for g in gates],
                "scenarios": rows,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"\nresults written to {path}")
    return 0 if passed else 1


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
