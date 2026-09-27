"""Regressions for the defects Milestone 8's objective validation exposed.

Each was shown failing on real pipeline output before it was fixed, and each
fix is the smallest one that restores a contract the architecture already
stated (``docs/evaluations/milestone_8_end_to_end_validation.md``):

1. ``apply_plans`` is all-or-nothing (ADR-0019), including when a write fails
   part-way through a batch - not only when the preflight refuses it.
2. A batch the CREATE-collision preflight refused is not reportable: reading
   its verdicts would publish one development twice, and an UPDATE the ledger
   never recorded.
3. The Daily writer is never shown ``StoryStatus``, which verification does not
   move and which no consumer may read as "unresolved" (ADR-0026).
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from daily_digest.ledger.errors import StoryNotFoundError
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.digest import DigestSection
from daily_digest.models.enums import StoryStatus, VerificationDecision
from daily_digest.models.identifiers import new_story_event_id
from daily_digest.reporting.context import build_input
from daily_digest.reporting.daily import BlockedRunError, read_verified
from daily_digest.verification.artifacts import PREFLIGHT_FILENAME, RESULTS_FILENAME
from daily_digest.verification.mutations import apply_plans, plan_for
from tests.factories import make_candidate, make_story, make_verified
from tests.factories_reporting import BEFORE_WINDOW, assemble, limits, milestone, story, verdict

LATER = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)


class TestApplyPlansIsAllOrNothing:
    def _batch(self, missing_target: bool) -> tuple:  # type: ignore[type-arg]
        create = make_verified(
            candidate=make_candidate(headline="First development"),
            decision=VerificationDecision.NEW,
            should_track=True,
            verified_at=LATER,
        )
        update = make_verified(
            candidate=make_candidate(headline="Second development", entities=("Other Co",)),
            decision=VerificationDecision.UPDATE,
            canonical_event_id=new_story_event_id() if missing_target else None,
            should_track=True,
            verified_at=LATER,
        )
        events = (create, update)
        return tuple(plan_for(e) for e in events), events

    def test_a_failing_plan_part_way_leaves_nothing_written(self, tmp_path: Path) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        ledger.create_story(make_story())
        before = ledger.path.read_bytes()
        plans, events = self._batch(missing_target=True)

        with pytest.raises(StoryNotFoundError):
            apply_plans(plans, events, ledger)

        assert ledger.path.read_bytes() == before
        assert len(ledger) == 1
        assert len(StoryLedger(ledger.path)) == 1

    def test_a_failing_write_part_way_leaves_nothing_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        existing = ledger.create_story(make_story())
        before = ledger.path.read_bytes()
        create = make_verified(
            candidate=make_candidate(headline="A development", entities=("New Co",)),
            decision=VerificationDecision.NEW,
            should_track=True,
            verified_at=LATER,
        )
        update = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=existing.event_id,
            should_track=True,
            verified_at=LATER,
        )

        def disk_full(src: str | Path, dst: str | Path) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(os, "replace", disk_full)
        with pytest.raises(OSError, match="No space left"):
            apply_plans((plan_for(create), plan_for(update)), (create, update), ledger)
        monkeypatch.undo()

        # Neither the file nor the ledger's own view moved: no story is held in
        # memory that the file does not have.
        assert ledger.path.read_bytes() == before
        assert [s.event_id for s in ledger.list_stories()] == [existing.event_id]
        assert ledger.get(existing.event_id).milestones == ()

    def test_a_successful_batch_is_written_once_and_completely(self, tmp_path: Path) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        existing = ledger.create_story(make_story())
        create = make_verified(
            candidate=make_candidate(headline="A development", entities=("New Co",)),
            decision=VerificationDecision.MONITOR,
            should_track=True,
            verified_at=LATER,
        )
        update = make_verified(
            decision=VerificationDecision.UPDATE,
            canonical_event_id=existing.event_id,
            should_track=True,
            verified_at=LATER,
        )

        applied = apply_plans((plan_for(create), plan_for(update)), (create, update), ledger)

        reread = StoryLedger(ledger.path)
        assert len(reread) == 2
        assert [a.created for a in applied] == [True, False]
        assert reread.get(existing.event_id).milestones[0].decision is VerificationDecision.UPDATE
        created = next(s for s in reread.list_stories() if s.event_id != existing.event_id)
        assert created.current_status is StoryStatus.MONITORING
        assert len(created.milestones) == 1


class TestARefusedBatchIsNotReportable:
    def _run(self, tmp_path: Path, status: str | None) -> Path:
        run_dir = tmp_path / "run_x"
        run_dir.mkdir()
        (run_dir / RESULTS_FILENAME).write_text(
            make_verified().model_dump_json() + "\n", encoding="utf-8"
        )
        if status is not None:
            (run_dir / PREFLIGHT_FILENAME).write_text(
                json.dumps({"status": status, "collisions": []}), encoding="utf-8"
            )
        return run_dir

    def test_a_blocked_run_is_refused(self, tmp_path: Path) -> None:
        run_dir = self._run(tmp_path, "blocked")

        with pytest.raises(BlockedRunError, match="refused by the CREATE-collision preflight"):
            read_verified([run_dir])

    @pytest.mark.parametrize("status", ["clear", None])
    def test_a_clear_or_plan_only_run_is_read(self, tmp_path: Path, status: str | None) -> None:
        assert len(read_verified([self._run(tmp_path, status)])) == 1


class TestTheDailyWriterIsNeverShownStoryStatus:
    def test_a_confirmed_developing_story_is_not_presented_as_monitoring(self) -> None:
        # A developing signal confirmed today: verification does not move the
        # story's status, so it still reads MONITORING, while the entry routes
        # to Updates from the verified decision (ADR-0026).
        signal = milestone(
            BEFORE_WINDOW,
            "Reported to be under consideration.",
            decision=VerificationDecision.MONITOR,
        )
        tracked = story(milestones=(signal,), status=StoryStatus.MONITORING)
        confirmed = verdict(decision=VerificationDecision.UPDATE, story_id=tracked.event_id)
        packet = assemble([confirmed], [tracked])

        text = build_input(packet, limits=limits())

        assert packet.entries[0].section is DigestSection.UPDATES
        assert "MONITORING" not in text
        assert "status ACTIVE" not in text


class TestLedgerAtomicBlocks:
    def test_a_block_that_changes_nothing_writes_nothing(self, tmp_path: Path) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        with ledger.atomic():
            pass
        assert not ledger.path.exists()

    def test_a_nested_block_belongs_to_the_outer_one(self, tmp_path: Path) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        with pytest.raises(RuntimeError), ledger.atomic():
            with ledger.atomic():
                ledger.create_story(make_story())
            assert not ledger.path.exists()  # still deferred to the outer block
            raise RuntimeError("the outer block fails")
        assert len(ledger) == 0 and not ledger.path.exists()
