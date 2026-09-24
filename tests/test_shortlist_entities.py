"""Entity-heavy shortlisting (Milestone 5.3).

Competitor monitoring is where false historical matches are most likely: one
operator runs many terminals, and one port hosts many operators. The shortlist
only decides what the verifier *looks at*. A shared operator or port is a
reason to compare and never a match, so these tests pin ranking and signals,
and the verification fixture measures the match decision itself.

Aliases resolve deterministically through ``config/competitors.yaml``, and
only for configured competitors: the regression tests below prove the
Shipping and Government & Regulation fixtures shortlist exactly as before.
"""

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from daily_digest.config import CompetitorsConfig, load_competitors_config
from daily_digest.models import IntelligenceDomain
from daily_digest.models.events import CandidateEvent
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import MatchReason
from daily_digest.verification.evaluation import load_verification_cases
from daily_digest.verification.shortlist import competitor_entity_key, shortlist_stories
from tests.factories import make_candidate, make_story

PORTS = IntelligenceDomain.PORTS_TERMINALS
FIXTURES = Path(__file__).parent.parent / "evals" / "cases"


@pytest.fixture
def competitors(config_dir: Path) -> CompetitorsConfig:
    return load_competitors_config(config_dir)


def _candidate(**overrides: Any) -> CandidateEvent:
    fields: dict[str, Any] = {
        "headline": "Abu Dhabi Ports to add berths at Khalifa Port container terminal",
        "summary": "Abu Dhabi Ports will add two berths at Khalifa Port.",
        "possible_event_date": date(2026, 6, 10),
        "entities": ("Abu Dhabi Ports", "Khalifa Port"),
        "countries": ("United Arab Emirates",),
        "intelligence_domain": PORTS,
        "event_type": "CAPACITY_EXPANSION",
        "corridors": (),
    }
    return make_candidate(**(fields | overrides))


def _story(**overrides: Any) -> StoryEvent:
    fields: dict[str, Any] = {
        "canonical_title": "AD Ports Group launches Khalifa Port berth expansion",
        "event_date": date(2026, 1, 15),
        "entities": ("AD Ports Group", "Khalifa Port"),
        "geographies": ("United Arab Emirates",),
        "intelligence_domains": (PORTS,),
        "event_type": "CAPACITY_EXPANSION",
        "corridors": (),
        "current_summary": "AD Ports Group announced a berth expansion at Khalifa Port.",
    }
    return make_story(**(fields | overrides))


class TestAliasConsistency:
    def test_aliases_share_an_entity_only_under_the_competitor_key(
        self, competitors: CompetitorsConfig
    ) -> None:
        candidate = _candidate(
            headline="AD Ports signs Pointe-Noire logistics deal",
            entities=("AD Ports",),
            countries=("Republic of the Congo",),
            event_type="PARTNERSHIP_AGREEMENT",
            possible_event_date=date(2024, 1, 1),
        )
        story = _story(entities=("AD Ports Group",), geographies=("Kazakhstan",))

        plain = shortlist_stories(candidate, [story])
        keyed = shortlist_stories(candidate, [story], entity_key=competitor_entity_key(competitors))

        assert plain == ()
        assert keyed[0].reasons == (MatchReason.SHARED_ENTITY,)

    @pytest.mark.parametrize("alias", ["AD Ports", "Abu Dhabi Ports", "AD PORTS GROUP"])
    def test_every_configured_alias_resolves_the_same(
        self, competitors: CompetitorsConfig, alias: str
    ) -> None:
        key = competitor_entity_key(competitors)

        assert key(alias) == key("AD Ports Group")

    def test_no_key_means_plain_casefolding(self) -> None:
        assert competitor_entity_key(None)("AD Ports") == "ad ports"

    def test_different_competitors_never_share_a_key(self, competitors: CompetitorsConfig) -> None:
        key = competitor_entity_key(competitors)

        assert key("CSP") != key("CMPort")
        assert key("APMT") != key("TiL")


class TestSameOperatorDifferentAsset:
    """AD Ports expanding Khalifa Port must not be taken for AD Ports abroad."""

    def test_the_same_asset_story_ranks_above_the_overseas_one(
        self, competitors: CompetitorsConfig
    ) -> None:
        same_asset = _story()
        overseas = _story(
            canonical_title="AD Ports Group to develop new terminal at Karachi",
            event_date=date(2026, 5, 30),
            entities=("AD Ports Group", "Karachi Port"),
            geographies=("Pakistan",),
            event_type="NEW_TERMINAL_PROJECT",
        )

        shortlist = shortlist_stories(
            _candidate(), [overseas, same_asset], entity_key=competitor_entity_key(competitors)
        )

        assert [m.story.event_id for m in shortlist] == [same_asset.event_id, overseas.event_id]
        assert len(shortlist[0].reasons) > len(shortlist[1].reasons)
        overseas_reasons = set(shortlist[1].reasons)
        assert MatchReason.SHARED_GEOGRAPHY not in overseas_reasons
        assert MatchReason.SAME_EVENT_TYPE not in overseas_reasons
        # Recorded limitation (Milestone 5.3): generic port vocabulary
        # ("ports", "terminal") gives unrelated titles a TITLE_OVERLAP signal.
        # It only widens what is compared - ranking above still puts the same
        # asset first - and the stopword list is shared with Shipping, so it
        # is not changed without evidence of a real missed or false match.
        assert MatchReason.TITLE_OVERLAP in overseas_reasons

    def test_a_shared_operator_alone_is_a_question_not_a_match(
        self, competitors: CompetitorsConfig
    ) -> None:
        unrelated = _story(
            canonical_title="AD Ports Group acquires stake in Egyptian logistics firm",
            event_date=date(2025, 3, 1),
            entities=("AD Ports Group",),
            geographies=("Egypt",),
            event_type="OWNERSHIP_TRANSACTION",
        )

        (match,) = shortlist_stories(
            _candidate(), [unrelated], entity_key=competitor_entity_key(competitors)
        )

        # One signal: it is shortlisted so the verifier can rule it out.
        assert match.reasons == (MatchReason.SHARED_ENTITY,)


class TestSamePortDifferentOperator:
    def test_a_shared_port_does_not_merge_operators(self, competitors: CompetitorsConfig) -> None:
        cosco_terminal = _story(
            canonical_title="COSCO Shipping Ports expands CSP Abu Dhabi Terminal",
            entities=("COSCO Shipping Ports", "Khalifa Port"),
        )
        candidate = _candidate(
            headline="CMA Terminals starts works on new Khalifa Port terminal",
            entities=("CMA Terminals", "Khalifa Port"),
            event_type="CONSTRUCTION_MILESTONE",
        )

        (match,) = shortlist_stories(
            candidate, [cosco_terminal], entity_key=competitor_entity_key(competitors)
        )

        # Shortlisted through the port, which is a question for the verifier;
        # the two operators remain two entities.
        assert MatchReason.SHARED_ENTITY in match.reasons
        key = competitor_entity_key(competitors)
        assert key("CMA Terminals") != key("COSCO Shipping Ports")


class TestSameProjectAcrossStages:
    def test_a_later_stage_finds_the_project_story(self, competitors: CompetitorsConfig) -> None:
        project = _story(
            canonical_title="Red Sea Gateway Terminal plans new Jeddah Islamic Port terminal",
            event_date=date(2025, 4, 2),
            entities=("Red Sea Gateway Terminal", "Jeddah Islamic Port"),
            geographies=("Saudi Arabia",),
            event_type="NEW_TERMINAL_PROJECT",
        )
        unrelated = _story(
            canonical_title="Saudi Global Ports extends Dammam concession",
            event_date=date(2026, 5, 20),
            entities=("Saudi Global Ports", "King Abdulaziz Port"),
            geographies=("Saudi Arabia",),
            event_type="CONCESSION_EXTENDED",
        )
        candidate = _candidate(
            headline="RSGT begins operations at new Jeddah Islamic Port terminal",
            entities=("RSGT", "Jeddah Islamic Port"),
            countries=("Saudi Arabia",),
            event_type="OPERATIONS_START",
            possible_event_date=date(2026, 6, 1),
        )

        shortlist = shortlist_stories(
            candidate, [unrelated, project], entity_key=competitor_entity_key(competitors)
        )

        assert shortlist[0].story.event_id == project.event_id
        assert {MatchReason.SHARED_ENTITY, MatchReason.TITLE_OVERLAP} <= set(shortlist[0].reasons)


class TestOtherDomainsAreUnchanged:
    """The competitor key must not move a Shipping or Government & Regulation
    shortlist: their frozen fixtures shortlist identically with and without it."""

    @pytest.mark.parametrize(
        "fixture",
        ["shipping_verification_v2.jsonl", "government_regulation_verification_v1.jsonl"],
    )
    def test_fixture_shortlists_are_identical(
        self, competitors: CompetitorsConfig, fixture: str
    ) -> None:
        key = competitor_entity_key(competitors)
        for case in load_verification_cases(FIXTURES / fixture):
            plain = case.packet().shortlist
            keyed = case.packet(entity_key=key).shortlist
            assert plain == keyed, case.case_id
