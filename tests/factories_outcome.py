"""Run records, outcomes and the stories behind them, built with the real mutation code.

A COMPLETED attempt's outcome names the story and milestone each verdict applied. Making
those by hand would test the mapping against itself; so the stories here are made by
``apply_plans`` over an in-memory ledger, exactly as ``run_domain`` makes them, and the
provenance is read off its results.
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from daily_digest.ledger.backend import MemoryLedgerBackend
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.digest import DailyDigest, DigestStatus
from daily_digest.models.enums import DigestType, MonitoringDomain
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.identifiers import (
    new_candidate_id,
    new_digest_id,
    new_research_run_id,
)
from daily_digest.models.operations import DigestRecord
from daily_digest.models.story import StoryEvent
from daily_digest.models.weekly import WeeklyDigest
from daily_digest.shadow.outcome import (
    ArtifactRef,
    CollisionRecord,
    DigestOutcome,
    DomainRunOutcome,
    RunOutcome,
    VerdictOutcome,
)
from daily_digest.shadow.records import (
    Attempt,
    DomainRunRef,
    Outcome,
    RunKind,
    RunRecord,
    RunStatus,
    daily_run_id,
    daily_window,
    weekly_run_id,
    weekly_window,
)
from daily_digest.verification.mutations import apply_plans, plan_for
from tests.factories import make_candidate, make_source, make_verified

DOMAINS = tuple(MonitoringDomain)
SHA = "ab" * 32


def at(day: int, hour: int = 1) -> datetime:
    return datetime(2026, 10, day, hour, tzinfo=UTC)


def verified_in(day: int, seconds: int = 0, **overrides: Any) -> VerifiedEvent:
    """A verdict stamped inside the last hour of the window of the daily run on ``day``."""
    window = daily_window(date(2026, 10, day), timezone="Asia/Dubai")
    stamp = window.end - timedelta(hours=1) + timedelta(seconds=seconds)
    fields: dict[str, Any] = {"verified_at": stamp}
    candidate = overrides.pop("candidate", None) or make_candidate(
        candidate_id=new_candidate_id(),
        sources=(make_source(url=f"https://example.test/{new_candidate_id()}"),),
    )
    return make_verified(candidate=candidate, **(fields | overrides))


def tracked(day: int, seconds: int = 0, **overrides: Any) -> VerifiedEvent:
    """A NEW verdict worth tracking: applying its plan creates a story."""
    return verified_in(day, seconds, report_eligible=True, should_track=True, **overrides)


def untracked(day: int, seconds: int = 0, **overrides: Any) -> VerifiedEvent:
    """A reportable NEW verdict that is not worth tracking: its plan changes nothing."""
    return verified_in(day, seconds, report_eligible=True, should_track=False, **overrides)


def ref(domain: MonitoringDomain, research_run_id: str, preflight: str = "clear") -> DomainRunRef:
    return DomainRunRef.model_validate(
        {"domain": domain, "run_dir": f"runs/{research_run_id}", "preflight": preflight}
    )


def domain_outcome(
    ledger: StoryLedger | None,
    events: Sequence[VerifiedEvent],
    *,
    position: int,
    preflight: Literal["clear", "flagged", "blocked"] = "clear",
    canonical: bool = True,
    collisions: Sequence[CollisionRecord] = (),
) -> DomainRunOutcome:
    """One domain run's outcome. With a ledger, its verdicts' plans are really applied."""
    plans = tuple(plan_for(event) for event in events)
    applied = apply_plans(plans, tuple(events), ledger) if ledger is not None else ()
    verdicts = tuple(
        VerdictOutcome(
            event=event,
            plan=plan,
            applied_event_id=result.event_id,
            applied_milestone_id=result.milestone_id,
            event_date_filled=result.event_date_filled,
        )
        for event, plan, result in zip(events, plans, applied, strict=False)
    )
    research_run_id = new_research_run_id()
    return DomainRunOutcome(
        research_run_id=research_run_id,
        domain=DOMAINS[position],
        position=position,
        preflight=preflight,
        started_at=at(1),
        finished_at=at(1, 2),
        queries=3,
        search_results=9,
        unique_pages=7,
        candidates=len(events),
        groups=len(events),
        created=sum(1 for a in applied if a.created),
        updated=sum(1 for a in applied if a.event_id and not a.created),
        errors={"collection": 0, "extraction": 0, "verification": 0},
        usage={},
        collisions=tuple(collisions),
        artifact_dir=f"runs/{research_run_id}",
        verdicts=verdicts if canonical else (),
    )


def attempt(
    number: int = 1,
    *,
    outcome: Outcome = Outcome.COMPLETED,
    base: str | None = "0",
    refs: Sequence[DomainRunRef] = (),
    day: int = 1,
    **fields: Any,
) -> Attempt:
    return Attempt(
        number=number,
        started_at=at(day),
        finished_at=at(day, 2),
        outcome=outcome,
        base_commit=base,
        domain_runs=tuple(refs),
        **fields,
    )


def record(
    day: int = 1,
    *,
    status: RunStatus = RunStatus.COMPLETED,
    attempts: Sequence[Attempt] | None = None,
    refs: Sequence[DomainRunRef] = (),
    **fields: Any,
) -> RunRecord:
    """A daily run record; by default one attempt whose outcome matches ``status``."""
    run_date = date(2026, 10, day)
    if attempts is None:
        outcome = {
            RunStatus.COMPLETED: Outcome.COMPLETED,
            RunStatus.BLOCKED: Outcome.BLOCKED_COLLISION,
            RunStatus.FAILED: Outcome.FAILED_PIPELINE,
            RunStatus.ABANDONED: Outcome.COMPLETED,
        }[status]
        attempts = (attempt(outcome=outcome, refs=refs, day=day),)
    base: dict[str, Any] = {
        "run_id": daily_run_id(run_date, timezone="Asia/Dubai"),
        "kind": RunKind.DAILY,
        "timezone": "Asia/Dubai",
        "run_date": run_date,
        "status": status,
        "window": daily_window(run_date, timezone="Asia/Dubai"),
        "domain_runs": tuple(refs),
        "config_fingerprint": "f",
        "attempts": tuple(attempts),
    }
    return RunRecord(**(base | fields))


def low_news_digest(day: int = 1) -> DailyDigest:
    run_date = date(2026, 10, day)
    digest_id = new_digest_id()
    return DailyDigest(
        digest_id=digest_id,
        digest_date=run_date,
        window=daily_window(run_date, timezone="Asia/Dubai"),
        generated_at=at(day, 3),
        status=DigestStatus.LOW_NEWS,
        record=DigestRecord(
            digest_id=digest_id,
            digest_type=DigestType.DAILY,
            digest_date=run_date,
            generated_at=at(day, 3),
        ),
    )


def weekly_record(*, status: RunStatus = RunStatus.COMPLETED, number: int = 1) -> RunRecord:
    window = weekly_window(date(2026, 10, 4), timezone="Asia/Dubai", week_ends_on="sunday")
    return RunRecord(
        run_id=weekly_run_id(window),
        kind=RunKind.WEEKLY,
        timezone="Asia/Dubai",
        run_date=window.digest_date,
        status=status,
        window=window,
        config_fingerprint="f",
        attempts=(
            attempt(
                number,
                outcome=Outcome.COMPLETED
                if status is RunStatus.COMPLETED
                else Outcome.FAILED_PIPELINE,
                day=4,
            ),
        ),
    )


def weekly_digest(record: RunRecord) -> WeeklyDigest:
    assert record.window is not None
    digest_id = new_digest_id()
    return WeeklyDigest(
        digest_id=digest_id,
        window=record.window,
        period_start=date(2026, 9, 27),
        period_end=date(2026, 10, 4),
        generated_at=at(4, 3),
        status=DigestStatus.LOW_NEWS,
        record=DigestRecord(
            digest_id=digest_id,
            digest_type=DigestType.WEEKLY,
            digest_date=record.run_date,
            generated_at=at(4, 3),
        ),
    )


def artifact(path: str, **fields: Any) -> ArtifactRef:
    base: dict[str, Any] = {
        "kind": Path(path).stem,
        "relative_path": path,
        "sha256": SHA,
        "bytes": 10,
        "retention_class": "diagnostic",
    }
    return ArtifactRef(**(base | fields))


class Completed:
    """A COMPLETED daily: its record, its outcome and the stories before and after.

    Three domains: the first creates a story and also saw an untracked development, the
    second saw a stale one, the third a second creation (so verdict order matters).
    """

    def __init__(
        self, day: int = 1, *, committed: Sequence[StoryEvent] = (), base: str = "0"
    ) -> None:
        self.committed: dict[str, StoryEvent] = {s.event_id: s for s in committed}
        ledger = StoryLedger(MemoryLedgerBackend(self.committed))
        self.events = [
            [tracked(day, 0), untracked(day, 1)],
            [verified_in(day, 2, decision="STALE")],
            [tracked(day, 3)],
        ]
        self.domains = tuple(
            domain_outcome(ledger, events, position=position)
            for position, events in enumerate(self.events)
        )
        self.promoted: dict[str, StoryEvent] = {s.event_id: s for s in ledger.list_stories()}
        refs = tuple(ref(d.domain, d.research_run_id) for d in self.domains)
        self.record = record(day, refs=refs, attempts=(attempt(base=base, refs=refs, day=day),))
        self.digest = low_news_digest(day)
        self.outcome = RunOutcome(
            run_id=self.record.run_id,
            attempt_number=1,
            domain_runs=self.domains,
            digest=DigestOutcome(digest=self.digest, markdown_sha256=SHA),
            artifacts=(
                artifact(
                    f"{self.domains[0].artifact_dir}/results.jsonl",
                    research_run_id=self.domains[0].research_run_id,
                ),
                artifact(
                    f"digests/daily/2026-10-0{day}/{self.digest.digest_id}/daily_digest.md",
                    kind="digest_markdown",
                    retention_class="permanent",
                    digest_id=self.digest.digest_id,
                ),
            ),
        )
