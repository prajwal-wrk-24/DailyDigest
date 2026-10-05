"""The outcome a database store is handed, built from what the orchestrator holds."""

import hashlib
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from daily_digest.ledger.backend import MemoryLedgerBackend
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.identifiers import (
    new_candidate_id,
    new_milestone_id,
    new_research_run_id,
    new_story_event_id,
)
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.verification import CreateCollision
from daily_digest.shadow.outcome import (
    DigestOutcome,
    RunOutcome,
    VerdictOutcome,
    artifact_refs,
    collision_records,
    daily_outcome,
    domain_run_outcomes,
    verdict_outcomes,
    weekly_outcome,
)
from daily_digest.shadow.pipeline import DomainRun
from daily_digest.shadow.records import DomainRunRef
from daily_digest.verification.mutations import apply_plans, plan_for
from tests.factories_outcome import (
    SHA,
    Completed,
    artifact,
    at,
    attempt,
    low_news_digest,
    ref,
    tracked,
    untracked,
    verified_in,
    weekly_digest,
    weekly_record,
)

SHIP = MonitoringDomain.SHIPPING_MARITIME


def domain_run(
    run_dir: Path, events: list[Any], ledger: StoryLedger | None = None, **fields: Any
) -> DomainRun:
    """A finished domain run whose plans were really applied to ``ledger``."""
    plans = tuple(plan_for(event) for event in events)
    applied = apply_plans(plans, tuple(events), ledger) if ledger is not None else ()
    base: dict[str, Any] = {
        "domain": SHIP,
        "run_id": new_research_run_id(),
        "run_dir": run_dir,
        "queries": 3,
        "search_results": 9,
        "unique_pages": 7,
        "candidates": len(events),
        "groups": len(events),
        "verified": tuple(events),
        "plans": {},
        "collection_errors": 1,
        "extraction_errors": 2,
        "verification_errors": 3,
        "evidence_searches": 0,
        "collisions": (),
        "fingerprints": (),
        "waived": (),
        "sources": {},
        "blocked": False,
        "created": sum(1 for a in applied if a.created),
        "updated": 0,
        "started_at": at(1),
        "finished_at": at(1, 2),
        "mutation_plans": plans,
        "applied": applied,
    }
    return DomainRun(**(base | fields))


def collision(left: str, right: str) -> CreateCollision:
    return CreateCollision(
        candidate_ids=(new_candidate_id(), new_candidate_id()),
        group_ids=("grp_a", "grp_b"),
        headlines=(left, right),
        event_types=("SERVICE_LAUNCH", "SERVICE_LAUNCH"),
        event_dates=(None, None),
        entities=((), ()),
        corridors=((), ()),
        reasons=("same entity",),
    )


class TestVerdictOutcomeIsCoherent:
    def made(self, **changes: Any) -> VerdictOutcome:
        done = Completed()
        base = done.domains[0].verdicts[0].model_dump()
        return VerdictOutcome.model_validate(base | changes)

    def test_a_created_story_and_its_milestone_are_a_valid_verdict(self) -> None:
        verdict = self.made()

        assert verdict.applied_event_id and verdict.applied_milestone_id

    def test_a_plan_for_another_candidate_is_refused(self) -> None:
        other = Completed().domains[0].verdicts[0].plan
        with pytest.raises(ValidationError, match="another candidate"):
            self.made(plan=other)

    @pytest.mark.parametrize("missing", ["applied_event_id", "applied_milestone_id"])
    def test_a_story_and_its_milestone_travel_together(self, missing: str) -> None:
        with pytest.raises(ValidationError, match="together or not at all"):
            self.made(**{missing: None})

    def test_a_plan_that_changes_nothing_applied_nothing_and_the_reverse(self) -> None:
        none = Completed().domains[0].verdicts[1]
        with pytest.raises(ValidationError, match="a NONE plan applies nothing"):
            VerdictOutcome.model_validate(
                none.model_dump()
                | {
                    "applied_event_id": new_story_event_id(),
                    "applied_milestone_id": new_milestone_id(),
                }
            )
        with pytest.raises(ValidationError, match="a CREATE plan applies a story"):
            self.made(applied_event_id=None, applied_milestone_id=None)

    def test_an_occurrence_date_is_filled_only_by_an_update(self) -> None:
        with pytest.raises(ValidationError, match="only an UPDATE fills"):
            self.made(event_date_filled=date(2026, 10, 1))

    def test_an_update_is_applied_to_the_story_it_targets(self) -> None:
        first = Completed(1)
        story = next(iter(first.promoted.values()))
        update = verified_in(
            2, decision="UPDATE", canonical_event_id=story.event_id, report_eligible=True
        )
        ledger = StoryLedger(MemoryLedgerBackend(first.promoted))
        (applied,) = apply_plans((plan_for(update),), (update,), ledger)
        good = VerdictOutcome(
            event=update,
            plan=plan_for(update),
            applied_event_id=applied.event_id,
            applied_milestone_id=applied.milestone_id,
        )

        assert good.applied_event_id == story.event_id
        with pytest.raises(ValidationError, match="story its plan targets"):
            VerdictOutcome.model_validate(
                good.model_dump() | {"applied_event_id": next(iter(Completed(3).promoted))}
            )


class TestRunOutcomeIsCoherent:
    def test_domain_runs_are_listed_in_their_order(self) -> None:
        done = Completed()
        with pytest.raises(ValidationError, match="from position 0"):
            RunOutcome(run_id="r", attempt_number=1, domain_runs=done.domains[1:])

    def test_a_domain_run_or_verdict_is_listed_once(self) -> None:
        done = Completed()
        twice = done.domains[0].model_copy(update={"position": 1})
        with pytest.raises(ValidationError, match="a domain run is listed once"):
            RunOutcome(run_id="r", attempt_number=1, domain_runs=(done.domains[0], twice))
        again = done.domains[1].model_copy(update={"verdicts": done.domains[0].verdicts})
        with pytest.raises(ValidationError, match="a verdict is listed once"):
            RunOutcome(run_id="r", attempt_number=1, domain_runs=(done.domains[0], again))

    def test_an_artefact_is_indexed_once_and_names_what_exists(self) -> None:
        done = Completed()
        with pytest.raises(ValidationError, match="indexed once"):
            RunOutcome(
                run_id="r", attempt_number=1, artifacts=(artifact("a/x.json"), artifact("a/x.json"))
            )
        with pytest.raises(ValidationError, match="not in the outcome"):
            RunOutcome(
                run_id="r",
                attempt_number=1,
                domain_runs=done.domains,
                artifacts=(artifact("a/x.json", research_run_id=new_research_run_id()),),
            )
        with pytest.raises(ValidationError, match="names a digest not in the outcome"):
            RunOutcome(
                run_id="r", attempt_number=1, artifacts=(artifact("a/x.json", digest_id="dig_x"),)
            )
        digest = low_news_digest()
        with pytest.raises(ValidationError, match="names a digest not in the outcome"):
            RunOutcome(
                run_id="r",
                attempt_number=1,
                digest=DigestOutcome(digest=digest, markdown_sha256=SHA),
                artifacts=(artifact("a/x.json", digest_id="dig_other"),),
            )


class TestBuildingFromADomainRun:
    def test_every_pair_a_run_reported_is_recorded_blocking_first(self, tmp_path: Path) -> None:
        refusing, flagged = collision("A", "B"), collision("C", "D")
        run = domain_run(
            tmp_path / "runs" / "x",
            [],
            blocked=True,
            collisions=(refusing,),
            fingerprints=("cfp_" + "1" * 32,),
            possible_duplicates=(flagged,),
            possible_fingerprints=("cfp_" + "2" * 32,),
            sources={
                "cfp_" + "1" * 32: (("https://a/",), ("https://b/",)),
                "cfp_" + "2" * 32: (("https://c/",), ("https://d/",)),
            },
        )

        records = collision_records(run)

        assert [(c.kind, c.headlines) for c in records] == [
            ("blocking", ("A", "B")),
            ("flagged", ("C", "D")),
        ]
        assert records[0].sources == (("https://a/",), ("https://b/",))

    def test_verdicts_carry_the_story_and_milestone_applying_their_plan_made(
        self, tmp_path: Path
    ) -> None:
        ledger = StoryLedger(MemoryLedgerBackend())
        events = [tracked(1, 0), untracked(1, 1)]
        run = domain_run(tmp_path, events, ledger)

        created, nothing = verdict_outcomes(run)

        (story,) = ledger.list_stories()
        assert created.applied_event_id == story.event_id
        assert created.applied_milestone_id == story.milestones[0].milestone_id
        assert nothing.applied_event_id is None and nothing.applied_milestone_id is None

    def test_a_verdict_whose_plan_was_never_applied_is_refused(self, tmp_path: Path) -> None:
        run = domain_run(tmp_path, [tracked(1)], None)  # a refused batch applied nothing

        with pytest.raises(ValueError, match="has no applied plan"):
            verdict_outcomes(run)

    def test_domain_runs_come_in_the_order_they_ran_with_the_records_own_references(
        self, tmp_path: Path
    ) -> None:
        ledger = StoryLedger(MemoryLedgerBackend())
        runs = [
            domain_run(tmp_path / "a", [tracked(1)], ledger),
            domain_run(tmp_path / "b", [], domain=MonitoringDomain.LOGISTICS, blocked=False),
        ]
        refs = [ref(r.domain, r.run_id, "flagged" if i else "clear") for i, r in enumerate(runs)]

        completed = domain_run_outcomes(runs, refs, canonical=True)
        diagnostic = domain_run_outcomes(runs, refs, canonical=False)

        assert [(d.position, d.domain, d.preflight) for d in completed] == [
            (0, SHIP, "clear"),
            (1, MonitoringDomain.LOGISTICS, "flagged"),
        ]
        assert completed[0].artifact_dir == refs[0].run_dir
        assert len(completed[0].verdicts) == 1 and diagnostic[0].verdicts == ()
        assert completed[0].errors == {"collection": 1, "extraction": 2, "verification": 3}

    def test_usage_is_kept_by_stage(self, tmp_path: Path) -> None:
        usage = ProviderUsage(
            run_id=new_research_run_id(), provider="p", stage="verification", model_calls=2
        )
        run = domain_run(tmp_path, [], usage={"verification": usage})

        (outcome,) = domain_run_outcomes([run], [ref(run.domain, run.run_id)], canonical=True)

        assert outcome.usage == {"verification": usage}

    def test_a_run_without_the_records_reference_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="needs the record's reference"):
            domain_run_outcomes([domain_run(tmp_path, [])], [], canonical=True)


class TestIndexingArtefacts:
    def test_files_are_indexed_by_path_checksum_and_size(self, tmp_path: Path) -> None:
        run_dir = tmp_path / "runs" / "run_x"
        (run_dir / "nested").mkdir(parents=True)
        (run_dir / "results.jsonl").write_bytes(b"one\n")
        (run_dir / "nested" / "usage.json").write_bytes(b"{}")
        (run_dir / "half.tmp").write_bytes(b"skipped")

        run_id = new_research_run_id()
        refs = artifact_refs(tmp_path, run_dir, retention="diagnostic", research_run_id=run_id)

        assert [(r.kind, r.relative_path, r.bytes) for r in refs] == [
            ("usage", "runs/run_x/nested/usage.json", 2),
            ("results", "runs/run_x/results.jsonl", 4),
        ]
        assert {r.research_run_id for r in refs} == {run_id}
        assert refs[1].sha256 == hashlib.sha256(b"one\n").hexdigest()
        assert {r.retention_class for r in refs} == {"diagnostic"}

    def test_no_directory_is_no_files(self, tmp_path: Path) -> None:
        assert artifact_refs(tmp_path, None, retention="diagnostic") == ()
        assert artifact_refs(tmp_path, tmp_path / "missing", retention="diagnostic") == ()


class TestWholeOutcomes:
    def test_a_completed_daily_carries_verdicts_a_digest_and_both_kinds_of_files(
        self, tmp_path: Path
    ) -> None:
        ledger = StoryLedger(MemoryLedgerBackend())
        run_dir = tmp_path / "runs" / "run_a"
        run_dir.mkdir(parents=True)
        (run_dir / "results.jsonl").write_text("x", encoding="utf-8")
        digest = low_news_digest()
        digest_dir = tmp_path / "digests" / "daily" / "2026-10-01" / digest.digest_id
        digest_dir.mkdir(parents=True)
        (digest_dir / "daily_digest.md").write_text("# Digest\n", encoding="utf-8")
        (digest_dir / "daily_digest.json").write_text("{}", encoding="utf-8")
        run = domain_run(run_dir, [tracked(1)], ledger)
        refs = [
            DomainRunRef.model_validate(
                {"domain": SHIP, "run_dir": "runs/run_a", "preflight": "clear"}
            )
        ]

        outcome = daily_outcome(
            root=tmp_path,
            run_id="shadow-daily-2026-10-01-asia-dubai",
            attempt=attempt(),
            runs=[run],
            refs=refs,
            digest=digest,
            markdown="# Digest\n",
            digest_dir=digest_dir,
        )

        assert outcome.attempt_number == 1 and len(outcome.domain_runs[0].verdicts) == 1
        assert outcome.digest is not None
        assert outcome.digest.markdown_sha256 == hashlib.sha256(b"# Digest\n").hexdigest()
        kinds = {(a.kind, a.retention_class) for a in outcome.artifacts}
        assert kinds == {
            ("results", "diagnostic"),
            ("digest_markdown", "permanent"),
            ("digest_json", "permanent"),
        }

    def test_a_blocked_daily_carries_no_verdicts_and_no_digest(self, tmp_path: Path) -> None:
        run = domain_run(tmp_path / "runs" / "b", [tracked(1)], None, blocked=True)
        refs = [
            DomainRunRef.model_validate(
                {"domain": SHIP, "run_dir": "runs/b", "preflight": "blocked"}
            )
        ]

        outcome = daily_outcome(
            root=tmp_path,
            run_id="r",
            attempt=attempt(),
            runs=[run],
            refs=refs,
            digest=None,
            markdown=None,
            digest_dir=None,
        )

        assert outcome.digest is None
        assert outcome.domain_runs[0].verdicts == ()
        assert outcome.domain_runs[0].preflight == "blocked"

    def test_a_digest_needs_its_markdown_checksum(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="checksum of its Markdown"):
            daily_outcome(
                root=tmp_path, run_id="r", attempt=attempt(), runs=[], refs=[],
                digest=low_news_digest(), markdown=None, digest_dir=None,
            )  # fmt: skip

    def test_a_weekly_has_a_digest_and_no_domain_runs(self, tmp_path: Path) -> None:
        run = weekly_record()
        digest = weekly_digest(run)
        digest_dir = tmp_path / "digests" / "weekly" / "d" / digest.digest_id
        digest_dir.mkdir(parents=True)
        (digest_dir / "weekly_digest.md").write_text("w", encoding="utf-8")

        done = weekly_outcome(
            root=tmp_path, run_id=run.run_id, attempt=run.attempts[0], digest=digest,
            markdown="w", digest_dir=digest_dir,
        )  # fmt: skip
        failed = weekly_outcome(
            root=tmp_path, run_id=run.run_id, attempt=run.attempts[0], digest=None,
            markdown=None, digest_dir=None,
        )  # fmt: skip

        assert done.domain_runs == () and done.digest is not None
        assert [a.kind for a in done.artifacts] == ["digest_markdown"]
        assert failed.digest is None and failed.artifacts == ()
