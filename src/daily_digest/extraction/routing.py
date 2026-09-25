"""Cross-domain routing check: does each domain's extractor keep to its own ground?

One article can mention a law, a port, a rail link and a zone. Ownership follows
the central development (ADR-0018, ADR-0020), and each monitoring domain's
prompt says what belongs to the others. This command checks that on a small
frozen fixture: every row names the domain that owns its development and, per
domain, whether that domain's extractor should return a candidate. The owner
should accept; a domain the row is routed away from should reject. A row with
no owner is a development no configured domain monitors - Marine Services
(Milestone 5.6) - and every domain it lists must reject it.

    export OPENAI_API_KEY=...
    python -m daily_digest.extraction.routing [--fixture ...]

Domain-neutral: the rows decide which extractors run. Scoring is pure and unit
tested; only the command calls a real model.
"""

import argparse
import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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
from daily_digest.extraction.extractor import (
    EXTRACTION_STAGE,
    CandidateExtractor,
    ExtractionAssemblyError,
)
from daily_digest.logging_setup import configure_logging
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.search import SearchResult
from daily_digest.providers.errors import ProviderError, ProviderNotConfiguredError
from daily_digest.providers.openai import OpenAIProvider

DEFAULT_FIXTURE = Path("evals/cases/economic_zones_routing_v1.jsonl")
ROUTING_GATE = 1.0
"""Every routing check must hold: a domain absorbing another's development, or
refusing its own, is exactly what this fixture exists to catch."""


@dataclass(frozen=True)
class RoutingCase:
    """One frozen article and, per domain, whether that domain should take it."""

    case_id: str
    category: str
    owner: MonitoringDomain | None
    """``None`` when no configured domain owns the development."""
    search_result: SearchResult
    expected: Mapping[MonitoringDomain, bool]

    def __post_init__(self) -> None:
        if self.owner is None:
            if any(self.expected.values()):
                raise ValueError(f"{self.case_id}: an unowned development must be rejected")
        elif self.expected.get(self.owner) is not True:
            raise ValueError(f"{self.case_id}: the owning domain must be expected to accept")


@dataclass(frozen=True)
class RoutingVerdict:
    """What one domain's extractor did with one routing case."""

    case_id: str
    domain: MonitoringDomain
    expected_candidate: bool
    is_candidate: bool | None
    """``None`` when the call failed - a failure never counts as correct."""
    event_type: str | None = None
    error: str | None = None

    @property
    def correct(self) -> bool:
        return self.is_candidate is not None and self.is_candidate == self.expected_candidate


def load_routing_cases(path: Path | str) -> tuple[RoutingCase, ...]:
    """Read the JSONL routing fixture."""
    cases: list[RoutingCase] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row: dict[str, Any] = json.loads(line)
        cases.append(
            RoutingCase(
                case_id=row["id"],
                category=row["category"],
                owner=MonitoringDomain(row["owner"]) if row["owner"] is not None else None,
                search_result=SearchResult.model_validate(row["search_result"]),
                expected={MonitoringDomain(k): bool(v) for k, v in row["expected"].items()},
            )
        )
    return tuple(cases)


def run_routing(
    cases: tuple[RoutingCase, ...],
    extractor_for: Callable[[MonitoringDomain], CandidateExtractor],
) -> tuple[RoutingVerdict, ...]:
    """Run every (case, domain) check the fixture labels, in fixture order."""
    verdicts: list[RoutingVerdict] = []
    for case in cases:
        for domain, expected in case.expected.items():
            try:
                decision, _ = extractor_for(domain).extract_one(case.search_result)
            except (ProviderError, ExtractionAssemblyError) as exc:
                verdicts.append(
                    RoutingVerdict(
                        case_id=case.case_id,
                        domain=domain,
                        expected_candidate=expected,
                        is_candidate=None,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
                continue
            verdicts.append(
                RoutingVerdict(
                    case_id=case.case_id,
                    domain=domain,
                    expected_candidate=expected,
                    is_candidate=decision.is_candidate,
                    event_type=decision.candidate.event_type if decision.candidate else None,
                )
            )
    return tuple(verdicts)


def routing_accuracy(verdicts: tuple[RoutingVerdict, ...]) -> float | None:
    """Share of checks that held; ``None`` (NOT_MEASURABLE) with no checks."""
    if not verdicts:
        return None
    return sum(v.correct for v in verdicts) / len(verdicts)


def main(argv: list[str] | None = None) -> int:
    """Run the routing check. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.extraction.routing",
        description="Check that each domain's extractor accepts its own development only.",
    )
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--results-dir", type=Path, default=Path("evals/results"))
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)
    domains = load_monitoring_domains_config(settings.config_dir)
    event_types = load_event_types_config(settings.config_dir)
    corridors = load_corridors_config(settings.config_dir)
    sources = load_sources_config(settings.config_dir)
    competitors = load_competitors_config(settings.config_dir)
    zones = load_economic_zones_config(settings.config_dir)
    indicators = load_economic_indicators_config(settings.config_dir)
    stage = load_models_config(settings.config_dir).stages[EXTRACTION_STAGE]

    try:
        provider = OpenAIProvider(settings.openai_api_key, model=stage.model)
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    extractors: dict[MonitoringDomain, CandidateExtractor] = {}

    def extractor_for(domain: MonitoringDomain) -> CandidateExtractor:
        if domain not in extractors:
            extractors[domain] = CandidateExtractor(
                provider,
                profile=domains.get(domain),
                event_types=event_types,
                corridors=corridors.for_domain(domain),
                sources=sources,
                prompts_dir=app_config.paths.prompts_dir,
                pricing=stage,
                competitors=competitors,
                zones=zones,
                indicators=domains.get(domain).indicators_for(indicators),
            )
        return extractors[domain]

    cases = load_routing_cases(args.fixture)
    with provider:
        verdicts = run_routing(cases, extractor_for)

    for verdict in verdicts:
        outcome = (
            f"ERROR({verdict.error})"
            if verdict.is_candidate is None
            else ("CANDIDATE" if verdict.is_candidate else "no-candidate")
        )
        mark = "ok  " if verdict.correct else "MISS"
        print(
            f"  {mark} {verdict.case_id:40} {verdict.domain:34} "
            f"expected={'CANDIDATE' if verdict.expected_candidate else 'no-candidate':12} "
            f"-> {outcome} {verdict.event_type or ''}"
        )
    accuracy = routing_accuracy(verdicts)
    passed = accuracy is not None and accuracy >= ROUTING_GATE
    shown = "NOT_MEASURABLE" if accuracy is None else f"{accuracy:.0%}"
    correct = sum(v.correct for v in verdicts)
    print(
        f"\nRouting accuracy: {shown} ({correct}/{len(verdicts)}) "
        f"[gate = 100%: {'PASS' if passed else 'FAIL'}]"
    )

    args.results_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = args.results_dir / f"{args.fixture.stem}_{stage.model}_{timestamp}.json"
    path.write_text(
        json.dumps(
            {
                "accuracy": accuracy,
                "passed": passed,
                "verdicts": [
                    {
                        "case_id": v.case_id,
                        "domain": v.domain.value,
                        "expected_candidate": v.expected_candidate,
                        "is_candidate": v.is_candidate,
                        "event_type": v.event_type,
                        "error": v.error,
                    }
                    for v in verdicts
                ],
            },
            indent=2,
        )
        + "\n"
    )
    print(f"Results written to {path}")
    return 0 if passed else 1


if __name__ == "__main__":  # pragma: no cover - manual entry point
    sys.exit(main())
