"""Early-signal extraction readiness (Milestone 9A).

M8's live-model run showed Luna declining four of six credible developing
signals before verification could judge them. The Watchlist depends on
extraction admitting them: only a candidate can become a MONITOR. This check
measures exactly that question, and nothing downstream of it:

    credible identifiable development  ->  candidate

It is not a verification fixture. Extraction never decides MONITOR, NEW,
report eligibility or tracking (ADR-0011); it only admits or declines. Each
case in ``evals/cases/early_signal_extraction_v1.jsonl`` is one search result
for one monitoring domain, labelled with its signal class:

* ``developing`` - a credible developing signal (a draft, a tender, a
  preferred bidder, confirmed or credibly reported talks, a commissioned
  study, an unfolding disruption). It must be admitted, so that verification
  can decide MONITOR or better (ADR-0026).
* ``established_future`` - a development formally decided, signed, awarded,
  adopted or announced that takes effect later. It must be admitted: "future"
  is never a reason to decline.
* ``weak`` - anonymous rumour, vague speculation, commentary, opinion, an
  unsourced social post, a scheduled release with no new development. It must
  not be admitted.

The gates were frozen before the first live run (``GATES``). Scoring reuses
:func:`daily_digest.extraction.evaluation.score` per class, so schema,
provider-failure and invented-date accounting are the extraction baselines'
own.

    export OPENAI_API_KEY=...
    python -m daily_digest.extraction.early_signal
"""

import argparse
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal, get_args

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
from daily_digest.extraction.evaluate import _run_case
from daily_digest.extraction.evaluation import (
    CaseOutcome,
    EvaluationReport,
    LabelledCase,
    case_rows,
    load_cases,
    score,
)
from daily_digest.extraction.extractor import EXTRACTION_STAGE, CandidateExtractor
from daily_digest.logging_setup import configure_logging
from daily_digest.models.enums import MonitoringDomain
from daily_digest.providers.errors import ProviderNotConfiguredError
from daily_digest.providers.openai import OpenAIProvider

SignalClass = Literal["developing", "established_future", "weak"]
SIGNAL_CLASSES: Final[tuple[SignalClass, ...]] = get_args(SignalClass)

DEFAULT_FIXTURE: Final = Path("evals/cases/early_signal_extraction_v1.jsonl")

DEVELOPING_RECALL_GATE: Final = 0.90
ESTABLISHED_FUTURE_RECALL_GATE: Final = 1.0
GATES: Final = {
    "developing_recall": f">= {DEVELOPING_RECALL_GATE:.0%}",
    "established_future_recall": f"= {ESTABLISHED_FUTURE_RECALL_GATE:.0%}",
    "weak_false_positives": "= 0",
    "schema_reliability": "= 100%",
    "provider_failures": "= 0",
    "invented_dates": "= 0",
}
"""Frozen before the first live run (Milestone 9A). Never lowered after it."""


class EarlySignalFixtureError(ValueError):
    """A fixture row whose label contradicts its signal class."""


@dataclass(frozen=True)
class EarlySignalCase:
    """One labelled result, the domain whose extractor sees it, and its class."""

    case: LabelledCase
    domain: MonitoringDomain
    signal: SignalClass


def load_early_signal_cases(path: Path | str) -> tuple[EarlySignalCase, ...]:
    """Read the fixture. A developing or established case must be labelled a
    candidate and a weak case must not: the class *is* the expectation."""
    labelled = {case.case_id: case for case in load_cases(path)}
    cases: list[EarlySignalCase] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row: dict[str, Any] = json.loads(line)
        signal = row["signal"]
        if signal not in SIGNAL_CLASSES:
            raise EarlySignalFixtureError(f"{row['id']}: unknown signal class {signal!r}")
        case = labelled[row["id"]]
        if case.expected_is_candidate is (signal == "weak"):
            raise EarlySignalFixtureError(
                f"{row['id']}: a {signal} case must be labelled is_candidate={signal != 'weak'}"
            )
        cases.append(
            EarlySignalCase(case=case, domain=MonitoringDomain(row["domain"]), signal=signal)
        )
    return tuple(cases)


@dataclass(frozen=True)
class EarlySignalReport:
    """Per-class extraction reports and the frozen gates over them."""

    by_class: dict[SignalClass, EvaluationReport]
    overall: EvaluationReport

    @property
    def developing_recall(self) -> float | None:
        return self.by_class["developing"].recall

    @property
    def established_future_recall(self) -> float | None:
        return self.by_class["established_future"].recall

    @property
    def weak_false_positives(self) -> int:
        return self.by_class["weak"].emitted_candidates

    def gates(self) -> dict[str, tuple[object, bool]]:
        """Gate name -> (measured value, passed). A rate that could not be
        measured never passes."""
        developing = self.developing_recall
        established = self.established_future_recall
        reliability = self.overall.schema_reliability
        return {
            "developing_recall": (
                developing,
                developing is not None and developing >= DEVELOPING_RECALL_GATE,
            ),
            "established_future_recall": (
                established,
                established is not None and established >= ESTABLISHED_FUTURE_RECALL_GATE,
            ),
            "weak_false_positives": (
                self.weak_false_positives,
                self.weak_false_positives == 0 and self.by_class["weak"].total_cases > 0,
            ),
            "schema_reliability": (reliability, reliability == 1.0),
            "provider_failures": (
                self.overall.provider_failures,
                self.overall.provider_failures == 0,
            ),
            "invented_dates": (self.overall.invented_dates, self.overall.invented_dates == 0),
        }

    @property
    def passed(self) -> bool:
        return all(ok for _, ok in self.gates().values())


def score_early_signals(
    results: Sequence[tuple[EarlySignalCase, CaseOutcome]],
) -> EarlySignalReport:
    """Score every class separately, and the whole run together."""
    return EarlySignalReport(
        by_class={
            signal: score(tuple(o for c, o in results if c.signal == signal))
            for signal in SIGNAL_CLASSES
        },
        overall=score(tuple(outcome for _, outcome in results)),
    )


def main(argv: list[str] | None = None) -> int:
    """Run the early-signal check live. Returns 0 only when every gate passes."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.extraction.early_signal",
        description="Does extraction admit credible developing signals, across the domains?",
    )
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--model", default=None, help="override the configured extraction model")
    parser.add_argument("--results-dir", type=Path, default=Path("evals/results"))
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)
    stage = load_models_config(settings.config_dir).stages[EXTRACTION_STAGE]
    model = args.model or stage.model
    try:
        provider = OpenAIProvider(settings.openai_api_key, model=model)
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    event_types = load_event_types_config(settings.config_dir)
    corridors = load_corridors_config(settings.config_dir)
    sources = load_sources_config(settings.config_dir)
    competitors = load_competitors_config(settings.config_dir)
    zones = load_economic_zones_config(settings.config_dir)
    domains = load_monitoring_domains_config(settings.config_dir)
    indicators = load_economic_indicators_config(settings.config_dir)

    def extractor_for(domain: MonitoringDomain) -> CandidateExtractor:
        profile = domains.get(domain)
        return CandidateExtractor(
            provider,
            profile=profile,
            event_types=event_types,
            corridors=corridors.for_domain(domain),
            sources=sources,
            prompts_dir=app_config.paths.prompts_dir,
            pricing=stage,
            competitors=competitors,
            zones=zones,
            indicators=profile.indicators_for(indicators),
        )

    cases = load_early_signal_cases(args.fixture)
    print(f"Loaded {len(cases)} early-signal cases from {args.fixture}")
    extractors: dict[MonitoringDomain, CandidateExtractor] = {}
    results: list[tuple[EarlySignalCase, CaseOutcome]] = []
    started = time.monotonic()
    with provider:
        for item in cases:
            extractor = extractors.setdefault(item.domain, extractor_for(item.domain))
            outcome, _usage = _run_case(extractor, item.case)
            results.append((item, outcome))
            status = (
                f"ERROR({outcome.failure_stage})"
                if outcome.decision is None
                else ("CANDIDATE" if outcome.decision.is_candidate else "no-candidate")
            )
            print(f"  {item.case.case_id:44} {item.signal:18} -> {status}")
    elapsed = time.monotonic() - started

    report = score_early_signals(results)
    print("\n=== EARLY-SIGNAL GATES (frozen before the run) ===")
    gates = report.gates()
    for name, (value, ok) in gates.items():
        shown = f"{value:.0%}" if isinstance(value, float) else str(value)
        print(f"  {name:27} {shown:>6}  [gate {GATES[name]}] {'PASS' if ok else 'FAIL'}")
    print(f"  elapsed {elapsed:.1f}s")

    args.results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = args.results_dir / f"{args.fixture.stem}_{model}_{stamp}.json"
    rows = case_rows(tuple(outcome for _, outcome in results))
    for row, (item, _) in zip(rows, results, strict=True):
        row["domain"] = str(item.domain)
        row["signal"] = item.signal
    payload = {
        "fixture": str(args.fixture),
        "model": model,
        "elapsed_seconds": elapsed,
        "gates": {
            name: {"value": value, "gate": GATES[name], "passed": ok}
            for name, (value, ok) in gates.items()
        },
        "by_class": {signal: r.as_dict() for signal, r in report.by_class.items()},
        "cases": rows,
    }
    path.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n", "utf-8")
    print(f"results written to {path}")
    return 0 if report.passed else 1


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
