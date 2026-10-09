"""The PostgreSQL runtime store, end to end against ``dailydigest_test`` (ADR-0031).

Everything here runs the real orchestrator over a ``PostgresRuntimeStore`` as the
**runtime role**, with scripted search pages and model answers (nothing reaches a
network), and then inspects the tables as the migration role. The questions are the ones the
design turns on: nothing is written until the one completion transaction, that transaction
is atomic and compare-and-swapped, a failed or blocked attempt writes no canonical state,
and a completed window costs nothing to ask for again.

``pytest -m postgres`` runs these; they touch only ``dailydigest_test``.
"""

import time
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from daily_digest.db.connection import Connection, connect
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.events import VerifiedEvent
from daily_digest.providers.errors import ProviderAuthError
from daily_digest.shadow import orchestrator
from daily_digest.shadow.gitstate import RuntimeBusyError, StatePersistenceError
from daily_digest.shadow.orchestrator import (
    ShadowContext,
    abandon,
    allow_distinct,
    run_daily,
    run_weekly,
)
from daily_digest.shadow.outcome import daily_outcome
from daily_digest.shadow.pipeline import DomainRun, Registries, load_registries, run_domain
from daily_digest.shadow.postgres import (
    ADVISORY_LOCK_KEY,
    PostgresRuntimeStore,
    StateConflictError,
)
from daily_digest.shadow.records import (
    CollisionDecision,
    Outcome,
    RunStatus,
    daily_run_id,
    week_days,
    weekly_window,
)
from tests.factories_shadow import Clock, World, capture_packets, context, dubai
from tests.postgres_support import APP_ROLE, app_dsn
from tests.test_collision_decisions import _blocked
from tests.test_shadow_orchestrator import (
    DAY1,
    WEEK_END,
    gwc_construction,
    gwc_park,
    macro_forecast,
    msc_service,
    settle_week,
    world_with,
)

pytestmark = pytest.mark.postgres

REPO = Path(__file__).resolve().parent.parent
DATA_TABLES = (
    "runs",
    "run_attempts",
    "domain_runs",
    "stories",
    "story_milestones",
    "story_sources",
    "verified_developments",
    "digests",
    "artifacts",
    "collision_decisions",
)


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
def database(clean_database: Connection) -> Connection:
    """The migration-role connection onto an emptied test database."""
    return clean_database


@pytest.fixture
def make_store(
    test_dsn: str, database: Connection, tmp_path: Path
) -> Iterator[Callable[..., PostgresRuntimeStore]]:
    """Stores as the runtime role; each is closed (and so releases the lock) after the test."""
    opened: list[PostgresRuntimeStore] = []

    def make(name: str = "shadow") -> PostgresRuntimeStore:
        store = PostgresRuntimeStore(app_dsn(test_dsn), tmp_path / name)
        opened.append(store)
        return store

    yield make
    for store in opened:
        store.close()


@pytest.fixture
def store(make_store: Callable[..., PostgresRuntimeStore]) -> PostgresRuntimeStore:
    return make_store()


def one(row: Any) -> Any:
    """The first column of a row that must exist."""
    assert row is not None
    return row[0]


def counts(db: Connection) -> dict[str, int]:
    return {
        table: int(one(db.execute(f"SELECT count(*) FROM dailydigest.{table}").fetchone()))
        for table in DATA_TABLES
    }


def versions(db: Connection) -> tuple[int, int]:
    row = db.execute("SELECT version, ledger_version FROM dailydigest.runtime_state").fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def make_pairs_waivable(db: Connection) -> None:
    """Rewrite the reasons a BLOCKED run stored for its refused pairs to those of a pair that
    is *not* a release-identity collision (what the earlier refuse-everything policy
    produced). The shadow policy now blocks only on hard collisions, which no decision can
    waive, so a waivable BLOCKED pair can no longer be produced by running: it is made by
    rewriting the record, the way an older run wrote it."""
    db.execute(
        "UPDATE dailydigest.domain_runs SET collisions = (SELECT jsonb_agg(jsonb_set(c, "
        "'{reasons}', '[\"same intelligence domain: x\", \"similar headline\"]'::jsonb)) "
        "FROM jsonb_array_elements(collisions) c) WHERE jsonb_array_length(collisions) > 0"
    )


def ctx(
    registries: Registries, store: PostgresRuntimeStore, clock: Clock, canonical: Path
) -> ShadowContext:
    return context(registries, store, clock, canonical)


def three_stories(registries: Registries) -> World:
    return world_with(
        registries,
        SHIPPING_MARITIME=[msc_service()],
        LOGISTICS=[gwc_park()],
        MACROECONOMICS_TRADE=[macro_forecast("imf", 3.4)],
    )


def capture_runs(monkeypatch: pytest.MonkeyPatch) -> list[DomainRun]:
    runs: list[DomainRun] = []
    real = run_domain

    def spy(*args: Any, **kwargs: Any) -> DomainRun:
        run = real(*args, **kwargs)
        runs.append(run)
        return run

    monkeypatch.setattr(orchestrator, "run_domain", spy)
    return runs


def never_providers() -> Any:
    raise AssertionError("a completed window must not create a provider")


class TestOneCompletedDay:
    """The completion transaction writes the whole logical outcome, once."""

    def test_every_canonical_table_is_written_and_the_version_and_ledger_version_move(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        runs = capture_runs(monkeypatch)
        assert versions(database) == (0, 0)

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.COMPLETED, result.message
        written = counts(database)
        verdicts = sum(len(run.verified) for run in runs)
        assert written == {
            "runs": 1,
            "run_attempts": 1,
            "domain_runs": 7,
            "stories": 3,
            "story_milestones": 3,
            "story_sources": 3,
            "verified_developments": verdicts,
            "digests": 1,
            "artifacts": written["artifacts"],
            "collision_decisions": 0,
        }
        assert verdicts >= 3 and written["artifacts"] > 7
        assert versions(database) == (1, 1)
        # Reading it back is the record the orchestrator wrote.
        assert store.records()[result.run_id] == result.record
        assert database.execute(
            "SELECT status, last_run_id FROM dailydigest.runs, dailydigest.runtime_state"
        ).fetchall() == [("COMPLETED", result.run_id)]

    def test_domain_runs_are_stored_in_the_order_they_ran(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)

        run_daily(ctx(registries, store, clock, canonical), world.providers)

        rows = database.execute(
            "SELECT position, domain FROM dailydigest.domain_runs ORDER BY position"
        ).fetchall()
        assert rows == [(i, str(d)) for i, d in enumerate(orchestrator.DOMAIN_ORDER)]

    def test_the_stories_are_exactly_the_ones_the_run_made_and_round_trip(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        first = make_store("first")
        result = run_daily(ctx(registries, first, clock, canonical), world.providers)
        assert result.outcome is Outcome.COMPLETED
        made = first.stories()
        first.close()

        # A fresh store, as a later command on another day would be.
        second = make_store("second")
        second.verify()

        assert len(made) == 3
        assert second.stories() == made
        assert second.ledger_version() == "1"

    def test_the_review_packet_is_written_to_an_attempt_scoped_path_and_indexed(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        path = f"shadow_runs/{result.run_id}/attempt-01/review.md"
        assert (store.root / path).is_file()
        row = database.execute(
            "SELECT kind, retention_class, attempt_number FROM dailydigest.artifacts "
            "WHERE relative_path = %s",
            (path,),
        ).fetchone()
        assert row == ("review", "standard", 1)
        # The digest's files are indexed against the digest, permanently.
        kinds = database.execute(
            "SELECT kind FROM dailydigest.artifacts WHERE digest_id IS NOT NULL ORDER BY kind"
        ).fetchall()
        assert kinds == [("digest_input",), ("digest_json",), ("digest_markdown",)]


class TestNothingIsWrittenUntilTheFinalTransaction:
    def test_the_working_copy_changes_memory_only(
        self, store: PostgresRuntimeStore, database: Connection, registries: Registries
    ) -> None:
        from tests.factories import make_story

        store.verify()
        store.stage_ledger()
        created = store.open_staged_ledger(registries.event_types).create_story(make_story())
        store.promote_staged_ledger()

        # Promoted means "intended for the commit", not written.
        assert store.stories() == (created,)
        assert store.ledger_version() == "1"  # the version the commit will give it
        assert counts(database)["stories"] == 0
        assert versions(database) == (0, 0)
        assert store.connection.info.transaction_status is psycopg.pq.TransactionStatus.IDLE

        store.discard_staged_ledger()
        assert counts(database)["stories"] == 0

    def test_a_run_that_fails_before_completing_leaves_the_stories_unchanged(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        world.model_failures["daily_writer"] = ProviderAuthError("401")
        capture_packets(monkeypatch, world)

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_PROVIDER
        assert counts(database)["stories"] == 0 and store.stories() == ()


class TestFailedAndBlockedAttemptsWriteNoCanonicalState:
    def assert_only_control_state(self, db: Connection, *, domain_runs: int) -> None:
        written = counts(db)
        assert written["runs"] == 1 and written["run_attempts"] == 1
        assert written["domain_runs"] == domain_runs
        for canonical in ("stories", "story_milestones", "story_sources"):
            assert written[canonical] == 0, canonical
        assert written["verified_developments"] == 0 and written["digests"] == 0
        # Control state moved the version; the ledger did not move.
        assert versions(db) == (1, 0)
        assert db.execute(
            "SELECT count(*) FROM dailydigest.artifacts WHERE digest_id IS NOT NULL"
        ).fetchone() == (0,)

    def test_a_failed_attempt_keeps_its_finished_domains_and_nothing_canonical(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        world.model_failures["daily_writer"] = ProviderAuthError("401")
        capture_packets(monkeypatch, world)
        runs = capture_runs(monkeypatch)

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_PROVIDER
        assert sum(len(r.verified) for r in runs) >= 3  # there were verdicts in memory...
        self.assert_only_control_state(database, domain_runs=7)  # ...and none were stored
        row = database.execute(
            "SELECT status FROM dailydigest.runs UNION ALL "
            "SELECT outcome FROM dailydigest.run_attempts"
        ).fetchall()
        assert row == [("FAILED",), ("FAILED_PROVIDER",)]
        assert store.records()[result.run_id] == result.record

    def test_a_blocked_attempt_keeps_the_pairs_a_person_decides_on_in_domain_runs(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = _blocked(registries)
        capture_packets(monkeypatch, world)

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.BLOCKED_COLLISION
        self.assert_only_control_state(database, domain_runs=7)
        (pair,) = result.summary["collision"]["pairs"]
        stored = database.execute(
            "SELECT domain, preflight, collisions FROM dailydigest.domain_runs "
            "WHERE preflight = 'blocked'"
        ).fetchall()
        assert [(d, p) for d, p, _ in stored] == [("MACROECONOMICS_TRADE", "blocked")]
        assert [(c["kind"], c["fingerprint"]) for c in stored[0][2]] == [
            ("blocking", pair["fingerprint"])
        ]
        # The stored summary does not carry the pairs; the record gets them back.
        stored_summary = database.execute("SELECT summary -> 'collision' FROM dailydigest.runs")
        assert "pairs" not in one(stored_summary.fetchone())
        assert store.records()[result.run_id].collision_pairs().keys() == {pair["fingerprint"]}
        assert store.records()[result.run_id] == result.record


class TestBlockedDecisionRetry:
    def blocked_run(
        self,
        registries: Registries,
        first: PostgresRuntimeStore,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> tuple[World, Any, str]:
        world = _blocked(registries)
        capture_packets(monkeypatch, world)
        blocked = run_daily(ctx(registries, first, clock, canonical), world.providers)
        assert blocked.outcome is Outcome.BLOCKED_COLLISION
        return world, blocked, blocked.summary["collision"]["pairs"][0]["fingerprint"]

    def blocked_day(
        self,
        registries: Registries,
        first: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> tuple[World, Any, str]:
        """A BLOCKED day whose pair a person has decided is two developments. Only a pair that
        is not a release-identity collision can be decided, so the stored pair is rewritten
        as one (see ``make_pairs_waivable``)."""
        world, blocked, fingerprint = self.blocked_run(
            registries, first, clock, canonical, monkeypatch
        )
        make_pairs_waivable(database)
        first.close()
        first = PostgresRuntimeStore(first._dsn, first.root)  # a fresh unit of work
        decided = allow_distinct(
            ctx(registries, first, clock, canonical),
            blocked.run_id,
            fingerprint=fingerprint,
            reviewer="operator",
            reason="reviewed in a test",
        )
        assert decided.outcome is Outcome.DECISION_RECORDED
        first.close()
        return world, blocked, fingerprint

    def test_a_decision_then_a_retry_applies_the_stories_exactly_once(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        first = make_store("one")
        world, blocked, _ = self.blocked_day(
            registries, first, database, clock, canonical, monkeypatch
        )
        assert versions(database) == (2, 0)  # the block, then the decision: both durable
        assert counts(database)["collision_decisions"] == 1
        assert counts(database)["stories"] == 0
        # The collision came from extraction variance, so the retry no longer has it.
        world.pages[MonitoringDomain.MACROECONOMICS_TRADE] = [macro_forecast("imf", 3.4)]
        runs = capture_runs(monkeypatch)

        # A later command, on a fresh store, sees the decision and completes the day.
        second = make_store("two")
        retried = run_daily(
            ctx(registries, second, clock, canonical), world.providers, retry_blocked=True
        )

        assert retried.outcome is Outcome.COMPLETED, retried.message
        assert retried.record is not None
        assert [a.number for a in retried.record.attempts] == [1, 2]
        written = counts(database)
        assert written["stories"] == 2 and written["story_milestones"] == 2  # exactly once
        assert written["run_attempts"] == 2 and written["domain_runs"] == 14
        assert versions(database) == (3, 3)
        # The completed retry's verdicts are the retry's; the blocked attempt's are not stored.
        assert written["verified_developments"] == sum(len(r.verified) for r in runs)
        attempts = database.execute(
            "SELECT DISTINCT d.attempt_number FROM dailydigest.verified_developments v "
            "JOIN dailydigest.domain_runs d USING (research_run_id)"
        ).fetchall()
        assert attempts == [(2,)]
        assert second.records()[blocked.run_id] == retried.record
        assert database.execute(
            "SELECT status FROM dailydigest.runs WHERE run_id = %s", (blocked.run_id,)
        ).fetchone() == ("COMPLETED",)

    def test_a_release_identity_pair_cannot_be_decided_and_an_old_decision_is_not_honoured(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # One release identity is one story (ADR-0024): no reviewer can allow two, so the
        # command refuses before anything is written, and the database's own backstop (a
        # unique index) is never what stops it.
        first = make_store("one")
        world, blocked, fingerprint = self.blocked_run(
            registries, first, clock, canonical, monkeypatch
        )
        tables, version = counts(database), versions(database)

        refused = allow_distinct(
            ctx(registries, first, clock, canonical),
            blocked.run_id,
            fingerprint=fingerprint,
            reviewer="operator",
            reason="reviewed in a test",
        )

        assert refused.outcome is Outcome.FAILED_CONFIG
        assert "hard release-identity collision" in refused.message
        assert counts(database) == tables and versions(database) == version
        first.close()

        # A decision recorded before the rule existed is stored, but the retry ignores it.
        pair = blocked.record.collision_pairs()[fingerprint]
        with make_store("old") as old:
            base = old.verify()
            old.save_decision(
                CollisionDecision(
                    fingerprint=fingerprint,
                    run_id=blocked.run_id,
                    reviewer="operator",
                    reason="before the rule",
                    decided_at=dubai(DAY1),
                    headlines=pair.headlines,
                    sources=pair.sources,
                    collision_reasons=pair.reasons,
                )
            )
            old.persist("decision", base=base)
        assert counts(database)["collision_decisions"] == 1
        version = versions(database)

        with make_store("two") as second:
            retried = run_daily(
                ctx(registries, second, clock, canonical), world.providers, retry_blocked=True
            )

        assert retried.outcome is Outcome.BLOCKED_COLLISION
        assert retried.summary["collision"]["waived"] == []
        assert counts(database)["stories"] == 0
        assert database.execute("SELECT status FROM dailydigest.runs").fetchone() == ("BLOCKED",)
        assert versions(database) == (version[0] + 1, version[1])  # only the blocked attempt


class TestAlreadyCompletedCostsNothing:
    def test_a_completed_window_creates_no_provider_and_writes_nothing(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        first = make_store("one")
        done = run_daily(ctx(registries, first, clock, canonical), world.providers)
        assert done.outcome is Outcome.COMPLETED
        first.close()
        tables, version = counts(database), versions(database)
        calls = (
            world.extraction_calls,
            world.verifier_calls,
            world.writer_calls,
            world.adjudicator_calls,
        )

        again = make_store("two")
        result = run_daily(ctx(registries, again, clock, canonical), never_providers)

        assert result.outcome is Outcome.ALREADY_COMPLETED
        assert result.exit_code == 0
        assert counts(database) == tables and versions(database) == version
        assert (
            world.extraction_calls,
            world.verifier_calls,
            world.writer_calls,
            world.adjudicator_calls,
        ) == calls
        assert again.stories() == first.stories()


def short_week(
    registries: Registries, clock: Clock
) -> tuple[World, dict[date, dict[MonitoringDomain, list[Any]]]]:
    world = World(registries=registries)
    start = week_days(weekly_window(WEEK_END, timezone="Asia/Dubai", week_ends_on="sunday"))[0]
    return world, {
        start: {MonitoringDomain.SHIPPING_MARITIME: [msc_service()]},
        start + timedelta(days=1): {MonitoringDomain.LOGISTICS: [gwc_park()]},
        start + timedelta(days=2): {MonitoringDomain.LOGISTICS: [gwc_construction()]},
    }


class TestTheVersionTrail:
    """``version`` moves with every durable outcome; ``ledger_version`` only with the stories."""

    def test_only_a_commit_that_changes_stories_moves_the_ledger_version(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        trail: list[tuple[int, int]] = []

        def day(day_number: int, pages: dict[MonitoringDomain, list[Any]]) -> Outcome:
            clock.at(dubai(DAY1 + timedelta(days=day_number)))
            world.pages = pages
            with make_store(f"day{day_number}") as fresh:
                result = run_daily(ctx(registries, fresh, clock, canonical), world.providers)
            trail.append(versions(database))
            return result.outcome

        assert day(0, {MonitoringDomain.LOGISTICS: [gwc_park()]}) is Outcome.COMPLETED
        assert day(1, {}) is Outcome.COMPLETED  # a quiet day: no story changes
        assert day(2, {MonitoringDomain.LOGISTICS: [gwc_construction()]}) is Outcome.COMPLETED
        world.model_failures["daily_writer"] = ProviderAuthError("401")
        assert day(3, {MonitoringDomain.LOGISTICS: [gwc_park()]}) is Outcome.FAILED_PROVIDER

        # (version, ledger_version): the ledger version is the last commit that changed stories.
        assert trail == [(1, 1), (2, 1), (3, 3), (4, 3)]
        assert counts(database)["stories"] == 1  # one story, created once, extended once
        assert counts(database)["story_milestones"] == 2

    def test_a_weekly_moves_the_version_and_never_the_ledger_version(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world, pages = short_week(registries, clock)
        capture_packets(monkeypatch, world)
        with make_store("week") as store:
            settle_week(ctx(registries, store, clock, canonical), world, clock, pages=pages)
        before = versions(database)
        assert before == (7, 3)  # seven days; the last to change a story was the third

        with make_store("weekly") as weekly_store:
            weekly = run_weekly(ctx(registries, weekly_store, clock, canonical), world.providers)

        assert weekly.outcome is Outcome.COMPLETED, weekly.message
        assert versions(database) == (before[0] + 1, before[1])
        assert weekly.record is not None
        assert weekly.record.shadow_ledger_before == weekly.record.shadow_ledger_after
        weekly_id = weekly.run_id
        assert database.execute(
            "SELECT count(*) FROM dailydigest.domain_runs WHERE run_id = %s", (weekly_id,)
        ).fetchone() == (0,)
        assert database.execute(
            "SELECT digest_type, status FROM dailydigest.digests WHERE run_id = %s", (weekly_id,)
        ).fetchall() == [("WEEKLY", "PUBLISHED")]


class TestProvenance:
    def test_each_verdict_names_the_story_and_milestone_it_applied(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        for day, pages in enumerate(
            [
                {MonitoringDomain.LOGISTICS: [gwc_park()]},
                {MonitoringDomain.LOGISTICS: [gwc_construction()]},
            ]
        ):
            clock.at(dubai(DAY1 + timedelta(days=day)))
            world.pages = pages
            with make_store(f"d{day}") as fresh:
                assert (
                    run_daily(ctx(registries, fresh, clock, canonical), world.providers).outcome
                    is Outcome.COMPLETED
                )

        rows = database.execute(
            """
            SELECT v.decision, v.plan_action, v.applied_event_id, m.event_id, m.decision,
                   m.recorded_at = v.verified_at, m.seq
            FROM dailydigest.verified_developments v
            JOIN dailydigest.story_milestones m ON m.milestone_id = v.applied_milestone_id
            ORDER BY v.verified_at
            """
        ).fetchall()
        # A CREATE then an UPDATE of the same story: the second milestone, not the first.
        assert [(r[0], r[1], r[6]) for r in rows] == [("NEW", "CREATE", 0), ("UPDATE", "UPDATE", 1)]
        for _, _, applied_story, milestone_story, _decision, same_time, _ in rows:
            assert applied_story == milestone_story and same_time is True
        assert [r[4] for r in rows] == ["NEW", "UPDATE"]
        assert counts(database)["story_milestones"] == len(rows)  # every milestone has a verdict

    def test_a_verdict_cannot_name_a_milestone_of_another_story(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        real = daily_outcome

        def mismatched(**kwargs: Any) -> Any:
            outcome = real(**kwargs)
            verdicts = [v for d in outcome.domain_runs for v in d.verdicts if v.applied_event_id]
            first, second = verdicts[0], verdicts[1]
            # Swap which milestone the first two verdicts claim: each is now another story's.
            swapped = first.model_copy(update={"applied_milestone_id": second.applied_milestone_id})
            runs = list(outcome.domain_runs)
            runs[0] = runs[0].model_copy(
                update={"verdicts": tuple(swapped if v is first else v for v in runs[0].verdicts)}
            )
            return outcome.model_copy(update={"domain_runs": tuple(runs)})

        monkeypatch.setattr(orchestrator, "daily_outcome", mismatched)

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "do not hold" in result.message or "milestone" in result.message
        assert counts(database) == {t: 0 for t in DATA_TABLES}
        assert versions(database) == (0, 0)


class TestOrderingMatchesTheFileStore:
    def test_verdicts_read_back_in_exactly_the_order_the_runs_produced_them(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        runs = capture_runs(monkeypatch)
        daily_ids: list[str] = []
        for day, pages in enumerate(
            [
                {
                    MonitoringDomain.SHIPPING_MARITIME: [msc_service()],
                    MonitoringDomain.LOGISTICS: [gwc_park()],
                    MonitoringDomain.MACROECONOMICS_TRADE: [macro_forecast("imf", 3.4)],
                },
                {MonitoringDomain.LOGISTICS: [gwc_construction()]},
            ]
        ):
            clock.at(dubai(DAY1 + timedelta(days=day)))
            world.pages = pages
            with make_store(f"d{day}") as fresh:
                run_daily(ctx(registries, fresh, clock, canonical), world.providers)
                daily_ids.append(daily_run_id(DAY1 + timedelta(days=day), timezone="Asia/Dubai"))

        produced: list[VerifiedEvent] = [e for run in runs for e in run.verified]
        with make_store("reader") as reader:
            reader.verify()
            records = reader.records()
            ordered = [records[i] for i in daily_ids]

            assert reader.verified_developments(ordered) == tuple(produced)
            # The caller's order is the run order: reversed days, reversed blocks.
            first_day = [e for run in runs[:7] for e in run.verified]
            second_day = [e for run in runs[7:] for e in run.verified]
            assert reader.verified_developments(list(reversed(ordered))) == tuple(
                second_day + first_day
            )
            assert reader.verified_developments([]) == ()


class TestWeeklyReadsOnlyCompletedDailies:
    def test_a_blocked_day_contributes_no_verdicts(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        world.pages = {MonitoringDomain.LOGISTICS: [gwc_park()]}
        with make_store("done") as done_store:
            done = run_daily(ctx(registries, done_store, clock, canonical), world.providers)
        clock.at(dubai(DAY1 + timedelta(days=1)))
        world.pages = _blocked(registries).pages
        with make_store("blocked") as blocked_store:
            blocked = run_daily(ctx(registries, blocked_store, clock, canonical), world.providers)
        assert (done.outcome, blocked.outcome) == (Outcome.COMPLETED, Outcome.BLOCKED_COLLISION)

        with make_store("reader") as reader:
            reader.verify()
            records = reader.records()
            read = reader.verified_developments([records[done.run_id], records[blocked.run_id]])

        assert records[blocked.run_id].status is RunStatus.BLOCKED
        assert len(read) == counts(database)["verified_developments"] == 1
        assert read[0].candidate.headline.startswith("Gulf Warehousing Company announces")


# ---------------------------------------------------------------------------
# The compare-and-swap and the atomicity of the final transaction
# ---------------------------------------------------------------------------


def failed_record(day: int = 1) -> Any:
    from tests.factories_outcome import record

    return record(day, status=RunStatus.FAILED)


class TestCompareAndSwap:
    def test_a_commit_that_lost_the_race_writes_nothing(
        self, store: PostgresRuntimeStore, database: Connection
    ) -> None:
        base = store.verify()
        store.save_record(failed_record())
        database.execute("UPDATE dailydigest.runtime_state SET version = version + 1")

        with pytest.raises(StateConflictError, match="moved from version 0 to 1"):
            store.persist("lost", base=base)

        assert counts(database) == {t: 0 for t in DATA_TABLES}
        assert versions(database) == (1, 0)  # the other commit stands

    def test_a_run_whose_state_moved_while_it_worked_is_refused_whole(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        moved: list[bool] = []

        def providers() -> Any:
            if not moved:  # a commit that did not take the lock, while the pipeline works
                database.execute("UPDATE dailydigest.runtime_state SET version = version + 1")
                moved.append(True)
            return world.providers()

        result = run_daily(ctx(registries, store, clock, canonical), providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "moved from version 0 to 1" in result.message
        assert counts(database) == {t: 0 for t in DATA_TABLES}
        assert versions(database) == (1, 0)

    def test_persist_needs_the_lock_the_base_it_was_given_and_something_to_write(
        self, store: PostgresRuntimeStore, database: Connection
    ) -> None:
        with pytest.raises(StatePersistenceError, match="needs verify"):
            store.persist("m", base="0")

        base = store.verify()
        with pytest.raises(StatePersistenceError, match="but verify returned 0"):
            store.persist("m", base="7")
        with pytest.raises(StatePersistenceError, match="not a PostgreSQL runtime version"):
            store.persist("m", base="abc")
        # Nothing saved: nothing is durable, so there is no new version.
        assert store.persist("m", base=base) == "0"
        assert versions(database) == (0, 0)

    def test_the_new_version_is_returned_and_reads_back_after_the_commit(
        self, store: PostgresRuntimeStore, database: Connection
    ) -> None:
        base = store.verify()
        record = failed_record()
        store.save_record(record)

        assert store.persist("m", base=base) == "1"

        assert versions(database) == (1, 0)
        assert store.records() == {record.run_id: record}
        assert store.ledger_version() == "0"
        # The unit of work continues on top of the new version.
        store.save_record(failed_record(2))
        assert store.persist("m", base="1") == "2"


class TestTheFinalTransactionIsAtomic:
    def test_a_failure_after_every_row_was_written_rolls_back_all_of_them(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        real = PostgresRuntimeStore._apply

        def write_then_fail(self: PostgresRuntimeStore, conn: Connection, plan: Any) -> None:
            real(self, conn, plan)
            assert plan.stories_created and plan.verdicts and plan.digests  # it was all there
            raise psycopg.errors.QueryCanceled("the transaction dies after its last insert")

        monkeypatch.setattr(PostgresRuntimeStore, "_apply", write_then_fail)

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "dies after its last insert" in result.message
        assert counts(database) == {t: 0 for t in DATA_TABLES}
        assert versions(database) == (0, 0)  # not even the version moved

    def test_a_row_the_database_refuses_late_rolls_back_the_earlier_ones(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        # Another run already indexed the path this run's review will use: the last insert fails.
        run_id = daily_run_id(DAY1, timezone="Asia/Dubai")
        other = daily_run_id(date(2020, 1, 2), timezone="Asia/Dubai")
        database.execute(
            "INSERT INTO dailydigest.runs (run_id, kind, mode, timezone, run_date, window_start, "
            "window_end, status, config_fingerprint) VALUES (%s, 'daily', 'shadow', "
            "'Asia/Dubai', '2020-01-02', '2020-01-01 00:00+04', '2020-01-02 00:00+04', "
            "'FAILED', 'f')",
            (other,),
        )
        database.execute(
            "INSERT INTO dailydigest.run_attempts (run_id, number, started_at, finished_at, "
            "outcome) VALUES (%s, 1, now(), now(), 'FAILED_PIPELINE')",
            (other,),
        )
        database.execute(
            "INSERT INTO dailydigest.artifacts (run_id, attempt_number, kind, relative_path, "
            "sha256, bytes, retention_class) VALUES (%s, 1, 'review', %s, %s, 1, 'standard')",
            (other, f"shadow_runs/{run_id}/attempt-01/review.md", "0" * 64),
        )
        before = counts(database)

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "artifacts_path_key" in result.message
        assert counts(database) == before  # the run, its stories, verdicts and digest: none stay
        assert versions(database) == (0, 0)

    def test_nothing_of_a_completion_is_visible_to_anyone_until_it_commits_all_at_once(
        self,
        registries: Registries,
        test_dsn: str,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        real = PostgresRuntimeStore._apply
        during: list[dict[str, int]] = []

        def write_and_look(self: PostgresRuntimeStore, conn: Connection, plan: Any) -> None:
            real(self, conn, plan)
            with connect(app_dsn(test_dsn)) as reader:  # an independent session, mid-transaction
                everything = counts(reader)
                during.append(
                    {
                        t: everything[t]
                        for t in ("runs", "digests", "verified_developments", "stories")
                    }
                )
                during.append({"version": versions(reader)[0]})

        monkeypatch.setattr(PostgresRuntimeStore, "_apply", write_and_look)

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.COMPLETED
        assert during == [
            {"runs": 0, "digests": 0, "verified_developments": 0, "stories": 0},
            {"version": 0},
        ]
        # After the commit the run, its digest, its verdicts and its stories are all there.
        written = counts(database)
        assert written["runs"] == written["digests"] == 1
        assert written["verified_developments"] > 0 and written["stories"] == 3
        status = database.execute(
            "SELECT r.status, "
            "(SELECT count(*) FROM dailydigest.digests d WHERE d.run_id = r.run_id) "
            "FROM dailydigest.runs r"
        ).fetchall()
        assert status == [("COMPLETED", 1)]

    def test_a_completed_run_without_its_digest_is_refused_before_the_database(
        self, store: PostgresRuntimeStore, database: Connection
    ) -> None:
        from tests.factories_outcome import Completed

        done = Completed()
        base = store.verify()
        store.save_record(done.record)

        with pytest.raises(StatePersistenceError, match="persisted with its outcome"):
            store.persist("m", base=base)
        with pytest.raises(StatePersistenceError, match="stored with its digest"):
            store.persist("m", base=base, outcome=done.outcome.model_copy(update={"digest": None}))

        assert counts(database) == {t: 0 for t in DATA_TABLES}


# ---------------------------------------------------------------------------
# The advisory lock
# ---------------------------------------------------------------------------


def held_locks(db: Connection, pid: int) -> list[tuple[int, int]]:
    rows = db.execute(
        "SELECT classid::bigint, objid::bigint FROM pg_locks "
        "WHERE locktype = 'advisory' AND granted AND pid = %s",
        (pid,),
    ).fetchall()
    return [(int(a), int(b)) for a, b in rows]


class TestTheAdvisoryLock:
    def test_the_lock_is_one_documented_key_held_by_the_stores_session(
        self, store: PostgresRuntimeStore, database: Connection
    ) -> None:
        assert ADVISORY_LOCK_KEY == 0x444452756E74696D  # "DDRuntim"
        assert not store.locked

        store.verify()

        assert store.locked
        classid, objid = held_locks(database, store.connection.info.backend_pid)[0]
        assert (classid << 32) | objid == ADVISORY_LOCK_KEY

    def test_a_second_state_changing_command_is_refused_while_the_first_holds_it(
        self, make_store: Callable[..., PostgresRuntimeStore]
    ) -> None:
        first, second = make_store("a"), make_store("b")
        first.verify()

        with pytest.raises(RuntimeBusyError, match="holds the runtime lock"):
            second.verify()

        assert not second.locked
        first.close()
        second.verify()  # released with the first command: the next one runs
        assert second.locked

    def test_a_busy_command_creates_no_provider_and_writes_nothing(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
    ) -> None:
        holder = make_store("holder")
        holder.verify()
        waiting = make_store("waiting")

        result = run_daily(ctx(registries, waiting, clock, canonical), never_providers)

        assert result.outcome is Outcome.RUNTIME_BUSY and result.exit_code == 9
        assert "holds the runtime lock" in result.message and "runtime busy" in result.message
        assert counts(database) == {t: 0 for t in DATA_TABLES} and versions(database) == (0, 0)

    def test_taking_it_twice_needs_only_one_release(
        self, make_store: Callable[..., PostgresRuntimeStore]
    ) -> None:
        first, second = make_store("a"), make_store("b")
        first.verify()
        first.verify()  # the same session asks again: it must not stack a second hold

        first.close()

        second.verify()

    def test_a_lost_connection_releases_the_lock_and_voids_the_unit_of_work(
        self,
        test_dsn: str,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
    ) -> None:
        lost, next_command = make_store("lost"), make_store("next")
        lost.verify()
        lost.save_record(failed_record())
        with connect(app_dsn(test_dsn)) as killer:
            killer.execute("SELECT pg_terminate_backend(%s)", (lost.connection.info.backend_pid,))

        deadline = time.monotonic() + 10
        while True:
            try:
                next_command.verify()
                break
            except RuntimeBusyError:
                assert time.monotonic() < deadline, "the lock was not released"
                time.sleep(0.05)

        # The command that lost its lock cannot write, and does not reconnect to try.
        with pytest.raises(StatePersistenceError):
            lost.persist("late", base="0")
        assert counts(database) == {t: 0 for t in DATA_TABLES}
        lost.close()  # the release fails (the session is gone) and is only logged

    def test_a_connection_that_held_the_lock_is_never_reopened(
        self, make_store: Callable[..., PostgresRuntimeStore]
    ) -> None:
        store = make_store("a")
        store.verify()
        store.connection.close()

        with pytest.raises(StatePersistenceError, match="holding the runtime lock was lost"):
            store.verify()
        with pytest.raises(StatePersistenceError, match="holding the runtime lock was lost"):
            store.adjudication_cache().get("dfp_" + "b" * 32, "luna", "p1")

    def test_closing_a_store_whose_session_is_already_gone_only_logs_it(
        self, test_dsn: str, make_store: Callable[..., PostgresRuntimeStore]
    ) -> None:
        gone, next_command = make_store("gone"), make_store("next")
        gone.verify()
        with connect(app_dsn(test_dsn)) as killer:
            killer.execute("SELECT pg_terminate_backend(%s)", (gone.connection.info.backend_pid,))

        gone.close()  # the unlock cannot reach a session that is gone

        assert not gone.locked
        deadline = time.monotonic() + 10
        while not next_command.locked:
            try:
                next_command.verify()
            except RuntimeBusyError:
                assert time.monotonic() < deadline, "the lock was not released"
                time.sleep(0.05)

    def test_closing_releases_the_lock_and_closing_twice_is_harmless(
        self, make_store: Callable[..., PostgresRuntimeStore]
    ) -> None:
        first, second = make_store("a"), make_store("b")
        first.verify()

        first.close()
        first.close()

        assert not first.locked
        second.verify()

    def test_no_transaction_is_open_while_providers_work_and_the_lock_is_held(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from tests.factories_shadow import ScriptedModel, ScriptedSearch

        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        seen: list[tuple[Any, int]] = []

        def watch(original: Callable[..., Any]) -> Callable[..., Any]:
            def spy(*args: Any, **kwargs: Any) -> Any:
                conn = store.connection
                seen.append(
                    (conn.info.transaction_status, len(held_locks(database, conn.info.backend_pid)))
                )
                return original(*args, **kwargs)

            return spy

        monkeypatch.setattr(ScriptedSearch, "search", watch(ScriptedSearch.search))
        monkeypatch.setattr(ScriptedModel, "generate", watch(ScriptedModel.generate))

        result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.COMPLETED
        assert len(seen) > 20  # searches, extractions, verifications and the writer
        assert {status for status, _ in seen} == {psycopg.pq.TransactionStatus.IDLE}
        assert {held for _, held in seen} == {1}
        assert store.connection.info.transaction_status is psycopg.pq.TransactionStatus.IDLE


# ---------------------------------------------------------------------------
# The duplicate-adjudication cache
# ---------------------------------------------------------------------------


def decision(**changes: Any) -> Any:
    from daily_digest.models.verification import DuplicateAdjudication

    fields: dict[str, Any] = {
        "fingerprint": "dfp_" + "b" * 32,
        "verdict": "SAME_DEVELOPMENT",
        "reason": "same",
        "group_ids": ("grp_a", "grp_b"),
        "headlines": ("a", "b"),
        "urls": (("https://a.example/",), ("https://b.example/",)),
        "signals": ("shared entity",),
        "model": "luna",
        "prompt_sha256": "p1",
        "input_tokens": 12,
        "output_tokens": 3,
    }
    return DuplicateAdjudication.model_validate(fields | changes)


class TestTheAdjudicationCache:
    def test_a_hit_needs_the_same_fingerprint_model_and_prompt(
        self, store: PostgresRuntimeStore
    ) -> None:
        cache = store.adjudication_cache()
        stored = decision()

        cache.put(stored)

        assert cache.get(stored.fingerprint, "luna", "p1") == stored
        assert cache.get(stored.fingerprint, "other-model", "p1") is None
        assert cache.get(stored.fingerprint, "luna", "other-prompt") is None
        assert cache.get("dfp_" + "c" * 32, "luna", "p1") is None

    def test_a_decision_is_kept_once_and_never_overwritten(
        self, store: PostgresRuntimeStore, database: Connection
    ) -> None:
        cache = store.adjudication_cache()
        cache.put(decision(verdict="SAME_DEVELOPMENT", reason="first"))
        cache.put(decision(verdict="DIFFERENT_DEVELOPMENT", reason="second"))  # same key
        cache.put(decision(prompt_sha256="p2", verdict="UNCERTAIN", reason="other prompt"))

        kept = database.execute(
            "SELECT prompt_sha256, verdict, reason FROM dailydigest.duplicate_adjudications "
            "ORDER BY prompt_sha256"
        ).fetchall()

        assert kept == [
            ("p1", "SAME_DEVELOPMENT", "first"),
            ("p2", "UNCERTAIN", "other prompt"),
        ]

    def test_going_back_to_an_earlier_model_reuses_its_decision(
        self, store: PostgresRuntimeStore
    ) -> None:
        # The deliberate difference from the one-file-per-fingerprint cache, which would
        # have overwritten the first model's decision with the second's.
        cache = store.adjudication_cache()
        first = decision(model="luna", reason="from luna")
        cache.put(first)
        cache.put(decision(model="other", reason="from other"))

        assert cache.get(first.fingerprint, "luna", "p1") == first
        assert cache.get(first.fingerprint, "other", "p1") is not None

    def test_an_error_is_never_cached(
        self, store: PostgresRuntimeStore, database: Connection
    ) -> None:
        store.adjudication_cache().put(decision(error="ProviderError: down", verdict="UNCERTAIN"))

        assert database.execute(
            "SELECT count(*) FROM dailydigest.duplicate_adjudications"
        ).fetchone() == (0,)

    def test_a_decision_is_kept_at_once_even_when_the_run_that_made_it_fails(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        first = make_store("one")
        first.adjudication_cache().put(decision())
        world.model_failures["daily_writer"] = ProviderAuthError("401")

        result = run_daily(ctx(registries, first, clock, canonical), world.providers)
        first.close()

        assert result.outcome is Outcome.FAILED_PROVIDER
        # The run left no canonical state, and the cache decision outlives it.
        assert counts(database)["stories"] == 0
        assert make_store("two").adjudication_cache().get("dfp_" + "b" * 32, "luna", "p1")

    def test_cache_statements_leave_no_transaction_open(self, store: PostgresRuntimeStore) -> None:
        store.verify()
        cache = store.adjudication_cache()

        cache.put(decision())
        cache.get("dfp_" + "b" * 32, "luna", "p1")

        assert store.connection.info.transaction_status is psycopg.pq.TransactionStatus.IDLE


# ---------------------------------------------------------------------------
# The runtime role, and the database it needs
# ---------------------------------------------------------------------------


class TestTheRuntimeRole:
    def test_it_runs_all_the_dml_it_needs_and_none_of_the_ddl(
        self, store: PostgresRuntimeStore
    ) -> None:
        conn = store.connection
        assert conn.execute("SELECT current_user").fetchone() == (APP_ROLE,)

        for statement in (
            "CREATE TABLE dailydigest.extra (id int)",
            "ALTER TABLE dailydigest.runs ADD COLUMN extra int",
            "DROP TABLE dailydigest.runs",
            "TRUNCATE dailydigest.stories",
            "DELETE FROM dailydigest.runs",
            "DELETE FROM dailydigest.duplicate_adjudications",
            "UPDATE dailydigest.duplicate_adjudications SET reason = 'x'",
            "UPDATE dailydigest.verified_developments SET headline = 'x'",
            "INSERT INTO dailydigest.schema_migrations VALUES ('9999', 'x', 'y')",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
            assert conn.info.transaction_status is psycopg.pq.TransactionStatus.IDLE


class TestTheDatabaseIsChecked:
    def test_a_database_behind_the_code_is_refused_and_its_connection_not_kept(
        self, store: PostgresRuntimeStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from daily_digest.db.runner import MigrationStatus, discover

        monkeypatch.setattr(
            "daily_digest.shadow.postgres.status",
            lambda conn: MigrationStatus(applied=(), pending=discover()),
        )

        with pytest.raises(
            StatePersistenceError, match=rf"{len(discover())} migration\(s\) behind"
        ):
            store.verify()

        assert not store.locked

    def test_a_database_ahead_of_the_code_is_a_persistence_error(
        self, store: PostgresRuntimeStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from daily_digest.db.runner import MigrationError

        def ahead(conn: Connection) -> None:
            raise MigrationError("the database is ahead of the code")

        monkeypatch.setattr("daily_digest.shadow.postgres.status", ahead)

        with pytest.raises(StatePersistenceError, match="ahead of the code"):
            store.verify()

    def test_stored_state_this_code_cannot_read_is_a_persistence_error_not_a_crash(
        self, store: PostgresRuntimeStore, database: Connection
    ) -> None:
        database.execute(
            "INSERT INTO dailydigest.runs (run_id, kind, mode, timezone, run_date, window_start, "
            "window_end, status, config_fingerprint) VALUES ('not-a-shadow-run', 'daily', "
            "'shadow', 'Asia/Dubai', '2020-01-02', '2020-01-01 00:00+04', "
            "'2020-01-02 00:00+04', 'FAILED', 'f')"
        )

        with pytest.raises(StatePersistenceError, match="cannot read"):
            store.verify()

        assert store.locked  # the lock was taken; closing the store releases it

    def test_an_unreachable_database_is_a_persistence_error(self, tmp_path: Path) -> None:
        store = PostgresRuntimeStore(
            "postgresql://dailydigest_app@127.0.0.1:1/dailydigest_test", tmp_path
        )

        with pytest.raises(StatePersistenceError, match="could not connect"):
            store.verify()

        store.close()


# ---------------------------------------------------------------------------
# Operator commands, and equivalence with the file stores
# ---------------------------------------------------------------------------


class TestMisuse:
    def test_a_review_needs_an_attempt_to_belong_to(self, store: PostgresRuntimeStore) -> None:
        from tests.factories_outcome import record

        no_attempts = record(status=RunStatus.FAILED).model_copy(update={"attempts": ()})

        with pytest.raises(StatePersistenceError, match="has no attempt to review"):
            store.save_record(no_attempts, review="# review")

    def test_the_ledger_is_staged_before_it_is_opened(
        self, store: PostgresRuntimeStore, registries: Registries
    ) -> None:
        with pytest.raises(StatePersistenceError, match="stage the ledger"):
            store.open_staged_ledger(registries.event_types)

    def test_promoting_with_nothing_staged_promotes_nothing(
        self, store: PostgresRuntimeStore
    ) -> None:
        store.promote_staged_ledger()

        assert store.stories() == () and store.ledger_version() == "0"

    def test_a_commit_that_cannot_reload_still_succeeded_and_reads_afresh_later(
        self,
        store: PostgresRuntimeStore,
        database: Connection,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        base = store.verify()
        record = failed_record()
        store.save_record(record)
        real = PostgresRuntimeStore._load
        calls: list[int] = []

        def flaky(self: PostgresRuntimeStore) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise StatePersistenceError("the reload hiccuped")
            return real(self)

        monkeypatch.setattr(PostgresRuntimeStore, "_load", flaky)

        assert store.persist("m", base=base) == "1"

        assert versions(database) == (1, 0)
        assert store.records() == {record.run_id: record}  # loaded afresh on the next read


class TestOperatorCommands:
    def test_a_story_that_vanished_under_a_run_refuses_the_whole_commit(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        world.pages = {MonitoringDomain.LOGISTICS: [gwc_park()]}
        with make_store("one") as first:
            run_daily(ctx(registries, first, clock, canonical), world.providers)
        clock.at(dubai(DAY1 + timedelta(days=1)))
        world.pages = {MonitoringDomain.LOGISTICS: [gwc_construction()]}
        before = counts(database)

        def providers() -> Any:
            # Without the version moving, the story is removed from under the run.
            for table in ("verified_developments", "story_milestones", "story_sources", "stories"):
                database.execute(f"DELETE FROM dailydigest.{table}")
            return world.providers()

        with make_store("two") as second:
            result = run_daily(ctx(registries, second, clock, canonical), providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "is no longer stored" in result.message
        assert counts(database)["run_attempts"] == before["run_attempts"]  # nothing was added
        assert versions(database) == (1, 1)

    def test_abandoning_a_day_that_never_ran_is_a_run_with_no_attempts(
        self,
        registries: Registries,
        store: PostgresRuntimeStore,
        database: Connection,
        clock: Clock,
        canonical: Path,
    ) -> None:
        run_id = daily_run_id(DAY1 - timedelta(days=1), timezone="Asia/Dubai")

        result = abandon(ctx(registries, store, clock, canonical), run_id, reason="provider outage")

        assert result.outcome is Outcome.ABANDONED
        assert database.execute("SELECT status, resolution FROM dailydigest.runs").fetchall() == [
            ("ABANDONED", "provider outage")
        ]
        assert counts(database)["run_attempts"] == 0
        assert versions(database) == (1, 0)
        assert store.records()[run_id] == result.record


class TestTheSameRunsGiveTheSameStateOnEveryStore:
    """The local file store and PostgreSQL run three scripted days and a rerun (no blocked day,
    retry or Weekly) and agree on everything a later run or a report reads: outcomes, records,
    stories, and the verdicts in order."""

    @staticmethod
    def play(
        registries: Registries,
        store: Any,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> dict[str, Any]:
        clock = Clock(dubai(DAY1))
        world = World(registries=registries)
        capture_packets(monkeypatch, world)
        days: tuple[dict[MonitoringDomain, list[Any]], ...] = (
            {
                MonitoringDomain.SHIPPING_MARITIME: [msc_service()],
                MonitoringDomain.LOGISTICS: [gwc_park()],
                MonitoringDomain.MACROECONOMICS_TRADE: [macro_forecast("imf", 3.4)],
            },
            {MonitoringDomain.LOGISTICS: [gwc_construction()]},
            {},
        )
        context_ = ctx(registries, store, clock, canonical)
        outcomes: list[Any] = []
        for number, pages in enumerate(days):
            clock.at(dubai(DAY1 + timedelta(days=number)))
            world.pages = pages
            result = run_daily(context_, world.providers)
            keep = ("verdicts", "plans", "ledger_created", "ledger_updated", "reportable")
            outcomes.append(
                (
                    str(result.outcome),
                    result.exit_code,
                    {k: result.summary[k] for k in keep},
                    result.summary["daily"]["status"],
                )
            )
        # An ALREADY_COMPLETED rerun is the same no-op everywhere.
        again = run_daily(context_, never_providers)
        records = store.records()
        completed = [r for r in records.values() if r.status is RunStatus.COMPLETED]
        completed.sort(key=lambda r: r.run_date)
        verdicts = store.verified_developments(completed)
        return {
            "outcomes": outcomes,
            "rerun": str(again.outcome),
            "records": [
                (
                    r.run_id,
                    str(r.status),
                    [
                        (str(a.outcome), a.number, [str(d.domain) for d in a.domain_runs])
                        for a in r.attempts
                    ],
                    [(str(d.domain), d.preflight) for d in r.domain_runs],
                    r.digest_dir is not None,
                )
                for r in completed
            ],
            "stories": sorted(
                (
                    s.canonical_title,
                    s.event_type,
                    str(s.current_status),
                    s.event_date,
                    [str(m.decision) for m in s.milestones],
                    len(s.sources),
                )
                for s in store.stories()
            ),
            "verdicts": [
                (e.candidate.headline, str(e.decision), e.report_eligible) for e in verdicts
            ],
        }

    def test_two_days_and_a_rerun_agree(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        tmp_path: Path,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from tests.factories_shadow import local_state

        local = self.play(registries, local_state(tmp_path), canonical, monkeypatch)
        postgres = self.play(registries, make_store("postgres"), canonical, monkeypatch)

        assert local["rerun"] == postgres["rerun"] == "ALREADY_COMPLETED"
        assert [o[0] for o in local["outcomes"]] == ["COMPLETED"] * 3
        assert local["verdicts"] and len(local["stories"]) == 3
        for key in ("outcomes", "stories", "verdicts"):
            assert postgres[key] == local[key], key
        # Run ids carry the day, so they match; the directories they name differ by uuid.
        assert [r[:2] for r in postgres["records"]] == [r[:2] for r in local["records"]]
        assert postgres["records"] == local["records"]


# ---------------------------------------------------------------------------
# Failures through the real orchestrator
# ---------------------------------------------------------------------------


class TestAnOutcomeThatCannotBeBuilt:
    """The facts a PostgreSQL commit needs are assembled before anything is saved. When they
    cannot be, the command reports a persistence failure; nothing is durable, and closing
    the store releases the lock like any other end of a command."""

    @staticmethod
    def refuse(*_: Any, **__: Any) -> Any:
        raise ValueError("a verdict has no applied plan")

    def test_a_daily_writes_nothing_and_releases_the_lock(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        monkeypatch.setattr(orchestrator, "daily_outcome", self.refuse)

        with make_store("broken") as broken:
            result = run_daily(ctx(registries, broken, clock, canonical), world.providers)
            assert broken.locked  # held to the end of the command

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "outcome could not be assembled" in result.message
        assert counts(database) == {t: 0 for t in DATA_TABLES}  # no story, verdict or digest
        assert versions(database) == (0, 0)
        assert not broken.locked
        monkeypatch.undo()
        capture_packets(monkeypatch, world)
        with make_store("next") as next_command:
            assert next_command.verify() == "0"  # the lock was released, so no RuntimeBusyError
            assert (
                run_daily(ctx(registries, next_command, clock, canonical), world.providers).outcome
                is Outcome.COMPLETED
            )
        assert versions(database) == (1, 1)

    def test_a_weekly_writes_nothing_and_releases_the_lock(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world, pages = short_week(registries, clock)
        capture_packets(monkeypatch, world)
        with make_store("week") as week:
            settle_week(ctx(registries, week, clock, canonical), world, clock, pages=pages)
        tables, version = counts(database), versions(database)
        monkeypatch.setattr(orchestrator, "weekly_outcome", self.refuse)

        with make_store("weekly") as weekly_store:
            result = run_weekly(ctx(registries, weekly_store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "outcome could not be assembled" in result.message
        assert counts(database) == tables and versions(database) == version
        assert database.execute(
            "SELECT count(*) FROM dailydigest.runs WHERE kind = 'weekly'"
        ).fetchone() == (0,)
        with make_store("next") as next_command:
            assert next_command.verify() == str(version[0])


class TestALockLostWhileProvidersWork:
    def test_the_run_fails_safely_writes_nothing_and_the_next_command_completes_the_day(
        self,
        registries: Registries,
        test_dsn: str,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from tests.factories_shadow import ScriptedSearch

        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        lost = make_store("lost")
        killed: list[int] = []
        real_search = ScriptedSearch.search

        def kill_then_search(self: Any, *args: Any, **kwargs: Any) -> Any:
            if not killed:  # the first search: provider work has begun and the lock is held
                pid = lost.connection.info.backend_pid
                assert held_locks(database, pid) != []
                with connect(app_dsn(test_dsn)) as killer:
                    killer.execute("SELECT pg_terminate_backend(%s)", (pid,))
                killed.append(pid)
            return real_search(self, *args, **kwargs)

        monkeypatch.setattr(ScriptedSearch, "search", kill_then_search)

        result = run_daily(ctx(registries, lost, clock, canonical), world.providers)

        assert killed
        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert result.exit_code != 0
        assert counts(database) == {t: 0 for t in DATA_TABLES}  # nothing canonical, no run
        assert versions(database) == (0, 0)
        # The store that lost the lock does not reconnect, to persist or to anything else.
        assert lost.locked
        with pytest.raises(StatePersistenceError, match="holding the runtime lock was lost"):
            lost.connection  # noqa: B018 - the property is the reconnection point
        assert database.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'daily-digest-runtime'"
            " AND pid <> %s AND usename = %s",
            (killed[0], APP_ROLE),
        ).fetchone() == (0,)

        # A fresh command takes the lock (once the server has released the dead session's)
        # and runs the same logical day from the start.
        monkeypatch.setattr(ScriptedSearch, "search", real_search)
        fresh = make_store("fresh")
        deadline = time.monotonic() + 10
        while True:
            try:
                fresh.verify()
                break
            except RuntimeBusyError:
                assert time.monotonic() < deadline, "the dead session's lock was not released"
                time.sleep(0.05)
        done = run_daily(ctx(registries, fresh, clock, canonical), world.providers)

        assert done.outcome is Outcome.COMPLETED, done.message
        assert versions(database) == (1, 1)
        assert counts(database)["run_attempts"] == 1  # the lost attempt was never durable
        assert counts(database)["stories"] == 3
        lost.close()  # the release fails (the session is gone) and is only logged


class TestACommitTheClientNeverHeardAbout:
    """COMMIT reached the server and succeeded; the client saw a connection error instead.
    The outcome is ambiguous to that command, but not to the database: the run is COMPLETED,
    so the same window asked again is a zero-cost no-op."""

    def test_the_rerun_finds_the_window_completed_and_does_nothing(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        armed: list[bool] = []
        real_apply, real_exit = PostgresRuntimeStore._apply, psycopg.Transaction.__exit__

        def apply_then_arm(self: PostgresRuntimeStore, *args: Any, **kwargs: Any) -> None:
            real_apply(self, *args, **kwargs)
            armed.append(True)

        def commit_then_lose_the_answer(self: Any, *args: Any) -> Any:
            committed = real_exit(self, *args)  # the transaction really commits
            if armed and args[0] is None:
                armed.clear()
                raise psycopg.OperationalError("server closed the connection unexpectedly")
            return committed

        monkeypatch.setattr(PostgresRuntimeStore, "_apply", apply_then_arm)
        monkeypatch.setattr(psycopg.Transaction, "__exit__", commit_then_lose_the_answer)

        with make_store("first") as first:
            ambiguous = run_daily(ctx(registries, first, clock, canonical), world.providers)
        monkeypatch.setattr(PostgresRuntimeStore, "_apply", real_apply)
        monkeypatch.setattr(psycopg.Transaction, "__exit__", real_exit)

        # That command cannot know the commit succeeded, and says so rather than "failed"...
        assert ambiguous.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "server closed the connection" in ambiguous.message
        assert "Persistence outcome is UNCERTAIN" in ambiguous.message
        assert "could not be made durable" not in ambiguous.message
        # ...but everything is durable, and the run is COMPLETED.
        durable, version = counts(database), versions(database)
        assert version == (1, 1)
        assert durable["runs"] == 1 and durable["run_attempts"] == 1 and durable["digests"] == 1
        assert durable["stories"] == 3 and durable["verified_developments"] >= 3
        assert database.execute("SELECT status FROM dailydigest.runs").fetchone() == ("COMPLETED",)
        calls = (
            world.extraction_calls,
            world.verifier_calls,
            world.writer_calls,
            world.adjudicator_calls,
        )

        with make_store("second") as second:
            again = run_daily(ctx(registries, second, clock, canonical), never_providers)

        assert again.outcome is Outcome.ALREADY_COMPLETED and again.exit_code == 0
        assert counts(database) == durable and versions(database) == version
        assert (
            world.extraction_calls,
            world.verifier_calls,
            world.writer_calls,
            world.adjudicator_calls,
        ) == calls
        assert len(second.stories()) == 3


class TestWhatCountsAsALostConnection:
    """Only the client losing its connection leaves a commit's fate unknown; the server
    refusing a statement is a definite failure (the transaction rolled back)."""

    def test_a_connection_error_with_no_sqlstate_is_uncertain(self) -> None:
        from daily_digest.shadow.postgres import _connection_failure

        assert _connection_failure(psycopg.OperationalError("server closed the connection"))
        assert _connection_failure(psycopg.InterfaceError("the connection is closed"))

    def test_an_error_the_server_reported_is_a_known_failure(self) -> None:
        from daily_digest.shadow.postgres import _connection_failure

        assert not _connection_failure(psycopg.errors.SerializationFailure("could not serialize"))
        assert not _connection_failure(psycopg.errors.CheckViolation("violates a check"))
        assert not _connection_failure(ValueError("not a database error"))

    def test_a_server_refusal_during_the_commit_is_reported_as_a_failure_not_uncertain(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)

        def refuse(self: PostgresRuntimeStore, *args: Any, **kwargs: Any) -> None:
            raise psycopg.errors.SerializationFailure("could not serialize access")

        monkeypatch.setattr(PostgresRuntimeStore, "_apply", refuse)
        with make_store("one") as store:
            result = run_daily(ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "could not be made durable" in result.message
        assert "UNCERTAIN" not in result.message
        assert counts(database)["runs"] == 0 and versions(database) == (0, 0)


class TestFailedFailedCompleted:
    def test_three_attempts_at_one_window_leave_one_canonical_set_from_the_last(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = three_stories(registries)
        capture_packets(monkeypatch, world)
        runs = capture_runs(monkeypatch)
        run_id = daily_run_id(DAY1, timezone="Asia/Dubai")

        def attempt(name: str) -> Any:
            with make_store(name) as fresh:
                return run_daily(ctx(registries, fresh, clock, canonical), world.providers)

        def table(sql: str) -> list[Any]:
            return database.execute(sql).fetchall()

        def last_run() -> Any:
            return one(
                database.execute("SELECT last_run_id FROM dailydigest.runtime_state").fetchone()
            )

        # Attempt 1: no page until Logistics, whose verification fails: the domains before it
        # finished, the rest never ran.
        pages = world.pages
        world.pages = {
            d: p for d, p in pages.items() if d is not MonitoringDomain.SHIPPING_MARITIME
        }
        world.model_failures["verification"] = ProviderAuthError("401")
        first = attempt("one")
        assert first.outcome is Outcome.FAILED_PROVIDER
        finished_first = len(runs)
        assert 0 < finished_first < 7
        assert versions(database) == (1, 0) and last_run() == run_id
        world.pages = pages

        # Attempt 2: the pipeline finishes all seven domains; the writer fails.
        world.model_failures.clear()
        world.model_failures["daily_writer"] = ProviderAuthError("401")
        second = attempt("two")
        assert second.outcome is Outcome.FAILED_PROVIDER
        assert len(runs) - finished_first == 7
        assert any(run.verified for run in runs[finished_first:])  # verdicts existed in memory
        assert versions(database) == (2, 0) and last_run() == run_id
        assert counts(database)["verified_developments"] == 0
        assert counts(database)["digests"] == 0 and counts(database)["stories"] == 0

        # Attempt 3: nothing fails.
        world.model_failures.clear()
        before_last = len(runs)
        third = attempt("three")
        assert third.outcome is Outcome.COMPLETED, third.message
        final = runs[before_last:]
        assert len(final) == 7

        # One run, three attempts in order, each started from the version before it.
        assert table("SELECT run_id, status FROM dailydigest.runs") == [(run_id, "COMPLETED")]
        assert table(
            "SELECT number, outcome, base_version FROM dailydigest.run_attempts ORDER BY number"
        ) == [
            (1, "FAILED_PROVIDER", 0),
            (2, "FAILED_PROVIDER", 1),
            (3, "COMPLETED", 2),
        ]
        assert third.record is not None and [a.number for a in third.record.attempts] == [1, 2, 3]
        # Each attempt's domain runs belong to it, in the order they ran.
        per_attempt = table(
            "SELECT attempt_number, count(*), array_agg(position ORDER BY position) "
            "FROM dailydigest.domain_runs GROUP BY attempt_number ORDER BY attempt_number"
        )
        assert [(n, c) for n, c, _ in per_attempt] == [(1, finished_first), (2, 7), (3, 7)]
        assert all(p == list(range(len(p))) for _, _, p in per_attempt)
        # No domain run is stored twice, and the stored ones are exactly the ones that ran.
        assert {r for (r,) in table("SELECT research_run_id FROM dailydigest.domain_runs")} == {
            run.run_id for run in runs
        }
        # Only the final attempt contributed canonical verdicts, in the order it produced them.
        assert table(
            "SELECT DISTINCT d.attempt_number FROM dailydigest.verified_developments v "
            "JOIN dailydigest.domain_runs d USING (research_run_id)"
        ) == [(3,)]
        with make_store("reader") as reader:
            reader.verify()
            produced = tuple(e for run in final for e in run.verified)
            assert produced and reader.verified_developments([reader.records()[run_id]]) == produced
        # The stories were created once, by the run that completed.
        written = counts(database)
        assert written["stories"] == 3 and written["story_milestones"] == 3
        assert written["digests"] == 1
        assert table("SELECT DISTINCT created_run_id, last_run_id FROM dailydigest.stories") == [
            (run_id, run_id)
        ]
        # version moved with each durable outcome; ledger_version only with the stories.
        assert versions(database) == (3, 3) and last_run() == run_id


class TestLastRunIsTheRunOfTheLatestAttempt:
    """``runtime_state.last_run_id`` names the run of the most recent commit that added an
    attempt; a commit that adds none (a decision, an abandonment) leaves it alone."""

    def test_only_a_commit_that_adds_an_attempt_moves_it(
        self,
        registries: Registries,
        make_store: Callable[..., PostgresRuntimeStore],
        database: Connection,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def last_run() -> Any:
            row = database.execute("SELECT last_run_id FROM dailydigest.runtime_state").fetchone()
            return one(row)

        assert last_run() is None
        world = _blocked(registries)
        capture_packets(monkeypatch, world)
        with make_store("block") as blocking:
            blocked = run_daily(ctx(registries, blocking, clock, canonical), world.providers)
        assert blocked.outcome is Outcome.BLOCKED_COLLISION
        assert last_run() == blocked.run_id  # a BLOCKED attempt is an attempt
        fingerprint = blocked.summary["collision"]["pairs"][0]["fingerprint"]
        make_pairs_waivable(database)  # only a pair that is not a release collision can be decided
        with make_store("decide") as deciding:
            decided = allow_distinct(
                ctx(registries, deciding, clock, canonical),
                blocked.run_id,
                fingerprint=fingerprint,
                reviewer="o",
                reason="r",
            )
        assert decided.outcome is Outcome.DECISION_RECORDED
        assert versions(database) == (2, 0)  # a durable commit...
        assert last_run() == blocked.run_id  # ...that added no attempt
        earlier = daily_run_id(DAY1 - timedelta(days=1), timezone="Asia/Dubai")
        with make_store("abandon") as abandoning:
            gone = abandon(ctx(registries, abandoning, clock, canonical), earlier, reason="no run")
        assert gone.outcome is Outcome.ABANDONED
        assert versions(database) == (3, 0)
        assert last_run() == blocked.run_id  # an abandoned day that never ran has no attempt
