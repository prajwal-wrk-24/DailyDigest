"""The runtime's objects as PostgreSQL rows, and what one completion transaction writes.

Pure: no connection and no SQL text, so every rule here is tested without a database
(``PostgresRuntimeStore`` is the SQL around it, ADR-0031).

Two directions:

* **Objects to rows.** :func:`plan_persist` takes everything a unit of work provisionally
  saved - run records, reviewed decisions, the promoted stories, the :class:`RunOutcome` -
  and returns a :class:`PersistPlan`: the parameter rows of every table, in the shape the
  schema froze. It refuses a unit of work that contradicts the rule the schema cannot
  state by itself: only a COMPLETED attempt persists verdicts, a digest or story changes.
* **Rows to objects.** :func:`records_from_rows` rebuilds the ``RunRecord`` a file store
  would have read, so the orchestrator cannot tell the stores apart.

A few representations deserve a sentence:

* ``RunRecord.shadow_ledger_before/after`` and ``Attempt.base_commit`` are opaque tokens.
  A PostgreSQL store's tokens are its version numbers as text, stored as bigints.
* ``runs.summary`` is telemetry. The collision pairs a person decides on are control data,
  so their authority is ``domain_runs.collisions``; they are kept out of the stored summary
  when the outcome supplies them, and put back when a record is rebuilt.
* ``canonical_ledger`` (an isolation stamp for the file layouts) rides in the summary under
  a reserved key, so a record round-trips exactly.
"""

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from psycopg.types.json import Jsonb

from daily_digest.db.stories import (
    StoryChange,
    StoryHistoryError,
    milestone_params,
    net_changes,
    source_params,
    story_params,
)
from daily_digest.models.digest import ReportingWindow
from daily_digest.models.story import StoryEvent
from daily_digest.shadow.gitstate import StatePersistenceError
from daily_digest.shadow.outcome import ArtifactRef, DomainRunOutcome, RunOutcome, VerdictOutcome
from daily_digest.shadow.records import (
    Attempt,
    CollisionDecision,
    DomainRunRef,
    RunKind,
    RunRecord,
    RunStatus,
    window_for,
)

CANONICAL_KEY: Final = "_canonical_ledger"
"""Where a record's ``canonical_ledger`` stamp is kept inside ``runs.summary``."""


# ---------------------------------------------------------------------------
# Opaque tokens
# ---------------------------------------------------------------------------


def version_number(token: str | None, what: str) -> int | None:
    """A PostgreSQL store's version token as the integer it stands for.

    Raises:
        StatePersistenceError: the token is not a version number (it came from another
            kind of store, such as a Git commit or a file checksum).
    """
    if token is None:
        return None
    if token.isascii() and token.isdigit():
        return int(token)
    raise StatePersistenceError(f"{what} {token!r} is not a PostgreSQL runtime version")


# ---------------------------------------------------------------------------
# Objects -> rows
# ---------------------------------------------------------------------------


def run_params(record: RunRecord, *, pairs_in_domain_runs: bool) -> dict[str, Any]:
    """The ``runs`` row for a record (a new window, or the retry of one)."""
    summary: dict[str, Any] = json.loads(record.model_dump_json())["summary"]
    collision = summary.get("collision")
    if pairs_in_domain_runs and isinstance(collision, dict):
        collision.pop("pairs", None)
    if record.canonical_ledger is not None:
        summary[CANONICAL_KEY] = record.canonical_ledger
    window = record.window or window_for(record.run_id, timezone=record.timezone)
    return {
        "run_id": record.run_id,
        "kind": str(record.kind),
        "mode": record.mode,
        "timezone": record.timezone,
        "run_date": record.run_date,
        "window_start": window.start,
        "window_end": window.end,
        "status": str(record.status),
        "code_version": record.code_version,
        "config_fingerprint": record.config_fingerprint,
        "ledger_version_before": version_number(record.shadow_ledger_before, "ledger version"),
        "ledger_version_after": version_number(record.shadow_ledger_after, "ledger version"),
        "summary": Jsonb(summary),
        "resolution": record.resolution,
        "resolved_at": record.resolved_at,
    }


def attempt_params(run_id: str, attempt: Attempt) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "number": attempt.number,
        "started_at": attempt.started_at,
        "finished_at": attempt.finished_at,
        "outcome": str(attempt.outcome),
        "error": attempt.error,
        "error_classification": attempt.error_classification,
        "base_version": version_number(attempt.base_commit, "base version"),
        "waivers_used": list(attempt.waivers_used),
    }


def domain_run_params(run_id: str, attempt_number: int, run: DomainRunOutcome) -> dict[str, Any]:
    return {
        "research_run_id": run.research_run_id,
        "run_id": run_id,
        "attempt_number": attempt_number,
        "domain": str(run.domain),
        "position": run.position,
        "preflight": run.preflight,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "queries": run.queries,
        "search_results": run.search_results,
        "unique_pages": run.unique_pages,
        "candidates": run.candidates,
        "groups": run.groups,
        "created": run.created,
        "updated": run.updated,
        "errors": Jsonb(run.errors),
        "usage": Jsonb(
            {stage: usage.model_dump(mode="json") for stage, usage in run.usage.items()}
        ),
        "collisions": Jsonb([c.model_dump(mode="json") for c in run.collisions]),
        "artifact_dir": run.artifact_dir,
    }


def verdict_params(
    run_id: str, research_run_id: str, ordinal: int, verdict: VerdictOutcome
) -> dict[str, Any]:
    """The ``verified_developments`` row, with its explicit story and milestone."""
    event, plan = verdict.event, verdict.plan
    candidate = event.candidate
    release = candidate.release
    return {
        "candidate_id": candidate.candidate_id,
        "research_run_id": research_run_id,
        "run_id": run_id,
        "ordinal": ordinal,
        "verified_at": event.verified_at,
        "decision": str(event.decision),
        "report_eligible": event.report_eligible,
        "should_track": event.should_track,
        "confirmed_event_date": event.confirmed_event_date,
        "confidence": event.confidence,
        "material_change": event.material_change,
        "intelligence_domain": str(candidate.intelligence_domain),
        "event_type": candidate.event_type,
        "headline": candidate.headline,
        "release_indicator_id": release.indicator_id if release is not None else None,
        "release_reference_period": release.reference_period if release is not None else None,
        "canonical_event_id": event.canonical_event_id,
        "plan_action": str(plan.action),
        "plan_target_event_id": plan.target_event_id,
        "plan_new_status": str(plan.new_status) if plan.new_status is not None else None,
        "plan_reason": plan.reason,
        "applied_event_id": verdict.applied_event_id,
        "applied_milestone_id": verdict.applied_milestone_id,
        "event_date_filled": verdict.event_date_filled,
        "payload": Jsonb(event.model_dump(mode="json")),
    }


def digest_params(run_id: str, outcome: RunOutcome) -> dict[str, Any]:
    stored = outcome.digest
    assert stored is not None
    digest = stored.digest
    return {
        "digest_id": digest.digest_id,
        "run_id": run_id,
        "digest_type": str(digest.record.digest_type),
        "digest_date": digest.record.digest_date,
        "window_start": digest.window.start,
        "window_end": digest.window.end,
        "status": str(digest.status),
        "generated_at": digest.generated_at,
        "writer_model": digest.writer_model,
        "writer_usage": (
            Jsonb(digest.writer_usage.model_dump(mode="json"))
            if digest.writer_usage is not None
            else None
        ),
        "story_ids": list(digest.record.story_ids),
        "item_count": len(digest.items),
        "digest": Jsonb(digest.model_dump(mode="json")),
        "markdown_sha256": stored.markdown_sha256,
    }


def artifact_params(run_id: str, attempt_number: int, artifact: ArtifactRef) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "attempt_number": attempt_number,
        "research_run_id": artifact.research_run_id,
        "digest_id": artifact.digest_id,
        "kind": artifact.kind,
        "relative_path": artifact.relative_path,
        "sha256": artifact.sha256,
        "bytes": artifact.bytes,
        "retention_class": artifact.retention_class,
    }


def decision_params(decision: CollisionDecision) -> dict[str, Any]:
    return {
        "fingerprint": decision.fingerprint,
        "run_id": decision.run_id,
        "decision": decision.decision,
        "reviewer": decision.reviewer,
        "reason": decision.reason,
        "decided_at": decision.decided_at,
        "headlines": Jsonb(list(decision.headlines)),
        "sources": Jsonb([list(side) for side in decision.sources]),
        "collision_reasons": list(decision.collision_reasons),
    }


# ---------------------------------------------------------------------------
# The plan for one completion transaction
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReviewFile:
    """A review packet the store wrote for an attempt, indexed with the attempt's rows."""

    run_id: str
    attempt_number: int
    artifact: ArtifactRef


@dataclass(frozen=True)
class PersistPlan:
    """Every row one completion transaction writes, by table, in parameter form."""

    runs: tuple[dict[str, Any], ...] = ()
    attempts: tuple[dict[str, Any], ...] = ()
    domain_runs: tuple[dict[str, Any], ...] = ()
    stories_created: tuple[dict[str, Any], ...] = ()
    stories_updated: tuple[dict[str, Any], ...] = ()
    milestones: tuple[dict[str, Any], ...] = ()
    sources: tuple[dict[str, Any], ...] = ()
    verdicts: tuple[dict[str, Any], ...] = ()
    digests: tuple[dict[str, Any], ...] = ()
    artifacts: tuple[dict[str, Any], ...] = ()
    decisions: tuple[dict[str, Any], ...] = ()
    ledger_changed: bool = False
    """Whether the committed Story state changes: ``ledger_version`` follows ``version``."""

    last_run_id: str | None = None

    @property
    def empty(self) -> bool:
        """Nothing was saved, so there is nothing to make durable and no version to move."""
        return not (self.runs or self.decisions)


def plan_persist(
    *,
    records: Mapping[str, RunRecord],
    decisions: Mapping[str, CollisionDecision],
    stored_attempts: Mapping[str, int],
    committed: Mapping[str, StoryEvent],
    promoted: Mapping[str, StoryEvent] | None,
    outcome: RunOutcome | None,
    reviews: Sequence[ReviewFile] = (),
) -> PersistPlan:
    """The rows to write for a unit of work, or the reason it must not be written.

    Args:
        records: the run records saved in this unit of work, by run id.
        decisions: the reviewed collision decisions saved in it.
        stored_attempts: the highest attempt number stored for each run (absent: none).
        committed: the stories as loaded when the unit of work began.
        promoted: the stories the run intends to leave, or ``None`` if it promoted none.
        outcome: the attempt's domain runs, verdicts, digest and artefact index.
        reviews: the review packets written for attempts of the saved records.

    Raises:
        StatePersistenceError: the unit of work is incomplete or contradicts itself: a
            COMPLETED attempt without its digest, a non-COMPLETED one carrying verdicts,
            a digest or story changes, an applied story or milestone the stories do not
            hold, attempts out of order, or stories that are not a continuation of the
            stored ones.
    """
    if outcome is not None and outcome.run_id not in records:
        raise StatePersistenceError(f"the outcome is for {outcome.run_id}, which was not saved")

    new_attempts: dict[str, tuple[Attempt, ...]] = {}
    for run_id, record in records.items():
        stored = stored_attempts.get(run_id, 0)
        fresh = tuple(a for a in record.attempts if a.number > stored)
        if [a.number for a in fresh] != list(range(stored + 1, stored + 1 + len(fresh))):
            raise StatePersistenceError(
                f"{run_id}: attempts must continue from {stored}, got "
                f"{[a.number for a in record.attempts]}"
            )
        if len(fresh) > 1:
            raise StatePersistenceError(f"{run_id}: one unit of work adds one attempt")
        new_attempts[run_id] = fresh

    attempted = [run_id for run_id, fresh in new_attempts.items() if fresh]
    if outcome is not None:
        newest = new_attempts[outcome.run_id]
        if not newest or newest[-1].number != outcome.attempt_number:
            raise StatePersistenceError(
                f"the outcome is for attempt {outcome.attempt_number} of {outcome.run_id}, "
                "which is not the attempt this unit of work added"
            )
    for run_id in attempted:
        if run_id != (outcome.run_id if outcome else None):
            _without_outcome(records[run_id], new_attempts[run_id][0])

    promoted_run = _completed_daily(records, outcome)
    changes = _story_changes(committed, promoted, has_run=promoted_run is not None)
    attempts: list[dict[str, Any]] = []
    domain_runs: list[dict[str, Any]] = []
    verdicts: list[dict[str, Any]] = []
    digests: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    for run_id in attempted:
        attempts.append(attempt_params(run_id, new_attempts[run_id][0]))
    if outcome is not None:
        record, attempt = records[outcome.run_id], new_attempts[outcome.run_id][0]
        _outcome_fits(record, attempt, outcome)
        domain_runs += [
            domain_run_params(outcome.run_id, attempt.number, r) for r in outcome.domain_runs
        ]
        if record.status is RunStatus.COMPLETED:
            digests.append(digest_params(outcome.run_id, outcome))
            for domain_run in outcome.domain_runs:
                verdicts += [
                    verdict_params(outcome.run_id, domain_run.research_run_id, ordinal, verdict)
                    for ordinal, verdict in enumerate(domain_run.verdicts)
                ]
        artifacts += [artifact_params(outcome.run_id, attempt.number, a) for a in outcome.artifacts]
    for review in reviews:
        if not any(a.number == review.attempt_number for a in new_attempts.get(review.run_id, ())):
            raise StatePersistenceError(
                f"a review was written for no new attempt of {review.run_id}"
            )
        artifacts.append(artifact_params(review.run_id, review.attempt_number, review.artifact))

    merged: Mapping[str, StoryEvent] = promoted if promoted is not None else committed
    _provenance_holds(verdicts, merged)
    created, updated, milestones, sources = _story_rows(changes, promoted_run)
    paired = (
        outcome.run_id
        if outcome is not None
        and any(c.kind == "blocking" for r in outcome.domain_runs for c in r.collisions)
        else None
    )
    return PersistPlan(
        runs=tuple(
            run_params(record, pairs_in_domain_runs=run_id == paired)
            for run_id, record in records.items()
        ),
        attempts=tuple(attempts),
        domain_runs=tuple(domain_runs),
        stories_created=created,
        stories_updated=updated,
        milestones=milestones,
        sources=sources,
        verdicts=tuple(verdicts),
        digests=tuple(digests),
        artifacts=tuple(artifacts),
        decisions=tuple(decision_params(d) for d in decisions.values()),
        ledger_changed=bool(changes),
        last_run_id=outcome.run_id
        if outcome is not None
        else (attempted[-1] if attempted else None),
    )


def _without_outcome(record: RunRecord, attempt: Attempt) -> None:
    """A new attempt that arrives with no outcome can only be a plain failure: nothing
    canonical, and no domain runs whose facts we would be missing."""
    if record.status is RunStatus.COMPLETED:
        raise StatePersistenceError(
            f"{record.run_id}: a COMPLETED attempt is persisted with its outcome"
        )
    if attempt.domain_runs:
        raise StatePersistenceError(
            f"{record.run_id}: attempt {attempt.number} lists domain runs the outcome lacks"
        )


def _outcome_fits(record: RunRecord, attempt: Attempt, outcome: RunOutcome) -> None:
    completed = record.status is RunStatus.COMPLETED
    if completed and outcome.digest is None:
        raise StatePersistenceError(f"{record.run_id}: a COMPLETED run is stored with its digest")
    if not completed and outcome.digest is not None:
        raise StatePersistenceError(f"{record.run_id}: only a COMPLETED run stores a digest")
    if not completed and any(r.verdicts for r in outcome.domain_runs):
        raise StatePersistenceError(f"{record.run_id}: only a COMPLETED run stores verdicts")
    listed = [(r.domain, r.artifact_dir, r.preflight) for r in outcome.domain_runs]
    held = [(d.domain, d.run_dir, d.preflight) for d in attempt.domain_runs]
    if listed != held:
        raise StatePersistenceError(
            f"{record.run_id}: the outcome's domain runs are not the attempt's"
        )
    if record.kind is RunKind.WEEKLY and outcome.domain_runs:
        raise StatePersistenceError(f"{record.run_id}: a Weekly run has no domain runs")


def _completed_daily(records: Mapping[str, RunRecord], outcome: RunOutcome | None) -> str | None:
    """The run id whose COMPLETED attempt this unit of work adds, if it is a Daily: the
    only run that may change stories."""
    if outcome is None:
        return None
    record = records[outcome.run_id]
    if record.kind is RunKind.DAILY and record.status is RunStatus.COMPLETED:
        return outcome.run_id
    return None


def _story_changes(
    committed: Mapping[str, StoryEvent], promoted: Mapping[str, StoryEvent] | None, *, has_run: bool
) -> tuple[StoryChange, ...]:
    if promoted is None:
        return ()
    try:
        changes = net_changes(committed, promoted)
    except StoryHistoryError as exc:
        raise StatePersistenceError(str(exc)) from exc
    if changes and not has_run:
        raise StatePersistenceError("only a COMPLETED Daily run changes stories")
    return changes


def _story_rows(
    changes: Sequence[StoryChange], run_id: str | None
) -> tuple[tuple[dict[str, Any], ...], ...]:
    created: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    milestones: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    for change in changes:
        assert run_id is not None  # _story_changes refuses changes without a run
        row = story_params(change.story, created_run_id=run_id, last_run_id=run_id)
        (created if change.created else updated).append(row)
        milestones += milestone_params(change.story, start=change.milestones_stored)
        sources += source_params(change.story, start=change.sources_stored)
    return tuple(created), tuple(updated), tuple(milestones), tuple(sources)


def _provenance_holds(
    verdicts: Sequence[Mapping[str, Any]], stories: Mapping[str, StoryEvent]
) -> None:
    """Every applied story and milestone is one the stories to be stored really hold."""
    for row in verdicts:
        event_id, milestone_id = row["applied_event_id"], row["applied_milestone_id"]
        if event_id is None:
            continue
        story = stories.get(event_id)
        if story is None or milestone_id not in {m.milestone_id for m in story.milestones}:
            raise StatePersistenceError(
                f"verdict {row['candidate_id']} applied milestone {milestone_id} to story "
                f"{event_id}, which the promoted stories do not hold"
            )


# ---------------------------------------------------------------------------
# Rows -> objects
# ---------------------------------------------------------------------------


def records_from_rows(
    runs: Sequence[Mapping[str, Any]],
    attempts: Sequence[Mapping[str, Any]],
    domain_runs: Sequence[Mapping[str, Any]],
    digest_dirs: Mapping[str, str],
) -> dict[str, RunRecord]:
    """The run records the rows describe, by run id.

    ``digest_dirs`` maps a run id to the directory its digest's files were indexed under.
    """
    attempts_of: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in sorted(attempts, key=lambda a: (a["run_id"], a["number"])):
        attempts_of[row["run_id"]].append(row)
    domains_of: dict[tuple[str, int], list[Mapping[str, Any]]] = defaultdict(list)
    for row in sorted(domain_runs, key=lambda d: (d["run_id"], d["attempt_number"], d["position"])):
        domains_of[(row["run_id"], row["attempt_number"])].append(row)
    return {
        row["run_id"]: _record(row, attempts_of[row["run_id"]], domains_of, digest_dirs)
        for row in runs
    }


def _refs(rows: Sequence[Mapping[str, Any]]) -> tuple[DomainRunRef, ...]:
    return tuple(
        DomainRunRef.model_validate(
            {"domain": d["domain"], "run_dir": d["artifact_dir"], "preflight": d["preflight"]}
        )
        for d in rows
    )


def _record(
    row: Mapping[str, Any],
    attempts: Sequence[Mapping[str, Any]],
    domains_of: Mapping[tuple[str, int], Sequence[Mapping[str, Any]]],
    digest_dirs: Mapping[str, str],
) -> RunRecord:
    run_id = row["run_id"]
    summary: dict[str, Any] = json.loads(json.dumps(row["summary"]))
    canonical = summary.pop(CANONICAL_KEY, None)
    latest = domains_of.get((run_id, attempts[-1]["number"]), []) if attempts else []
    blocking = [
        {k: v for k, v in pair.items() if k != "kind"}
        for d in latest
        for pair in d["collisions"]
        if pair["kind"] == "blocking"
    ]
    if blocking and isinstance(summary.get("collision"), dict):
        summary["collision"]["pairs"] = blocking
    return RunRecord.model_validate(
        {
            "run_id": run_id,
            "kind": row["kind"],
            "mode": row["mode"],
            "timezone": row["timezone"],
            "run_date": row["run_date"],
            "status": row["status"],
            "window": ReportingWindow(
                start=row["window_start"], end=row["window_end"], timezone=row["timezone"]
            ),
            "domain_runs": _refs(latest),
            "digest_dir": digest_dirs.get(run_id),
            "code_version": row["code_version"],
            "config_fingerprint": row["config_fingerprint"],
            "shadow_ledger_before": _token(row["ledger_version_before"]),
            "shadow_ledger_after": _token(row["ledger_version_after"]),
            "canonical_ledger": canonical,
            "summary": summary,
            "attempts": [
                {
                    "number": a["number"],
                    "started_at": a["started_at"],
                    "finished_at": a["finished_at"],
                    "outcome": a["outcome"],
                    "error": a["error"],
                    "error_classification": a["error_classification"],
                    "base_commit": _token(a["base_version"]),
                    "domain_runs": _refs(domains_of.get((run_id, a["number"]), [])),
                    "waivers_used": a["waivers_used"],
                }
                for a in attempts
            ],
            "resolution": row["resolution"],
            "resolved_at": row["resolved_at"],
        }
    )


def _token(number: int | None) -> str | None:
    return str(number) if number is not None else None


def decision_from_row(row: Mapping[str, Any]) -> CollisionDecision:
    return CollisionDecision.model_validate(
        {
            "fingerprint": row["fingerprint"],
            "decision": row["decision"],
            "run_id": row["run_id"],
            "reviewer": row["reviewer"],
            "reason": row["reason"],
            "decided_at": row["decided_at"],
            "headlines": row["headlines"],
            "sources": row["sources"],
            "collision_reasons": row["collision_reasons"],
        }
    )
