"""The frozen duplicate-adjudication check (Milestone 9A, ADR-0030).

``evals/cases/duplicate_adjudication_v1.jsonl`` holds the genuine multi-outlet
duplicates that blocked M9A's live daily (L'IMAD / AD Ports, TiL / Dunkirk)
and deliberate traps (the tanker-insurance pair, two services of one carrier
at one port). Each case is run through the real consolidation and ambiguity
rule, then the real adjudicator:

- every case must reach the model: consolidation must not merge it, and every
  pair must be ambiguous (checked offline in the test suite);
- a SAME case passes when every pair is SAME_DEVELOPMENT and it ends as one
  group;
- a DIFFERENT case passes when no pair is SAME_DEVELOPMENT (UNCERTAIN keeps
  the groups apart, so it is a pass here: no false merge).

    python -m daily_digest.verification.adjudication_eval

Live: calls the configured ``duplicate_adjudication`` model. Nothing in the
test suite runs ``main``.
"""

import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

from pydantic import Field

from daily_digest.config import (
    Settings,
    load_app_config,
    load_carriers_config,
    load_competitors_config,
    load_economic_zones_config,
    load_entity_aliases_config,
    load_models_config,
    load_sources_config,
)
from daily_digest.logging_setup import configure_logging
from daily_digest.models.common import DomainModel
from daily_digest.models.enums import (
    CollectionMethod,
    IntelligenceDomain,
    MonitoringDomain,
    SourceTier,
    SourceType,
)
from daily_digest.models.events import CandidateEvent, Source
from daily_digest.models.identifiers import new_candidate_id
from daily_digest.models.search import ResultOrigin, canonical_url
from daily_digest.models.verification import AdjudicationResult, AdjudicationVerdict
from daily_digest.providers.errors import ProviderNotConfiguredError
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.verification.adjudication import ADJUDICATION_STAGE, DuplicateAdjudicator
from daily_digest.verification.consolidation import consolidate, consolidation_entity_key
from daily_digest.verification.shortlist import EntityKey

DEFAULT_FIXTURE: Final = Path("evals/cases/duplicate_adjudication_v1.jsonl")
_RETRIEVED: Final = datetime(2026, 9, 28, tzinfo=UTC)


class FixtureReport(DomainModel):
    headline: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    entities: tuple[str, ...] = ()
    countries: tuple[str, ...] = ()
    corridors: tuple[str, ...] = ()
    event_type: str = Field(min_length=1)
    intelligence_domain: IntelligenceDomain
    possible_event_date: date | None = None
    publisher: str = Field(min_length=1)
    url: str = Field(min_length=1)
    title: str = Field(min_length=1)
    publication_date: date | None = None
    snippet: str = ""


class AdjudicationCase(DomainModel):
    id: str = Field(min_length=1)
    expected: AdjudicationVerdict
    domain: MonitoringDomain
    origin: str = Field(min_length=1)
    candidates: tuple[FixtureReport, ...] = Field(min_length=2)


def load_cases(path: Path) -> tuple[AdjudicationCase, ...]:
    return tuple(
        AdjudicationCase.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )


def candidates_for(case: AdjudicationCase) -> tuple[CandidateEvent, ...]:
    """The case's reports as extraction would have produced them."""
    return tuple(
        CandidateEvent(
            candidate_id=new_candidate_id(),
            headline=r.headline,
            summary=r.summary,
            publication_date=r.publication_date,
            possible_event_date=r.possible_event_date,
            entities=r.entities,
            countries=r.countries,
            intelligence_domain=r.intelligence_domain,
            event_type=r.event_type,
            corridors=r.corridors,
            sources=(
                Source(
                    url=r.url,
                    title=r.title,
                    publisher=r.publisher,
                    publication_date=r.publication_date,
                    tier=SourceTier.TIER_2,
                    source_type=SourceType.TRADE_PRESS,
                    retrieved_at=_RETRIEVED,
                ),
            ),
            reason_for_candidate="frozen duplicate-adjudication case",
            collection_method=CollectionMethod.SEARCH,
        )
        for r in case.candidates
    )


def snippets_for(case: AdjudicationCase) -> dict[str, str]:
    return {canonical_url(r.url): r.snippet for r in case.candidates}


def run_case(
    case: AdjudicationCase,
    adjudicator: DuplicateAdjudicator,
    *,
    entity_key: EntityKey,
) -> AdjudicationResult:
    """Consolidate the case's reports, then adjudicate what is left."""
    candidates = candidates_for(case)
    provenance = {
        c.candidate_id: (ResultOrigin(query_id=f"fixture:{case.id}", url=str(c.sources[0].url)),)
        for c in candidates
    }
    consolidation = consolidate(candidates, provenance=provenance, entity_key=entity_key)
    return adjudicator.adjudicate(
        consolidation, candidates, entity_key=entity_key, snippets=snippets_for(case)
    )


def passed(case: AdjudicationCase, result: AdjudicationResult) -> bool:
    verdicts = [a.verdict for a in result.adjudications]
    if not verdicts:
        return False
    if case.expected is AdjudicationVerdict.SAME_DEVELOPMENT:
        return (
            all(v is AdjudicationVerdict.SAME_DEVELOPMENT for v in verdicts)
            and len(result.consolidation.groups) == 1
        )
    return AdjudicationVerdict.SAME_DEVELOPMENT not in verdicts


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - live entry point
    parser = argparse.ArgumentParser(prog="python -m daily_digest.verification.adjudication_eval")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--results", type=Path, default=None, help="write a JSON report here")
    args = parser.parse_args(argv)

    settings = Settings()
    config = settings.config_dir
    app = load_app_config(config)
    configure_logging(app.logging.level, app.logging.format)
    stage = load_models_config(config).stages[ADJUDICATION_STAGE]
    try:
        provider = OpenAIProvider(settings.openai_api_key, model=stage.model)
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    key = consolidation_entity_key(
        competitors=load_competitors_config(config),
        carriers=load_carriers_config(config),
        sources=load_sources_config(config),
        zones=load_economic_zones_config(config),
        aliases=load_entity_aliases_config(config),
    )
    report: list[dict[str, object]] = []
    ok = True
    with provider:
        for case in load_cases(args.fixture):
            adjudicator = DuplicateAdjudicator(
                provider, prompts_dir=app.paths.prompts_dir, model=stage
            )
            result = run_case(case, adjudicator, entity_key=key)
            good = passed(case, result)
            ok &= good
            print(f"{case.id:34} expected {case.expected:22} -> "
                  f"{[str(a.verdict) for a in result.adjudications]} groups="
                  f"{len(result.consolidation.groups)} {'PASS' if good else 'FAIL'}")  # fmt: skip
            for a in result.adjudications:
                print(f"    {a.verdict}: {a.reason} ({a.input_tokens}/{a.output_tokens} tokens)")
            report.append(
                {
                    "case": case.id,
                    "expected": str(case.expected),
                    "passed": good,
                    "metrics": result.metrics(),
                    "adjudications": [
                        json.loads(a.model_dump_json()) for a in result.adjudications
                    ],
                }
            )
    if args.results is not None:
        args.results.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("ALL PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
