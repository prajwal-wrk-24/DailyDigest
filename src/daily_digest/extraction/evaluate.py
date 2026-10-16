"""Run a labelled extraction evaluation for one monitoring domain.

Live: calls the real configured model against every case in the domain's
fixture (by default ``evals/cases/shipping_extraction_v1.jsonl`` for Shipping &
Maritime, ``evals/cases/government_regulation_extraction_v1.jsonl`` for
Government & Regulation). Not part of the automated test suite - the scoring
logic in ``extraction/evaluation.py`` is unit-tested directly; this command is
the thing a person runs deliberately.

    export OPENAI_API_KEY=...
    python -m daily_digest.extraction.evaluate [--domain GOVERNMENT_REGULATION]

Structured so a second configured model can be scored against the identical
fixture without touching extraction logic: pass ``--model`` to override the
model id from ``config/models.yaml`` (brief section 15's benchmarking
requirement, without building anything to compare against yet).
"""

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from daily_digest.config import (
    Settings,
    load_app_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_indicators_config,
    load_economic_zones_config,
    load_event_types_config,
    load_models_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.extraction.evaluation import (
    CaseOutcome,
    LabelledCase,
    case_rows,
    load_cases,
    score,
)
from daily_digest.extraction.extractor import (
    EXTRACTION_STAGE,
    CandidateExtractor,
    ExtractionAssemblyError,
)
from daily_digest.logging_setup import configure_logging
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.operations import ProviderUsage
from daily_digest.providers.errors import (
    ProviderError,
    ProviderNotConfiguredError,
    ProviderResponseError,
)
from daily_digest.providers.openai import OpenAIProvider

DEFAULT_FIXTURES: dict[MonitoringDomain, Path] = {
    MonitoringDomain.SHIPPING_MARITIME: Path("evals/cases/shipping_extraction_v1.jsonl"),
    MonitoringDomain.COMPETITORS_INFRASTRUCTURE: Path(
        "evals/cases/competitors_infrastructure_extraction_v1.jsonl"
    ),
    MonitoringDomain.GOVERNMENT_REGULATION: Path(
        "evals/cases/government_regulation_extraction_v1.jsonl"
    ),
    MonitoringDomain.TRADE_CORRIDORS: Path("evals/cases/trade_corridors_extraction_v1.jsonl"),
    MonitoringDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES: Path(
        "evals/cases/economic_zones_extraction_v1.jsonl"
    ),
    MonitoringDomain.LOGISTICS: Path("evals/cases/logistics_extraction_v1.jsonl"),
    MonitoringDomain.MACROECONOMICS_TRADE: Path("evals/cases/macro_trade_extraction_v1.jsonl"),
}


def _run_case(
    extractor: CandidateExtractor, case: LabelledCase
) -> tuple[CaseOutcome, ProviderUsage | None]:
    """Run one case, returning its outcome and the call's usage (``None`` on
    a provider/schema failure - there is nothing to bill for a call that
    never produced a response)."""
    try:
        decision, usage = extractor.extract_one(case.search_result)
    except ProviderResponseError as exc:
        # The provider executed the request and replied, but the content
        # itself did not validate (malformed/refused/incomplete output, or
        # it didn't match the structured-output schema) - a schema failure,
        # not a connectivity one.
        outcome = CaseOutcome(
            case=case, decision=None, failure_stage="schema", error=f"{type(exc).__name__}: {exc}"
        )
        return outcome, None
    except ProviderError as exc:
        # Auth, rate-limit exhaustion, or a transient/network failure - the
        # request never returned a usable response at all.
        outcome = CaseOutcome(
            case=case,
            decision=None,
            failure_stage="provider",
            error=f"{type(exc).__name__}: {exc}",
        )
        return outcome, None
    except (ExtractionAssemblyError, ValidationError) as exc:
        # The provider's response was schema-valid, but the application
        # could not turn it into a valid CandidateEvent.
        outcome = CaseOutcome(
            case=case, decision=None, failure_stage="schema", error=f"{type(exc).__name__}: {exc}"
        )
        return outcome, None
    return CaseOutcome(case=case, decision=decision), usage


def main(argv: list[str] | None = None) -> int:
    """Run the evaluation. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.extraction.evaluate",
        description="Score candidate extraction against a monitoring domain's labelled fixture.",
    )
    parser.add_argument(
        "--domain",
        type=MonitoringDomain,
        choices=list(MonitoringDomain),
        default=MonitoringDomain.SHIPPING_MARITIME,
    )
    parser.add_argument(
        "--fixture", type=Path, default=None, help="defaults to the domain's own fixture"
    )
    parser.add_argument(
        "--model", type=str, default=None, help="override the configured extraction model"
    )
    parser.add_argument(
        "--reasoning-effort",
        type=str,
        default=None,
        help="override the configured extraction reasoning effort",
    )
    parser.add_argument("--results-dir", type=Path, default=Path("evals/results"))
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)

    event_types = load_event_types_config(settings.config_dir)
    corridors = load_corridors_config(settings.config_dir)
    sources = load_sources_config(settings.config_dir)
    competitors = load_competitors_config(settings.config_dir)
    zones = load_economic_zones_config(settings.config_dir)
    profile = load_monitoring_domains_config(settings.config_dir).get(args.domain)
    fixture: Path = args.fixture or DEFAULT_FIXTURES[args.domain]
    stage = load_models_config(settings.config_dir).stages[EXTRACTION_STAGE]
    model = args.model or stage.model
    effort = args.reasoning_effort or stage.reasoning_effort

    try:
        provider = OpenAIProvider(settings.openai_api_key, model=model, reasoning_effort=effort)
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    extractor = CandidateExtractor(
        provider,
        profile=profile,
        event_types=event_types,
        corridors=corridors.for_domain(args.domain),
        sources=sources,
        prompts_dir=app_config.paths.prompts_dir,
        pricing=stage,
        competitors=competitors,
        zones=zones,
        indicators=profile.indicators_for(load_economic_indicators_config(settings.config_dir)),
    )

    cases = load_cases(fixture)
    print(f"Loaded {len(cases)} labelled cases from {fixture} ({profile.label})")

    outcomes = []
    call_usages: list[ProviderUsage] = []
    run_started = time.monotonic()
    with provider:
        for case in cases:
            outcome, usage = _run_case(extractor, case)
            outcomes.append(outcome)
            if usage is not None:
                call_usages.append(usage)
            status = (
                f"ERROR({outcome.failure_stage})"
                if outcome.decision is None
                else ("CANDIDATE" if outcome.decision.is_candidate else "no-candidate")
            )
            print(f"  {case.case_id:45} expected={case.expected_is_candidate!s:5} -> {status}")
    run_elapsed = time.monotonic() - run_started

    report = score(tuple(outcomes))

    total_input_tokens = sum(u.input_tokens for u in call_usages)
    total_output_tokens = sum(u.output_tokens for u in call_usages)
    total_cached_tokens = sum(u.cached_tokens for u in call_usages)
    total_retries = sum(u.retry_count for u in call_usages)
    total_cost = sum(u.estimated_cost_usd for u in call_usages)
    average_latency = (
        sum(u.duration_seconds for u in call_usages) / len(call_usages) if call_usages else 0.0
    )

    def fmt_rate(rate: float | None) -> str:
        return "NOT_MEASURABLE" if rate is None else f"{rate:.0%}"

    def gate_status(rate: float | None, *, gate: float) -> str:
        if rate is None:
            return "NOT_MEASURABLE"
        return "PASS" if rate >= gate else "FAIL"

    def gate_ok(rate: float | None, *, gate: float) -> bool:
        return rate is not None and rate >= gate

    print("\n=== EXECUTION SUMMARY ===")
    print(
        f"1. Provider execution : {report.successful_responses}/{report.total_cases} calls "
        f"returned a usable response ({report.provider_failures} provider/connectivity failures)"
    )
    print(
        f"2. Schema validity    : {fmt_rate(report.schema_reliability)} "
        f"({report.schema_valid_responses}/{report.successful_responses} successful responses "
        f"validated; {report.schema_failures} schema/validation failures)"
    )
    print(
        f"3. Quality gates       : recall={gate_status(report.recall, gate=0.90)} "
        f"precision={gate_status(report.precision, gate=0.80)} "
        f"event_type={gate_status(report.event_type_accuracy, gate=0.85)}"
    )

    print("\n=== EVALUATION RESULTS (raw counts and percentages) ===")
    print(f"Total cases                  : {report.total_cases}")
    print(f"Provider execution failures  : {report.provider_failures}")
    print(f"Schema/validation failures   : {report.schema_failures}")
    print(
        f"Schema reliability           : {fmt_rate(report.schema_reliability)} "
        f"({report.schema_valid_responses}/{report.successful_responses} successful responses "
        f"were valid)"
    )
    print(
        f"Relevant-event recall        : {fmt_rate(report.recall)} "
        f"({report.recalled_relevant}/{report.expected_relevant})  "
        f"[gate >= 90%: {gate_status(report.recall, gate=0.90)}]"
    )
    print(
        f"Candidate precision          : {fmt_rate(report.precision)} "
        f"({report.correct_candidates}/{report.emitted_candidates})  "
        f"[gate >= 80%: {gate_status(report.precision, gate=0.80)}]"
    )
    print(
        f"Event-type accuracy          : {fmt_rate(report.event_type_accuracy)} "
        f"({report.event_type_correct}/{report.event_type_checkable})  "
        f"[gate >= 85%: {gate_status(report.event_type_accuracy, gate=0.85)}]"
    )
    print(f"Invented dates (should be 0) : {report.invented_dates}")
    for name, (rate, gate) in report.release_gates().items():
        label = name.replace("_", " ").capitalize()
        print(
            f"{label:29}: {fmt_rate(rate)} (of {report.release_checkable})  "
            f"[gate >= {gate:.0%}: {gate_status(rate, gate=gate)}]"
        )
    if report.release_checkable:
        print(
            f"Issuer accuracy (reported)   : {fmt_rate(report.issuer_accuracy)} "
            f"({report.issuer_correct}/{report.issuer_checkable})"
        )
        print(f"Invented previous values     : {report.invented_previous}  [gate = 0]")

    print("\n=== USAGE ===")
    print(f"Total input tokens   : {total_input_tokens}")
    print(f"Total output tokens  : {total_output_tokens}")
    print(f"Total cached tokens  : {total_cached_tokens}")
    print(f"Total retries        : {total_retries}")
    print(f"Total estimated cost : ${total_cost:.4f}")
    print(f"Average latency/call : {average_latency:.2f}s")
    print(f"Total elapsed time   : {run_elapsed:.2f}s")

    results_dir = args.results_dir
    results_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    results_path = results_dir / f"{fixture.stem}_{model}_{timestamp}.json"
    payload = report.as_dict()
    payload["model"] = model
    payload["reasoning_effort"] = effort
    payload["usage"] = {
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_cached_tokens": total_cached_tokens,
        "total_retries": total_retries,
        "total_estimated_cost_usd": total_cost,
        "average_latency_seconds": average_latency,
        "total_elapsed_seconds": run_elapsed,
    }
    payload["cases"] = case_rows(tuple(outcomes))
    results_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    print(f"\nResults written to {results_path}")

    gates_passed = (
        gate_ok(report.recall, gate=0.90)
        and gate_ok(report.precision, gate=0.80)
        and gate_ok(report.event_type_accuracy, gate=0.85)
        and report.release_gates_passed()
    )
    return 0 if gates_passed else 1


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
