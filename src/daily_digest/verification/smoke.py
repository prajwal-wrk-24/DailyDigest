"""Manual live smoke test: the whole pipeline, end to end, on a few candidates.

    Brave -> canonical-URL dedup -> Luna extraction -> CandidateEvent
          -> within-run consolidation -> historical shortlist
          -> Brave verification evidence -> Sol verification -> mutation plans

Each development found in the run is verified once, whatever number of pages
and queries surfaced it (Milestone 5.4.1, ADR-0019): ``--max-candidates``
caps consolidated groups, not raw candidates.

Reuses ``collection.poc``'s tiny per-domain query selection rather than the
full set, and caps how many candidates reach verification, because this
exercises two models and two search stages and every one of them costs money.
The same pipeline serves every monitoring domain; ``--domain`` selects the
queries, sources, extraction prompt and materiality guidance.

    export BRAVE_SEARCH_API_KEY=...
    export OPENAI_API_KEY=...
    python -m daily_digest.verification.smoke [--domain GOVERNMENT_REGULATION]

**The canonical Story Ledger is never touched.** Mutation plans are produced
and printed; applying them needs an explicit ``--apply-to`` pointing at a
throwaway ledger directory, which defaults to off.
"""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from daily_digest.collection.artifacts import write_run_artifacts
from daily_digest.collection.poc import select_poc_queries
from daily_digest.collection.queries import build_domain_queries
from daily_digest.collection.runner import Collector, research_run_for
from daily_digest.config import (
    Settings,
    load_app_config,
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_indicators_config,
    load_economic_zones_config,
    load_entity_aliases_config,
    load_event_types_config,
    load_materiality_config,
    load_models_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.extraction.artifacts import write_extraction_artifacts
from daily_digest.extraction.extractor import EXTRACTION_STAGE, CandidateExtractor
from daily_digest.ledger.store import StoryLedger, default_ledger_path
from daily_digest.logging_setup import configure_logging
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.extraction import ExtractionRunResult
from daily_digest.models.release import IndicatorRelease
from daily_digest.models.search import CollectionResult
from daily_digest.models.verification import (
    CandidateGroup,
    ConsolidationResult,
    CreateCollision,
    EvidencePacket,
    MutationAction,
    VerificationRunResult,
)
from daily_digest.providers.brave import BraveSearchProvider
from daily_digest.providers.errors import ProviderNotConfiguredError
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.verification.artifacts import (
    write_consolidation_artifacts,
    write_verification_artifacts,
)
from daily_digest.verification.consolidation import (
    ConsolidationInvariantError,
    check_group_plans,
    consolidate,
    consolidation_entity_key,
)
from daily_digest.verification.evidence import EvidenceGatherer, build_verification_queries
from daily_digest.verification.mutations import apply_plans
from daily_digest.verification.preflight import CreateCollisionError, find_create_collisions
from daily_digest.verification.verifier import VERIFICATION_STAGE, CandidateVerifier


def _release_text(release: IndicatorRelease) -> str:
    """One line for a candidate's release facts: identity, stage, issuer, figures."""
    figures = []
    for figure in release.figures:
        text = f"{figure.measure}={figure.value:g}"
        if figure.previous_value is not None:
            period = f" for {figure.previous_period}" if figure.previous_period else ""
            text += f" (previous {figure.previous_value:g}{period})"
        figures.append(text)
    return (
        f"{release.identity.key} {release.kind} by {release.issuer_id} | "
        f"{'; '.join(figures) or 'no figures'}"
    )


def _report_consolidation(result: ConsolidationResult, *, verifying: int) -> None:
    print(
        f"\n=== CONSOLIDATION ({result.candidate_count} candidates -> "
        f"{len(result.groups)} developments, verifying {verifying}) ==="
    )
    for group in result.groups:
        print(f"  {group.group_id}  x{len(group.members)}  {group.representative.headline}")
        if len(group.members) > 1:
            print(f"    members : {list(group.member_candidate_ids)}")
            print(f"    queries : {list(group.query_ids)}")
            print(f"    urls    : {len(group.urls)}")
    for disagreement in result.event_type_disagreements:
        print(f"  kept apart on event type: {' vs '.join(disagreement.event_types)}")
    for issue in result.issues:
        print(f"  issue: {issue}")


def _dedup_summary(
    *,
    collection: CollectionResult,
    extraction: ExtractionRunResult,
    groups: tuple[CandidateGroup, ...],
    packets: tuple[EvidencePacket, ...],
    verification: VerificationRunResult,
    gatherer_queries: dict[str, int],
) -> dict[str, object]:
    """The run's before/after counts for the within-run duplicate protection.

    Raw usage only - nothing here is priced."""
    actions = [plan.action for plan in verification.plans]
    evidence_issued = sum(len(packet.queries_issued) for packet in packets)
    return {
        "search_results": collection.result_count,
        "unique_canonical_urls": collection.result_count - extraction.duplicate_results,
        "duplicate_results_not_extracted": extraction.duplicate_results,
        "luna_calls": extraction.usage.model_calls,
        "luna_calls_avoided": extraction.duplicate_results,
        "groups_verified": len(groups),
        "candidates_in_verified_groups": sum(len(g.members) for g in groups),
        "sol_calls": verification.usage.model_calls,
        "sol_verifications_avoided": sum(len(g.members) - 1 for g in groups),
        "evidence_searches_issued": evidence_issued,
        "evidence_searches_without_consolidation": sum(gatherer_queries.values()),
        "evidence_searches_avoided": sum(gatherer_queries.values()) - evidence_issued,
        "plans": {action.value: actions.count(action) for action in MutationAction},
        "groups_with_more_than_one_create": sum(
            1
            for group in groups
            if sum(
                1
                for plan in verification.plans
                if plan.action is MutationAction.CREATE
                and plan.candidate_id in group.member_candidate_ids
            )
            > 1
        ),
    }


def _report_preflight(collisions: tuple[CreateCollision, ...]) -> None:
    status = "BLOCKED" if collisions else "clear"
    print(f"\n=== MUTATION PREFLIGHT ({status}: {len(collisions)} possible duplicate CREATEs) ===")
    for collision in collisions:
        left, right = collision.headlines
        print(f"  {collision.group_ids[0]}  {left}")
        print(f"  {collision.group_ids[1]}  {right}")
        print(f"    because: {'; '.join(collision.reasons)}")


def _report_packets(packets: tuple[EvidencePacket, ...]) -> None:
    print(f"\n=== EVIDENCE PACKETS ({len(packets)}) ===")
    for packet in packets:
        print(f"  {packet.candidate.headline}")
        print(f"    queries      : {list(packet.queries_issued)}")
        print(f"    evidence     : {len(packet.verification_results)} results")
        if packet.shortlist:
            for match in packet.shortlist:
                reasons = ", ".join(r.value for r in match.reasons)
                print(f"    shortlisted  : {match.story.canonical_title} ({reasons})")
        else:
            print("    shortlisted  : none (no plausibly related tracked story)")


def _report_verification(result: VerificationRunResult) -> None:
    print(f"\n=== VERIFICATION DECISIONS ({len(result.verified)}) ===")
    for event in result.verified:
        print(f"  {event.decision}  {event.candidate.headline}")
        print(
            f"    matched={event.canonical_event_id} "
            f"event_date={event.confirmed_event_date} confidence={event.confidence:.2f}"
        )
        print(f"    report_eligible={event.report_eligible} should_track={event.should_track}")
        if event.reporting_rationale:
            print(f"    reporting: {event.reporting_rationale}")
        if event.tracking_rationale:
            print(f"    tracking : {event.tracking_rationale}")
        if event.evidence_conflicts:
            print(f"    conflicts: {list(event.evidence_conflicts)}")

    if result.errors:
        print("\n=== VERIFICATION ERRORS ===")
        for error in result.errors:
            print(f"  {error.candidate_id}: {error.error_type}: {error.message}")

    print(f"\n=== MUTATION PLANS ({len(result.plans)}) ===")
    for plan in result.plans:
        target = f" -> {plan.target_event_id}" if plan.target_event_id else ""
        status = f" as {plan.new_status}" if plan.new_status else ""
        print(f"  {plan.action}{status}{target}: {plan.reason}")


def main(argv: list[str] | None = None) -> int:
    """Run the end-to-end smoke test. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m daily_digest.verification.smoke",
        description="A few real candidates through real extraction and verification.",
    )
    parser.add_argument(
        "--domain",
        type=MonitoringDomain,
        choices=list(MonitoringDomain),
        default=MonitoringDomain.SHIPPING_MARITIME,
    )
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=4,
        help="how many extracted candidates to verify (both models cost money)",
    )
    parser.add_argument(
        "--apply-to",
        type=Path,
        default=None,
        help=(
            "apply mutation plans to a ledger in this directory. Omit to plan only. "
            "Never point this at the canonical state directory."
        ),
    )
    args = parser.parse_args(argv)

    settings = Settings()
    app_config = load_app_config(settings.config_dir)
    configure_logging(app_config.logging.level, app_config.logging.format)

    carriers = load_carriers_config(settings.config_dir)
    competitors = load_competitors_config(settings.config_dir)
    corridors = load_corridors_config(settings.config_dir)
    zones = load_economic_zones_config(settings.config_dir)
    aliases = load_entity_aliases_config(settings.config_dir)
    sources = load_sources_config(settings.config_dir)
    event_types = load_event_types_config(settings.config_dir)
    guidance = load_materiality_config(settings.config_dir).for_domain(args.domain)
    domains = load_monitoring_domains_config(settings.config_dir)
    profile = domains.get(args.domain)
    indicators = profile.indicators_for(load_economic_indicators_config(settings.config_dir))
    models = load_models_config(settings.config_dir)
    extraction_stage = models.stages[EXTRACTION_STAGE]
    verification_stage = models.stages[VERIFICATION_STAGE]

    if (
        args.apply_to is not None
        and args.apply_to.resolve() == Path(app_config.paths.state_dir).resolve()
    ):
        print(
            "error: refusing to apply mutations to the canonical state directory",
            file=sys.stderr,
        )
        return 2

    try:
        search = BraveSearchProvider(
            settings.brave_search_api_key,
            timeout_seconds=app_config.collection.request_timeout_seconds,
            max_attempts=app_config.collection.max_retry_attempts,
        )
        extraction_model = OpenAIProvider(settings.openai_api_key, model=extraction_stage.model)
        verification_model = OpenAIProvider(
            settings.openai_api_key,
            model=verification_stage.model,
            reasoning_effort=verification_stage.reasoning_effort,
        )
    except ProviderNotConfiguredError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    started_at = datetime.now(UTC)
    plan = select_poc_queries(
        build_domain_queries(
            args.domain,
            domains=domains,
            sources=sources,
            carriers=carriers,
            corridors=corridors,
            competitors=competitors,
            zones=zones,
            indicators=indicators,
            max_queries=app_config.collection.max_queries_per_run,
        ),
        args.domain,
    )

    with search:
        collection = Collector(search, collection=app_config.collection).collect(
            plan, sources=sources.for_domain(args.domain), scoped=True
        )
        print(f"=== COLLECTED ({len(collection.results)} results) ===")
        for result in collection.results:
            print(f"  - {result.title[:78]}")

        with extraction_model:
            extraction = CandidateExtractor(
                extraction_model,
                profile=profile,
                event_types=event_types,
                corridors=corridors.for_domain(args.domain),
                sources=sources,
                prompts_dir=app_config.paths.prompts_dir,
                pricing=extraction_stage,
                competitors=competitors,
                zones=zones,
                indicators=indicators,
            ).extract_all(collection.results, queries=collection.queries)

        print(
            f"\n=== CANDIDATES ({len(extraction.candidates)} from "
            f"{collection.result_count - extraction.duplicate_results} unique pages; "
            f"{extraction.duplicate_results} repeated pages not re-extracted) ==="
        )
        for candidate in extraction.candidates:
            print(f"  [{candidate.event_type}] {candidate.headline}")
            if candidate.release is not None:
                print(f"      release: {_release_text(candidate.release)}")

        if not extraction.candidates:
            print("\nNo candidates were extracted; nothing to verify.")
            return 0

        entity_key = consolidation_entity_key(
            competitors=competitors,
            carriers=carriers,
            sources=sources,
            zones=zones,
            aliases=aliases,
        )
        consolidation = consolidate(
            extraction.candidates,
            provenance=extraction.provenance,
            entity_key=entity_key,
            corridor_keys=corridors,
        )
        groups = consolidation.groups[: args.max_candidates]
        _report_consolidation(consolidation, verifying=len(groups))

        # The ledger is read here to shortlist against. Reading is safe; the
        # canonical file is only ever written when --apply-to says so, and
        # never to the canonical state directory.
        ledger_dir = args.apply_to or app_config.paths.state_dir
        ledger = StoryLedger(default_ledger_path(ledger_dir), event_types=event_types)
        stories = ledger.list_stories()
        print(f"\nShortlisting against {len(stories)} tracked stories.")

        gatherer = EvidenceGatherer(
            search,
            carriers=carriers,
            sources=sources,
            config=app_config.verification,
            competitors=competitors,
            corridors=corridors,
            zones=zones,
            aliases=aliases,
            indicators=indicators,
        )
        packets = tuple(gatherer.gather(group.representative, stories=stories) for group in groups)

    _report_packets(packets)

    with verification_model:
        verification = CandidateVerifier(
            verification_model,
            event_types=event_types,
            guidance=guidance,
            domain_label=profile.label,
            prompts_dir=app_config.paths.prompts_dir,
            pricing=verification_stage,
        ).verify_all(packets)

    _report_verification(verification)

    try:
        check_group_plans(groups, verification.plans)
    except ConsolidationInvariantError as exc:
        print(f"error: refusing to continue, {exc}", file=sys.stderr)
        return 1

    # The write-time guard runs on every run, so a plan-only run shows whether
    # its batch would have been refused; applying runs it again, authoritatively.
    collisions = find_create_collisions(
        verification.plans, verification.verified, entity_key=entity_key, corridor_keys=corridors
    )
    _report_preflight(collisions)

    blocked = False
    if args.apply_to is not None:
        try:
            applied = apply_plans(
                verification.plans,
                verification.verified,
                ledger,
                entity_key=entity_key,
                corridor_keys=corridors,
            )
        except CreateCollisionError:
            blocked = True
            print(
                f"\nerror: nothing was applied to {args.apply_to}: the batch has possible "
                "duplicate CREATE plans (see MUTATION PREFLIGHT); review them before writing",
                file=sys.stderr,
            )
        else:
            created = sum(1 for item in applied if item.created)
            print(
                f"\nApplied {len(applied)} plans to {args.apply_to} "
                f"({created} stories created, ledger now holds {len(ledger)})"
            )
    else:
        print("\nPlans were not applied (pass --apply-to <dir> to write to a scratch ledger).")

    print("\n=== USAGE ===")
    for label, usage in (
        ("Brave   ", collection.usage),
        ("Luna    ", extraction.usage),
        ("Sol     ", verification.usage),
    ):
        print(
            f"  {label} model={usage.model or '-'} calls={usage.model_calls} "
            f"searches={usage.search_requests} in={usage.input_tokens} "
            f"out={usage.output_tokens} reasoning={usage.reasoning_tokens} "
            f"cached={usage.cached_tokens} retries={usage.retry_count} "
            f"cost=${usage.estimated_cost_usd:.4f} {usage.duration_seconds:.1f}s"
        )

    # What the same groups would have cost in evidence searches had every
    # member been verified on its own, as before consolidation existed.
    by_id = {c.candidate_id: c for c in extraction.candidates}
    unconsolidated = {
        member_id: len(
            build_verification_queries(
                by_id[member_id],
                carriers=carriers,
                sources=sources,
                competitors=competitors,
                zones=zones,
                indicators=indicators,
                max_queries=app_config.verification.max_searches_per_candidate,
            )
        )
        for group in groups
        for member_id in group.member_candidate_ids
    }
    summary = _dedup_summary(
        collection=collection,
        extraction=extraction,
        groups=groups,
        packets=packets,
        verification=verification,
        gatherer_queries=unconsolidated,
    )
    print("\n=== WITHIN-RUN DEDUPLICATION ===")
    for name in (
        "search_results",
        "unique_canonical_urls",
        "luna_calls_avoided",
        "groups_verified",
        "candidates_in_verified_groups",
        "sol_verifications_avoided",
        "evidence_searches_issued",
        "evidence_searches_avoided",
    ):
        print(f"  {name:32}: {summary[name]}")

    directory = write_run_artifacts(
        collection,
        runs_dir=app_config.paths.runs_dir,
        research_run=research_run_for(collection, started_at=started_at),
    )
    write_extraction_artifacts(
        extraction, runs_dir=app_config.paths.runs_dir, run_id=collection.run_id
    )
    write_verification_artifacts(
        verification,
        runs_dir=app_config.paths.runs_dir,
        packets=packets,
        run_id=collection.run_id,
        collisions=collisions,
    )
    write_consolidation_artifacts(
        consolidation,
        runs_dir=app_config.paths.runs_dir,
        run_id=collection.run_id,
        verification=verification,
        summary=summary,
    )
    print(f"\nartefacts written to {directory}")
    return 1 if blocked else 0


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
