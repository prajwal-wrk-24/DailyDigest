"""Known "Name (Alias)" display forms (Milestone 5.6.1, ADR-0022).

Sources write a company, zone or corridor as one of its names followed by
another in parentheses: "Gulf Warehousing Company (GWC Group)". Each part
resolves exactly, so the combined string must too - but only when *both*
parts are already configured names of the *same* entry. A parenthesis is
never evidence of an alias: "International Logistics Company (ILC)" teaches
nothing, and a known name beside an unknown one merges nothing.

The rule lives once in the registries' ``find()``, so these tests drive it
through every consumer: the shortlist and consolidation keys, the CREATE
preflight, the primary-source evidence query and a CREATE-then-UPDATE
lifecycle through the real ledger.
"""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from daily_digest.config import (
    CarriersConfig,
    CompetitorsConfig,
    CorridorsConfig,
    EconomicZonesConfig,
    EntityAliasesConfig,
    SourcesConfig,
    load_carriers_config,
    load_competitors_config,
    load_corridors_config,
    load_economic_zones_config,
    load_entity_aliases_config,
    load_sources_config,
)
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import IntelligenceDomain, VerificationDecision
from daily_digest.models.events import CandidateEvent, VerifiedEvent
from daily_digest.models.identifiers import new_candidate_id
from daily_digest.models.verification import MatchReason, MutationAction
from daily_digest.verification.consolidation import consolidate, consolidation_entity_key
from daily_digest.verification.evidence import build_verification_queries
from daily_digest.verification.mutations import apply_plans, plan_for
from daily_digest.verification.preflight import CreateCollisionError, find_create_collisions
from daily_digest.verification.shortlist import (
    EntityKey,
    competitor_entity_key,
    corridor_key,
    shortlist_stories,
)
from tests.factories import make_candidate, make_source, make_verified

LOGISTICS = IntelligenceDomain.LOGISTICS
GWC_COMBINED = "Gulf Warehousing Company (GWC Group)"


@pytest.fixture(scope="module")
def competitors(config_dir: Path) -> CompetitorsConfig:
    return load_competitors_config(config_dir)


@pytest.fixture(scope="module")
def zones(config_dir: Path) -> EconomicZonesConfig:
    return load_economic_zones_config(config_dir)


@pytest.fixture(scope="module")
def aliases(config_dir: Path) -> EntityAliasesConfig:
    return load_entity_aliases_config(config_dir)


@pytest.fixture(scope="module")
def corridors(config_dir: Path) -> CorridorsConfig:
    return load_corridors_config(config_dir)


@pytest.fixture(scope="module")
def carriers(config_dir: Path) -> CarriersConfig:
    return load_carriers_config(config_dir)


@pytest.fixture(scope="module")
def sources(config_dir: Path) -> SourcesConfig:
    return load_sources_config(config_dir)


@pytest.fixture(scope="module")
def key(
    competitors: CompetitorsConfig,
    carriers: CarriersConfig,
    sources: SourcesConfig,
    zones: EconomicZonesConfig,
    aliases: EntityAliasesConfig,
) -> EntityKey:
    """The production consolidation and preflight key."""
    return consolidation_entity_key(
        competitors=competitors, carriers=carriers, sources=sources, zones=zones, aliases=aliases
    )


# --- the rule, registry by registry ---------------------------------------------


class TestKnownPairsResolve:
    @pytest.mark.parametrize(
        "text",
        [
            GWC_COMBINED,
            "Gulf Warehousing Company Q.P.S.C. (GWC Group)",
            "GWC Group (GWC)",
            "  gulf warehousing company(  GWC )  ",
        ],
    )
    def test_competitor(self, competitors: CompetitorsConfig, text: str) -> None:
        assert competitors.canonical_key(text) == "gulf warehousing company"

    def test_known_entity_alias(self, aliases: EntityAliasesConfig) -> None:
        found = aliases.find("SABIC Agri-Nutrients Company (SABIC AN)")
        assert found is not None and found.name == "SABIC Agri-Nutrients Company"

    def test_economic_zone(self, zones: EconomicZonesConfig) -> None:
        assert zones.canonical_key("Khalifa Economic Zones Abu Dhabi (KEZAD)") == (
            "khalifa economic zones abu dhabi"
        )
        assert zones.canonical_key("Jebel Ali Free Zone (Jafza)") == "jebel ali free zone"

    def test_corridor(self, corridors: CorridorsConfig) -> None:
        assert corridors.canonical_key("Trans-Caspian International Transport Route (TITR)") == (
            "middle corridor"
        )

    def test_carrier_and_source_authority(
        self, carriers: CarriersConfig, sources: SourcesConfig
    ) -> None:
        # They share the exact find() system, so they benefit with no change.
        carrier = carriers.find("A.P. Moller-Maersk (Maersk)")
        assert carrier is not None and carrier.name == "Maersk"
        source = sources.find("Emirates News Agency (WAM)")
        assert source is not None and source.domain == "wam.ae"

    def test_a_configured_name_with_parentheses_still_matches_whole(
        self, sources: SourcesConfig
    ) -> None:
        source = sources.find("WAM (Emirates News Agency)")
        assert source is not None and source.domain == "wam.ae"


class TestParenthesesNeverTeachAnAlias:
    @pytest.mark.parametrize(
        "text",
        [
            # Neither part is configured: an acronym is not inferred.
            "International Logistics Company (ILC)",
            # One known part beside an unknown one merges nothing, either way round.
            "Gulf Warehousing Company (NewCo)",
            "NewCo (GWC)",
            # Two different configured companies.
            "Gulf Warehousing Company (Aramex)",
            "AD Ports Group (DP World)",
            # Descriptive language is not an alias.
            "Gulf Warehousing Company (formerly GWC)",
            "Gulf Warehousing Company (subsidiary of GWC Group)",
            "Gulf Warehousing Company (Qatar)",
            "GWC (UAE)",
            "GWC Group (operator)",
            "GWC (50% owned)",
            # Only exactly one terminal parenthetical is read.
            "Gulf Warehousing Company (GWC) (GWC Group)",
            "Gulf Warehousing Company (GWC (GWC Group))",
            "(GWC) Gulf Warehousing Company",
            "Gulf Warehousing Company (GWC) Qatar",
            "Gulf Warehousing Company ()",
            "Gulf Warehousing Company ( )",
            "(GWC Group)",
        ],
    )
    def test_competitor_forms_stay_unresolved(
        self, competitors: CompetitorsConfig, text: str
    ) -> None:
        assert competitors.find(text) is None
        assert competitors.canonical_key(text) == text.casefold()

    def test_an_ambiguous_name_never_resolves_as_the_alias(
        self, aliases: EntityAliasesConfig
    ) -> None:
        assert aliases.find("SABIC Agri-Nutrients Company (SABIC)") is None
        assert aliases.find("SABIC (SABIC AN)") is None

    def test_a_reserved_place_name_never_resolves_a_zone(self, zones: EconomicZonesConfig) -> None:
        assert zones.find("Jebel Ali Free Zone (Jebel Ali)") is None
        assert zones.find("Jafza (Dubai)") is None

    def test_two_different_corridors_resolve_to_neither(self, corridors: CorridorsConfig) -> None:
        assert corridors.find("Middle Corridor (IMEC)") is None
        assert corridors.find("Unconfigured wording (TITR)") is None

    def test_parts_from_two_registries_resolve_in_neither(
        self, key: EntityKey, competitors: CompetitorsConfig, zones: EconomicZonesConfig
    ) -> None:
        # A company and a zone are two identities, whichever registry is asked.
        text = "AD Ports Group (KEZAD)"
        assert competitors.find(text) is None
        assert zones.find(text) is None
        assert key(text) == text.casefold()

    def test_a_fictional_registry_obeys_the_same_rule(self) -> None:
        registry = EntityAliasesConfig.model_validate(
            {
                "entities": [
                    {
                        "name": "Levant Battery Manufacturing Company",
                        "aliases": ["LBMC"],
                        "evidence": ["https://example.com/levant"],
                        "reason": "Test-only company.",
                    },
                    {
                        "name": "Company A",
                        "aliases": ["Company A Holdings"],
                        "evidence": ["https://example.com/a"],
                        "reason": "Test-only company.",
                    },
                ]
            }
        )
        assert registry.find("Levant Battery Manufacturing Company (LBMC)") is not None
        assert registry.find("Company A (NewCo)") is None
        assert registry.find("Company A (LBMC)") is None
        assert registry.find("Levant Battery (LBMC)") is None


# --- through the identity consumers ---------------------------------------------


def _gwc_candidate(entity: str, *, url: str, on: date | None = date(2026, 9, 15)) -> CandidateEvent:
    return make_candidate(
        headline="GWC establishes two new logistics subsidiaries in Qatar and the UAE",
        summary=(
            "GWC set up two subsidiaries to expand its contract logistics footprint in Qatar "
            "and the UAE."
        ),
        possible_event_date=on,
        entities=(entity,),
        countries=("Qatar", "United Arab Emirates"),
        intelligence_domain=LOGISTICS,
        event_type="LOGISTICS_MARKET_EXPANSION",
        corridors=(),
        sources=(make_source(url=url),),
    )


def _new(candidate: CandidateEvent, *, at: int = 0) -> VerifiedEvent:
    return make_verified(
        candidate=candidate,
        decision=VerificationDecision.NEW,
        confirmed_event_date=candidate.possible_event_date,
        should_track=True,
        report_eligible=True,
        new_state="Subsidiaries established.",
        verified_at=datetime(2026, 9, 25, 9, at, tzinfo=UTC),
    )


PLAIN = _gwc_candidate("GWC", url="https://example.com/plain")
COMBINED = _gwc_candidate(GWC_COMBINED, url="https://example.com/combined")


class TestThroughTheConsumers:
    def test_the_shortlist_finds_a_story_opened_under_another_name(
        self,
        tmp_path: Path,
        key: EntityKey,
        competitors: CompetitorsConfig,
        zones: EconomicZonesConfig,
        aliases: EntityAliasesConfig,
    ) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        (created,) = apply_plans((plan_for(_new(PLAIN)),), (_new(PLAIN),), ledger, entity_key=key)
        story = ledger.get(created.event_id or "")

        shortlist_key = competitor_entity_key(competitors, zones, aliases)
        (match,) = shortlist_stories(COMBINED, [story], entity_key=shortlist_key)
        assert MatchReason.SHARED_ENTITY in match.reasons

    def test_the_m56_smoke_copies_consolidate_into_one_group(self, key: EntityKey) -> None:
        # Run 1 of the M5.6 smoke: one development, one copy under the combined name.
        result = consolidate([PLAIN, COMBINED], entity_key=key)
        assert len(result.groups) == 1

    def test_the_preflight_refuses_two_creates_split_only_by_the_form(
        self, tmp_path: Path, key: EntityKey
    ) -> None:
        other = _gwc_candidate(GWC_COMBINED, url="https://example.com/other", on=None)
        events = (_new(PLAIN), _new(other, at=1))
        plans = tuple(plan_for(e) for e in events)

        (collision,) = find_create_collisions(plans, events, entity_key=key)
        assert "shared entity: gulf warehousing company" in collision.reasons
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        with pytest.raises(CreateCollisionError):
            apply_plans(plans, events, ledger, entity_key=key)
        assert len(ledger) == 0

    def test_an_unknown_parenthetical_stays_a_separate_identity(self, key: EntityKey) -> None:
        unknown = _gwc_candidate("Gulf Warehousing Company (NewCo)", url="https://example.com/u")
        assert key(unknown.entities[0]) != key(PLAIN.entities[0])

    def test_the_combined_form_gets_the_primary_source_query(
        self,
        competitors: CompetitorsConfig,
        carriers: CarriersConfig,
        sources: SourcesConfig,
        zones: EconomicZonesConfig,
    ) -> None:
        # The M5.6 smoke copy missed GWC's own release for want of this query.
        queries = build_verification_queries(
            COMBINED,
            carriers=carriers,
            sources=sources,
            competitors=competitors,
            zones=zones,
            max_queries=3,
        )
        assert queries[1].startswith("site:gwclogistics.com ")

    def test_the_corridor_key_folds_the_combined_form(self, corridors: CorridorsConfig) -> None:
        fold = corridor_key(corridors)
        assert fold("Trans-Caspian International Transport Route (TITR)") == fold("TITR")

    def test_a_lifecycle_stage_under_the_combined_name_updates_one_story(
        self,
        tmp_path: Path,
        key: EntityKey,
        competitors: CompetitorsConfig,
        zones: EconomicZonesConfig,
        aliases: EntityAliasesConfig,
    ) -> None:
        zones_domain = IntelligenceDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES
        fid = make_candidate(
            headline="SABIC Agri-Nutrients takes FID on Jubail ammonia plant",
            summary="Final investment decision on a low-carbon ammonia plant in Jubail.",
            possible_event_date=date(2026, 2, 3),
            entities=("SABIC Agri-Nutrients Company",),
            countries=("Saudi Arabia",),
            intelligence_domain=zones_domain,
            event_type="TENANT_INVESTMENT",
            corridors=(),
            sources=(make_source(url="https://example.com/fid"),),
        )
        construction = fid.model_copy(
            update={
                "candidate_id": new_candidate_id(),
                "headline": "SABIC AN starts construction of Jubail ammonia plant",
                "possible_event_date": date(2026, 8, 30),
                "entities": ("SABIC Agri-Nutrients Company (SABIC AN)",),
                "sources": (make_source(url="https://example.com/construction"),),
            }
        )
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        (opened,) = apply_plans((plan_for(_new(fid)),), (_new(fid),), ledger, entity_key=key)
        story = ledger.get(opened.event_id or "")

        shortlist_key = competitor_entity_key(competitors, zones, aliases)
        (match,) = shortlist_stories(construction, [story], entity_key=shortlist_key)
        assert MatchReason.SHARED_ENTITY in match.reasons

        update = make_verified(
            candidate=construction,
            decision=VerificationDecision.UPDATE,
            canonical_event_id=story.event_id,
            confirmed_event_date=construction.possible_event_date,
            should_track=True,
            report_eligible=True,
            new_state="Construction started.",
            verified_at=datetime(2026, 9, 25, 10, 0, tzinfo=UTC),
        )
        plan = plan_for(update)
        assert plan.action is MutationAction.UPDATE
        apply_plans((plan,), (update,), ledger, entity_key=key)

        assert len(ledger) == 1
        updated = ledger.get(story.event_id)
        assert updated.current_summary == "Construction started."
        # The stored entity strings are never rewritten.
        assert updated.entities == ("SABIC Agri-Nutrients Company",)
