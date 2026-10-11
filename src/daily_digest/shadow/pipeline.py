"""One monitoring domain's live run, for the shadow orchestrator (Milestone 9A).

This composes the existing stages in the order ``verification/smoke.py``
does, with the full configured query set instead of the smoke's tiny subset,
every consolidated development verified instead of a capped few, and the
mutation plans applied to the ledger it is given:

    build_domain_queries -> Collector -> CandidateExtractor.extract_all
      -> consolidate -> DuplicateAdjudicator -> EvidenceGatherer
      -> CandidateVerifier.verify_all -> check_group_plans
      -> find_create_collisions -> apply_plans (hard collisions only)
      -> the existing run artefact writers

Nothing here decides anything a stage decides. It adds only two run-level
checks the stages were never asked to make, because they only matter when a
job runs unattended: a stage that attempted work and failed on every item is
a failed run, not an empty one (:class:`StageFailedError`), and a batch the
preflight refused is reported as ``blocked`` with its artefacts written.

The CREATE-collision preflight is a backstop here (ADR-0030): after
deterministic consolidation and duplicate adjudication, a remaining possible
duplicate is applied as separate stories and reported (``flagged``). Only a
hard collision - two stories for one indicator release - refuses the batch.
"""

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from daily_digest.collection.artifacts import write_run_artifacts
from daily_digest.collection.queries import build_domain_queries
from daily_digest.collection.runner import Collector, research_run_for
from daily_digest.config import (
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
from daily_digest.config.schema import (
    AppConfig,
    CarriersConfig,
    CompetitorsConfig,
    CorridorsConfig,
    EconomicIndicatorsConfig,
    EconomicZonesConfig,
    EntityAliasesConfig,
    EventTypesConfig,
    MaterialityConfig,
    ModelsConfig,
    MonitoringDomainsConfig,
    SourcesConfig,
)
from daily_digest.extraction.artifacts import write_extraction_artifacts
from daily_digest.extraction.extractor import EXTRACTION_STAGE, CandidateExtractor
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.search import canonical_url
from daily_digest.models.verification import (
    AdjudicationResult,
    AppliedMutation,
    CreateCollision,
    LedgerMutationPlan,
    MutationAction,
)
from daily_digest.providers.base import SearchProvider
from daily_digest.providers.model import ModelProvider
from daily_digest.verification.adjudication import (
    ADJUDICATION_FILENAME,
    ADJUDICATION_STAGE,
    AdjudicationCache,
    DuplicateAdjudicator,
)
from daily_digest.verification.artifacts import (
    write_consolidation_artifacts,
    write_verification_artifacts,
)
from daily_digest.verification.consolidation import (
    check_group_plans,
    consolidate,
    consolidation_entity_key,
)
from daily_digest.verification.evidence import EvidenceGatherer
from daily_digest.verification.mutations import apply_plans
from daily_digest.verification.preflight import (
    CollisionPolicy,
    CreateCollisionError,
    collision_fingerprint,
    find_create_collisions,
    is_hard_collision,
)
from daily_digest.verification.shortlist import EntityKey
from daily_digest.verification.verifier import VERIFICATION_STAGE, CandidateVerifier


@dataclass(frozen=True)
class Registries:
    """Every configuration the pipeline reads, loaded once."""

    app: AppConfig
    carriers: CarriersConfig
    competitors: CompetitorsConfig
    corridors: CorridorsConfig
    zones: EconomicZonesConfig
    aliases: EntityAliasesConfig
    sources: SourcesConfig
    event_types: EventTypesConfig
    materiality: MaterialityConfig
    domains: MonitoringDomainsConfig
    indicators: EconomicIndicatorsConfig
    models: ModelsConfig

    @property
    def entity_key(self) -> EntityKey:
        return consolidation_entity_key(
            competitors=self.competitors,
            carriers=self.carriers,
            sources=self.sources,
            zones=self.zones,
            aliases=self.aliases,
        )


def load_registries(config_dir: Path | str) -> Registries:
    return Registries(
        app=load_app_config(config_dir),
        carriers=load_carriers_config(config_dir),
        competitors=load_competitors_config(config_dir),
        corridors=load_corridors_config(config_dir),
        zones=load_economic_zones_config(config_dir),
        aliases=load_entity_aliases_config(config_dir),
        sources=load_sources_config(config_dir),
        event_types=load_event_types_config(config_dir),
        materiality=load_materiality_config(config_dir),
        domains=load_monitoring_domains_config(config_dir),
        indicators=load_economic_indicators_config(config_dir),
        models=load_models_config(config_dir),
    )


class StageFailedError(Exception):
    """A stage attempted work and every attempt failed: the run cannot be
    reported as merely quiet."""

    def __init__(self, domain: MonitoringDomain, stage: str, failures: int, sample: str) -> None:
        super().__init__(f"{domain}: every {stage} item failed ({failures}); first error: {sample}")
        self.stage = stage


@dataclass
class DomainRun:
    """What one domain's run did, for the run summary and the record."""

    domain: MonitoringDomain
    run_id: str
    run_dir: Path
    queries: int
    search_results: int
    unique_pages: int
    candidates: int
    groups: int
    verified: tuple[VerifiedEvent, ...]
    plans: dict[str, int]
    collection_errors: int
    extraction_errors: int
    verification_errors: int
    evidence_searches: int
    collisions: tuple[CreateCollision, ...]
    """The collisions that refuse the batch: hard, and not waived."""

    fingerprints: tuple[str, ...]
    """Their fingerprints, in the same order."""

    waived: tuple[str, ...]
    """Reviewed ALLOW_DISTINCT fingerprints that matched in this run."""

    sources: dict[str, tuple[tuple[str, ...], ...]]
    """Each collision fingerprint's two sides' source URLs, for the reviewer."""

    blocked: bool
    created: int
    updated: int
    started_at: datetime
    finished_at: datetime
    """Real execution times; the verdicts carry the run's logical times."""

    usage: dict[str, ProviderUsage] = field(default_factory=dict)
    seconds: float = 0.0

    possible_duplicates: tuple[CreateCollision, ...] = ()
    """Collisions the backstop reported but let through as separate stories
    (ADR-0030), for review."""

    possible_fingerprints: tuple[str, ...] = ()
    """Their fingerprints, in the same order."""

    adjudication: AdjudicationResult | None = None
    """What duplicate adjudication asked and merged in this domain."""

    mutation_plans: tuple[LedgerMutationPlan, ...] = ()
    """The plan derived from each verdict, in verification order."""

    applied: tuple[AppliedMutation, ...] = ()
    """What applying those plans did, with the story and milestone each created or
    extended. Empty when the preflight refused the batch."""

    @property
    def decisions(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for event in self.verified:
            counts[str(event.decision)] = counts.get(str(event.decision), 0) + 1
        return counts

    @property
    def reportable(self) -> int:
        return sum(1 for event in self.verified if event.report_eligible)


WAIVERS_FILENAME = "collision_waivers.json"
"""Written into a domain run's directory when a reviewed pair was let through."""

SYSTEMIC_FAILURE_MINIMUM = 3
"""A stage is failed outright only when at least this many items were tried
and all failed: one or two item-level failures are ordinary, recorded, and
never enough to tell a broken stage from bad luck."""


def _all_failed(domain: MonitoringDomain, stage: str, attempted: int, errors: list[str]) -> None:
    if attempted >= SYSTEMIC_FAILURE_MINIMUM and len(errors) >= attempted:
        raise StageFailedError(domain, stage, len(errors), errors[0])


def run_domain(
    domain: MonitoringDomain,
    *,
    registries: Registries,
    search: SearchProvider,
    extraction_model: ModelProvider,
    verification_model: ModelProvider,
    ledger: StoryLedger,
    runs_dir: Path,
    stamps: Iterator[datetime],
    allowed: frozenset[str] = frozenset(),
    adjudication_model: ModelProvider | None = None,
    adjudication_cache: AdjudicationCache | None = None,
    evidence_search: SearchProvider | None = None,
) -> DomainRun:
    """Run one domain end to end and apply its plans to ``ledger``.

    The batch is applied all-or-nothing (``apply_plans`` inside
    ``StoryLedger.atomic()``): a refused batch leaves ``ledger`` untouched
    and returns ``blocked=True``. Verdicts are stamped from ``stamps``, the
    run's logical times; ``allowed`` holds the fingerprints of collision pairs
    a person recorded as distinct.

    With ``adjudication_model``, the ambiguous pairs consolidation leaves are
    adjudicated (cached in ``adjudication_cache``) before verification, and
    only hard collisions refuse the batch; a remaining possible duplicate is
    applied as separate stories and reported (ADR-0030). Without it, every
    collision refuses the batch, as ADR-0019 first specified.

    ``evidence_search`` is the provider the targeted verification searches use. It
    defaults to ``search``: the same provider, so nothing changes unless a caller wants
    those requests told apart (provider-call telemetry labels them
    ``verification_evidence``, ADR-0032).

    Raises:
        StageFailedError: collection, extraction or verification attempted
            items and every one failed.
        ConsolidationInvariantError: a group got more than one plan.
    """
    reg = registries
    started = time.monotonic()
    started_at = datetime.now(UTC)
    profile = reg.domains.get(domain)
    indicators = profile.indicators_for(reg.indicators)
    stages = reg.models.stages

    plan = build_domain_queries(
        domain,
        domains=reg.domains,
        sources=reg.sources,
        carriers=reg.carriers,
        corridors=reg.corridors,
        competitors=reg.competitors,
        zones=reg.zones,
        indicators=indicators,
        max_queries=reg.app.collection.max_queries_per_run,
    )
    collection = Collector(search, collection=reg.app.collection).collect(
        plan, sources=reg.sources.for_domain(domain), scoped=False
    )
    _all_failed(
        domain, "collection", len(collection.queries), [e.message for e in collection.errors]
    )

    extraction = CandidateExtractor(
        extraction_model,
        profile=profile,
        event_types=reg.event_types,
        corridors=reg.corridors.for_domain(domain),
        sources=reg.sources,
        prompts_dir=reg.app.paths.prompts_dir,
        pricing=stages[EXTRACTION_STAGE],
        competitors=reg.competitors,
        zones=reg.zones,
        indicators=indicators,
    ).extract_all(collection.results, queries=collection.queries)
    unique_pages = collection.result_count - extraction.duplicate_results
    _all_failed(domain, "extraction", unique_pages, [e.message for e in extraction.errors])

    entity_key = reg.entity_key
    consolidation = consolidate(
        extraction.candidates,
        provenance=extraction.provenance,
        entity_key=entity_key,
        corridor_keys=reg.corridors,
    )
    adjudication: AdjudicationResult | None = None
    if adjudication_model is not None:
        adjudication = DuplicateAdjudicator(
            adjudication_model,
            prompts_dir=reg.app.paths.prompts_dir,
            model=stages[ADJUDICATION_STAGE],
            cache=adjudication_cache,
        ).adjudicate(
            consolidation,
            extraction.candidates,
            entity_key=entity_key,
            corridor_keys=reg.corridors,
            snippets={canonical_url(str(r.url)): r.snippet for r in collection.results},
        )
        consolidation = adjudication.consolidation
    groups = consolidation.groups
    gatherer = EvidenceGatherer(
        evidence_search or search,
        carriers=reg.carriers,
        sources=reg.sources,
        config=reg.app.verification,
        competitors=reg.competitors,
        corridors=reg.corridors,
        zones=reg.zones,
        aliases=reg.aliases,
        indicators=indicators,
    )
    stories = ledger.list_stories()
    packets = tuple(gatherer.gather(g.representative, stories=stories) for g in groups)
    verification = CandidateVerifier(
        verification_model,
        event_types=reg.event_types,
        guidance=reg.materiality.for_domain(domain),
        domain_label=profile.label,
        prompts_dir=reg.app.paths.prompts_dir,
        pricing=stages[VERIFICATION_STAGE],
    ).verify_all(packets)
    # The run's logical time, not the wall clock: a verdict belongs to the
    # window of the run that produced it (records.logical_stamps).
    verification = verification.model_copy(
        update={
            "verified": tuple(
                VerifiedEvent.model_validate({**event.model_dump(), "verified_at": next(stamps)})
                for event in verification.verified
            )
        }
    )

    # Every artefact is written before anything can stop the run, so a
    # failed or refused domain can still be investigated from its files.
    run_dir = write_run_artifacts(
        collection,
        runs_dir=runs_dir,
        research_run=research_run_for(collection, started_at=started_at),
    )
    write_extraction_artifacts(extraction, runs_dir=runs_dir, run_id=collection.run_id)
    found = find_create_collisions(
        verification.plans,
        verification.verified,
        entity_key=entity_key,
        corridor_keys=reg.corridors,
    )
    fingerprints = tuple(collision_fingerprint(c, verification.verified) for c in found)
    policy = (
        CollisionPolicy.REFUSE_ALL
        if adjudication_model is None
        else CollisionPolicy.REFUSE_HARD_ONLY
    )
    # A reviewed ALLOW_DISTINCT decision waives only a pair that may be two developments. A
    # hard (release-identity) collision is never waived, even by a decision recorded before
    # that rule: one release identity is one story (ADR-0024).
    decided = [
        (c, fp) for c, fp in zip(found, fingerprints, strict=True)
        if fp in allowed and not is_hard_collision(c, verification.verified)
    ]  # fmt: skip
    waived = tuple(decided)
    remaining = [
        (c, fp) for c, fp in zip(found, fingerprints, strict=True) if (c, fp) not in decided
    ]
    refusing = [
        (c, fp)
        for c, fp in remaining
        if policy is CollisionPolicy.REFUSE_ALL or is_hard_collision(c, verification.verified)
    ]
    flagged = [(c, fp) for c, fp in remaining if (c, fp) not in refusing]
    collisions = tuple(c for c, _ in refusing)
    write_verification_artifacts(
        verification,
        runs_dir=runs_dir,
        packets=packets,
        run_id=collection.run_id,
        collisions=collisions,
        possible_duplicates=tuple(c for c, _ in flagged),
    )
    if adjudication is not None:
        (run_dir / ADJUDICATION_FILENAME).write_text(
            "".join(a.model_dump_json() + "\n" for a in adjudication.adjudications),
            encoding="utf-8",
        )
    if waived:
        (run_dir / WAIVERS_FILENAME).write_text(
            json.dumps(
                [{"fingerprint": fp, **json.loads(c.model_dump_json())} for c, fp in waived],
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    write_consolidation_artifacts(
        consolidation,
        runs_dir=runs_dir,
        run_id=collection.run_id,
        verification=verification,
        summary=(
            {
                "duplicate_adjudication": adjudication.metrics(),
                "merged_clusters": [list(ids) for ids in adjudication.merged],
                "not_merged": list(adjudication.not_merged),
            }
            if adjudication is not None
            else None
        ),
    )
    _all_failed(domain, "verification", len(groups), [e.message for e in verification.errors])
    check_group_plans(groups, verification.plans)

    applied: tuple[AppliedMutation, ...] = ()
    blocked = False
    try:
        applied = apply_plans(
            verification.plans,
            verification.verified,
            ledger,
            entity_key=entity_key,
            corridor_keys=reg.corridors,
            allowed_collisions=frozenset(fp for _, fp in waived),
            collision_policy=policy,
        )
    except CreateCollisionError:
        blocked = True

    actions = [p.action for p in verification.plans]
    by_id = {event.candidate.candidate_id: event for event in verification.verified}
    return DomainRun(
        domain=domain,
        run_id=collection.run_id,
        run_dir=run_dir,
        queries=collection.query_count,
        search_results=collection.result_count,
        unique_pages=unique_pages,
        candidates=len(extraction.candidates),
        groups=len(groups),
        verified=verification.verified,
        plans={str(action): actions.count(action) for action in MutationAction},
        collection_errors=len(collection.errors),
        extraction_errors=len(extraction.errors),
        verification_errors=len(verification.errors),
        evidence_searches=sum(len(p.queries_issued) for p in packets),
        collisions=collisions,
        fingerprints=tuple(fp for _, fp in refusing),
        waived=tuple(fp for _, fp in waived),
        sources={
            fp: tuple(
                tuple(str(src.url) for src in by_id[cid].candidate.sources)
                for cid in c.candidate_ids
            )
            for c, fp in zip(found, fingerprints, strict=True)
        },
        blocked=blocked,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        created=sum(1 for a in applied if a.created),
        updated=sum(
            1 for a in applied if a.plan.action is MutationAction.UPDATE and a.event_id is not None
        ),
        usage={
            "search": collection.usage,
            "extraction": extraction.usage,
            **({ADJUDICATION_STAGE: adjudication.usage} if adjudication is not None else {}),
            "verification": verification.usage,
        },
        seconds=time.monotonic() - started,
        possible_duplicates=tuple(c for c, _ in flagged),
        possible_fingerprints=tuple(fp for _, fp in flagged),
        adjudication=adjudication,
        mutation_plans=verification.plans,
        applied=applied,
    )
