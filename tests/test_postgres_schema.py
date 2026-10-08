"""The V2 schema and its privilege model, against real PostgreSQL.

Run with a test database (see ``test_postgres_migrations``):

    export DAILYDIGEST_TEST_DATABASE_URL=postgresql://dailydigest_migrate@127.0.0.1/dailydigest_test
    pytest -m postgres

The schema is built once per module, as the migration role. Anything a test writes
is written as the runtime role inside a transaction that is rolled back.
"""

import re
from datetime import UTC, date, datetime
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from daily_digest.db import discover, migrate, status
from daily_digest.db.connection import Connection
from daily_digest.models.identifiers import (
    new_candidate_id,
    new_digest_id,
    new_milestone_id,
    new_research_run_id,
    new_story_event_id,
)
from daily_digest.shadow.records import STATUS_OF
from tests.postgres_rows import (
    NOW,
    RUN_ID,
    Chain,
    artifact_row,
    attempt_row,
    digest_row,
    domain_row,
    milestone_row,
    refused,
    run_row,
    scalar,
    story_row,
    verified_row,
)
from tests.postgres_rows import violates as assert_violates
from tests.postgres_support import APP_ROLE, RUNTIME_TABLES, insert

pytestmark = pytest.mark.postgres

TABLES = {
    "runtime_state",
    "stories",
    "story_milestones",
    "story_sources",
    "runs",
    "run_attempts",
    "domain_runs",
    "verified_developments",
    "collision_decisions",
    "duplicate_adjudications",
    "digests",
    "artifacts",
    "imports",
    "provider_calls",
    "schema_migrations",
}

# (table, columns) -> (referenced table, referenced columns): every foreign key there is.
FOREIGN_KEYS = {
    ("run_attempts", ("run_id",), "runs", ("run_id",)),
    ("runtime_state", ("last_run_id",), "runs", ("run_id",)),
    ("stories", ("created_run_id",), "runs", ("run_id",)),
    ("stories", ("last_run_id",), "runs", ("run_id",)),
    ("story_milestones", ("event_id",), "stories", ("event_id",)),
    ("story_sources", ("event_id",), "stories", ("event_id",)),
    ("domain_runs", ("run_id", "attempt_number"), "run_attempts", ("run_id", "number")),
    (
        "verified_developments",
        ("research_run_id", "run_id"),
        "domain_runs",
        ("research_run_id", "run_id"),
    ),
    ("verified_developments", ("canonical_event_id",), "stories", ("event_id",)),
    # The one provenance key: the milestone must belong to the story (it implies both
    # exist, so there is no separate key to either).
    (
        "verified_developments",
        ("applied_event_id", "applied_milestone_id"),
        "story_milestones",
        ("event_id", "milestone_id"),
    ),
    ("collision_decisions", ("run_id",), "runs", ("run_id",)),
    ("digests", ("run_id",), "runs", ("run_id",)),
    # An artefact belongs to an attempt, and through it to a run.
    ("artifacts", ("run_id", "attempt_number"), "run_attempts", ("run_id", "number")),
    ("artifacts", ("research_run_id",), "domain_runs", ("research_run_id",)),
    ("artifacts", ("digest_id",), "digests", ("digest_id",)),
}

INDEXES = {
    "runs_kind_status_date_idx",
    "stories_release_identity_key",
    "stories_first_seen_idx",
    "stories_last_material_update_idx",
    "story_milestones_event_recorded_idx",
    "story_milestones_recorded_idx",
    "story_milestones_event_milestone_key",
    "story_sources_dedupe_idx",
    "domain_runs_domain_key",
    "domain_runs_position_key",
    "verified_developments_verified_at_idx",
    "verified_developments_run_idx",
    "verified_developments_canonical_idx",
    "verified_developments_applied_idx",
    "verified_developments_milestone_key",
    "artifacts_run_idx",
    "artifacts_retention_idx",
    "provider_calls_run_idx",
    "provider_calls_started_idx",
}

ALL_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
MUTABLE = {"SELECT", "INSERT", "UPDATE"}
APPEND_ONLY = {"SELECT", "INSERT"}
APP_GRANTS = {
    "runtime_state": {"SELECT", "UPDATE"},
    "runs": MUTABLE,
    "stories": MUTABLE,
    "duplicate_adjudications": APPEND_ONLY,
    "run_attempts": APPEND_ONLY,
    "domain_runs": APPEND_ONLY,
    "story_milestones": APPEND_ONLY,
    "story_sources": APPEND_ONLY,
    "verified_developments": APPEND_ONLY,
    "collision_decisions": APPEND_ONLY,
    "digests": APPEND_ONLY,
    "artifacts": APPEND_ONLY,
    "imports": APPEND_ONLY,
    "provider_calls": APPEND_ONLY,
    "schema_migrations": {"SELECT"},
}


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------


class TestStructure:
    def test_the_migrations_are_all_applied_and_the_runtime_role_can_see_that(
        self, owner: Connection, app: Connection
    ) -> None:
        assert status(owner).up_to_date
        state = status(app)  # read-only, so the runtime role may run it
        assert state.up_to_date and len(state.applied) == len(discover())

    def test_exactly_the_architectures_tables_exist(self, owner: Connection) -> None:
        names = {
            name
            for (name,) in owner.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'dailydigest'"
            ).fetchall()
        }
        assert names == TABLES

    def test_the_data_tables_the_tests_clear_are_all_of_them_but_the_migration_record(self) -> None:
        assert set(RUNTIME_TABLES) | {"schema_migrations"} == TABLES

    def test_nothing_was_created_outside_the_schema(self, owner: Connection) -> None:
        stray = owner.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
        assert stray == []

    def test_the_foreign_keys_are_exactly_these(self, owner: Connection) -> None:
        rows = owner.execute(
            """
            SELECT cl.relname, array_agg(a.attname ORDER BY k.ord),
                   rcl.relname, array_agg(ra.attname ORDER BY k.ord)
            FROM pg_constraint c
            JOIN pg_class cl ON cl.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = cl.relnamespace AND n.nspname = 'dailydigest'
            JOIN pg_class rcl ON rcl.oid = c.confrelid
            CROSS JOIN LATERAL unnest(c.conkey, c.confkey) WITH ORDINALITY AS k(num, refnum, ord)
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.num
            JOIN pg_attribute ra ON ra.attrelid = c.confrelid AND ra.attnum = k.refnum
            WHERE c.contype = 'f'
            GROUP BY c.oid, cl.relname, rcl.relname
            """
        ).fetchall()

        assert {(t, tuple(cols), rt, tuple(rcols)) for t, cols, rt, rcols in rows} == FOREIGN_KEYS

    def test_the_foreign_keys_have_no_cycle(self, owner: Connection) -> None:
        edges: dict[str, set[str]] = {t: set() for t in TABLES}
        for table, _, referenced, _ in FOREIGN_KEYS:
            edges[table].add(referenced)
        # The declared set above is what the previous test proves exists; sort it.
        remaining = {t: set(deps) for t, deps in edges.items()}
        order: list[str] = []
        while remaining:
            ready = [t for t, deps in remaining.items() if not deps - set(order)]
            assert ready, f"foreign keys form a cycle among {sorted(remaining)}"
            order += sorted(ready)
            for t in ready:
                del remaining[t]
        assert order.index("runs") < order.index("digests")

    def test_a_run_and_its_digest_have_one_relationship_and_it_is_digests_run_id(
        self, owner: Connection
    ) -> None:
        run_columns = {
            name
            for (name,) in owner.execute(
                "SELECT attname FROM pg_attribute "
                "WHERE attrelid = 'dailydigest.runs'::regclass AND attnum > 0 AND NOT attisdropped"
            ).fetchall()
        }
        assert "digest_id" not in run_columns
        assert not any(t == "runs" and r == "digests" for t, _, r, _ in FOREIGN_KEYS)

        nullable = scalar(
            owner,
            "SELECT NOT attnotnull FROM pg_attribute "
            "WHERE attrelid = 'dailydigest.digests'::regclass AND attname = 'run_id'",
        )
        unique_on_run_id = scalar(
            owner,
            """
            SELECT count(*) FROM pg_constraint
            WHERE conrelid = 'dailydigest.digests'::regclass AND contype IN ('u', 'p')
              AND conkey = ARRAY[(SELECT attnum FROM pg_attribute
                                  WHERE attrelid = 'dailydigest.digests'::regclass
                                    AND attname = 'run_id')]
            """,
        )
        assert nullable is False
        assert unique_on_run_id == 1

    def columns(self, owner: Connection, table: str) -> dict[str, tuple[str, str]]:
        rows = owner.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'dailydigest' AND table_name = %s",
            (table,),
        ).fetchall()
        return {name: (kind, nullable) for name, kind, nullable in rows}

    def test_provenance_has_one_authority_and_no_second_pointer(self, owner: Connection) -> None:
        # verified_developments.applied_milestone_id is the verdict -> milestone link.
        assert "candidate_id" not in self.columns(owner, "story_milestones")
        assert "applied_milestone_id" in self.columns(owner, "verified_developments")

    def test_a_verdict_has_no_domain_of_its_own(self, owner: Connection) -> None:
        # Domain identity is domain_runs.domain; a copy could only disagree with it.
        assert "domain" not in self.columns(owner, "verified_developments")
        assert "domain" in self.columns(owner, "domain_runs")

    def test_there_is_no_per_row_version_counter(self, owner: Connection) -> None:
        # The global runtime_state version is the one compare-and-swap.
        assert "row_version" not in self.columns(owner, "stories")

    def test_a_domain_run_stores_its_place_in_the_domain_order(self, owner: Connection) -> None:
        assert self.columns(owner, "domain_runs")["position"] == ("smallint", "NO")

    def test_the_indexes_exist(self, owner: Connection) -> None:
        names = {
            name
            for (name,) in owner.execute(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'dailydigest'"
            ).fetchall()
        }
        assert names >= INDEXES

    def test_the_version_row_exists_once_and_starts_at_zero(self, owner: Connection) -> None:
        assert owner.execute(
            "SELECT id, version, ledger_version, last_run_id FROM dailydigest.runtime_state"
        ).fetchall() == [(1, 0, 0, None)]


# ---------------------------------------------------------------------------
# Privileges
# ---------------------------------------------------------------------------


class TestPrivileges:
    def test_every_table_has_an_explicit_expectation(self, owner: Connection) -> None:
        assert set(APP_GRANTS) == TABLES  # a new table cannot slip in without a decision

    @pytest.mark.parametrize("table", sorted(APP_GRANTS))
    def test_the_runtime_role_holds_exactly_its_grants(self, owner: Connection, table: str) -> None:
        held = {
            privilege
            for privilege in ALL_PRIVILEGES
            if scalar(
                owner,
                "SELECT has_table_privilege(%s, %s, %s)",
                (APP_ROLE, f"dailydigest.{table}", privilege),
            )
        }
        assert held == APP_GRANTS[table]

    def test_the_migration_role_owns_everything_and_the_runtime_role_nothing(
        self, owner: Connection
    ) -> None:
        owners = owner.execute(
            "SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'dailydigest'"
        ).fetchall()
        assert owners == [(scalar(owner, "SELECT current_user"),)]
        schema_owner = scalar(
            owner,
            "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'dailydigest'",
        )
        assert schema_owner != APP_ROLE

    def test_nothing_is_granted_to_public_and_only_the_two_roles_hold_anything(
        self, owner: Connection
    ) -> None:
        grantees = owner.execute(
            """
            SELECT DISTINCT a.grantee FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'dailydigest'
            CROSS JOIN LATERAL aclexplode(c.relacl) a
            """
        ).fetchall()
        names = {
            scalar(owner, "SELECT pg_get_userbyid(%s)", (oid,)) for (oid,) in grantees if oid != 0
        }
        assert (0,) not in grantees  # 0 is PUBLIC
        assert names <= {APP_ROLE, scalar(owner, "SELECT current_user")}

    def test_the_runtime_role_may_use_the_schema_but_not_create_in_it_or_elsewhere(
        self, owner: Connection
    ) -> None:
        def can(kind: str, name: str, privilege: str) -> bool:
            return bool(
                scalar(
                    owner, f"SELECT has_{kind}_privilege(%s, %s, %s)", (APP_ROLE, name, privilege)
                )
            )

        assert can("schema", "dailydigest", "USAGE")
        assert not can("schema", "dailydigest", "CREATE")
        assert not can("schema", "public", "CREATE")
        assert not can("database", scalar(owner, "SELECT current_database()"), "CREATE")

    def test_the_runtime_role_cannot_change_or_remove_what_exists(self, app: Connection) -> None:
        denied = psycopg.errors.InsufficientPrivilege
        refused(app, denied, "ALTER TABLE dailydigest.stories ADD COLUMN extra integer")
        refused(app, denied, "ALTER TABLE dailydigest.stories DROP COLUMN canonical_title")
        refused(app, denied, "ALTER TABLE dailydigest.runs DISABLE TRIGGER ALL")
        refused(app, denied, "DROP TABLE dailydigest.stories")
        refused(app, denied, "DROP SCHEMA dailydigest CASCADE")
        refused(app, denied, "TRUNCATE dailydigest.stories")
        refused(app, denied, "DROP INDEX dailydigest.stories_first_seen_idx")
        refused(app, denied, "COMMENT ON TABLE dailydigest.stories IS 'changed'")

    def test_the_runtime_role_cannot_create_objects(self, app: Connection) -> None:
        denied = psycopg.errors.InsufficientPrivilege
        refused(app, denied, "CREATE TABLE dailydigest.extra (id integer)")
        refused(app, denied, "CREATE TABLE public.extra (id integer)")
        refused(app, denied, "CREATE SCHEMA extra")

    def test_the_runtime_role_cannot_widen_its_own_grants(
        self, owner: Connection, app: Connection
    ) -> None:
        def held() -> set[tuple[str, str]]:
            return {
                (table, privilege)
                for table in TABLES
                for privilege in ALL_PRIVILEGES
                if scalar(
                    owner,
                    "SELECT has_table_privilege(%s, %s, %s)",
                    (APP_ROLE, f"dailydigest.{table}", privilege),
                )
            }

        before = held()
        # PostgreSQL does not raise for a GRANT by a role without grant option: it warns
        # that nothing was granted. So the proof is that nothing changed.
        app.execute(f"GRANT DELETE ON dailydigest.stories TO {APP_ROLE}")
        app.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA dailydigest TO {APP_ROLE}")

        assert held() == before
        refused(app, psycopg.errors.InsufficientPrivilege, "DELETE FROM dailydigest.stories")

    def test_the_runtime_role_cannot_delete_anything(self, app: Connection) -> None:
        denied = psycopg.errors.InsufficientPrivilege
        for table in sorted(TABLES - {"schema_migrations"}):
            refused(app, denied, f"DELETE FROM dailydigest.{table}")

    def test_history_is_append_only_for_the_runtime_role(self, app: Connection) -> None:
        denied = psycopg.errors.InsufficientPrivilege
        refused(app, denied, "UPDATE dailydigest.story_milestones SET description = 'edited'")
        refused(app, denied, "UPDATE dailydigest.story_sources SET title = 'edited'")
        refused(app, denied, "UPDATE dailydigest.verified_developments SET headline = 'edited'")
        refused(app, denied, "UPDATE dailydigest.digests SET status = 'LOW_NEWS'")
        refused(app, denied, "UPDATE dailydigest.collision_decisions SET reason = 'edited'")
        refused(app, denied, "UPDATE dailydigest.run_attempts SET error = 'edited'")
        refused(app, denied, "UPDATE dailydigest.domain_runs SET domain = 'edited'")
        refused(app, denied, "UPDATE dailydigest.artifacts SET deleted_at = now()")
        refused(app, denied, "UPDATE dailydigest.imports SET status = 'edited'")
        refused(app, denied, "UPDATE dailydigest.provider_calls SET stage = 'edited'")

    def test_the_duplicate_cache_is_insert_only_for_the_runtime_role(self, app: Connection) -> None:
        denied = psycopg.errors.InsufficientPrivilege
        refused(app, denied, "UPDATE dailydigest.duplicate_adjudications SET verdict = 'SAME'")
        refused(app, denied, "DELETE FROM dailydigest.duplicate_adjudications")

    def test_the_runtime_role_can_read_but_never_write_migration_bookkeeping(
        self, app: Connection
    ) -> None:
        assert scalar(app, "SELECT count(*) FROM dailydigest.schema_migrations") >= 1
        denied = psycopg.errors.InsufficientPrivilege
        refused(app, denied, "INSERT INTO dailydigest.schema_migrations VALUES ('9999', 'x', 'y')")
        refused(app, denied, "UPDATE dailydigest.schema_migrations SET name = 'x'")

    def test_the_runtime_role_cannot_apply_migrations(self, app: Connection) -> None:
        with pytest.raises(psycopg.Error):
            migrate(app)

    def test_the_runtime_role_cannot_add_or_remove_the_version_row(self, app: Connection) -> None:
        denied = psycopg.errors.InsufficientPrivilege
        refused(
            app,
            denied,
            "INSERT INTO dailydigest.runtime_state (id, version, ledger_version) VALUES (2, 0, 0)",
        )
        refused(app, denied, "DELETE FROM dailydigest.runtime_state")


# ---------------------------------------------------------------------------
# What the runtime role is meant to do, and the invariants the schema keeps
# ---------------------------------------------------------------------------


class TestRuntimeWork:
    def test_a_whole_completion_can_be_written_and_read_back(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)

            row = app.execute(
                "SELECT applied_event_id, applied_milestone_id "
                "FROM dailydigest.verified_developments WHERE candidate_id = %s",
                (chain.candidate_id,),
            ).fetchone()
            story = app.execute(
                "SELECT event_date, current_status FROM dailydigest.stories WHERE event_id = %s",
                (chain.event_id,),
            ).fetchone()
            artifact = scalar(app, "SELECT max(artifact_id) FROM dailydigest.artifacts")

        assert row == (chain.event_id, chain.milestone_id)
        assert story == (None, "ACTIVE")  # an unknown occurrence date stays unknown
        assert artifact >= 1  # an identity column needs no sequence privilege
        assert scalar(app, "SELECT count(*) FROM dailydigest.runs") == 0  # rolled back

    def test_the_version_check_lets_exactly_one_of_two_commits_win(self, app: Connection) -> None:
        # Every commit moves version; a commit that changed stories also moves
        # ledger_version to the version it writes.
        ledger_commit = (
            "UPDATE dailydigest.runtime_state SET version = version + 1, "
            "ledger_version = version + 1, updated_at = now() WHERE id = 1 AND version = %s"
        )
        other_commit = (
            "UPDATE dailydigest.runtime_state SET version = version + 1, updated_at = now() "
            "WHERE id = 1 AND version = %s"
        )
        with app.transaction(force_rollback=True):
            first = app.execute(ledger_commit, (0,)).rowcount
            second = app.execute(ledger_commit, (0,)).rowcount  # the loser holds the old base
            third = app.execute(other_commit, (1,)).rowcount  # a run that changed no story
            state = app.execute("SELECT version, ledger_version FROM dailydigest.runtime_state")

            assert state.fetchone() == (
                2,
                1,
            )  # ledger_version: the last commit that changed stories

        assert (first, second, third) == (1, 0, 1)

    def test_a_failed_attempt_moves_the_version_and_leaves_the_ledger_version(
        self, app: Connection
    ) -> None:
        with app.transaction(force_rollback=True):
            app.execute("UPDATE dailydigest.runtime_state SET version = 4, ledger_version = 3")
            app.execute(
                "UPDATE dailydigest.runtime_state SET version = version + 1 "
                "WHERE id = 1 AND version = 4"
            )
            row = app.execute("SELECT version, ledger_version FROM dailydigest.runtime_state")

            assert row.fetchone() == (5, 3)

    def test_the_duplicate_cache_is_insert_only_and_keeps_every_model_and_prompt(
        self, app: Connection
    ) -> None:
        add = (
            "INSERT INTO dailydigest.duplicate_adjudications "
            "(fingerprint, verdict, reason, model, prompt_sha256, headlines, urls) "
            "VALUES (%s, %s, 'r', %s, %s, '[]', '[]') ON CONFLICT DO NOTHING"
        )
        fingerprint = "dfp_" + "c" * 32
        with app.transaction(force_rollback=True):
            app.execute(add, (fingerprint, "UNCERTAIN", "luna", "p1"))
            again = app.execute(add, (fingerprint, "SAME_DEVELOPMENT", "luna", "p1")).rowcount
            app.execute(add, (fingerprint, "DIFFERENT_DEVELOPMENT", "luna", "p2"))
            app.execute(add, (fingerprint, "SAME_DEVELOPMENT", "other-model", "p1"))
            stored = app.execute(
                "SELECT model, prompt_sha256, verdict FROM dailydigest.duplicate_adjudications "
                "ORDER BY model, prompt_sha256"
            ).fetchall()

        assert again == 0  # the earlier decision stands: it is never replaced
        assert stored == [
            ("luna", "p1", "UNCERTAIN"),
            ("luna", "p2", "DIFFERENT_DEVELOPMENT"),
            ("other-model", "p1", "SAME_DEVELOPMENT"),
        ]

    def test_the_cache_is_looked_up_by_fingerprint_model_and_prompt(
        self, owner: Connection
    ) -> None:
        key = scalar(
            owner,
            """
            SELECT array_agg(a.attname ORDER BY k.ord) FROM pg_constraint c
            CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(num, ord)
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.num
            WHERE c.conrelid = 'dailydigest.duplicate_adjudications'::regclass AND c.contype = 'p'
            """,
        )
        assert key == ["fingerprint", "model", "prompt_sha256"]

    def test_a_run_is_updated_in_place_when_a_blocked_day_is_retried(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row(status="BLOCKED"))
            app.execute(
                "UPDATE dailydigest.runs SET status = 'COMPLETED', updated_at = now() "
                "WHERE run_id = %s",
                (RUN_ID,),
            )
            assert scalar(app, "SELECT status FROM dailydigest.runs") == "COMPLETED"

    def test_an_abandoned_run_records_why(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(
                app,
                "runs",
                **run_row(status="ABANDONED", resolution="closed by hand", resolved_at=NOW),
            )
            assert scalar(app, "SELECT resolution FROM dailydigest.runs") == "closed by hand"


class TestInvariants:
    def violates(self, app: Connection, table: str, constraint: str, **row: Any) -> None:
        assert_violates(app, table, constraint, **row)

    def test_a_run_has_one_digest(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            Chain(app)
            self.violates(app, "digests", "digests_run_id_key", **digest_row(new_digest_id()))

    def test_a_run_has_a_whole_window(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            self.violates(
                app,
                "runs",
                "runs_window_length",
                **run_row(window_end=datetime(2026, 9, 30, 21, 0, tzinfo=UTC)),
            )
            self.violates(app, "runs", "runs_window_length", **run_row(kind="weekly"))

    def test_a_weekly_window_is_seven_days(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(
                app,
                "runs",
                **run_row(
                    "shadow-weekly-2026-09-27-2026-10-04-asia-dubai",
                    kind="weekly",
                    window_start=datetime(2026, 9, 26, 20, 0, tzinfo=UTC),
                    window_end=datetime(2026, 10, 3, 20, 0, tzinfo=UTC),
                ),
            )

    def test_a_window_is_run_once_per_mode(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row())
            self.violates(app, "runs", "runs_window_key", **run_row("another-id"))

    def test_only_an_abandoned_run_has_a_resolution(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            self.violates(app, "runs", "runs_abandoned_iff_resolved", **run_row(status="ABANDONED"))
            self.violates(
                app,
                "runs",
                "runs_abandoned_iff_resolved",
                **run_row(resolution="why", resolved_at=NOW),
            )

    def test_a_story_cannot_be_updated_before_it_was_first_seen(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            self.violates(
                app,
                "stories",
                "stories_update_not_before_first_seen",
                **story_row(
                    new_story_event_id(), last_material_update=datetime(2020, 1, 1, tzinfo=UTC)
                ),
            )

    def test_one_indicator_and_period_is_one_story(self, app: Connection) -> None:
        release = {"release_indicator_id": "uae-gdp", "release_reference_period": "2026"}
        with app.transaction(force_rollback=True):
            insert(app, "stories", **story_row(new_story_event_id(), **release))
            self.violates(
                app,
                "stories",
                "stories_release_identity_key",
                **story_row(new_story_event_id(), **release),
            )
            insert(
                app,
                "stories",
                **story_row(
                    new_story_event_id(),
                    release_indicator_id="uae-gdp",
                    release_reference_period="2027",
                ),
            )
            self.violates(
                app,
                "stories",
                "stories_release_identity_complete",
                **story_row(new_story_event_id(), release_indicator_id="uae-gdp"),
            )

    def test_ids_must_have_the_applications_shape(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            self.violates(app, "stories", "stories_event_id_check", **story_row("evt_not-a-uuid"))
            self.violates(
                app,
                "stories",
                "stories_event_id_check",
                **story_row(new_story_event_id().replace("evt_", "cnd_")),
            )

    def test_a_milestone_has_one_place_in_its_storys_history(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)
            self.violates(
                app,
                "story_milestones",
                "story_milestones_order_key",
                **milestone_row(new_milestone_id(), chain.event_id),
            )

    def test_a_milestone_belongs_to_an_existing_story(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row())
            with pytest.raises(psycopg.errors.ForeignKeyViolation), app.transaction():
                insert(
                    app,
                    "story_milestones",
                    **milestone_row(new_milestone_id(), new_story_event_id()),
                )

    def test_a_source_is_on_a_story_once(self, app: Connection) -> None:
        source = {"url": "https://a.example/x", "dedupe_key": "https://a.example/x",
                  "title": "t", "publisher": "p", "tier": "TIER_1", "source_type": "NEWS_MEDIA",
                  "retrieved_at": NOW}  # fmt: skip
        with app.transaction(force_rollback=True):
            event_id = new_story_event_id()
            insert(app, "stories", **story_row(event_id))
            insert(app, "story_sources", event_id=event_id, seq=0, **source)
            self.violates(
                app, "story_sources", "story_sources_dedupe_key", event_id=event_id, seq=1, **source
            )

    @pytest.mark.parametrize(
        ("constraint", "fields"),
        [
            ("verified_story_match", {"decision": "UPDATE"}),
            ("verified_story_match", {"decision": "DUPLICATE", "report_eligible": False}),
            ("verified_not_reportable", {"decision": "REJECT"}),
            ("verified_not_reportable", {"decision": "STALE"}),
            ("verified_plan_applied", {"plan_action": "CREATE", "plan_new_status": "ACTIVE"}),
            ("verified_plan_applied", {"plan_action": "UPDATE"}),
        ],
    )
    def test_a_verdict_cannot_contradict_the_rules_verification_enforces(
        self, app: Connection, constraint: str, fields: dict[str, Any]
    ) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)
            self.violates(
                app,
                "verified_developments",
                constraint,
                **verified_row(new_candidate_id(), chain.research_run_id, ordinal=5, **fields),
            )

    def test_a_new_development_matches_no_story(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)
            self.violates(
                app,
                "verified_developments",
                "verified_story_match",
                **verified_row(
                    new_candidate_id(),
                    chain.research_run_id,
                    ordinal=5,
                    decision="NEW",
                    canonical_event_id=chain.event_id,
                ),
            )

    def test_an_update_applies_to_the_story_it_matched(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)
            second = new_milestone_id()
            insert(
                app,
                "story_milestones",
                **milestone_row(second, chain.event_id, seq=1, decision="UPDATE"),
            )
            insert(
                app,
                "verified_developments",
                **verified_row(
                    new_candidate_id(),
                    chain.research_run_id,
                    ordinal=5,
                    decision="UPDATE",
                    canonical_event_id=chain.event_id,
                    plan_action="UPDATE",
                    plan_target_event_id=chain.event_id,
                    applied_event_id=chain.event_id,
                    applied_milestone_id=second,
                ),
            )
            other = new_story_event_id()
            insert(app, "stories", **story_row(other))
            self.violates(
                app,
                "verified_developments",
                "verified_plan_applied",
                **verified_row(
                    new_candidate_id(),
                    chain.research_run_id,
                    ordinal=6,
                    decision="UPDATE",
                    canonical_event_id=chain.event_id,
                    plan_action="UPDATE",
                    plan_target_event_id=chain.event_id,
                    applied_event_id=other,
                    applied_milestone_id=new_milestone_id(),
                ),
            )

    def test_one_milestone_is_the_product_of_one_verdict(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)
            self.violates(
                app,
                "verified_developments",
                "verified_developments_milestone_key",
                **verified_row(
                    new_candidate_id(),
                    chain.research_run_id,
                    ordinal=5,
                    plan_action="CREATE",
                    plan_new_status="ACTIVE",
                    applied_event_id=chain.event_id,
                    applied_milestone_id=chain.milestone_id,
                ),
            )

    def test_a_verdict_keeps_its_place_in_its_domain_runs_verification_order(
        self, app: Connection
    ) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)
            self.violates(
                app,
                "verified_developments",
                "verified_ordinal_key",
                **verified_row(new_candidate_id(), chain.research_run_id, ordinal=0),
            )
            insert(app, "runs", **run_row("another-run", run_date=date(2026, 10, 2),
                   window_start=datetime(2026, 9, 30, 20, 0, tzinfo=UTC),
                   window_end=datetime(2026, 10, 1, 20, 0, tzinfo=UTC)))  # fmt: skip
            with pytest.raises(psycopg.errors.ForeignKeyViolation), app.transaction():
                insert(
                    app,
                    "verified_developments",
                    **verified_row(
                        new_candidate_id(), chain.research_run_id, ordinal=7, run_id="another-run"
                    ),
                )

    def test_a_verdict_confidence_is_a_probability(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)
            self.violates(
                app,
                "verified_developments",
                "verified_developments_confidence_check",
                **verified_row(
                    new_candidate_id(), chain.research_run_id, ordinal=5, confidence=1.5
                ),
            )

    def test_the_version_row_stays_one_row_and_the_ledger_never_outruns_the_version(
        self, owner: Connection, app: Connection
    ) -> None:
        second_row = (
            "INSERT INTO dailydigest.runtime_state (id, version, ledger_version) VALUES (2, 0, 0)"
        )
        with (
            owner.transaction(force_rollback=True),
            pytest.raises(psycopg.errors.CheckViolation),
            owner.transaction(),
        ):
            owner.execute(second_row)
        with app.transaction(force_rollback=True):
            with pytest.raises(psycopg.errors.CheckViolation) as caught, app.transaction():
                app.execute("UPDATE dailydigest.runtime_state SET ledger_version = 5, version = 1")
            assert caught.value.diag.constraint_name == "runtime_state_ledger_within_version"

    def test_a_collision_decision_names_one_pair_and_one_decision(self, app: Connection) -> None:
        decision: dict[str, Any] = {
            "fingerprint": "cfp_" + "d" * 32,
            "run_id": RUN_ID,
            "decision": "ALLOW_DISTINCT",
            "reviewer": "operator",
            "reason": "reviewed",
            "decided_at": NOW,
            "headlines": Jsonb(["a", "b"]),
            "sources": Jsonb([["https://a.example/"], ["https://b.example/"]]),
        }
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row())
            insert(app, "collision_decisions", **decision)
            self.violates(app, "collision_decisions", "collision_decisions_pkey", **decision)
            self.violates(
                app,
                "collision_decisions",
                "collision_decisions_decision_check",
                **{**decision, "fingerprint": "cfp_" + "e" * 32, "decision": "ALLOW_ALL"},
            )
            self.violates(
                app,
                "collision_decisions",
                "collision_decisions_fingerprint_check",
                **{**decision, "fingerprint": "cfp_short"},
            )
            self.violates(
                app,
                "collision_decisions",
                "collision_decisions_headlines_check",
                **{**decision, "fingerprint": "cfp_" + "f" * 32, "headlines": Jsonb(["only one"])},
            )

    def test_an_artifact_path_is_indexed_once(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            Chain(app)
            row = artifact_row(relative_path="digests/fixed.md")
            insert(app, "artifacts", **row)
            self.violates(app, "artifacts", "artifacts_path_key", **row)

    def test_an_artifact_belongs_to_an_attempt_that_exists(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            Chain(app)  # run RUN_ID has attempt 1 only
            insert(app, "artifacts", **artifact_row(attempt_number=1))
            with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught, app.transaction():
                insert(app, "artifacts", **artifact_row(attempt_number=2))
            assert caught.value.diag.constraint_name == "artifacts_attempt_fk"
            with pytest.raises(psycopg.errors.ForeignKeyViolation), app.transaction():
                insert(app, "artifacts", **artifact_row(run_id="no-such-run"))

    @pytest.mark.parametrize("outcome", sorted(str(o) for o in STATUS_OF))
    def test_an_attempt_may_record_each_outcome_the_application_persists(
        self, app: Connection, outcome: str
    ) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row())
            insert(app, "run_attempts", **attempt_row(outcome=outcome))

    @pytest.mark.parametrize(
        "outcome",
        [
            "ALREADY_COMPLETED",  # a no-op: nothing is recorded
            "ABANDONED",
            "WAITING_ON_BLOCKED",
            "WAITING_ON_DAILY",
            "DECISION_RECORDED",
            "FAILED_CONFIG",  # refusals and failures before any work
            "FAILED_STATE_PERSISTENCE",
            "RUNNING",
            "completed",
            "",
        ],
    )
    def test_an_attempt_records_only_outcomes_the_application_persists(
        self, app: Connection, outcome: str
    ) -> None:
        with app.transaction(force_rollback=True):
            insert(app, "runs", **run_row())
            self.violates(
                app, "run_attempts", "run_attempts_outcome_check", **attempt_row(outcome=outcome)
            )

    def test_the_persisted_outcomes_are_exactly_the_applications(self, owner: Connection) -> None:
        definition = scalar(
            owner,
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = 'run_attempts_outcome_check'",
        )
        allowed = set(re.findall(r"'([A-Z_]+)'", definition))
        assert allowed == {str(outcome) for outcome in STATUS_OF}

    def test_a_domain_runs_place_in_the_order_is_unique_and_not_negative(
        self, app: Connection
    ) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)  # LOGISTICS at position 0 of attempt 1
            self.violates(
                app,
                "domain_runs",
                "domain_runs_position_key",
                **domain_row(new_research_run_id(), domain="SHIPPING_MARITIME", position=0),
            )
            self.violates(
                app,
                "domain_runs",
                "domain_runs_domain_key",
                **domain_row(new_research_run_id(), domain="LOGISTICS", position=1),
            )
            self.violates(
                app,
                "domain_runs",
                "domain_runs_position_check",
                **domain_row(new_research_run_id(), domain="SHIPPING_MARITIME", position=-1),
            )
            insert(
                app,
                "domain_runs",
                **domain_row(new_research_run_id(), domain="SHIPPING_MARITIME", position=1),
            )
            assert chain.research_run_id  # the first domain run is untouched

    def test_a_verdict_cannot_point_at_another_storys_milestone(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)  # story A, with milestone mA
            other = new_story_event_id()
            other_milestone = new_milestone_id()
            insert(app, "stories", **story_row(other))
            insert(app, "story_milestones", **milestone_row(other_milestone, other))

            # An UPDATE of story A that names story B's milestone.
            with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught, app.transaction():
                insert(
                    app,
                    "verified_developments",
                    **verified_row(
                        new_candidate_id(),
                        chain.research_run_id,
                        ordinal=5,
                        decision="UPDATE",
                        canonical_event_id=chain.event_id,
                        plan_action="UPDATE",
                        plan_target_event_id=chain.event_id,
                        applied_event_id=chain.event_id,
                        applied_milestone_id=other_milestone,
                    ),
                )
            assert caught.value.diag.constraint_name == "verified_applied_milestone_fk"

            # A CREATE that names a milestone no story has.
            with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught, app.transaction():
                insert(
                    app,
                    "verified_developments",
                    **verified_row(
                        new_candidate_id(),
                        chain.research_run_id,
                        ordinal=6,
                        plan_action="CREATE",
                        plan_new_status="ACTIVE",
                        applied_event_id=other,
                        applied_milestone_id=new_milestone_id(),
                    ),
                )
            assert caught.value.diag.constraint_name == "verified_applied_milestone_fk"

            # The matching pair is accepted.
            insert(
                app,
                "verified_developments",
                **verified_row(
                    new_candidate_id(),
                    chain.research_run_id,
                    ordinal=7,
                    plan_action="CREATE",
                    plan_new_status="ACTIVE",
                    applied_event_id=other,
                    applied_milestone_id=other_milestone,
                ),
            )

    def test_only_a_story_and_milestone_together_can_be_applied(self, app: Connection) -> None:
        with app.transaction(force_rollback=True):
            chain = Chain(app)
            for fields in (
                {"applied_event_id": chain.event_id},
                {"applied_milestone_id": chain.milestone_id},
            ):
                self.violates(
                    app,
                    "verified_developments",
                    "verified_plan_applied",
                    **verified_row(
                        new_candidate_id(),
                        chain.research_run_id,
                        ordinal=5,
                        plan_action="CREATE",
                        plan_new_status="ACTIVE",
                        **fields,
                    ),
                )
