"""Run the labelled Shipping & Maritime extraction evaluation.

Live: calls the real configured model against every case in
``evals/cases/shipping_extraction_v1.jsonl``. Not part of the automated test
suite - the scoring logic in ``extraction/evaluation.py`` is unit-tested
directly; this command is the thing a person runs deliberately.

    export OPENAI_API_KEY=...
    python -m daily_digest.extraction.evaluate

Structured so a second configured model can be scored against the identical
fixture without touching extraction logic: pass ``--model`` to override the
model id from ``config/models.yaml`` (brief section 15's benchmarking
requirement, without building anything to compare against yet).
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
    load_corridors_config,
    load_event_types_config,
    load_models_config,
    load_sources_config,
)
from daily_digest.extraction.evaluation import CaseOutcome, LabelledCase, load_cases, score
from daily_digest.extraction.extractor import (
    EXTRACTION_STAGE,
    ExtractionAssemblyError,
    ShippingExtractor,
)
from daily_digest.logging_setup import configure_logging
from daily_digest.providers.errors import ProviderError, ProviderNotConfiguredError
from daily_digest.providers.openai import OpenAIProvider

DEFAULT_FIXTURE = Path("evals/cases/shipping_extraction_v1.jsonl")


def _run_case(extractor: ShippingExtractor, case: LabelledCase) -> CaseOutcome:
    try:
        decision, _usage = extractor.extract_one(case.search_result)
    except (ProviderError, ExtractionAssemblyError, ValidationError) as exc:
        return CaseOutcome(case=case, decision=None, error=f"{type(exc).__name__}: {exc}")
    return CaseOutcome(case=case, decision=decision)


def main(argv: list[str] | None = None) -> int:
    """Run the evaluation. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.extraction.evaluate",
        description="Score candidate extraction against the labelled Shipping & Maritime fixture.",
    )
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument(
        "--model", type=str, default=None, help="override the configured extraction model"
    )
    parser.add_argument("--results-dir", type=Path, default=Path("evals/results"))
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)

    event_types = load_event_types_config(settings.config_dir)
    corridors = load_corridors_config(settings.config_dir)
    sources = load_sources_config(settings.config_dir)
    stage = load_models_config(settings.config_dir).stages[EXTRACTION_STAGE]
    model = args.model or stage.model

    try:
        provider = OpenAIProvider(settings.openai_api_key, model=model)
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    extractor = ShippingExtractor(
        provider,
        event_types=event_types,
        corridors=corridors,
        sources=sources,
        prompts_dir=app_config.paths.prompts_dir,
        pricing=stage,
    )

    cases = load_cases(args.fixture)
    print(f"Loaded {len(cases)} labelled cases from {args.fixture}")

    outcomes = []
    with provider:
        for case in cases:
            outcome = _run_case(extractor, case)
            outcomes.append(outcome)
            status = (
                "ERROR"
                if outcome.decision is None
                else ("CANDIDATE" if outcome.decision.is_candidate else "no-candidate")
            )
            print(f"  {case.case_id:45} expected={case.expected_is_candidate!s:5} -> {status}")

    report = score(tuple(outcomes))

    print("\n=== EVALUATION RESULTS (raw counts and percentages) ===")
    print(f"Total cases                : {report.total_cases}")
    print(f"Schema/call failures        : {report.schema_failures}")
    print(
        f"Schema reliability          : {report.schema_reliability:.0%} "
        f"({report.emitted_candidates - report.invalid_accepted_candidates}/"
        f"{report.emitted_candidates} accepted candidates were valid)"
    )
    print(
        f"Relevant-event recall       : {report.recall:.0%} "
        f"({report.recalled_relevant}/{report.expected_relevant})  "
        f"[gate >= 90%: {'PASS' if report.recall >= 0.90 else 'FAIL'}]"
    )
    print(
        f"Candidate precision         : {report.precision:.0%} "
        f"({report.correct_candidates}/{report.emitted_candidates})  "
        f"[gate >= 80%: {'PASS' if report.precision >= 0.80 else 'FAIL'}]"
    )
    print(
        f"Event-type accuracy         : {report.event_type_accuracy:.0%} "
        f"({report.event_type_correct}/{report.event_type_checkable})  "
        f"[gate >= 85%: {'PASS' if report.event_type_accuracy >= 0.85 else 'FAIL'}]"
    )
    print(f"Invented dates (should be 0): {report.invented_dates}")

    results_dir = args.results_dir
    results_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    results_path = results_dir / f"shipping_extraction_v1_{model}_{timestamp}.json"
    results_path.write_text(json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n")
    print(f"\nResults written to {results_path}")

    gates_passed = (
        report.recall >= 0.90 and report.precision >= 0.80 and report.event_type_accuracy >= 0.85
    )
    return 0 if gates_passed else 1


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
