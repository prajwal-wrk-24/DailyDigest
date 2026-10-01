"""Audited ALLOW_DISTINCT decisions for reviewed collision pairs (Milestone 9A).

The CREATE-collision preflight is unchanged for every caller and every pair
(ADR-0019). A person may record, for one exact pair a BLOCKED shadow run
reported, that the two are distinct developments. Only that pair, by the
fingerprint of both sides' source URLs, then stops refusing the batch.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from daily_digest.config import (
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_sources_config,
)
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import MonitoringDomain
from daily_digest.models.events import VerifiedEvent
from daily_digest.shadow.gitstate import GitStateStore, StatePersistenceError
from daily_digest.shadow.orchestrator import allow_distinct, run_daily
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.records import (
    CollisionDecision,
    Outcome,
    RunStatus,
    decision_path,
    load_decisions,
    load_records,
)
from daily_digest.shadow.runtime import sha256_of
from daily_digest.verification.consolidation import consolidation_entity_key
from daily_digest.verification.mutations import apply_plans
from daily_digest.verification.preflight import (
    CreateCollisionError,
    collision_fingerprint,
    find_create_collisions,
)
from tests.factories import make_source
from tests.factories_shadow import (
    Clock,
    World,
    capture_packets,
    clone,
    context,
    dubai,
    git,
    git_remote,
    local_state,
)
from tests.test_mutation_preflight import Keys, _creating, _plans, fujairah_paths
from tests.test_shadow_orchestrator import DAY1, gwc_park, macro_forecast, world_with

REPO = Path(__file__).resolve().parent.parent
MACRO = MonitoringDomain.MACROECONOMICS_TRADE


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture(scope="module")
def keys() -> Keys:
    config = REPO / "config"
    return (
        consolidation_entity_key(
            competitors=load_competitors_config(config),
            carriers=load_carriers_config(config),
            sources=load_sources_config(config),
        ),
        load_corridors_config(config),
    )


def _pair() -> tuple[VerifiedEvent, ...]:
    official, heartland, _ = fujairah_paths()
    return _creating(official, heartland)


class TestFingerprint:
    def test_it_is_stable_and_names_only_the_two_sides_sources(self, keys: Keys) -> None:
        events = _pair()
        (collision,) = find_create_collisions(
            _plans(events), events, entity_key=keys[0], corridor_keys=keys[1]
        )
        fingerprint = collision_fingerprint(collision, events)
        assert fingerprint.startswith("cfp_") and len(fingerprint) == 36
        # Fresh candidate ids, reversed order, a tracking parameter: same pair.
        again = tuple(
            VerifiedEvent.model_validate(
                {
                    **e.model_dump(),
                    "candidate": e.candidate.model_copy(
                        update={
                            "candidate_id": e.candidate.candidate_id.replace("cnd_0", "cnd_f"),
                            "sources": tuple(
                                s.model_copy(update={"url": f"{s.url}?utm_source=x"})
                                for s in e.candidate.sources
                            ),
                        }
                    ),
                }
            )
            for e in reversed(events)
        )
        (collision2,) = find_create_collisions(
            _plans(again), again, entity_key=keys[0], corridor_keys=keys[1]
        )
        assert collision2.candidate_ids != collision.candidate_ids
        assert collision_fingerprint(collision2, again) == fingerprint

    def test_a_different_source_is_a_different_pair(self, keys: Keys) -> None:
        events = _pair()
        (collision,) = find_create_collisions(
            _plans(events), events, entity_key=keys[0], corridor_keys=keys[1]
        )
        moved = events[1].candidate.model_copy(
            update={"sources": (make_source(url="https://www.example-wire.com/another-copy"),)}
        )
        near = (events[0], VerifiedEvent.model_validate({**events[1].model_dump(),
                                                          "candidate": moved}))  # fmt: skip
        assert collision_fingerprint(collision, near) != collision_fingerprint(collision, events)


class TestApplyPlans:
    def test_without_a_decision_the_pair_is_refused_as_before(
        self, keys: Keys, tmp_ledger: StoryLedger
    ) -> None:
        events = _pair()
        with pytest.raises(CreateCollisionError):
            apply_plans(_plans(events), events, tmp_ledger, entity_key=keys[0],
                        corridor_keys=keys[1])  # fmt: skip
        assert len(tmp_ledger) == 0

    def test_the_exact_reviewed_pair_is_applied(self, keys: Keys, tmp_ledger: StoryLedger) -> None:
        events = _pair()
        (collision,) = find_create_collisions(
            _plans(events), events, entity_key=keys[0], corridor_keys=keys[1]
        )
        applied = apply_plans(
            _plans(events),
            events,
            tmp_ledger,
            entity_key=keys[0],
            corridor_keys=keys[1],
            allowed_collisions=frozenset({collision_fingerprint(collision, events)}),
        )
        assert sum(1 for a in applied if a.created) == 2

    def test_an_unrelated_decision_waives_nothing(
        self, keys: Keys, tmp_ledger: StoryLedger
    ) -> None:
        official, heartland, east_coast = fujairah_paths()
        events = _creating(official, heartland, east_coast)
        found = find_create_collisions(
            _plans(events), events, entity_key=keys[0], corridor_keys=keys[1]
        )
        assert len(found) == 3
        one = frozenset({collision_fingerprint(found[0], events)})
        with pytest.raises(CreateCollisionError) as refused:
            apply_plans(_plans(events), events, tmp_ledger, entity_key=keys[0],
                        corridor_keys=keys[1], allowed_collisions=one)  # fmt: skip
        # The other two pairs still refuse the batch; nothing was written.
        assert len(refused.value.collisions) == 2
        assert len(tmp_ledger) == 0


def _canonical(tmp_path: Path) -> Path:
    path = tmp_path / "canonical" / "state" / "story_ledger.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    return path


def _blocked(registries: Registries) -> World:
    return world_with(
        registries,
        LOGISTICS=[gwc_park()],
        MACROECONOMICS_TRADE=[macro_forecast("imf", 3.4), macro_forecast("world-bank", 3.1)],
    )


class TestShadowProcedure:
    def test_blocked_inspect_allow_distinct_retry(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clock = Clock(dubai(DAY1))
        canonical = _canonical(tmp_path)
        world = _blocked(registries)
        capture_packets(monkeypatch, world)
        remote, store = git_remote(tmp_path)
        ctx = context(registries, store, clock, canonical)

        blocked = run_daily(ctx, world.providers)
        assert blocked.outcome is Outcome.BLOCKED_COLLISION
        (pair,) = blocked.summary["collision"]["pairs"]
        fingerprint = pair["fingerprint"]
        assert len(pair["sources"]) == 2 and all(pair["sources"])
        review = (store.root / "shadow_runs" / blocked.run_id / "review.md").read_text("utf-8")
        assert f"pair `{fingerprint}`" in review

        # The decision is explicit, audited and persisted on the shadow branch.
        decided = allow_distinct(
            ctx,
            blocked.run_id,
            fingerprint=fingerprint,
            reviewer="operator@example.com",
            reason="Two issuers' forecasts reviewed; test only.",
        )
        assert decided.outcome is Outcome.DECISION_RECORDED
        assert decided.exit_code == 0
        assert "ALLOW_DISTINCT" in git("log", "-1", "--format=%s", cwd=store.root)
        decision = load_decisions(store.root)[fingerprint]
        assert decision.reviewer == "operator@example.com"
        assert decision.run_id == blocked.run_id
        # The decision alone changes nothing else: the day is still BLOCKED.
        assert load_records(store.root)[blocked.run_id].status is RunStatus.BLOCKED

        # A fresh execution on another runner sees the decision and completes.
        runner2 = GitStateStore(clone(remote, tmp_path / "runner-2"), branch="shadow-state")
        retried = run_daily(context(registries, runner2, clock, canonical), world.providers,
                            retry_blocked=True)  # fmt: skip
        assert retried.outcome is Outcome.COMPLETED, retried.message
        assert retried.record is not None
        assert retried.record.attempts[-1].waivers_used == (fingerprint,)
        assert retried.summary["collision"] == {"status": "clear", "waived": [fingerprint]}
        macro = next(r for r in retried.record.domain_runs if r.domain is MACRO)
        waivers = (runner2.root / macro.run_dir / "collision_waivers.json").read_text("utf-8")
        assert fingerprint in waivers
        assert '"status": "clear"' in (
            runner2.root / macro.run_dir / "mutation_preflight.json"
        ).read_text("utf-8")
        review = (runner2.root / "shadow_runs" / retried.run_id / "review.md").read_text("utf-8")
        assert "Reviewed collision decisions used" in review
        assert len(StoryLedger(runner2.root / "state" / "story_ledger.jsonl")) == 3
        assert sha256_of(canonical) == retried.record.canonical_ledger

    def test_a_near_but_different_pair_still_blocks(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clock = Clock(dubai(DAY1))
        canonical = _canonical(tmp_path)
        world = _blocked(registries)
        capture_packets(monkeypatch, world)
        store = local_state(tmp_path)
        ctx = context(registries, store, clock, canonical)
        blocked = run_daily(ctx, world.providers)
        fingerprint = blocked.summary["collision"]["pairs"][0]["fingerprint"]
        allow_distinct(ctx, blocked.run_id, fingerprint=fingerprint, reviewer="r", reason="r")

        # The same two developments, but one side now reported by another page.
        world.pages[MACRO] = [
            macro_forecast("imf", 3.4),
            replace(
                macro_forecast("world-bank", 3.1),
                url="https://www.example-wire.com/world-bank-qatar-gdp-2026-update",
            ),
        ]
        retried = run_daily(ctx, world.providers, retry_blocked=True)

        assert retried.outcome is Outcome.BLOCKED_COLLISION
        (pair,) = retried.summary["collision"]["pairs"]
        assert pair["fingerprint"] != fingerprint
        assert retried.summary["collision"]["waived"] == []

    def test_a_decision_is_refused_unless_it_names_a_reported_pair_with_a_reviewer(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clock = Clock(dubai(DAY1))
        canonical = _canonical(tmp_path)
        world = _blocked(registries)
        capture_packets(monkeypatch, world)
        store = local_state(tmp_path)
        ctx = context(registries, store, clock, canonical)

        def decide(run_id: str, fingerprint: str, reviewer: str = "r") -> Outcome:
            return allow_distinct(
                ctx, run_id, fingerprint=fingerprint, reviewer=reviewer, reason="r"
            ).outcome

        assert decide("shadow-daily-2026-10-01-asia-dubai", "cfp_x") is Outcome.FAILED_CONFIG
        blocked = run_daily(ctx, world.providers)
        fingerprint = blocked.summary["collision"]["pairs"][0]["fingerprint"]
        assert decide(blocked.run_id, "cfp_" + "0" * 32) is Outcome.FAILED_CONFIG
        assert decide(blocked.run_id, fingerprint, reviewer=" ") is Outcome.FAILED_CONFIG
        assert decide(blocked.run_id, fingerprint) is Outcome.DECISION_RECORDED
        assert decide(blocked.run_id, fingerprint) is Outcome.FAILED_CONFIG  # decided once
        assert decision_path(store.root, fingerprint).exists()

    def test_decision_records_validate_their_fingerprint(self) -> None:
        with pytest.raises(ValueError):
            CollisionDecision.model_validate(
                {
                    "fingerprint": "strait of hormuz",
                    "run_id": "r",
                    "reviewer": "r",
                    "reason": "r",
                    "decided_at": "2026-10-01T00:00:00Z",
                    "headlines": ["a", "b"],
                    "sources": [["u"], ["v"]],
                    "collision_reasons": ["x"],
                }
            )

    def test_a_decision_that_cannot_be_pushed_is_a_persistence_failure(
        self,
        tmp_path: Path,
        registries: Registries,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clock = Clock(dubai(DAY1))
        canonical = _canonical(tmp_path)
        world = _blocked(registries)
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        ctx = context(registries, store, clock, canonical)
        blocked = run_daily(ctx, world.providers)
        fingerprint = blocked.summary["collision"]["pairs"][0]["fingerprint"]

        def refuse(message: str, *, base: str | None) -> str:
            raise StatePersistenceError("the branch moved")

        monkeypatch.setattr(store, "persist", refuse)

        result = allow_distinct(ctx, blocked.run_id, fingerprint=fingerprint, reviewer="r",
                                reason="r")  # fmt: skip

        assert result.outcome is Outcome.FAILED_STATE_PERSISTENCE
        monkeypatch.setattr(store, "_remote_head", lambda: "moved")
        refused = allow_distinct(ctx, "x", fingerprint=fingerprint, reviewer="r", reason="r")
        assert refused.outcome is Outcome.FAILED_STATE_PERSISTENCE  # stale checkout refused
