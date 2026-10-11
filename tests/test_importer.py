"""Reading a Git/file shadow state for import (ADR-0031 s.16), without a server.

Every state here is produced by the real orchestrator (``tests/factories_import.py``). The
tests prove that what the importer would write is the logical state, with provenance resolved
exactly, and that anything doubtful refuses the import instead of being guessed.
"""

import json
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from daily_digest.models.enums import MonitoringDomain
from daily_digest.shadow import importer as importer_module
from daily_digest.shadow.equivalence import (
    InputConfig,
    Mismatch,
    compare,
    compare_inputs,
    input_mismatches,
    week_ends,
)
from daily_digest.shadow.importer import (
    GAPS,
    GitSource,
    SourceBundle,
    SourceStateError,
    _check_release_identities,
    _Provenance,
    _status_entries,
    build_rows,
    git_source,
    prepare,
    provenance_checksums,
    read_source,
    source_counts,
    source_fingerprint,
    view_of_bundle,
    without_tokens,
)
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.records import Outcome, RunStatus
from tests.factories_import import (
    CI,
    LOGISTICS,
    MACRO,
    Source,
    commit_state,
    days_with_updates,
    eventful,
    init_repo,
    new_source,
    week_with_a_weekly,
)
from tests.factories_shadow import git
from tests.test_duplicate_adjudication import PAIR, _limad_pages
from tests.test_shadow_orchestrator import DAY1, gwc_park, macro_forecast

REPO = Path(__file__).resolve().parent.parent
NO_STORY = "evt_00000000-0000-7000-8000-000000000000"
NO_RUN = "run_00000000-0000-7000-8000-000000000000"
OTHER_MILESTONE = "mst_22222222-2222-7222-8222-222222222222"
OTHER_STORY = "evt_11111111-1111-7111-8111-111111111111"
RUN1 = "shadow-daily-2026-10-01-asia-dubai"


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture
def source(tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch) -> Source:
    return days_with_updates(tmp_path, registries, monkeypatch)


# ---------------------------------------------------------------------------
# What a state becomes
# ---------------------------------------------------------------------------


class TestADailyHistory:
    def test_the_rows_hold_the_logical_state_with_every_id_preserved(self, source: Source) -> None:
        bundle = read_source(source.root)
        rows = build_rows(bundle)

        assert rows.counts() == {
            "runs": 3,
            "run_attempts": 3,
            "domain_runs": 21,
            "stories": 3,
            "story_milestones": 4,
            "story_sources": 4,
            "digests": 3,
            "verified_developments": 5,
            "artifacts": rows.counts()["artifacts"],
            "collision_decisions": 0,
            "duplicate_adjudications": 0,
        }
        ledger = {s.event_id: s for s in source.store.stories()}
        assert [r["event_id"] for r in rows.stories] == sorted(ledger)  # canonical id order
        assert {r["milestone_id"] for r in rows.story_milestones} == {
            m.milestone_id for s in ledger.values() for m in s.milestones
        }
        # milestone order within a story is preserved as seq
        for story in ledger.values():
            seqs = [r for r in rows.story_milestones if r["event_id"] == story.event_id]
            assert [r["milestone_id"] for r in seqs] == [m.milestone_id for m in story.milestones]
            assert [r["seq"] for r in seqs] == list(range(len(seqs)))

    def test_each_applied_verdict_names_its_story_and_milestone_exactly(
        self, source: Source
    ) -> None:
        rows = build_rows(read_source(source.root))
        applied = [r for r in rows.verified_developments if r["plan_action"] != "NONE"]

        assert len(applied) == 4
        milestone_ids = [r["milestone_id"] for r in rows.story_milestones]
        assert sorted(r["applied_milestone_id"] for r in applied) == sorted(milestone_ids)
        update = next(r for r in applied if r["plan_action"] == "UPDATE")
        assert update["applied_event_id"] == update["plan_target_event_id"]
        assert update["canonical_event_id"] == update["applied_event_id"]
        creates = [r for r in applied if r["plan_action"] == "CREATE"]
        assert len({r["applied_event_id"] for r in creates}) == 3
        assert all(r["event_date_filled"] is None for r in applied)  # never recorded in Git

    def test_a_storys_runs_come_from_the_verdicts_that_built_it(self, source: Source) -> None:
        bundle = read_source(source.root)
        gwc = next(s for s in bundle.stories if "Ras Bu Fontas" in s.canonical_title)

        created, last = bundle.provenance[gwc.event_id]

        assert created == RUN1
        assert last == "shadow-daily-2026-10-02-asia-dubai"  # the UPDATE's day
        rows = {r["event_id"]: r for r in build_rows(bundle).stories}
        assert (rows[gwc.event_id]["created_run_id"], rows[gwc.event_id]["last_run_id"]) == (
            created,
            last,
        )

    def test_domain_runs_keep_the_callers_order_and_verdicts_their_ordinals(
        self, source: Source
    ) -> None:
        rows = build_rows(read_source(source.root))
        first = [r for r in rows.domain_runs if r["run_id"] == RUN1]

        assert [r["position"] for r in first] == list(range(7))
        assert [r["domain"] for r in first] == [str(d) for d in MonitoringDomain]
        assert all(r["attempt_number"] == 1 for r in first)
        by_run: dict[str, list[int]] = {}
        for verdict in rows.verified_developments:
            by_run.setdefault(verdict["research_run_id"], []).append(verdict["ordinal"])
        assert all(ordinals == list(range(len(ordinals))) for ordinals in by_run.values())

    def test_the_opaque_git_tokens_become_null_and_are_kept_in_the_provenance(
        self, source: Source
    ) -> None:
        bundle = read_source(source.root)
        rows = build_rows(bundle)

        assert all(r["ledger_version_before"] is None for r in rows.runs)
        assert all(r["ledger_version_after"] is None for r in rows.runs)
        assert all(r["base_version"] is None for r in rows.run_attempts)
        tokens = bundle.run_tokens[RUN1]
        assert tokens["ledger_before"] == bundle.records[RUN1].shadow_ledger_before
        assert tokens["base_commits"] == {"1": bundle.records[RUN1].attempts[0].base_commit}
        record = without_tokens(bundle.records[RUN1])
        assert record.shadow_ledger_before is None
        assert all(a.base_commit is None for a in record.attempts)

    def test_the_versions_follow_the_outcomes(self, source: Source) -> None:
        versions = read_source(source.root).versions

        # three attempts; the third (a quiet day) changed no story
        assert (versions.version, versions.ledger_version) == (3, 2)
        assert versions.last_run_id == "shadow-daily-2026-10-03-asia-dubai"

    def test_each_run_has_its_digest_indexed_under_its_directory_and_its_review(
        self, source: Source
    ) -> None:
        bundle = read_source(source.root)
        rows = build_rows(bundle)

        digests = {r["run_id"]: r for r in rows.digests}
        assert set(digests) == set(bundle.records)
        kinds = {(a["kind"], a["retention_class"]) for a in rows.artifacts}
        assert ("digest_json", "permanent") in kinds and ("review", "standard") in kinds
        assert ("results", "diagnostic") in kinds
        for record in bundle.records.values():
            assert record.digest_dir is not None
            indexed = [
                a["relative_path"]
                for a in rows.artifacts
                if a["digest_id"] == digests[record.run_id]["digest_id"]
            ]
            assert indexed and all(p.startswith(record.digest_dir + "/") for p in indexed)

    def test_a_verdict_that_applies_nothing_is_stored_without_a_story(self, source: Source) -> None:
        rows = build_rows(read_source(source.root))

        (rejected_row,) = [r for r in rows.verified_developments if r["decision"] == "REJECT"]

        assert rejected_row["plan_action"] == "NONE"
        assert (
            rejected_row["applied_event_id"] is None
            and rejected_row["applied_milestone_id"] is None
        )

    def test_the_counts_and_the_provenance_name_what_was_imported(self, source: Source) -> None:
        bundle = read_source(source.root)
        rows = build_rows(bundle)

        counts = source_counts(bundle, rows)
        checks = provenance_checksums(bundle, None, bundle.root)

        assert counts["runs_by_status"] == {"COMPLETED": 3}
        assert counts["verdicts_by_decision"] == {"NEW": 3, "REJECT": 1, "UPDATE": 1}
        assert counts["plans_by_action"] == {"CREATE": 3, "NONE": 1, "UPDATE": 1}
        assert (counts["version"], counts["ledger_version"]) == (3, 2)
        assert checks["fingerprint"] == bundle.fingerprint and checks["source_commit"] is None
        assert checks["gaps"] == list(GAPS) and set(checks["run_tokens"]) == set(bundle.records)


class TestAWeek:
    def test_a_weekly_is_a_run_with_a_digest_and_no_domain_runs(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        weekly = week_with_a_weekly(tmp_path, registries, monkeypatch)
        bundle = read_source(weekly.root)
        rows = build_rows(bundle)

        run_id = next(r for r in bundle.records if r.startswith("shadow-weekly-"))
        assert [r for r in rows.domain_runs if r["run_id"] == run_id] == []
        assert next(d for d in rows.digests if d["run_id"] == run_id)["digest_type"] == "WEEKLY"
        assert (bundle.versions.version, bundle.versions.ledger_version) == (8, 3)
        assert bundle.versions.last_run_id == run_id  # the weekly was the last attempt
        assert len(bundle.stories) == 2  # the weekly wrote none


class TestEverythingAnImporterMustCarry:
    @pytest.fixture
    def history(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> SourceBundle:
        return read_source(eventful(tmp_path, registries, monkeypatch).root)

    def test_attempts_keep_their_order_outcomes_and_waivers(self, history: SourceBundle) -> None:
        rows = build_rows(history)

        by_run: dict[str, list[tuple[int, str]]] = {}
        for row in rows.run_attempts:
            by_run.setdefault(row["run_id"], []).append((row["number"], row["outcome"]))
        assert by_run[RUN1] == [(1, "BLOCKED_COLLISION"), (2, "COMPLETED")]
        assert by_run["shadow-daily-2026-10-02-asia-dubai"] == [
            (1, "FAILED_PROVIDER"),
            (2, "COMPLETED"),
        ]
        assert "shadow-daily-2026-10-03-asia-dubai" not in by_run  # abandoned: no attempt
        failed = next(r for r in rows.run_attempts if r["outcome"] == "FAILED_PROVIDER")
        assert failed["error"] and failed["error_classification"]

    def test_an_earlier_attempts_domain_runs_are_imported_with_a_provable_finish(
        self, history: SourceBundle
    ) -> None:
        rows = build_rows(history)
        earlier = [r for r in rows.domain_runs if r["run_id"] == RUN1 and r["attempt_number"] == 1]

        assert earlier and any(r["preflight"] == "blocked" for r in earlier)
        assert [r["position"] for r in earlier] == list(range(len(earlier)))
        assert all(r["started_at"] <= r["finished_at"] for r in earlier)
        # a blocked domain applied nothing
        blocked = [r for r in earlier if r["preflight"] == "blocked"]
        assert all(r["created"] == 0 and r["updated"] == 0 for r in blocked)
        # verdicts are canonical only for the COMPLETED attempt
        completed = {
            r["research_run_id"]
            for r in rows.domain_runs
            if r["run_id"] == RUN1 and r["attempt_number"] == 2
        }
        stored = {v["research_run_id"] for v in rows.verified_developments if v["run_id"] == RUN1}
        assert stored and stored <= completed

    def test_decisions_the_abandoned_day_and_the_cache_come_through(
        self, history: SourceBundle
    ) -> None:
        rows = build_rows(history)

        (decision,) = rows.collision_decisions
        assert decision["run_id"] == RUN1 and decision["reviewer"] == "operator"
        abandoned = next(r for r in rows.runs if r["status"] == "ABANDONED")
        assert abandoned["resolution"] == "not run" and abandoned["resolved_at"] is not None
        (cached,) = rows.duplicate_adjudications
        assert cached["verdict"] == "SAME_DEVELOPMENT" and cached["model"]
        assert "decided_at" not in cached  # the column default: the import time
        # 5 attempts + 1 abandonment + 1 decision, in time order
        assert (history.versions.version, history.versions.last_run_id) == (
            7,
            "shadow-daily-2026-10-04-asia-dubai",
        )

    def test_an_adjudicated_merge_is_one_story_with_its_sources(
        self, history: SourceBundle
    ) -> None:
        stake = next(s for s in history.stories if "AD Ports" in " ".join(s.entities))

        assert len(stake.sources) == 2 and len(stake.milestones) == 1


class TestBlockedAndFlaggedRuns:
    def test_a_blocked_latest_attempt_keeps_its_pairs_in_the_domain_run(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = new_source(tmp_path, registries, monkeypatch)
        both = [macro_forecast("imf", 3.4), macro_forecast("world-bank", 3.1)]
        blocked = source.day(DAY1, {MACRO: both, LOGISTICS: [gwc_park()]})
        assert blocked.outcome is Outcome.BLOCKED_COLLISION
        bundle = read_source(source.root)
        rows = build_rows(bundle)

        (run,) = rows.runs
        assert run["status"] == "BLOCKED"
        assert "pairs" not in run["summary"].obj["collision"]  # the domain run holds them
        (domain,) = [d for d in rows.domain_runs if d["preflight"] == "blocked"]
        pairs = domain["collisions"].obj
        assert [p["kind"] for p in pairs] == ["blocking"]
        assert pairs[0]["fingerprint"] == next(iter(bundle.records[RUN1].collision_pairs()))
        assert rows.stories == () and rows.verified_developments == ()  # nothing canonical
        assert (bundle.versions.version, bundle.versions.ledger_version) == (1, 0)

    def test_a_flagged_possible_duplicate_is_carried_as_a_flagged_pair(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = new_source(tmp_path, registries, monkeypatch)
        source.world.adjudications[PAIR] = {"verdict": "UNCERTAIN", "reason": "cannot tell"}
        assert source.day(DAY1, {CI: _limad_pages()}).outcome is Outcome.COMPLETED
        rows = build_rows(read_source(source.root))

        flagged = [
            pair
            for d in rows.domain_runs
            for pair in d["collisions"].obj
            if pair["kind"] == "flagged"
        ]
        assert len(flagged) == 1 and flagged[0]["fingerprint"].startswith("cfp_")
        assert sum(1 for d in rows.domain_runs if d["preflight"] == "flagged") == 1
        assert len(rows.stories) == 2  # separate stories, as the run applied them


# ---------------------------------------------------------------------------
# Refusals: nothing doubtful is imported
# ---------------------------------------------------------------------------


def edit_json(path: Path, change: Callable[[Any], None]) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def record_path(root: Path, run_id: str = RUN1) -> Path:
    return root / "shadow_runs" / run_id / "record.json"


class TestRefusals:
    def test_a_directory_that_is_not_shadow_state_is_refused(self, tmp_path: Path) -> None:
        (tmp_path / "state").mkdir()
        with pytest.raises(SourceStateError, match="is not shadow state"):
            read_source(tmp_path)

    def test_a_missing_ledger_is_refused(self, source: Source) -> None:
        (source.root / "state" / "story_ledger.jsonl").unlink()
        with pytest.raises(SourceStateError, match="does not exist"):
            read_source(source.root)

    def test_a_corrupt_ledger_or_record_is_refused_not_skipped(self, source: Source) -> None:
        with (source.root / "state" / "story_ledger.jsonl").open("a") as handle:
            handle.write("{not json}\n")
        with pytest.raises(SourceStateError, match="unreadable"):
            read_source(source.root)

    def test_a_ledger_that_is_not_what_the_last_run_left_is_refused(self, source: Source) -> None:
        ledger = source.root / "state" / "story_ledger.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        story = json.loads(lines[0])
        story["current_summary"] += " (edited by hand)"
        ledger.write_text("\n".join([json.dumps(story), *lines[1:]]) + "\n", encoding="utf-8")

        with pytest.raises(SourceStateError, match="the ledger file is"):
            read_source(source.root)

    def test_a_broken_ledger_chain_is_refused(self, source: Source) -> None:
        edit_json(
            record_path(source.root, "shadow-daily-2026-10-02-asia-dubai"),
            lambda r: r.update(shadow_ledger_before="0" * 64),
        )
        with pytest.raises(SourceStateError, match="started from"):
            read_source(source.root)

    def test_a_ledger_with_stories_and_no_completed_day_is_refused(
        self,
        source: Source,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        empty = new_source(tmp_path, registries, monkeypatch, name="empty")
        story = (source.root / "state" / "story_ledger.jsonl").read_text("utf-8").splitlines()[0]
        (empty.root / "state" / "story_ledger.jsonl").write_text(story + "\n", encoding="utf-8")

        with pytest.raises(SourceStateError, match="no completed day explains"):
            read_source(empty.root)

    def test_a_state_with_no_runs_at_all_is_importable_and_empty(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = read_source(new_source(tmp_path, registries, monkeypatch).root)
        rows = build_rows(bundle)

        assert rows.counts() == dict.fromkeys(rows.counts(), 0)
        assert (bundle.versions.version, bundle.versions.last_run_id) == (0, None)

    def test_a_run_directory_without_its_error_lists_still_imports_with_zero_errors(
        self, source: Source
    ) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        for ref in record["domain_runs"]:
            (source.root / ref["run_dir"] / "verification_errors.jsonl").unlink()

        rows = build_rows(read_source(source.root))

        assert all(
            r["errors"].obj["verification"] == 0 for r in rows.domain_runs if r["run_id"] == RUN1
        )

    def test_two_milestones_recorded_by_one_verdict_are_refused(self, source: Source) -> None:
        bundle = read_source(source.root)
        run_id, create = verdicts_of(bundle, RUN1, "CREATE")[0]
        story = next(s for s in bundle.stories if s.event_id == create.applied_event_id)
        twin = story.milestones[0].model_copy(update={"milestone_id": OTHER_MILESTONE})
        doubled = story.model_copy(update={"milestones": (*story.milestones, twin)})
        stories = tuple(doubled if s.event_id == story.event_id else s for s in bundle.stories)

        with pytest.raises(SourceStateError, match="milestones recorded by one verdict"):
            _Provenance(stories).resolve(create.event, create.plan, run_id)

    def test_a_missing_domain_run_directory_is_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        shutil.rmtree(source.root / record["domain_runs"][0]["run_dir"])
        with pytest.raises(SourceStateError, match="is missing"):
            read_source(source.root)

    def test_a_run_directory_holding_another_run_is_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        run_dir = source.root / record["domain_runs"][0]["run_dir"]
        edit_json(
            run_dir / "run.json",
            lambda r: r["research_run"].update(
                run_id="run_" + "0" * 8 + "-0000-7000-8000-" + "0" * 12
            ),
        )
        with pytest.raises(SourceStateError, match="holds run"):
            read_source(source.root)

    def test_facts_that_do_not_add_up_to_the_runs_own_totals_are_refused(
        self, source: Source
    ) -> None:
        edit_json(record_path(source.root), lambda r: r["summary"].update(searches=999_999))
        with pytest.raises(SourceStateError, match="the files give searches="):
            read_source(source.root)

    def test_a_summary_naming_other_domains_than_its_record_is_refused(
        self, source: Source
    ) -> None:
        edit_json(
            record_path(source.root), lambda r: r["summary"].update(domains_run=["LOGISTICS"])
        )
        with pytest.raises(SourceStateError, match="other domains"):
            read_source(source.root)

    def test_a_digest_directory_for_another_digest_is_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        digest = source.root / record["digest_dir"] / "daily_digest.json"

        def retarget(data: dict[str, Any]) -> None:
            data["digest_id"] = data["digest_id"][:-1] + (
                "0" if data["digest_id"][-1] != "0" else "1"
            )

        edit_json(digest, retarget)
        with pytest.raises(SourceStateError, match="holds digest"):
            read_source(source.root)

    def test_an_unreadable_digest_is_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        (source.root / record["digest_dir"] / "daily_digest.md").unlink()
        with pytest.raises(SourceStateError, match="digest is unreadable"):
            read_source(source.root)

    def test_a_digest_on_a_run_that_did_not_complete_is_refused(self, source: Source) -> None:
        edit_json(record_path(source.root), lambda r: r.update(digest_dir=None))
        with pytest.raises(SourceStateError, match="only"):
            read_source(source.root)

    def test_domain_runs_that_are_not_the_latest_attempts_are_refused(self, source: Source) -> None:
        edit_json(record_path(source.root), lambda r: r["domain_runs"].pop())
        with pytest.raises(SourceStateError, match="latest attempt"):
            read_source(source.root)

    def test_attempts_that_are_not_numbered_from_one_are_refused(self, source: Source) -> None:
        edit_json(record_path(source.root), lambda r: r["attempts"][0].update(number=2))
        with pytest.raises(SourceStateError, match="numbered"):
            read_source(source.root)

    def test_a_blocked_run_without_its_pairs_is_refused(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = new_source(tmp_path, registries, monkeypatch)
        both = [macro_forecast("imf", 3.4), macro_forecast("world-bank", 3.1)]
        source.day(DAY1, {MonitoringDomain.MACROECONOMICS_TRADE: both})
        edit_json(record_path(source.root), lambda r: r["summary"]["collision"].update(pairs=[]))
        with pytest.raises(SourceStateError, match="without the pairs"):
            read_source(source.root)

    def test_a_decision_for_an_unknown_run_is_refused(self, source: Source) -> None:
        decision = {
            "fingerprint": "cfp_" + "a" * 32,
            "run_id": "shadow-daily-2026-01-01-asia-dubai",
            "reviewer": "r",
            "reason": "r",
            "decided_at": "2026-10-01T00:00:00Z",
            "headlines": ["a", "b"],
            "sources": [["u"], ["v"]],
            "collision_reasons": ["x"],
        }
        path = source.root / "collision_decisions" / f"{decision['fingerprint']}.json"
        path.parent.mkdir()
        path.write_text(json.dumps(decision), encoding="utf-8")
        with pytest.raises(SourceStateError, match="unknown run"):
            read_source(source.root)

    def test_a_missing_plan_or_verdict_is_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        run_dir = source.root / record["domain_runs"][0]["run_dir"]
        results = run_dir / "verification_results.jsonl"
        plans = run_dir / "ledger_mutations.jsonl"
        results.write_text(results.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        original = plans.read_text(encoding="utf-8")
        plans.write_text(original + original.splitlines()[0] + "\n", encoding="utf-8")
        with pytest.raises(SourceStateError, match="lists a plan twice"):
            read_source(source.root)

    def test_a_plan_without_a_verdict_or_a_verdict_without_a_plan_is_refused(
        self, source: Source
    ) -> None:
        # The first completed day has verdicts in several domains; drop one plan, then one verdict.
        for record_file in (record_path(source.root),):
            record = json.loads(record_file.read_text(encoding="utf-8"))
            for ref in record["domain_runs"]:
                plans = source.root / ref["run_dir"] / "ledger_mutations.jsonl"
                if plans.read_text(encoding="utf-8").strip():
                    lines = plans.read_text(encoding="utf-8").splitlines()
                    plans.write_text("\n".join(lines[1:]) + ("\n" if lines[1:] else ""), "utf-8")
                    break
        with pytest.raises(SourceStateError, match="has no plan"):
            read_source(source.root)

    def test_extra_plans_without_verdicts_are_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        for ref in record["domain_runs"]:
            results = source.root / ref["run_dir"] / "verification_results.jsonl"
            lines = results.read_text(encoding="utf-8").splitlines()
            if lines:
                results.write_text("\n".join(lines[1:]) + ("\n" if lines[1:] else ""), "utf-8")
                break
        with pytest.raises(SourceStateError, match="has no verdict"):
            read_source(source.root)

    def test_unreadable_run_files_are_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        run_dir = source.root / record["domain_runs"][0]["run_dir"]
        (run_dir / "verification_usage.json").write_text("not json", encoding="utf-8")
        with pytest.raises(SourceStateError, match="unreadable"):
            read_source(source.root)

    def test_a_usage_file_that_is_not_usage_is_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        run_dir = source.root / record["domain_runs"][0]["run_dir"]
        (run_dir / "extraction_usage.json").write_text("{}", encoding="utf-8")
        with pytest.raises(SourceStateError, match="not a ProviderUsage"):
            read_source(source.root)

    def test_a_run_file_without_its_start_time_is_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        run_dir = source.root / record["domain_runs"][0]["run_dir"]
        edit_json(run_dir / "run.json", lambda r: r["research_run"].pop("started_at"))
        with pytest.raises(SourceStateError, match="started_at"):
            read_source(source.root)

    def test_unreadable_plans_or_verdicts_are_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        run_dir = source.root / record["domain_runs"][0]["run_dir"]
        (run_dir / "ledger_mutations.jsonl").write_text("{bad\n", encoding="utf-8")
        with pytest.raises(SourceStateError, match="is unreadable"):
            read_source(source.root)

    def test_unreadable_verdicts_are_refused(self, source: Source) -> None:
        record = json.loads(record_path(source.root).read_text(encoding="utf-8"))
        run_dir = source.root / record["domain_runs"][0]["run_dir"]
        (run_dir / "verification_results.jsonl").write_text("{bad\n", encoding="utf-8")
        with pytest.raises(SourceStateError, match="is unreadable"):
            read_source(source.root)


class TestTheAdjudicationCache:
    @pytest.fixture
    def cached(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> Source:
        return eventful(tmp_path, registries, monkeypatch)

    def entry(self, source: Source) -> Path:
        (path,) = (source.root / "duplicate_adjudications").glob("dfp_*.json")
        return path

    def test_a_file_that_is_not_an_adjudication_is_refused(self, cached: Source) -> None:
        self.entry(cached).write_text("[]", encoding="utf-8")
        with pytest.raises(SourceStateError, match="not a valid adjudication"):
            read_source(cached.root)

    def test_a_file_under_the_wrong_fingerprint_is_refused(self, cached: Source) -> None:
        path = self.entry(cached)
        path.rename(path.with_name("dfp_" + "b" * 32 + ".json"))
        with pytest.raises(SourceStateError, match="holds fingerprint"):
            read_source(cached.root)

    def test_a_cached_error_is_refused(self, cached: Source) -> None:
        edit_json(self.entry(cached), lambda a: a.update(error="boom"))
        with pytest.raises(SourceStateError, match="caches an error"):
            read_source(cached.root)


def verdicts_of(bundle: SourceBundle, run_suffix: str, action: str) -> list[Any]:
    item = next(a for a in bundle.attempts if a.run_id.endswith(run_suffix))
    assert item.outcome is not None
    return [
        (item.run_id, v)
        for d in item.outcome.domain_runs
        for v in d.verdicts
        if str(v.plan.action) == action
    ]


class TestProvenanceIsExact:
    def test_a_milestone_no_verdict_produced_refuses_the_import(self, source: Source) -> None:
        stories = read_source(source.root).stories
        with pytest.raises(SourceStateError, match="produced by no verdict"):
            _Provenance(stories).finish()

    def test_a_partly_accounted_ledger_is_refused(self, source: Source) -> None:
        bundle = read_source(source.root)
        provenance = _Provenance(bundle.stories)
        ((run_id, update),) = verdicts_of(bundle, "10-02-asia-dubai", "UPDATE")

        provenance.resolve(update.event, update.plan, run_id)  # only the UPDATE is accounted for

        with pytest.raises(SourceStateError, match="produced by no verdict"):
            provenance.finish()

    def test_a_story_no_create_built_is_refused(self, source: Source) -> None:
        bundle = read_source(source.root)
        provenance = _Provenance(bundle.stories)
        for run_id, verdict in verdicts_of(bundle, RUN1, "CREATE"):
            provenance.resolve(verdict.event, verdict.plan, run_id)
        ((run_id, update),) = verdicts_of(bundle, "10-02-asia-dubai", "UPDATE")
        provenance.resolve(update.event, update.plan, run_id)
        provenance._created.pop(next(iter(provenance._created)))  # forget one story's CREATE

        with pytest.raises(SourceStateError, match="was created by no verdict"):
            provenance.finish()

    def test_a_verdict_matching_no_milestone_cannot_be_reconstructed(self, source: Source) -> None:
        bundle = read_source(source.root)
        ((run_id, update),) = verdicts_of(bundle, "10-02-asia-dubai", "UPDATE")
        # the stories without the milestone the UPDATE produced: it has nowhere to land
        trimmed = tuple(
            s.model_copy(update={"milestones": s.milestones[:1]}) for s in bundle.stories
        )

        with pytest.raises(SourceStateError, match="exactly"):
            _Provenance(trimmed).resolve(update.event, update.plan, run_id)

    def test_an_update_naming_another_story_or_a_milestone_claimed_twice_is_refused(
        self, source: Source
    ) -> None:
        bundle = read_source(source.root)
        ((run_id, update),) = verdicts_of(bundle, "10-02-asia-dubai", "UPDATE")
        elsewhere = update.plan.model_copy(update={"target_event_id": NO_STORY})
        provenance = _Provenance(bundle.stories)

        with pytest.raises(SourceStateError, match="targets another story"):
            provenance.resolve(update.event, elsewhere, run_id)
        provenance.resolve(update.event, update.plan, run_id)
        with pytest.raises(SourceStateError, match="claimed by two verdicts"):
            provenance.resolve(update.event, update.plan, run_id)

    def test_duplicate_ids_in_the_ledger_are_refused(self, source: Source) -> None:
        stories = read_source(source.root).stories
        with pytest.raises(SourceStateError, match="story id is listed twice"):
            _Provenance((*stories, stories[0]))
        twin = stories[0].model_copy(update={"event_id": OTHER_STORY})
        with pytest.raises(SourceStateError, match=r"milestone \S+ is listed twice"):
            _Provenance((*stories, twin))

    def test_two_stories_for_one_release_identity_are_refused_by_name(self, source: Source) -> None:
        bundle = read_source(source.root)
        release = next(s for s in bundle.stories if s.release_identity is not None)
        twin = release.model_copy(update={"event_id": OTHER_STORY})

        with pytest.raises(SourceStateError, match=r"both the release .*one release identity"):
            _check_release_identities((*bundle.stories, twin))
        _check_release_identities(bundle.stories)  # the source itself is fine

    def test_a_ledger_that_breaks_the_release_rule_is_refused_before_anything_else(
        self, source: Source
    ) -> None:
        stories = read_source(source.root).stories
        release = next(s for s in stories if s.release_identity is not None)
        twin = release.model_copy(
            update={
                "event_id": OTHER_STORY,
                "milestones": tuple(
                    m.model_copy(
                        update={"milestone_id": f"mst_{i:08d}-0000-7000-8000-000000000000"}
                    )
                    for i, m in enumerate(release.milestones)
                ),
            }
        )
        ledger = source.root / "state" / "story_ledger.jsonl"
        ledger.write_text(
            ledger.read_text(encoding="utf-8") + twin.model_dump_json() + "\n", encoding="utf-8"
        )

        with pytest.raises(SourceStateError, match="one release identity is one story"):
            read_source(source.root)

    def test_a_create_that_is_not_its_storys_first_milestone_is_refused(
        self, source: Source
    ) -> None:
        bundle = read_source(source.root)
        run_id, create = verdicts_of(bundle, RUN1, "CREATE")[0]
        story = next(s for s in bundle.stories if s.event_id == create.applied_event_id)
        first = story.milestones[0]
        decoy = first.model_copy(
            update={
                "milestone_id": OTHER_MILESTONE,
                "recorded_at": first.recorded_at - timedelta(hours=1),
            }
        )
        reordered = story.model_copy(update={"milestones": (decoy, *story.milestones)})
        stories = tuple(reordered if s.event_id == story.event_id else s for s in bundle.stories)

        with pytest.raises(SourceStateError, match="not its story's first milestone"):
            _Provenance(stories).resolve(create.event, create.plan, run_id)


# ---------------------------------------------------------------------------
# The fingerprint and the Git source
# ---------------------------------------------------------------------------


class TestTheFingerprint:
    def test_it_is_deterministic_and_ignores_layout_and_scratch_files(self, source: Source) -> None:
        first = source_fingerprint(source.root)

        (source.root / "README.md").write_text("changed layout", encoding="utf-8")
        (source.root / ".staging").mkdir()
        (source.root / ".staging" / "ledger.jsonl").write_text("scratch", encoding="utf-8")
        (source.root / "runs" / "half-written.tmp").write_text("x", encoding="utf-8")

        assert source_fingerprint(source.root) == first
        assert first[1] > 0 and len(first[0]) == 64

    def test_it_is_the_same_for_a_copy_and_changes_with_any_state_file(
        self, source: Source, tmp_path: Path
    ) -> None:
        copy = tmp_path / "copy"
        shutil.copytree(source.root, copy)
        assert source_fingerprint(copy) == source_fingerprint(source.root)

        (copy / "state" / "story_ledger.jsonl").write_text("changed\n", encoding="utf-8")
        assert source_fingerprint(copy)[0] != source_fingerprint(source.root)[0]


def retitled(stories: Any) -> tuple[Any, ...]:
    return tuple(s.model_copy(update={"canonical_title": s.canonical_title + "!"}) for s in stories)


class TestTheGitSource:
    def test_a_plain_directory_is_refused_unless_it_is_deliberately_allowed(
        self, source: Source
    ) -> None:
        with pytest.raises(SourceStateError, match=r"not a Git checkout.*--allow-plain-directory"):
            git_source(source.root)
        assert git_source(source.root, allow_plain=True) is None

    def test_a_clean_checkout_names_its_commit_and_tree(self, source: Source) -> None:
        commit = commit_state(source.root)

        found = git_source(source.root)

        assert found is not None
        assert found.commit == commit
        assert found.tree == git("rev-parse", "HEAD^{tree}", cwd=source.root)

    def test_scratch_the_runtime_leaves_beside_the_state_is_not_a_change(
        self, source: Source
    ) -> None:
        commit_state(source.root)
        (source.root / ".staging").mkdir()
        (source.root / ".staging" / "ledger.jsonl").write_text("scratch", encoding="utf-8")
        (source.root / "runs" / "half-written.tmp").write_text("x", encoding="utf-8")

        assert git_source(source.root) is not None

    def test_an_edited_tracked_file_is_refused(self, source: Source) -> None:
        commit_state(source.root)
        (source.root / "state" / "story_ledger.jsonl").write_text("edited\n", encoding="utf-8")

        with pytest.raises(SourceStateError, match="uncommitted changes"):
            git_source(source.root)

    def test_a_deleted_tracked_file_is_refused(self, source: Source) -> None:
        commit_state(source.root)
        victim = next((source.root / "runs").rglob("run.json"))
        victim.unlink()

        with pytest.raises(SourceStateError, match="uncommitted changes"):
            git_source(source.root)

    def test_a_staged_rename_is_a_change_and_names_the_new_path(self, source: Source) -> None:
        commit_state(source.root)
        git("mv", "README.md", "moved.md", cwd=source.root)

        with pytest.raises(SourceStateError, match=r"uncommitted changes \(moved\.md\)"):
            git_source(source.root)

    def test_status_entries_skip_the_original_path_of_a_rename(self) -> None:
        output = "R  new.md\0old.md\0?? runs/a.json\0 M state/story_ledger.jsonl\0"

        assert _status_entries(output) == [
            ("R ", "new.md"),
            ("??", "runs/a.json"),
            (" M", "state/story_ledger.jsonl"),
        ]

    def test_a_stray_file_outside_the_state_is_refused_too(self, source: Source) -> None:
        commit_state(source.root)
        (source.root / "notes.txt").write_text("not committed", encoding="utf-8")

        with pytest.raises(SourceStateError, match="uncommitted changes"):
            git_source(source.root)

    @pytest.mark.parametrize("hidden_by", ["showUntrackedFiles", "info-exclude", "excludesFile"])
    def test_a_state_file_the_git_configuration_would_hide_is_still_refused(
        self, source: Source, tmp_path: Path, hidden_by: str
    ) -> None:
        commit_state(source.root)
        stray = source.root / "runs" / "stray.json"
        stray.write_text("{}", encoding="utf-8")
        if hidden_by == "showUntrackedFiles":
            git("config", "status.showUntrackedFiles", "no", cwd=source.root)
        elif hidden_by == "info-exclude":
            exclude = source.root / ".git" / "info" / "exclude"
            exclude.parent.mkdir(exist_ok=True)
            exclude.write_text("runs/stray.json\n", encoding="utf-8")
        else:
            ignore = tmp_path / "global-ignore"
            ignore.write_text("stray.json\n", encoding="utf-8")
            git("config", "core.excludesFile", str(ignore), cwd=source.root)

        with pytest.raises(SourceStateError, match=r"runs/stray\.json"):
            git_source(source.root)

    def test_the_file_set_alone_catches_what_status_cannot_see(
        self, source: Source, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Even if status reports nothing, the state files must be exactly the commit's."""
        commit_state(source.root)
        (source.root / "runs" / "stray.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr("daily_digest.shadow.importer._require_clean", lambda root: None)

        with pytest.raises(SourceStateError, match=r"not exactly the commit's.*runs/stray.json"):
            git_source(source.root)

    def test_a_repository_without_a_commit_is_refused(self, tmp_path: Path) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        init_repo(empty)
        with pytest.raises(SourceStateError, match="no commit"):
            git_source(empty)

    def test_a_directory_inside_someone_elses_repository_is_not_a_checkout(
        self, tmp_path: Path
    ) -> None:
        outer = tmp_path / "outer"
        (outer / "inner").mkdir(parents=True)
        init_repo(outer)

        with pytest.raises(SourceStateError, match="not a Git checkout"):
            git_source(outer / "inner")
        assert git_source(outer / "inner", allow_plain=True) is None

    def test_a_git_directory_that_is_not_the_top_level_is_refused(self, tmp_path: Path) -> None:
        outer = tmp_path / "outer"
        (outer / "inner" / ".git").mkdir(parents=True)  # not a repository: git looks further up
        init_repo(outer)

        with pytest.raises(SourceStateError, match="not the top level"):
            git_source(outer / "inner")

    def test_a_git_directory_git_cannot_inspect_is_refused_never_read_as_plain(
        self, source: Source
    ) -> None:
        (source.root / ".git").mkdir()  # an unusable repository

        for allow in (False, True):
            with pytest.raises(SourceStateError, match="git could not"):
                git_source(source.root, allow_plain=allow)

    def test_a_missing_git_refuses_a_checkout_rather_than_reading_it_as_plain(
        self, source: Source, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        commit_state(source.root)

        def fail(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            raise FileNotFoundError("git")

        monkeypatch.setattr(subprocess, "run", fail)
        with pytest.raises(SourceStateError, match="git cannot be run"):
            git_source(source.root, allow_plain=True)

    def test_git_is_run_without_optional_locks_or_the_fsmonitor_hook(
        self, source: Source, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        commit_state(source.root)
        seen: list[list[str]] = []
        real = subprocess.run

        def spy(command: list[str], *args: Any, **kwargs: Any) -> Any:
            seen.append(command)
            return real(command, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", spy)
        git_source(source.root)

        assert seen
        assert all(
            c[:4] == ["git", "--no-optional-locks", "-c", "core.fsmonitor=false"] for c in seen
        )

    def test_validation_leaves_the_source_exactly_as_it_was(self, source: Source) -> None:
        commit_state(source.root)
        before = {p: p.read_bytes() for p in source.root.rglob("*") if p.is_file()}

        git_source(source.root)
        prepare(source.root)

        assert {p: p.read_bytes() for p in source.root.rglob("*") if p.is_file()} == before


class TestPreparingASource:
    def test_a_checkout_yields_its_bundle_rows_and_commit(self, source: Source) -> None:
        commit = commit_state(source.root)

        prepared = prepare(source.root)

        assert prepared.source is not None and prepared.source.commit == commit
        assert prepared.rows.counts() == build_rows(prepared.bundle).counts()
        assert prepared.bundle.fingerprint == source_fingerprint(source.root)[0]

    def test_a_plain_directory_needs_the_flag(self, source: Source) -> None:
        with pytest.raises(SourceStateError, match="not a Git checkout"):
            prepare(source.root)
        assert prepare(source.root, allow_plain=True).source is None

    def test_a_source_that_changes_while_it_is_read_is_refused(
        self, source: Source, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        commit_state(source.root)
        real = importer_module.build_rows

        def and_then_edit(bundle: SourceBundle) -> Any:
            rows = real(bundle)
            (source.root / "runs" / "late.json").write_text("{}", encoding="utf-8")
            return rows

        monkeypatch.setattr(importer_module, "build_rows", and_then_edit)

        with pytest.raises(SourceStateError, match="uncommitted changes"):
            prepare(source.root)

    def test_a_checkout_that_moves_to_another_commit_is_refused(
        self, source: Source, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        commit_state(source.root)
        real = importer_module.git_source
        calls: list[int] = []

        def moving(root: Path, *, allow_plain: bool = False) -> Any:
            found = real(root, allow_plain=allow_plain)
            calls.append(1)
            return found if len(calls) == 1 else GitSource(commit="0" * 40, tree="1" * 40)

        monkeypatch.setattr(importer_module, "git_source", moving)

        with pytest.raises(SourceStateError, match="changed while it was being read"):
            prepare(source.root)

    def test_state_files_that_change_while_they_are_read_are_refused(
        self, source: Source, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = importer_module.build_rows

        def and_then_edit(bundle: SourceBundle) -> Any:
            rows = real(bundle)
            (source.root / "runs" / "late.json").write_text("{}", encoding="utf-8")
            return rows

        monkeypatch.setattr(importer_module, "build_rows", and_then_edit)

        with pytest.raises(SourceStateError, match="state files changed while"):
            prepare(source.root, allow_plain=True)


# ---------------------------------------------------------------------------
# Equivalence
# ---------------------------------------------------------------------------


class TestEquivalence:
    def test_a_state_is_equivalent_to_itself_and_to_a_copy(self, source: Source) -> None:
        view = view_of_bundle(read_source(source.root))
        assert compare(view, view) == []
        assert compare(view, replace(view)) == []

    def test_every_kind_of_difference_is_named(self, source: Source) -> None:
        view = view_of_bundle(read_source(source.root))
        first = view.stories[0]
        run_id = next(iter(view.records))
        other = next(r for r in view.records if r != run_id)
        target = replace(
            view,
            stories=(
                first.model_copy(update={"canonical_title": "Another title"}),
                *view.stories[1:],
            ),
            records={
                **{k: v for k, v in view.records.items() if k != other},
                run_id: view.records[run_id].model_copy(update={"code_version": "x"}),
            },
            decisions={"cfp_" + "c" * 32: object()},  # type: ignore[dict-item]
            verdicts={**view.verdicts, run_id: ()},
            digests={k: v for k, v in view.digests.items() if k != run_id},
            adjudications={},
        )

        areas = {m.area for m in compare(view, target)}

        assert areas == {
            "stories",
            "run records",
            "decisions",
            "verified developments",
            "digests",
        }
        details = " | ".join(str(m) for m in compare(view, target))
        assert "canonical_title" in details and "code_version" in details
        assert "missing from the target" in details and "not in the source" in details

    def test_stories_missing_or_reordered_are_named_as_a_whole(self, source: Source) -> None:
        view = view_of_bundle(read_source(source.root))
        fewer = replace(view, stories=view.stories[:-1])
        (mismatch,) = compare(view, fewer)
        assert mismatch.area == "stories" and "3 in id order" in mismatch.detail
        assert str(mismatch).startswith("stories: ")

    def test_differing_adjudications_are_named(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        view = view_of_bundle(read_source(eventful(tmp_path, registries, monkeypatch).root))
        key, entry = next(iter(view.adjudications.items()))
        target = replace(view, adjudications={key: entry.model_copy(update={"reason": "other"})})
        (mismatch,) = compare(view, target)
        assert mismatch.area == "duplicate adjudications" and "reason" in mismatch.detail

    def test_the_daily_inputs_of_two_equal_states_are_equal(
        self, source: Source, registries: Registries
    ) -> None:
        view = view_of_bundle(read_source(source.root))
        assert input_mismatches(view, replace(view), InputConfig.of(registries)) == []

    def test_a_daily_input_that_differs_is_named(
        self, source: Source, registries: Registries
    ) -> None:
        view = view_of_bundle(read_source(source.root))
        config = InputConfig.of(registries)
        moved = replace(
            view,
            stories=tuple(
                s.model_copy(update={"canonical_title": s.canonical_title + "!"})
                for s in view.stories
            ),
        )

        found = input_mismatches(view, moved, config)

        assert found and all(isinstance(m, Mismatch) for m in found)
        assert {m.area for m in found} == {"daily input", "weekly input"}

    def test_an_input_that_cannot_be_assembled_is_compared_by_its_reason(
        self, source: Source, registries: Registries
    ) -> None:
        view = view_of_bundle(read_source(source.root))
        config = InputConfig.of(registries)
        # No stories at all: every UPDATE and CREATE verdict references a story the state lacks.
        hollow = replace(view, stories=())
        assert input_mismatches(hollow, replace(hollow), config) == []
        assert input_mismatches(view, hollow, config)

    def test_a_settled_week_is_compared_through_its_weekly_input(
        self, tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        week = week_with_a_weekly(tmp_path, registries, monkeypatch)
        view = view_of_bundle(read_source(week.root))
        config = InputConfig.of(registries)

        assert input_mismatches(view, replace(view), config) == []
        changed = replace(
            view,
            stories=tuple(
                s.model_copy(update={"canonical_title": s.canonical_title + "!"})
                for s in view.stories
            ),
        )
        areas = {m.area for m in input_mismatches(view, changed, config)}
        assert "weekly input" in areas
        # a state whose stories cannot support its verdicts is compared by the reason
        hollow = replace(view, stories=())
        assert input_mismatches(hollow, replace(hollow), config) == []

    def test_a_week_does_not_have_to_be_settled_to_be_compared(
        self, source: Source, registries: Registries
    ) -> None:
        # three days only (Thursday to Saturday): the week ending Sunday is not settled, but its
        # Weekly input is a function of the verdicts and stories, so it is compared
        view = view_of_bundle(read_source(source.root))
        config = InputConfig.of(registries)

        result = compare_inputs(view, replace(view), config)

        assert result.mismatches == []
        assert result.daily_inputs == 3
        assert result.weekly_inputs == (date(2026, 10, 4),)
        assert result.weekly_with_stories == (date(2026, 10, 4),)

    def test_an_unsettled_week_that_differs_is_named(
        self, source: Source, registries: Registries
    ) -> None:
        view = view_of_bundle(read_source(source.root))
        changed = replace(view, stories=retitled(view.stories))

        areas = {m.area for m in input_mismatches(view, changed, InputConfig.of(registries))}

        assert "weekly input" in areas

    def test_every_week_with_a_completed_day_is_found_and_only_those(
        self, source: Source, registries: Registries
    ) -> None:
        config = InputConfig.of(registries)
        records = dict(read_source(source.root).records)
        assert week_ends(records, config) == [date(2026, 10, 4)]

        later = {
            k: v.model_copy(update={"run_date": v.run_date + timedelta(days=9)})
            for k, v in records.items()
        }
        assert week_ends(later, config) == [date(2026, 10, 11), date(2026, 10, 18)]
        assert week_ends({}, config) == []

    def test_a_week_with_no_story_bundle_is_counted_apart(
        self, source: Source, registries: Registries
    ) -> None:
        view = view_of_bundle(read_source(source.root))
        hollow = replace(view, stories=())

        result = compare_inputs(hollow, replace(hollow), InputConfig.of(registries))

        assert result.weekly_inputs and result.weekly_with_stories == ()


def test_reading_is_repeatable_and_writes_nothing(source: Source) -> None:
    before = source_fingerprint(source.root)
    first, second = read_source(source.root), read_source(source.root)

    assert source_fingerprint(source.root) == before
    assert first.versions == second.versions and first.fingerprint == second.fingerprint
    assert {r.status for r in first.records.values()} == {RunStatus.COMPLETED}
