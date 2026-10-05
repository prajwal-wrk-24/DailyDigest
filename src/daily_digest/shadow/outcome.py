"""What a finished attempt hands to a runtime store that needs more than a record.

A run record says what a run was; it does not say what the run *produced*. The file
stores read that from files the pipeline already wrote beside the record. A database
store must not: PostgreSQL is the authority for a later run's decisions, so everything
its one completion transaction writes has to arrive as validated objects (ADR-0031).

:class:`RunOutcome` carries exactly the facts the record cannot:

* **each domain run** of the attempt, with its counts, usage and collision pairs;
* **each verdict** of a COMPLETED attempt, with the plan derived from it and, explicitly,
  the story and milestone applying that plan created or extended - never inferred from
  timestamps afterwards;
* **the validated digest** of a COMPLETED attempt;
* **the artefact index** of the files the attempt wrote, as metadata only.

The story changes are not here: the store diffs the stories it loaded against the stories
the run promoted. Everything pure lives here and is built by the orchestrator only for a
store that asks for it (``RuntimeStore.wants_outcome``), so the file stores are untouched.
"""

import hashlib
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Final, Literal

from pydantic import Field, model_validator

from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.digest import DailyDigest
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.identifiers import MilestoneId, ResearchRunId, StoryEventId
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.verification import AppliedMutation, LedgerMutationPlan, MutationAction
from daily_digest.models.weekly import WeeklyDigest
from daily_digest.reporting.artifacts import (
    DIGEST_FILENAME,
    INPUT_FILENAME,
    MARKDOWN_FILENAME,
    WEEKLY_DIGEST_FILENAME,
    WEEKLY_INPUT_FILENAME,
    WEEKLY_MARKDOWN_FILENAME,
)
from daily_digest.shadow.pipeline import DomainRun
from daily_digest.shadow.records import Attempt, CollisionPair, DomainRunRef

RetentionClass = Literal["permanent", "standard", "diagnostic", "debug"]

DIGEST_FILE_KINDS: Final = {
    INPUT_FILENAME: "digest_input",
    DIGEST_FILENAME: "digest_json",
    MARKDOWN_FILENAME: "digest_markdown",
    WEEKLY_INPUT_FILENAME: "digest_input",
    WEEKLY_DIGEST_FILENAME: "digest_json",
    WEEKLY_MARKDOWN_FILENAME: "digest_markdown",
}
"""The kind each digest file is indexed under, whichever digest it belongs to."""


class CollisionRecord(CollisionPair):
    """A collision pair a domain run reported, and whether it refused the batch."""

    kind: Literal["blocking", "flagged"]


class VerdictOutcome(DomainModel):
    """One verdict, the plan derived from it, and what applying the plan did."""

    event: VerifiedEvent
    plan: LedgerMutationPlan
    applied_event_id: StoryEventId | None = None
    applied_milestone_id: MilestoneId | None = None
    """Both or neither: the story this verdict created or extended, and the milestone it
    added to it. Neither when the plan changed nothing."""

    event_date_filled: date | None = None
    """The occurrence date an UPDATE supplied that its story lacked."""

    @model_validator(mode="after")
    def _coherent(self) -> "VerdictOutcome":
        plan = self.plan
        if plan.candidate_id != self.event.candidate.candidate_id:
            raise ValueError("the plan belongs to another candidate than the verdict")
        if (self.applied_event_id is None) != (self.applied_milestone_id is None):
            raise ValueError("a story and its milestone are applied together or not at all")
        applied = self.applied_event_id is not None
        if applied != (plan.action is not MutationAction.NONE):
            raise ValueError(
                f"a {plan.action} plan "
                + ("applies nothing" if plan.action is MutationAction.NONE else "applies a story")
            )
        if plan.action is MutationAction.UPDATE and self.applied_event_id != plan.target_event_id:
            raise ValueError("an UPDATE is applied to the story its plan targets")
        if self.event_date_filled is not None and plan.action is not MutationAction.UPDATE:
            raise ValueError("only an UPDATE fills an occurrence date")
        return self


class DomainRunOutcome(DomainModel):
    """One monitoring domain's run inside an attempt."""

    research_run_id: ResearchRunId
    domain: MonitoringDomain
    position: int = Field(ge=0)
    """Its place in the attempt's domain order: the order the domains ran."""

    preflight: Literal["clear", "flagged", "blocked"]
    started_at: UtcDatetime
    finished_at: UtcDatetime
    queries: int = Field(ge=0)
    search_results: int = Field(ge=0)
    unique_pages: int = Field(ge=0)
    candidates: int = Field(ge=0)
    groups: int = Field(ge=0)
    created: int = Field(ge=0)
    updated: int = Field(ge=0)
    errors: dict[str, int]
    usage: dict[str, ProviderUsage]
    collisions: tuple[CollisionRecord, ...] = ()
    artifact_dir: str = Field(min_length=1)
    """Relative to the store's root: ``runs/<research_run_id>``."""

    verdicts: tuple[VerdictOutcome, ...] = ()
    """Only for a COMPLETED attempt, in verification order. A refused or failed attempt's
    verdicts are diagnostics (files), never canonical state."""


class DigestOutcome(DomainModel):
    """The validated digest of a COMPLETED run, and the checksum of its Markdown."""

    digest: DailyDigest | WeeklyDigest
    markdown_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ArtifactRef(DomainModel):
    """One file the attempt wrote, indexed. Never read back to make a decision."""

    kind: str = Field(min_length=1)
    relative_path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)
    retention_class: RetentionClass
    research_run_id: ResearchRunId | None = None
    digest_id: str | None = None


class RunOutcome(DomainModel):
    """The facts of one attempt that its run record does not carry."""

    run_id: str = Field(min_length=1)
    attempt_number: int = Field(ge=1)
    domain_runs: tuple[DomainRunOutcome, ...] = ()
    digest: DigestOutcome | None = None
    artifacts: tuple[ArtifactRef, ...] = ()

    @model_validator(mode="after")
    def _coherent(self) -> "RunOutcome":
        runs = self.domain_runs
        if [r.position for r in runs] != list(range(len(runs))):
            raise ValueError("domain runs are listed in their domain order, from position 0")
        ids = [r.research_run_id for r in runs]
        if len(set(ids)) != len(ids):
            raise ValueError("a domain run is listed once")
        candidates = [v.event.candidate.candidate_id for r in runs for v in r.verdicts]
        if len(set(candidates)) != len(candidates):
            raise ValueError("a verdict is listed once")
        paths = [a.relative_path for a in self.artifacts]
        if len(set(paths)) != len(paths):
            raise ValueError("an artefact is indexed once")
        for artifact in self.artifacts:
            if artifact.research_run_id is not None and artifact.research_run_id not in ids:
                raise ValueError(f"{artifact.relative_path} names a domain run not in the outcome")
            if artifact.digest_id is not None and (
                self.digest is None or artifact.digest_id != self.digest.digest.digest_id
            ):
                raise ValueError(f"{artifact.relative_path} names a digest not in the outcome")
        return self


# ---------------------------------------------------------------------------
# Building an outcome from what the orchestrator holds
# ---------------------------------------------------------------------------


def collision_records(run: DomainRun) -> tuple[CollisionRecord, ...]:
    """Every pair this domain run reported: those that refused its batch, then those it let
    through as separate stories."""
    pairs: list[CollisionRecord] = []
    for kind, found, fingerprints in (
        ("blocking", run.collisions, run.fingerprints),
        ("flagged", run.possible_duplicates, run.possible_fingerprints),
    ):
        for collision, fingerprint in zip(found, fingerprints, strict=True):
            pairs.append(
                CollisionRecord.model_validate(
                    {
                        "kind": kind,
                        "fingerprint": fingerprint,
                        "headlines": collision.headlines,
                        "reasons": collision.reasons,
                        "sources": run.sources[fingerprint],
                    }
                )
            )
    return tuple(pairs)


def verdict_outcomes(run: DomainRun) -> tuple[VerdictOutcome, ...]:
    """The domain run's verdicts in verification order, each with its plan and what applying
    it did.

    Raises:
        ValueError: a verdict has no plan, or a plan was never applied (the batch was
            refused, so there is nothing canonical to record).
    """
    plans = {plan.candidate_id: plan for plan in run.mutation_plans}
    applied: dict[str, AppliedMutation] = {a.plan.candidate_id: a for a in run.applied}
    outcomes: list[VerdictOutcome] = []
    for event in run.verified:
        candidate_id = event.candidate.candidate_id
        if candidate_id not in plans or candidate_id not in applied:
            raise ValueError(f"verdict {candidate_id} has no applied plan")
        result = applied[candidate_id]
        outcomes.append(
            VerdictOutcome(
                event=event,
                plan=plans[candidate_id],
                applied_event_id=result.event_id,
                applied_milestone_id=result.milestone_id,
                event_date_filled=result.event_date_filled,
            )
        )
    return tuple(outcomes)


def domain_run_outcomes(
    runs: Sequence[DomainRun], refs: Sequence[DomainRunRef], *, canonical: bool
) -> tuple[DomainRunOutcome, ...]:
    """The attempt's domain runs, in the order they ran.

    ``refs`` are the record's own references to the same runs (same order), so the
    preflight state and directory in the database are the record's, not a second opinion.
    Verdicts are included only when ``canonical``: a COMPLETED attempt.
    """
    if len(runs) != len(refs):
        raise ValueError("every domain run needs the record's reference to it")
    return tuple(
        DomainRunOutcome(
            research_run_id=run.run_id,
            domain=run.domain,
            position=position,
            preflight=ref.preflight,
            started_at=run.started_at,
            finished_at=run.finished_at,
            queries=run.queries,
            search_results=run.search_results,
            unique_pages=run.unique_pages,
            candidates=run.candidates,
            groups=run.groups,
            created=run.created,
            updated=run.updated,
            errors={
                "collection": run.collection_errors,
                "extraction": run.extraction_errors,
                "verification": run.verification_errors,
            },
            usage=dict(run.usage),
            collisions=collision_records(run),
            artifact_dir=ref.run_dir,
            verdicts=verdict_outcomes(run) if canonical else (),
        )
        for position, (run, ref) in enumerate(zip(runs, refs, strict=True))
    )


def artifact_refs(
    root: Path,
    directory: Path | None,
    *,
    retention: RetentionClass,
    research_run_id: str | None = None,
    digest_id: str | None = None,
) -> tuple[ArtifactRef, ...]:
    """The files under ``directory`` as index entries (path relative to ``root``,
    checksum, size). A missing directory has none: files are never required to exist."""
    if directory is None or not directory.is_dir():
        return ()
    refs: list[ArtifactRef] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.name.endswith(".tmp"):
            continue
        data = path.read_bytes()
        refs.append(
            ArtifactRef(
                kind=DIGEST_FILE_KINDS.get(path.name, path.stem),
                relative_path=path.resolve().relative_to(root.resolve()).as_posix(),
                sha256=hashlib.sha256(data).hexdigest(),
                bytes=len(data),
                retention_class=retention,
                research_run_id=research_run_id,
                digest_id=digest_id,
            )
        )
    return tuple(refs)


def _digest_outcome(
    digest: DailyDigest | WeeklyDigest | None, markdown: str | None
) -> DigestOutcome | None:
    if digest is None:
        return None
    if markdown is None:
        raise ValueError("a digest is stored with the checksum of its Markdown")
    return DigestOutcome(
        digest=digest, markdown_sha256=hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    )


def daily_outcome(
    *,
    root: Path,
    run_id: str,
    attempt: Attempt,
    runs: Sequence[DomainRun],
    refs: Sequence[DomainRunRef],
    digest: DailyDigest | None,
    markdown: str | None,
    digest_dir: Path | None,
) -> RunOutcome:
    """The outcome of one Daily attempt. COMPLETED exactly when it has a ``digest``."""
    completed = digest is not None
    artifacts = [
        artifact
        for run in runs
        for artifact in artifact_refs(
            root, run.run_dir, retention="diagnostic", research_run_id=run.run_id
        )
    ]
    if digest is not None:
        artifacts += artifact_refs(
            root, digest_dir, retention="permanent", digest_id=digest.digest_id
        )
    return RunOutcome(
        run_id=run_id,
        attempt_number=attempt.number,
        domain_runs=domain_run_outcomes(runs, refs, canonical=completed),
        digest=_digest_outcome(digest, markdown),
        artifacts=tuple(artifacts),
    )


def weekly_outcome(
    *,
    root: Path,
    run_id: str,
    attempt: Attempt,
    digest: WeeklyDigest | None,
    markdown: str | None,
    digest_dir: Path | None,
) -> RunOutcome:
    """The outcome of one Weekly attempt: it has no domain runs and no verdicts."""
    artifacts: tuple[ArtifactRef, ...] = ()
    if digest is not None:
        artifacts = artifact_refs(
            root, digest_dir, retention="permanent", digest_id=digest.digest_id
        )
    return RunOutcome(
        run_id=run_id,
        attempt_number=attempt.number,
        digest=_digest_outcome(digest, markdown),
        artifacts=artifacts,
    )
