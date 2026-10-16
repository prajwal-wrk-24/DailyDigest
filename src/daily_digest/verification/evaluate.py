"""Run a frozen verification evaluation for one monitoring domain.

Live: calls the real configured verification model against every case in the
domain's fixture (``DEFAULT_FIXTURES``). The verifier is the same for every
domain; only the materiality guidance it is handed differs. A fixture whose
cases name their own ``domain`` - the cross-domain MONITOR fixture
(``evals/cases/monitor_semantics_v2.jsonl``, ADR-0026) - is verified with each
case's own domain guidance. Not part of the automated test
suite - the scoring logic in ``verification/evaluation.py`` is unit-tested
directly; this command is the thing a person runs deliberately.

    export OPENAI_API_KEY=...
    python -m daily_digest.verification.evaluate [--domain GOVERNMENT_REGULATION]

**No search runs.** The evidence is frozen in the fixture, so a change in the
score means the model, prompt or taxonomy changed - not the web. Nothing here
touches the Story Ledger: the run produces mutation *plans* and never applies
them.

``--model`` overrides the configured model so a second one can be scored
against the identical fixture without touching verification logic.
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
    load_economic_zones_config,
    load_entity_aliases_config,
    load_event_types_config,
    load_materiality_config,
    load_models_config,
    load_monitoring_domains_config,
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
from daily_digest.verification.evaluation import (
    CaseOutcome,
    VerificationCase,
    case_rows,
    load_verification_cases,
    score,
)
from daily_digest.verification.mutations import plan_for
from daily_digest.verification.shortlist import EntityKey, competitor_entity_key, corridor_key
from daily_digest.verification.verifier import (
    VERIFICATION_STAGE,
    CandidateVerifier,
    SemanticValidationError,
)

DEFAULT_FIXTURES: dict[MonitoringDomain, Path] = {
    MonitoringDomain.SHIPPING_MARITIME: Path("evals/cases/shipping_verification_v3.jsonl"),
    MonitoringDomain.GOVERNMENT_REGULATION: Path(
        "evals/cases/government_regulation_verification_v2.jsonl"
    ),
    MonitoringDomain.COMPETITORS_INFRASTRUCTURE: Path(
        "evals/cases/competitors_infrastructure_verification_v2.jsonl"
    ),
    MonitoringDomain.TRADE_CORRIDORS: Path("evals/cases/trade_corridors_verification_v1.jsonl"),
    MonitoringDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES: Path(
        "evals/cases/economic_zones_verification_v1.jsonl"
    ),
    MonitoringDomain.LOGISTICS: Path("evals/cases/logistics_verification_v5.jsonl"),
    MonitoringDomain.MACROECONOMICS_TRADE: Path("evals/cases/macro_trade_verification_v2.jsonl"),
}

GATES = (
    ("Verification decision", "decision_accuracy", 0.90),
    ("Historical match", "match_accuracy", 0.90),
    ("Event date", "event_date_accuracy", 0.90),
    ("Report eligibility", "report_eligibility_accuracy", 0.90),
    ("Tracking decision", "tracking_accuracy", 0.90),
)


def _run_case(
    verifier: CandidateVerifier,
    case: VerificationCase,
    *,
    shortlist_limit: int,
    entity_key: EntityKey = str.casefold,
    corridor_key: EntityKey = str.casefold,
) -> tuple[CaseOutcome, ProviderUsage | None]:
    """Verify one frozen case, classifying any failure by its cause.

    ``entity_key`` and ``corridor_key`` are the same competitor- and
    corridor-aware keys the live pipeline shortlists with, so a fixture's
    alias pairs are compared as in production.
    """
    packet = case.packet(limit=shortlist_limit, entity_key=entity_key, corridor_key=corridor_key)
    shortlisted = packet.shortlist_ids
    try:
        verified, usage = verifier.verify_one(packet)
    except SemanticValidationError as exc:
        return (
            CaseOutcome(
                case=case,
                verified=None,
                shortlisted_ids=shortlisted,
                failure_stage="semantic",
                error=str(exc),
            ),
            None,
        )
    except ProviderResponseError as exc:
        return (
            CaseOutcome(
                case=case,
                verified=None,
                shortlisted_ids=shortlisted,
                failure_stage="schema",
                error=f"{type(exc).__name__}: {exc}",
            ),
            None,
        )
    except ProviderError as exc:
        return (
            CaseOutcome(
                case=case,
                verified=None,
                shortlisted_ids=shortlisted,
                failure_stage="provider",
                error=f"{type(exc).__name__}: {exc}",
            ),
            None,
        )
    except ValidationError as exc:
        return (
            CaseOutcome(
                case=case,
                verified=None,
                shortlisted_ids=shortlisted,
                failure_stage="schema",
                error=f"{type(exc).__name__}: {exc}",
            ),
            None,
        )
    return CaseOutcome(case=case, verified=verified, shortlisted_ids=shortlisted), usage


def _fmt(rate: float | None) -> str:
    return "NOT_MEASURABLE" if rate is None else f"{rate:.0%}"


def _status(rate: float | None, *, gate: float) -> str:
    if rate is None:
        return "NOT_MEASURABLE"
    return "PASS" if rate >= gate else "FAIL"


def main(argv: list[str] | None = None) -> int:
    """Run the evaluation. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.verification.evaluate",
        description="Score verification against a monitoring domain's frozen fixture.",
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
        "--model", type=str, default=None, help="override the configured verification model"
    )
    parser.add_argument(
        "--reasoning-effort",
        type=str,
        default=None,
        help="override the configured verification reasoning effort",
    )
    parser.add_argument("--results-dir", type=Path, default=Path("evals/results"))
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)

    event_types = load_event_types_config(settings.config_dir)
    entity_key = competitor_entity_key(
        load_competitors_config(settings.config_dir),
        load_economic_zones_config(settings.config_dir),
        load_entity_aliases_config(settings.config_dir),
    )
    corridors_key = corridor_key(load_corridors_config(settings.config_dir))
    fixture: Path = args.fixture or DEFAULT_FIXTURES[args.domain]
    stage = load_models_config(settings.config_dir).stages[VERIFICATION_STAGE]
    model = args.model or stage.model
    effort = args.reasoning_effort or stage.reasoning_effort

    try:
        provider = OpenAIProvider(settings.openai_api_key, model=model, reasoning_effort=effort)
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    materiality = load_materiality_config(settings.config_dir)
    profiles = load_monitoring_domains_config(settings.config_dir)
    profile = profiles.get(args.domain)
    verifiers: dict[MonitoringDomain, CandidateVerifier] = {}

    def verifier_for(domain: MonitoringDomain) -> CandidateVerifier:
        """One verifier per domain: the same prompt, that domain's guidance."""
        if domain not in verifiers:
            verifiers[domain] = CandidateVerifier(
                provider,
                event_types=event_types,
                guidance=materiality.for_domain(domain),
                domain_label=profiles.get(domain).label,
                prompts_dir=app_config.paths.prompts_dir,
                pricing=stage,
            )
        return verifiers[domain]

    cases = load_verification_cases(fixture)
    print(f"Loaded {len(cases)} frozen cases from {fixture} ({profile.label})")
    print(f"Model: {model} (reasoning effort: {effort or 'default'})\n")

    outcomes: list[CaseOutcome] = []
    usages: list[ProviderUsage] = []
    started = time.monotonic()

    with provider:
        for case in cases:
            outcome, usage = _run_case(
                verifier_for(case.domain or args.domain),
                case,
                shortlist_limit=app_config.verification.max_shortlist_stories,
                entity_key=entity_key,
                corridor_key=corridors_key,
            )
            outcomes.append(outcome)
            if usage is not None:
                usages.append(usage)

            if outcome.verified is None:
                got = f"ERROR({outcome.failure_stage})"
            else:
                got = outcome.verified.decision.value
            flag = " " if got == case.expected_decision.value else "X"
            print(f" {flag} {case.case_id:46} expected={case.expected_decision.value:9} -> {got}")

    elapsed = time.monotonic() - started
    report = score(tuple(outcomes))

    print("\n=== EXECUTION SUMMARY ===")
    print(
        f"1. Provider execution : {report.successful_responses}/{report.total_cases} calls "
        f"returned a usable response ({report.provider_failures} provider failures)"
    )
    print(
        f"2. Schema validity    : {_fmt(report.schema_reliability)} "
        f"({report.scored}/{report.successful_responses} scored; "
        f"{report.schema_failures} schema, {report.semantic_failures} semantic failures)"
    )
    print(
        "3. Quality gates      : "
        + " ".join(
            f"{label.split()[0].lower()}={_status(getattr(report, attr), gate=gate)}"
            for label, attr, gate in GATES
        )
        + f" invented={report.invented_dates_status}"
    )

    print("\n=== EVALUATION RESULTS (raw counts and percentages) ===")
    print(f"Total cases                  : {report.total_cases}")
    print(f"Provider failures            : {report.provider_failures}")
    print(f"Schema failures              : {report.schema_failures}")
    print(f"Semantic (contradiction)     : {report.semantic_failures}")
    print(
        f"Schema reliability           : {_fmt(report.schema_reliability)} "
        f"({report.scored}/{report.successful_responses})"
    )
    for label, attr, gate in GATES:
        rate = getattr(report, attr)
        correct, total = {
            "decision_accuracy": (report.decision_correct, report.decision_total),
            "match_accuracy": (report.match_correct, report.match_total),
            "event_date_accuracy": (report.event_date_correct, report.event_date_total),
            "report_eligibility_accuracy": (
                report.report_eligible_correct,
                report.decision_total,
            ),
            "tracking_accuracy": (report.tracking_correct, report.decision_total),
        }[attr]
        print(
            f"{label + ' accuracy':29}: {_fmt(rate)} ({correct}/{total})  "
            f"[gate >= {gate:.0%}: {_status(rate, gate=gate)}]"
        )
    print(
        f"Invented dates               : {report.invented_dates} "
        f"(of {report.no_date_total} cases with no supported date; "
        f"{report.no_date_returned_null} returned null)  "
        f"[gate = 0: {report.invented_dates_status}]"
    )
    print(f"False-positive matches       : {report.false_positive_matches}  (most harmful)")
    print(f"Missed matches               : {report.missed_matches}")
    print(f"  of which shortlist misses  : {report.shortlist_misses}")
    print("\n=== DEVELOPING SIGNALS (MONITOR, ADR-0026) ===")
    print(
        f"MONITOR decision             : {report.monitor_decision_correct}/"
        f"{report.monitor_expected}"
    )
    print(
        f"MONITOR report eligibility   : {report.monitor_report_eligible_correct}/"
        f"{report.monitor_expected}"
    )
    print(
        f"MONITOR tracking             : {report.monitor_tracking_correct}/"
        f"{report.monitor_expected}"
    )
    print(
        f"Weak rumour -> MONITOR       : {report.weak_rumour_as_monitor} "
        f"(of {report.weak_rumour_total})"
        + (
            "  [gate = 0: " + ("PASS" if report.weak_rumour_as_monitor == 0 else "FAIL") + "]"
            if report.weak_rumour_total
            else ""
        )
    )
    print(
        f"Confirmed left as MONITOR    : {report.confirmed_left_monitor} "
        f"(of {report.confirmed_total})"
    )
    print(
        f"Future action -> MONITOR     : {report.future_action_as_monitor} "
        f"(of {report.future_action_total})"
        + (
            "  [gate = 0: " + ("PASS" if report.future_action_as_monitor == 0 else "FAIL") + "]"
            if report.future_action_total
            else ""
        )
    )

    total_in = sum(u.input_tokens for u in usages)
    total_out = sum(u.output_tokens for u in usages)
    total_reasoning = sum(u.reasoning_tokens for u in usages)
    total_cached = sum(u.cached_tokens for u in usages)
    total_calls = sum(u.model_calls for u in usages)
    total_cost = sum(u.estimated_cost_usd for u in usages)

    print("\n=== USAGE ===")
    print(f"Model calls          : {total_calls} (including repair attempts)")
    print(f"Total input tokens   : {total_in}")
    print(f"Total output tokens  : {total_out}")
    print(f"  of which reasoning : {total_reasoning}")
    print(f"Total cached tokens  : {total_cached}")
    print(f"Total estimated cost : ${total_cost:.4f}")
    print(f"Average latency/case : {elapsed / len(cases):.2f}s")
    print(f"Total elapsed time   : {elapsed:.2f}s")

    failures = [o for o in outcomes if not _matched(o)]
    if failures:
        print("\n=== FAILED CASES ===")
        for outcome in failures:
            case = outcome.case
            if outcome.verified is None:
                print(f"  {case.case_id}: {outcome.failure_stage} failure - {outcome.error}")
                continue
            verdict = outcome.verified
            problems = []
            if verdict.decision is not case.expected_decision:
                problems.append(f"decision {verdict.decision} != {case.expected_decision}")
            if verdict.canonical_event_id != case.expected_matched_story_id:
                problems.append(
                    f"match {verdict.canonical_event_id} != {case.expected_matched_story_id}"
                    + ("" if outcome.expected_match_was_offered else " [not shortlisted]")
                )
            if (
                case.expected_event_date is not None
                and verdict.confirmed_event_date != case.expected_event_date
            ):
                problems.append(
                    f"date {verdict.confirmed_event_date} != {case.expected_event_date}"
                )
            if case.expects_no_date and verdict.confirmed_event_date is not None:
                problems.append(
                    f"invented date {verdict.confirmed_event_date} (evidence supports none)"
                )
            if verdict.report_eligible != case.expected_report_eligible:
                problems.append(f"report_eligible {verdict.report_eligible}")
            if verdict.should_track != case.expected_should_track:
                problems.append(f"should_track {verdict.should_track}")
            print(f"  {case.case_id} [{case.category}]: {'; '.join(problems)}")

    # Mutation plans are produced but never applied: this command must not
    # touch the Story Ledger.
    plans = [plan_for(o.verified) for o in outcomes if o.verified is not None]
    actions = sorted({plan.action.value for plan in plans})
    print(f"\nMutation plans produced (not applied): {len(plans)} across actions {actions}")

    results_dir = args.results_dir
    results_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    results_path = results_dir / f"{fixture.stem}_{model}_{timestamp}.json"
    payload = report.as_dict()
    payload["usage"] = {
        "model_calls": total_calls,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "total_reasoning_tokens": total_reasoning,
        "total_cached_tokens": total_cached,
        "total_estimated_cost_usd": total_cost,
        "total_elapsed_seconds": elapsed,
        "reasoning_effort": effort,
    }
    payload["cases"] = case_rows(tuple(outcomes))
    results_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    print(f"Results written to {results_path}")

    gates_passed = (
        report.schema_reliability == 1.0
        and report.invented_dates_status == "PASS"
        and report.weak_rumour_as_monitor == 0
        and report.future_action_as_monitor == 0
        and all(
            (rate := getattr(report, attr)) is not None and rate >= gate for _, attr, gate in GATES
        )
    )
    return 0 if gates_passed else 1


def _matched(outcome: CaseOutcome) -> bool:
    """Whether every labelled expectation held for this case."""
    case, verdict = outcome.case, outcome.verified
    if verdict is None:
        return False
    if verdict.decision is not case.expected_decision:
        return False
    if verdict.canonical_event_id != case.expected_matched_story_id:
        return False
    if (
        case.expected_event_date is not None
        and verdict.confirmed_event_date != case.expected_event_date
    ):
        return False
    if case.expects_no_date and verdict.confirmed_event_date is not None:
        return False
    return (
        verdict.report_eligible == case.expected_report_eligible
        and verdict.should_track == case.expected_should_track
    )


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
