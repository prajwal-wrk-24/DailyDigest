"""The write-time guard against duplicate CREATE plans (Milestone 5.4.1, ADR-0019).

Consolidation keeps candidates apart when it cannot be sure they are one
development - the right call for verification, and the reason the M5.4.1
live run left 14 copies of the Fujairah-ICAD launch as three verification
paths. If those paths were each judged NEW and worth tracking, three CREATEs
would open three stories for one launch. The preflight refuses such a batch
whole, before anything is written, and says why.
"""

import itertools
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from daily_digest.config import (
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_sources_config,
)
from daily_digest.config.schema import CorridorsConfig
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import IntelligenceDomain, SourceTier, VerificationDecision
from daily_digest.models.events import CandidateEvent, VerifiedEvent
from daily_digest.models.verification import LedgerMutationPlan, MutationAction
from daily_digest.verification.artifacts import write_verification_artifacts
from daily_digest.verification.consolidation import consolidate, consolidation_entity_key
from daily_digest.verification.mutations import apply_plans, plan_for
from daily_digest.verification.preflight import CreateCollisionError, find_create_collisions
from daily_digest.verification.shortlist import EntityKey
from tests.factories import make_candidate, make_source, make_story, make_verified
from tests.test_within_run_consolidation import _candidates

Keys = tuple[EntityKey, CorridorsConfig]


@pytest.fixture(scope="module")
def keys(repo_root: Path) -> Keys:
    config = repo_root / "config"
    return (
        consolidation_entity_key(
            competitors=load_competitors_config(config),
            carriers=load_carriers_config(config),
            sources=load_sources_config(config),
        ),
        load_corridors_config(config),
    )


def _creating(*candidates: CandidateEvent) -> tuple[VerifiedEvent, ...]:
    """Each candidate judged NEW and worth tracking, dated as extracted."""
    return tuple(
        make_verified(
            candidate=candidate,
            decision=VerificationDecision.NEW,
            should_track=True,
            confirmed_event_date=candidate.possible_event_date,
        )
        for candidate in candidates
    )


def _plans(events: tuple[VerifiedEvent, ...]) -> tuple[LedgerMutationPlan, ...]:
    plans = tuple(plan_for(event) for event in events)
    assert all(plan.action is MutationAction.CREATE for plan in plans)
    return plans


def _collisions(events: tuple[VerifiedEvent, ...], keys: Keys) -> set[frozenset[str]]:
    found = find_create_collisions(
        _plans(events), events, entity_key=keys[0], corridor_keys=keys[1]
    )
    return {frozenset(c.candidate_ids) for c in found}


def _tc(headline: str, summary: str, entities: tuple[str, ...], **overrides: Any) -> CandidateEvent:
    fields: dict[str, Any] = {
        "headline": headline,
        "summary": summary,
        "entities": entities,
        "countries": ("United Arab Emirates",),
        "corridors": (),
        "intelligence_domain": IntelligenceDomain.TRADE_CORRIDORS,
        "event_type": "CORRIDOR_SERVICE_LAUNCH",
        "possible_event_date": None,
    }
    return make_candidate(**(fields | overrides))


def fujairah_paths() -> tuple[CandidateEvent, CandidateEvent, CandidateEvent]:
    """The three Fujairah-ICAD representatives the M5.4.1 live run verified
    separately, as extracted (``runs/run_01a0d334…``). Consolidation keeps
    them apart: the second calls ICAD "Abu Dhabi's industrial heartland",
    the third never names Fujairah or ICAD."""
    official = _tc(
        "Etihad Rail and AD Ports Group launch Fujairah\u2013ICAD rail service",
        "Etihad Rail and AD Ports Group launched an integrated rail service connecting "
        "Fujairah terminals with ICAD in Abu Dhabi, alongside a customs-enabled inland gateway.",
        ("Etihad Rail", "AD Ports Group", "Fujairah terminals", "ICAD"),
        corridors=("UAE National Rail Network",),
        possible_event_date=date(2026, 9, 20),
        sources=(
            make_source(
                url="https://www.adportsgroup.com/en/news-and-media/2026/09/20/"
                "etihad-rail-and-ad-ports-group-launch-integrated-rail-service",
                tier=SourceTier.TIER_1,
            ),
        ),
    )
    heartland = _tc(
        "Etihad Rail and AD Ports Group launch integrated freight rail service linking "
        "Fujairah terminals with Abu Dhabi\u2019s industrial heartland",
        "The result reports the launch of a dedicated rail freight service integrated with a "
        "customs-enabled inland cargo gateway, connecting Fujairah terminals to Abu Dhabi\u2019s "
        "industrial heartland.",
        (
            "Etihad Rail",
            "AD Ports Group",
            "Fujairah terminals",
            "Abu Dhabi\u2019s industrial heartland",
        ),
        sources=(make_source(url="https://blog.abudhabicityguide.com/etihad-rail-ad-ports"),),
    )
    east_coast = _tc(
        "Etihad Rail and AD Ports Group launch integrated rail freight service linking the "
        "UAE\u2019s East Coast maritime gateway with Abu Dhabi",
        "The integrated inland logistics solution combines a dedicated rail freight service "
        "with a customs-enabled inland cargo gateway, connecting an East Coast maritime gateway "
        "on the Gulf of Oman to Abu Dhabi\u2019s industrial heartland.",
        ("Etihad Rail", "AD Ports Group"),
        sources=(make_source(url="https://sharjah24.ae/en/Articles/2026/09/20/a13"),),
    )
    return official, heartland, east_coast


# ---------------------------------------------------------------- the key regression


class TestTheFujairahConservativeMisses:
    def test_consolidation_still_keeps_them_apart(self, keys: Keys) -> None:
        """Upstream is unchanged: the three stay three verification paths."""
        result = consolidate(list(fujairah_paths()), entity_key=keys[0], corridor_keys=keys[1])

        assert [len(group.members) for group in result.groups] == [1, 1, 1]

    def test_every_pair_of_their_creates_collides(self, keys: Keys) -> None:
        paths = fujairah_paths()

        found = _collisions(_creating(*paths), keys)

        ids = [c.candidate_id for c in paths]
        assert found == {frozenset(pair) for pair in itertools.combinations(ids, 2)}

    def test_applying_them_writes_nothing(self, keys: Keys, tmp_ledger: StoryLedger) -> None:
        tmp_ledger.create_story(make_story())
        before = tmp_ledger.path.read_bytes()
        events = _creating(*fujairah_paths())

        with pytest.raises(CreateCollisionError) as raised:
            apply_plans(
                _plans(events), events, tmp_ledger, entity_key=keys[0], corridor_keys=keys[1]
            )

        assert tmp_ledger.path.read_bytes() == before
        assert len(raised.value.collisions) == 3

    def test_a_mixed_batch_is_refused_whole(self, keys: Keys, tmp_ledger: StoryLedger) -> None:
        """The colliding CREATEs sit beside a legitimate CREATE and an UPDATE;
        none of it is written - there is no partial batch to reconcile later."""
        story = tmp_ledger.create_story(make_story())
        before = tmp_ledger.path.read_bytes()
        unrelated = _independent_batches()["two different corridors"][0]
        update = make_verified(
            candidate=make_candidate(),
            decision=VerificationDecision.UPDATE,
            canonical_event_id=story.event_id,
        )
        events = (update, *_creating(unrelated, *fujairah_paths()))
        plans = tuple(plan_for(event) for event in events)

        with pytest.raises(CreateCollisionError):
            apply_plans(plans, events, tmp_ledger, entity_key=keys[0], corridor_keys=keys[1])

        assert tmp_ledger.path.read_bytes() == before
        assert StoryLedger(tmp_ledger.path).get(story.event_id) == story

    def test_the_refusal_says_what_and_why(self, keys: Keys) -> None:
        official, heartland, _east = fujairah_paths()
        events = _creating(official, heartland)

        (collision,) = find_create_collisions(
            _plans(events), events, entity_key=keys[0], corridor_keys=keys[1]
        )

        assert set(collision.candidate_ids) == {official.candidate_id, heartland.candidate_id}
        assert set(collision.group_ids) == {
            f"grp_{c.candidate_id.removeprefix('cnd_')}" for c in (official, heartland)
        }
        assert official.headline in collision.headlines
        assert collision.event_types == ("CORRIDOR_SERVICE_LAUNCH", "CORRIDOR_SERVICE_LAUNCH")
        assert date(2026, 9, 20) in collision.event_dates
        assert "same event type: CORRIDOR_SERVICE_LAUNCH" in collision.reasons
        assert "shared entity: ad ports group" in collision.reasons
        assert "shared entity: etihad rail" in collision.reasons
        message = str(CreateCollisionError((collision,)))
        assert official.candidate_id in message
        assert "shared entity: etihad rail" in message


# ---------------------------------------------------------------- known duplicates


class TestKnownDuplicates:
    def test_two_creates_for_one_event(self, keys: Keys) -> None:
        first = _tc("Etihad Rail launches Fujairah-ICAD freight service",
                    "Etihad Rail and AD Ports launched a Fujairah to ICAD freight service.",
                    ("Etihad Rail", "AD Ports"))  # fmt: skip
        second = _tc("Abu Dhabi Ports and Etihad Rail open Fujairah rail link",
                     "Abu Dhabi Ports and Etihad Rail opened a rail link from Fujairah to ICAD.",
                     ("Abu Dhabi Ports", "Etihad Rail"))  # fmt: skip

        assert len(_collisions(_creating(first, second), keys)) == 1

    def test_every_frozen_positive_is_detected(self, repo_root: Path, keys: Keys) -> None:
        """Every development the consolidation fixture labels as one, including
        the copy typed differently (evt-08's c5) that consolidation keeps apart."""
        lines = (repo_root / "evals/cases/within_run_consolidation_v1.jsonl").read_text()
        for case in (json.loads(line) for line in lines.splitlines()):
            if not case["id"].startswith("evt-"):
                continue
            candidates, labels = _candidates(case)
            found = {
                frozenset(labels[i] for i in pair)
                for pair in _collisions(_creating(*candidates), keys)
            }
            one_development = {
                frozenset(pair)
                for group in case["expected_groups"]
                for pair in itertools.combinations(group, 2)
            }
            assert one_development <= found, case["id"]

    def test_three_or_more_creates_are_all_reported(self, repo_root: Path, keys: Keys) -> None:
        lines = (repo_root / "evals/cases/within_run_consolidation_v1.jsonl").read_text()
        case = next(
            json.loads(line) for line in lines.splitlines() if "evt-08-m54-fujairah" in line
        )
        candidates, _labels = _candidates(case)

        found = _collisions(_creating(*candidates), keys)

        assert len(candidates) == 5
        assert len(found) == 10  # every pair of the five

    def test_the_answer_does_not_depend_on_order(self, keys: Keys) -> None:
        events = _creating(*fujairah_paths())
        answers = set()
        for order in itertools.permutations(range(3)):
            permuted = tuple(events[i] for i in order)
            plans = tuple(reversed(_plans(permuted)))
            answers.add(
                find_create_collisions(plans, permuted, entity_key=keys[0], corridor_keys=keys[1])
            )

        assert len(answers) == 1


# ---------------------------------------------------------------- legitimate batches


def _independent_batches() -> dict[str, tuple[CandidateEvent, ...]]:
    ports = IntelligenceDomain.PORTS_TERMINALS
    corridors = IntelligenceDomain.TRADE_CORRIDORS
    carriers = IntelligenceDomain.OCEAN_CARRIERS
    same_day = date(2026, 9, 21)
    return {
        "ownership transaction + unrelated Saudi concession": (
            make_candidate(
                headline="AD Ports Group acquires 60% stake in Karachi Gateway Terminal",
                summary="AD Ports Group agreed to acquire 60% of Karachi Gateway Terminal.",
                entities=("AD Ports Group", "Karachi Gateway Terminal"), countries=("Pakistan",),
                intelligence_domain=ports, event_type="OWNERSHIP_TRANSACTION", corridors=(),
                possible_event_date=same_day,
            ),
            make_candidate(
                headline="Mawani awards Jeddah terminal concession to Red Sea Gateway Terminal",
                summary="Mawani awarded a 30-year Jeddah Islamic Port terminal concession to RSGT.",
                entities=("Red Sea Gateway Terminal", "Jeddah Islamic Port", "Mawani"),
                countries=("Saudi Arabia",), intelligence_domain=ports,
                event_type="CONCESSION_AWARDED", corridors=(), possible_event_date=same_day,
            ),
        ),
        "two different corridors": (
            make_candidate(
                headline="Middle Corridor Caspian ferry capacity rises with two new vessels",
                summary="ADY Container and KTZ Express added two ferries on the Aktau-Alat route.",
                entities=("ADY Container", "KTZ Express"), countries=("Kazakhstan", "Azerbaijan"),
                intelligence_domain=corridors, event_type="CORRIDOR_CAPACITY_CHANGE",
                corridors=("Middle Corridor",), possible_event_date=same_day,
            ),
            make_candidate(
                headline="Saudi Landbridge capacity plan raised to 5 million tonnes",
                summary="Saudi Arabia Railways raised planned Landbridge freight capacity.",
                entities=("Saudi Arabia Railways",), countries=("Saudi Arabia",),
                intelligence_domain=corridors, event_type="CORRIDOR_CAPACITY_CHANGE",
                corridors=("Saudi Landbridge",), possible_event_date=same_day,
            ),
        ),
        "same competitor, different assets, same country and day": (
            make_candidate(
                headline="AD Ports expands CMIT capacity at Khalifa Port",
                summary="AD Ports Group will add 1 million TEU at CMIT, Khalifa Port.",
                entities=("AD Ports Group", "Khalifa Port"), countries=("United Arab Emirates",),
                intelligence_domain=ports, event_type="CAPACITY_EXPANSION", corridors=(),
                possible_event_date=same_day,
            ),
            make_candidate(
                headline="AD Ports expands Fujairah Terminals general cargo capacity",
                summary="AD Ports Group will extend the general cargo quay at Fujairah Terminals.",
                entities=("AD Ports Group", "Fujairah Terminals"),
                countries=("United Arab Emirates",), intelligence_domain=ports,
                event_type="CAPACITY_EXPANSION", corridors=(), possible_event_date=same_day,
            ),
        ),
        "same event type, different geography and entities": (
            make_candidate(
                headline="Maersk launches new weekly service from Jebel Ali to India",
                summary="Maersk will connect Jebel Ali with Nhava Sheva weekly.",
                entities=("Maersk", "Jebel Ali"), countries=("United Arab Emirates", "India"),
                intelligence_domain=carriers, event_type="SERVICE_LAUNCH", corridors=(),
                possible_event_date=same_day,
            ),
            make_candidate(
                headline="MSC launches new weekly service from Dammam to North Europe",
                summary="MSC will connect King Abdulaziz Port Dammam with Rotterdam weekly.",
                entities=("MSC", "King Abdulaziz Port Dammam"),
                countries=("Saudi Arabia", "Netherlands"), intelligence_domain=carriers,
                event_type="SERVICE_LAUNCH", corridors=(), possible_event_date=same_day,
            ),
        ),
        "separate terminal projects announced the same day": (
            make_candidate(
                headline="DP World plans new container terminal at Jebel Ali",
                summary="DP World announced plans for a new container terminal at Jebel Ali.",
                entities=("DP World", "Jebel Ali"), countries=("United Arab Emirates",),
                intelligence_domain=ports, event_type="NEW_TERMINAL_PROJECT", corridors=(),
                possible_event_date=same_day,
            ),
            make_candidate(
                headline="AD Ports plans new automated terminal at Khalifa Port",
                summary="AD Ports Group announced plans for an automated terminal at Khalifa Port.",
                entities=("AD Ports Group", "Khalifa Port"), countries=("United Arab Emirates",),
                intelligence_domain=ports, event_type="NEW_TERMINAL_PROJECT", corridors=(),
                possible_event_date=same_day,
            ),
        ),
    }  # fmt: skip


class TestLegitimateMultipleCreates:
    @pytest.mark.parametrize("name", list(_independent_batches()))
    def test_independent_creates_pass(self, name: str, keys: Keys) -> None:
        assert _collisions(_creating(*_independent_batches()[name]), keys) == set()

    def test_one_run_may_open_many_stories(self, keys: Keys, tmp_ledger: StoryLedger) -> None:
        candidates = tuple(c for batch in _independent_batches().values() for c in batch)
        events = _creating(*candidates)

        applied = apply_plans(
            _plans(events), events, tmp_ledger, entity_key=keys[0], corridor_keys=keys[1]
        )

        assert sum(item.created for item in applied) == len(candidates) == 10
        assert len(tmp_ledger) == 10

    def test_the_frozen_traps_pass_except_the_node_less_one(
        self, repo_root: Path, keys: Keys
    ) -> None:
        """Nine of the ten consolidation traps are independent CREATEs here too.
        neg-08 names only the two operators as entities, with the nodes in the
        text alone: the guard cannot tell it from one launch reported twice, so
        it refuses and asks - the safe failure, and the intended one."""
        lines = (repo_root / "evals/cases/within_run_consolidation_v1.jsonl").read_text()
        blocked = []
        for case in (json.loads(line) for line in lines.splitlines()):
            if case["id"].startswith("neg-"):
                candidates, _labels = _candidates(case)
                if _collisions(_creating(*candidates), keys):
                    blocked.append(case["id"])

        assert blocked == ["neg-08-similar-headline-different-asset"]


class TestWhatTheGuardLeavesAlone:
    def test_fewer_than_two_creates_cannot_collide(self) -> None:
        (official, heartland, _east) = fujairah_paths()
        create = make_verified(candidate=official, should_track=True)
        untracked = make_verified(candidate=heartland, should_track=False)

        assert (
            find_create_collisions([plan_for(create), plan_for(untracked)], [create, untracked])
            == ()
        )

    def test_two_updates_to_one_story_are_still_applied(self, tmp_ledger: StoryLedger) -> None:
        story = tmp_ledger.create_story(make_story())
        official, heartland, _east = fujairah_paths()
        events = tuple(
            make_verified(
                candidate=candidate,
                decision=VerificationDecision.UPDATE,
                canonical_event_id=story.event_id,
            )
            for candidate in (official, heartland)
        )

        applied = apply_plans(tuple(plan_for(e) for e in events), events, tmp_ledger)

        assert [item.event_id for item in applied] == [story.event_id, story.event_id]

    def test_a_create_whose_verdict_is_missing_is_not_compared(self) -> None:
        official, heartland, _east = fujairah_paths()
        events = _creating(official, heartland)

        assert find_create_collisions(_plans(events), events[:1]) == ()

    def test_default_keys_still_catch_an_exact_duplicate(self) -> None:
        official, heartland, _east = fujairah_paths()
        events = _creating(official, heartland)

        assert len(find_create_collisions(_plans(events), events)) == 1


# ---------------------------------------------------------------- audit artefact


class TestPreflightArtefact:
    def test_a_refused_batch_is_recorded_with_its_reasons(self, keys: Keys, tmp_path: Path) -> None:
        from daily_digest.models.identifiers import new_research_run_id
        from daily_digest.models.operations import ProviderUsage
        from daily_digest.models.verification import VerificationRunResult

        events = _creating(*fujairah_paths())
        collisions = find_create_collisions(
            _plans(events), events, entity_key=keys[0], corridor_keys=keys[1]
        )
        run_id = new_research_run_id()
        result = VerificationRunResult(
            run_id=run_id,
            verified=events,
            plans=_plans(events),
            usage=ProviderUsage(run_id=run_id, provider="openai", stage="verification"),
        )

        directory = write_verification_artifacts(
            result, runs_dir=tmp_path, run_id="run", collisions=collisions
        )

        record = json.loads((directory / "mutation_preflight.json").read_text())
        assert record["status"] == "blocked"
        assert len(record["collisions"]) == 3
        assert all(c["reasons"] for c in record["collisions"])

    def test_a_clear_batch_says_so(self, tmp_path: Path) -> None:
        from daily_digest.models.identifiers import new_research_run_id
        from daily_digest.models.operations import ProviderUsage
        from daily_digest.models.verification import VerificationRunResult

        run_id = new_research_run_id()
        result = VerificationRunResult(
            run_id=run_id,
            usage=ProviderUsage(run_id=run_id, provider="openai", stage="verification"),
        )

        directory = write_verification_artifacts(result, runs_dir=tmp_path, collisions=())

        record = json.loads((directory / "mutation_preflight.json").read_text())
        assert record == {"collisions": [], "status": "clear"}
