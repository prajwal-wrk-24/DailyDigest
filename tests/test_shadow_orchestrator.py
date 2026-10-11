"""Daily and Weekly shadow orchestration (Milestone 9A), network-free.

Scripted search pages and model answers stand in for Brave and OpenAI; every
stage in between is production code, and the shadow state is a real Git
branch on a temporary bare remote wherever persistence is under test.
"""

from datetime import date, timedelta
from pathlib import Path

import pytest

from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.events import VerifiedEvent
from daily_digest.providers.errors import (
    ProviderAuthError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderResponseError,
)
from daily_digest.reporting.writer import DraftValidationError
from daily_digest.shadow import orchestrator
from daily_digest.shadow.gitstate import GitStateStore
from daily_digest.shadow.orchestrator import (
    DOMAIN_ORDER,
    ShadowContext,
    abandon,
    run_daily,
    run_weekly,
)
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.records import (
    Outcome,
    RunKind,
    RunStatus,
    daily_run_id,
    daily_window,
    load_records,
    week_days,
    weekly_window,
)
from daily_digest.shadow.runtime import sha256_of
from tests.factories_shadow import (
    Clock,
    Page,
    World,
    capture_packets,
    clone,
    context,
    dubai,
    extraction,
    git,
    git_remote,
    local_state,
    tree,
    verdict,
)

REPO = Path(__file__).resolve().parent.parent
DAY1 = date(2026, 10, 1)
SHIP = MonitoringDomain.SHIPPING_MARITIME
LOG = MonitoringDomain.LOGISTICS
MACRO = MonitoringDomain.MACROECONOMICS_TRADE


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture
def canonical(tmp_path: Path) -> Path:
    """A stand-in canonical ledger whose checksum every run must preserve."""
    path = tmp_path / "canonical" / "state" / "story_ledger.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture
def clock() -> Clock:
    return Clock(dubai(DAY1))


def msc_service() -> Page:
    return Page(
        url="https://www.example-shipping-news.com/msc-jebel-ali-mombasa",
        title="MSC launches Jebel Ali-Mombasa service",
        extraction=extraction(
            "MSC launches a Jebel Ali-Mombasa service",
            "SERVICE_LAUNCH",
            entities=("MSC",),
            countries=("United Arab Emirates", "Kenya"),
        ),
        verdict=verdict(new_state="MSC launched a Jebel Ali-Mombasa service."),
    )


def gwc_park() -> Page:
    return Page(
        url="https://www.gwclogistics.com/news/ras-bu-fontas-logistics-park",
        title="Gulf Warehousing Company announces Ras Bu Fontas logistics park",
        extraction=extraction(
            "Gulf Warehousing Company announces a logistics park at Ras Bu Fontas",
            "LOGISTICS_FACILITY_PROJECT",
            entities=("Gulf Warehousing Company",),
            countries=("Qatar",),
        ),
        verdict=verdict(new_state="GWC announced a Ras Bu Fontas logistics park."),
    )


def gwc_construction() -> Page:
    return Page(
        url="https://www.gwclogistics.com/news/ras-bu-fontas-construction",
        title="GWC starts construction of Ras Bu Fontas logistics park",
        extraction=extraction(
            "Gulf Warehousing Company starts building its Ras Bu Fontas logistics park",
            "LOGISTICS_FACILITY_PROJECT",
            entities=("Gulf Warehousing Company",),
            countries=("Qatar",),
        ),
        verdict=verdict(
            decision="UPDATE",
            matches="Gulf Warehousing Company announces a logistics park at Ras Bu Fontas",
            new_state="Construction started.",
        ),
    )


def macro_forecast(issuer: str, value: float) -> Page:
    return Page(
        url=f"https://www.example-wire.com/{issuer}-qatar-gdp-2026",
        title=f"{issuer} projects Qatar growth of {value}% in 2026",
        extraction=extraction(
            f"{issuer} projects Qatar real GDP growth of {value}% for 2026",
            "INDICATOR_FORECAST",
            entities=(issuer,),
            countries=("Qatar",),
            release={
                "indicator": "qatar-gdp",
                "issuer": issuer,
                "reference_period": "2026",
                "figures": [{"measure": "real-growth-yoy-pct", "value": value}],
            },
        ),
        verdict=verdict(new_state=f"{issuer} projects {value}%."),
    )


def world_with(registries: Registries, **pages: list[Page]) -> World:
    world = World(registries=registries)
    for name, items in pages.items():
        world.pages[MonitoringDomain[name]] = items
    return world


def _ctx(
    registries: Registries, store: GitStateStore, clock: Clock, canonical: Path
) -> ShadowContext:
    return context(registries, store, clock, canonical)


WEEK_END = date(2026, 10, 4)
"""A Sunday: its week's daily runs are 28 September to 4 October."""


def settle_week(
    ctx: ShadowContext,
    world: World,
    clock: Clock,
    *,
    pages: dict[date, dict[MonitoringDomain, list[Page]]] | None = None,
    abandoned: tuple[date, ...] = (),
) -> None:
    """Run (at 05:00) or abandon each of the week's seven daily runs."""
    for day in week_days(weekly_window(WEEK_END, timezone="Asia/Dubai", week_ends_on="sunday")):
        clock.at(dubai(day))
        if day in abandoned:
            assert abandon(ctx, daily_run_id(day, timezone="Asia/Dubai"), reason="not run")
            continue
        world.pages = (pages or {}).get(day, {})
        result = run_daily(ctx, world.providers)
        assert result.exit_code == 0, result.message
    clock.at(dubai(WEEK_END, hour=7))


class TestDailyCompletes:
    def test_all_seven_domains_run_into_the_shadow_ledger_and_the_run_is_recorded(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()], LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        remote, store = git_remote(tmp_path)
        before = sha256_of(canonical)

        result = run_daily(_ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.COMPLETED, result.message
        assert result.exit_code == 0
        record = result.record
        assert record is not None
        assert record.status is RunStatus.COMPLETED
        assert record.run_id == "shadow-daily-2026-10-01-asia-dubai"
        assert [ref.domain for ref in record.domain_runs] == list(DOMAIN_ORDER)
        assert result.summary["domains_not_run"] == []
        assert result.summary["verdicts"] == {"NEW": 2}
        assert result.summary["ledger_created"] == 2
        assert result.summary["daily"]["items"] == 2
        assert world.writer_calls == 1
        assert record.window is not None
        assert record.window.end - record.window.start >= timedelta(hours=24)
        # The shadow ledger holds both stories; the canonical one is untouched.
        stories = StoryLedger(store.root / "state" / "story_ledger.jsonl").list_stories()
        assert len(stories) == 2
        assert sha256_of(canonical) == before == record.canonical_ledger
        # Durable on the remote: a fresh checkout on another runner sees it all.
        other = clone(remote, tmp_path / "runner-2")
        assert load_records(other)[record.run_id].status is RunStatus.COMPLETED
        assert (other / str(record.digest_dir) / "daily_digest.md").exists()
        assert (other / "shadow_runs" / record.run_id / "review.md").exists()
        assert "COMPLETED" in git("log", "-1", "--format=%s", cwd=other)
        assert not (store.root / ".staging").exists()

    def test_a_quiet_day_publishes_the_fixed_text_without_a_writer_call(
        self, tmp_path: Path, registries: Registries, clock: Clock, canonical: Path
    ) -> None:
        world = World(registries=registries)
        store = local_state(tmp_path)

        result = run_daily(_ctx(registries, store, clock, canonical), world.providers)  # type: ignore[arg-type]

        assert result.outcome is Outcome.COMPLETED
        assert result.summary["daily"]["status"] == "LOW_NEWS"
        assert world.writer_calls == 0

    def test_review_packet_lists_selected_items_sources_and_metrics(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()])
        capture_packets(monkeypatch, world)
        store = local_state(tmp_path)

        result = run_daily(_ctx(registries, store, clock, canonical), world.providers)  # type: ignore[arg-type]

        assert result.record is not None
        review = (store.root / "shadow_runs" / result.run_id / "review.md").read_text("utf-8")
        assert "MSC launches a Jebel Ali-Mombasa service" in review
        assert "https://www.example-shipping-news.com/msc-jebel-ali-mombasa" in review
        assert "## Metrics" in review
        assert "missed important story" in review


class TestSameWindowRerun:
    def test_a_completed_day_is_never_processed_again(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """M8: re-applying a batch is not idempotent, and an untracked
        reportable development would be published twice. The completion
        record makes the retried window a no-op."""
        untracked = msc_service()
        untracked.verdict = verdict(should_track=False, new_state="Reported, not tracked.")
        world = world_with(registries, SHIPPING_MARITIME=[untracked], LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        remote, store = git_remote(tmp_path)
        ctx = _ctx(registries, store, clock, canonical)
        first = run_daily(ctx, world.providers)
        assert first.outcome is Outcome.COMPLETED
        snapshot = tree(store.root)
        head = git("rev-parse", "HEAD", cwd=store.root)
        calls = (world.extraction_calls, world.verifier_calls, world.writer_calls)

        clock.at(clock.now + timedelta(hours=3))
        again = run_daily(ctx, world.providers)

        assert again.outcome is Outcome.ALREADY_COMPLETED
        assert again.exit_code == 0
        assert tree(store.root) == snapshot  # no ledger write, no second digest
        assert git("rev-parse", "HEAD", cwd=store.root) == head
        assert git("ls-remote", str(remote), "shadow-state").split()[0] == head
        assert (world.extraction_calls, world.verifier_calls, world.writer_calls) == calls
        assert len(list((store.root / "digests" / "daily").rglob("daily_digest.md"))) == 1

    def test_a_separate_runner_retrying_the_window_also_does_nothing(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        remote, store = git_remote(tmp_path)
        assert run_daily(_ctx(registries, store, clock, canonical), world.providers).exit_code == 0

        retry = GitStateStore(clone(remote, tmp_path / "runner-2"), branch="shadow-state")
        result = run_daily(_ctx(registries, retry, clock, canonical), world.providers)

        assert result.outcome is Outcome.ALREADY_COMPLETED


class TestSequentialDays:
    def test_state_continues_across_days_and_separate_runners(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        remote, store = git_remote(tmp_path)
        day1 = run_daily(_ctx(registries, store, clock, canonical), world.providers)
        assert day1.outcome is Outcome.COMPLETED

        # Day 2, on a fresh runner: the construction update matches day 1's story.
        world.pages = {LOG: [gwc_construction()]}
        clock.at(dubai(DAY1 + timedelta(days=1)))
        runner2 = GitStateStore(clone(remote, tmp_path / "runner-2"), branch="shadow-state")
        day2 = run_daily(_ctx(registries, runner2, clock, canonical), world.providers)

        assert day2.outcome is Outcome.COMPLETED, day2.message
        assert day2.summary["ledger_updated"] == 1
        assert day2.summary["ledger_created"] == 0
        stories = StoryLedger(runner2.root / "state" / "story_ledger.jsonl").list_stories()
        assert len(stories) == 1
        assert len(stories[0].milestones) == 2
        # Gap-free, non-overlapping windows.
        assert day1.record and day2.record and day1.record.window and day2.record.window
        assert day2.record.window.start == day1.record.window.end
        assert day2.record.run_id == "shadow-daily-2026-10-02-asia-dubai"


class TestFailures:
    @pytest.mark.parametrize(
        ("error", "classification"),
        [
            (ProviderQuotaExhaustedError("insufficient_quota"), "quota_exhausted"),
            (ProviderAuthError("401"), "auth"),
            (ProviderRateLimitError("429 after 3 attempts"), "rate_limited"),
        ],
    )
    def test_a_provider_failure_fails_fast_and_is_never_completed(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
        error: Exception,
        classification: str,
    ) -> None:
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()])
        world.model_failures["extraction"] = error  # type: ignore[assignment]
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        ledger_before = sha256_of(store.root / "state" / "story_ledger.jsonl")

        result = run_daily(_ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_PROVIDER
        assert result.exit_code == 5
        assert result.record is not None
        assert result.record.status is RunStatus.FAILED
        attempt = result.record.attempts[-1]
        assert attempt.error_classification == classification
        # Stopped at the first failing call: one domain started, none finished.
        assert world.extraction_calls == 0
        assert result.summary["domains_not_run"] == [str(d) for d in DOMAIN_ORDER]
        assert result.record.digest_dir is None
        assert not (store.root / "digests").exists()
        assert sha256_of(store.root / "state" / "story_ledger.jsonl") == ledger_before

    def test_a_failed_day_is_retried_from_the_untouched_state(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()], LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        ctx = _ctx(registries, store, clock, canonical)
        world.model_failures["daily_writer"] = ProviderAuthError("401")

        failed = run_daily(ctx, world.providers)

        assert failed.outcome is Outcome.FAILED_PROVIDER
        # Every domain ran and applied to the staged ledger, but nothing was promoted.
        assert failed.summary["ledger_created"] == 2
        assert StoryLedger(store.root / "state" / "story_ledger.jsonl").list_stories() == ()

        del world.model_failures["daily_writer"]
        retried = run_daily(ctx, world.providers)

        assert retried.outcome is Outcome.COMPLETED
        assert retried.record is not None
        assert [a.outcome for a in retried.record.attempts] == [
            Outcome.FAILED_PROVIDER,
            Outcome.COMPLETED,
        ]
        # Applied once, not twice.
        assert len(StoryLedger(store.root / "state" / "story_ledger.jsonl").list_stories()) == 2

    def test_every_search_failing_is_a_failed_run_not_a_quiet_one(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = World(registries=registries)
        world.search_failures["*"] = ProviderResponseError("unparseable")
        store = local_state(tmp_path)

        result = run_daily(_ctx(registries, store, clock, canonical), world.providers)  # type: ignore[arg-type]

        assert result.outcome is Outcome.FAILED_PROVIDER
        assert result.record is not None
        assert result.record.attempts[-1].error_classification == "stage_failed"

    def test_an_invalid_draft_fails_validation_and_publishes_nothing(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()])
        capture_packets(monkeypatch, world)
        monkeypatch.setattr(
            orchestrator,
            "generate_daily_digest",
            lambda *a, **k: (_ for _ in ()).throw(DraftValidationError(("a URL in the draft",))),
        )
        store = local_state(tmp_path)

        result = run_daily(_ctx(registries, store, clock, canonical), world.providers)  # type: ignore[arg-type]

        assert result.outcome is Outcome.FAILED_VALIDATION
        assert result.exit_code == 6
        assert not (store.root / "digests").exists()

    def test_an_unexpected_error_is_a_recorded_pipeline_failure(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = World(registries=registries)

        def broken(*args: object, **kwargs: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(orchestrator, "run_domain", broken)
        store = local_state(tmp_path)

        result = run_daily(_ctx(registries, store, clock, canonical), world.providers)  # type: ignore[arg-type]

        assert result.outcome is Outcome.FAILED_PIPELINE
        assert result.exit_code == 1
        assert result.record is not None
        assert result.record.status is RunStatus.FAILED

    def test_a_retry_hours_later_reports_the_identical_window_and_stamps(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()])
        capture_packets(monkeypatch, world)
        store = local_state(tmp_path)
        ctx = _ctx(registries, store, clock, canonical)  # type: ignore[arg-type]
        world.model_failures["daily_writer"] = ProviderAuthError("401")
        failed = run_daily(ctx, world.providers)
        del world.model_failures["daily_writer"]

        clock.at(dubai(DAY1, hour=17))
        retried = run_daily(ctx, world.providers)

        window = daily_window(DAY1, timezone="Asia/Dubai")
        assert failed.record is not None and retried.record is not None
        assert failed.record.window == retried.record.window == window
        assert window.local(window.start).isoformat() == "2026-09-30T00:00:00+04:00"
        assert window.local(window.end).isoformat() == "2026-10-01T00:00:00+04:00"
        stamps = [
            VerifiedEvent.model_validate_json(line).verified_at
            for ref in (failed.record.attempts[0].domain_runs[0], retried.record.domain_runs[0])
            for line in (store.root / ref.run_dir / "verification_results.jsonl")
            .read_text("utf-8")
            .splitlines()
        ]
        # Same logical time on both attempts, inside the window, whatever the wall clock.
        assert stamps == [window.end - timedelta(hours=1)] * 2


class TestWindowRules:
    def test_a_day_that_has_not_ended_is_refused(
        self, tmp_path: Path, registries: Registries, clock: Clock, canonical: Path
    ) -> None:
        ctx = _ctx(registries, local_state(tmp_path), clock, canonical)  # type: ignore[arg-type]
        world = World(registries=registries)
        result = run_daily(ctx, world.providers, run_date=DAY1 + timedelta(days=1))
        assert result.outcome is Outcome.FAILED_CONFIG
        assert "has not ended" in result.message

    def test_days_run_in_window_order_only(
        self, tmp_path: Path, registries: Registries, clock: Clock, canonical: Path
    ) -> None:
        ctx = _ctx(registries, local_state(tmp_path), clock, canonical)  # type: ignore[arg-type]
        world = World(registries=registries)
        assert run_daily(ctx, world.providers).outcome is Outcome.COMPLETED
        earlier = run_daily(ctx, world.providers, run_date=DAY1 - timedelta(days=2))
        assert earlier.outcome is Outcome.FAILED_CONFIG
        assert "out of order" in earlier.message
        # A past day after the last completed one may still run (a delayed run).
        clock.at(dubai(DAY1 + timedelta(days=3)))
        late = run_daily(ctx, world.providers, run_date=DAY1 + timedelta(days=1))
        assert late.outcome is Outcome.COMPLETED
        assert late.record is not None
        assert late.record.window == daily_window(DAY1 + timedelta(days=1), timezone="Asia/Dubai")


class TestBlocked:
    def _blocked_world(self, registries: Registries) -> World:
        # Two issuers' forecasts for one release identity: consolidation keeps
        # them apart (different issuers), the preflight refuses both CREATEs.
        return world_with(
            registries,
            LOGISTICS=[gwc_park()],
            MACROECONOMICS_TRADE=[macro_forecast("imf", 3.4), macro_forecast("world-bank", 3.1)],
        )

    def test_a_collision_blocks_the_run_keeps_diagnostics_and_publishes_nothing(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = self._blocked_world(registries)
        capture_packets(monkeypatch, world)
        remote, store = git_remote(tmp_path)

        result = run_daily(_ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.BLOCKED_COLLISION
        assert result.exit_code == 3
        record = result.record
        assert record is not None and record.status is RunStatus.BLOCKED
        assert record.window == daily_window(DAY1, timezone="Asia/Dubai")
        assert record.digest_dir is None
        assert world.writer_calls == 0
        assert not (store.root / "digests").exists()
        # Logistics (before Macro) applied to the staged ledger only.
        assert StoryLedger(store.root / "state" / "story_ledger.jsonl").list_stories() == ()
        assert result.summary["collision"]["domain"] == str(MACRO)
        assert result.summary["domains_not_run"] == []
        macro = next(r for r in record.domain_runs if r.domain is MACRO)
        assert macro.preflight == "blocked"
        preflight = (store.root / macro.run_dir / "mutation_preflight.json").read_text("utf-8")
        assert '"status": "blocked"' in preflight
        review = (store.root / "shadow_runs" / record.run_id / "review.md").read_text("utf-8")
        assert "CREATE-collision preflight" in review
        other = clone(remote, tmp_path / "runner-2")
        assert load_records(other)[record.run_id].status is RunStatus.BLOCKED

    def test_later_runs_wait_until_the_blocked_run_is_resolved(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = self._blocked_world(registries)
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        ctx = _ctx(registries, store, clock, canonical)
        blocked = run_daily(ctx, world.providers)
        assert blocked.outcome is Outcome.BLOCKED_COLLISION

        # A scheduler rerun of the same day does no work.
        calls = world.extraction_calls
        again = run_daily(ctx, world.providers)
        assert again.outcome is Outcome.BLOCKED_COLLISION
        assert world.extraction_calls == calls

        # The next day, and the week, wait on it.
        clock.at(dubai(DAY1 + timedelta(days=1)))
        waiting = run_daily(ctx, world.providers)
        assert waiting.outcome is Outcome.WAITING_ON_BLOCKED
        assert waiting.exit_code == 4
        assert blocked.run_id in waiting.message
        clock.at(dubai(date(2026, 10, 4)))
        weekly = run_weekly(ctx, world.providers, week_ending=date(2026, 10, 4))
        assert weekly.outcome is Outcome.WAITING_ON_BLOCKED
        # A week that ended before the blocked day does not wait on it (only on
        # its own days, none of which ran).
        earlier = run_weekly(ctx, world.providers, week_ending=date(2026, 9, 27))
        assert earlier.outcome is Outcome.WAITING_ON_DAILY
        assert earlier.exit_code == 8

        # An operator abandons it: nothing was applied, so continuing is safe.
        closed = abandon(ctx, blocked.run_id, reason="Duplicate release forecasts reviewed.")
        assert closed.outcome is Outcome.ABANDONED
        assert abandon(ctx, blocked.run_id, reason="again").outcome is Outcome.FAILED_CONFIG
        clock.at(dubai(DAY1 + timedelta(days=1)))
        world.pages = {LOG: [gwc_park()]}
        resumed = run_daily(ctx, world.providers)
        assert resumed.outcome is Outcome.COMPLETED, resumed.message
        # An abandoned day is settled: rerunning it is a no-op.
        assert run_daily(ctx, world.providers, run_date=DAY1).outcome is Outcome.ABANDONED

    def test_a_reviewed_blocked_day_can_be_retried_once_its_cause_is_gone(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = self._blocked_world(registries)
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        ctx = _ctx(registries, store, clock, canonical)
        assert run_daily(ctx, world.providers).outcome is Outcome.BLOCKED_COLLISION

        world.pages[MACRO] = [macro_forecast("imf", 3.4)]
        retried = run_daily(ctx, world.providers, retry_blocked=True)

        assert retried.outcome is Outcome.COMPLETED
        assert retried.record is not None
        assert [a.outcome for a in retried.record.attempts] == [
            Outcome.BLOCKED_COLLISION,
            Outcome.COMPLETED,
        ]
        assert len(StoryLedger(store.root / "state" / "story_ledger.jsonl").list_stories()) == 2

    def test_what_can_be_abandoned(
        self, tmp_path: Path, registries: Registries, clock: Clock, canonical: Path
    ) -> None:
        store = local_state(tmp_path)
        ctx = _ctx(registries, store, clock, canonical)  # type: ignore[arg-type]
        world = World(registries=registries)
        # Not a daily run id, a weekly one, a future day: refused.
        assert abandon(ctx, "shadow-daily-x", reason="r").outcome is Outcome.FAILED_CONFIG
        weekly_id = "shadow-weekly-2026-09-27-2026-10-04-asia-dubai"
        assert abandon(ctx, weekly_id, reason="r").outcome is Outcome.FAILED_CONFIG
        future = daily_run_id(DAY1 + timedelta(days=1), timezone="Asia/Dubai")
        assert abandon(ctx, future, reason="r").outcome is Outcome.FAILED_CONFIG
        # A closed day that never ran: abandoned with no attempts.
        missed = daily_run_id(DAY1 - timedelta(days=1), timezone="Asia/Dubai")
        closed = abandon(ctx, missed, reason="runner outage")
        assert closed.outcome is Outcome.ABANDONED
        assert closed.record is not None and closed.record.attempts == ()
        # A completed day cannot be.
        run_daily(ctx, world.providers)
        assert abandon(ctx, daily_run_id(DAY1, timezone="Asia/Dubai"), reason="r").exit_code == 2
        # A failed day can.
        clock.at(dubai(DAY1 + timedelta(days=1)))
        world.model_failures["extraction"] = ProviderAuthError("401")
        world.pages = {SHIP: [msc_service()]}
        failed = run_daily(ctx, world.providers)
        assert failed.outcome is Outcome.FAILED_PROVIDER
        assert abandon(ctx, failed.run_id, reason="key rotated").outcome is Outcome.ABANDONED


class TestWeekly:
    def test_the_week_is_built_from_retained_daily_runs_without_searching(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()], LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        remote, store = git_remote(tmp_path)
        settle_week(
            _ctx(registries, store, clock, canonical),
            world,
            clock,
            pages={
                DAY1: {SHIP: [msc_service()], LOG: [gwc_park()]},
                DAY1 + timedelta(days=1): {LOG: [gwc_construction()]},
            },
        )
        searches = world.extraction_calls

        weekly_runner = GitStateStore(clone(remote, tmp_path / "runner-w"), branch="shadow-state")
        ledger = sha256_of(weekly_runner.root / "state" / "story_ledger.jsonl")
        result = run_weekly(_ctx(registries, weekly_runner, clock, canonical), world.providers)

        assert result.outcome is Outcome.COMPLETED, result.message
        assert result.run_id == "shadow-weekly-2026-09-27-2026-10-04-asia-dubai"
        assert result.record is not None and result.record.kind is RunKind.WEEKLY
        assert result.summary["daily_runs_read"] == [
            f"shadow-daily-2026-{d}-asia-dubai"
            for d in ("09-28", "09-29", "09-30", "10-01", "10-02", "10-03", "10-04")
        ]
        assert set(result.summary["days"].values()) == {"COMPLETED"}
        weekly = result.summary["weekly"]
        assert weekly["bundles_offered"] == 2  # one bundle per story, however many milestones
        assert weekly["items"] == 2
        assert world.extraction_calls == searches  # no search, no extraction
        assert sha256_of(weekly_runner.root / "state" / "story_ledger.jsonl") == ledger
        assert (weekly_runner.root / str(result.record.digest_dir) / "weekly_digest.md").exists()
        review = (weekly_runner.root / "shadow_runs" / result.run_id / "review.md").read_text()
        assert "## Selected" in review

        again = run_weekly(_ctx(registries, weekly_runner, clock, canonical), world.providers)
        assert again.outcome is Outcome.ALREADY_COMPLETED

    def test_an_empty_week_is_the_low_news_digest(
        self, tmp_path: Path, registries: Registries, clock: Clock, canonical: Path
    ) -> None:
        store = local_state(tmp_path)
        world = World(registries=registries)
        ctx = _ctx(registries, store, clock, canonical)  # type: ignore[arg-type]
        settle_week(ctx, world, clock, abandoned=week_days(weekly_window(WEEK_END,
                    timezone="Asia/Dubai", week_ends_on="sunday"))[:3])  # fmt: skip
        clock.at(dubai(date(2026, 10, 5)))

        result = run_weekly(ctx, world.providers)

        assert result.outcome is Outcome.COMPLETED
        assert result.run_id == "shadow-weekly-2026-09-27-2026-10-04-asia-dubai"
        assert result.summary["weekly"]["status"] == "LOW_NEWS"
        assert world.writer_calls == 0
        assert list(result.summary["days"].values()) == ["ABANDONED"] * 3 + ["COMPLETED"] * 4

    def test_a_week_waits_until_all_seven_days_are_settled(
        self, tmp_path: Path, registries: Registries, clock: Clock, canonical: Path
    ) -> None:
        ctx = _ctx(registries, local_state(tmp_path), clock, canonical)  # type: ignore[arg-type]
        world = World(registries=registries)
        run_daily(ctx, world.providers)  # 1 October only
        clock.at(dubai(WEEK_END, hour=7))

        waiting = run_weekly(ctx, world.providers)

        assert waiting.outcome is Outcome.WAITING_ON_DAILY
        assert "shadow-daily-2026-09-28-asia-dubai" in waiting.message
        assert "shadow-daily-2026-10-01-asia-dubai" not in waiting.message

    def test_a_week_that_has_not_closed_or_is_off_grid_is_refused(
        self, tmp_path: Path, registries: Registries, clock: Clock, canonical: Path
    ) -> None:
        ctx = _ctx(registries, local_state(tmp_path), clock, canonical)  # type: ignore[arg-type]
        world = World(registries=registries)
        assert (
            run_weekly(ctx, world.providers, week_ending=date(2026, 10, 11)).outcome
            is Outcome.FAILED_CONFIG
        )
        assert (
            run_weekly(ctx, world.providers, week_ending=date(2026, 10, 1)).outcome
            is Outcome.FAILED_CONFIG
        )

    def test_a_writer_failure_is_recorded_and_retryable(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        store = local_state(tmp_path)
        ctx = _ctx(registries, store, clock, canonical)  # type: ignore[arg-type]
        settle_week(ctx, world, clock, pages={DAY1: {LOG: [gwc_park()]}})
        world.model_failures["weekly_writer"] = ProviderQuotaExhaustedError("insufficient_quota")

        failed = run_weekly(ctx, world.providers)
        assert failed.outcome is Outcome.FAILED_PROVIDER
        assert failed.record is not None and failed.record.digest_dir is None

        world.model_failures["weekly_writer"] = ProviderResponseError("refused")
        assert run_weekly(ctx, world.providers).outcome is Outcome.FAILED_PROVIDER

        monkeypatch.setattr(
            orchestrator,
            "generate_weekly_digest",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bug")),
        )
        assert run_weekly(ctx, world.providers).outcome is Outcome.FAILED_PIPELINE

        monkeypatch.undo()
        capture_packets(monkeypatch, world)
        del world.model_failures["weekly_writer"]
        done = run_weekly(ctx, world.providers)
        assert done.outcome is Outcome.COMPLETED
        assert done.record is not None and len(done.record.attempts) == 4

    def test_a_weekly_run_never_changes_a_ledger(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = local_state(tmp_path)
        ctx = _ctx(registries, store, clock, canonical)  # type: ignore[arg-type]
        days = week_days(weekly_window(WEEK_END, timezone="Asia/Dubai", week_ends_on="sunday"))
        settle_week(ctx, World(registries=registries), clock, abandoned=days)

        def tamper(*args: object, **kwargs: object) -> object:
            canonical.write_text("tampered\n", encoding="utf-8")
            raise RuntimeError("after tampering")

        monkeypatch.setattr(orchestrator, "assemble_weekly_input", tamper)
        result = run_weekly(ctx, World(registries=registries).providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE


class TestStateSafety:
    def test_a_run_refuses_the_canonical_state_directory(
        self, tmp_path: Path, registries: Registries, clock: Clock
    ) -> None:
        repo = tmp_path / "repo"
        canonical = repo / "state" / "story_ledger.jsonl"
        canonical.parent.mkdir(parents=True)
        for root in (repo, repo / "state", repo / "state" / "inner", tmp_path):
            from daily_digest.shadow.gitstate import LocalStateStore, write_layout

            write_layout(root, branch="shadow-state")
            ctx = context(registries, LocalStateStore(root), clock, canonical)
            result = run_daily(ctx, World(registries=registries).providers)
            assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE, root
            assert result.exit_code == 7
            assert run_weekly(ctx, World(registries=registries).providers).exit_code == 7
            assert abandon(ctx, "x", reason="r").exit_code == 7

    def test_a_canonical_ledger_change_during_a_daily_run_fails_it(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = local_state(tmp_path)
        from daily_digest.shadow.pipeline import run_domain as real

        def tamper(*args: object, **kwargs: object) -> object:
            canonical.write_text("tampered\n", encoding="utf-8")
            return real(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(orchestrator, "run_domain", tamper)
        result = run_daily(
            _ctx(registries, store, clock, canonical),  # type: ignore[arg-type]
            World(registries=registries).providers,
        )

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert load_records(store.root) == {}

    def test_a_lost_race_fails_safely_and_keeps_the_winners_state(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Two runners start from the same commit (concurrency protection
        failed): the second push is refused and nothing is overwritten."""
        world = world_with(registries, LOGISTICS=[gwc_park()])
        capture_packets(monkeypatch, world)
        remote, first = git_remote(tmp_path)
        second = GitStateStore(clone(remote, tmp_path / "runner-2"), branch="shadow-state")
        real_verify = second.verify
        head = real_verify()
        winner = run_daily(_ctx(registries, first, clock, canonical), world.providers)
        assert winner.outcome is Outcome.COMPLETED
        monkeypatch.setattr(second, "verify", lambda: head)  # it checked before the winner pushed

        loser = run_daily(_ctx(registries, second, clock, canonical), world.providers)

        assert loser.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert "moved" in loser.message
        assert git("ls-remote", str(remote), "shadow-state").split()[0] == git(
            "rev-parse", "HEAD", cwd=first.root
        )

    def test_a_dirty_or_stale_checkout_is_refused_before_any_work(
        self, tmp_path: Path, registries: Registries, clock: Clock, canonical: Path
    ) -> None:
        _, store = git_remote(tmp_path)
        (store.root / "stray.txt").write_text("x", encoding="utf-8")
        world = World(registries=registries)

        result = run_daily(_ctx(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        assert world.extraction_calls == 0


class TestGuards:
    def test_a_provider_that_cannot_be_built_is_a_provider_failure(
        self, tmp_path: Path, registries: Registries, clock: Clock, canonical: Path
    ) -> None:
        from daily_digest.providers.errors import ProviderNotConfiguredError

        def unbuildable() -> orchestrator.Providers:
            raise ProviderNotConfiguredError("OPENAI_API_KEY is not set")

        ctx = _ctx(registries, local_state(tmp_path), clock, canonical)  # type: ignore[arg-type]
        result = run_daily(ctx, unbuildable)

        assert result.outcome is Outcome.FAILED_PROVIDER
        assert result.record is not None
        assert result.record.attempts[-1].error_classification == "not_configured"

    def test_an_unassemblable_packet_is_a_validation_failure(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from daily_digest.reporting.assembler import DigestInputError

        def refuse(*args: object, **kwargs: object) -> None:
            raise DigestInputError("a story reference does not resolve")

        monkeypatch.setattr(orchestrator, "assemble_daily_input", refuse)
        monkeypatch.setattr(orchestrator, "assemble_weekly_input", refuse)
        ctx = _ctx(registries, local_state(tmp_path), clock, canonical)  # type: ignore[arg-type]
        world = World(registries=registries)

        assert run_daily(ctx, world.providers).outcome is Outcome.FAILED_VALIDATION
        days = week_days(weekly_window(WEEK_END, timezone="Asia/Dubai", week_ends_on="sunday"))
        settle_week(ctx, world, clock, abandoned=days)
        assert run_weekly(ctx, world.providers).outcome is Outcome.FAILED_VALIDATION

    def test_an_abandonment_needs_a_reason(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = TestBlocked()._blocked_world(registries)
        capture_packets(monkeypatch, world)
        ctx = _ctx(registries, local_state(tmp_path), clock, canonical)  # type: ignore[arg-type]
        blocked = run_daily(ctx, world.providers)

        assert abandon(ctx, blocked.run_id, reason="  ").outcome is Outcome.FAILED_CONFIG

    def test_the_code_version_is_the_actions_commit_when_there_is_one(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("GITHUB_SHA", "abc123")
        assert orchestrator.code_version(tmp_path) == "abc123"
        monkeypatch.delenv("GITHUB_SHA")
        assert orchestrator.code_version(tmp_path) is None
        assert orchestrator.code_version(REPO)


class TestReviewPacket:
    def test_omissions_and_exclusions_are_listed_for_the_reviewer(
        self,
        tmp_path: Path,
        registries: Registries,
        clock: Clock,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from daily_digest.models.digest import DailyDigest, OmittedEntry
        from daily_digest.models.weekly import WeeklyDigest, WeeklyOmittedEntry
        from daily_digest.shadow.review import daily_review, weekly_review

        quiet = gwc_park()
        quiet.verdict = verdict(report_eligible=False, new_state="Tracked internally.")
        world = world_with(registries, SHIPPING_MARITIME=[msc_service()], LOGISTICS=[quiet])
        capture_packets(monkeypatch, world)
        store = local_state(tmp_path)
        ctx = _ctx(registries, store, clock, canonical)  # type: ignore[arg-type]
        daily = run_daily(ctx, world.providers)
        assert daily.record is not None and world.daily_packet is not None

        digest = DailyDigest.model_validate_json(
            (store.root / str(daily.record.digest_dir) / "daily_digest.json").read_text()
        )
        omitted = digest.model_copy(
            update={
                "omitted": (
                    OmittedEntry(entry_ref="E01", development_ids=(), reason="space"),
                    OmittedEntry(entry_ref="E99", development_ids=(), reason="gone"),
                )
            }
        )
        page = daily_review(
            daily.record, outcome="COMPLETED", packet=world.daily_packet, digest=omitted
        )
        assert "MSC launches a Jebel Ali-Mombasa service: space" in page
        assert "E99: gone" in page
        assert "NOT_REPORT_ELIGIBLE: 1" in page

        days = week_days(weekly_window(WEEK_END, timezone="Asia/Dubai", week_ends_on="sunday"))
        settle_week(ctx, world, clock, abandoned=tuple(d for d in days if d != DAY1))
        weekly = run_weekly(ctx, world.providers)
        assert weekly.record is not None and world.weekly_packet is not None
        week = WeeklyDigest.model_validate_json(
            (store.root / str(weekly.record.digest_dir) / "weekly_digest.json").read_text()
        )
        omitted_week = week.model_copy(
            update={
                "omitted": (
                    WeeklyOmittedEntry(entry_ref="E01", development_ids=(), reason="space"),
                    WeeklyOmittedEntry(entry_ref="E99", development_ids=(), reason="gone"),
                )
            }
        )
        page = weekly_review(
            weekly.record, outcome="COMPLETED", packet=world.weekly_packet, digest=omitted_week
        )
        assert ": space" in page and "E99: gone" in page
