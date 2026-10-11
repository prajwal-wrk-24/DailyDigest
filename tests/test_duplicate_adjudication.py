"""Model-assisted duplicate adjudication and the preflight backstop (M9A, ADR-0030).

Deterministic consolidation runs first and is unchanged. Only a pair of
groups it could not settle, and that the preflight's broader rule calls a
possible duplicate, reaches the cheap model; SAME_DEVELOPMENT merges (complete
linkage), DIFFERENT and UNCERTAIN keep them apart, and the run continues. The
CREATE-collision preflight then only reports possible duplicates, and blocks
only a hard collision (two stories for one indicator release).

Network-free: a scripted provider stands in for the model.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from daily_digest.config import (
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_zones_config,
    load_entity_aliases_config,
    load_models_config,
    load_sources_config,
)
from daily_digest.config.schema import StageModelConfig
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import IntelligenceDomain, MonitoringDomain, VerificationDecision
from daily_digest.models.events import CandidateEvent
from daily_digest.models.verification import AdjudicationVerdict, DuplicateAdjudication
from daily_digest.providers.errors import (
    ProviderError,
    ProviderQuotaExhaustedError,
    ProviderResponseError,
)
from daily_digest.providers.model import ModelProvider, ModelRequest, ModelResponse
from daily_digest.shadow.orchestrator import run_daily
from daily_digest.shadow.pipeline import Registries, load_registries
from daily_digest.shadow.records import Outcome, RunStatus, load_records
from daily_digest.shadow.runtime import sha256_of
from daily_digest.verification.adjudication import (
    ADJUDICATION_FILENAME,
    CACHE_DIRNAME,
    DirectoryAdjudicationCache,
    DuplicateAdjudicationOutcome,
    DuplicateAdjudicator,
    MemoryAdjudicationCache,
    _merge,
    build_input,
    find_ambiguous_pairs,
    pair_fingerprint,
)
from daily_digest.verification.adjudication_eval import (
    DEFAULT_FIXTURE,
    AdjudicationCase,
    candidates_for,
    load_cases,
    passed,
    run_case,
    snippets_for,
)
from daily_digest.verification.consolidation import consolidate, consolidation_entity_key
from daily_digest.verification.mutations import apply_plans, plan_for
from daily_digest.verification.preflight import (
    CollisionPolicy,
    CreateCollisionError,
    find_create_collisions,
    is_hard_collision,
)
from daily_digest.verification.shortlist import EntityKey
from tests.factories import make_candidate, make_source, make_verified
from tests.factories_shadow import (
    Clock,
    Page,
    capture_packets,
    clone,
    context,
    dubai,
    extraction,
    git,
    git_remote,
    verdict,
)
from tests.test_shadow_orchestrator import DAY1, gwc_park, macro_forecast, world_with

REPO = Path(__file__).resolve().parent.parent
CI = MonitoringDomain.COMPETITORS_INFRASTRUCTURE
SAME = AdjudicationVerdict.SAME_DEVELOPMENT
DIFFERENT = AdjudicationVerdict.DIFFERENT_DEVELOPMENT
UNCERTAIN = AdjudicationVerdict.UNCERTAIN


@pytest.fixture(scope="module")
def key() -> EntityKey:
    config = REPO / "config"
    return consolidation_entity_key(
        competitors=load_competitors_config(config),
        carriers=load_carriers_config(config),
        sources=load_sources_config(config),
        zones=load_economic_zones_config(config),
        aliases=load_entity_aliases_config(config),
    )


@pytest.fixture(scope="module")
def stage() -> StageModelConfig:
    return load_models_config(REPO / "config").stages["duplicate_adjudication"]


@pytest.fixture(scope="module")
def cases() -> dict[str, AdjudicationCase]:
    return {case.id: case for case in load_cases(REPO / DEFAULT_FIXTURE)}


@dataclass
class Scripted(ModelProvider):
    """Answers each call from ``answer(input)``; counts calls."""

    answer: Callable[[str], dict[str, Any] | ProviderError]
    name: str = "scripted"
    calls: list[str] = field(default_factory=list)

    def generate[T: BaseModel](
        self,
        request: ModelRequest,
        *,
        response_model: type[T],
        call_id: str,
        json_schema: dict[str, Any] | None = None,
    ) -> ModelResponse[T]:
        assert response_model is DuplicateAdjudicationOutcome
        self.calls.append(request.input)
        result = self.answer(request.input)
        if isinstance(result, ProviderError):
            raise result
        return ModelResponse[T](
            provider=self.name,
            model="gpt-6-luna",
            parsed=response_model.model_validate(result),
            input_tokens=900,
            output_tokens=40,
            elapsed_seconds=0.1,
        )


def _groups_of(decision: DuplicateAdjudication, groups: Any) -> list[Any]:
    return [g for g in groups if g.group_id in decision.group_ids]


def always(verdict: AdjudicationVerdict, reason: str = "decided") -> Scripted:
    return Scripted(lambda _input: {"verdict": str(verdict), "reason": reason})


def adjudicator(provider: ModelProvider, stage: StageModelConfig, **kwargs: Any) -> Any:
    return DuplicateAdjudicator(provider, prompts_dir=REPO / "prompts", model=stage, **kwargs)


def _adjudicate(
    candidates: tuple[CandidateEvent, ...],
    provider: ModelProvider,
    stage: StageModelConfig,
    key: EntityKey,
    **kwargs: Any,
) -> Any:
    consolidation = consolidate(candidates, entity_key=key)
    return adjudicator(provider, stage, **kwargs).adjudicate(
        consolidation, candidates, entity_key=key
    )


def _ci(headline: str, summary: str, entities: tuple[str, ...], url: str, **extra: Any) -> Any:
    fields: dict[str, Any] = {
        "headline": headline,
        "summary": summary,
        "entities": entities,
        "countries": ("United Arab Emirates",),
        "corridors": (),
        "intelligence_domain": IntelligenceDomain.PORTS_TERMINALS,
        "event_type": "OWNERSHIP_TRANSACTION",
        "possible_event_date": None,
        "sources": (make_source(url=url),),
    }
    return make_candidate(**(fields | extra))


# ---------------------------------------------------------------------------
# When the model is (and is not) called
# ---------------------------------------------------------------------------


class TestWhenTheModelIsCalled:
    def test_a_deterministic_merge_needs_no_model_call(
        self, key: EntityKey, stage: StageModelConfig
    ) -> None:
        story = ("AD Ports Group acquires a stake in Noatum Ports", "AD Ports Group bought 60% "
                 "of Noatum Ports in a deal for Noatum Ports' terminals.")  # fmt: skip
        a = _ci(*story, ("AD Ports Group", "Noatum Ports"), "https://a.example/one")
        b = _ci(*story, ("AD Ports", "Noatum Ports"), "https://b.example/two")
        provider = always(SAME)
        result = _adjudicate((a, b), provider, stage, key)
        assert len(result.consolidation.groups) == 1
        assert provider.calls == [] and result.adjudications == ()
        assert result.model_calls == 0

    def test_a_deterministic_difference_needs_no_model_call(
        self, key: EntityKey, stage: StageModelConfig
    ) -> None:
        text = ("AD Ports Group buys a stake", "AD Ports Group bought a stake.")
        a = _ci(*text, ("AD Ports Group",), "https://a.example/one", countries=("Egypt",))
        b = _ci(*text, ("AD Ports Group",), "https://b.example/two", countries=("Angola",))
        provider = always(SAME)
        result = _adjudicate((a, b), provider, stage, key)
        assert len(result.consolidation.groups) == 2
        assert provider.calls == []

    def test_releases_are_never_adjudicated(self, key: EntityKey) -> None:
        release = make_candidate(event_type="INDICATOR_FORECAST")
        other = make_candidate(event_type="INDICATOR_FORECAST")
        from daily_digest.models.enums import ReleaseKind
        from daily_digest.models.release import IndicatorRelease

        facts = IndicatorRelease(
            indicator_id="qatar-gdp",
            issuer_id="imf",
            reference_period="2026",
            kind=ReleaseKind.FORECAST,
        )
        groups = consolidate(
            (release.model_copy(update={"release": facts}), other), entity_key=key
        ).groups
        assert find_ambiguous_pairs(groups, entity_key=key) == ()

    def test_an_ambiguous_pair_costs_exactly_one_call(
        self,
        key: EntityKey,
        stage: StageModelConfig,
        cases: dict[str, AdjudicationCase],
    ) -> None:
        provider = always(SAME, "one stake increase by one holder, reported twice")
        result = run_case(
            cases["limad-ad-ports-stake"], adjudicator(provider, stage), entity_key=key
        )
        assert len(provider.calls) == 1
        assert result.metrics() | {} == {
            "ambiguous_pairs": 1, "adjudicator_calls": 1, "cache_hits": 0, "same": 1,
            "different": 0, "uncertain": 0, "errors": 0, "merged_clusters": 1,
            "input_tokens": 900, "output_tokens": 40,
        }  # fmt: skip

    def test_the_model_compares_both_groups_full_material(
        self, cases: dict[str, AdjudicationCase]
    ) -> None:
        case = cases["til-dunkirk-second-terminal"]
        candidates = candidates_for(case)
        text = build_input(candidates[:1], candidates[1:], snippets=snippets_for(case))
        for candidate in candidates:
            assert candidate.headline in text and candidate.summary in text
            assert str(candidate.sources[0].url) in text
        assert "GROUP A (1 report(s), 1 shown)" in text
        assert "GROUP B (2 report(s), 2 shown)" in text
        assert "Search snippet: Le conseil de surveillance" in text
        assert "Entities: Conseil de surveillance du port" in text
        assert "Corridors:" not in text
        routed = candidates[0].model_copy(update={"corridors": ("Europe-Gulf",)})
        assert "Corridors: Europe-Gulf" in build_input([routed], candidates[1:])


# ---------------------------------------------------------------------------
# The three verdicts, and failures
# ---------------------------------------------------------------------------


class TestVerdicts:
    def test_same_merges_with_both_groups_provenance(
        self,
        key: EntityKey,
        stage: StageModelConfig,
        cases: dict[str, AdjudicationCase],
    ) -> None:
        case = cases["til-dunkirk-second-terminal"]
        provider = always(SAME, "TiL selected for Dunkirk's second terminal, three outlets")
        result = run_case(case, adjudicator(provider, stage), entity_key=key)
        (group,) = result.consolidation.groups
        assert len(provider.calls) == 3  # every pair of the three groups
        assert len(group.members) == 3
        # Every outlet's page stays attributed: in the provenance and the bundle.
        urls = {r.url for r in case.candidates}
        assert set(group.urls) == urls
        assert {str(s.url) for s in group.representative.sources} == urls
        absorbed = [m for m in group.members if m.candidate_id != group.representative.candidate_id]
        assert all(any("adjudicated SAME_DEVELOPMENT" in r for r in m.grouped_because)
                   for m in absorbed)  # fmt: skip
        assert result.merged and len(result.merged[0]) == 3
        assert passed(case, result)

    def test_different_keeps_both_groups_exactly_as_consolidated(
        self,
        key: EntityKey,
        stage: StageModelConfig,
        cases: dict[str, AdjudicationCase],
    ) -> None:
        case = cases["msc-two-jebel-ali-services"]
        candidates = candidates_for(case)
        consolidation = consolidate(candidates, entity_key=key)
        provider = always(DIFFERENT, "two different MSC services")
        result = adjudicator(provider, stage).adjudicate(consolidation, candidates, entity_key=key)
        assert result.consolidation == consolidation
        assert result.merged == () and len(provider.calls) == 1
        assert passed(case, result)

    def test_uncertain_keeps_both_and_is_flagged(
        self,
        key: EntityKey,
        stage: StageModelConfig,
        cases: dict[str, AdjudicationCase],
    ) -> None:
        case = cases["tanker-vs-cargo-insurance"]
        result = run_case(
            case, adjudicator(always(UNCERTAIN, "cannot tell"), stage), entity_key=key
        )
        assert len(result.consolidation.groups) == 2
        assert [a.verdict for a in result.uncertain] == [UNCERTAIN]
        assert passed(case, result)  # no false merge

    def test_a_same_answer_on_a_trap_fails_the_fixture_gate(
        self,
        key: EntityKey,
        stage: StageModelConfig,
        cases: dict[str, AdjudicationCase],
    ) -> None:
        case = cases["tanker-vs-cargo-insurance"]
        result = run_case(case, adjudicator(always(SAME), stage), entity_key=key)
        assert not passed(case, result)
        different = run_case(
            cases["limad-ad-ports-stake"], adjudicator(always(DIFFERENT), stage), entity_key=key
        )
        assert not passed(cases["limad-ad-ports-stake"], different)
        assert not passed(case, different.model_copy(update={"adjudications": ()}))

    @pytest.mark.parametrize(
        "failure",
        [
            ProviderResponseError("not valid JSON for the schema"),
            {"verdict": "SAME_DEVELOPMENT", "reason": "   "},
        ],
        ids=["malformed", "no-reason"],
    )
    def test_a_malformed_answer_is_uncertain_uncached_and_merges_nothing(
        self,
        failure: ProviderError | dict[str, Any],
        key: EntityKey,
        stage: StageModelConfig,
        cases: dict[str, AdjudicationCase],
        tmp_path: Path,
    ) -> None:
        cache = DirectoryAdjudicationCache(tmp_path / "cache")
        provider = Scripted(lambda _input: failure)
        case = cases["limad-ad-ports-stake"]
        result = run_case(case, adjudicator(provider, stage, cache=cache), entity_key=key)
        (decision,) = result.adjudications
        assert decision.verdict is UNCERTAIN and decision.error
        assert len(result.consolidation.groups) == 2
        assert not (tmp_path / "cache").exists()
        # Asked again next time: an error is never reused.
        run_case(case, adjudicator(provider, stage, cache=cache), entity_key=key)
        assert len(provider.calls) == 2


# ---------------------------------------------------------------------------
# Complete linkage: nothing chains
# ---------------------------------------------------------------------------


class TestCompleteLinkage:
    def test_a_same_pair_does_not_merge_across_a_different_pair(
        self, key: EntityKey, stage: StageModelConfig, cases: dict[str, AdjudicationCase]
    ) -> None:
        case = cases["til-dunkirk-second-terminal"]
        candidates = candidates_for(case)
        french = candidates[2].headline

        def answer(text: str) -> dict[str, Any]:
            both = "La Voix du Nord" in text and "World Cargo News" in text
            return {"verdict": "DIFFERENT_DEVELOPMENT" if both else "SAME_DEVELOPMENT",
                    "reason": "scripted"}  # fmt: skip

        result = adjudicator(Scripted(answer), stage).adjudicate(
            consolidate(candidates, entity_key=key), candidates, entity_key=key
        )
        assert len(result.consolidation.groups) == 2
        assert len(result.merged) == 1
        (note,) = result.not_merged
        assert "DIFFERENT_DEVELOPMENT" in note
        merged = next(g for g in result.consolidation.groups if len(g.members) == 2)
        assert french not in {m.headline for m in merged.members}

    def test_a_pair_never_adjudicated_blocks_the_chain(
        self, key: EntityKey, stage: StageModelConfig, cases: dict[str, AdjudicationCase]
    ) -> None:
        # A~B and B~C judged SAME; A and C were never a possible duplicate
        # (the rule settled them), so B joins one side and C stays apart.
        candidates = candidates_for(cases["til-dunkirk-second-terminal"])
        groups = consolidate(candidates, entity_key=key).groups
        result = adjudicator(always(SAME), stage).adjudicate(
            consolidate(candidates, entity_key=key), candidates, entity_key=key
        )
        same = {frozenset(map(groups.index, _groups_of(a, groups))): a
                for a in result.adjudications}  # fmt: skip
        del same[frozenset((0, 2))]
        merged, clusters, notes = _merge(groups, candidates, same)
        assert len(merged) == 2 and len(clusters) == 1
        (note,) = notes
        assert "not a possible duplicate" in note


# ---------------------------------------------------------------------------
# Cache and fingerprint
# ---------------------------------------------------------------------------


class TestCache:
    def test_the_same_pair_is_answered_from_the_cache(
        self,
        key: EntityKey,
        stage: StageModelConfig,
        cases: dict[str, AdjudicationCase],
        tmp_path: Path,
    ) -> None:
        cache = DirectoryAdjudicationCache(tmp_path)
        provider = always(SAME, "one stake increase")
        case = cases["limad-ad-ports-stake"]
        first = run_case(case, adjudicator(provider, stage, cache=cache), entity_key=key)
        # A later run: fresh candidate ids, same pages.
        again = run_case(case, adjudicator(provider, stage, cache=cache), entity_key=key)
        assert len(provider.calls) == 1
        (decision,) = again.adjudications
        assert decision.cached and decision.verdict is SAME
        assert decision.fingerprint == first.adjudications[0].fingerprint
        assert again.model_calls == 0 and again.cache_hits == 1
        assert len(again.consolidation.groups) == 1
        stored = json.loads((tmp_path / f"{decision.fingerprint}.json").read_text("utf-8"))
        assert stored["verdict"] == "SAME_DEVELOPMENT" and stored["model"] == stage.model

    def test_another_model_or_prompt_is_asked_again(
        self,
        key: EntityKey,
        stage: StageModelConfig,
        cases: dict[str, AdjudicationCase],
    ) -> None:
        cache = MemoryAdjudicationCache()
        provider = always(SAME)
        case = cases["limad-ad-ports-stake"]
        run_case(case, adjudicator(provider, stage, cache=cache), entity_key=key)
        other = stage.model_copy(update={"model": "another-model"})
        run_case(case, adjudicator(provider, other, cache=cache), entity_key=key)
        assert len(provider.calls) == 2
        later = run_case(case, adjudicator(provider, other, cache=cache), entity_key=key)
        (decided,) = later.adjudications
        stale = cache.get(decided.fingerprint, decided.model, decided.prompt_sha256)
        assert stale is not None
        cache.put(stale.model_copy(update={"prompt_sha256": "old"}))
        run_case(case, adjudicator(provider, other, cache=cache), entity_key=key)
        assert len(provider.calls) == 3

    def test_an_unreadable_or_mismatched_record_is_ignored(self, tmp_path: Path) -> None:
        cache = DirectoryAdjudicationCache(tmp_path)
        (tmp_path / "dfp_bad.json").write_text("{not json", encoding="utf-8")
        assert cache.get("dfp_bad", "m", "p") is None
        record = DuplicateAdjudication(
            fingerprint="dfp_" + "a" * 32, verdict=SAME, reason="r", group_ids=("grp_1", "grp_2"),
            headlines=("a", "b"), urls=(("u",), ("v",)), model="m", prompt_sha256="p",
        )  # fmt: skip
        cache.put(record)
        (tmp_path / f"dfp_{'b' * 32}.json").write_text(
            (tmp_path / f"dfp_{'a' * 32}.json").read_text("utf-8"), encoding="utf-8"
        )
        assert cache.get(record.fingerprint, "m", "p") == record
        assert cache.get(f"dfp_{'b' * 32}", "m", "p") is None
        assert cache.get(f"dfp_{'c' * 32}", "m", "p") is None

    @pytest.mark.parametrize("cache_type", [DirectoryAdjudicationCache, MemoryAdjudicationCache])
    def test_a_decision_is_answered_only_for_its_own_model_and_prompt(
        self, cache_type: Any, tmp_path: Path
    ) -> None:
        cache = cache_type(tmp_path) if cache_type is DirectoryAdjudicationCache else cache_type()
        record = DuplicateAdjudication(
            fingerprint="dfp_" + "a" * 32, verdict=SAME, reason="r", group_ids=("grp_1", "grp_2"),
            headlines=("a", "b"), urls=(("u",), ("v",)), model="m", prompt_sha256="p",
        )  # fmt: skip
        cache.put(record)

        assert cache.get(record.fingerprint, "m", "p") == record
        assert cache.get(record.fingerprint, "other-model", "p") is None
        assert cache.get(record.fingerprint, "m", "other-prompt") is None

    def test_the_fingerprint_names_only_the_two_sides_pages(
        self, key: EntityKey, cases: dict[str, AdjudicationCase]
    ) -> None:
        case = cases["limad-ad-ports-stake"]
        groups = consolidate(candidates_for(case), entity_key=key).groups
        again = consolidate(tuple(reversed(candidates_for(case))), entity_key=key).groups
        assert pair_fingerprint(*groups) == pair_fingerprint(*again)
        assert pair_fingerprint(*groups).startswith("dfp_")
        moved = again[0].model_copy(
            update={"members": (again[0].members[0].model_copy(update={"origins": ()}),)}
        )
        assert pair_fingerprint(moved, again[1]) != pair_fingerprint(*groups)


# ---------------------------------------------------------------------------
# The frozen live-case fixture
# ---------------------------------------------------------------------------


class TestFrozenFixture:
    def test_every_case_reaches_the_model_and_none_is_merged_deterministically(
        self, key: EntityKey, cases: dict[str, AdjudicationCase]
    ) -> None:
        corridors = load_corridors_config(REPO / "config")
        assert {c.expected for c in cases.values()} == {SAME, DIFFERENT}
        assert len([c for c in cases.values() if c.expected is DIFFERENT]) >= 2
        for case in cases.values():
            groups = consolidate(candidates_for(case), entity_key=key).groups
            n = len(case.candidates)
            assert len(groups) == n, case.id
            pairs = find_ambiguous_pairs(groups, entity_key=key, corridor_keys=corridors)
            assert len(pairs) == n * (n - 1) // 2, case.id


# ---------------------------------------------------------------------------
# The preflight as a backstop
# ---------------------------------------------------------------------------


class TestBackstop:
    def _pair(self, cases: dict[str, AdjudicationCase]) -> Any:
        events = tuple(
            make_verified(candidate=c, decision=VerificationDecision.NEW, should_track=True,
                          confirmed_event_date=None)
            for c in candidates_for(cases["limad-ad-ports-stake"])
        )  # fmt: skip
        return events, tuple(plan_for(e) for e in events)

    def test_the_default_still_refuses_any_collision(
        self, key: EntityKey, cases: dict[str, AdjudicationCase], tmp_path: Path
    ) -> None:
        events, plans = self._pair(cases)
        ledger = StoryLedger(tmp_path / "ledger.jsonl")
        (collision,) = find_create_collisions(plans, events, entity_key=key)
        assert not is_hard_collision(collision, events)
        with pytest.raises(CreateCollisionError):
            apply_plans(plans, events, ledger, entity_key=key)
        assert ledger.list_stories() == ()

    def test_the_backstop_applies_a_possible_duplicate_as_two_stories(
        self, key: EntityKey, cases: dict[str, AdjudicationCase], tmp_path: Path
    ) -> None:
        events, plans = self._pair(cases)
        ledger = StoryLedger(tmp_path / "ledger.jsonl")
        applied = apply_plans(
            plans, events, ledger, entity_key=key,
            collision_policy=CollisionPolicy.REFUSE_HARD_ONLY,
        )  # fmt: skip
        assert sum(a.created for a in applied) == 2

    def test_two_stories_for_one_release_still_refuse_the_batch(self, tmp_path: Path) -> None:
        from daily_digest.models.enums import ReleaseKind
        from daily_digest.models.release import IndicatorRelease

        def forecast(issuer: str) -> CandidateEvent:
            return make_candidate(
                intelligence_domain=IntelligenceDomain.MACROECONOMICS_TRADE,
                event_type="INDICATOR_FORECAST",
                entities=(issuer,),
                sources=(make_source(url=f"https://{issuer}.example/qatar-gdp"),),
                release=IndicatorRelease(
                    indicator_id="qatar-gdp",
                    issuer_id=issuer,
                    reference_period="2026",
                    kind=ReleaseKind.FORECAST,
                ),
            )

        events = tuple(
            make_verified(candidate=forecast(i), decision=VerificationDecision.NEW,
                          should_track=True)
            for i in ("imf", "world-bank")
        )  # fmt: skip
        plans = tuple(plan_for(e) for e in events)
        (collision,) = find_create_collisions(plans, events)
        assert is_hard_collision(collision, events)
        with pytest.raises(CreateCollisionError):
            apply_plans(
                plans, events, StoryLedger(tmp_path / "l.jsonl"),
                collision_policy=CollisionPolicy.REFUSE_HARD_ONLY,
            )  # fmt: skip


# ---------------------------------------------------------------------------
# Through the shadow daily run
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def registries() -> Registries:
    return load_registries(REPO / "config")


@pytest.fixture
def canonical(tmp_path: Path) -> Path:
    path = tmp_path / "canonical" / "state" / "story_ledger.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    return path


def _limad_pages() -> list[Page]:
    return [
        Page(
            url="https://meconstructionnews.com/limad-holding-raises-stake-in-ad-ports-group",
            title="L'IMAD Holding raises stake in AD Ports Group",
            extraction=extraction(
                "L'IMAD Holding Company raises its stake in AD Ports Group",
                "OWNERSHIP_TRANSACTION",
                summary="L'IMAD Holding Company increased its shareholding in AD Ports Group, "
                "according to a disclosure to the Abu Dhabi Securities Exchange.",
                entities=("L'IMAD Holding Company", "AD Ports Group"),
                countries=("United Arab Emirates",),
            ),
            verdict=verdict(new_state="L'IMAD raised its AD Ports Group stake."),
        ),
        Page(
            url="https://www.pressbee.net/show/limad-increases-shareholding-in-ad-ports-group",
            title="L'imad increases its shareholding in AD Ports Group",
            extraction=extraction(
                "L'imad increases shareholding in AD Ports Group",
                "OWNERSHIP_TRANSACTION",
                summary="L'imad has increased its holding in AD Ports Group in a transaction "
                "disclosed on the Abu Dhabi Securities Exchange.",
                entities=("L'imad", "AD Ports Group"),
                countries=("United Arab Emirates",),
            ),
            verdict=verdict(new_state="L'imad raised its AD Ports Group stake."),
        ),
    ]


PAIR = frozenset(
    {
        "L'IMAD Holding Company raises its stake in AD Ports Group",
        "L'imad increases shareholding in AD Ports Group",
    }
)


class TestShadowDaily:
    def test_same_merges_before_verification_one_sol_call_one_story(
        self,
        tmp_path: Path,
        registries: Registries,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, COMPETITORS_INFRASTRUCTURE=_limad_pages())
        world.adjudications[PAIR] = {"verdict": "SAME_DEVELOPMENT", "reason": "one stake rise"}
        capture_packets(monkeypatch, world)
        remote, store = git_remote(tmp_path)
        clock = Clock(dubai(DAY1))
        before = sha256_of(canonical)

        result = run_daily(context(registries, store, clock, canonical), world.providers)

        assert result.outcome is Outcome.COMPLETED, result.message
        assert world.adjudicator_calls == 1
        assert world.verifier_calls == 1
        stories = StoryLedger(store.root / "state" / "story_ledger.jsonl").list_stories()
        assert len(stories) == 1
        assert {str(s.url) for s in stories[0].sources} == {p.url for p in _limad_pages()}
        summary = result.summary
        assert summary["duplicate_adjudication"]["same"] == 1
        assert summary["duplicate_adjudication"]["merged_clusters"] == 1
        assert summary["collision"] == {"status": "clear", "waived": []}
        assert sha256_of(canonical) == before
        # The decision is on the shadow branch, for the next run.
        other = clone(remote, tmp_path / "runner-2")
        assert len(list((other / CACHE_DIRNAME).glob("dfp_*.json"))) == 1
        run = next(r for r in result.record.domain_runs if r.domain is CI)  # type: ignore[union-attr]
        lines = (store.root / run.run_dir / ADJUDICATION_FILENAME).read_text("utf-8")
        assert '"verdict":"SAME_DEVELOPMENT"' in lines

        # The same window again: settled, nothing is called.
        calls = (world.extraction_calls, world.adjudicator_calls, world.verifier_calls)
        head = git("rev-parse", "HEAD", cwd=store.root)
        again = run_daily(context(registries, store, clock, canonical), world.providers)
        assert again.outcome is Outcome.ALREADY_COMPLETED
        assert (world.extraction_calls, world.adjudicator_calls, world.verifier_calls) == calls
        assert git("rev-parse", "HEAD", cwd=store.root) == head

    @pytest.mark.parametrize(
        ("answer", "shown"),
        [
            ({"verdict": "UNCERTAIN", "reason": "cannot tell from snippets"}, "UNCERTAIN"),
            (
                {"verdict": "DIFFERENT_DEVELOPMENT", "reason": "two filings"},
                "DIFFERENT_DEVELOPMENT",
            ),
            ({"verdict": "SAME_DEVELOPMENT", "reason": " "}, "UNCERTAIN"),
        ],
        ids=["uncertain", "different", "malformed"],
    )
    def test_an_unmerged_possible_duplicate_is_flagged_and_the_day_completes(
        self,
        answer: dict[str, str],
        shown: str,
        tmp_path: Path,
        registries: Registries,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, COMPETITORS_INFRASTRUCTURE=_limad_pages())
        world.adjudications[PAIR] = answer
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        before = sha256_of(canonical)

        result = run_daily(
            context(registries, store, Clock(dubai(DAY1)), canonical), world.providers
        )

        assert result.outcome is Outcome.COMPLETED, result.message
        record = result.record
        assert record is not None and record.status is RunStatus.COMPLETED
        assert world.verifier_calls == 2
        stories = StoryLedger(store.root / "state" / "story_ledger.jsonl").list_stories()
        assert len(stories) == 2  # a false duplicate, never a false merge
        run = next(r for r in record.domain_runs if r.domain is CI)
        assert run.preflight == "flagged"
        preflight = json.loads((store.root / run.run_dir / "mutation_preflight.json").read_text())
        assert preflight["status"] == "flagged" and preflight["collisions"] == []
        assert len(preflight["possible_duplicates"]) == 1
        (flagged,) = result.summary["collision"]["possible_duplicates"]
        assert flagged["domain"] == str(CI)
        review = (store.root / "shadow_runs" / record.run_id / "review.md").read_text("utf-8")
        assert "Possible duplicate stories" in review
        assert f"**{shown}**" in review
        if shown == "UNCERTAIN":
            assert "(flag: kept separate)" in review
        if answer["reason"].strip() == "":
            assert "error: the answer gave no reason" in review
        assert record.digest_dir is not None
        assert sha256_of(canonical) == before

    def test_a_release_collision_still_blocks_with_the_adjudicator_on(
        self,
        tmp_path: Path,
        registries: Registries,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(
            registries,
            LOGISTICS=[gwc_park()],
            MACROECONOMICS_TRADE=[macro_forecast("imf", 3.4), macro_forecast("world-bank", 3.1)],
        )
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        result = run_daily(
            context(registries, store, Clock(dubai(DAY1)), canonical), world.providers
        )
        assert result.outcome is Outcome.BLOCKED_COLLISION
        assert world.adjudicator_calls == 0  # releases are never adjudicated
        assert load_records(store.root)[result.run_id].status is RunStatus.BLOCKED

    def test_exhausted_credit_in_the_adjudicator_fails_the_run(
        self,
        tmp_path: Path,
        registries: Registries,
        canonical: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world = world_with(registries, COMPETITORS_INFRASTRUCTURE=_limad_pages())
        world.model_failures["duplicate_adjudication"] = ProviderQuotaExhaustedError("spent")
        capture_packets(monkeypatch, world)
        _, store = git_remote(tmp_path)
        result = run_daily(
            context(registries, store, Clock(dubai(DAY1)), canonical), world.providers
        )
        assert result.outcome is Outcome.FAILED_PROVIDER
        assert world.verifier_calls == 0
        assert StoryLedger(store.root / "state" / "story_ledger.jsonl").list_stories() == ()


def test_the_prompt_asks_only_the_narrow_question() -> None:
    prompt = (REPO / "prompts" / "duplicate_adjudication.md").read_text("utf-8")
    for verdict_name in ("SAME_DEVELOPMENT", "DIFFERENT_DEVELOPMENT", "UNCERTAIN"):
        assert verdict_name in prompt
    assert set(DuplicateAdjudicationOutcome.model_fields) == {"verdict", "reason"}
