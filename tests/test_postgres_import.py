"""Importing a Git/file shadow state into PostgreSQL, against a real server (ADR-0031 s.16).

Only ever against ``dailydigest_test``, and as the **runtime role** (``dailydigest_app``): that
the import works without any owner privilege is part of what is proved. Each state is produced
by the real orchestrator (``tests/factories_import.py``), imported, and then shown to be the same
logical state: read back through the same code the runtime uses, behaving the same under the
real orchestrator, and reconciled field by field.
"""

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from daily_digest.db import discover
from daily_digest.db.connection import Connection
from daily_digest.shadow import import_postgres, importer
from daily_digest.shadow.equivalence import InputConfig
from daily_digest.shadow.import_postgres import (
    ImportBusyError,
    ImportRefusedError,
    describe_target,
    import_state,
    row_mismatches,
    table_counts,
    verify_import,
)
from daily_digest.shadow.importer import SourceStateError, read_source, without_tokens
from daily_digest.shadow.orchestrator import abandon, allow_distinct, run_daily, run_weekly
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.postgres import PostgresRuntimeStore
from daily_digest.shadow.records import Outcome, daily_run_id
from tests.factories_import import (
    LOGISTICS,
    MACRO,
    Source,
    commit_state,
    days_with_updates,
    eventful,
    new_source,
    three_story_world,
    week_with_a_weekly,
)
from tests.factories_shadow import Clock, context, dubai, git
from tests.postgres_rows import scalar
from tests.postgres_support import app_dsn
from tests.test_postgres_runtime_store import never_providers
from tests.test_shadow_orchestrator import DAY1, WEEK_END, gwc_park, macro_forecast

pytestmark = pytest.mark.postgres

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture
def config(registries: Registries) -> InputConfig:
    return InputConfig.of(registries)


@pytest.fixture(autouse=True)
def database(clean_database: Connection) -> Connection:
    return clean_database


@pytest.fixture
def dsn(test_dsn: str) -> str:
    return app_dsn(test_dsn)


@pytest.fixture
def pg(dsn: str, tmp_path: Path) -> Iterator[Callable[[str], PostgresRuntimeStore]]:
    opened: list[PostgresRuntimeStore] = []

    def make(name: str = "pg") -> PostgresRuntimeStore:
        store = PostgresRuntimeStore(dsn, tmp_path / f"artifacts-{name}")
        opened.append(store)
        return store

    yield make
    for store in opened:
        store.close()


@pytest.fixture
def canonical(tmp_path: Path) -> Path:
    path = tmp_path / "canonical-pg" / "state" / "story_ledger.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    return path


def versions(db: Connection) -> tuple[Any, ...]:
    row = db.execute(
        "SELECT version, ledger_version, last_run_id FROM dailydigest.runtime_state"
    ).fetchone()
    assert row is not None
    return tuple(row)


def everything(db: Connection) -> dict[str, int]:
    return table_counts(db, (*import_postgres.MUST_BE_EMPTY,))


# ---------------------------------------------------------------------------
# A state becomes the same state
# ---------------------------------------------------------------------------


class TestADailyHistoryImported:
    @pytest.fixture
    def source(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> Source:
        return days_with_updates(tmp_path, registries, monkeypatch)

    def test_the_runtime_role_imports_it_and_every_table_holds_what_the_source_did(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        report = import_state(dsn, source.root, config=config, allow_plain=True)

        bundle = read_source(source.root)
        assert report.counts["runs"] == 3 and report.counts["stories"] == 3
        counts = everything(database)
        assert counts["runs"] == 3 and counts["run_attempts"] == 3 and counts["domain_runs"] == 21
        assert counts["stories"] == 3 and counts["story_milestones"] == 4
        assert counts["verified_developments"] == 5 and counts["digests"] == 3
        assert counts["imports"] == 1 and counts["provider_calls"] == 0
        assert versions(database) == (3, 2, "shadow-daily-2026-10-03-asia-dubai")
        assert (report.version, report.ledger_version) == (3, 2)
        assert report.fingerprint == bundle.fingerprint

    def test_the_runtime_store_reads_the_same_stories_records_and_verdicts(
        self,
        source: Source,
        dsn: str,
        pg: Callable[[str], PostgresRuntimeStore],
        config: InputConfig,
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        store = pg("read")

        assert store.stories() == source.store.stories()  # same set, same canonical order
        bundle = read_source(source.root)
        expected = {run_id: without_tokens(r) for run_id, r in bundle.records.items()}
        assert store.records() == expected
        assert store.decisions() == {}
        file_records = list(source.store.records().values())
        assert store.verified_developments(list(store.records().values())) == (
            source.store.verified_developments(file_records)
        )

    def test_the_provenance_foreign_keys_hold_for_every_applied_verdict(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)

        rows = database.execute(
            "SELECT v.candidate_id, v.plan_action, m.event_id, m.recorded_at, v.verified_at "
            "FROM dailydigest.verified_developments v "
            "LEFT JOIN dailydigest.story_milestones m ON m.milestone_id = v.applied_milestone_id"
        ).fetchall()
        applied = [r for r in rows if r[1] != "NONE"]
        assert len(applied) == 4 and all(r[2] is not None and r[3] == r[4] for r in applied)
        assert (
            scalar(
                database,
                "SELECT count(*) FROM dailydigest.stories s WHERE NOT EXISTS ("
                "SELECT 1 FROM dailydigest.runs r WHERE r.run_id = s.created_run_id) "
                "OR NOT EXISTS (SELECT 1 FROM dailydigest.runs r WHERE r.run_id = s.last_run_id)",
            )
            == 0
        )

    def test_the_import_is_recorded_with_what_identifies_its_source(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        report = import_state(dsn, source.root, config=config, allow_plain=True)

        row = database.execute(
            "SELECT source, source_kind, counts, checksums, status, finished_at >= started_at "
            "FROM dailydigest.imports"
        ).fetchone()
        assert row is not None
        label, kind, counts, checksums, status, ordered = row
        assert label == f"directory:{source.root.resolve()}" and kind == "directory"
        assert status == "completed" and ordered
        assert counts["runs"] == 3 and counts["runs_by_status"] == {"COMPLETED": 3}
        assert checksums["fingerprint"] == report.fingerprint
        assert checksums["source_commit"] is None
        assert set(checksums["run_tokens"]) == {
            "shadow-daily-2026-10-01-asia-dubai",
            "shadow-daily-2026-10-02-asia-dubai",
            "shadow-daily-2026-10-03-asia-dubai",
        }
        assert checksums["run_tokens"]["shadow-daily-2026-10-01-asia-dubai"]["ledger_after"]
        assert any("finished_at is derived" in gap for gap in checksums["gaps"])

    def test_a_git_checkout_is_recorded_by_commit_and_tree(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        commit = commit_state(source.root)

        report = import_state(dsn, source.root, config=config)

        label, kind, checksums = database.execute(
            "SELECT source, source_kind, checksums FROM dailydigest.imports"
        ).fetchone()  # type: ignore[misc]
        assert (label, kind) == (f"shadow-state@{commit}", "git-shadow-state")
        assert checksums["source_commit"] == commit
        assert checksums["source_tree"] == git("rev-parse", "HEAD^{tree}", cwd=source.root)
        assert (report.commit, report.tree) == (commit, checksums["source_tree"])

    def test_every_imported_window_is_already_completed_and_costs_nothing(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        pg: Callable[[str], PostgresRuntimeStore],
        canonical: Path,
        registries: Registries,
        config: InputConfig,
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        before = (everything(database), versions(database))

        for offset in range(3):
            day = DAY1 + timedelta(days=offset)
            with PostgresRuntimeStore(dsn, pg("x").root) as store:
                ctx = context(registries, store, Clock(dubai(DAY1 + timedelta(days=5))), canonical)
                result = run_daily(ctx, never_providers, run_date=day)
            assert result.outcome is Outcome.ALREADY_COMPLETED, result.message

        assert (everything(database), versions(database)) == before

    def test_the_next_day_runs_the_same_on_both_backends(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        pg: Callable[[str], PostgresRuntimeStore],
        canonical: Path,
        registries: Registries,
        config: InputConfig,
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        day = DAY1 + timedelta(days=3)
        pages = {LOGISTICS: [gwc_park()], MACRO: [macro_forecast("imf", 3.4)]}
        on_files = source.day(day, pages)
        world = three_story_world(registries)
        world.pages = pages
        from tests.factories_shadow import capture_packets

        with pytest.MonkeyPatch.context() as patched:
            capture_packets(patched, world)
            ctx = context(registries, pg("next"), Clock(dubai(day)), canonical)
            on_postgres = run_daily(ctx, world.providers)

        assert on_files.outcome is on_postgres.outcome is Outcome.COMPLETED
        for key in ("verdicts", "plans", "ledger_created", "ledger_updated", "reportable"):
            assert on_files.summary[key] == on_postgres.summary[key], key
        assert versions(database)[0] == 4  # the imported 3, then this commit
        assert len(pg("next").stories()) == len(source.store.stories())


class TestAWeekImported:
    def test_a_weekly_and_its_week_import_and_the_week_is_settled(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        dsn: str,
        database: Connection,
        pg: Callable[[str], PostgresRuntimeStore],
        canonical: Path,
        config: InputConfig,
    ) -> None:
        week = week_with_a_weekly(tmp_path, registries, monkeypatch)

        import_state(dsn, week.root, config=config, allow_plain=True)

        assert versions(database)[:2] == (8, 3)
        assert (
            scalar(
                database,
                "SELECT digest_type FROM dailydigest.digests WHERE run_id LIKE 'shadow-weekly%'",
            )
            == "WEEKLY"
        )
        before = everything(database)
        with PostgresRuntimeStore(dsn, pg("w").root) as store:
            ctx = context(registries, store, Clock(dubai(WEEK_END, hour=8)), canonical)
            result = run_weekly(ctx, never_providers, week_ending=WEEK_END)
        assert result.outcome is Outcome.ALREADY_COMPLETED
        assert everything(database) == before
        assert verify_import(dsn, week.root, config=config, allow_plain=True) == []


class TestAFullHistoryImported:
    @pytest.fixture
    def source(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> Source:
        return eventful(tmp_path, registries, monkeypatch)

    def test_attempts_a_decision_an_abandonment_and_the_cache_survive(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        pg: Callable[[str], PostgresRuntimeStore],
        config: InputConfig,
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        store = pg("history")

        records = store.records()
        assert [a.number for a in records["shadow-daily-2026-10-01-asia-dubai"].attempts] == [1, 2]
        assert [a.outcome for a in records["shadow-daily-2026-10-02-asia-dubai"].attempts] == [
            "FAILED_PROVIDER",
            "COMPLETED",
        ]
        assert records["shadow-daily-2026-10-03-asia-dubai"].status == "ABANDONED"
        assert len(store.decisions()) == 1
        assert everything(database)["duplicate_adjudications"] == 1
        assert versions(database)[0] == 7
        assert verify_import(dsn, source.root, config=config, allow_plain=True) == []

    def test_the_imported_cache_answers_a_lookup_without_a_model(
        self,
        source: Source,
        dsn: str,
        pg: Callable[[str], PostgresRuntimeStore],
        config: InputConfig,
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        (entry,) = read_source(source.root).adjudications

        hit = (
            pg("cache")
            .adjudication_cache()
            .get(entry.fingerprint, entry.model, entry.prompt_sha256)
        )

        assert hit == entry.model_copy(update={"cached": False})

    def test_the_abandoned_day_and_the_settled_days_are_no_ops_afterwards(
        self,
        source: Source,
        dsn: str,
        pg: Callable[[str], PostgresRuntimeStore],
        canonical: Path,
        registries: Registries,
        config: InputConfig,
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)

        def attempt(day_offset: int) -> Outcome:
            day = DAY1 + timedelta(days=day_offset)
            with PostgresRuntimeStore(dsn, pg("r").root) as store:
                ctx = context(registries, store, Clock(dubai(DAY1 + timedelta(days=9))), canonical)
                return run_daily(ctx, never_providers, run_date=day).outcome

        assert attempt(0) is Outcome.ALREADY_COMPLETED  # BLOCKED, then COMPLETED on retry
        assert attempt(1) is Outcome.ALREADY_COMPLETED  # FAILED, then COMPLETED on retry
        assert attempt(2) is Outcome.ABANDONED
        assert attempt(3) is Outcome.ALREADY_COMPLETED

    def test_a_hard_pair_imported_from_git_still_cannot_be_allowed(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        dsn: str,
        database: Connection,
        pg: Callable[[str], PostgresRuntimeStore],
        canonical: Path,
        config: InputConfig,
    ) -> None:
        source = new_source(tmp_path, registries, monkeypatch)
        both = [macro_forecast("imf", 3.4), macro_forecast("world-bank", 3.1)]
        assert source.day(DAY1, {MACRO: both}).outcome is Outcome.BLOCKED_COLLISION
        import_state(dsn, source.root, config=config, allow_plain=True)
        run_id = daily_run_id(DAY1, timezone="Asia/Dubai")
        later = Clock(dubai(DAY1 + timedelta(days=2)))
        before = (everything(database), versions(database))

        with PostgresRuntimeStore(dsn, pg("hard").root) as store:
            record = store.records()[run_id]
            (pair,) = record.collision_pairs().values()
            refused = allow_distinct(
                context(registries, store, later, canonical),
                run_id,
                fingerprint=pair.fingerprint,
                reviewer="operator",
                reason="reviewed",
            )

        assert pair.hard  # classified from the imported, stored reasons
        assert refused.outcome is Outcome.FAILED_CONFIG
        assert "hard release-identity collision" in refused.message
        assert (everything(database), versions(database)) == before
        # the supported way out still works on imported state
        with PostgresRuntimeStore(dsn, pg("close").root) as store:
            closed = abandon(context(registries, store, later, canonical), run_id, reason="closed")
        assert closed.outcome is Outcome.ABANDONED

    def test_a_blocked_run_keeps_its_pairs_and_a_flagged_one_its_flags(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        dsn: str,
        database: Connection,
        pg: Callable[[str], PostgresRuntimeStore],
        config: InputConfig,
    ) -> None:
        source = new_source(tmp_path, registries, monkeypatch)
        both = [macro_forecast("imf", 3.4), macro_forecast("world-bank", 3.1)]
        source.day(DAY1, {MACRO: both})
        import_state(dsn, source.root, config=config, allow_plain=True)

        imported = pg("pairs").records()["shadow-daily-2026-10-01-asia-dubai"]

        original = read_source(source.root).records["shadow-daily-2026-10-01-asia-dubai"]
        assert imported.collision_pairs() == original.collision_pairs()
        assert imported.status == "BLOCKED"
        assert verify_import(dsn, source.root, config=config, allow_plain=True) == []


# ---------------------------------------------------------------------------
# Refusals, and all-or-nothing
# ---------------------------------------------------------------------------


@pytest.fixture
def source(tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch) -> Source:
    return days_with_updates(tmp_path, registries, monkeypatch)


class TestOnlyAnEmptyTargetIsImported:
    def test_a_second_import_is_refused_and_changes_nothing(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        before = (everything(database), versions(database))

        with pytest.raises(ImportRefusedError, match=r"not empty \(runs: 3"):
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert (everything(database), versions(database)) == before

    def test_earlier_provider_calls_make_the_target_non_empty(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        database.execute(
            "INSERT INTO dailydigest.provider_calls (logical_call_id, retry_number, invocation_id, "
            "run_id, run_kind, attempt_number, stage, provider, operation, started_at, "
            "latency_ms, success, http_status) VALUES "
            "('pcl_01a0f537-d1f4-736e-a74e-a0f0045368f6', 0, "
            "'inv_01a0f537-d1f4-736e-a74e-a0f0045368f6', 'r', 'daily', 1, 'collection', "
            "'brave', 'web_search', now(), 5, true, 200)"
        )

        with pytest.raises(ImportRefusedError, match="provider_calls: 1"):
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert everything(database)["runs"] == 0

    def test_a_touched_version_row_is_refused(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        database.execute("UPDATE dailydigest.runtime_state SET version = 1")

        with pytest.raises(ImportRefusedError, match="not untouched"):
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert everything(database)["runs"] == 0

    def test_a_version_that_moves_during_the_import_is_refused(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        config: InputConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        database.execute("UPDATE dailydigest.runtime_state SET version = 1")
        monkeypatch.setattr(import_postgres, "_require_importable", lambda conn: None)

        with pytest.raises(ImportRefusedError, match="moved while the import"):
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert everything(database)["runs"] == 0 and everything(database)["imports"] == 0

    def test_a_database_behind_the_code_is_refused_and_not_migrated(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        latest = discover()[-1]
        row = database.execute(
            "SELECT version, name, checksum FROM dailydigest.schema_migrations WHERE version = %s",
            (latest.version,),
        ).fetchone()
        assert row is not None
        database.execute(
            "DELETE FROM dailydigest.schema_migrations WHERE version = %s", (latest.version,)
        )
        try:
            with pytest.raises(ImportRefusedError, match=r"migration\(s\) behind"):
                import_state(dsn, source.root, config=config, allow_plain=True)
            pending = scalar(
                database,
                "SELECT count(*) FROM dailydigest.schema_migrations WHERE version = %s",
                (latest.version,),
            )
        finally:
            database.execute(
                "INSERT INTO dailydigest.schema_migrations (version, name, checksum) "
                "VALUES (%s, %s, %s)",
                row,
            )
        assert pending == 0  # the importer did not migrate
        assert everything(database)["runs"] == 0

    def test_a_busy_runtime_is_refused_before_anything_is_written(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        pg: Callable[[str], PostgresRuntimeStore],
        config: InputConfig,
    ) -> None:
        holder = pg("holder")
        holder.verify()

        with pytest.raises(ImportBusyError, match="runtime busy"):
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert everything(database)["runs"] == 0

    def test_the_lock_is_released_after_an_import(
        self,
        source: Source,
        dsn: str,
        pg: Callable[[str], PostgresRuntimeStore],
        config: InputConfig,
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        assert pg("next").verify() == "3"  # no RuntimeBusyError: the importer let go

    def test_an_unreadable_migration_state_is_refused(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        config: InputConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def broken(conn: Connection) -> None:
            raise psycopg.OperationalError("cannot read")

        monkeypatch.setattr(import_postgres, "status", broken)
        with pytest.raises(ImportRefusedError, match="migration state cannot be read"):
            import_state(dsn, source.root, config=config, allow_plain=True)


class TestAllOrNothing:
    def test_a_source_that_cannot_be_imported_leaves_the_database_untouched(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        (source.root / "state" / "story_ledger.jsonl").write_text("{broken\n", encoding="utf-8")

        with pytest.raises(SourceStateError):
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert sum(everything(database).values()) == 0 and versions(database) == (0, 0, None)

    def test_a_row_the_database_refuses_rolls_back_every_earlier_insert(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        config: InputConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        real = importer.build_rows

        def with_a_duplicate_story(bundle: Any) -> Any:
            rows = real(bundle)
            return replace(rows, stories=(*rows.stories, rows.stories[0]))

        monkeypatch.setattr(importer, "build_rows", with_a_duplicate_story)

        with pytest.raises(psycopg.errors.UniqueViolation):
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert sum(everything(database).values()) == 0 and versions(database) == (0, 0, None)

    def test_a_result_that_does_not_reconcile_is_rolled_back_whole(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        config: InputConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        real = import_postgres.view_of_postgres

        def altered(conn: Connection) -> Any:
            view = real(conn)
            first = view.stories[0]
            return replace(
                view,
                stories=(
                    first.model_copy(update={"canonical_title": "Altered"}),
                    *view.stories[1:],
                ),
            )

        monkeypatch.setattr(import_postgres, "view_of_postgres", altered)

        with pytest.raises(ImportRefusedError, match="does not reconcile") as refused:
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert "stories" in str(refused.value) and "canonical_title" in str(refused.value)
        assert sum(everything(database).values()) == 0 and versions(database) == (0, 0, None)

    def test_a_version_that_is_not_what_the_import_set_does_not_reconcile(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        config: InputConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        real = import_postgres._record_import

        def and_then_move_the_version(*args: Any, **kwargs: Any) -> int:
            import_id = real(*args, **kwargs)
            args[0].execute("UPDATE dailydigest.runtime_state SET version = version + 1")
            return import_id

        monkeypatch.setattr(import_postgres, "_record_import", and_then_move_the_version)

        with pytest.raises(ImportRefusedError, match="runtime version"):
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert sum(everything(database).values()) == 0

    def test_without_a_config_the_inputs_are_not_compared_but_the_state_still_is(
        self, source: Source, dsn: str, database: Connection
    ) -> None:
        import_state(dsn, source.root, allow_plain=True)
        assert everything(database)["runs"] == 3


# ---------------------------------------------------------------------------
# Verifying an import later
# ---------------------------------------------------------------------------


class TestVerifyImport:
    def test_a_database_that_holds_the_source_verifies(
        self, source: Source, dsn: str, config: InputConfig
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        assert verify_import(dsn, source.root, config=config, allow_plain=True) == []
        assert verify_import(dsn, source.root, allow_plain=True) == []

    def test_a_database_changed_since_the_import_is_named(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        database.execute(
            "UPDATE dailydigest.stories SET canonical_title = 'tampered' "
            "WHERE event_id = (SELECT min(event_id) FROM dailydigest.stories)"
        )

        problems = verify_import(dsn, source.root, config=config, allow_plain=True)

        assert any(p.area == "stories" and "canonical_title" in p.detail for p in problems)

    def test_a_source_that_is_not_the_one_imported_has_no_provenance(
        self,
        source: Source,
        dsn: str,
        tmp_path: Path,
        config: InputConfig,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        other = days_with_updates(tmp_path / "other", registries, monkeypatch)

        problems = verify_import(dsn, other.root, config=config, allow_plain=True)

        assert any(p.area == "provenance" for p in problems)

    def test_a_database_behind_the_import_is_named(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        database.execute("UPDATE dailydigest.runtime_state SET version = 1, ledger_version = 1")

        problems = verify_import(dsn, source.root, config=config, allow_plain=True)

        assert any(p.area == "runtime version" and "behind" in p.detail for p in problems)

    def test_verifying_changes_nothing_and_needs_no_lock(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        pg: Callable[[str], PostgresRuntimeStore],
        config: InputConfig,
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        before = (everything(database), versions(database))
        pg("holder").verify()  # a running command holds the lock

        assert verify_import(dsn, source.root, config=config, allow_plain=True) == []

        assert (everything(database), versions(database)) == before


def test_the_source_is_never_written(source: Source, dsn: str, config: InputConfig) -> None:
    before = {p: p.read_bytes() for p in source.root.rglob("*") if p.is_file()}

    import_state(dsn, source.root, config=config, allow_plain=True)

    assert {p: p.read_bytes() for p in source.root.rglob("*") if p.is_file()} == before


# ---------------------------------------------------------------------------
# The source must be a clean checkout
# ---------------------------------------------------------------------------


class TestTheSourceMustBeACleanCheckout:
    def test_a_plain_directory_is_refused_by_default_and_by_verification(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        with pytest.raises(SourceStateError, match="not a Git checkout"):
            import_state(dsn, source.root, config=config)
        with pytest.raises(SourceStateError, match="not a Git checkout"):
            verify_import(dsn, source.root, config=config)

        assert sum(everything(database).values()) == 0

    def test_a_dirty_checkout_is_refused_and_a_clean_one_imports_and_verifies(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        commit_state(source.root)
        (source.root / "runs" / "stray.json").write_text("{}", encoding="utf-8")
        with pytest.raises(SourceStateError, match="uncommitted changes"):
            import_state(dsn, source.root, config=config)
        assert sum(everything(database).values()) == 0

        (source.root / "runs" / "stray.json").unlink()
        import_state(dsn, source.root, config=config)
        assert verify_import(dsn, source.root, config=config) == []


# ---------------------------------------------------------------------------
# A dry run is the same import, rolled back
# ---------------------------------------------------------------------------


class TestADryRun:
    def test_it_does_everything_and_leaves_the_database_exactly_as_it_was(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        report = import_state(dsn, source.root, config=config, allow_plain=True, dry_run=True)

        assert report.dry_run and report.import_id is None
        assert report.counts["runs"] == 3 and report.counts["stories"] == 3
        assert report.inputs is not None and report.inputs.daily_inputs == 3
        assert sum(everything(database).values()) == 0
        assert versions(database) == (0, 0, None)

    def test_it_plans_exactly_what_the_real_import_then_does(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        planned = import_state(dsn, source.root, config=config, allow_plain=True, dry_run=True)
        done = import_state(dsn, source.root, config=config, allow_plain=True)

        assert (planned.counts, planned.fingerprint) == (done.counts, done.fingerprint)
        assert (planned.version, planned.ledger_version) == (done.version, done.ledger_version)
        assert not done.dry_run and done.import_id is not None
        assert everything(database)["imports"] == 1 and everything(database)["runs"] == 3

    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "execute"])
    def test_it_refuses_what_an_import_refuses(
        self, source: Source, dsn: str, database: Connection, config: InputConfig, dry_run: bool
    ) -> None:
        (source.root / "state" / "story_ledger.jsonl").write_text("{broken\n", encoding="utf-8")

        with pytest.raises(SourceStateError):
            import_state(dsn, source.root, config=config, allow_plain=True, dry_run=dry_run)

        assert sum(everything(database).values()) == 0

    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "execute"])
    def test_it_refuses_a_target_that_is_not_empty(
        self, source: Source, dsn: str, database: Connection, config: InputConfig, dry_run: bool
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True)
        before = (everything(database), versions(database))

        with pytest.raises(ImportRefusedError, match="not empty"):
            import_state(dsn, source.root, config=config, allow_plain=True, dry_run=dry_run)

        assert (everything(database), versions(database)) == before

    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "execute"])
    def test_it_fails_on_a_database_error_and_on_a_result_that_does_not_reconcile(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        config: InputConfig,
        monkeypatch: pytest.MonkeyPatch,
        dry_run: bool,
    ) -> None:
        real = importer.build_rows

        def with_a_duplicate_story(bundle: Any) -> Any:
            rows = real(bundle)
            return replace(rows, stories=(*rows.stories, rows.stories[0]))

        monkeypatch.setattr(importer, "build_rows", with_a_duplicate_story)
        with pytest.raises(psycopg.errors.UniqueViolation):
            import_state(dsn, source.root, config=config, allow_plain=True, dry_run=dry_run)
        monkeypatch.setattr(importer, "build_rows", real)

        real_view = import_postgres.view_of_postgres

        def altered(conn: Connection) -> Any:
            view = real_view(conn)
            first = view.stories[0]
            return replace(
                view,
                stories=(first.model_copy(update={"canonical_title": "x"}), *view.stories[1:]),
            )

        monkeypatch.setattr(import_postgres, "view_of_postgres", altered)
        with pytest.raises(ImportRefusedError, match="does not reconcile"):
            import_state(dsn, source.root, config=config, allow_plain=True, dry_run=dry_run)

        assert sum(everything(database).values()) == 0 and versions(database) == (0, 0, None)

    def test_it_takes_the_runtime_lock_and_releases_it(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        pg: Callable[[str], PostgresRuntimeStore],
        config: InputConfig,
    ) -> None:
        holder = pg("holder")
        holder.verify()  # a running Daily holds the lock
        with pytest.raises(ImportBusyError, match="runtime busy"):
            import_state(dsn, source.root, config=config, allow_plain=True, dry_run=True)
        holder.close()

        import_state(dsn, source.root, config=config, allow_plain=True, dry_run=True)
        pg("after").verify()  # the dry run released the lock

        assert sum(everything(database).values()) == 0

    def test_it_runs_the_same_steps_as_an_import_and_only_then_rolls_back(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        config: InputConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seen: list[str] = []
        for name in ("_take_the_lock", "_require_importable", "_write", "_record_import"):
            real = getattr(import_postgres, name)

            def spy(*args: Any, _real: Any = real, _name: str = name, **kwargs: Any) -> Any:
                seen.append(_name)
                return _real(*args, **kwargs)

            monkeypatch.setattr(import_postgres, name, spy)
        real_reconcile = import_postgres.reconciliation

        def reconcile(*args: Any, **kwargs: Any) -> Any:
            seen.append("reconciliation")
            assert kwargs["exact_versions"]  # the same, strict reconciliation
            return real_reconcile(*args, **kwargs)

        monkeypatch.setattr(import_postgres, "reconciliation", reconcile)

        import_state(dsn, source.root, config=config, allow_plain=True, dry_run=True)
        dry = list(seen)
        seen.clear()
        import_state(dsn, source.root, config=config, allow_plain=True)

        assert (
            dry
            == seen
            == [
                "_take_the_lock",
                "_require_importable",
                "_write",
                "_record_import",
                "reconciliation",
            ]
        )
        assert sum(everything(database).values()) > 0  # only the second kept anything

    def test_it_reads_no_provider_and_opens_no_telemetry(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        import_state(dsn, source.root, config=config, allow_plain=True, dry_run=True)

        assert everything(database)["provider_calls"] == 0


# ---------------------------------------------------------------------------
# Every row is reconciled, not only the counts
# ---------------------------------------------------------------------------


class TestEveryRowIsReconciled:
    @pytest.fixture
    def imported(
        self, source: Source, dsn: str, database: Connection, config: InputConfig
    ) -> Source:
        import_state(dsn, source.root, config=config, allow_plain=True)
        return source

    def verification(self, source: Source, dsn: str, config: InputConfig) -> list[str]:
        return [str(m) for m in verify_import(dsn, source.root, config=config, allow_plain=True)]

    def test_an_untouched_import_has_no_row_that_differs(
        self, imported: Source, database: Connection
    ) -> None:
        rows = importer.build_rows(read_source(imported.root))

        assert row_mismatches(database, rows) == []

    def test_wrong_story_provenance_fails_although_every_count_matches(
        self, imported: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        database.execute(
            "UPDATE dailydigest.stories SET created_run_id = 'shadow-daily-2026-10-03-asia-dubai' "
            "WHERE created_run_id = 'shadow-daily-2026-10-01-asia-dubai' "
            "AND event_id = (SELECT min(event_id) FROM dailydigest.stories)"
        )
        database.execute(
            "UPDATE dailydigest.stories SET last_run_id = 'shadow-daily-2026-10-01-asia-dubai' "
            "WHERE last_run_id = 'shadow-daily-2026-10-02-asia-dubai'"
        )

        problems = self.verification(imported, dsn, config)

        assert any("stories:" in p and "created_run_id" in p for p in problems)
        assert any("stories:" in p and "last_run_id" in p for p in problems)
        assert not any(p.startswith("row counts") for p in problems)

    def test_wrong_verdict_to_milestone_provenance_is_named(
        self, imported: Source, database: Connection
    ) -> None:
        """The applied milestone is compared column by column: two verdicts that swapped their
        milestones (the database's own keys forbid building that, so it is the expectation that
        is swapped) fail, although the counts, the story and the milestone sets are the same."""
        rows = importer.build_rows(read_source(imported.root))
        applied = [i for i, r in enumerate(rows.verified_developments) if r["applied_milestone_id"]]
        first, second = applied[0], applied[1]
        swapped = list(rows.verified_developments)
        for column in ("applied_event_id", "applied_milestone_id"):
            swapped[first] = {**swapped[first], column: rows.verified_developments[second][column]}
            swapped[second] = {**swapped[second], column: rows.verified_developments[first][column]}

        problems = row_mismatches(database, replace(rows, verified_developments=tuple(swapped)))

        assert len(problems) == 2
        assert all(m.area == "verified_developments" for m in problems)
        assert all("applied_event_id" in m.detail for m in problems)

    @pytest.mark.parametrize(
        ("statement", "table", "column"),
        [
            (
                "UPDATE dailydigest.domain_runs SET queries = queries + 1 WHERE position = 0",
                "domain_runs",
                "queries",
            ),
            (
                "UPDATE dailydigest.domain_runs SET usage = '{}'::jsonb WHERE position = 1",
                "domain_runs",
                "usage",
            ),
            ("UPDATE dailydigest.digests SET item_count = item_count + 1", "digests", "item_count"),
            (
                "UPDATE dailydigest.digests SET story_ids = '{}'",
                "digests",
                "story_ids",
            ),
            (
                "UPDATE dailydigest.run_attempts SET error = 'invented'",
                "run_attempts",
                "error",
            ),
            (
                "UPDATE dailydigest.artifacts SET sha256 = repeat('0', 64) "
                "WHERE artifact_id = (SELECT min(artifact_id) FROM dailydigest.artifacts)",
                "artifacts",
                "sha256",
            ),
            (
                "UPDATE dailydigest.runs SET code_version = 'tampered'",
                "runs",
                "code_version",
            ),
        ],
        ids=["queries", "usage", "item-count", "story-ids", "error", "artifact-checksum", "run"],
    )
    def test_a_field_no_summary_ever_looked_at_is_now_caught(
        self,
        imported: Source,
        dsn: str,
        database: Connection,
        config: InputConfig,
        statement: str,
        table: str,
        column: str,
    ) -> None:
        database.execute(statement)

        problems = self.verification(imported, dsn, config)

        assert any(p.startswith(f"{table}:") and column in p for p in problems), problems

    def test_a_renamed_artefact_is_one_missing_and_one_extra_with_the_same_count(
        self, imported: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        database.execute(
            "UPDATE dailydigest.artifacts SET relative_path = 'runs/elsewhere.json' "
            "WHERE artifact_id = (SELECT min(artifact_id) FROM dailydigest.artifacts)"
        )

        problems = self.verification(imported, dsn, config)

        assert any("missing from the database" in p for p in problems)
        assert any(
            "runs/elsewhere.json is in the database and not in the source" in p for p in problems
        )
        assert not any(p.startswith("row counts") for p in problems)

    def test_a_long_run_of_differences_is_summarised(
        self, imported: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        database.execute("UPDATE dailydigest.artifacts SET bytes = bytes + 1")

        problems = self.verification(imported, dsn, config)

        assert any(p.startswith("artifacts:") and p.endswith("more") for p in problems)

    def test_the_recorded_import_is_checked_too(
        self, imported: Source, dsn: str, database: Connection, config: InputConfig
    ) -> None:
        database.execute("UPDATE dailydigest.imports SET counts = counts || '{\"runs\": 99}'")
        database.execute(
            'UPDATE dailydigest.imports SET checksums = checksums || \'{"ledger_sha256": "x"}\', '
            "source_kind = 'git-shadow-state'"
        )

        problems = self.verification(imported, dsn, config)

        assert any(
            "imports row differs in source_kind, counts, checksums.ledger_sha256" in p
            for p in problems
        )

    def test_decisions_and_the_cache_are_reconciled_too(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
        dsn: str,
        database: Connection,
        config: InputConfig,
    ) -> None:
        history = eventful(tmp_path, registries, monkeypatch)
        import_state(dsn, history.root, config=config, allow_plain=True)
        database.execute("UPDATE dailydigest.collision_decisions SET reviewer = 'someone else'")
        database.execute("UPDATE dailydigest.duplicate_adjudications SET reason = 'changed'")

        problems = self.verification(history, dsn, config)

        assert any(p.startswith("collision_decisions:") and "reviewer" in p for p in problems)
        assert any(p.startswith("duplicate_adjudications:") and "reason" in p for p in problems)

    def test_wrong_provenance_fails_the_import_itself_and_rolls_it_back(
        self,
        source: Source,
        dsn: str,
        database: Connection,
        config: InputConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        real = import_postgres._write

        def write_then_corrupt(conn: Connection, bundle: Any, rows: Any) -> None:
            real(conn, bundle, rows)
            conn.execute(
                "UPDATE dailydigest.stories SET created_run_id = last_run_id "
                "WHERE created_run_id <> last_run_id"
            )

        monkeypatch.setattr(import_postgres, "_write", write_then_corrupt)

        with pytest.raises(ImportRefusedError, match=r"stories: .*created_run_id"):
            import_state(dsn, source.root, config=config, allow_plain=True)

        assert sum(everything(database).values()) == 0 and versions(database) == (0, 0, None)


class TestDescribingTheTarget:
    def test_it_names_user_host_port_and_database_and_never_the_password(self) -> None:
        text = describe_target("postgresql://u:s3cret-pw@db.example:6543/prod?sslmode=require")
        assert text == "u@db.example:6543/prod" and "s3cret" not in text

    def test_it_reads_a_key_value_string_and_defaults_what_is_absent(self) -> None:
        assert describe_target("host=h dbname=d user=u password=pw") == "u@h:5432/d"
        assert describe_target("dbname=d") == "(default user)@(local socket):5432/d"

    def test_an_unparseable_string_is_not_echoed(self) -> None:
        text = describe_target("not a [valid dsn s3cret-pw")
        assert "s3cret" not in text and "unparseable" in text


def test_a_git_import_records_its_label_and_a_changed_label_is_named(
    source: Source, dsn: str, database: Connection, config: InputConfig
) -> None:
    commit_state(source.root)
    import_state(dsn, source.root, config=config)
    assert verify_import(dsn, source.root, config=config) == []

    database.execute("UPDATE dailydigest.imports SET source = 'shadow-state@elsewhere'")

    problems = [str(m) for m in verify_import(dsn, source.root, config=config)]
    assert any("imports row differs in source" in p for p in problems)
