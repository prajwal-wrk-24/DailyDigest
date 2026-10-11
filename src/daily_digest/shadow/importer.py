"""Reading a Git/file shadow state into the rows PostgreSQL would hold (ADR-0031 section 16).

The importer preserves **logical semantics**, not file layout. Its source is a prepared state
directory (a checkout of the ``shadow-state`` branch, or any directory with the same layout),
never a remote and never the branch it happens to be on. This module is pure: it reads files and
returns a validated :class:`SourceBundle` and the rows to write (:func:`build_rows`). It opens no
connection (``import_postgres`` is the SQL around it) and writes nothing.

**Nothing is inferred that the files do not prove, and anything doubtful refuses the import**
(:class:`SourceStateError`), naming what is wrong. The reconstruction rests on four things:

* *Stories* are read with the strict ledger loader. Ids, ``seq`` order and every timestamp are
  preserved; nothing is re-minted.
* *Run records, attempts and decisions* are read with the strict record loaders, which re-check
  every window against its run id.
* *A COMPLETED run's verdicts* are its latest attempt's ``verification_results.jsonl`` with the
  plan in ``ledger_mutations.jsonl``. The story and milestone each applied plan produced are
  found with the mapping the reporting layer has always relied on (``story_for`` and
  ``produced_milestone``: an exact match on ``verified_at`` and the decision), and the import
  refuses unless that mapping is exact: every CREATE or UPDATE finds exactly one milestone, no two
  verdicts share one, and **every milestone of every story is accounted for by exactly one
  verdict**.
* *Domain-run facts* come from each run directory's own files, and the totals are cross-checked
  against the run record's summary (the numbers the live run reported), so a mis-reading
  cannot pass.

What the Git runtime never stored is left NULL or omitted, and listed in :data:`GAPS`: it is not
guessed.
"""

import hashlib
import json
import subprocess
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from daily_digest.db.stories import milestone_params, source_params, story_params
from daily_digest.ledger.errors import LedgerCorruptionError
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.digest import DailyDigest
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import DuplicateAdjudication, LedgerMutationPlan
from daily_digest.models.verification import MutationAction as Action
from daily_digest.models.weekly import WeeklyDigest
from daily_digest.reporting.artifacts import (
    DIGEST_FILENAME,
    MARKDOWN_FILENAME,
    WEEKLY_DIGEST_FILENAME,
    WEEKLY_MARKDOWN_FILENAME,
)
from daily_digest.reporting.assembler import DigestInputError, produced_milestone, story_for
from daily_digest.shadow.equivalence import StateView
from daily_digest.shadow.gitstate import MARKER_FILENAME
from daily_digest.shadow.outcome import (
    ArtifactRef,
    CollisionRecord,
    DigestOutcome,
    DomainRunOutcome,
    RunOutcome,
    VerdictOutcome,
    artifact_refs,
)
from daily_digest.shadow.records import (
    DECISIONS_DIRNAME,
    RECORDS_DIRNAME,
    Attempt,
    CollisionDecision,
    DomainRunRef,
    RunKind,
    RunRecord,
    RunStatus,
    load_decisions,
    load_records,
)
from daily_digest.shadow.rows import (
    artifact_params,
    attempt_params,
    decision_params,
    digest_params,
    domain_run_params,
    run_params,
    verdict_params,
)
from daily_digest.shadow.runtime import SHADOW_LEDGER_DIRNAME
from daily_digest.verification.adjudication import CACHE_DIRNAME as ADJUDICATION_DIRNAME
from daily_digest.verification.artifacts import (
    MUTATIONS_FILENAME,
    RESULTS_FILENAME,
    read_verdicts,
)

SOURCE_KIND_GIT: Final = "git-shadow-state"
SOURCE_KIND_DIRECTORY: Final = "directory"
IMPORT_STATUS: Final = "completed"

STATE_AREAS: Final = (
    "state",
    RECORDS_DIRNAME,
    DECISIONS_DIRNAME,
    ADJUDICATION_DIRNAME,
    "runs",
    "digests",
)
"""The subtrees of a state directory that are *logical state*, and so what the fingerprint
covers. The layout files (README, ``.gitignore``, the marker, whose ``created_at`` is not
state) and ``.git`` are not."""

GAPS: Final = (
    "runs.ledger_version_before/after are NULL: the Git runtime's tokens are checksums, kept in "
    "imports.checksums.run_tokens",
    "run_attempts.base_version is NULL (a Git commit); host and pid are NULL (never recorded)",
    "domain_runs.finished_at is derived: started_at plus the run summary's seconds (0.1 s), "
    "else the first instant the files prove the domain had finished",
    "domain_runs.usage omits duplicate_adjudication (the files hold its totals, not a "
    "ProviderUsage)",
    "domain_runs.collisions are imported for each run's latest attempt only (the Git record "
    "keeps one summary, the latest attempt's; an earlier attempt's pairs survive, where the "
    "files do, in its mutation_preflight.json, which is indexed as an artefact)",
    "verified_developments.event_date_filled is NULL (never recorded)",
    "duplicate_adjudications.decided_at is the import time and first_run_id is NULL "
    "(the cache files record neither)",
    "artifact created_at is the import time; only the files present are indexed, and only the "
    "latest attempt's review packet exists",
)
"""What the Git runtime never stored, so the import leaves NULL, omits or derives, and says so."""


class SourceStateError(Exception):
    """The source state cannot be imported faithfully; nothing was written. The message says
    what is wrong and, where it helps, where."""


# ---------------------------------------------------------------------------
# The result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AttemptOutcome:
    """One attempt of one run, with the facts its record cannot carry."""

    run_id: str
    attempt: Attempt
    outcome: RunOutcome


@dataclass(frozen=True)
class Versions:
    """The runtime version row an import leaves: one version per imported outcome."""

    version: int
    ledger_version: int
    last_run_id: str | None


@dataclass(frozen=True)
class SourceBundle:
    """Everything read from the source and validated, ready to become rows."""

    root: Path
    stories: tuple[StoryEvent, ...]
    records: dict[str, RunRecord]
    decisions: dict[str, CollisionDecision]
    adjudications: tuple[DuplicateAdjudication, ...]
    attempts: tuple[AttemptOutcome, ...]
    reviews: tuple[tuple[str, int, ArtifactRef], ...]
    provenance: dict[str, tuple[str, str]]
    """Each story's ``(created_run_id, last_run_id)``, from the verdicts that built it."""

    versions: Versions
    fingerprint: str
    files: int
    ledger_sha256: str
    run_tokens: dict[str, dict[str, Any]]


@dataclass(frozen=True)
class ImportRows:
    """Every row to insert, by table, in an order that satisfies the foreign keys."""

    runs: tuple[dict[str, Any], ...] = ()
    run_attempts: tuple[dict[str, Any], ...] = ()
    domain_runs: tuple[dict[str, Any], ...] = ()
    stories: tuple[dict[str, Any], ...] = ()
    story_milestones: tuple[dict[str, Any], ...] = ()
    story_sources: tuple[dict[str, Any], ...] = ()
    digests: tuple[dict[str, Any], ...] = ()
    verified_developments: tuple[dict[str, Any], ...] = ()
    artifacts: tuple[dict[str, Any], ...] = ()
    collision_decisions: tuple[dict[str, Any], ...] = ()
    duplicate_adjudications: tuple[dict[str, Any], ...] = ()

    def counts(self) -> dict[str, int]:
        return {name: len(getattr(self, name)) for name in self.__dataclass_fields__}


# ---------------------------------------------------------------------------
# Reading the source
# ---------------------------------------------------------------------------


def read_source(root: Path) -> SourceBundle:
    """Read, validate and cross-check the state directory ``root``.

    Raises:
        SourceStateError: it is not a shadow state directory, a file is invalid, or the state
            contradicts itself (see the module docstring); nothing is partially accepted.
    """
    root = root.resolve()
    if not (root / MARKER_FILENAME).is_file():
        raise SourceStateError(f"{root} is not shadow state (no {MARKER_FILENAME} marker)")
    ledger_path = root / SHADOW_LEDGER_DIRNAME / "story_ledger.jsonl"
    if not ledger_path.is_file():
        raise SourceStateError(f"{ledger_path} does not exist")
    try:
        stories = StoryLedger(ledger_path).list_stories()
        records = load_records(root)
        decisions = load_decisions(root)
    except (LedgerCorruptionError, ValidationError, ValueError, OSError) as exc:
        raise SourceStateError(
            f"the source state is unreadable: {type(exc).__name__}: {exc}"
        ) from exc

    _check_release_identities(stories)
    adjudications = _read_adjudications(root)
    provenance = _Provenance(stories)
    attempts, reviews = _read_attempts(root, records, provenance)
    check_totals(attempts, records)
    _check_ledger_chain(records, ledger_path)
    _check_references(records, decisions)
    fingerprint, files = source_fingerprint(root)
    return SourceBundle(
        root=root,
        stories=stories,
        records=records,
        decisions=decisions,
        adjudications=adjudications,
        attempts=attempts,
        reviews=reviews,
        provenance=provenance.finish(),
        versions=_versions(records, decisions, attempts),
        fingerprint=fingerprint,
        files=files,
        ledger_sha256=hashlib.sha256(ledger_path.read_bytes()).hexdigest(),
        run_tokens=_run_tokens(records),
    )


def _check_release_identities(stories: Sequence[StoryEvent]) -> None:
    """One release identity is one story (ADR-0024). Git never enforced it on load; PostgreSQL
    does, so a source that breaks it is refused here, naming both stories, rather than by the
    database's unique index."""
    seen: dict[tuple[str, str], str] = {}
    for story in stories:
        identity = story.release_identity
        if identity is None:
            continue
        key = (identity.indicator_id, identity.reference_period)
        if key in seen:
            raise SourceStateError(
                f"stories {seen[key]} and {story.event_id} are both the release {identity.key}: "
                "one release identity is one story, so this source cannot be imported"
            )
        seen[key] = story.event_id


def _read_adjudications(root: Path) -> tuple[DuplicateAdjudication, ...]:
    found: list[DuplicateAdjudication] = []
    for path in sorted((root / ADJUDICATION_DIRNAME).glob("dfp_*.json")):
        try:
            record = DuplicateAdjudication.model_validate_json(path.read_text(encoding="utf-8"))
        except (ValidationError, ValueError) as exc:
            raise SourceStateError(f"{path.name} is not a valid adjudication: {exc}") from exc
        if record.fingerprint != path.stem:
            raise SourceStateError(f"{path.name} holds fingerprint {record.fingerprint}")
        found.append(record)
    if failed := [a.fingerprint for a in found if a.error is not None]:
        raise SourceStateError(f"{failed[0]} caches an error, which the cache never keeps")
    return tuple(found)


def _window_order(record: RunRecord) -> tuple[datetime, str]:
    end = record.window.end if record.window else datetime.min.replace(tzinfo=UTC)
    return end, record.run_id


def _read_attempts(
    root: Path, records: Mapping[str, RunRecord], provenance: "_Provenance"
) -> tuple[tuple[AttemptOutcome, ...], tuple[tuple[str, int, ArtifactRef], ...]]:
    outcomes: list[AttemptOutcome] = []
    reviews: list[tuple[str, int, ArtifactRef]] = []
    for record in sorted(records.values(), key=_window_order):  # window order: provenance's "last"
        _check_record(record)
        for attempt in record.attempts:
            latest = attempt.number == record.attempts[-1].number
            outcome = _outcome(root, record, attempt, latest, provenance)
            outcomes.append(AttemptOutcome(record.run_id, attempt, outcome))
        review = root / RECORDS_DIRNAME / record.run_id / "review.md"
        if review.is_file() and record.attempts:
            data = review.read_bytes()
            reviews.append(
                (
                    record.run_id,
                    record.attempts[-1].number,
                    ArtifactRef(
                        kind="review",
                        relative_path=review.relative_to(root).as_posix(),
                        sha256=hashlib.sha256(data).hexdigest(),
                        bytes=len(data),
                        retention_class="standard",
                    ),
                )
            )
    return tuple(outcomes), tuple(reviews)


def _check_record(record: RunRecord) -> None:
    if record.attempts:
        latest = record.attempts[-1]
        if record.domain_runs != latest.domain_runs:
            raise SourceStateError(f"{record.run_id}: its domain runs are not its latest attempt's")
        numbers = [a.number for a in record.attempts]
        if numbers != list(range(1, len(numbers) + 1)):
            raise SourceStateError(f"{record.run_id}: attempts are numbered {numbers}")
    completed = record.status is RunStatus.COMPLETED
    if completed != (record.digest_dir is not None):
        raise SourceStateError(f"{record.run_id}: a digest belongs to a COMPLETED run, only")
    if record.status is RunStatus.BLOCKED and not record.collision_pairs():
        raise SourceStateError(f"{record.run_id}: BLOCKED without the pairs a person decides on")


def _outcome(
    root: Path, record: RunRecord, attempt: Attempt, latest: bool, provenance: "_Provenance"
) -> RunOutcome:
    canonical = latest and record.status is RunStatus.COMPLETED
    starts = [_started_at(root, record, attempt, ref) for ref in attempt.domain_runs]
    domains: list[DomainRunOutcome] = []
    artifacts: list[ArtifactRef] = []
    for position, ref in enumerate(attempt.domain_runs):
        bound = starts[position + 1] if position + 1 < len(starts) else attempt.finished_at
        domain = _domain_outcome(
            root,
            record,
            ref,
            position,
            started=starts[position],
            bound=min(bound, attempt.finished_at),
            latest=latest,
            provenance=provenance if canonical else None,
        )
        domains.append(domain)
        artifacts += artifact_refs(
            root,
            root / domain.artifact_dir,
            retention="diagnostic",
            research_run_id=domain.research_run_id,
        )
    digest: DigestOutcome | None = None
    if canonical:
        digest, kept = _read_digest(root, record)
        artifacts += kept
    return RunOutcome(
        run_id=record.run_id,
        attempt_number=attempt.number,
        domain_runs=tuple(domains),
        digest=digest,
        artifacts=tuple(artifacts),
    )


def _read_digest(root: Path, record: RunRecord) -> tuple[DigestOutcome, list[ArtifactRef]]:
    assert record.digest_dir is not None
    directory = root / record.digest_dir
    daily = record.kind is RunKind.DAILY
    json_name = DIGEST_FILENAME if daily else WEEKLY_DIGEST_FILENAME
    markdown_name = MARKDOWN_FILENAME if daily else WEEKLY_MARKDOWN_FILENAME
    try:
        text = (directory / json_name).read_text(encoding="utf-8")
        markdown = (directory / markdown_name).read_bytes()
        digest: DailyDigest | WeeklyDigest = (
            DailyDigest.model_validate_json(text)
            if daily
            else WeeklyDigest.model_validate_json(text)
        )
    except (OSError, ValidationError, ValueError) as exc:
        raise SourceStateError(f"{record.run_id}: its digest is unreadable: {exc}") from exc
    if directory.name != digest.digest_id:
        raise SourceStateError(f"{record.run_id}: {directory.name} holds digest {digest.digest_id}")
    kept = artifact_refs(root, directory, retention="permanent", digest_id=digest.digest_id)
    outcome = DigestOutcome(digest=digest, markdown_sha256=hashlib.sha256(markdown).hexdigest())
    return outcome, list(kept)


def _lines(path: Path) -> int:
    """Non-empty lines of a JSONL file, 0 if the file is absent."""
    if not path.is_file():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SourceStateError(f"{path} is unreadable: {exc}") from exc


def _usage(path: Path, key: str | None = None) -> ProviderUsage:
    body = _json(path)
    try:
        return ProviderUsage.model_validate(body[key] if key else body)
    except (ValidationError, KeyError) as exc:
        raise SourceStateError(f"{path} is not a ProviderUsage: {exc}") from exc


def _started_at(root: Path, record: RunRecord, attempt: Attempt, ref: DomainRunRef) -> datetime:
    path = root / ref.run_dir / "run.json"
    if not path.is_file():
        raise SourceStateError(
            f"{record.run_id} attempt {attempt.number}: {ref.run_dir} is missing, so that domain "
            "run cannot be imported faithfully"
        )
    try:
        text = str(_json(path)["research_run"]["started_at"])
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (KeyError, ValueError) as exc:
        raise SourceStateError(f"{path} has no readable research_run.started_at") from exc


def _domain_outcome(
    root: Path,
    record: RunRecord,
    ref: DomainRunRef,
    position: int,
    *,
    started: datetime,
    bound: datetime,
    latest: bool,
    provenance: "_Provenance | None",
) -> DomainRunOutcome:
    directory = root / ref.run_dir
    run = _json(directory / "run.json")
    research_run_id = str(run["research_run"]["run_id"])
    if directory.name != research_run_id:
        raise SourceStateError(f"{ref.run_dir} holds run {research_run_id}")
    plans = _plans(directory)
    consolidation = _json(directory / "consolidation_summary.json")
    blocked = ref.preflight == "blocked"
    verdicts: tuple[VerdictOutcome, ...] = ()
    if provenance is not None:
        verdicts = tuple(
            provenance.resolve(event, plan, record.run_id)
            for event, plan in _paired(_verdicts(directory), plans)
        )
    return DomainRunOutcome(
        research_run_id=research_run_id,
        domain=ref.domain,
        position=position,
        preflight=ref.preflight,
        started_at=started,
        finished_at=_finished(record, ref, started, bound, latest=latest),
        queries=int(run["query_count"]),
        search_results=int(run["result_count"]),
        unique_pages=_lines(directory / "candidates.jsonl")
        + _lines(directory / "extraction_errors.jsonl"),
        candidates=int(consolidation["candidates"]),
        groups=int(consolidation["groups"]),
        created=0 if blocked else sum(1 for p in plans if p.action is Action.CREATE),
        updated=0 if blocked else sum(1 for p in plans if p.action is Action.UPDATE),
        errors={
            "collection": len(_json(directory / "errors.json")),
            "extraction": _lines(directory / "extraction_errors.jsonl"),
            "verification": _lines(directory / "verification_errors.jsonl"),
        },
        usage={
            "search": _usage(directory / "run.json", "usage"),
            "extraction": _usage(directory / "extraction_usage.json"),
            "verification": _usage(directory / "verification_usage.json"),
        },
        collisions=_collisions(record, ref.domain.value) if latest else (),
        artifact_dir=ref.run_dir,
        verdicts=verdicts,
    )


def _finished(
    record: RunRecord, ref: DomainRunRef, started: datetime, bound: datetime, *, latest: bool
) -> datetime:
    """When a domain run finished. The record's summary holds each domain's duration to 0.1 s
    (latest attempt only). Without it, the earliest instant the files prove: when the next domain
    started, or when the attempt finished (``bound``)."""
    if latest:
        for entry in record.summary.get("per_domain", []):
            if isinstance(entry, dict) and entry.get("run_dir") == Path(ref.run_dir).name:
                return started + timedelta(seconds=float(entry["seconds"]))
    return max(started, bound)  # never before it started, whatever the recording clocks say


def _plans(directory: Path) -> tuple[LedgerMutationPlan, ...]:
    path = directory / MUTATIONS_FILENAME
    try:
        plans = tuple(
            LedgerMutationPlan.model_validate_json(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    except (OSError, ValidationError, ValueError) as exc:
        raise SourceStateError(f"{path} is unreadable: {exc}") from exc
    if len({p.candidate_id for p in plans}) != len(plans):
        raise SourceStateError(f"{path} lists a plan twice")
    return plans


def _verdicts(directory: Path) -> tuple[VerifiedEvent, ...]:
    try:
        return read_verdicts(directory / RESULTS_FILENAME)
    except (OSError, ValidationError, ValueError) as exc:
        raise SourceStateError(f"{directory / RESULTS_FILENAME} is unreadable: {exc}") from exc


def _paired(
    verdicts: Sequence[VerifiedEvent], plans: Sequence[LedgerMutationPlan]
) -> list[tuple[VerifiedEvent, LedgerMutationPlan]]:
    """Each verdict, in verification order, with the plan derived from it."""
    by_candidate = {plan.candidate_id: plan for plan in plans}
    pairs: list[tuple[VerifiedEvent, LedgerMutationPlan]] = []
    for event in verdicts:
        plan = by_candidate.get(event.candidate.candidate_id)
        if plan is None:
            raise SourceStateError(f"verdict {event.candidate.candidate_id} has no plan")
        pairs.append((event, plan))
    if len(pairs) != len(plans):
        raise SourceStateError("a plan has no verdict")
    return pairs


def _collisions(record: RunRecord, domain: str) -> tuple[CollisionRecord, ...]:
    """The pairs the latest attempt's summary reports for this domain."""
    collision = record.summary.get("collision", {})
    pairs: list[CollisionRecord] = []
    if collision.get("domain") == domain:
        for pair in collision.get("pairs", []):
            pairs.append(CollisionRecord.model_validate({**pair, "kind": "blocking"}))
    for flagged in collision.get("possible_duplicates", []):
        if flagged.get("domain") == domain:
            body = {k: v for k, v in flagged.items() if k != "domain"}
            pairs.append(CollisionRecord.model_validate({**body, "kind": "flagged"}))
    return tuple(pairs)


class _Provenance:
    """Resolves each applied verdict to the story and milestone it produced, exactly, and
    accounts for every milestone of every story.

    The mapping is the one the reporting layer has always used (``story_for``,
    ``produced_milestone``: an exact match on the verdict's ``verified_at`` and decision).
    Anything it cannot resolve exactly refuses the import, never an approximation.
    """

    def __init__(self, stories: Sequence[StoryEvent]) -> None:
        self._stories = stories
        self._by_id = {story.event_id: story for story in stories}
        if len(self._by_id) != len(stories):
            raise SourceStateError("a story id is listed twice")
        self._milestones: set[str] = set()
        for story in stories:
            for milestone in story.milestones:
                if milestone.milestone_id in self._milestones:
                    raise SourceStateError(f"milestone {milestone.milestone_id} is listed twice")
                self._milestones.add(milestone.milestone_id)
        self._applied: set[str] = set()
        self._created: dict[str, str] = {}
        self._last: dict[str, str] = {}

    def resolve(
        self, event: VerifiedEvent, plan: LedgerMutationPlan, run_id: str
    ) -> VerdictOutcome:
        candidate_id = event.candidate.candidate_id
        if plan.action is Action.NONE:
            return VerdictOutcome(event=event, plan=plan)
        try:
            story = story_for(event, self._stories)
            milestone = produced_milestone(story, event) if story is not None else None
        except DigestInputError as exc:
            raise SourceStateError(f"verdict {candidate_id}: {exc}") from exc
        if story is None or milestone is None:
            raise SourceStateError(
                f"verdict {candidate_id} ({plan.action}) matches no story and milestone exactly: "
                "its provenance cannot be reconstructed safely"
            )
        if plan.action is Action.UPDATE and story.event_id != plan.target_event_id:
            raise SourceStateError(f"verdict {candidate_id}: its UPDATE targets another story")
        if plan.action is Action.CREATE and story.milestones[0] != milestone:
            raise SourceStateError(
                f"verdict {candidate_id}: its CREATE is not its story's first milestone"
            )
        if milestone.milestone_id in self._applied:
            raise SourceStateError(f"milestone {milestone.milestone_id} is claimed by two verdicts")
        self._applied.add(milestone.milestone_id)
        if plan.action is Action.CREATE:
            self._created[story.event_id] = run_id
        self._last[story.event_id] = run_id
        return VerdictOutcome(
            event=event,
            plan=plan,
            applied_event_id=story.event_id,
            applied_milestone_id=milestone.milestone_id,
        )

    def finish(self) -> dict[str, tuple[str, str]]:
        """Every milestone and story is accounted for; each story's creating and last run."""
        unproduced = sorted(self._milestones - self._applied)
        if unproduced:
            raise SourceStateError(
                f"{len(unproduced)} milestone(s) were produced by no verdict (first: "
                f"{unproduced[0]}): the ledger holds history the run records cannot explain"
            )
        missing = sorted(set(self._by_id) - set(self._created))
        if missing:
            raise SourceStateError(f"story {missing[0]} was created by no verdict")
        return {
            event_id: (self._created[event_id], self._last[event_id]) for event_id in self._by_id
        }


# ---------------------------------------------------------------------------
# Cross-validation
# ---------------------------------------------------------------------------


def _check_ledger_chain(records: Mapping[str, RunRecord], ledger_path: Path) -> None:
    """The completed dailies' ledger checksums chain, and the last is the ledger file's."""
    done = sorted(
        (
            r
            for r in records.values()
            if r.kind is RunKind.DAILY and r.status is RunStatus.COMPLETED and r.window
        ),
        key=_window_order,
    )
    previous: str | None = None
    for record in done:
        if previous is not None and record.shadow_ledger_before != previous:
            raise SourceStateError(
                f"{record.run_id}: its ledger started from {record.shadow_ledger_before}, but the "
                f"previous completed day left {previous}"
            )
        previous = record.shadow_ledger_after
    actual = hashlib.sha256(ledger_path.read_bytes()).hexdigest()
    if done and previous != actual:
        raise SourceStateError(
            f"the ledger file is {actual}, but the last completed day left {previous}"
        )
    if not done and ledger_path.stat().st_size:
        raise SourceStateError("the ledger holds stories, but no completed day explains them")


def _check_references(
    records: Mapping[str, RunRecord], decisions: Mapping[str, CollisionDecision]
) -> None:
    for decision in decisions.values():
        if decision.run_id not in records:
            raise SourceStateError(
                f"decision {decision.fingerprint} names unknown run {decision.run_id}"
            )


def check_totals(attempts: Sequence[AttemptOutcome], records: Mapping[str, RunRecord]) -> None:
    """Cross-check every latest daily attempt's reconstructed domain facts against the totals the
    run itself recorded, so a mis-reading of the files cannot pass."""
    for item in attempts:
        record = records[item.run_id]
        outcome = item.outcome
        if item.attempt.number != record.attempts[-1].number:
            continue
        summary = record.summary
        if record.kind is not RunKind.DAILY or "unique_pages" not in summary:
            continue
        runs = outcome.domain_runs
        if summary.get("domains_run") != [r.domain.value for r in runs]:
            raise SourceStateError(
                f"{item.run_id}: its summary lists other domains than its record"
            )
        derived: dict[str, Any] = {
            "searches": sum(r.queries for r in runs),
            "raw_results": sum(r.search_results for r in runs),
            "unique_pages": sum(r.unique_pages for r in runs),
            "luna_candidates": sum(r.candidates for r in runs),
            "developments_verified": sum(r.groups for r in runs),
            "ledger_created": sum(r.created for r in runs),
            "ledger_updated": sum(r.updated for r in runs),
            "errors": {
                stage: sum(r.errors[stage] for r in runs)
                for stage in ("collection", "extraction", "verification")
            },
        }
        for key, value in derived.items():
            if summary.get(key) != value:
                raise SourceStateError(
                    f"{item.run_id}: the files give {key}={value}, the run recorded "
                    f"{summary.get(key)}"
                )


# ---------------------------------------------------------------------------
# Versions, fingerprint, tokens
# ---------------------------------------------------------------------------


def _versions(
    records: Mapping[str, RunRecord],
    decisions: Mapping[str, CollisionDecision],
    attempts: Sequence[AttemptOutcome],
) -> Versions:
    """A deterministic bootstrap, not archaeology: Git never numbered its commits.

    ``version`` counts the imported outcomes (each attempt, each abandonment, each decision),
    ordered by their recorded times; ``ledger_version`` is the ordinal of the last that applied
    verdicts; ``last_run_id`` is the run of the last attempt (a decision or an abandonment
    leaves it alone, as in the live runtime). Only the compare-and-swap base matters to what
    runs next: the numbers are derived the same way every time from the same source, and
    nothing reads them as history."""
    events: list[tuple[datetime, int, str, bool, str | None]] = []
    for item in attempts:
        record = records[item.run_id]
        changed = (
            record.status is RunStatus.COMPLETED
            and item.attempt.number == record.attempts[-1].number
            and any(
                v.applied_event_id is not None for d in item.outcome.domain_runs for v in d.verdicts
            )
        )
        events.append((item.attempt.finished_at, 0, item.run_id, changed, item.run_id))
    for record in records.values():
        if record.status is RunStatus.ABANDONED and record.resolved_at is not None:
            events.append((record.resolved_at, 1, record.run_id, False, None))
    for decision in decisions.values():
        events.append((decision.decided_at, 2, decision.fingerprint, False, None))
    events.sort(key=lambda e: e[:3])
    ledger = max((i for i, e in enumerate(events, start=1) if e[3]), default=0)
    last = next((e[4] for e in reversed(events) if e[4] is not None), None)
    return Versions(version=len(events), ledger_version=ledger, last_run_id=last)


def _run_tokens(records: Mapping[str, RunRecord]) -> dict[str, dict[str, Any]]:
    """The Git runtime's opaque tokens per run (ledger checksums, base commits), which the
    database cannot hold in its integer version columns."""
    return {
        run_id: {
            "ledger_before": record.shadow_ledger_before,
            "ledger_after": record.shadow_ledger_after,
            "base_commits": {str(a.number): a.base_commit for a in record.attempts},
        }
        for run_id, record in sorted(records.items())
    }


def _exempt(relative: str) -> bool:
    """Scratch the shadow runtime leaves beside its state: not logical state, and the branch's
    own ``.gitignore`` keeps it out of Git."""
    parts = relative.rstrip("/").split("/")
    return ".staging" in parts or parts[-1].endswith(".tmp")


def state_files(root: Path) -> list[str]:
    """Every logical-state file under ``root``, as sorted ``/``-separated relative paths: the
    files under :data:`STATE_AREAS`, without the scratch :func:`_exempt` names. The one list
    the fingerprint hashes and a Git checkout is checked against."""
    found: list[str] = []
    for area in STATE_AREAS:
        base = root / area
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            relative = path.relative_to(root).as_posix()
            if path.is_file() and not _exempt(relative):
                found.append(relative)
    return sorted(found)


def source_fingerprint(root: Path) -> tuple[str, int]:
    """A digest of the source's logical state, and how many files it covers.

    The digest is the SHA-256 of the lines ``"<sha256 of file>  <path>\\n"``, one per file, sorted
    by path (relative to ``root``, ``/``-separated), over every file of :func:`state_files`
    (everything under :data:`STATE_AREAS`, except ``.staging`` directories and ``*.tmp`` files,
    which are scratch). Layout files and ``.git`` are outside it, so the same state fingerprints
    the same however it was checked out.
    """
    files = state_files(root)
    lines = [f"{hashlib.sha256((root / rel).read_bytes()).hexdigest()}  {rel}\n" for rel in files]
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest(), len(lines)


@dataclass(frozen=True)
class GitSource:
    """Where a state directory came from, when it is a Git checkout."""

    commit: str
    tree: str


GIT_BASE: Final = ("git", "--no-optional-locks", "-c", "core.fsmonitor=false")
"""Every Git command the importer runs: no optional lock (so it does not rewrite the source's
index) and no file-system monitor hook (so it runs nothing the source's configuration names)."""

PLAIN_HINT: Final = "pass --allow-plain-directory to import a plain state directory deliberately"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [*GIT_BASE, "-C", str(root), *args], capture_output=True, text=True, check=False
        )
    except OSError as exc:
        raise SourceStateError(f"git cannot be run to inspect {root}: {exc}") from exc


def _git_ok(root: Path, what: str, *args: str) -> str:
    """The standard output of a Git command that must succeed: if Git cannot inspect a source
    that is meant to be a checkout, the source is refused, never treated as a plain directory."""
    result = _git(root, *args)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise SourceStateError(f"git could not {what} in {root}: {detail}")
    return result.stdout


def git_source(root: Path, *, allow_plain: bool = False) -> GitSource | None:
    """The commit and tree a checkout is at.

    The contract is **a clean checkout of one commit, whose top level is ``root``**. Anything
    else is refused, never quietly read as a plain directory:

    * no ``.git`` in ``root``: refused, unless ``allow_plain`` (an explicit choice), which
      returns ``None``;
    * ``.git`` present but Git cannot inspect it, ``root`` is not the repository's top level, or
      it has no commit: refused;
    * any change to a tracked file, any untracked or ignored file in a state area (hidden or
      not by the repository's or the user's ignore configuration), or any difference between the
      state files on disk and ``git ls-tree HEAD``: refused.

    Raises:
        SourceStateError: as above.
    """
    root = root.resolve()
    if not (root / ".git").exists():
        if allow_plain:
            return None
        raise SourceStateError(
            f"{root} is not a Git checkout (it has no .git): import a clean checkout of one "
            f"commit, or {PLAIN_HINT}"
        )
    top = _git_ok(root, "find the repository top level", "rev-parse", "--show-toplevel")
    if Path(top.strip()).resolve() != root:
        raise SourceStateError(
            f"{root} is not the top level of its Git repository ({top.strip()}): import a "
            "checkout itself, not a directory inside one"
        )
    commit = _git(root, "rev-parse", "--verify", "HEAD")
    if commit.returncode != 0:
        raise SourceStateError(f"{root} is a Git repository with no commit")
    sha = commit.stdout.strip()
    tree = _git_ok(root, "read the tree of HEAD", "rev-parse", "--verify", "HEAD^{tree}").strip()
    _require_clean(root)
    _require_committed_files(root)
    return GitSource(commit=sha, tree=tree)


def _status_entries(output: str) -> list[tuple[str, str]]:
    """``git status --porcelain -z`` as ``(code, path)`` pairs (a rename's old path is skipped)."""
    entries: list[tuple[str, str]] = []
    parts = iter(output.split("\0"))
    for part in parts:
        if not part:
            continue
        code, path = part[:2], part[3:]
        if code[0] in "RC":
            next(parts, "")  # the original path of a rename or copy
        entries.append((code, path))
    return entries


def _in_state_area(relative: str) -> bool:
    return relative.split("/", 1)[0] in STATE_AREAS


def _require_clean(root: Path) -> None:
    """No tracked change, nothing untracked, and no ignored file in a state area.

    ``--untracked-files=all`` and ``--ignored`` are given on the command line, so a
    ``status.showUntrackedFiles`` setting cannot hide anything; what an ignore rule hides is
    caught again by :func:`_require_committed_files`.
    """
    output = _git_ok(
        root,
        "read its status",
        "status",
        "--porcelain",
        "-z",
        "--untracked-files=all",
        "--ignored",
    )
    dirty: list[str] = []
    for code, path in _status_entries(output):
        scratch = code in ("??", "!!") and _exempt(path)
        outside = code == "!!" and not _in_state_area(path)
        if not scratch and not outside:
            dirty.append(path)
    if dirty:
        raise SourceStateError(
            f"{root} has uncommitted changes ({', '.join(dirty[:5])}"
            f"{', ...' if len(dirty) > 5 else ''}): import a clean checkout of one commit, "
            "never a live working tree"
        )


def _require_committed_files(root: Path) -> None:
    """The state files on disk are exactly the state files of ``HEAD``.

    Independent of every status and ignore setting: an extra file under a state area (the
    fingerprint would cover it) or a missing one is a difference from the commit.
    """
    listed = _git_ok(
        root, "list HEAD", "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *STATE_AREAS
    )
    committed = {name for name in listed.split("\0") if name and not _exempt(name)}
    on_disk = set(state_files(root))
    differences = sorted(on_disk ^ committed)
    if differences:
        raise SourceStateError(
            f"{root}'s state files are not exactly the commit's ({len(differences)} differ, "
            f"first: {differences[0]}): import a clean checkout of one commit"
        )


@dataclass(frozen=True)
class Prepared:
    """A source read, validated and turned into rows, exactly as it was at one commit."""

    bundle: SourceBundle
    source: GitSource | None
    rows: ImportRows


def prepare(root: Path, *, allow_plain: bool = False) -> Prepared:
    """Validate the source's Git state, read it, build the rows, and validate it again.

    The source is checked before it is read and again after the rows are built, and must be the
    same commit with the same fingerprint both times.

    Raises:
        SourceStateError: the source is not a clean checkout (or not an allowed plain
            directory), cannot be imported faithfully, or changed while it was read.
    """
    root = root.resolve()
    before = git_source(root, allow_plain=allow_plain)
    bundle = read_source(root)
    rows = build_rows(bundle)
    if git_source(root, allow_plain=allow_plain) != before:
        raise SourceStateError(f"{root} changed while it was being read")
    if source_fingerprint(root)[0] != bundle.fingerprint:
        raise SourceStateError(f"{root}'s state files changed while they were being read")
    return Prepared(bundle=bundle, source=before, rows=rows)


# ---------------------------------------------------------------------------
# The rows
# ---------------------------------------------------------------------------


def without_tokens(record: RunRecord) -> RunRecord:
    """The record with the Git runtime's opaque tokens removed (the database stores integer
    versions, and the originals are kept in ``imports.checksums``)."""
    return record.model_copy(
        update={
            "shadow_ledger_before": None,
            "shadow_ledger_after": None,
            "attempts": tuple(a.model_copy(update={"base_commit": None}) for a in record.attempts),
        }
    )


def build_rows(bundle: SourceBundle) -> ImportRows:
    """The rows of every table, in foreign-key order, built by the same functions the runtime
    store uses for a live commit."""
    outcomes: dict[tuple[str, int], RunOutcome] = {
        (a.run_id, a.attempt.number): a.outcome for a in bundle.attempts
    }
    runs: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []
    domain_runs: list[dict[str, Any]] = []
    verdicts: list[dict[str, Any]] = []
    digests: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    for run_id in sorted(bundle.records):
        record = without_tokens(bundle.records[run_id])
        paired = bool(record.attempts) and any(
            c.kind == "blocking"
            for d in outcomes[(run_id, record.attempts[-1].number)].domain_runs
            for c in d.collisions
        )
        runs.append(run_params(record, pairs_in_domain_runs=paired))
        for attempt in record.attempts:
            attempts.append(attempt_params(run_id, attempt))
            outcome = outcomes[(run_id, attempt.number)]
            domain_runs += [
                domain_run_params(run_id, attempt.number, d) for d in outcome.domain_runs
            ]
            for domain in outcome.domain_runs:
                verdicts += [
                    verdict_params(run_id, domain.research_run_id, ordinal, v)
                    for ordinal, v in enumerate(domain.verdicts)
                ]
            if outcome.digest is not None:
                digests.append(digest_params(run_id, outcome))
            artifacts += [artifact_params(run_id, attempt.number, a) for a in outcome.artifacts]
    for run_id, number, ref in bundle.reviews:
        artifacts.append(artifact_params(run_id, number, ref))
    stories: list[dict[str, Any]] = []
    milestones: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    for story in bundle.stories:
        created_run, last_run = bundle.provenance[story.event_id]
        stories.append(story_params(story, created_run_id=created_run, last_run_id=last_run))
        milestones += milestone_params(story, start=0)
        sources += source_params(story, start=0)
    return ImportRows(
        runs=tuple(runs),
        run_attempts=tuple(attempts),
        domain_runs=tuple(domain_runs),
        stories=tuple(stories),
        story_milestones=tuple(milestones),
        story_sources=tuple(sources),
        digests=tuple(digests),
        verified_developments=tuple(verdicts),
        artifacts=tuple(artifacts),
        collision_decisions=tuple(decision_params(d) for d in sorted_decisions(bundle.decisions)),
        duplicate_adjudications=tuple(adjudication_params(a) for a in bundle.adjudications),
    )


def view_of_bundle(bundle: SourceBundle) -> StateView:
    """The source as a logical state, normalised as the database would hold it: opaque Git tokens
    removed, the cache without its transient ``cached`` flag."""
    verdicts: dict[str, tuple[VerifiedEvent, ...]] = {}
    digests: dict[str, tuple[dict[str, Any], str]] = {}
    for item in bundle.attempts:
        record = bundle.records[item.run_id]
        outcome = item.outcome
        if (
            record.status is not RunStatus.COMPLETED
            or item.attempt.number != record.attempts[-1].number
        ):
            continue
        if record.kind is RunKind.DAILY:
            verdicts[item.run_id] = tuple(v.event for d in outcome.domain_runs for v in d.verdicts)
        assert outcome.digest is not None  # _check_record: a COMPLETED run has its digest
        digests[item.run_id] = (
            json.loads(outcome.digest.digest.model_dump_json()),
            outcome.digest.markdown_sha256,
        )
    return StateView(
        stories=bundle.stories,
        records={run_id: without_tokens(r) for run_id, r in bundle.records.items()},
        decisions=bundle.decisions,
        verdicts=verdicts,
        digests=digests,
        adjudications={
            (a.fingerprint, a.model, a.prompt_sha256): a.model_copy(update={"cached": False})
            for a in bundle.adjudications
        },
    )


def sorted_decisions(decisions: Mapping[str, CollisionDecision]) -> list[CollisionDecision]:
    return [decisions[key] for key in sorted(decisions)]


def adjudication_params(adjudication: DuplicateAdjudication) -> dict[str, Any]:
    """The ``duplicate_adjudications`` row (the cache's own insert shape; ``decided_at`` takes
    the column default, the import time)."""
    return {
        "fingerprint": adjudication.fingerprint,
        "verdict": str(adjudication.verdict),
        "reason": adjudication.reason,
        "model": adjudication.model,
        "prompt_sha256": adjudication.prompt_sha256,
        "group_ids": list(adjudication.group_ids),
        "headlines": Jsonb(list(adjudication.headlines)),
        "urls": Jsonb([list(side) for side in adjudication.urls]),
        "signals": list(adjudication.signals),
        "input_tokens": adjudication.input_tokens,
        "output_tokens": adjudication.output_tokens,
    }


def source_counts(bundle: SourceBundle, rows: ImportRows) -> dict[str, Any]:
    """What the source holds, for ``imports.counts`` and the reconciliation."""
    statuses = Counter(str(r.status) for r in bundle.records.values())
    decisions: Counter[str] = Counter(str(row["decision"]) for row in rows.verified_developments)
    plans: Counter[str] = Counter(str(row["plan_action"]) for row in rows.verified_developments)
    return {
        **rows.counts(),
        "runs_by_status": dict(sorted(statuses.items())),
        "verdicts_by_decision": dict(sorted(decisions.items())),
        "plans_by_action": dict(sorted(plans.items())),
        "version": bundle.versions.version,
        "ledger_version": bundle.versions.ledger_version,
    }


def provenance_checksums(
    bundle: SourceBundle, source: GitSource | None, root: Path
) -> dict[str, Any]:
    """What identifies the exact source state, for ``imports.checksums``."""
    return {
        "fingerprint": bundle.fingerprint,
        "fingerprint_files": bundle.files,
        "ledger_sha256": bundle.ledger_sha256,
        "source_commit": source.commit if source else None,
        "source_tree": source.tree if source else None,
        "source_path": str(root),
        "run_tokens": bundle.run_tokens,
        "gaps": list(GAPS),
    }


__all__ = [
    "GAPS",
    "IMPORT_STATUS",
    "SOURCE_KIND_DIRECTORY",
    "SOURCE_KIND_GIT",
    "AttemptOutcome",
    "GitSource",
    "ImportRows",
    "Prepared",
    "SourceBundle",
    "SourceStateError",
    "Versions",
    "build_rows",
    "check_totals",
    "git_source",
    "prepare",
    "provenance_checksums",
    "read_source",
    "source_counts",
    "source_fingerprint",
    "state_files",
    "view_of_bundle",
    "without_tokens",
]
