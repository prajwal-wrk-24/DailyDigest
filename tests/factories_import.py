"""Git/file shadow states to import, built by running the real orchestrator (ADR-0031 s.16).

Every scenario here is produced the way production produces its state: scripted providers,
``run_daily`` / ``run_weekly`` / ``abandon`` over a ``LocalStateStore``. Nothing is hand-written
into the state directory, except the one reviewed decision a scenario says it is.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pytest

from daily_digest.models.enums import MonitoringDomain
from daily_digest.providers.errors import ProviderAuthError
from daily_digest.shadow.gitstate import LocalStateStore, write_layout
from daily_digest.shadow.orchestrator import (
    RunResult,
    ShadowContext,
    abandon,
    run_daily,
    run_weekly,
)
from daily_digest.shadow.pipeline import Registries
from daily_digest.shadow.records import (
    CollisionDecision,
    Outcome,
    daily_run_id,
    write_decision,
)
from tests.factories_shadow import (
    Clock,
    Page,
    World,
    capture_packets,
    context,
    dubai,
    extraction,
    git,
    verdict,
)
from tests.test_duplicate_adjudication import PAIR, _limad_pages
from tests.test_postgres_runtime_store import short_week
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

CI = MonitoringDomain.COMPETITORS_INFRASTRUCTURE
MACRO = MonitoringDomain.MACROECONOMICS_TRADE
LOGISTICS = MonitoringDomain.LOGISTICS


@dataclass
class Source:
    """A Git/file shadow state, and what built it."""

    root: Path
    store: LocalStateStore
    ctx: ShadowContext
    world: World
    clock: Clock

    def day(self, day: date, pages: dict[MonitoringDomain, list] | None = None) -> RunResult:  # type: ignore[type-arg]
        """Run the daily whose run date is ``day`` (at 05:00 that day)."""
        self.clock.at(dubai(day))
        if pages is not None:
            self.world.pages = pages
        return run_daily(self.ctx, self.world.providers, retry_blocked=True)

    def abandon(self, day: date) -> RunResult:
        self.clock.at(dubai(day, hour=12))
        return abandon(self.ctx, daily_run_id(day, timezone="Asia/Dubai"), reason="not run")

    def weekly(self) -> RunResult:
        self.clock.at(dubai(WEEK_END, hour=7))
        return run_weekly(self.ctx, self.world.providers, week_ending=WEEK_END)


def new_source(
    tmp_path: Path,
    registries: Registries,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str = "shadow",
    world: World | None = None,
) -> Source:
    root = tmp_path / name
    write_layout(root, branch="shadow-state")
    canonical = tmp_path / f"canonical-{name}" / "state" / "story_ledger.jsonl"
    canonical.parent.mkdir(parents=True)
    canonical.write_text("", encoding="utf-8")
    clock = Clock(dubai(DAY1))
    store = LocalStateStore(root)
    world = world or World(registries=registries)
    capture_packets(monkeypatch, world)
    return Source(root, store, context(registries, store, clock, canonical), world, clock)


def rejected() -> Page:
    """A report the verifier rejects: a verdict whose plan is NONE and which applies nothing."""
    return Page(
        url="https://www.example-shipping-news.com/unconfirmed-rumour",
        title="Unconfirmed rumour about a port",
        extraction=extraction(
            "Unconfirmed rumour about a port call",
            "SERVICE_LAUNCH",
            entities=("MSC",),
            countries=("Kenya",),
        ),
        verdict=verdict(decision="REJECT", report_eligible=False, should_track=False),
    )


def days_with_updates(
    tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch, **kwargs: object
) -> Source:
    """Three consecutive dailies: three stories, then one UPDATE of one of them, then a day whose
    only verdict is a REJECT (plan NONE, so the ledger does not change)."""
    source = new_source(tmp_path, registries, monkeypatch, **kwargs)  # type: ignore[arg-type]
    first = {
        MonitoringDomain.SHIPPING_MARITIME: [msc_service()],
        LOGISTICS: [gwc_park()],
        MACRO: [macro_forecast("imf", 3.4)],
    }
    assert source.day(DAY1, first).outcome is Outcome.COMPLETED
    assert source.day(DAY1 + timedelta(days=1), {LOGISTICS: [gwc_construction()]}).outcome is (
        Outcome.COMPLETED
    )
    assert source.day(DAY1 + timedelta(days=2), {LOGISTICS: [rejected()]}).outcome is (
        Outcome.COMPLETED
    )
    return source


def week_with_a_weekly(
    tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch, **kwargs: object
) -> Source:
    """A full week of dailies, then its Weekly Digest."""
    world, pages = short_week(registries, Clock(dubai(DAY1)))
    source = new_source(tmp_path, registries, monkeypatch, world=world, **kwargs)  # type: ignore[arg-type]
    settle_week(source.ctx, world, source.clock, pages=pages)
    result = source.weekly()
    assert result.outcome is Outcome.COMPLETED, result.message
    return source


def eventful(
    tmp_path: Path, registries: Registries, monkeypatch: pytest.MonkeyPatch, **kwargs: object
) -> Source:
    """A history with everything an importer must carry:

    * day 1 BLOCKED by a hard release collision, with an old reviewed decision on its pair, then
      retried once the second forecast is gone: two attempts, the first with domain runs;
    * day 2 FAILED part-way (an auth error after earlier domains ran), then retried: two attempts;
    * day 3 abandoned without ever running;
    * day 4 with two reports of one stake rise that the adjudicator merged (a cache entry).
    """
    source = new_source(tmp_path, registries, monkeypatch, **kwargs)  # type: ignore[arg-type]
    both = [macro_forecast("imf", 3.4), macro_forecast("world-bank", 3.1)]
    blocked = source.day(DAY1, {MACRO: both, LOGISTICS: [gwc_park()]})
    assert blocked.outcome is Outcome.BLOCKED_COLLISION and blocked.record is not None
    (pair,) = blocked.record.collision_pairs().values()
    write_decision(
        source.root,
        CollisionDecision(
            fingerprint=pair.fingerprint,
            run_id=blocked.run_id,
            reviewer="operator",
            reason="decided before the release rule",
            decided_at=dubai(DAY1, hour=9),
            headlines=pair.headlines,
            sources=pair.sources,
            collision_reasons=pair.reasons,
        ),
    )
    assert source.day(DAY1, {MACRO: both[:1], LOGISTICS: [gwc_park()]}).outcome is (
        Outcome.COMPLETED
    )

    day2 = DAY1 + timedelta(days=1)
    source.world.model_failures["extraction"] = ProviderAuthError("401")
    failed = source.day(day2, {LOGISTICS: [gwc_construction()]})
    assert failed.outcome is Outcome.FAILED_PROVIDER
    source.world.model_failures.clear()
    assert source.day(day2).outcome is Outcome.COMPLETED

    assert source.abandon(DAY1 + timedelta(days=2)).outcome is Outcome.ABANDONED

    source.world.adjudications[PAIR] = {"verdict": "SAME_DEVELOPMENT", "reason": "one stake rise"}
    merged = source.day(DAY1 + timedelta(days=3), {CI: _limad_pages()})
    assert merged.outcome is Outcome.COMPLETED, merged.message
    return source


def three_story_world(registries: Registries) -> World:
    return world_with(
        registries,
        SHIPPING_MARITIME=[msc_service()],
        LOGISTICS=[gwc_park()],
        MACROECONOMICS_TRADE=[macro_forecast("imf", 3.4)],
    )


def init_repo(path: Path) -> None:
    git("init", "--quiet", "-b", "shadow-state", str(path))
    git("config", "user.email", "t@t", cwd=path)
    git("config", "user.name", "t", cwd=path)
    # Newer Git runs maintenance in the background after a commit, writing into .git while
    # a test compares the checkout byte for byte.
    git("config", "maintenance.auto", "false", cwd=path)
    git("config", "gc.auto", "0", cwd=path)


def commit_state(root: Path) -> str:
    """Make ``root`` a clean checkout of one commit, as a prepared snapshot is; its commit."""
    init_repo(root)
    git("add", "-A", cwd=root)
    git("commit", "--quiet", "-m", "state", cwd=root)
    return git("rev-parse", "HEAD", cwd=root)
