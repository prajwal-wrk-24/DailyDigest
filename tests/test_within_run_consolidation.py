"""Within-run duplicate protection (Milestone 5.4.1, ADR-0019).

Scored against the frozen fixture ``evals/cases/within_run_consolidation_v1.jsonl``,
whose expected groups were labelled and committed before the implementation.
The gates are absolute and are not lowered: every URL duplicate found, every
expected grouping made, zero false merges, identical output on every run.
No model is involved in any of it.
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from daily_digest.collection.dedup import deduplicate_results
from daily_digest.config import (
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_zones_config,
    load_entity_aliases_config,
    load_event_types_config,
    load_sources_config,
)
from daily_digest.config.schema import CorridorsConfig
from daily_digest.models.enums import (
    IntelligenceDomain,
    SourceTier,
    SourceType,
    StoryStatus,
    VerificationDecision,
)
from daily_digest.models.events import CandidateEvent, Source
from daily_digest.models.extraction import ExtractionDecision, ExtractionRunResult
from daily_digest.models.identifiers import new_candidate_id, new_research_run_id
from daily_digest.models.operations import ProviderUsage
from daily_digest.models.search import ResultOrigin, SearchResult, canonical_url
from daily_digest.models.verification import (
    CandidateGroup,
    LedgerMutationPlan,
    MutationAction,
)
from daily_digest.verification.consolidation import (
    MAX_GROUP_SOURCES,
    ConsolidationInvariantError,
    check_group_plans,
    consolidate,
    consolidation_entity_key,
)
from daily_digest.verification.context import build_input
from daily_digest.verification.mutations import apply_plans, plan_for
from tests.factories import make_candidate, make_source, make_verified
from tests.factories_verification import make_materiality, make_packet

FIXTURE = Path("evals/cases/within_run_consolidation_v1.jsonl")
RETRIEVED = datetime(2026, 9, 22, 9, 0, tzinfo=UTC)


# ---------------------------------------------------------------- fixture


@pytest.fixture(scope="module")
def cases(repo_root: Path) -> list[dict[str, Any]]:
    lines = (repo_root / FIXTURE).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@pytest.fixture(scope="module")
def keys(repo_root: Path) -> tuple[Any, CorridorsConfig]:
    config = repo_root / "config"
    # The production key: economic-zone aliases (Milestone 5.5) fold too, and
    # the frozen fixture must still score 24/24 with zero false merges.
    entity_key = consolidation_entity_key(
        competitors=load_competitors_config(config),
        carriers=load_carriers_config(config),
        sources=load_sources_config(config),
        zones=load_economic_zones_config(config),
        aliases=load_entity_aliases_config(config),
    )
    return entity_key, load_corridors_config(config)


def _search_results(case: dict[str, Any]) -> tuple[SearchResult, ...]:
    return tuple(
        SearchResult(
            title=item["title"],
            url=item["url"],
            retrieved_at=RETRIEVED,
            provider="brave",
            query_id=item["query_id"],
        )
        for item in case["results"]
    )


def _candidates(case: dict[str, Any]) -> tuple[list[CandidateEvent], dict[str, str]]:
    """Fixture candidates, with fresh ids, and each id's label."""
    candidates: list[CandidateEvent] = []
    labels: dict[str, str] = {}
    for spec in case["candidates"]:
        source = spec["source"]
        candidate = CandidateEvent(
            candidate_id=new_candidate_id(),
            headline=spec["headline"],
            summary=spec["summary"],
            publication_date=source["publication_date"],
            possible_event_date=spec["possible_event_date"],
            entities=tuple(spec["entities"]),
            countries=tuple(spec["countries"]),
            intelligence_domain=spec["intelligence_domain"],
            event_type=spec["event_type"],
            corridors=tuple(spec["corridors"]),
            sources=(
                Source(
                    url=source["url"],
                    title=spec["headline"],
                    publisher=source["publisher"],
                    publication_date=source["publication_date"],
                    tier=source["tier"],
                    source_type=source["source_type"],
                    retrieved_at=RETRIEVED,
                ),
            ),
            reason_for_candidate="Fixture candidate.",
            collection_method="SEARCH",
        )
        candidates.append(candidate)
        labels[candidate.candidate_id] = spec["label"]
    return candidates, labels


def _labelled_groups(case: dict[str, Any], keys: tuple[Any, CorridorsConfig]) -> list[list[str]]:
    """Groups as label lists, representative first, in output order."""
    candidates, labels = _candidates(case)
    result = consolidate(candidates, entity_key=keys[0], corridor_keys=keys[1])
    return [[labels[m] for m in group.member_candidate_ids] for group in result.groups]


def _url_groups(case: dict[str, Any]) -> list[list[int]]:
    results = _search_results(case)
    return [
        [i for i, r in enumerate(results) if r.canonical_url == kept.canonical_url]
        for kept, _duplicates in deduplicate_results(results)
    ]


class TestFrozenFixture:
    def test_the_fixture_is_the_size_that_was_labelled(self, cases: list[dict[str, Any]]) -> None:
        kinds = [case["kind"] for case in cases]
        assert len(cases) == 24
        assert kinds.count("url") == 6
        assert sum(1 for c in cases if c["id"].startswith("evt-")) == 8
        assert sum(1 for c in cases if c["id"].startswith("neg-")) == 10

    def test_canonical_url_duplicates_are_all_found(self, cases: list[dict[str, Any]]) -> None:
        misses = [
            case["id"]
            for case in cases
            if case["kind"] == "url" and _url_groups(case) != case["expected_groups"]
        ]
        assert misses == []

    def test_every_expected_grouping_is_made(
        self, cases: list[dict[str, Any]], keys: tuple[Any, CorridorsConfig]
    ) -> None:
        misses = []
        for case in cases:
            if case["kind"] != "event":
                continue
            got = sorted(sorted(group) for group in _labelled_groups(case, keys))
            if got != sorted(sorted(group) for group in case["expected_groups"]):
                misses.append(case["id"])
        assert misses == []

    def test_there_are_no_false_merges(
        self, cases: list[dict[str, Any]], keys: tuple[Any, CorridorsConfig]
    ) -> None:
        """A hard gate: no output group may contain two labels the fixture
        keeps apart."""
        false_merges = []
        for case in cases:
            if case["kind"] != "event":
                continue
            home = {label: i for i, group in enumerate(case["expected_groups"]) for label in group}
            for group in _labelled_groups(case, keys):
                if len({home[label] for label in group}) > 1:
                    false_merges.append((case["id"], group))
        assert false_merges == []

    def test_the_representative_is_the_one_labelled(
        self, cases: list[dict[str, Any]], keys: tuple[Any, CorridorsConfig]
    ) -> None:
        expected = {
            (case["id"], group[0])
            for case in cases
            if case["kind"] == "event"
            for group in case["expected_groups"]
        }
        got = {
            (case["id"], group[0])
            for case in cases
            if case["kind"] == "event"
            for group in _labelled_groups(case, keys)
        }
        assert got == expected

    def test_output_is_identical_on_every_run(
        self, cases: list[dict[str, Any]], keys: tuple[Any, CorridorsConfig]
    ) -> None:
        for case in cases:
            if case["kind"] == "url":
                assert _url_groups(case) == _url_groups(case)
                continue
            candidates, _labels = _candidates(case)
            first = consolidate(candidates, entity_key=keys[0], corridor_keys=keys[1])
            second = consolidate(candidates, entity_key=keys[0], corridor_keys=keys[1])
            assert first == second, case["id"]

    def test_the_m54_shape_records_the_event_type_split(
        self, cases: list[dict[str, Any]], keys: tuple[Any, CorridorsConfig]
    ) -> None:
        case = next(c for c in cases if c["id"] == "evt-08-m54-fujairah-regression")
        candidates, _labels = _candidates(case)

        result = consolidate(candidates, entity_key=keys[0], corridor_keys=keys[1])

        assert {d.event_types for d in result.event_type_disagreements} == {
            ("CORRIDOR_SERVICE_LAUNCH", "CORRIDOR_CAPACITY_CHANGE")
        }


# ---------------------------------------------------------------- URLs


class TestCanonicalUrl:
    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("https://a.com/x?utm_source=feed&id=1", "https://a.com/x?id=1"),
            ("https://a.com/x/", "https://a.com/x"),
            ("https://a.com/x#comments", "https://a.com/x"),
            ("HTTPS://A.COM/x", "https://a.com/x"),
            ("https://a.com:443/x", "https://a.com/x"),
            ("https://a.com/x?fbclid=1&gclid=2", "https://a.com/x"),
            ("https://a.com", "https://a.com/"),
        ],
    )
    def test_equivalent_forms_share_a_key(self, left: str, right: str) -> None:
        assert canonical_url(left) == canonical_url(right)

    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("https://a.com/x?id=1", "https://a.com/x?id=2"),
            ("https://www.a.com/x", "https://a.com/x"),
            ("http://a.com/x", "https://a.com/x"),
            ("https://a.com/X", "https://a.com/x"),
            ("https://a.com:8443/x", "https://a.com/x"),
        ],
    )
    def test_anything_that_could_be_another_page_stays_distinct(
        self, left: str, right: str
    ) -> None:
        assert canonical_url(left) != canonical_url(right)

    def test_repeats_keep_every_query_that_found_them(self) -> None:
        results = (
            SearchResult(
                title="t", url="https://a.com/x", retrieved_at=RETRIEVED, provider="brave",
                query_id="q1",
            ),
            SearchResult(
                title="t", url="https://a.com/x?utm_medium=rss", retrieved_at=RETRIEVED,
                provider="brave", query_id="q2",
            ),
        )  # fmt: skip

        ((kept, duplicates),) = deduplicate_results(results)

        assert kept is results[0]
        assert duplicates == (ResultOrigin(query_id="q2", url="https://a.com/x?utm_medium=rss"),)


# ---------------------------------------------------------------- grouping


def _tc(**overrides: Any) -> CandidateEvent:
    """A Trade Corridors candidate for the Fujairah-ICAD service."""
    fields: dict[str, Any] = {
        "headline": "Etihad Rail launches Fujairah-ICAD freight service",
        "summary": "Etihad Rail and AD Ports Group launched a freight service between "
        "Fujairah Terminals and ICAD.",
        "intelligence_domain": IntelligenceDomain.TRADE_CORRIDORS,
        "event_type": "CORRIDOR_SERVICE_LAUNCH",
        "entities": ("Etihad Rail", "AD Ports Group"),
        "corridors": (),
        "possible_event_date": None,
    }
    return make_candidate(**(fields | overrides))


class TestGrouping:
    def test_a_single_candidate_is_returned_exactly_as_extracted(self) -> None:
        candidate = _tc()

        result = consolidate([candidate])

        (group,) = result.groups
        assert group.representative is candidate
        assert group.members[0].grouped_because == ()
        assert group.group_id == f"grp_{candidate.candidate_id.removeprefix('cnd_')}"

    def test_no_candidates_no_groups(self) -> None:
        assert consolidate([]).groups == ()

    def test_grouped_members_record_why(self) -> None:
        first = _tc()
        second = _tc(
            sources=(make_source(url="https://www.example-other.com/fujairah-icad"),),
        )

        (group,) = consolidate([first, second]).groups

        reasons = group.members[1].grouped_because
        assert "same event type: CORRIDOR_SERVICE_LAUNCH" in reasons
        assert "shared entity: etihad rail" in reasons

    def test_one_shared_operator_alone_is_not_enough(self) -> None:
        """Rule 7: two announcements by one company, with nothing else in
        common, are two developments."""
        first = _tc(
            headline="Etihad Rail signs cooperation memorandum",
            summary="Etihad Rail signed a cooperation memorandum on training.",
            entities=("Etihad Rail",),
        )
        second = _tc(
            headline="Etihad Rail reports quarterly revenue growth",
            summary="Etihad Rail reported higher quarterly revenue.",
            entities=("Etihad Rail",),
        )

        assert len(consolidate([first, second]).groups) == 2

    def test_a_date_one_day_apart_is_the_same_date(self) -> None:
        first = _tc(possible_event_date=date(2026, 9, 21))
        second = _tc(possible_event_date=date(2026, 9, 22))

        (group,) = consolidate([first, second]).groups

        assert "event dates 1 day(s) apart" in group.members[1].grouped_because

    def test_dates_two_days_apart_are_different_events(self) -> None:
        first = _tc(possible_event_date=date(2026, 9, 20))
        second = _tc(possible_event_date=date(2026, 9, 22))

        assert len(consolidate([first, second]).groups) == 2

    def test_a_different_intelligence_domain_is_never_grouped(self) -> None:
        first = _tc()
        second = _tc(intelligence_domain=IntelligenceDomain.PORTS_TERMINALS)

        result = consolidate([first, second])

        assert len(result.groups) == 2

    def test_complete_linkage_does_not_chain(self) -> None:
        """B matches A and C, but A and C conflict: C must not join A's group."""
        a = _tc(
            headline="Etihad Rail launches Fujairah freight service",
            summary="Etihad Rail and AD Ports Group launched a freight service from Fujairah.",
        )
        b = _tc(
            headline="Etihad Rail launches freight service",
            summary="Etihad Rail and AD Ports Group launched a freight service from Fujairah "
            "and from Ruwais.",
        )
        c = _tc(
            headline="Etihad Rail launches Ruwais freight service",
            summary="Etihad Rail and AD Ports Group launched a freight service from Ruwais.",
        )

        groups = consolidate([a, b, c]).groups

        assert [len(g.members) for g in groups] == [2, 1]
        assert groups[1].representative is c

    def test_provenance_is_carried_into_the_group(self) -> None:
        first = _tc()
        second = _tc(sources=(make_source(url="https://www.example-other.com/x"),))
        origins = {
            first.candidate_id: (
                ResultOrigin(query_id="theme:etihad-rail-freight", url="https://a.com/1"),
                ResultOrigin(query_id="theme:rail-sea-intermodal", url="https://a.com/1"),
            ),
        }

        (group,) = consolidate([first, second], provenance=origins).groups

        assert group.query_ids == (
            "theme:etihad-rail-freight",
            "theme:rail-sea-intermodal",
            "unknown",
        )
        assert group.urls == ("https://a.com/1", "https://www.example-other.com/x")

    def test_a_failing_comparison_keeps_candidates_apart_and_is_reported(self) -> None:
        def broken(_entity: str) -> str:
            raise RuntimeError("alias table unavailable")

        first, second = _tc(), _tc()

        result = consolidate([first, second], entity_key=broken)

        assert [len(g.members) for g in result.groups] == [1, 1]
        assert result.groups[0].representative is first
        assert result.groups[1].representative is second
        assert len(result.issues) == 1
        assert "alias table unavailable" in result.issues[0]


class TestRepresentative:
    def test_a_first_party_source_outranks_extraction_order(self) -> None:
        wire = _tc()
        official = _tc(
            sources=(
                make_source(
                    url="https://www.adportsgroup.com/en/news/fujairah-icad",
                    tier=SourceTier.TIER_1,
                    source_type=SourceType.COMPANY_NEWSROOM,
                ),
            ),
        )

        (group,) = consolidate([wire, official]).groups

        assert group.representative.candidate_id == official.candidate_id
        assert group.member_candidate_ids == (official.candidate_id, wire.candidate_id)

    def test_members_sources_are_bundled_behind_the_representatives_own(self) -> None:
        lead = _tc(sources=(make_source(url="https://a.com/lead", tier=SourceTier.TIER_1),))
        others = [
            _tc(sources=(make_source(url=f"https://a.com/{i}", tier=SourceTier.TIER_3),))
            for i in range(6)
        ]
        # A repeat of the lead's page (a different canonical key in extraction
        # would not reach here, but a member may still cite the same source).
        repeat = _tc(sources=(make_source(url="https://a.com/lead/", tier=SourceTier.TIER_3),))

        (group,) = consolidate([lead, repeat, *others]).groups

        urls = [str(s.url) for s in group.representative.sources]
        assert urls[0] == "https://a.com/lead"
        assert len(urls) == MAX_GROUP_SOURCES
        assert urls[1:] == [f"https://a.com/{i}" for i in range(4)]
        # Everything else about the representative is its own extraction.
        assert group.representative.model_copy(update={"sources": lead.sources}) == lead


class TestEntityKey:
    @pytest.fixture
    def key(self, repo_root: Path) -> Any:
        config = repo_root / "config"
        return consolidation_entity_key(
            competitors=load_competitors_config(config),
            carriers=load_carriers_config(config),
            sources=load_sources_config(config),
        )

    def test_configured_aliases_fold_together(self, key: Any) -> None:
        assert key("Abu Dhabi Ports") == key("AD Ports Group")
        assert key("A.P. Moller-Maersk") == key("Maersk")
        assert key("ZATCA") == key("Zakat, Tax and Customs Authority")

    def test_anything_else_is_casefolded(self, key: Any) -> None:
        assert key(" Etihad Rail ") == "etihad rail"
        assert consolidation_entity_key()("Etihad Rail") == "etihad rail"


# ---------------------------------------------------------------- mutation safety


def _group(*candidates: CandidateEvent) -> CandidateGroup:
    (group,) = consolidate(list(candidates)).groups
    return group


class TestPlanInvariant:
    def test_one_plan_per_group_passes(self) -> None:
        group = _group(_tc(), _tc(sources=(make_source(url="https://a.com/2"),)))
        verdict = make_verified(candidate=group.representative, should_track=True)

        check_group_plans([group], [plan_for(verdict)])

    def test_a_plan_for_an_absorbed_member_is_refused(self) -> None:
        group = _group(_tc(), _tc(sources=(make_source(url="https://a.com/2"),)))
        member = group.members[1].candidate_id
        plan = LedgerMutationPlan(
            candidate_id=member, action=MutationAction.CREATE,
            new_status=StoryStatus.ACTIVE, reason="r",
        )  # fmt: skip

        with pytest.raises(ConsolidationInvariantError, match="not a group representative"):
            check_group_plans([group], [plan])

    def test_a_plan_for_an_unknown_candidate_is_refused(self) -> None:
        plan = plan_for(make_verified())

        with pytest.raises(ConsolidationInvariantError, match="not a group representative"):
            check_group_plans([], [plan])

    def test_two_creates_for_one_development_are_refused(self) -> None:
        group = _group(_tc())
        plan = plan_for(make_verified(candidate=group.representative, should_track=True))
        assert plan.action is MutationAction.CREATE

        with pytest.raises(ConsolidationInvariantError) as raised:
            check_group_plans([group], [plan, plan])

        assert "more than one plan" in str(raised.value)
        assert "2 ledger-changing plans" in str(raised.value)

    def test_two_groups_may_update_the_same_story(self) -> None:
        first = _group(_tc())
        second = _group(_tc(headline="Different", event_type="CORRIDOR_DISRUPTION"))
        story_id = "evt_01a0cd24-0000-7c00-8000-000000000001"
        plans = [
            plan_for(
                make_verified(
                    candidate=group.representative,
                    decision=VerificationDecision.UPDATE,
                    canonical_event_id=story_id,
                )
            )
            for group in (first, second)
        ]

        check_group_plans([first, second], plans)

    def test_apply_plans_refuses_two_plans_for_one_candidate(self, tmp_ledger: Any) -> None:
        event = make_verified(should_track=True)
        plan = plan_for(event)

        with pytest.raises(ValueError, match="more than one plan"):
            apply_plans((plan, plan), (event,), tmp_ledger)

        assert len(tmp_ledger) == 0


# ---------------------------------------------------------------- extraction provenance


class TestExtractionProvenance:
    def test_provenance_lists_the_extracted_hit_then_its_repeats(self) -> None:
        candidate = make_candidate()
        repeat = ResultOrigin(query_id="theme:x", url="https://a.com/y?utm_source=z")
        run_id = new_research_run_id()
        result = ExtractionRunResult(
            run_id=run_id,
            decisions=(
                ExtractionDecision(
                    query_id="carrier:maersk",
                    is_candidate=True,
                    candidate=candidate,
                    duplicate_origins=(repeat,),
                ),
                ExtractionDecision(query_id="carrier:msc", is_candidate=False),
            ),
            usage=ProviderUsage(run_id=run_id, provider="openai", stage="candidate_extraction"),
        )

        assert result.provenance == {
            candidate.candidate_id: (
                ResultOrigin(query_id="carrier:maersk", url=str(candidate.sources[0].url)),
                repeat,
            )
        }


# ---------------------------------------------------------------- cross-domain regression


class TestCrossDomainRegression:
    @pytest.mark.parametrize(
        ("domain", "event_type"),
        [
            (IntelligenceDomain.OCEAN_CARRIERS, "SERVICE_LAUNCH"),
            (IntelligenceDomain.GOVERNMENT_REGULATION, "REGULATION_ADOPTED"),
            (IntelligenceDomain.PORTS_TERMINALS, "CONCESSION_AWARDED"),
            (IntelligenceDomain.TRADE_CORRIDORS, "CORRIDOR_SERVICE_LAUNCH"),
        ],
    )
    def test_a_unique_candidate_reaches_the_verifier_byte_identical(
        self, repo_root: Path, domain: IntelligenceDomain, event_type: str
    ) -> None:
        candidate = make_candidate(intelligence_domain=domain, event_type=event_type)
        event_types = load_event_types_config(repo_root / "config")

        (group,) = consolidate([candidate]).groups

        def verifier_input(c: CandidateEvent) -> str:
            return build_input(
                make_packet(candidate=c),
                event_types=event_types,
                guidance=make_materiality(),
                domain_label="Any",
            )

        assert group.representative is candidate
        assert verifier_input(group.representative) == verifier_input(candidate)
