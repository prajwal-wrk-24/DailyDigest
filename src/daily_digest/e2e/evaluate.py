"""Run the frozen end-to-end scenario and print the objective acceptance matrix.

    python -m daily_digest.e2e.evaluate                      # replay: no network, CI-safe
    python -m daily_digest.e2e.evaluate --models live        # real Luna, Sol and writers

Both modes replay the same frozen search results and verification evidence,
so live search variability never enters the baseline. ``--models live`` swaps
the replayed model answers for the configured OpenAI stages, which makes the
run a measurement of those models inside the real system. On replay every gate
must pass. Live, only the invariants must: an expectation gate it misses is
classified by a person, never tuned away (ADR-0028).

Everything is written under a scratch working directory (default: the
gitignored ``evals/results/e2e/<timestamp>/``): its own Story Ledger, run
artefacts and digests. The canonical Story Ledger is checksummed before and
after, and that it did not change is itself a gate.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from daily_digest.config import Settings
from daily_digest.e2e.gates import Gate, GateGroup, evaluate, failed
from daily_digest.e2e.harness import Harness, Models, ScenarioTrace, sha256_of
from daily_digest.e2e.scenario import DEFAULT_SCENARIO, load_scenario
from daily_digest.extraction.extractor import EXTRACTION_STAGE
from daily_digest.ledger.store import default_ledger_path
from daily_digest.logging_setup import configure_logging
from daily_digest.models.operations import ProviderUsage
from daily_digest.providers.errors import ProviderNotConfiguredError
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.reporting.weekly_writer import WEEKLY_WRITER_STAGE
from daily_digest.reporting.writer import DAILY_WRITER_STAGE
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.verification.verifier import VERIFICATION_STAGE

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
WRITER_TIMEOUT_SECONDS: Final = 300.0
SUMMARY_FILENAME: Final = "e2e_summary.json"


def live_models(settings: Settings, registries: Registries) -> Models:
    """The configured OpenAI stage for each model step.

    Raises:
        ProviderNotConfiguredError: no ``OPENAI_API_KEY``.
    """
    stages = registries.models.stages

    def provider(stage: str, timeout: float = 120.0) -> OpenAIProvider:
        config = stages[stage]
        return OpenAIProvider(
            settings.openai_api_key,
            model=config.model,
            reasoning_effort=config.reasoning_effort,
            timeout_seconds=timeout,
        )

    return Models(
        extraction=provider(EXTRACTION_STAGE),
        verification=provider(VERIFICATION_STAGE, WRITER_TIMEOUT_SECONDS),
        daily=provider(DAILY_WRITER_STAGE, WRITER_TIMEOUT_SECONDS),
        weekly=provider(WEEKLY_WRITER_STAGE, WRITER_TIMEOUT_SECONDS),
    )


def _add(total: dict[str, int | float], usage: ProviderUsage | None) -> None:
    if usage is None:
        return
    for name in ("model_calls", "input_tokens", "output_tokens", "reasoning_tokens", "retry_count"):
        total[name] = total.get(name, 0) + getattr(usage, name)
    total["seconds"] = round(total.get("seconds", 0.0) + usage.duration_seconds, 1)
    total["estimated_cost_usd"] = total.get("estimated_cost_usd", 0.0) + usage.estimated_cost_usd


def usage_summary(trace: ScenarioTrace) -> dict[str, object]:
    """What the run used, stage by stage. Recorded, never gated."""
    stages: dict[str, dict[str, int | float]] = {
        EXTRACTION_STAGE: {},
        VERIFICATION_STAGE: {},
        DAILY_WRITER_STAGE: {},
        WEEKLY_WRITER_STAGE: {},
    }
    for run in trace.runs:
        _add(stages[EXTRACTION_STAGE], run.extraction.usage)
        _add(stages[VERIFICATION_STAGE], run.verification_usage)
    for daily in trace.dailies:
        _add(stages[DAILY_WRITER_STAGE], daily.digest.writer_usage if daily.digest else None)
    for weekly in trace.weeklies:
        _add(stages[WEEKLY_WRITER_STAGE], weekly.digest.writer_usage if weekly.digest else None)
    return {
        "stages": stages,
        "frozen_search_results": sum(len(r.run.results) for r in trace.runs),
        "evidence_searches": sum(r.evidence_queries for r in trace.runs),
        "runs": len(trace.runs),
        "daily_digests": len(trace.dailies),
        "weekly_digests": len(trace.weeklies),
        "stories": len(trace.stories),
        "runtime_seconds": round(trace.seconds, 1),
    }


def _print(gates: Sequence[Gate], summary: dict[str, object]) -> None:
    for group in GateGroup:
        print(f"\n=== {group} ===")
        for gate in (g for g in gates if g.group is group):
            mark = "PASS" if gate.passed else "FAIL"
            print(
                f"  {mark}  [{gate.scope}] {gate.name}: {gate.value} (threshold {gate.threshold})"
            )
            for failure in gate.failures[:10]:
                print(f"          - {failure}")
    print("\n=== USAGE (recorded, not gated) ===")
    print(json.dumps(summary, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    """Run the scenario and print the matrix. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.e2e.evaluate",
        description="Milestone 8 objective end-to-end validation on a frozen scenario.",
    )
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--models", choices=("replay", "live"), default="replay")
    parser.add_argument(
        "--workdir",
        type=Path,
        default=None,
        help="scratch directory (default: evals/results/e2e/<timestamp>/)",
    )
    args = parser.parse_args(argv)

    settings = Settings()
    registries = load_registries(settings.config_dir)
    configure_logging("WARNING", registries.app.logging.format)
    workdir = args.workdir or Path("evals/results/e2e") / datetime.now(UTC).strftime(
        "%Y%m%dT%H%M%SZ"
    )
    if workdir.exists() and any(workdir.iterdir()):
        print(f"error: {workdir} is not empty; the scenario needs a fresh ledger", file=sys.stderr)
        return EXIT_USAGE
    try:
        models = live_models(settings, registries) if args.models == "live" else None
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    canonical = default_ledger_path(registries.app.paths.state_dir)
    before = sha256_of(canonical)
    scenario = load_scenario(args.scenario)
    harness = Harness(scenario, workdir=workdir, registries=registries, models=models)
    trace = harness.run_all()
    after = sha256_of(canonical)

    gates = evaluate(scenario, trace, registries, canonical=(before, after))
    summary = usage_summary(trace)
    _print(gates, summary)
    (workdir / SUMMARY_FILENAME).write_text(
        json.dumps(
            {
                "scenario": scenario.id,
                "models": args.models,
                "gates": [
                    {
                        "group": str(g.group),
                        "scope": g.scope,
                        "name": g.name,
                        "value": g.value,
                        "threshold": g.threshold,
                        "passed": g.passed,
                        "failures": list(g.failures),
                    }
                    for g in gates
                ],
                "usage": summary,
                "canonical_ledger_sha256": {"before": before, "after": after},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    missed = failed(gates)
    broken = failed(gates, invariants_only=True)
    print(f"\n{len(gates) - len(missed)}/{len(gates)} gates passed; artefacts in {workdir}")
    if args.models == "live":
        # Live models are measured, not tuned: an expectation miss is classified
        # by a person; only a broken invariant fails the run (ADR-0028).
        print(
            f"invariants broken: {len(broken)}; expectation misses to classify: "
            f"{len(missed) - len(broken)}"
        )
        return EXIT_FAILED if broken else EXIT_OK
    return EXIT_FAILED if missed else EXIT_OK


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
