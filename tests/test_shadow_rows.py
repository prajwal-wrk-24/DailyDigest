"""What one completion transaction writes, decided without a database (ADR-0031).

``plan_persist`` is where the rules the schema cannot state are enforced: only a COMPLETED
attempt persists verdicts, a digest or story changes. The rows it returns are the schema's
parameters, and ``records_from_rows`` reads them back into the record a file store would
have read.
"""

from typing import Any

import pytest
from psycopg.types.json import Jsonb

from daily_digest.models.story import StoryEvent
from daily_digest.shadow.gitstate import StatePersistenceError
from daily_digest.shadow.outcome import CollisionRecord, DigestOutcome, RunOutcome
from daily_digest.shadow.records import Outcome, RunKind, RunStatus
from daily_digest.shadow.rows import (
    CANONICAL_KEY,
    PersistPlan,
    ReviewFile,
    decision_from_row,
    decision_params,
    plan_persist,
    records_from_rows,
    run_params,
    version_number,
)
from tests.factories import make_story
from tests.factories_outcome import (
    SHA,
    Completed,
    artifact,
    at,
    attempt,
    domain_outcome,
    record,
    ref,
    weekly_digest,
    weekly_record,
)
from tests.test_shadow_runtime import _decision


def plan(done: Completed | None = None, **given: Any) -> PersistPlan:
    base: dict[str, Any] = {
        "records": {},
        "decisions": {},
        "stored_attempts": {},
        "committed": {},
        "promoted": None,
        "outcome": None,
    }
    if done is not None:
        base |= {
            "records": {done.record.run_id: done.record},
            "committed": done.committed,
            "promoted": done.promoted,
            "outcome": done.outcome,
        }
    return plan_persist(**(base | given))


def unwrap(row: dict[str, Any]) -> dict[str, Any]:
    """A parameter row as the database would hand it back: jsonb already loaded."""
    return {k: v.obj if isinstance(v, Jsonb) else v for k, v in row.items()}


class TestVersionTokens:
    def test_a_version_is_a_number_as_text(self) -> None:
        assert version_number("12", "v") == 12 and version_number(None, "v") is None

    @pytest.mark.parametrize("token", ["abc", "e3b0c442", "-1", "1.5", "", "\u0661\u0662"])
    def test_a_checksum_or_commit_is_refused(self, token: str) -> None:
        with pytest.raises(StatePersistenceError, match="not a PostgreSQL runtime version"):
            version_number(token, "ledger version")


class TestACompletedDaily:
    def test_it_writes_every_table_with_the_explicit_provenance(self) -> None:
        done = Completed()

        written = plan(done)

        assert written.ledger_changed and written.last_run_id == done.record.run_id
        assert [r["run_id"] for r in written.runs] == [done.record.run_id]
        assert [a["number"] for a in written.attempts] == [1]
        assert [(d["position"], d["domain"]) for d in written.domain_runs] == [
            (0, "SHIPPING_MARITIME"),
            (1, "GOVERNMENT_REGULATION"),
            (2, "COMPETITORS_INFRASTRUCTURE"),
        ]
        assert len(written.stories_created) == 2 and written.stories_updated == ()
        assert len(written.milestones) == 2 and len(written.sources) == 2
        assert len(written.digests) == 1
        assert [a["kind"] for a in written.artifacts] == ["results", "digest_markdown"]
        applied = [
            (v["applied_event_id"], v["applied_milestone_id"])
            for v in written.verdicts
            if v["applied_event_id"]
        ]
        assert applied == [
            (m["event_id"], m["milestone_id"])
            for m in sorted(written.milestones, key=lambda m: m["recorded_at"])
        ]

    def test_verdicts_keep_their_domain_runs_and_verification_order(self) -> None:
        done = Completed()

        written = plan(done)

        assert [(v["research_run_id"], v["ordinal"]) for v in written.verdicts] == [
            (done.domains[0].research_run_id, 0),
            (done.domains[0].research_run_id, 1),
            (done.domains[1].research_run_id, 0),
            (done.domains[2].research_run_id, 0),
        ]
        assert [v["decision"] for v in written.verdicts] == ["NEW", "NEW", "STALE", "NEW"]
        assert [v["plan_action"] for v in written.verdicts] == ["CREATE", "NONE", "NONE", "CREATE"]
        assert all(v["run_id"] == done.record.run_id for v in written.verdicts)
        none = written.verdicts[1]
        assert none["applied_event_id"] is None and none["applied_milestone_id"] is None
        assert (
            written.verdicts[0]["payload"].obj["candidate"]["candidate_id"]
            == (written.verdicts[0]["candidate_id"])
        )

    def test_a_later_day_extends_a_story_instead_of_creating_another(self) -> None:
        first = Completed(1)
        (story,) = [s for s in first.promoted.values()][:1]
        second = Completed(2, committed=list(first.promoted.values()), base="1")
        assert second.record.run_id != first.record.run_id
        update = plan(
            second,
            stored_attempts={},
        )
        created_ids = {r["event_id"] for r in update.stories_created}
        assert story.event_id not in created_ids
        assert update.stories_updated == ()  # nothing in Completed() updates an old story

    def test_no_change_to_the_stories_leaves_the_ledger_version_alone(self) -> None:
        done = Completed()
        quiet = RunOutcome(
            run_id=done.record.run_id,
            attempt_number=1,
            domain_runs=(domain_outcome(None, [], position=0),),
            digest=done.outcome.digest,
        )
        refs = (ref(quiet.domain_runs[0].domain, quiet.domain_runs[0].research_run_id),)
        quiet_record = record(1, refs=refs)

        written = plan_persist(
            records={quiet_record.run_id: quiet_record},
            decisions={},
            stored_attempts={},
            committed={},
            promoted={},
            outcome=quiet,
        )

        assert not written.ledger_changed
        assert written.stories_created == () and written.verdicts == ()
        assert len(written.digests) == 1  # LOW_NEWS is still a digest

    def test_a_promoted_stage_that_changed_nothing_is_not_a_change(self) -> None:
        story = make_story()
        done = Completed(committed=[story])

        written = plan_persist(
            records={done.record.run_id: done.record},
            decisions={},
            stored_attempts={},
            committed={story.event_id: story},
            promoted={story.event_id: story, **done.promoted},
            outcome=done.outcome,
        )

        assert {r["event_id"] for r in written.stories_created} == {
            e for e in done.promoted if e != story.event_id
        }

    def test_the_digest_row_carries_the_validated_digest(self) -> None:
        done = Completed()

        (row,) = plan(done).digests

        assert row["digest_id"] == done.digest.digest_id
        assert (row["digest_type"], row["status"], row["item_count"]) == ("DAILY", "LOW_NEWS", 0)
        assert row["writer_model"] is None and row["writer_usage"] is None
        assert row["markdown_sha256"] == SHA and row["story_ids"] == []
        assert row["window_start"] == done.digest.window.start
        assert row["digest"].obj["digest_id"] == done.digest.digest_id


class TestBlockedAndFailedAttempts:
    def blocked(self) -> tuple[Any, RunOutcome]:
        shape = {
            "fingerprint": "cfp_" + "a" * 32,
            "headlines": ["One", "Two"],
            "reasons": ["same node"],
            "sources": [["https://a.example/"], ["https://b.example/"]],
        }
        pair = CollisionRecord.model_validate({"kind": "blocking", **shape})
        domain = domain_outcome(None, [], position=0, preflight="blocked", collisions=[pair])
        refs = (ref(domain.domain, domain.research_run_id, "blocked"),)
        run = record(
            status=RunStatus.BLOCKED,
            refs=refs,
            summary={"collision": {"status": "blocked", "pairs": [shape]}},
        )
        return run, RunOutcome(run_id=run.run_id, attempt_number=1, domain_runs=(domain,))

    def test_a_blocked_attempt_writes_control_state_and_nothing_canonical(self) -> None:
        run, facts = self.blocked()

        written = plan_persist(
            records={run.run_id: run},
            decisions={},
            stored_attempts={},
            committed={},
            promoted=None,
            outcome=facts,
        )

        assert [r["status"] for r in written.runs] == ["BLOCKED"]
        assert len(written.attempts) == 1 and len(written.domain_runs) == 1
        assert written.domain_runs[0]["preflight"] == "blocked"
        assert written.verdicts == () and written.digests == ()
        assert written.stories_created == () and not written.ledger_changed
        # The pair a person decides on lives in domain_runs, not in the stored summary.
        (pair,) = written.domain_runs[0]["collisions"].obj
        assert pair["kind"] == "blocking" and pair["fingerprint"] == "cfp_" + "a" * 32
        assert "pairs" not in written.runs[0]["summary"].obj["collision"]

    def test_a_failed_attempt_with_no_domain_runs_needs_no_outcome(self) -> None:
        run = record(status=RunStatus.FAILED)

        written = plan_persist(
            records={run.run_id: run},
            decisions={},
            stored_attempts={},
            committed={},
            promoted=None,
            outcome=None,
        )

        assert [a["outcome"] for a in written.attempts] == ["FAILED_PIPELINE"]
        assert written.domain_runs == () and written.last_run_id == run.run_id

    def test_a_retry_adds_only_the_new_attempt(self) -> None:
        first = attempt(1, outcome=Outcome.BLOCKED_COLLISION)
        run = record(
            status=RunStatus.FAILED, attempts=(first, attempt(2, outcome=Outcome.FAILED_PIPELINE))
        )

        written = plan_persist(
            records={run.run_id: run},
            decisions={},
            stored_attempts={run.run_id: 1},
            committed={},
            promoted=None,
            outcome=None,
        )

        assert [a["number"] for a in written.attempts] == [2]

    def test_a_blocked_attempt_that_keeps_its_summary_pairs_when_the_outcome_has_none(self) -> None:
        pair = {
            "fingerprint": "cfp_" + "b" * 32,
            "headlines": ["One", "Two"],
            "reasons": ["r"],
            "sources": [["https://a.example/"], ["https://b.example/"]],
        }
        run = record(status=RunStatus.FAILED, summary={"collision": {"pairs": [pair]}})

        written = plan_persist(
            records={run.run_id: run},
            decisions={},
            stored_attempts={},
            committed={},
            promoted=None,
            outcome=None,
        )

        assert written.runs[0]["summary"].obj["collision"]["pairs"] == [pair]


class TestOperatorCommands:
    def test_an_abandoned_day_is_a_run_row_and_no_attempt(self) -> None:
        run = record(
            status=RunStatus.ABANDONED, attempts=(), resolution="closed", resolved_at=at(2)
        )

        written = plan_persist(
            records={run.run_id: run},
            decisions={},
            stored_attempts={},
            committed={},
            promoted=None,
            outcome=None,
        )

        assert written.attempts == () and written.runs[0]["resolution"] == "closed"

    def test_a_decision_alone_is_written_and_moves_no_run(self) -> None:
        written = plan_persist(
            records={},
            decisions={_decision().fingerprint: _decision()},
            stored_attempts={},
            committed={},
            promoted=None,
            outcome=None,
        )

        assert not written.empty and written.last_run_id is None and written.runs == ()
        (row,) = written.decisions
        assert row["sources"].obj == [["https://a.example/"], ["https://b.example/"]]
        assert decision_from_row(unwrap(row)) == _decision()

    def test_nothing_saved_is_nothing_to_write(self) -> None:
        assert plan().empty
        assert decision_params(_decision())["collision_reasons"] == ["same node"]


class TestAWeekly:
    def test_a_completed_weekly_has_a_digest_and_no_domain_runs(self) -> None:
        run = weekly_record()
        digest = weekly_digest(run)
        facts = RunOutcome(
            run_id=run.run_id,
            attempt_number=1,
            digest=DigestOutcome(digest=digest, markdown_sha256=SHA),
            artifacts=(artifact("digests/weekly/x/weekly_digest.md", digest_id=digest.digest_id),),
        )

        written = plan_persist(
            records={run.run_id: run},
            decisions={},
            stored_attempts={},
            committed={},
            promoted=None,
            outcome=facts,
        )

        assert written.domain_runs == () and written.verdicts == ()
        assert [d["digest_type"] for d in written.digests] == ["WEEKLY"]
        assert not written.ledger_changed


class TestAUnitOfWorkThatContradictsItselfIsRefused:
    def refuse(self, match: str, done: Completed | None = None, **given: Any) -> None:
        with pytest.raises(StatePersistenceError, match=match):
            plan(done or Completed(), **given)

    def test_an_outcome_for_a_run_that_was_not_saved(self) -> None:
        done = Completed()
        self.refuse("which was not saved", done, records={})

    def test_an_outcome_for_an_attempt_that_is_not_the_new_one(self) -> None:
        done = Completed()
        self.refuse(
            "not the attempt this unit of work added", done, stored_attempts={done.record.run_id: 1}
        )

    def test_attempts_that_do_not_continue_from_the_stored_ones(self) -> None:
        done = Completed()
        gap = done.record.model_copy(update={"attempts": (attempt(1), attempt(3))})
        self.refuse("attempts must continue from 0", done, records={gap.run_id: gap})

    def test_two_new_attempts_in_one_unit_of_work(self) -> None:
        done = Completed()
        two = done.record.model_copy(update={"attempts": (done.record.attempts[0], attempt(2))})
        self.refuse("adds one attempt", done, records={two.run_id: two})

    def test_a_completed_attempt_without_its_outcome(self) -> None:
        done = Completed()
        self.refuse("persisted with its outcome", done, outcome=None)

    def test_a_completed_attempt_without_its_digest(self) -> None:
        done = Completed()
        bare = done.outcome.model_copy(update={"digest": None})
        self.refuse("stored with its digest", done, outcome=bare)

    def test_a_failed_attempt_with_a_digest(self) -> None:
        done = Completed()
        failed = done.record.model_copy(update={"status": RunStatus.FAILED})
        self.refuse(
            "only a COMPLETED run stores a digest",
            done,
            records={failed.run_id: failed},
            committed={},
            promoted=None,
        )

    def test_a_failed_attempt_with_verdicts(self) -> None:
        done = Completed()
        failed = done.record.model_copy(update={"status": RunStatus.FAILED})
        no_digest = done.outcome.model_copy(update={"digest": None, "artifacts": ()})
        self.refuse(
            "only a COMPLETED run stores verdicts",
            done,
            records={failed.run_id: failed},
            committed={},
            promoted=None,
            outcome=no_digest,
        )

    def test_domain_runs_that_are_not_the_attempts(self) -> None:
        done = Completed()
        fewer = done.outcome.model_copy(update={"domain_runs": done.domains[:2], "artifacts": ()})
        self.refuse("not the attempt's", done, outcome=fewer)

    def test_a_weekly_with_domain_runs(self) -> None:
        run = weekly_record()
        domain = domain_outcome(None, [], position=0)
        run = run.model_copy(
            update={
                "attempts": (
                    attempt(
                        1,
                        refs=[ref(domain.domain, domain.research_run_id)],
                        day=4,
                    ),
                )
            }
        )
        facts = RunOutcome(
            run_id=run.run_id,
            attempt_number=1,
            domain_runs=(domain,),
            digest=DigestOutcome(digest=weekly_digest(run), markdown_sha256=SHA),
        )
        with pytest.raises(StatePersistenceError, match="a Weekly run has no domain runs"):
            plan_persist(
                records={run.run_id: run},
                decisions={},
                stored_attempts={},
                committed={},
                promoted=None,
                outcome=facts,
            )

    def test_an_attempt_listing_domain_runs_the_outcome_lacks(self) -> None:
        domain = domain_outcome(None, [], position=0)
        run = record(status=RunStatus.FAILED, refs=[ref(domain.domain, domain.research_run_id)])
        with pytest.raises(StatePersistenceError, match="lists domain runs the outcome lacks"):
            plan_persist(
                records={run.run_id: run},
                decisions={},
                stored_attempts={},
                committed={},
                promoted=None,
                outcome=None,
            )

    def test_a_second_runs_new_attempt_that_arrives_without_an_outcome_cannot_be_completed(
        self,
    ) -> None:
        done, other = Completed(), Completed(2)
        with pytest.raises(StatePersistenceError, match="persisted with its outcome"):
            plan(
                done,
                records={
                    done.record.run_id: done.record,
                    other.record.run_id: other.record,
                },
            )

    def test_stories_changed_by_a_run_that_is_not_a_completed_daily(self) -> None:
        run = record(status=RunStatus.FAILED)
        story = make_story()
        with pytest.raises(
            StatePersistenceError, match="only a COMPLETED Daily run changes stories"
        ):
            plan_persist(
                records={run.run_id: run},
                decisions={},
                stored_attempts={},
                committed={},
                promoted={story.event_id: story},
                outcome=None,
            )

    def test_stories_that_are_not_a_continuation_of_the_stored_ones(self) -> None:
        done = Completed()
        gone = make_story()
        self.refuse("cannot remove a story", done, committed={gone.event_id: gone})

    def test_an_applied_milestone_the_promoted_stories_do_not_hold(self) -> None:
        done = Completed()
        first = done.domains[0].verdicts[0].applied_event_id
        assert first is not None
        stripped: dict[str, StoryEvent] = {
            **done.promoted,
            first: done.promoted[first].model_copy(update={"milestones": ()}),
        }
        self.refuse("do not hold", done, promoted=stripped)

    def test_a_review_written_for_no_new_attempt(self) -> None:
        done = Completed()
        stray = ReviewFile(
            done.record.run_id, 9, artifact("shadow_runs/x/review.md", kind="review")
        )
        self.refuse("a review was written for no new attempt", done, reviews=(stray,))


class TestReviews:
    def test_a_review_is_indexed_with_its_attempt(self) -> None:
        done = Completed()
        review = ReviewFile(
            done.record.run_id,
            1,
            artifact(
                "shadow_runs/x/attempt-01/review.md", kind="review", retention_class="standard"
            ),
        )

        written = plan(done, reviews=(review,))

        assert written.artifacts[-1]["kind"] == "review"
        assert written.artifacts[-1]["attempt_number"] == 1


class TestRowsReadBackAsTheRecordsTheyCameFrom:
    def rows(self, *plans: PersistPlan) -> dict[str, list[dict[str, Any]]]:
        return {
            "runs": [unwrap(r) for p in plans for r in p.runs],
            "attempts": [unwrap(a) for p in plans for a in p.attempts],
            "domain_runs": [unwrap(d) for p in plans for d in p.domain_runs],
        }

    def test_a_completed_daily_comes_back_equal(self) -> None:
        done = Completed()
        rows = self.rows(plan(done))

        back = records_from_rows(**rows, digest_dirs={done.record.run_id: "digests/daily/d/x"})

        assert back == {
            done.record.run_id: done.record.model_copy(update={"digest_dir": "digests/daily/d/x"})
        }
        assert back[done.record.run_id].domain_runs == done.record.domain_runs

    def test_a_blocked_run_gets_its_pairs_back_from_its_domain_runs(self) -> None:
        run, facts = TestBlockedAndFailedAttempts().blocked()
        written = plan_persist(
            records={run.run_id: run},
            decisions={},
            stored_attempts={},
            committed={},
            promoted=None,
            outcome=facts,
        )

        back = records_from_rows(**self.rows(written), digest_dirs={})

        assert back == {run.run_id: run}
        assert back[run.run_id].collision_pairs().keys() == {"cfp_" + "a" * 32}

    def test_the_isolation_stamp_and_ledger_tokens_round_trip(self) -> None:
        run = record(
            status=RunStatus.FAILED,
            canonical_ledger="c" * 64,
            shadow_ledger_before="3",
            shadow_ledger_after="3",
            code_version="abc",
            summary={"outcome": "FAILED_PIPELINE", "n": [1, 2]},
        )
        written = plan_persist(
            records={run.run_id: run},
            decisions={},
            stored_attempts={},
            committed={},
            promoted=None,
            outcome=None,
        )

        stored = written.runs[0]
        assert stored["ledger_version_before"] == 3 and CANONICAL_KEY in stored["summary"].obj
        assert records_from_rows(**self.rows(written), digest_dirs={}) == {run.run_id: run}

    def test_a_run_with_no_attempts_and_a_weekly_come_back(self) -> None:
        abandoned = record(
            status=RunStatus.ABANDONED, attempts=(), resolution="closed", resolved_at=at(2)
        )
        weekly = weekly_record(status=RunStatus.FAILED)
        written = plan_persist(
            records={abandoned.run_id: abandoned, weekly.run_id: weekly},
            decisions={},
            stored_attempts={},
            committed={},
            promoted=None,
            outcome=None,
        )
        assert weekly.kind is RunKind.WEEKLY

        back = records_from_rows(**self.rows(written), digest_dirs={})

        assert back == {abandoned.run_id: abandoned, weekly.run_id: weekly}

    def test_run_params_fall_back_to_the_window_the_run_id_names(self) -> None:
        run = record().model_copy(update={"window": None})

        assert run_params(run, pairs_in_domain_runs=False)["window_end"] == record().window.end  # type: ignore[union-attr]
