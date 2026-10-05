"""The orchestrator hands a database store the facts it needs, and a file store nothing.

A store that ``wants_outcome`` receives a ``RunOutcome`` with every ``persist``. These tests
run the real orchestrator over a local store that merely records what it was handed, and
then feed that outcome to ``plan_persist`` - the pure half of the PostgreSQL store - so the
pipeline-to-rows path is proven here, in the default suite, without a server.
"""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from daily_digest.models.enums import MonitoringDomain
from daily_digest.providers.errors import ProviderAuthError
from daily_digest.shadow import orchestrator
from daily_digest.shadow.gitstate import LocalStateStore, write_layout
from daily_digest.shadow.orchestrator import DOMAIN_ORDER, run_daily, run_weekly
from daily_digest.shadow.outcome import RunOutcome
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.records import Outcome, RunStatus
from daily_digest.shadow.rows import PersistPlan, plan_persist
from tests.factories_shadow import Clock, World, capture_packets, context, dubai, local_state
from tests.test_collision_decisions import _blocked
from tests.test_shadow_orchestrator import (
    DAY1,
    gwc_construction,
    gwc_park,
    macro_forecast,
    msc_service,
    settle_week,
    world_with,
)

REPO = Path(__file__).resolve().parent.parent


class OutcomeRecordingStore(LocalStateStore):
    """A local store that asks for the outcome and keeps what it is given."""

    wants_outcome = True

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.handed: list[RunOutcome | None] = []

    def persist(
        self, message: str, *, base: str | None, outcome: RunOutcome | None = None
    ) -> str | None:
        self.handed.append(outcome)
        return None


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture
def clock() -> Clock:
    return Clock(dubai(DAY1))


@pytest.fixture
def canonical(tmp_path: Path) -> Path:
    path = tmp_path / "canonical" / "state" / "story_ledger.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture
def store(tmp_path: Path) -> OutcomeRecordingStore:
    write_layout(tmp_path / "shadow", branch="shadow-state")
    return OutcomeRecordingStore(tmp_path / "shadow")


def last(store: OutcomeRecordingStore) -> RunOutcome:
    outcome = store.handed[-1]
    assert outcome is not None
    return outcome


def planned(store: OutcomeRecordingStore, result: Any, *, completed: bool) -> PersistPlan:
    assert result.record is not None
    # A file store's ledger tokens are checksums; PostgreSQL's are version numbers.
    record = result.record.model_copy(
        update={"shadow_ledger_before": None, "shadow_ledger_after": None}
    )
    return plan_persist(
        records={record.run_id: record},
        decisions={},
        stored_attempts={},
        committed={},
        promoted={s.event_id: s for s in store.stories()} if completed else None,
        outcome=last(store),
    )


class TestOnlyAStoreThatAsksIsHandedAnOutcome:
    def test_a_file_store_is_handed_none(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        seen: list[Any] = []
        plain = local_state(tmp_path)
        real = plain.persist

        def spy(message: str, *, base: str | None, outcome: Any = None) -> str | None:
            seen.append(outcome)
            return real(message, base=base)

        monkeypatch.setattr(plain, "persist", spy)

        run_daily(context(registries, plain, clock, canonical), world.providers)

        assert seen == [None]


class TestACompletedDaily:
    def test_the_outcome_carries_every_domain_verdict_digest_and_file_and_becomes_rows(
        self,
        registries: Registries,
        store: OutcomeRecordingStore,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(
            registries,
            SHIPPING_MARITIME=[msc_service()],
            LOGISTICS=[gwc_park()],
            MACROECONOMICS_TRADE=[macro_forecast("imf", 3.4)],
        )
        capture_packets(monkeypatch, world)

        result = run_daily(context(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.COMPLETED and result.record is not None
        outcome = last(store)
        assert (outcome.run_id, outcome.attempt_number) == (result.run_id, 1)
        assert [(d.position, d.domain) for d in outcome.domain_runs] == list(
            enumerate(DOMAIN_ORDER)
        )
        # The outcome's domain runs are the record's own references.
        assert [(d.domain, d.artifact_dir, d.preflight) for d in outcome.domain_runs] == [
            (r.domain, r.run_dir, r.preflight) for r in result.record.domain_runs
        ]
        verdicts = [v for d in outcome.domain_runs for v in d.verdicts]
        applied = [v for v in verdicts if v.applied_event_id]
        stories = {s.event_id: s for s in store.stories()}
        assert len(applied) == len(stories) == 3
        for verdict in applied:
            story = stories[verdict.applied_event_id or ""]
            assert verdict.applied_milestone_id == story.milestones[0].milestone_id
        assert outcome.digest is not None and outcome.digest.digest.status.value == "PUBLISHED"
        kinds = {a.kind for a in outcome.artifacts}
        assert {"digest_json", "digest_markdown", "digest_input", "results"} <= kinds
        assert {a.retention_class for a in outcome.artifacts} == {"diagnostic", "permanent"}

        rows = planned(store, result, completed=True)
        assert len(rows.verdicts) == len(verdicts) and rows.ledger_changed
        assert len(rows.stories_created) == 3 and len(rows.domain_runs) == 7

    def test_a_later_day_extends_a_story_and_its_outcome_names_the_new_milestone(
        self,
        registries: Registries,
        store: OutcomeRecordingStore,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        context_ = context(registries, store, clock, canonical)
        run_daily(context_, world.providers)
        (story,) = store.stories()
        world.pages = {MonitoringDomain.LOGISTICS: [gwc_construction()]}
        clock.at(dubai(DAY1 + timedelta(days=1)))

        second = run_daily(context_, world.providers)

        assert second.outcome is Outcome.COMPLETED
        (update,) = [v for d in last(store).domain_runs for v in d.verdicts if v.applied_event_id]
        (after,) = store.stories()
        assert update.applied_event_id == story.event_id and len(after.milestones) == 2
        assert update.applied_milestone_id == after.milestones[1].milestone_id
        assert update.plan.action.value == "UPDATE"


class TestBlockedAndFailedDailies:
    def test_a_blocked_day_hands_over_control_state_and_no_canonical_facts(
        self,
        registries: Registries,
        store: OutcomeRecordingStore,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = _blocked(registries)
        capture_packets(monkeypatch, world)

        result = run_daily(context(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.BLOCKED_COLLISION
        outcome = last(store)
        assert outcome.digest is None
        assert all(not d.verdicts for d in outcome.domain_runs)
        (blocked,) = [d for d in outcome.domain_runs if d.preflight == "blocked"]
        assert [c.kind for c in blocked.collisions] == ["blocking"]
        assert (
            blocked.collisions[0].fingerprint
            == result.summary["collision"]["pairs"][0]["fingerprint"]
        )
        rows = planned(store, result, completed=False)
        assert rows.verdicts == () and rows.digests == () and not rows.ledger_changed

    def test_a_failed_day_hands_over_the_finished_domains_and_no_canonical_facts(
        self,
        registries: Registries,
        store: OutcomeRecordingStore,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        world.model_failures["daily_writer"] = ProviderAuthError("401")
        capture_packets(monkeypatch, world)

        result = run_daily(context(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_PROVIDER
        outcome = last(store)
        assert len(outcome.domain_runs) == 7  # the pipeline finished; only the writer failed
        assert outcome.digest is None and all(not d.verdicts for d in outcome.domain_runs)
        assert not [a for a in outcome.artifacts if a.digest_id]
        rows = planned(store, result, completed=False)
        assert rows.verdicts == () and rows.stories_created == ()


class TestAWeekly:
    def test_a_weekly_hands_over_its_digest_and_no_domain_runs(
        self,
        registries: Registries,
        store: OutcomeRecordingStore,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        ctx = context(registries, store, clock, canonical)
        settle_week(ctx, world, clock)

        result = run_weekly(ctx, world.providers)

        assert result.outcome is Outcome.COMPLETED and result.record is not None
        assert result.record.status is RunStatus.COMPLETED
        outcome = last(store)
        assert outcome.domain_runs == () and outcome.digest is not None
        assert {a.kind for a in outcome.artifacts} == {
            "digest_input",
            "digest_json",
            "digest_markdown",
        }

    def test_a_failed_weekly_hands_over_no_digest(
        self,
        registries: Registries,
        store: OutcomeRecordingStore,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        ctx = context(registries, store, clock, canonical)
        settle_week(
            ctx,
            world,
            clock,
            pages={DAY1 - timedelta(days=3): {MonitoringDomain.LOGISTICS: [gwc_park()]}},
        )
        world.model_failures["weekly_writer"] = ProviderAuthError("401")

        result = run_weekly(ctx, world.providers)

        assert result.outcome is Outcome.FAILED_PROVIDER
        outcome = last(store)
        assert outcome.digest is None and outcome.artifacts == ()


class TestAnOutcomeThatCannotBeAssembled:
    """An inconsistent pipeline result is refused by ``RunOutcome``; it must surface as the
    persistence failure it is, never as an exception out of the command. Nothing is saved or
    handed to the store, so nothing can become durable."""

    @staticmethod
    def refuse(*_: Any, **__: Any) -> Any:
        raise ValueError("a verdict has no applied plan")

    def test_a_daily_whose_outcome_cannot_be_built_is_a_persistence_failure_and_writes_nothing(
        self,
        registries: Registries,
        store: OutcomeRecordingStore,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        monkeypatch.setattr(orchestrator, "daily_outcome", self.refuse)

        result = run_daily(context(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert result.exit_code != 0
        assert "outcome could not be assembled" in result.message
        assert "a verdict has no applied plan" in result.message
        assert "nothing was recorded" in result.message
        assert store.handed == []  # persist was never reached
        assert store.records() == {}  # and the record was never saved

    def test_a_weekly_whose_outcome_cannot_be_built_is_a_persistence_failure_and_writes_nothing(
        self,
        registries: Registries,
        store: OutcomeRecordingStore,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        ctx = context(registries, store, clock, canonical)
        settle_week(ctx, world, clock)
        handed, records = len(store.handed), set(store.records())
        monkeypatch.setattr(orchestrator, "weekly_outcome", self.refuse)

        result = run_weekly(ctx, world.providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "outcome could not be assembled" in result.message
        assert len(store.handed) == handed
        assert set(store.records()) == records  # no weekly record was saved
        assert result.run_id not in store.records()

    def test_a_file_store_never_builds_an_outcome_so_the_failure_cannot_reach_it(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        monkeypatch.setattr(orchestrator, "daily_outcome", self.refuse)
        monkeypatch.setattr(orchestrator, "weekly_outcome", self.refuse)

        result = run_daily(
            context(registries, local_state(tmp_path), clock, canonical), world.providers
        )

        assert result.outcome is Outcome.COMPLETED
