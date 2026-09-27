"""Run a frozen scenario through the whole V1 system on one scratch ledger.

    frozen search results
        -> CandidateExtractor.extract_all        (real; model replayed or live)
        -> consolidate                           (real)
        -> EvidenceGatherer: shortlist + packet  (real; evidence frozen)
        -> CandidateVerifier                     (real; model replayed or live)
        -> check_group_plans, preflight, apply_plans -> ONE scratch StoryLedger
        -> run artefacts                         (real writers, scratch runs/)
    per day:
        -> read_verified -> assemble_daily_input -> DailyDigestWriter -> compose -> render
    per week:
        -> read_verified -> assemble_weekly_input -> WeeklyDigestWriter -> compose -> render

Runs execute in time order on one ledger, so day N shortlists against what
days 0..N-1 wrote. The harness is the clock: every verdict is re-stamped with
the scenario's fixed run time before its plan is applied, exactly as the
Milestone 7 fixture used fixed times, and nothing else reads the wall clock
except usage durations.

Nothing here decides anything the pipeline decides. The harness only feeds
frozen inputs in, records what came out, and refuses to run anywhere near the
canonical Story Ledger (ADR-0028).
"""

import hashlib
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

from pydantic import HttpUrl, ValidationError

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
from daily_digest.e2e.replay import (
    FrozenSearchProvider,
    ReplayModelProvider,
    daily_draft,
    result_url,
    weekly_draft,
)
from daily_digest.e2e.scenario import (
    DailyCase,
    FrozenDevelopment,
    FrozenRun,
    Scenario,
    WeeklyCase,
    not_a_candidate,
)
from daily_digest.extraction.extractor import EXTRACTION_STAGE, CandidateExtractor
from daily_digest.ledger.store import StoryLedger, default_ledger_path
from daily_digest.models.digest import DailyDigest, DailyDigestInput, ReportingWindow
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.extraction import ExtractionRunResult
from daily_digest.models.identifiers import new_digest_id
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.search import SearchResult
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import (
    AppliedMutation,
    ConsolidationResult,
    CreateCollision,
    EvidencePacket,
    LedgerMutationPlan,
    MutationAction,
    VerificationError,
)
from daily_digest.models.weekly import WeeklyDigest, WeeklyDigestInput
from daily_digest.providers.errors import ProviderError
from daily_digest.providers.model import ModelProvider, ModelRequest
from daily_digest.reporting.artifacts import write_digest_artifacts, write_weekly_artifacts
from daily_digest.reporting.assembler import assemble_daily_input, produced_milestone
from daily_digest.reporting.compose import generate_daily_digest
from daily_digest.reporting.context import load_instructions
from daily_digest.reporting.daily import read_verified
from daily_digest.reporting.render import render_markdown
from daily_digest.reporting.weekly_assembler import assemble_weekly_input
from daily_digest.reporting.weekly_compose import generate_weekly_digest
from daily_digest.reporting.weekly_context import load_weekly_instructions
from daily_digest.reporting.weekly_render import render_weekly_markdown
from daily_digest.reporting.weekly_writer import WEEKLY_WRITER_STAGE, WeeklyDigestWriter
from daily_digest.reporting.writer import (
    DAILY_WRITER_STAGE,
    DailyDigestWriter,
    DraftValidationError,
    InvalidPacketError,
)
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
from daily_digest.verification.evidence import EvidenceGatherer
from daily_digest.verification.mutations import apply_plans
from daily_digest.verification.preflight import CreateCollisionError, find_create_collisions
from daily_digest.verification.shortlist import EntityKey
from daily_digest.verification.verifier import VERIFICATION_STAGE, CandidateVerifier

VERIFY_OFFSET: Final = timedelta(minutes=1)
"""A run's verdicts are stamped one minute after the run starts, one second
apart, in verification order - distinct, ordered and inside the run's day."""

_MINTED_ID: Final = re.compile(r"\b(cnd|evt|mst|run|dig|grp)_[0-9a-f]{8}-[0-9a-f-]{27}\b")


class CanonicalStateError(ValueError):
    """The harness was pointed at the canonical Story Ledger's directory."""


def sha256_of(path: Path) -> str | None:
    """The file's digest, or ``None`` when it does not exist."""
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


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


@dataclass
class Models:
    """The four model stages. Replay providers in CI; OpenAI in a live run."""

    extraction: ModelProvider
    verification: ModelProvider
    daily: ModelProvider
    weekly: ModelProvider

    @property
    def replay(self) -> bool:
        return isinstance(self.extraction, ReplayModelProvider)


def replay_models() -> Models:
    return Models(
        extraction=ReplayModelProvider(),
        verification=ReplayModelProvider(),
        daily=ReplayModelProvider(),
        weekly=ReplayModelProvider(),
    )


@dataclass
class GroupTrace:
    """One consolidation group and everything that happened to it."""

    development: str | None
    """The scenario development its representative reports, if any."""

    result_keys: tuple[str, ...]
    representative_key: str
    candidate_id: str
    shortlist_ids: tuple[str, ...]
    packet: EvidencePacket
    verified: VerifiedEvent | None = None
    error: VerificationError | None = None
    plan: LedgerMutationPlan | None = None
    applied: AppliedMutation | None = None
    milestone_id: str | None = None


@dataclass
class RunTrace:
    run: FrozenRun
    run_dir: Path
    extraction: ExtractionRunResult
    consolidation: ConsolidationResult
    groups: list[GroupTrace]
    unique_urls: int
    collisions: tuple[CreateCollision, ...]
    blocked: bool
    invariant_error: str | None
    ledger_before: str | None
    ledger_after: str | None
    stories_after: int
    milestones_after: int
    verification_usage: ProviderUsage
    evidence_queries: int

    def group(self, development: str) -> GroupTrace | None:
        return next((g for g in self.groups if g.development == development), None)


@dataclass
class DigestTrace:
    case_id: str
    window: ReportingWindow
    packet: DailyDigestInput | WeeklyDigestInput
    digest: DailyDigest | WeeklyDigest | None
    markdown: str | None
    writer_calls: int
    ledger_before: str | None
    ledger_after: str | None
    directory: Path | None
    error: str | None = None
    packet_without_daily: str | None = None
    """The weekly packet rebuilt with every Daily Digest artefact moved away:
    it must be identical, because weekly reporting never reads Daily output."""


@dataclass
class ScenarioTrace:
    scenario: Scenario
    workdir: Path
    ledger_path: Path
    runs: list[RunTrace] = field(default_factory=list)
    dailies: list[DigestTrace] = field(default_factory=list)
    weeklies: list[DigestTrace] = field(default_factory=list)
    story_ids: dict[str, list[str]] = field(default_factory=dict)
    """Story key -> every story id opened for it (one, when identity holds)."""

    candidate_ids: dict[str, str] = field(default_factory=dict)
    """Development key -> the representative candidate id verified for it."""

    seconds: float = 0.0

    def run(self, run_id: str) -> RunTrace:
        return next(r for r in self.runs if r.run.id == run_id)

    def daily(self, case_id: str) -> DigestTrace:
        return next(d for d in self.dailies if d.case_id == case_id)

    def weekly(self, case_id: str) -> DigestTrace:
        return next(w for w in self.weeklies if w.case_id == case_id)

    def group(self, development: str) -> GroupTrace | None:
        for run in self.runs:
            found = run.group(development)
            if found is not None:
                return found
        return None

    def story_key_of(self, event_id: str) -> str | None:
        return next((k for k, ids in self.story_ids.items() if event_id in ids), None)

    def development_of(self, candidate_id: str) -> str | None:
        return next((k for k, c in self.candidate_ids.items() if c == candidate_id), None)

    @property
    def stories(self) -> tuple[StoryEvent, ...]:
        return StoryLedger(self.ledger_path).list_stories()


def restamp(event: VerifiedEvent, at: datetime) -> VerifiedEvent:
    """The same verdict, verified at the scenario's moment instead of the
    wall clock's. Revalidated, never patched."""
    return VerifiedEvent.model_validate({**event.model_dump(), "verified_at": at})


class Harness:
    """Runs one scenario, in order, on one scratch workdir."""

    def __init__(
        self,
        scenario: Scenario,
        *,
        workdir: Path,
        registries: Registries,
        models: Models | None = None,
        canonical_state_dir: Path | None = None,
    ) -> None:
        state_dir = (workdir / "state").resolve()
        canonical = (canonical_state_dir or registries.app.paths.state_dir).resolve()
        if state_dir == canonical:
            raise CanonicalStateError(
                f"refusing to simulate on {state_dir}: it is the canonical state directory"
            )
        self.scenario = scenario
        self.registries = registries
        self.models = models or replay_models()
        self.workdir = workdir
        self.runs_dir = workdir / "runs"
        self.digests_dir = workdir / "digests"
        self.ledger = StoryLedger(
            default_ledger_path(workdir / "state"), event_types=registries.event_types
        )
        self.trace = ScenarioTrace(scenario=scenario, workdir=workdir, ledger_path=self.ledger.path)

    # ------------------------------------------------------------------

    def run_all(self, *, reports: bool = True) -> ScenarioTrace:
        """Every run in time order, each Daily Digest as soon as its window has
        closed, and every Weekly Digest at the end - on the final ledger, so a
        week is always assembled from a snapshot that already holds history
        recorded after it (the leakage it must ignore)."""
        started = time.monotonic()
        pending = sorted(self.scenario.dailies if reports else (), key=lambda c: c.end)
        for run in self.scenario.runs:
            while pending and pending[0].end <= run.at:
                self.daily(pending.pop(0))
            self.execute(run)
        for case in pending:
            self.daily(case)
        for weekly in self.scenario.weeklies if reports else ():
            self.weekly(weekly)
        self.trace.seconds = time.monotonic() - started
        return self.trace

    # ------------------------------------------------------------------

    def _development_for(self, candidate_url: str, run: FrozenRun) -> FrozenDevelopment | None:
        key = next((r.key for r in run.results if self._url(r.url) == candidate_url), None)
        return next((d for d in run.developments if key in d.results), None)

    @staticmethod
    def _url(url: str) -> str:
        return str(HttpUrl(url))

    def _result_key(self, run: FrozenRun, url: str) -> str:
        return next(r.key for r in run.results if self._url(r.url) == url)

    def _extraction_answer(self, run: FrozenRun, with_release: bool) -> Any:
        by_url = {self._url(r.url): r for r in run.results}

        def answer(request: ModelRequest, call_id: str) -> Mapping[str, Any]:
            result = by_url.get(result_url(request))
            if result is None:
                raise ProviderError(f"no frozen result for {result_url(request)}")
            if result.extraction is None:
                return not_a_candidate(with_release=with_release)
            return result.extraction.outcome(with_release=with_release)

        return answer

    def execute(self, run: FrozenRun) -> RunTrace:
        """One domain run: extraction to ledger, and its run artefacts."""
        reg = self.registries
        profile = reg.domains.get(run.domain)
        indicators = profile.indicators_for(reg.indicators)
        stages = reg.models.stages
        results = tuple(
            SearchResult(
                title=r.title,
                url=HttpUrl(r.url),
                publisher=r.publisher,
                snippet=r.snippet,
                publication_date=r.publication_date,
                retrieved_at=run.at,
                provider="frozen",
                query_id=r.query_id,
            )
            for r in run.results
        )
        unique_urls = len({r.canonical_url for r in results})

        if isinstance(self.models.extraction, ReplayModelProvider):
            self.models.extraction.answer = self._extraction_answer(run, indicators is not None)
        extraction = CandidateExtractor(
            self.models.extraction,
            profile=profile,
            event_types=reg.event_types,
            corridors=reg.corridors.for_domain(run.domain),
            sources=reg.sources,
            prompts_dir=reg.app.paths.prompts_dir,
            pricing=stages[EXTRACTION_STAGE],
            competitors=reg.competitors,
            zones=reg.zones,
            indicators=indicators,
        ).extract_all(results)

        entity_key = reg.entity_key
        consolidation = consolidate(
            extraction.candidates,
            provenance=extraction.provenance,
            entity_key=entity_key,
            corridor_keys=reg.corridors,
        )
        groups = consolidation.groups
        stories = self.ledger.list_stories()
        search = FrozenSearchProvider(retrieved_at=run.at + VERIFY_OFFSET / 2)
        developments: dict[str, FrozenDevelopment | None] = {}
        for group in groups:
            rep = group.representative
            dev = self._development_for(str(rep.sources[0].url), run)
            developments[rep.candidate_id] = dev
            if dev is not None:
                search.evidence[rep.candidate_id] = [
                    e.model_dump(mode="python") for e in dev.evidence
                ]
        gatherer = EvidenceGatherer(
            search,
            carriers=reg.carriers,
            sources=reg.sources,
            config=reg.app.verification,
            competitors=reg.competitors,
            corridors=reg.corridors,
            zones=reg.zones,
            aliases=reg.aliases,
            indicators=indicators,
        )
        packets = tuple(gatherer.gather(g.representative, stories=stories) for g in groups)

        if isinstance(self.models.verification, ReplayModelProvider):
            outcomes = {}
            for group in groups:
                dev = developments[group.representative.candidate_id]
                if dev is not None:
                    outcomes[group.representative.candidate_id] = dev.verdict.outcome(
                        self._resolve(dev.verdict.matches)
                    )
            self.models.verification.answer = lambda _request, call_id: outcomes[call_id]
        verification = CandidateVerifier(
            self.models.verification,
            event_types=reg.event_types,
            guidance=reg.materiality.for_domain(run.domain),
            domain_label=profile.label,
            prompts_dir=reg.app.paths.prompts_dir,
            pricing=stages[VERIFICATION_STAGE],
        ).verify_all(packets)
        verified = tuple(
            restamp(event, run.at + VERIFY_OFFSET + timedelta(seconds=index))
            for index, event in enumerate(verification.verified)
        )
        verification = verification.model_copy(update={"verified": verified})

        invariant_error = None
        try:
            check_group_plans(groups, verification.plans)
        except ConsolidationInvariantError as exc:
            invariant_error = str(exc)
        collisions = find_create_collisions(
            verification.plans, verified, entity_key=entity_key, corridor_keys=reg.corridors
        )
        before = sha256_of(self.ledger.path)
        blocked = False
        applied: tuple[AppliedMutation, ...] = ()
        if invariant_error is None:
            try:
                applied = apply_plans(
                    verification.plans,
                    verified,
                    self.ledger,
                    entity_key=entity_key,
                    corridor_keys=reg.corridors,
                )
            except CreateCollisionError:
                blocked = True
        after = sha256_of(self.ledger.path)

        run_dir = write_verification_artifacts(
            verification,
            runs_dir=self.runs_dir,
            packets=packets,
            run_id=run.id,
            collisions=collisions,
        )
        write_consolidation_artifacts(
            consolidation, runs_dir=self.runs_dir, run_id=run.id, verification=verification
        )

        trace = self._trace_run(
            run,
            extraction=extraction,
            consolidation=consolidation,
            packets=packets,
            developments=developments,
            verification_verified=verified,
            verification_errors=verification.errors,
            plans=verification.plans,
            applied=applied,
        )
        stories_after = self.ledger.list_stories()
        run_trace = RunTrace(
            run=run,
            run_dir=run_dir,
            extraction=extraction,
            consolidation=consolidation,
            groups=trace,
            unique_urls=unique_urls,
            collisions=collisions,
            blocked=blocked,
            invariant_error=invariant_error,
            ledger_before=before,
            ledger_after=after,
            stories_after=len(stories_after),
            milestones_after=sum(len(s.milestones) for s in stories_after),
            verification_usage=verification.usage,
            evidence_queries=len(search.queries),
        )
        self.trace.runs.append(run_trace)
        return run_trace

    def _resolve(self, story_key: str | None) -> str | None:
        """The minted id for a story key. A key with no story yet resolves to
        an id no shortlist can hold, so verification refuses it."""
        if story_key is None:
            return None
        ids = self.trace.story_ids.get(story_key)
        return ids[0] if ids else f"unresolved:{story_key}"

    def _trace_run(
        self,
        run: FrozenRun,
        *,
        extraction: ExtractionRunResult,
        consolidation: ConsolidationResult,
        packets: Sequence[EvidencePacket],
        developments: Mapping[str, FrozenDevelopment | None],
        verification_verified: Sequence[VerifiedEvent],
        verification_errors: Sequence[VerificationError],
        plans: Sequence[LedgerMutationPlan],
        applied: Sequence[AppliedMutation],
    ) -> list[GroupTrace]:
        verdicts = {e.candidate.candidate_id: e for e in verification_verified}
        errors = {e.candidate_id: e for e in verification_errors}
        plan_of = {p.candidate_id: p for p in plans}
        applied_of = {a.plan.candidate_id: a for a in applied}
        by_id = {c.candidate_id: c for c in extraction.candidates}
        traces = []
        for group, packet in zip(consolidation.groups, packets, strict=True):
            rep = group.representative
            dev = developments[rep.candidate_id]
            mutation = applied_of.get(rep.candidate_id)
            verdict = verdicts.get(rep.candidate_id)
            milestone_id = None
            if mutation is not None and mutation.event_id is not None and verdict is not None:
                milestone = produced_milestone(self.ledger.get(mutation.event_id), verdict)
                milestone_id = milestone.milestone_id if milestone is not None else None
                if (
                    mutation.plan.action is MutationAction.CREATE
                    and dev is not None
                    and dev.expect.story is not None
                ):
                    self.trace.story_ids.setdefault(dev.expect.story, []).append(mutation.event_id)
            if dev is not None:
                self.trace.candidate_ids[dev.key] = rep.candidate_id
            traces.append(
                GroupTrace(
                    development=dev.key if dev is not None else None,
                    result_keys=tuple(
                        self._result_key(run, str(by_id[m].sources[0].url))
                        for m in group.member_candidate_ids
                    ),
                    representative_key=self._result_key(
                        run, str(by_id[rep.candidate_id].sources[0].url)
                    ),
                    candidate_id=rep.candidate_id,
                    shortlist_ids=packet.shortlist_ids,
                    packet=packet,
                    verified=verdict,
                    error=errors.get(rep.candidate_id),
                    plan=plan_of.get(rep.candidate_id),
                    applied=mutation,
                    milestone_id=milestone_id,
                )
            )
        return traces

    # ------------------------------------------------------------------

    def _read(self, runs: Sequence[str]) -> tuple[VerifiedEvent, ...]:
        return read_verified([self.runs_dir / run_id for run_id in runs])

    def _omit_ids(self, keys: Sequence[str]) -> frozenset[str]:
        return frozenset(self.trace.candidate_ids[k] for k in keys if k in self.trace.candidate_ids)

    def daily(self, case: DailyCase) -> DigestTrace:
        reg = self.registries
        limits = reg.app.reporting.daily
        window = ReportingWindow.ending(case.end, timezone=self.scenario.timezone)
        before = sha256_of(self.ledger.path)
        packet = assemble_daily_input(
            self._read(case.runs),
            stories=StoryLedger(self.ledger.path).list_stories(),
            window=window,
            event_types=reg.event_types,
            domains=reg.domains,
            indicators=reg.indicators,
            limits=limits,
        )
        provider = self.models.daily
        if isinstance(provider, ReplayModelProvider):
            omit = self._omit_ids(case.omit)
            provider.answer = lambda _r, _c: daily_draft(packet, limits=limits, omit=omit)
        writer = DailyDigestWriter(
            provider,
            instructions=load_instructions(reg.app.paths.prompts_dir),
            limits=limits,
            pricing=reg.models.stages[DAILY_WRITER_STAGE],
        )
        calls = _call_count(provider)
        digest: DailyDigest | None = None
        markdown = directory = error = None
        try:
            digest = generate_daily_digest(
                packet,
                writer=writer,
                limits=limits,
                digest_id=new_digest_id(),
                generated_at=case.end,
            )
        except (DraftValidationError, InvalidPacketError, ProviderError, ValidationError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        else:
            markdown = render_markdown(digest)
            directory = write_digest_artifacts(
                digest, packet=packet, markdown=markdown, digests_dir=self.digests_dir
            )
        trace = DigestTrace(
            case_id=case.id,
            window=window,
            packet=packet,
            digest=digest,
            markdown=markdown,
            writer_calls=_writer_calls(provider, calls, digest.writer_usage if digest else None),
            ledger_before=before,
            ledger_after=sha256_of(self.ledger.path),
            directory=directory,
            error=error,
        )
        self.trace.dailies.append(trace)
        return trace

    def weekly_packet(self, case: WeeklyCase) -> WeeklyDigestInput:
        reg = self.registries
        return assemble_weekly_input(
            self._read(case.runs),
            stories=StoryLedger(self.ledger.path).list_stories(),
            window=ReportingWindow(start=case.start, end=case.end, timezone=self.scenario.timezone),
            event_types=reg.event_types,
            domains=reg.domains,
            indicators=reg.indicators,
            limits=reg.app.reporting.weekly,
        )

    def _without_daily(self, case: WeeklyCase) -> str:
        """The weekly packet assembled while no Daily Digest artefact exists."""
        hidden = self.workdir / "digests.hidden"
        moved = self.digests_dir.exists()
        if moved:
            self.digests_dir.rename(hidden)
        try:
            return self.weekly_packet(case).model_dump_json()
        finally:
            if moved:
                hidden.rename(self.digests_dir)

    def weekly(self, case: WeeklyCase) -> DigestTrace:
        reg = self.registries
        limits = reg.app.reporting.weekly
        before = sha256_of(self.ledger.path)
        packet = self.weekly_packet(case)
        provider = self.models.weekly
        if isinstance(provider, ReplayModelProvider):
            provider.answer = lambda _r, _c: weekly_draft(packet, limits=limits)
        writer = WeeklyDigestWriter(
            provider,
            instructions=load_weekly_instructions(reg.app.paths.prompts_dir),
            limits=limits,
            pricing=reg.models.stages[WEEKLY_WRITER_STAGE],
        )
        calls = _call_count(provider)
        digest: WeeklyDigest | None = None
        markdown = directory = error = None
        try:
            digest = generate_weekly_digest(
                packet,
                writer=writer,
                limits=limits,
                digest_id=new_digest_id(),
                generated_at=case.end,
            )
        except (DraftValidationError, InvalidPacketError, ProviderError, ValidationError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        else:
            markdown = render_weekly_markdown(digest)
            directory = write_weekly_artifacts(
                digest, packet=packet, markdown=markdown, digests_dir=self.digests_dir
            )
        trace = DigestTrace(
            packet_without_daily=self._without_daily(case),
            case_id=case.id,
            window=packet.window,
            packet=packet,
            digest=digest,
            markdown=markdown,
            writer_calls=_writer_calls(provider, calls, digest.writer_usage if digest else None),
            ledger_before=before,
            ledger_after=sha256_of(self.ledger.path),
            directory=directory,
            error=error,
        )
        self.trace.weeklies.append(trace)
        return trace


def _call_count(provider: ModelProvider) -> int:
    """Calls made so far, for a provider that counts them."""
    return len(provider.calls) if isinstance(provider, ReplayModelProvider) else 0


def _writer_calls(provider: ModelProvider, before: int, usage: ProviderUsage | None) -> int:
    """Writer calls one digest made: counted at the replay provider, or read
    from the digest's recorded usage for a live one."""
    if isinstance(provider, ReplayModelProvider):
        return len(provider.calls) - before
    return usage.model_calls if usage is not None else 0


def normalise_ids(text: str) -> str:
    """``text`` with every minted id replaced, in order of first appearance,
    by a stable placeholder - so two runs that minted different UUIDs can be
    compared byte for byte."""
    seen: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        return seen.setdefault(match.group(0), f"{match.group(1)}_#{len(seen) + 1}")

    return _MINTED_ID.sub(replace, text)
