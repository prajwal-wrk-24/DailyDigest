"""Macroeconomic & Trade Releases through the shared pipeline (Milestone 5.7).

Extraction assembles typed release facts from configured ids, and refuses a
reading that does not fit the registry. The shortlist, validation,
consolidation, CREATE preflight and mutation planning then treat one indicator
and reference period as one story (ADR-0024): stages attach to it, the next
period is a different story, and duplicate media coverage is one release.
Every other domain sees exactly what it saw before.
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest

from daily_digest.config import (
    load_economic_indicators_config,
    load_event_types_config,
    load_monitoring_domains_config,
    load_sources_config,
)
from daily_digest.config.schema import CorridorsConfig, EconomicIndicatorsConfig
from daily_digest.extraction.context import build_input, indicator_context
from daily_digest.extraction.evaluation import (
    CaseOutcome,
    ExpectedRelease,
    LabelledCase,
    case_rows,
    load_cases,
    score,
)
from daily_digest.extraction.extractor import CandidateExtractor, ExtractionAssemblyError
from daily_digest.extraction.routing import load_routing_cases
from daily_digest.extraction.schema import schema_for_release
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import (
    BusinessLine,
    IntelligenceDomain,
    MonitoringDomain,
    ReleaseKind,
    SourceTier,
    SourceType,
    VerificationDecision,
)
from daily_digest.models.events import CandidateEvent
from daily_digest.models.extraction import ExtractionDecision
from daily_digest.models.release import IndicatorRelease
from daily_digest.models.verification import MatchReason, MutationAction
from daily_digest.verification import context as verification_context
from daily_digest.verification.consolidation import consolidate
from daily_digest.verification.evaluation import load_verification_cases
from daily_digest.verification.evidence import build_verification_queries
from daily_digest.verification.mutations import apply_plans, plan_for
from daily_digest.verification.preflight import (
    CreateCollisionError,
    find_create_collisions,
    is_hard_collision,
)
from daily_digest.verification.schema import VerificationOutcome
from daily_digest.verification.shortlist import shortlist_stories
from daily_digest.verification.validation import semantic_conflicts
from daily_digest.verification.verifier import SemanticValidationError
from tests.factories import make_candidate, make_milestone, make_source, make_story, make_verified
from tests.factories_extraction import make_search_result
from tests.factories_openai import mock_model_provider, openai_output_text, openai_response
from tests.factories_search import json_response
from tests.factories_verification import (
    make_materiality,
    make_packet,
    mock_sol_provider,
    verification_outcome,
)

MT = MonitoringDomain.MACROECONOMICS_TRADE
MACRO = IntelligenceDomain.MACROECONOMICS_TRADE
NOW = datetime(2026, 9, 25, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def indicators(config_dir: Path) -> EconomicIndicatorsConfig:
    return load_economic_indicators_config(config_dir)


def release(**overrides: Any) -> IndicatorRelease:
    fields: dict[str, Any] = {
        "indicator_id": "saudi-cpi",
        "reference_period": "2026-08",
        "kind": ReleaseKind.ACTUAL,
        "issuer_id": "gastat",
        "figures": [{"measure": "inflation-yoy-pct", "value": 1.8}],
    }
    return IndicatorRelease.model_validate(fields | overrides)


def release_candidate(**overrides: Any) -> CandidateEvent:
    rel = overrides.pop("release", release())
    fields: dict[str, Any] = {
        "headline": "Saudi inflation holds at 1.8% in August",
        "summary": "GASTAT reported annual CPI inflation of 1.8% in August 2026.",
        "possible_event_date": date(2026, 9, 15),
        "entities": ("General Authority for Statistics",),
        "countries": ("Saudi Arabia",),
        "intelligence_domain": MACRO,
        "event_type": f"INDICATOR_{rel.kind}",
        "corridors": (),
        "release": rel,
    }
    return make_candidate(**(fields | overrides))


def release_story(rel: IndicatorRelease | None = None, **overrides: Any) -> Any:
    rel = rel or release()
    fields: dict[str, Any] = {
        "canonical_title": "Saudi inflation holds at 1.8% in August 2026",
        "event_date": date(2026, 9, 15),
        "entities": ("General Authority for Statistics",),
        "geographies": ("Saudi Arabia",),
        "intelligence_domains": (MACRO,),
        "event_type": f"INDICATOR_{rel.kind}",
        "corridors": (),
        "release_identity": rel.identity,
        "milestones": (make_milestone(release=rel),),
    }
    return make_story(**(fields | overrides))


# --- extraction ------------------------------------------------------------------


def _outcome(**release_overrides: Any) -> dict[str, Any]:
    reading: dict[str, Any] = {
        "indicator": "saudi-cpi",
        "issuer": "gastat",
        "reference_period": "2026-08",
        "figures": [
            {
                "measure": "inflation-yoy-pct",
                "value": 1.8,
                "previous_value": 1.8,
                "previous_period": "2026-07",
            }
        ],
    }
    return {
        "is_candidate": True,
        "headline": "GASTAT: Saudi inflation 1.8% in August 2026",
        "summary": "Annual CPI inflation was 1.8% in August 2026, unchanged from July.",
        "possible_event_date": "2026-09-15",
        "entities": ["General Authority for Statistics"],
        "countries": ["Saudi Arabia"],
        "business_lines": ["CROSS_BUSINESS"],
        "event_type": "INDICATOR_ACTUAL",
        "corridors": [],
        "reason_for_candidate": "A new CPI release.",
        "release": (reading | release_overrides) if release_overrides.get("_keep", True) else None,
    }


def _response(payload: dict[str, Any]) -> httpx.Response:
    payload.pop("_keep", None)
    if isinstance(payload.get("release"), dict):
        payload["release"].pop("_keep", None)
    return json_response(openai_response(output=[openai_output_text(payload)]))


def _extractor(
    config_dir: Path, repo_root: Path, *responses: httpx.Response, with_registry: bool = True
) -> tuple[CandidateExtractor, list[httpx.Request]]:
    provider, requests = mock_model_provider(*responses)
    profile = load_monitoring_domains_config(config_dir).get(MT)
    registry = load_economic_indicators_config(config_dir)
    return (
        CandidateExtractor(
            provider,
            profile=profile,
            event_types=load_event_types_config(config_dir),
            corridors=CorridorsConfig.model_validate(
                {"corridors": [{"name": "Red Sea-Suez", "reason": "x", "monitored_by": [MT]}]}
            ),
            sources=load_sources_config(config_dir),
            prompts_dir=repo_root / "prompts",
            indicators=profile.indicators_for(registry) if with_registry else None,
        ),
        requests,
    )


class TestExtraction:
    def test_a_release_is_assembled_from_configured_ids(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, requests = _extractor(config_dir, repo_root, _response(_outcome()))

        decision, _ = extractor.extract_one(
            make_search_result(url="https://www.stats.gov.sa/en/w/cpi-august-2026")
        )

        candidate = decision.candidate
        assert candidate is not None and candidate.release is not None
        assert candidate.release.kind is ReleaseKind.ACTUAL
        assert candidate.release.identity.key == "saudi-cpi|2026-08"
        assert candidate.release.figures[0].previous_period == "2026-07"
        assert candidate.intelligence_domain is MACRO
        # The issuer's own page is first-party, as a configured issuer classifies it.
        assert (candidate.sources[0].tier, candidate.sources[0].source_type) == (
            SourceTier.TIER_1,
            SourceType.GOVERNMENT,
        )
        body = json.loads(requests[0].content)
        schema = body["text"]["format"]["schema"]
        assert "saudi-cpi" in schema["$defs"]["ReleaseOutcome"]["properties"]["indicator"]["enum"]
        assert "Configured indicators" in body["input"]

    @pytest.mark.parametrize(
        ("overrides", "event_type", "message"),
        [
            ({"issuer": "imf"}, "INDICATOR_ACTUAL", "issuer 'imf' is not configured for saudi-cpi"),
            ({}, "INDICATOR_FORECAST", "saudi-cpi has no FORECAST stage"),
            ({"reference_period": "2026-Q3"}, "INDICATOR_ACTUAL", "not published by quarter"),
            ({"reference_period": "August 2026"}, "INDICATOR_ACTUAL", "is not valid"),
            (
                {
                    "figures": [
                        {
                            "measure": "headline-index",
                            "value": 55.0,
                            "previous_value": None,
                            "previous_period": None,
                        }
                    ]
                },
                "INDICATOR_ACTUAL",
                "measure 'headline-index' is not configured for saudi-cpi",
            ),
            ({"indicator": "qatar-cpi"}, "INDICATOR_ACTUAL", "'qatar-cpi' is not configured"),
        ],
    )
    def test_a_reading_that_does_not_fit_the_registry_fails(
        self,
        config_dir: Path,
        repo_root: Path,
        overrides: dict[str, Any],
        event_type: str,
        message: str,
    ) -> None:
        payload = _outcome(**overrides)
        payload["event_type"] = event_type
        extractor, _ = _extractor(config_dir, repo_root, _response(payload))

        with pytest.raises(ExtractionAssemblyError, match=message):
            extractor.extract_one(make_search_result())

    def test_a_candidate_without_release_facts_fails(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        extractor, _ = _extractor(config_dir, repo_root, _response(_outcome(_keep=False)))

        with pytest.raises(ExtractionAssemblyError, match="needs its release facts"):
            extractor.extract_one(make_search_result())

    @pytest.mark.parametrize("previous_period", ["July 2026", "2025", "2026-09"])
    def test_an_unusable_previous_period_is_unknown_and_the_value_kept(
        self, config_dir: Path, repo_root: Path, previous_period: str
    ) -> None:
        figure = {
            "measure": "inflation-yoy-pct",
            "value": 1.8,
            "previous_value": 1.7,
            "previous_period": previous_period,
        }
        extractor, _ = _extractor(config_dir, repo_root, _response(_outcome(figures=[figure])))

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.candidate is not None and decision.candidate.release is not None
        (kept,) = decision.candidate.release.figures
        assert (kept.previous_value, kept.previous_period) == (1.7, None)

    def test_a_non_candidate_needs_no_release(self, config_dir: Path, repo_root: Path) -> None:
        payload = {k: None for k in _outcome()} | {
            "is_candidate": False,
            "entities": [],
            "countries": [],
            "business_lines": [],
            "corridors": [],
        }
        extractor, _ = _extractor(config_dir, repo_root, _response(payload))

        decision, _ = extractor.extract_one(make_search_result())

        assert decision == ExtractionDecision(query_id=decision.query_id, is_candidate=False)

    def test_without_the_registry_the_plain_schema_is_used(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        payload = _outcome()
        del payload["release"]
        extractor, requests = _extractor(
            config_dir, repo_root, _response(payload), with_registry=False
        )

        decision, _ = extractor.extract_one(make_search_result())

        assert decision.candidate is not None and decision.candidate.release is None
        body = json.loads(requests[0].content)
        assert "release" not in body["text"]["format"]["schema"]["properties"]
        assert "Configured indicators" not in body["input"]

    def test_schema_for_release_requires_every_vocabulary(self) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            schema_for_release(("A",), indicator_ids=(), issuer_ids=("x",), measure_ids=("y",))

    def test_the_context_lists_indicators_issuers_and_period_formats(
        self, indicators: EconomicIndicatorsConfig
    ) -> None:
        text = indicator_context(indicators)

        assert "- dubai-gdp: Dubai GDP" in text
        assert "(emirate)" in text and "(regional)" in text
        assert "- gastat: General Authority for Statistics, GASTAT" in text
        assert "2026-9M (first nine months)" in text

    def test_other_domains_input_is_unchanged(self, config_dir: Path) -> None:
        kwargs: dict[str, Any] = {
            "query": None,
            "event_types": load_event_types_config(config_dir),
            "corridors": CorridorsConfig.model_validate(
                {"corridors": [{"name": "Red Sea-Suez", "reason": "x", "monitored_by": [MT]}]}
            ),
            "priority_geographies": ("GCC",),
        }
        result = make_search_result()

        assert build_input(result, **kwargs) == build_input(result, indicators=None, **kwargs)


# --- extraction evaluation ----------------------------------------------------------


def _case(expected_release: ExpectedRelease | None, **overrides: Any) -> LabelledCase:
    fields: dict[str, Any] = {
        "case_id": "c",
        "category": "cpi_release",
        "search_result": make_search_result(),
        "expected_is_candidate": True,
        "expected_event_type": "INDICATOR_ACTUAL",
        "expected_entities": (),
        "expected_event_date": date(2026, 9, 15),
        "expected_release": expected_release,
    }
    return LabelledCase(**(fields | overrides))


def _decided(candidate: CandidateEvent | None) -> ExtractionDecision:
    return ExtractionDecision(query_id="q", is_candidate=candidate is not None, candidate=candidate)


class TestExtractionEvaluation:
    def test_release_gates_count_kind_indicator_period_and_issuer(self) -> None:
        expected = ExpectedRelease(
            indicator="saudi-cpi", reference_period="2026-08", issuer="gastat", previous_stated=True
        )
        right = release_candidate()
        wrong_period = release_candidate(release=release(reference_period="2026-07"))
        outcomes = (
            CaseOutcome(case=_case(expected), decision=_decided(right)),
            CaseOutcome(case=_case(expected), decision=_decided(wrong_period)),
        )

        report = score(outcomes)

        assert (report.release_checkable, report.release_kind_correct) == (2, 2)
        assert (report.indicator_correct, report.period_correct) == (2, 1)
        assert (report.issuer_checkable, report.issuer_correct) == (2, 2)
        assert report.period_accuracy == 0.5
        assert not report.release_gates_passed()
        payload = report.as_dict()
        assert payload["release"]["reference_period_accuracy"]["status"] == "FAIL"
        assert payload["release"]["issuer_accuracy"]["rate"] == 1.0

    def test_a_previous_value_the_result_never_stated_is_invented(self) -> None:
        expected = ExpectedRelease(indicator="saudi-cpi", reference_period="2026-08")
        invented = release_candidate(
            release=release(
                figures=[{"measure": "inflation-yoy-pct", "value": 1.8, "previous_value": 1.7}]
            )
        )

        report = score((CaseOutcome(case=_case(expected), decision=_decided(invented)),))

        assert report.invented_previous == 1
        assert report.issuer_checkable == 0 and report.issuer_accuracy is None
        assert not report.release_gates_passed()

    def test_a_candidate_without_release_facts_is_wrong_on_all_of_them(self) -> None:
        expected = ExpectedRelease(
            indicator="saudi-cpi", reference_period="2026-08", issuer="gastat"
        )
        bare = make_candidate(event_type="INDICATOR_ACTUAL", intelligence_domain=MACRO)

        report = score((CaseOutcome(case=_case(expected), decision=_decided(bare)),))

        assert (report.release_checkable, report.indicator_correct, report.period_correct) == (
            1,
            0,
            0,
        )
        assert (report.issuer_checkable, report.issuer_correct) == (1, 0)

    def test_fixtures_without_release_labels_report_no_release_section(self) -> None:
        report = score((CaseOutcome(case=_case(None), decision=_decided(make_candidate())),))

        assert report.release_gates() == {}
        assert report.release_gates_passed()
        assert "release" not in report.as_dict()
        assert (
            "release"
            not in case_rows((CaseOutcome(case=_case(None), decision=_decided(make_candidate())),))[
                0
            ]
        )

    def test_case_rows_carry_the_release_for_diagnosis(self) -> None:
        expected = ExpectedRelease(indicator="saudi-cpi", reference_period="2026-08")
        rows = case_rows(
            (
                CaseOutcome(case=_case(expected), decision=_decided(release_candidate())),
                CaseOutcome(case=_case(expected), decision=None, failure_stage="schema"),
            )
        )

        assert rows[0]["expected_release"]["indicator"] == "saudi-cpi"
        assert rows[0]["release"]["issuer_id"] == "gastat"
        assert rows[1]["release"] is None

    def test_the_frozen_fixtures_load(self, repo_root: Path) -> None:
        cases = load_cases(repo_root / "evals/cases/macro_trade_extraction_v1.jsonl")
        routing = load_routing_cases(repo_root / "evals/cases/macro_trade_routing_v1.jsonl")

        assert len(cases) == 30
        assert sum(c.expected_is_candidate for c in cases) == 22
        assert all(c.expected_release is not None for c in cases if c.expected_is_candidate)
        assert {c.expected_event_type for c in cases if c.expected_is_candidate} == {
            "INDICATOR_FORECAST",
            "INDICATOR_ESTIMATE",
            "INDICATOR_ACTUAL",
            "INDICATOR_REVISION",
        }
        assert len(routing) == 8
        assert sum(len(c.expected) for c in routing) == 18
        assert {c.owner for c in routing} == {
            MT,
            MonitoringDomain.GOVERNMENT_REGULATION,
            MonitoringDomain.ECONOMIC_ZONES_INDUSTRIAL_CITIES,
            MonitoringDomain.LOGISTICS,
            MonitoringDomain.TRADE_CORRIDORS,
        }


# --- shortlist and validation ---------------------------------------------------------


class TestShortlist:
    def test_the_same_release_is_offered_first(self) -> None:
        same = release_story()
        noisy = make_story(
            entities=("General Authority for Statistics",),
            geographies=("Saudi Arabia",),
            event_type="INDICATOR_ACTUAL",
            canonical_title="Saudi inflation August housing rents",
            event_date=date(2026, 9, 15),
        )

        matches = shortlist_stories(release_candidate(), (noisy, same))

        assert matches[0].event_id == same.event_id
        assert MatchReason.SAME_RELEASE in matches[0].reasons
        assert MatchReason.SAME_RELEASE not in matches[1].reasons

    @pytest.mark.parametrize(
        "other",
        [
            {"reference_period": "2026-07"},
            {"indicator_id": "saudi-industrial-production"},
        ],
    )
    def test_another_indicator_or_period_is_never_offered(self, other: dict[str, Any]) -> None:
        story = release_story(release(**other))

        assert shortlist_stories(release_candidate(), (story,)) == ()

    def test_a_release_candidate_is_still_compared_with_non_release_stories(self) -> None:
        policy = make_story(entities=("General Authority for Statistics",))

        (match,) = shortlist_stories(release_candidate(), (policy,))

        assert MatchReason.SAME_RELEASE not in match.reasons

    def test_a_non_release_candidate_is_compared_with_release_stories_as_before(self) -> None:
        story = release_story()
        candidate = make_candidate(entities=("General Authority for Statistics",))

        (match,) = shortlist_stories(candidate, (story,))

        assert match.reasons == (MatchReason.SHARED_ENTITY,)

    def test_the_packet_names_its_same_release_stories(self) -> None:
        story = release_story()
        other = make_story()
        packet = make_packet(
            candidate=release_candidate(),
            shortlist=(story,),
            reasons=(MatchReason.SAME_RELEASE,),
        )
        plain = make_packet(shortlist=(other,))

        assert packet.release_story_ids == (story.event_id,)
        assert plain.release_story_ids is None


def _verdict(**overrides: Any) -> VerificationOutcome:
    return VerificationOutcome.model_validate(verification_outcome(**overrides))


class TestReleaseValidation:
    def test_a_release_may_not_open_a_second_story(self) -> None:
        conflicts = semantic_conflicts(
            _verdict(), shortlist_ids=("evt_a",), release_story_ids=("evt_a",)
        )

        assert any("already tracks this indicator and reference period" in c for c in conflicts)

    def test_a_tracked_monitor_would_open_one_too(self) -> None:
        conflicts = semantic_conflicts(
            _verdict(decision="MONITOR", report_eligible=False),
            shortlist_ids=("evt_a",),
            release_story_ids=("evt_a",),
        )

        assert len(conflicts) == 1

    def test_a_release_matches_only_its_own_story(self) -> None:
        conflicts = semantic_conflicts(
            _verdict(decision="UPDATE", matched_story_id="evt_b"),
            shortlist_ids=("evt_a", "evt_b"),
            release_story_ids=("evt_a",),
        )

        assert conflicts == (
            "matched_story_id 'evt_b' is not a story of this release's indicator and reference "
            "period; an indicator release belongs only to the story of its own indicator and "
            "period.",
        )

    @pytest.mark.parametrize(
        ("overrides", "release_ids"),
        [
            ({"decision": "UPDATE", "matched_story_id": "evt_a"}, ("evt_a",)),
            ({}, ()),
            ({"decision": "STALE", "report_eligible": False, "should_track": False}, ("evt_a",)),
        ],
    )
    def test_coherent_release_verdicts_pass(
        self, overrides: dict[str, Any], release_ids: tuple[str, ...]
    ) -> None:
        assert (
            semantic_conflicts(
                _verdict(**overrides), shortlist_ids=release_ids, release_story_ids=release_ids
            )
            == ()
        )

    def test_the_verifier_enforces_it(self, repo_root: Path) -> None:
        story = release_story()
        packet = make_packet(
            candidate=release_candidate(), shortlist=(story,), reasons=(MatchReason.SAME_RELEASE,)
        )
        wrong = json_response(openai_response(output=[openai_output_text(verification_outcome())]))
        provider, requests = mock_sol_provider(wrong, wrong)
        verifier = _verifier(provider, repo_root)

        with pytest.raises(SemanticValidationError, match="already tracks"):
            verifier.verify_one(packet)
        assert len(requests) == 2


def _verifier(provider: Any, repo_root: Path) -> Any:
    from daily_digest.verification.verifier import CandidateVerifier

    return CandidateVerifier(
        provider,
        event_types=load_event_types_config(repo_root / "config"),
        guidance=make_materiality(),
        domain_label="Macroeconomic & Trade Releases",
        prompts_dir=repo_root / "prompts",
    )


class TestVerifierContext:
    def test_the_candidate_and_stories_show_their_release(self, config_dir: Path) -> None:
        stage = release(
            figures=[
                {
                    "measure": "inflation-yoy-pct",
                    "value": 1.8,
                    "previous_value": 1.8,
                    "previous_period": "2026-07",
                },
                {"measure": "inflation-mom-pct", "value": 0.2, "previous_value": 0.1},
            ]
        )
        story = release_story(stage)
        packet = make_packet(
            candidate=release_candidate(release=stage),
            shortlist=(story,),
            reasons=(MatchReason.SAME_RELEASE,),
        )

        text = verification_context.build_input(
            packet,
            event_types=load_event_types_config(config_dir),
            guidance=make_materiality(),
            domain_label="Macroeconomic & Trade Releases",
        )

        assert (
            "Indicator release: saudi-cpi | reference period 2026-08 | stage ACTUAL | "
            "issuer gastat | figures: inflation-yoy-pct = 1.8 (previous 1.8 for 2026-07); "
            "inflation-mom-pct = 0.2 (previous 0.1)"
        ) in text
        assert "  release: saudi-cpi | reference period 2026-08" in text
        assert "[ACTUAL by gastat: inflation-yoy-pct = 1.8" in text
        assert "shortlisted_because: SAME_RELEASE" in text

    def test_a_release_without_figures_says_so(self, config_dir: Path) -> None:
        packet = make_packet(candidate=release_candidate(release=release(figures=[])))

        text = verification_context.build_input(
            packet,
            event_types=load_event_types_config(config_dir),
            guidance=make_materiality(),
            domain_label="Macroeconomic & Trade Releases",
        )

        assert "figures: none stated" in text


# --- consolidation and the CREATE preflight --------------------------------------------


def _coverage(publisher: str, url: str, entities: tuple[str, ...], **overrides: Any) -> Any:
    return release_candidate(
        headline=f"{publisher}: Saudi inflation 1.8% in August",
        entities=entities,
        sources=(make_source(url=url, publisher=publisher),),
        **overrides,
    )


class TestConsolidation:
    def test_an_official_release_and_its_coverage_are_one_development(self) -> None:
        official = _coverage("GASTAT", "https://www.stats.gov.sa/en/w/cpi-august-2026", ("GASTAT",))
        wire = _coverage(
            "Reuters",
            "https://www.example-wire.com/saudi-inflation-august",
            ("General Authority for Statistics", "Saudi Arabia"),
        )
        paper = _coverage(
            "The National",
            "https://www.example-national.com/saudi-cpi",
            ("Saudi statistics authority",),
            possible_event_date=None,
        )

        result = consolidate((official, wire, paper))

        assert len(result.groups) == 1
        reasons = {r for m in result.groups[0].members for r in m.grouped_because}
        assert {
            "same event type: INDICATOR_ACTUAL",
            "same release: saudi-cpi|2026-08",
            "same issuer: gastat",
        } <= reasons

    @pytest.mark.parametrize(
        "other",
        [
            {"release": release(issuer_id="imf")},
            {"release": release(reference_period="2026-07")},
            {"release": release(indicator_id="saudi-industrial-production")},
            {"possible_event_date": date(2026, 8, 15)},
        ],
    )
    def test_another_issuer_period_indicator_or_date_stays_apart(
        self, other: dict[str, Any]
    ) -> None:
        overrides = dict(other)
        if "release" in overrides:
            overrides["event_type"] = f"INDICATOR_{overrides['release'].kind}"
        result = consolidate((release_candidate(), release_candidate(**overrides)))

        assert len(result.groups) == 2

    def test_a_different_stage_is_only_a_type_disagreement(self) -> None:
        forecast = release_candidate(release=release(kind=ReleaseKind.FORECAST))

        result = consolidate((release_candidate(), forecast))

        assert len(result.groups) == 2
        assert len(result.event_type_disagreements) == 1

    @staticmethod
    def _fcsc_h1_gdp_candidates() -> tuple[CandidateEvent, CandidateEvent, CandidateEvent]:
        """The three extracted candidates of the FCSC H1 2026 GDP release.

        Copied from `candidates.jsonl` of run_01a124c0-bd90-704c-b155-f0ef1e719945
        (shadow-daily-2026-10-10, `shadow-state` branch): ids, headlines, summaries,
        dates, tiers, source types and release facts as extracted."""
        common: dict[str, Any] = {
            "publication_date": date(2026, 10, 9),
            "entities": ("Federal Competitiveness and Statistics Centre",),
            "countries": ("United Arab Emirates",),
            "business_lines": (BusinessLine.CROSS_BUSINESS,),
            "corridors": (),
        }
        fcsc = {"indicator_id": "uae-gdp", "reference_period": "2026-H1", "issuer_id": "fcsc"}

        def source(url: str, title: str, publisher: str, tier: SourceTier) -> Any:
            return make_source(
                url=url,
                title=title,
                publisher=publisher,
                publication_date=date(2026, 10, 9),
                tier=tier,
                source_type=SourceType.NEWS_MEDIA
                if tier is SourceTier.TIER_2
                else SourceType.OTHER,
            )

        gulf_news = release_candidate(
            **common,
            candidate_id="cnd_01a124c2-68f5-7057-a4a9-38e5dcd4e598",
            headline="FCSC UAE GDP: real GDP reached AED 961.9bn in H1 2026, up 0.4% year on year",
            summary=(
                "UAE real GDP at constant prices was AED 961.9bn in the first half of 2026, "
                "recording 0.4% growth compared with the same period in 2025."
            ),
            possible_event_date=None,
            reason_for_candidate=(
                "This result reports the UAE GDP actual for H1 2026 from the Federal "
                "Competitiveness and Statistics Centre."
            ),
            release=release(
                **fcsc,
                kind=ReleaseKind.ACTUAL,
                figures=[
                    {"measure": "real-gdp-aed-bn", "value": 961.9},
                    {"measure": "real-growth-yoy-pct", "value": 0.4},
                ],
            ),
            sources=(
                source(
                    "https://gulfnews.com/business/economy/uae-economy-reaches-dh9619-billion-in-first-half-of-2026-growing-04-1.500704442",
                    "UAE economy hits Dh961.9bn as non-oil sectors account for nearly 80% of GDP",
                    "Gulf News",
                    SourceTier.TIER_2,
                ),
            ),
        )
        emirates247 = release_candidate(
            **(common | {"entities": ("FCSC", "Emirates 24|7")}),
            candidate_id="cnd_01a124c2-8553-7274-aba4-b2f44fe21de3",
            headline=(
                "FCSC actual: UAE real GDP reached AED 961.9 billion in H1 2026, "
                "up 0.4% year on year"
            ),
            summary=(
                "FCSC reports real UAE GDP of AED 961.9 billion in H1 2026, up 0.4% year on year, "
                "with non-oil GDP growing 1.8%."
            ),
            reason_for_candidate="This result reports FCSC's official UAE GDP figures for H1 2026.",
            possible_event_date=None,
            release=release(
                **fcsc,
                kind=ReleaseKind.ACTUAL,
                figures=[
                    {"measure": "real-gdp-aed-bn", "value": 961.9},
                    {"measure": "real-growth-yoy-pct", "value": 0.4},
                    {"measure": "non-oil-real-growth-yoy-pct", "value": 1.8},
                ],
            ),
            sources=(
                source(
                    "https://www.emirates247.com/business/uae-gdp-hits-aed9619bn-in-h1-2026-as-non-oil-economy-grows-18-fcsc-says/6543",
                    (
                        "UAE GDP hits AED961.9bn in H1 2026 as non-oil economy grows 1.8%, "
                        "FCSC says - Emirates 24|7"
                    ),
                    "Emirates 24|7",
                    SourceTier.TIER_3,
                ),
            ),
        )
        peninsula = release_candidate(
            **common,
            candidate_id="cnd_01a124c2-d2f6-7221-893c-10ed05a1740a",
            headline="FCSC preliminary estimate: UAE real GDP grew 0.4% year on year in H1 2026",
            summary=(
                "Preliminary data reported UAE real GDP growth of 0.4% year on year in H1 2026. "
                "The result\u2019s title also states that GDP contracted 2.1% in Q2 2026."
            ),
            possible_event_date=date(2026, 10, 9),
            reason_for_candidate=(
                "This result reports a preliminary estimate of UAE GDP from the Federal "
                "Competitiveness and Statistics Centre."
            ),
            release=release(
                **fcsc,
                kind=ReleaseKind.ESTIMATE,
                figures=[{"measure": "real-growth-yoy-pct", "value": 0.4}],
            ),
            sources=(
                source(
                    "http://thepeninsulaqatar.com/article/09/10/2026/uae-economy-grows-04-pct-in-h1-2026-contracts-21-pct-in-q2",
                    (
                        "UAE economy grows 0.4 pct in H1 2026, contracts 2.1 pct in Q2 "
                        "| The Peninsula Qatar"
                    ),
                    "The Peninsula Qatar",
                    SourceTier.TIER_3,
                ),
            ),
        )
        return gulf_news, emirates247, peninsula

    def test_m9b_fcsc_h1_gdp_estimate_and_actual_coverage_is_one_development(self) -> None:
        """Regression: shadow-daily-2026-10-10 was BLOCKED by a hard CREATE collision.

        Uses the original extracted candidates (see `_fcsc_h1_gdp_candidates`). Before
        the fix, the ESTIMATE kept The Peninsula apart from the two ACTUAL reports."""
        gulf_news, emirates247, peninsula = self._fcsc_h1_gdp_candidates()

        for candidates in (
            (gulf_news, emirates247, peninsula),
            (peninsula, gulf_news, emirates247),
        ):
            result = consolidate(candidates)

            (group,) = result.groups
            assert result.event_type_disagreements == ()
            assert {m.candidate_id for m in group.members} == {c.candidate_id for c in candidates}
            assert {s.publisher for s in group.representative.sources} == {
                "Gulf News",
                "Emirates 24|7",
                "The Peninsula Qatar",
            }
            # The strongest source with the fullest facts leads, never the bare estimate.
            assert group.representative.candidate_id == gulf_news.candidate_id
            assert group.representative.release is not None
            assert group.representative.release.kind is ReleaseKind.ACTUAL
            assert group.representative.release.figure("real-gdp-aed-bn") is not None
            verified = make_verified(
                candidate=group.representative,
                decision=VerificationDecision.NEW,
                should_track=True,
                report_eligible=True,
            )
            assert find_create_collisions((plan_for(verified),), (verified,)) == ()

    def test_the_fuller_release_leads_when_source_tiers_are_equal(self) -> None:
        """With equal tiers, the estimate (which has a known event date) must not win
        over the ACTUAL that carries the AED figure."""
        gulf_news, _, peninsula = self._fcsc_h1_gdp_candidates()
        same_tier = peninsula.model_copy(
            update={
                "sources": (peninsula.sources[0].model_copy(update={"tier": SourceTier.TIER_2}),)
            }
        )

        (group,) = consolidate((same_tier, gulf_news)).groups

        assert group.representative.candidate_id == gulf_news.candidate_id

    @staticmethod
    def _stage_pair(
        kind: ReleaseKind,
        figures: list[dict[str, Any]],
        *,
        published: date | None = date(2026, 10, 9),
        issuer: str = "fcsc",
    ) -> tuple[CandidateEvent, CandidateEvent]:
        base = {"indicator_id": "uae-gdp", "reference_period": "2026-H1"}
        actual = release_candidate(
            publication_date=date(2026, 10, 9),
            release=release(
                **base,
                kind=ReleaseKind.ACTUAL,
                issuer_id="fcsc",
                figures=[{"measure": "real-growth-yoy-pct", "value": 0.4}],
            ),
        )
        other = release_candidate(
            publication_date=published,
            release=release(**base, kind=kind, issuer_id=issuer, figures=figures),
        )
        return actual, other

    @pytest.mark.parametrize(
        ("kind", "figures", "published", "issuer", "grouped"),
        [
            (ReleaseKind.ESTIMATE, [("real-growth-yoy-pct", 0.4)], date(2026, 10, 9), "fcsc", True),
            (
                ReleaseKind.ESTIMATE,
                [("real-growth-yoy-pct", 0.4)],
                date(2026, 10, 10),
                "fcsc",
                True,
            ),
            # An extra, unshared measure does not disturb a shared, equal one.
            (
                ReleaseKind.ESTIMATE,
                [("real-growth-yoy-pct", 0.4), ("real-gdp-aed-bn", 961.9)],
                date(2026, 10, 9),
                "fcsc",
                True,
            ),
            # A shared figure that differs is a different release.
            (
                ReleaseKind.ESTIMATE,
                [("real-growth-yoy-pct", 0.5)],
                date(2026, 10, 9),
                "fcsc",
                False,
            ),
            # Nothing in common proves nothing.
            (ReleaseKind.ESTIMATE, [("real-gdp-aed-bn", 961.9)], date(2026, 10, 9), "fcsc", False),
            (ReleaseKind.ESTIMATE, [], date(2026, 10, 9), "fcsc", False),
            # Coverage days apart, or undated, could be a later release.
            (
                ReleaseKind.ESTIMATE,
                [("real-growth-yoy-pct", 0.4)],
                date(2026, 10, 12),
                "fcsc",
                False,
            ),
            (ReleaseKind.ESTIMATE, [("real-growth-yoy-pct", 0.4)], None, "fcsc", False),
            # Only ESTIMATE/ACTUAL labels are reconciled.
            (
                ReleaseKind.FORECAST,
                [("real-growth-yoy-pct", 0.4)],
                date(2026, 10, 9),
                "fcsc",
                False,
            ),
            (
                ReleaseKind.REVISION,
                [("real-growth-yoy-pct", 0.4)],
                date(2026, 10, 9),
                "fcsc",
                False,
            ),
            # Another issuer's figure is attributed separately.
            (ReleaseKind.ESTIMATE, [("real-growth-yoy-pct", 0.4)], date(2026, 10, 9), "imf", False),
        ],
    )
    def test_stage_labels_are_reconciled_only_on_equal_figures(
        self,
        kind: ReleaseKind,
        figures: list[tuple[str, float]],
        published: date | None,
        issuer: str,
        grouped: bool,
    ) -> None:
        actual, other = self._stage_pair(
            kind,
            [{"measure": m, "value": v} for m, v in figures],
            published=published,
            issuer=issuer,
        )

        result = consolidate((actual, other))

        assert len(result.groups) == (1 if grouped else 2)

    def test_an_unreconciled_estimate_actual_split_still_hard_collides(self) -> None:
        """The backstop is untouched: an unresolved split of one release still blocks."""
        actual, estimate = self._stage_pair(
            ReleaseKind.ESTIMATE, [{"measure": "real-growth-yoy-pct", "value": 0.5}]
        )
        groups = consolidate((actual, estimate)).groups
        assert len(groups) == 2
        pairs = [_create(g.representative) for g in groups]
        plans, verified = tuple(p for p, _ in pairs), tuple(v for _, v in pairs)

        (collision,) = find_create_collisions(plans, verified)

        assert is_hard_collision(collision, verified)

    def test_a_release_and_a_non_release_never_group(self) -> None:
        plain = make_candidate(
            headline="Saudi inflation holds at 1.8% in August",
            entities=("General Authority for Statistics",),
        )

        assert len(consolidate((release_candidate(), plain)).groups) == 2


def _create(candidate: CandidateEvent) -> tuple[Any, Any]:
    verified = make_verified(
        candidate=candidate,
        decision=VerificationDecision.NEW,
        should_track=True,
        report_eligible=True,
    )
    return plan_for(verified), verified


class TestPreflight:
    def test_two_creates_of_one_release_collide_whatever_their_stage(self) -> None:
        forecast = release_candidate(
            release=release(kind=ReleaseKind.FORECAST, issuer_id="gastat"),
            possible_event_date=date(2026, 1, 5),
        )
        (p1, v1), (p2, v2) = _create(release_candidate()), _create(forecast)

        (collision,) = find_create_collisions((p1, p2), (v1, v2))

        assert "same release: saudi-cpi|2026-08" in collision.reasons

    def test_different_releases_never_collide(self) -> None:
        ipi = release_candidate(
            headline="Saudi industrial production falls 8.1% in July",
            release=release(
                indicator_id="saudi-industrial-production",
                reference_period="2026-07",
                figures=[{"measure": "growth-yoy-pct", "value": -8.1}],
            ),
        )
        july = release_candidate(release=release(reference_period="2026-07"))
        pairs = [_create(c) for c in (release_candidate(), ipi, july)]

        assert find_create_collisions(tuple(p for p, _ in pairs), tuple(v for _, v in pairs)) == ()


# --- mutation and history --------------------------------------------------------------


class TestMutations:
    def test_create_records_the_identity_and_the_stage(self, tmp_ledger: StoryLedger) -> None:
        plan, verified = _create(release_candidate())

        (applied,) = apply_plans((plan,), (verified,), tmp_ledger)

        story = tmp_ledger.get(applied.event_id or "")
        assert story.release_identity == release().identity
        assert story.milestones[0].release == release()

    def test_a_later_stage_updates_and_keeps_the_earlier_one(self, tmp_ledger: StoryLedger) -> None:
        plan, verified = _create(release_candidate())
        (created,) = apply_plans((plan,), (verified,), tmp_ledger)
        revised = release(
            kind=ReleaseKind.REVISION, figures=[{"measure": "inflation-yoy-pct", "value": 1.9}]
        )
        update = make_verified(
            candidate=release_candidate(release=revised),
            decision=VerificationDecision.UPDATE,
            canonical_event_id=created.event_id,
            material_change=True,
        )

        apply_plans((plan_for(update),), (update,), tmp_ledger)

        story = tmp_ledger.get(created.event_id or "")
        assert [m.release.kind if m.release else None for m in story.milestones] == [
            ReleaseKind.ACTUAL,
            ReleaseKind.REVISION,
        ]
        assert story.milestones[0].release == release()

    def test_a_previous_value_never_becomes_a_story(self, tmp_ledger: StoryLedger) -> None:
        stated = release(
            figures=[
                {
                    "measure": "inflation-yoy-pct",
                    "value": 1.8,
                    "previous_value": 1.8,
                    "previous_period": "2026-07",
                }
            ]
        )
        plan, verified = _create(release_candidate(release=stated))

        apply_plans((plan,), (verified,), tmp_ledger)

        (story,) = tmp_ledger.list_stories()
        assert story.release_identity is not None
        assert story.release_identity.reference_period == "2026-08"
        figure = story.milestones[0].release.figures[0] if story.milestones[0].release else None
        assert figure is not None and (figure.previous_value, figure.previous_period) == (
            1.8,
            "2026-07",
        )

    def test_a_stage_of_another_period_cannot_be_appended(self, tmp_ledger: StoryLedger) -> None:
        plan, verified = _create(release_candidate())
        (created,) = apply_plans((plan,), (verified,), tmp_ledger)
        other = make_verified(
            candidate=release_candidate(release=release(reference_period="2026-07")),
            decision=VerificationDecision.UPDATE,
            canonical_event_id=created.event_id,
            material_change=True,
        )

        with pytest.raises(Exception, match="not of this story's release"):
            apply_plans((plan_for(other),), (other,), tmp_ledger)
        assert len(tmp_ledger.get(created.event_id or "").milestones) == 1

    def test_the_batch_is_refused_before_a_second_story_opens(
        self, tmp_ledger: StoryLedger
    ) -> None:
        pairs = [_create(release_candidate()), _create(release_candidate())]

        with pytest.raises(CreateCollisionError):
            apply_plans(tuple(p for p, _ in pairs), tuple(v for _, v in pairs), tmp_ledger)
        assert len(tmp_ledger) == 0
        assert all(p.action is MutationAction.CREATE for p, _ in pairs)


# --- evidence ------------------------------------------------------------------------


class TestEvidenceQueries:
    def test_a_release_aims_at_its_issuer_and_names_its_period(
        self, config_dir: Path, indicators: EconomicIndicatorsConfig
    ) -> None:
        from daily_digest.config import load_carriers_config

        queries = build_verification_queries(
            release_candidate(),
            carriers=load_carriers_config(config_dir),
            sources=load_sources_config(config_dir),
            indicators=indicators,
            max_queries=3,
        )

        assert queries == (
            "Saudi inflation holds 1.8% August",
            "site:stats.gov.sa Saudi inflation holds 1.8% August",
            "Saudi inflation 2026-08 latest",
        )

    def test_without_the_registry_nothing_changes(self, config_dir: Path) -> None:
        from daily_digest.config import load_carriers_config

        carriers, sources = load_carriers_config(config_dir), load_sources_config(config_dir)
        candidate = release_candidate()

        assert build_verification_queries(
            candidate, carriers=carriers, sources=sources, max_queries=3
        ) == build_verification_queries(
            candidate.model_copy(update={"release": None}),
            carriers=carriers,
            sources=sources,
            max_queries=3,
        )


# --- the frozen verification fixture ------------------------------------------------


class TestVerificationFixture:
    EXPECTED_SHORTLISTS: ClassVar[dict[str, tuple[str, ...]]] = {
        "mtv-01-new-forecast-other-period-tracked": (),
        "mtv-02-forecast-to-actual": ("002",),
        "mtv-03-revised-forecast": ("003",),
        "mtv-04-second-institution-forecast": ("004",),
        "mtv-05-estimate-to-actual": ("005",),
        "mtv-06-actual-revision": ("006",),
        "mtv-07-new-period-same-indicator": (),
        "mtv-08-duplicate-media-coverage": ("008",),
        "mtv-09-duplicate-wire-coverage": ("009",),
        "mtv-15-duplicate-forecast-coverage": ("001",),
        "mtv-16-quarterly-not-annual": (),
        "mtv-19-next-year-forecast": (),
        "mtv-20-duplicate-restated-forecast": ("010",),
    }

    def test_the_real_shortlist_offers_only_the_same_release(self, repo_root: Path) -> None:
        cases = load_verification_cases(repo_root / "evals/cases/macro_trade_verification_v1.jsonl")

        assert len(cases) == 20
        for case in cases:
            packet = case.packet()
            offered = tuple(i[-3:] for i in packet.shortlist_ids)
            assert offered == self.EXPECTED_SHORTLISTS.get(case.case_id, ()), case.case_id
            if case.expected_matched_story_id is not None:
                assert packet.release_story_ids == (case.expected_matched_story_id,)

    def test_v2_changes_only_the_one_corrected_label(self, repo_root: Path) -> None:
        v1 = load_verification_cases(repo_root / "evals/cases/macro_trade_verification_v1.jsonl")
        v2 = load_verification_cases(repo_root / "evals/cases/macro_trade_verification_v2.jsonl")

        changed = [
            (a.case_id, b.expected_event_date) for a, b in zip(v1, v2, strict=True) if a != b
        ]
        assert changed == [("mtv-11-unconfigured-forecaster", date(2026, 9, 17))]
        assert all(
            a.candidate == b.candidate and a.evidence == b.evidence
            for a, b in zip(v1, v2, strict=True)
        )

    def test_every_decision_the_domain_needs_is_labelled(self, repo_root: Path) -> None:
        cases = load_verification_cases(repo_root / "evals/cases/macro_trade_verification_v1.jsonl")

        assert {c.expected_decision for c in cases} == {
            VerificationDecision.NEW,
            VerificationDecision.UPDATE,
            VerificationDecision.DUPLICATE,
            VerificationDecision.STALE,
            VerificationDecision.REJECT,
        }
        assert all(c.candidate.release is not None for c in cases)


# --- entry points ------------------------------------------------------------------


def _patched_openai(monkeypatch: pytest.MonkeyPatch, module: Any, *, verdict: bool) -> None:
    from daily_digest.providers.openai import OpenAIProvider
    from tests.factories_openai import API_SECRET

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        payload = (
            verification_outcome(confirmed_event_date="2026-09-15")
            if verdict and "VerificationOutcome" in body
            else _response_payload()
        )
        return json_response(openai_response(output=[openai_output_text(payload)]))

    def factory(api_key: object, **kwargs: object) -> OpenAIProvider:
        return OpenAIProvider(
            API_SECRET,
            model=str(kwargs.get("model", "gpt-6-luna")),
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            reasoning_effort=kwargs.get("reasoning_effort"),  # type: ignore[arg-type]
            sleep=lambda _s: None,
        )

    monkeypatch.setattr(module, "OpenAIProvider", factory)


def _response_payload() -> dict[str, Any]:
    payload = _outcome()
    payload.pop("_keep", None)
    return payload


class TestEntryPoints:
    @pytest.fixture(autouse=True)
    def _in_repo_root(self, repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(repo_root)
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "x")

    def test_evaluate_reports_the_release_gates(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
        repo_root: Path,
    ) -> None:
        from daily_digest.extraction import evaluate

        _patched_openai(monkeypatch, evaluate, verdict=False)
        rows = [
            json.loads(line)
            for line in (repo_root / "evals/cases/macro_trade_extraction_v1.jsonl")
            .read_text()
            .splitlines()
            if '"mte-06-cpi-release"' in line
        ]
        fixture = tmp_path / "fixture.jsonl"
        fixture.write_text("".join(json.dumps(r) + "\n" for r in rows))

        code = evaluate.main(
            [
                "--domain",
                "MACROECONOMICS_TRADE",
                "--fixture",
                str(fixture),
                "--results-dir",
                str(tmp_path),
            ]
        )

        out = capsys.readouterr().out
        assert code == 0
        assert "Reference period accuracy    : 100% (of 1)" in out
        assert "Invented previous values     : 0  [gate = 0]" in out
        (results,) = tmp_path.glob("fixture_*.json")
        assert json.loads(results.read_text())["release"]["indicator_accuracy"]["rate"] == 1.0

    def test_the_default_fixtures_are_registered(self) -> None:
        from daily_digest.extraction import evaluate as extraction_evaluate
        from daily_digest.verification import evaluate as verification_evaluate

        assert extraction_evaluate.DEFAULT_FIXTURES[MT].name == "macro_trade_extraction_v1.jsonl"
        assert (
            verification_evaluate.DEFAULT_FIXTURES[MT].name == "macro_trade_verification_v2.jsonl"
        )

    def test_the_poc_selects_current_release_queries(self, config_dir: Path) -> None:
        from daily_digest.collection.poc import select_poc_queries
        from tests.test_macro_trade_config import _queries

        chosen = select_poc_queries(_queries(config_dir, MT), MT)

        assert [q.query_id for q in chosen] == [
            "indicator:uae-gdp",
            "indicator:uae-pmi",
            "indicator:saudi-cpi",
            "indicator:saudi-merchandise-trade",
            "indicator:oman-gdp",
            "theme:imf-gcc-forecast",
        ]
        fallback = select_poc_queries(
            tuple(q for q in _queries(config_dir, MT) if q.query_id != "indicator:uae-gdp"), MT
        )
        assert [q.query_id for q in fallback] == ["indicator:gcc-gdp", "theme:imf-gcc-forecast"]

    def test_smoke_runs_a_release_through_the_whole_pipeline(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from daily_digest.providers.brave import BraveSearchProvider
        from daily_digest.verification import smoke
        from tests.factories_openai import API_SECRET
        from tests.factories_search import brave_payload, brave_result

        def brave_factory(api_key: object, **kwargs: object) -> BraveSearchProvider:
            return BraveSearchProvider(
                API_SECRET,
                client=httpx.Client(
                    transport=httpx.MockTransport(
                        lambda _r: json_response(brave_payload(brave_result()))
                    )
                ),
                sleep=lambda _s: None,
            )

        monkeypatch.setattr(smoke, "BraveSearchProvider", brave_factory)
        _patched_openai(monkeypatch, smoke, verdict=True)
        # Run artefacts stay in the test's scratch directory, never the repo's
        # runs/ (Milestone 8 artefact isolation).
        for writer in (
            "write_run_artifacts",
            "write_extraction_artifacts",
            "write_verification_artifacts",
            "write_consolidation_artifacts",
        ):
            monkeypatch.setattr(smoke, writer, lambda *a, **k: tmp_path)

        code = smoke.main(
            ["--domain", "MACROECONOMICS_TRADE", "--apply-to", str(tmp_path / "scratch")]
        )

        out = capsys.readouterr().out
        assert code == 0
        assert (
            "release: saudi-cpi|2026-08 ACTUAL by gastat | "
            "inflation-yoy-pct=1.8 (previous 1.8 for 2026-07)"
        ) in out
        (story,) = StoryLedger(tmp_path / "scratch" / "story_ledger.jsonl").list_stories()
        assert story.release_identity is not None
        assert story.release_identity.key == "saudi-cpi|2026-08"

    def test_the_smoke_release_line_without_figures(self) -> None:
        from daily_digest.verification.smoke import _release_text

        text = _release_text(
            release(figures=[{"measure": "inflation-yoy-pct", "value": 1.8, "previous_value": 1.7}])
        )

        assert text.endswith("inflation-yoy-pct=1.8 (previous 1.7)")
        assert _release_text(release(figures=[])).endswith("| no figures")

    def test_a_type_without_a_release_stage_cannot_become_a_release(
        self, config_dir: Path, repo_root: Path
    ) -> None:
        payload = _response_payload() | {"event_type": "SERVICE_LAUNCH"}
        provider, _ = mock_model_provider(
            json_response(openai_response(output=[openai_output_text(payload)]))
        )
        profile = load_monitoring_domains_config(config_dir).get(MT)
        mixed = profile.model_copy(
            update={"intelligence_domains": (MACRO, IntelligenceDomain.OCEAN_CARRIERS)}
        )
        extractor = CandidateExtractor(
            provider,
            profile=mixed,
            event_types=load_event_types_config(config_dir),
            corridors=CorridorsConfig.model_validate(
                {"corridors": [{"name": "Red Sea-Suez", "reason": "x", "monitored_by": [MT]}]}
            ),
            sources=load_sources_config(config_dir),
            prompts_dir=repo_root / "prompts",
            indicators=load_economic_indicators_config(config_dir),
        )

        with pytest.raises(ExtractionAssemblyError, match="names no release stage"):
            extractor.extract_one(make_search_result())
