"""One material tenant project, one canonical story (Milestone 5.5 closeout).

A zone tenant's investment is announced, built, completed, brought into
production and later expanded. Each stage is reported separately, sometimes
under another name for the same company. These tests drive the real shortlist,
mutation planning, ledger, consolidation and CREATE preflight (verdicts stand
in for the verifier, whose judgement ``economic_zones_tenant_lifecycle_v1``
scores live) and pin that:

- the announcement opens one story and every later stage UPDATEs that story;
- the ledger history alone says what was announced, the latest stage and the
  sequence of milestones - no new event types and no schema change;
- the same tenant's other projects, in the same zone or another, stay separate;
- a company's known aliases (``config/entity_aliases.yaml``) keep continuity,
  exactly and only where listed.
"""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from daily_digest.config import (
    ConfigError,
    EntityAliasesConfig,
    load_carriers_config,
    load_competitors_config,
    load_economic_zones_config,
    load_entity_aliases_config,
    load_sources_config,
)
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import IntelligenceDomain, VerificationDecision
from daily_digest.models.events import CandidateEvent, VerifiedEvent
from daily_digest.models.verification import MatchReason, MutationAction
from daily_digest.verification.consolidation import consolidate, consolidation_entity_key
from daily_digest.verification.evaluation import load_verification_cases
from daily_digest.verification.mutations import apply_plans, plan_for
from daily_digest.verification.preflight import CreateCollisionError, find_create_collisions
from daily_digest.verification.shortlist import (
    EntityKey,
    competitor_entity_key,
    shortlist_stories,
)
from tests.factories import make_candidate, make_source, make_verified

ZONES = IntelligenceDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES
TENANT = "Levant Battery Manufacturing Company"

FICTIONAL_ALIASES = EntityAliasesConfig.model_validate(
    {
        "ambiguous_names": ["LBM"],
        "entities": [
            {
                "name": TENANT,
                "aliases": ["Levant Battery", "LBMC"],
                "evidence": ["https://example.com/levant-battery-annual-report"],
                "reason": "Test-only company.",
            },
            {
                "name": "Gulf Cables",
                "aliases": ["Gulf Cables Company"],
                "evidence": ["https://example.com/gulf-cables"],
                "reason": "Test-only company.",
            },
        ],
    }
)


def _config_key(config_dir: Path, aliases: EntityAliasesConfig | None) -> EntityKey:
    return consolidation_entity_key(
        competitors=load_competitors_config(config_dir),
        carriers=load_carriers_config(config_dir),
        sources=load_sources_config(config_dir),
        zones=load_economic_zones_config(config_dir),
        aliases=aliases,
    )


@pytest.fixture
def key(config_dir: Path) -> EntityKey:
    """The production key, plus the test-only tenant's aliases."""
    real = load_entity_aliases_config(config_dir)
    merged = EntityAliasesConfig(
        ambiguous_names=(*real.ambiguous_names, *FICTIONAL_ALIASES.ambiguous_names),
        entities=(*real.entities, *FICTIONAL_ALIASES.entities),
    )
    return _config_key(config_dir, merged)


def _candidate(
    headline: str,
    *entities: str,
    event_type: str = "TENANT_INVESTMENT",
    on: date | None = None,
    countries: tuple[str, ...] = ("United Arab Emirates",),
    summary: str | None = None,
    url: str = "https://example.com/a",
) -> CandidateEvent:
    return make_candidate(
        headline=headline,
        summary=summary or headline + ".",
        possible_event_date=on,
        entities=entities,
        countries=countries,
        intelligence_domain=ZONES,
        event_type=event_type,
        corridors=(),
        sources=(make_source(url=url),),
    )


def _verdict(
    candidate: CandidateEvent,
    decision: VerificationDecision,
    *,
    stage: str,
    target: str | None = None,
    track: bool = True,
    at: int = 0,
) -> VerifiedEvent:
    return make_verified(
        candidate=candidate,
        decision=decision,
        canonical_event_id=target,
        confirmed_event_date=candidate.possible_event_date,
        new_state=stage,
        should_track=track,
        report_eligible=True,
        verified_at=datetime(2026, 9, 24, 9, at, tzinfo=UTC),
    )


def _apply(ledger: StoryLedger, verdict: VerifiedEvent, key: EntityKey) -> str:
    (applied,) = apply_plans((plan_for(verdict),), (verdict,), ledger, entity_key=key)
    assert applied.event_id is not None
    return applied.event_id


ANNOUNCEMENT = _candidate(
    f"{TENANT} to build $900m lithium-ion cell plant at KEZAD",
    TENANT,
    "KEZAD",
    on=date(2025, 3, 10),
    url="https://example.com/announcement",
)
STAGES: tuple[tuple[CandidateEvent, str], ...] = (
    (
        _candidate(
            "Levant Battery breaks ground on lithium-ion cell plant at KEZAD",
            "Levant Battery",
            "Khalifa Economic Zones Abu Dhabi",
            on=date(2025, 6, 2),
            url="https://example.com/construction",
        ),
        "Construction of the 20 GWh cell plant started on 2 June 2025.",
    ),
    (
        _candidate(
            "Levant Battery completes construction of KEZAD cell plant",
            TENANT,
            "KEZAD",
            event_type="ZONE_INFRASTRUCTURE_MILESTONE",
            on=date(2026, 5, 18),
            url="https://example.com/completion",
        ),
        "Mechanical completion on 18 May 2026; commissioning under way.",
    ),
    (
        _candidate(
            "LBMC starts commercial production of lithium-ion cells in KEZAD",
            "LBMC",
            "KEZAD Group",
            event_type="ZONE_OPERATIONS_START",
            on=date(2026, 9, 1),
            url="https://example.com/production",
        ),
        "Commercial production began on 1 September 2026.",
    ),
    (
        _candidate(
            "Levant Battery to add second line doubling KEZAD cell plant capacity",
            "Levant Battery",
            "KEZAD",
            on=date(2026, 9, 20),
            url="https://example.com/expansion",
        ),
        "A $400m second line will double the plant to 40 GWh.",
    ),
)
RECYCLING = _candidate(
    f"{TENANT} to build battery recycling plant at KEZAD",
    TENANT,
    "KEZAD",
    on=date(2025, 11, 12),
    url="https://example.com/recycling",
)
OTHER_ZONE = _candidate(
    f"{TENANT} to build cathode materials plant at SOHAR Freezone",
    TENANT,
    "SOHAR Freezone",
    on=date(2025, 4, 15),
    countries=("Oman",),
    url="https://example.com/sohar",
)


class TestOneProjectOneStory:
    def test_the_whole_lifecycle_is_one_story_with_a_milestone_per_stage(
        self, tmp_path: Path, key: EntityKey
    ) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        project = _apply(
            ledger,
            _verdict(ANNOUNCEMENT, VerificationDecision.NEW, stage="Plant announced."),
            key,
        )
        other_zone = _apply(
            ledger,
            _verdict(OTHER_ZONE, VerificationDecision.NEW, stage="Cathode plant.", at=1),
            key,
        )
        recycling_id: str | None = None

        for minute, (candidate, stage) in enumerate(STAGES, start=2):
            opened_after_recycling = (candidate.possible_event_date or date.min) > date(
                2025, 11, 12
            )
            if opened_after_recycling and recycling_id is None:
                recycling_id = _apply(
                    ledger,
                    _verdict(RECYCLING, VerificationDecision.NEW, stage="Recycling.", at=30),
                    key,
                )
            shortlist = shortlist_stories(candidate, ledger.list_stories(), entity_key=key)
            match = next(m for m in shortlist if m.story.event_id == project)
            # The tenant, under whichever known name, is what links the stage.
            assert MatchReason.SHARED_ENTITY in match.reasons, candidate.headline

            verdict = _verdict(
                candidate, VerificationDecision.UPDATE, stage=stage, target=project, at=minute
            )
            assert plan_for(verdict).action is MutationAction.UPDATE
            assert _apply(ledger, verdict, key) == project

        assert len(ledger) == 3
        story = ledger.get(project)
        assert [m.decision for m in story.milestones] == [VerificationDecision.NEW] + [
            VerificationDecision.UPDATE
        ] * 4
        # The other projects were never touched.
        assert len(ledger.get(other_zone).milestones) == 1
        assert recycling_id is not None and len(ledger.get(recycling_id).milestones) == 1

    def test_the_history_reconstructs_project_stage_and_sequence(
        self, tmp_path: Path, key: EntityKey
    ) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        project = _apply(
            ledger, _verdict(ANNOUNCEMENT, VerificationDecision.NEW, stage="Plant announced."), key
        )
        for minute, (candidate, stage) in enumerate(STAGES, start=1):
            _apply(
                ledger,
                _verdict(
                    candidate, VerificationDecision.UPDATE, stage=stage, target=project, at=minute
                ),
                key,
            )

        story = ledger.get(project)
        # What was announced: the story keeps its opening headline and date.
        assert story.canonical_title == ANNOUNCEMENT.headline
        assert story.event_date == date(2025, 3, 10)
        assert story.event_type == "TENANT_INVESTMENT"
        # The latest known stage.
        assert story.current_summary == STAGES[-1][1]
        assert story.milestones[-1].description == STAGES[-1][1]
        # The sequence of material milestones, in order, each with its own date
        # and evidence.
        assert [m.occurred_on for m in story.milestones] == [
            date(2025, 3, 10),
            date(2025, 6, 2),
            date(2026, 5, 18),
            date(2026, 9, 1),
            date(2026, 9, 20),
        ]
        assert [m.source_urls[0].rsplit("/", 1)[1] for m in story.milestones] == [
            "announcement",
            "construction",
            "completion",
            "production",
            "expansion",
        ]
        assert {s.url.path for s in story.sources} >= {"/production", "/expansion"}

    def test_stage_type_drift_does_not_break_continuity(self, key: EntityKey) -> None:
        # Completion and production were extracted under other zone types; the
        # story is still found through the tenant, and keeps its own type.
        project = _verdict(ANNOUNCEMENT, VerificationDecision.NEW, stage="x")
        from daily_digest.models.story import StoryEvent

        story = StoryEvent(
            event_id="evt_01a0cd24-0000-7e00-8000-000000000001",
            canonical_title=ANNOUNCEMENT.headline,
            event_date=ANNOUNCEMENT.possible_event_date,
            first_seen=project.verified_at,
            last_material_update=project.verified_at,
            current_status="ACTIVE",
            entities=ANNOUNCEMENT.entities,
            geographies=ANNOUNCEMENT.countries,
            intelligence_domains=(ZONES,),
            event_type="TENANT_INVESTMENT",
            current_summary="Plant announced.",
        )
        for candidate, _stage in STAGES:
            (match,) = shortlist_stories(candidate, [story], entity_key=key)
            assert MatchReason.SHARED_ENTITY in match.reasons, candidate.headline


class TestProjectsStaySeparate:
    def test_same_tenant_same_zone_different_project_is_not_one_group(self, key: EntityKey) -> None:
        same_day = RECYCLING.model_copy(update={"possible_event_date": date(2025, 3, 10)})

        result = consolidate([ANNOUNCEMENT, same_day], entity_key=key)

        assert len(result.groups) == 2

    def test_same_tenant_different_zone_is_not_one_group(self, key: EntityKey) -> None:
        same_day = OTHER_ZONE.model_copy(update={"possible_event_date": date(2025, 3, 10)})

        assert len(consolidate([ANNOUNCEMENT, same_day], entity_key=key).groups) == 2

    def test_two_projects_created_in_different_runs_are_two_stories(
        self, tmp_path: Path, key: EntityKey
    ) -> None:
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        first = _apply(ledger, _verdict(ANNOUNCEMENT, VerificationDecision.NEW, stage="a"), key)
        second = _apply(ledger, _verdict(RECYCLING, VerificationDecision.NEW, stage="b", at=1), key)

        assert first != second
        assert len(ledger) == 2

    def test_same_day_projects_are_refused_for_review_never_merged(
        self, tmp_path: Path, key: EntityKey
    ) -> None:
        # The preflight is deliberately broader than consolidation: one tenant's
        # two same-zone announcements on one day stop automation for a person.
        # Nothing is merged, picked or dropped, and nothing is written.
        same_day = RECYCLING.model_copy(update={"possible_event_date": date(2025, 3, 10)})
        events = (
            _verdict(ANNOUNCEMENT, VerificationDecision.NEW, stage="a"),
            _verdict(same_day, VerificationDecision.NEW, stage="b"),
        )
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")

        with pytest.raises(CreateCollisionError):
            apply_plans(tuple(plan_for(e) for e in events), events, ledger, entity_key=key)
        assert len(ledger) == 0


# --- known entity aliases ------------------------------------------------------


SABIC_FID = _candidate(
    "Sabic Agri-Nutrients takes FID on a new ammonia and urea complex at Jubail",
    "SABIC Agri-Nutrients",
    countries=("Saudi Arabia",),
    summary="Sabic Agri-Nutrients took a final investment decision on a new ammonia and urea "
    "complex at Jubail.",
    url="https://example.com/chemweek",
)
SABIC_AN_FID = _candidate(
    "SABIC AN takes FID on Al Jubail project adding ammonia and urea capacity",
    "SABIC AN",
    countries=("Saudi Arabia",),
    summary="SABIC AN made a final investment decision for SAN 7 in Al Jubail, adding ammonia "
    "and urea capacity.",
    url="https://example.com/bcinsight",
)


class TestKnownAliases:
    @pytest.fixture
    def real(self, config_dir: Path) -> EntityAliasesConfig:
        return load_entity_aliases_config(config_dir)

    def test_the_configured_names_are_one_company(self, real: EntityAliasesConfig) -> None:
        key = competitor_entity_key(None, None, real)

        assert (
            key("SABIC AN")
            == key("sabic agri-nutrients")
            == key(" SABIC Agri-Nutrients Company ")
            == "sabic agri-nutrients company"
        )

    def test_an_ambiguous_abbreviation_never_resolves(self, real: EntityAliasesConfig) -> None:
        key = competitor_entity_key(None, None, real)

        assert key("SABIC") == "sabic"
        assert key("SABIC") != key("SABIC AN")
        assert "sabic" in {n.casefold() for n in real.ambiguous_names}

    def test_matching_is_exact_never_by_prefix(self) -> None:
        key = competitor_entity_key(None, None, FICTIONAL_ALIASES)

        assert key("Gulf Cables Company") == key("Gulf Cables") == "gulf cables"
        assert key("Gulf Cables & Wires") == "gulf cables & wires"
        assert key("Levant Battery") == key("LBMC") == TENANT.casefold()
        assert key("Levant Battery Trading") == "levant battery trading"
        assert key("LBM") == "lbm"

    def test_unlisted_names_behave_exactly_as_before(
        self, config_dir: Path, real: EntityAliasesConfig
    ) -> None:
        with_aliases = _config_key(config_dir, real)
        without = _config_key(config_dir, None)

        for name in ("Delta Cables", "KEZAD", "AD Ports", "Maersk", "Etihad Rail", "SABIC"):
            assert with_aliases(name) == without(name), name

    def test_a_story_opened_under_one_name_is_found_under_the_other(
        self, config_dir: Path, real: EntityAliasesConfig
    ) -> None:
        verdict = _verdict(SABIC_FID, VerificationDecision.NEW, stage="FID.")
        from daily_digest.models.story import StoryEvent

        story = StoryEvent(
            event_id="evt_01a0cd24-0000-7e00-8000-000000000002",
            canonical_title=SABIC_FID.headline,
            first_seen=verdict.verified_at,
            last_material_update=verdict.verified_at,
            current_status="ACTIVE",
            entities=SABIC_FID.entities,
            intelligence_domains=(ZONES,),
            event_type="TENANT_INVESTMENT",
            current_summary="FID taken.",
        )

        def reasons(key: EntityKey) -> tuple[MatchReason, ...]:
            found = shortlist_stories(SABIC_AN_FID, [story], entity_key=key)
            return found[0].reasons if found else ()

        assert MatchReason.SHARED_ENTITY not in reasons(_config_key(config_dir, None))
        assert MatchReason.SHARED_ENTITY in reasons(
            competitor_entity_key(
                load_competitors_config(config_dir),
                load_economic_zones_config(config_dir),
                real,
            )
        )

    def test_the_m55_shadow_shape_is_now_caught_within_a_run(
        self, config_dir: Path, real: EntityAliasesConfig, tmp_path: Path
    ) -> None:
        without, with_aliases = _config_key(config_dir, None), _config_key(config_dir, real)
        events = tuple(
            _verdict(c, VerificationDecision.NEW, stage="FID.") for c in (SABIC_FID, SABIC_AN_FID)
        )
        plans = tuple(plan_for(e) for e in events)

        # Before: two groups, no collision - two stories could be written.
        assert len(consolidate([SABIC_FID, SABIC_AN_FID], entity_key=without).groups) == 2
        assert find_create_collisions(plans, events, entity_key=without) == ()
        # After: one group, and even if kept apart the batch is refused.
        assert len(consolidate([SABIC_FID, SABIC_AN_FID], entity_key=with_aliases).groups) == 1
        (collision,) = find_create_collisions(plans, events, entity_key=with_aliases)
        assert "shared entity: sabic agri-nutrients company" in collision.reasons
        ledger = StoryLedger(tmp_path / "story_ledger.jsonl")
        with pytest.raises(CreateCollisionError):
            apply_plans(plans, events, ledger, entity_key=with_aliases)
        assert len(ledger) == 0

    def test_different_tenants_with_similar_names_stay_apart(self) -> None:
        key = competitor_entity_key(None, None, FICTIONAL_ALIASES)
        cables = _candidate(
            "Gulf Cables signs KEZAD lease for cable plant",
            "Gulf Cables",
            "KEZAD",
            on=date(2026, 9, 1),
        )
        wires = _candidate(
            "Gulf Cables & Wires signs KEZAD lease for cable plant",
            "Gulf Cables & Wires",
            "KEZAD",
            on=date(2026, 9, 1),
        )

        assert key("Gulf Cables") != key("Gulf Cables & Wires")
        assert len(consolidate([cables, wires], entity_key=key).groups) == 2

    def test_a_corporate_suffix_still_reads_as_the_same_company(self) -> None:
        # The extension rule needs a distinctive extra word; "Company" is not one.
        key = competitor_entity_key(None, None, None)
        short = _candidate(
            "Delta Cables signs KEZAD lease for high-voltage cable plant",
            "Delta Cables",
            "KEZAD",
            on=date(2026, 9, 15),
        )
        long = _candidate(
            "Delta Cables Company to build high-voltage cable plant in KEZAD",
            "Delta Cables Company",
            "KEZAD",
            on=date(2026, 9, 15),
        )

        assert len(consolidate([short, long], entity_key=key).groups) == 1


class TestAliasConfiguration:
    def test_no_known_name_belongs_to_another_registry(self, config_dir: Path) -> None:
        # Otherwise an earlier registry would silently win, or two registries
        # would disagree about one company.
        registries: tuple[Any, ...] = (
            load_competitors_config(config_dir),
            load_economic_zones_config(config_dir),
            load_carriers_config(config_dir),
            load_sources_config(config_dir),
        )
        for entity in load_entity_aliases_config(config_dir).entities:
            for name in entity.names():
                for registry in registries:
                    assert registry.find(name) is None, name

    def test_every_group_cites_its_evidence(self, config_dir: Path) -> None:
        for entity in load_entity_aliases_config(config_dir).entities:
            assert entity.evidence and all(u.startswith("https://") for u in entity.evidence)

    def _load(self, tmp_path: Path, **data: Any) -> EntityAliasesConfig:
        import yaml

        (tmp_path / "entity_aliases.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        return load_entity_aliases_config(tmp_path)

    def _entity(self, name: str, *aliases: str, **fields: Any) -> dict[str, Any]:
        return {
            "name": name,
            "aliases": list(aliases),
            "evidence": ["https://example.com/x"],
            "reason": "Test.",
        } | fields

    def test_an_ambiguous_alias_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="ambiguous: SABIC"):
            self._load(
                tmp_path,
                ambiguous_names=["SABIC"],
                entities=[self._entity("SABIC Agri-Nutrients Company", "SABIC")],
            )

    def test_an_alias_naming_two_companies_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not unique: GC"):
            self._load(
                tmp_path,
                entities=[self._entity("Gulf Cables", "GC"), self._entity("Gulf Cement", "GC")],
            )

    def test_a_case_variant_of_its_own_name_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not unique: Gulf Cables"):
            self._load(tmp_path, entities=[self._entity("Gulf Cables", "GULF CABLES")])

    def test_evidence_is_required_and_must_be_https(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="evidence"):
            self._load(tmp_path, entities=[self._entity("Gulf Cables", "GC", evidence=[])])
        with pytest.raises(ConfigError, match="https://"):
            self._load(
                tmp_path,
                entities=[self._entity("Gulf Cables", "GC", evidence=["http://example.com"])],
            )

    def test_an_alias_is_required(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="aliases"):
            self._load(tmp_path, entities=[self._entity("Gulf Cables")])

    def test_an_empty_file_of_groups_is_allowed(self, tmp_path: Path) -> None:
        assert self._load(tmp_path, entities=[]).find("anything") is None


# --- existing behaviour does not move ------------------------------------------

ALL_VERIFICATION_FIXTURES = (
    "evals/cases/shipping_verification_v2.jsonl",
    "evals/cases/government_regulation_verification_v1.jsonl",
    "evals/cases/competitors_infrastructure_verification_v1.jsonl",
    "evals/cases/trade_corridors_verification_v1.jsonl",
    "evals/cases/economic_zones_verification_v1.jsonl",
)


@pytest.mark.parametrize("fixture", ALL_VERIFICATION_FIXTURES)
def test_every_frozen_shortlist_is_identical_with_known_aliases(
    repo_root: Path, config_dir: Path, fixture: str
) -> None:
    competitors = load_competitors_config(config_dir)
    zones = load_economic_zones_config(config_dir)
    aliases = load_entity_aliases_config(config_dir)
    for case in load_verification_cases(repo_root / fixture):
        before = case.packet(entity_key=competitor_entity_key(competitors, zones))
        after = case.packet(entity_key=competitor_entity_key(competitors, zones, aliases))
        assert after.shortlist == before.shortlist, case.case_id


class TestLifecycleFixture:
    """The frozen fixture the verifier is scored on live (labelled before any run)."""

    FIXTURE = "evals/cases/economic_zones_tenant_lifecycle_v1.jsonl"

    @pytest.fixture
    def cases(self, repo_root: Path) -> tuple[Any, ...]:
        return load_verification_cases(repo_root / self.FIXTURE)

    @pytest.fixture
    def production_key(self, config_dir: Path) -> EntityKey:
        return competitor_entity_key(
            load_competitors_config(config_dir),
            load_economic_zones_config(config_dir),
            load_entity_aliases_config(config_dir),
        )

    def test_every_later_stage_updates_the_one_project_story(self, cases: tuple[Any, ...]) -> None:
        stages = [c for c in cases if c.category.startswith("lifecycle_")]

        assert [c.category for c in stages] == [
            "lifecycle_construction_start",
            "lifecycle_material_completion",
            "lifecycle_operations_start",
            "lifecycle_later_expansion",
        ]
        assert {c.expected_matched_story_id for c in stages} == {stages[0].stories[0].event_id}
        assert {c.expected_decision for c in stages} == {VerificationDecision.UPDATE}
        # Each stage sees the history so far: one more milestone each time.
        assert [len(c.stories[0].milestones) for c in stages] == [1, 2, 3, 4]

    def test_the_other_projects_are_new_and_always_in_front_of_the_verifier(
        self, cases: tuple[Any, ...], production_key: EntityKey
    ) -> None:
        for case in cases:
            shortlisted = case.packet(entity_key=production_key).shortlist_ids
            if case.expected_matched_story_id is not None:
                assert case.expected_matched_story_id in shortlisted, case.case_id
            if case.category.startswith("same_tenant"):
                assert case.expected_decision is VerificationDecision.NEW
                # The tenant's other project is the trap in front of it.
                assert shortlisted, case.case_id

    def test_the_recycling_story_outranks_the_project_at_later_stages(
        self, cases: tuple[Any, ...], production_key: EntityKey
    ) -> None:
        # Deliberately hard: only the verifier's reading of the project decides.
        completion = next(c for c in cases if c.category == "lifecycle_material_completion")
        ranked = completion.packet(entity_key=production_key).shortlist_ids

        assert ranked.index(completion.expected_matched_story_id) > 0

    def test_the_alias_case_shares_an_entity_only_through_the_known_alias(
        self, cases: tuple[Any, ...], config_dir: Path, production_key: EntityKey
    ) -> None:
        case = next(c for c in cases if c.category == "known_alias_duplicate_coverage")
        without = competitor_entity_key(
            load_competitors_config(config_dir), load_economic_zones_config(config_dir)
        )

        def reasons(key: EntityKey) -> tuple[MatchReason, ...]:
            return next(
                m.reasons
                for m in case.packet(entity_key=key).shortlist
                if m.story.event_id == case.expected_matched_story_id
            )

        assert MatchReason.SHARED_ENTITY not in reasons(without)
        assert MatchReason.SHARED_ENTITY in reasons(production_key)
