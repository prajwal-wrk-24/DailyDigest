"""The runtime store seam: where shadow state lives, not what a run decides.

The orchestrator's behaviour is pinned by ``test_shadow_orchestrator``,
``test_collision_decisions`` and ``test_duplicate_adjudication``, which all run
through the store. This module pins the seam itself:

* ``TestRuntimeStoreContract`` is the behavioural contract every store must
  keep, run against the local and the Git store. A later store passes the same
  tests.
* ``TestFileLayout`` pins the one file layout both current stores share
  (ADR-0029), which is the file store's business and not the contract's.
* The remaining classes pin what the seam must not change: Daily's in-memory
  verdicts equal the files Weekly reads, a completed window creates no provider,
  and a retried BLOCKED day is reported only from its completed attempt.
"""

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import ClassVar

import pytest
from pydantic import ValidationError

from daily_digest.ledger import UnknownEventTypeError
from daily_digest.models.enums import MonitoringDomain, VerificationDecision
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.verification import DuplicateAdjudication
from daily_digest.reporting.assembler import assemble_daily_input
from daily_digest.reporting.daily import BlockedRunError, read_verified
from daily_digest.shadow import orchestrator
from daily_digest.shadow.gitstate import GitStateStore, LocalStateStore, write_layout
from daily_digest.shadow.orchestrator import allow_distinct, run_daily, run_weekly
from daily_digest.shadow.pipeline import DomainRun, Registries, load_registries, run_domain
from daily_digest.shadow.postgres import PostgresRuntimeStore
from daily_digest.shadow.records import (
    Attempt,
    CollisionDecision,
    DomainRunRef,
    Outcome,
    RunKind,
    RunRecord,
    RunStatus,
    daily_run_id,
    daily_window,
    decision_path,
    record_path,
    week_days,
    weekly_window,
    write_record,
)
from daily_digest.shadow.runtime import FileRuntimeStore, RuntimeStore, sha256_of
from daily_digest.verification.adjudication import CACHE_DIRNAME
from daily_digest.verification.artifacts import (
    PREFLIGHT_FILENAME,
    RESULTS_FILENAME,
    read_verdicts,
    verdicts_path,
)
from tests.factories import make_candidate, make_story, make_verified
from tests.factories_shadow import (
    Clock,
    World,
    capture_packets,
    context,
    dubai,
    git,
    git_remote,
    local_state,
    tree,
)
from tests.postgres_support import app_dsn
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

REPO = Path(__file__).resolve().parent.parent
SHIP = MonitoringDomain.SHIPPING_MARITIME
LOG = MonitoringDomain.LOGISTICS
MACRO = MonitoringDomain.MACROECONOMICS_TRADE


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


@pytest.fixture(params=["local", "git"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> FileRuntimeStore:
    """Each current runtime store, over a fresh and initialised state."""
    if request.param == "local":
        return local_state(tmp_path)
    return git_remote(tmp_path)[1]


def _record(
    day: int = 1,
    *,
    refs: tuple[DomainRunRef, ...] = (),
    status: RunStatus = RunStatus.COMPLETED,
) -> RunRecord:
    run_date = date(2026, 10, day)
    at = datetime(2026, 10, day, 1, 0, tzinfo=UTC)
    outcome = Outcome.COMPLETED if status is RunStatus.COMPLETED else Outcome.FAILED_PIPELINE
    return RunRecord(
        run_id=daily_run_id(run_date, timezone="Asia/Dubai"),
        kind=RunKind.DAILY,
        timezone="Asia/Dubai",
        run_date=run_date,
        status=status,
        window=daily_window(run_date, timezone="Asia/Dubai"),
        domain_runs=refs,
        config_fingerprint="f",
        attempts=(Attempt(number=1, started_at=at, finished_at=at, outcome=outcome),),
    )


def _ref(domain: MonitoringDomain, name: str, preflight: str = "clear") -> DomainRunRef:
    return DomainRunRef.model_validate(
        {"domain": domain, "run_dir": f"runs/{name}", "preflight": preflight}
    )


def _verdicts_file(root: Path, name: str, *headlines: str, preflight: str | None = None) -> None:
    run_dir = root / "runs" / name
    run_dir.mkdir(parents=True)
    events = [make_verified(candidate=make_candidate(headline=h)) for h in headlines]
    (run_dir / RESULTS_FILENAME).write_text(
        "".join(e.model_dump_json() + "\n" for e in events), encoding="utf-8"
    )
    if preflight is not None:
        (run_dir / PREFLIGHT_FILENAME).write_text(
            json.dumps({"status": preflight, "collisions": []}), encoding="utf-8"
        )


def _decision(fingerprint: str = "cfp_" + "a" * 32) -> CollisionDecision:
    return CollisionDecision(
        fingerprint=fingerprint,
        run_id="shadow-daily-2026-10-01-asia-dubai",
        reviewer="operator",
        reason="reviewed",
        decided_at=datetime(2026, 10, 1, 1, 0, tzinfo=UTC),
        headlines=("a", "b"),
        sources=(("https://a.example/",), ("https://b.example/",)),
        collision_reasons=("same node",),
    )


def _adjudication(fingerprint: str = "dfp_" + "b" * 32) -> DuplicateAdjudication:
    return DuplicateAdjudication.model_validate(
        {
            "fingerprint": fingerprint,
            "verdict": "SAME_DEVELOPMENT",
            "reason": "same",
            "group_ids": ("grp_a", "grp_b"),
            "headlines": ("a", "b"),
            "urls": (("https://a.example/",), ("https://b.example/",)),
            "model": "m",
            "prompt_sha256": "p",
        }
    )


class TestRuntimeStoreContract:
    """What any runtime store must do, whatever it is made durable in: the local and the Git
    store here, and PostgreSQL against the test database (``pytest -m postgres``)."""

    @pytest.fixture(params=["local", "git", pytest.param("postgres", marks=pytest.mark.postgres)])
    def store(self, request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[RuntimeStore]:
        if request.param == "local":
            yield local_state(tmp_path)
        elif request.param == "git":
            yield git_remote(tmp_path)[1]
        else:
            request.getfixturevalue("clean_database")
            dsn = app_dsn(request.getfixturevalue("test_dsn"))
            with PostgresRuntimeStore(dsn, tmp_path / "shadow") as postgres:
                yield postgres

    def test_a_unit_of_work_reads_its_own_provisional_writes_then_persists_them(
        self, store: RuntimeStore
    ) -> None:
        base = store.verify()
        assert store.records() == {} and store.decisions() == {}
        first = _record(1, status=RunStatus.FAILED)
        second = _record(2, status=RunStatus.FAILED)

        store.save_record(first)
        store.save_record(second, review="r")
        store.save_decision(_decision())

        assert store.records() == {first.run_id: first, second.run_id: second}
        assert store.decisions() == {_decision().fingerprint: _decision()}
        store.persist("shadow: test", base=base)
        assert store.records() == {first.run_id: first, second.run_id: second}
        assert store.decisions() == {_decision().fingerprint: _decision()}

    def test_a_fresh_store_has_an_empty_ledger_and_a_stable_version(
        self, store: RuntimeStore
    ) -> None:
        assert store.stories() == ()
        assert store.ledger_version() == store.ledger_version()

    def test_the_adjudication_cache_keeps_a_decision_at_once(self, store: RuntimeStore) -> None:
        cache = store.adjudication_cache()
        decision = _adjudication()
        key = (decision.fingerprint, decision.model, decision.prompt_sha256)
        assert cache.get(*key) is None

        cache.put(decision)

        assert cache.get(*key) == decision
        assert store.adjudication_cache().get(*key) == decision

    def test_a_run_works_on_a_staged_ledger_until_it_is_promoted(
        self, store: RuntimeStore, registries: Registries
    ) -> None:
        store.stage_ledger()
        first = store.open_staged_ledger(registries.event_types).create_story(make_story())
        before = store.ledger_version()

        # Provisional work is not the ledger yet.
        assert store.stories() == ()
        assert store.ledger_version() == before

        store.promote_staged_ledger()
        store.discard_staged_ledger()

        # Promoted: this store now holds it (durability is persist's, not promote's).
        assert store.stories() == (first,)
        assert store.ledger_version() != before

    def test_a_discarded_stage_changes_nothing(
        self, store: RuntimeStore, registries: Registries
    ) -> None:
        before = store.ledger_version()

        store.stage_ledger()
        store.open_staged_ledger(registries.event_types).create_story(make_story())
        store.discard_staged_ledger()

        assert store.stories() == ()
        assert store.ledger_version() == before

    def test_a_stage_starts_from_the_ledger_and_forgets_an_earlier_stage(
        self, store: RuntimeStore, registries: Registries
    ) -> None:
        store.stage_ledger()
        first = store.open_staged_ledger(registries.event_types).create_story(make_story())
        store.promote_staged_ledger()
        store.discard_staged_ledger()

        store.stage_ledger()
        staged = store.open_staged_ledger(registries.event_types)
        assert staged.list_stories() == (first,)
        staged.create_story(make_story())

        store.stage_ledger()  # begins again from the ledger, dropping the abandoned work
        assert store.open_staged_ledger(registries.event_types).list_stories() == (first,)

    def test_promoting_a_stage_that_changed_nothing_leaves_the_version_alone(
        self, store: RuntimeStore, registries: Registries
    ) -> None:
        before = store.ledger_version()

        store.stage_ledger()
        store.open_staged_ledger(registries.event_types)
        store.promote_staged_ledger()
        store.discard_staged_ledger()

        assert store.ledger_version() == before and store.stories() == ()

    def test_the_staged_ledger_keeps_the_event_type_rule(
        self, store: RuntimeStore, registries: Registries
    ) -> None:
        store.stage_ledger()
        staged = store.open_staged_ledger(registries.event_types)

        with pytest.raises(UnknownEventTypeError, match="not in the configured taxonomy"):
            staged.create_story(make_story(event_type="NOT_A_REAL_TYPE"))

    def test_the_stories_snapshot_is_read_only(
        self, store: RuntimeStore, registries: Registries
    ) -> None:
        store.stage_ledger()
        store.open_staged_ledger(registries.event_types).create_story(make_story())
        store.promote_staged_ledger()
        store.discard_staged_ledger()

        snapshot = store.stories()

        assert isinstance(snapshot, tuple)
        assert not hasattr(snapshot, "create_story")
        assert store.stories() == snapshot

    def test_no_runs_and_runs_without_domain_runs_have_no_verdicts(
        self, store: RuntimeStore
    ) -> None:
        assert store.verified_developments([]) == ()
        assert store.verified_developments([_record()]) == ()


def _as_a_runtime_store(store: PostgresRuntimeStore) -> RuntimeStore:
    """mypy checks the PostgreSQL store against the protocol; no server is needed."""
    return store


class TestWhichStoresNeedAnOutcome:
    def test_the_file_stores_read_what_a_run_produced_from_their_files_and_postgres_cannot(
        self,
    ) -> None:
        assert FileRuntimeStore.wants_outcome is False
        assert LocalStateStore.wants_outcome is False
        assert GitStateStore.wants_outcome is False
        assert PostgresRuntimeStore.wants_outcome is True

    def test_the_postgres_store_has_every_operation_of_the_protocol(self) -> None:
        operations = {
            name
            for name, member in vars(RuntimeStore).items()
            if callable(member) and not name.startswith("_")
        }

        assert operations >= {"verify", "persist", "records", "stories", "stage_ledger"}
        assert operations <= set(dir(PostgresRuntimeStore))


class TestFileLayout:
    """The one layout both current stores share (ADR-0029)."""

    def test_a_run_is_stored_where_adr_0029_says(self, store: FileRuntimeStore) -> None:
        record = _record()
        store.save_record(record, review="# review\n")
        store.save_decision(_decision())
        store.adjudication_cache().put(_adjudication())

        directory = record_path(store.root, record.run_id).parent
        assert (directory / "review.md").read_text("utf-8") == "# review\n"
        assert decision_path(store.root, _decision().fingerprint).exists()
        assert (store.root / CACHE_DIRNAME / f"{_adjudication().fingerprint}.json").exists()

    def test_a_record_without_a_review_writes_no_review(self, store: FileRuntimeStore) -> None:
        record = _record()
        store.save_record(record)

        assert not (record_path(store.root, record.run_id).parent / "review.md").exists()

    def test_the_record_is_written_after_its_review(
        self, store: FileRuntimeStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        record = _record()
        seen: list[bool] = []

        def spy(root: Path, written: RunRecord) -> Path:
            seen.append((record_path(root, written.run_id).parent / "review.md").exists())
            return write_record(root, written)

        monkeypatch.setattr("daily_digest.shadow.runtime.write_record", spy)
        store.save_record(record, review="r")

        assert seen == [True]

    def test_the_ledger_version_is_the_ledger_files_checksum(self, store: FileRuntimeStore) -> None:
        durable = store.root / "state" / "story_ledger.jsonl"
        assert store.ledger_version() == sha256_of(durable)

        durable.unlink()
        assert store.ledger_version() is None
        assert store.stories() == ()

    def test_promoting_when_the_run_wrote_nothing_creates_no_ledger_file(
        self, store: FileRuntimeStore, registries: Registries
    ) -> None:
        (store.root / "state" / "story_ledger.jsonl").unlink()

        store.stage_ledger()
        store.open_staged_ledger(registries.event_types)
        store.promote_staged_ledger()
        store.discard_staged_ledger()

        assert store.ledger_version() is None
        assert not (store.root / ".staging").exists()

    def test_the_stage_lives_in_a_staging_directory_that_discard_removes(
        self, store: FileRuntimeStore
    ) -> None:
        store.stage_ledger()
        assert (store.root / ".staging" / "story_ledger.jsonl").exists()

        store.discard_staged_ledger()

        assert not (store.root / ".staging").exists()

    def test_verdicts_equal_what_the_current_reader_returns_in_the_same_order(
        self, store: FileRuntimeStore
    ) -> None:
        _verdicts_file(store.root, "run_a", "A1", "A2", preflight="clear")
        _verdicts_file(store.root, "run_b", "B1", preflight="flagged")
        _verdicts_file(store.root, "run_c", "C1", "C2", "C3")
        names = ("run_a", "run_b", "run_c")
        refs = tuple(_ref(LOG, n) for n in names)
        first, second = _record(1, refs=refs[:2]), _record(2, refs=refs[2:])

        read = store.verified_developments([first, second])

        assert read == read_verified([store.root / "runs" / n for n in names])
        assert [e.candidate.headline for e in read] == ["A1", "A2", "B1", "C1", "C2", "C3"]

    def test_a_run_with_no_results_is_an_error_as_before(self, store: FileRuntimeStore) -> None:
        (store.root / "runs" / "run_x").mkdir(parents=True)
        record = _record(refs=(_ref(LOG, "run_x"),))

        with pytest.raises(FileNotFoundError, match="a verified run"):
            store.verified_developments([record])

    def test_reading_verdicts_applies_no_policy_and_ignores_the_diagnostic_file(
        self, store: FileRuntimeStore
    ) -> None:
        # Whether a refused run may be reported is the orchestrator's rule, applied
        # to the run record. The store only reads; the diagnostic file is not consulted.
        _verdicts_file(store.root, "run_a", "A1", preflight="blocked")
        record = _record(refs=(_ref(LOG, "run_a", "blocked"),))

        assert len(store.verified_developments([record])) == 1
        # The file-based developer reader still honours the diagnostic file.
        with pytest.raises(BlockedRunError):
            read_verified([store.root / "runs" / "run_a"])

    def test_write_layout_makes_a_runnable_directory(self, tmp_path: Path) -> None:
        write_layout(tmp_path / "s", branch="shadow-state")
        fresh = LocalStateStore(tmp_path / "s")

        assert fresh.verify() is None
        assert fresh.records() == {} and fresh.decisions() == {}


class TestCollisionPairs:
    PAIR: ClassVar[dict[str, object]] = {
        "fingerprint": "cfp_" + "c" * 32,
        "headlines": ["One", "Two"],
        "reasons": ["same node"],
        "sources": [["https://a.example/"], ["https://b.example/"]],
    }

    def _blocked(self, summary: dict[str, object]) -> RunRecord:
        return _record().model_copy(update={"summary": summary})

    def test_a_run_that_reported_no_collision_has_no_pairs(self) -> None:
        assert _record().collision_pairs() == {}
        clear = self._blocked({"collision": {"status": "clear", "waived": []}})
        assert clear.collision_pairs() == {}

    def test_pairs_are_typed_and_keyed_by_fingerprint(self) -> None:
        record = self._blocked({"collision": {"status": "blocked", "pairs": [self.PAIR]}})

        (pair,) = record.collision_pairs().values()

        assert record.collision_pairs()[pair.fingerprint] == pair
        assert pair.headlines == ("One", "Two")
        assert pair.reasons == ("same node",)
        assert pair.sources == (("https://a.example/",), ("https://b.example/",))

    def test_the_serialised_summary_is_exactly_what_it_was(self, store: FileRuntimeStore) -> None:
        summary: dict[str, object] = {"collision": {"status": "blocked", "pairs": [self.PAIR]}}
        record = self._blocked(summary)
        store.save_record(record)

        on_disk = json.loads(record_path(store.root, record.run_id).read_text("utf-8"))

        assert on_disk["summary"] == summary
        assert store.records()[record.run_id].collision_pairs() == record.collision_pairs()

    def test_a_malformed_pair_is_refused_not_guessed(self) -> None:
        bad = {**self.PAIR, "fingerprint": "not-a-fingerprint"}

        with pytest.raises(ValidationError):
            self._blocked({"collision": {"pairs": [bad]}}).collision_pairs()
        with pytest.raises(ValidationError):
            thin = {"fingerprint": self.PAIR["fingerprint"]}
            self._blocked({"collision": {"pairs": [thin]}}).collision_pairs()


def _never(*_: object) -> object:
    raise AssertionError("a completed window must not create a provider")


def _capture_domain_runs(monkeypatch: pytest.MonkeyPatch) -> list[DomainRun]:
    """Record every ``DomainRun`` the orchestrator's pipeline returns."""
    runs: list[DomainRun] = []
    real = run_domain

    def spy(*args: object, **kwargs: object) -> DomainRun:
        run = real(*args, **kwargs)  # type: ignore[arg-type]
        runs.append(run)
        return run

    monkeypatch.setattr(orchestrator, "run_domain", spy)
    return runs


class TestDailyVerdictsAreWeeklysVerdicts:
    """Daily reports its in-memory verdicts; Weekly reads the files. They must
    never drift apart."""

    def test_the_in_memory_verdicts_equal_the_persisted_ones_for_every_domain_run(
        self,
        tmp_path: Path,
        registries: Registries,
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
        runs = _capture_domain_runs(monkeypatch)
        store = local_state(tmp_path)
        ctx = context(registries, store, clock, canonical)

        assert run_daily(ctx, world.providers).outcome is Outcome.COMPLETED
        world.pages = {LOG: [gwc_construction()]}  # day 2: an UPDATE of day 1's story
        clock.at(dubai(DAY1 + timedelta(days=1)))
        assert run_daily(ctx, world.providers).outcome is Outcome.COMPLETED

        assert len(runs) == 14
        for run in runs:
            assert read_verdicts(verdicts_path(run.run_dir)) == run.verified
        verdicts = [event for run in runs for event in run.verified]
        assert {e.decision for e in verdicts} >= {
            VerificationDecision.NEW,
            VerificationDecision.UPDATE,
        }
        assert any(e.candidate.release is not None for e in verdicts)
        assert len({run.domain for run in runs if run.verified}) >= 3

    def test_the_daily_packet_equals_one_rebuilt_from_the_files(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()], LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        store = local_state(tmp_path)

        def forbidden(path: Path) -> object:
            raise AssertionError(f"the Daily run re-read {path}")

        monkeypatch.setattr("daily_digest.shadow.runtime.read_verdicts", forbidden)
        result = run_daily(context(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.COMPLETED, result.message
        record = result.record
        assert record is not None and record.window is not None
        # The verdict files are still written, as a diagnostic and for Weekly.
        written = [store.root / ref.run_dir / RESULTS_FILENAME for ref in record.domain_runs]
        assert written and all(path.exists() for path in written)

        monkeypatch.undo()
        from_files = assemble_daily_input(
            store.verified_developments([record]),
            stories=store.stories(),
            window=record.window,
            event_types=registries.event_types,
            domains=registries.domains,
            indicators=registries.indicators,
            limits=registries.app.reporting.daily,
        )
        assert world.daily_packet == from_files
        assert world.daily_packet is not None and len(world.daily_packet.entries) == 2


class TestAWeeklyReadsOnlyWhatCompleted:
    def test_a_completed_window_creates_no_provider_at_all(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        ctx = context(registries, store, clock, canonical)
        assert run_daily(ctx, world.providers).outcome is Outcome.COMPLETED
        snapshot, head = tree(store.root), git("rev-parse", "HEAD", cwd=store.root)

        clock.at(clock.now + timedelta(hours=2))
        again = run_daily(ctx, _never)  # type: ignore[arg-type]

        assert again.outcome is Outcome.ALREADY_COMPLETED
        assert tree(store.root) == snapshot
        assert git("rev-parse", "HEAD", cwd=store.root) == head

    def test_a_completed_weekly_creates_no_provider_at_all(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()])
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        ctx = context(registries, store, clock, canonical)
        settle_week(ctx, world, clock, pages={DAY1: {SHIP: [msc_service()]}})
        first = run_weekly(ctx, world.providers)
        assert first.outcome is Outcome.COMPLETED, first.message
        snapshot, head = tree(store.root), git("rev-parse", "HEAD", cwd=store.root)
        writer_calls = world.writer_calls
        assert writer_calls >= 1

        clock.at(clock.now + timedelta(hours=2))
        again = run_weekly(ctx, _never)  # type: ignore[arg-type]

        assert again.outcome is Outcome.ALREADY_COMPLETED
        assert again.exit_code == 0
        assert tree(store.root) == snapshot
        assert git("rev-parse", "HEAD", cwd=store.root) == head
        assert world.writer_calls == writer_calls

    def test_weekly_refuses_a_run_whose_record_says_its_batch_was_blocked(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
    ) -> None:
        world = World(registries=registries)
        store = local_state(tmp_path)
        ctx = context(registries, store, clock, canonical)
        settle_week(ctx, world, clock)
        window = weekly_window(WEEK_END, timezone="Asia/Dubai", week_ends_on="sunday")
        record = store.records()[daily_run_id(week_days(window)[0], timezone="Asia/Dubai")]
        store.save_record(
            record.model_copy(
                update={
                    "domain_runs": (
                        record.domain_runs[0].model_copy(update={"preflight": "blocked"}),
                        *record.domain_runs[1:],
                    )
                }
            )
        )

        result = run_weekly(ctx, world.providers)

        assert result.outcome is Outcome.FAILED_VALIDATION
        assert "refused by the CREATE-collision preflight" in result.message
        assert result.record is not None and result.record.status is RunStatus.FAILED
        assert not (store.root / "digests" / "weekly").exists()

    def test_a_retried_blocked_day_is_reported_from_its_completed_attempt_only(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(
            registries,
            LOGISTICS=[gwc_park()],
            MACROECONOMICS_TRADE=[macro_forecast("imf", 3.4), macro_forecast("world-bank", 3.1)],
        )
        capture_packets(monkeypatch, world)
        store = local_state(tmp_path)
        ctx = context(registries, store, clock, canonical)
        window = weekly_window(WEEK_END, timezone="Asia/Dubai", week_ends_on="sunday")
        first_day, *later_days = week_days(window)

        # BLOCKED by a hard release-identity collision, which no decision can waive -> the
        # day's pages change (the second forecast is gone) -> retry -> COMPLETED.
        clock.at(dubai(first_day))
        blocked = run_daily(ctx, world.providers)
        assert blocked.outcome is Outcome.BLOCKED_COLLISION and blocked.record is not None
        (fingerprint,) = blocked.record.collision_pairs()
        refused = allow_distinct(
            ctx, blocked.run_id, fingerprint=fingerprint, reviewer="operator", reason="reviewed"
        )
        assert refused.outcome is Outcome.FAILED_CONFIG
        world.pages[MonitoringDomain.MACROECONOMICS_TRADE] = [macro_forecast("imf", 3.4)]
        retried = run_daily(ctx, world.providers, retry_blocked=True)
        assert retried.outcome is Outcome.COMPLETED, retried.message
        assert retried.record is not None and len(retried.record.attempts) == 2

        # The rest of the week is quiet; then the weekly runs.
        world.pages = {}
        for day in later_days:
            clock.at(dubai(day))
            assert run_daily(ctx, world.providers).exit_code == 0
        clock.at(dubai(WEEK_END, hour=7))
        read: list[tuple[tuple[RunRecord, ...], tuple[VerifiedEvent, ...]]] = []
        real = store.verified_developments

        def spy(records: list[RunRecord]) -> tuple[VerifiedEvent, ...]:
            out = real(records)
            read.append((tuple(records), out))
            return out

        monkeypatch.setattr(store, "verified_developments", spy)
        weekly = run_weekly(ctx, world.providers)

        assert weekly.outcome is Outcome.COMPLETED, weekly.message
        ((records, verdicts),) = read
        blocked_attempt = store.verified_developments([blocked.record])
        assert blocked_attempt, "the blocked attempt must have left verdicts to be excluded"
        blocked_dirs = {ref.run_dir for ref in blocked.record.domain_runs}
        read_dirs = {ref.run_dir for record in records for ref in record.domain_runs}
        assert read_dirs.isdisjoint(blocked_dirs)
        assert len(records) == 7 and weekly.summary["domain_runs_read"] == 7 * 7
        read_ids = {e.candidate.candidate_id for e in verdicts}
        blocked_ids = {e.candidate.candidate_id for e in blocked_attempt}
        assert read_ids and read_ids.isdisjoint(blocked_ids)
        assert read_ids == {
            e.candidate.candidate_id for e in store.verified_developments([retried.record])
        }
