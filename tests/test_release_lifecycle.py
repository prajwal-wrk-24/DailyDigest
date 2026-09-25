"""One indicator and reference period, one release story (Milestone 5.7, ADR-0024).

``macro_trade_release_lifecycle_v1`` follows UAE GDP for 2025 from the first
forecast to a revised official figure, then shows the next year opening its own
story and a second outlet's coverage adding nothing. These tests replay it
through the real shortlist, validation, mutation planning, CREATE preflight and
ledger - the labelled verdicts stand in for the verifier, whose judgement the
same fixture scores live - and pin that:

- forecast, second institution's forecast, revised forecast, official figure
  and revised figure all attach to one story;
- the next reference period opens a new story;
- the history alone reconstructs the original and latest expectations, the
  official figure, its revision and the previous comparable value the source
  stated, and compares them only measure for measure;
- no story is ever opened for a previous period quoted for comparison.
"""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from daily_digest.ledger.releases import ForecastComparison, release_history
from daily_digest.ledger.store import StoryLedger
from daily_digest.models.enums import ReleaseKind, VerificationDecision
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.release import IndicatorRelease
from daily_digest.verification.evaluation import VerificationCase, load_verification_cases
from daily_digest.verification.mutations import apply_plans, plan_for
from daily_digest.verification.schema import VerificationOutcome
from daily_digest.verification.shortlist import shortlist_stories
from daily_digest.verification.validation import semantic_conflicts
from tests.factories import make_milestone, make_story, make_verified
from tests.factories_verification import verification_outcome

FIXTURE = "evals/cases/macro_trade_release_lifecycle_v1.jsonl"


@pytest.fixture(scope="module")
def cases(repo_root: Path) -> tuple[VerificationCase, ...]:
    return load_verification_cases(repo_root / FIXTURE)


def _replay(cases: tuple[VerificationCase, ...], ledger: StoryLedger) -> list[str | None]:
    """Apply each stage's labelled verdict against the ledger as it stands.

    The target story comes from the real shortlist, never from the fixture's
    frozen ids, so this checks that the pipeline finds the story itself."""
    touched: list[str | None] = []
    for step, case in enumerate(cases):
        shortlist = shortlist_stories(case.candidate, ledger.list_stories())
        packet_ids = tuple(match.event_id for match in shortlist)
        target = packet_ids[0] if case.expected_matched_story_id is not None else None
        outcome = VerificationOutcome.model_validate(
            verification_outcome(
                decision=case.expected_decision.value,
                matched_story_id=target,
                report_eligible=case.expected_report_eligible,
                should_track=case.expected_should_track,
                material_change=case.expected_decision is VerificationDecision.UPDATE,
            )
        )
        same_release = tuple(
            m.event_id
            for m in shortlist
            if m.story.release_identity == case.candidate.release.identity  # type: ignore[union-attr]
        )
        assert (
            semantic_conflicts(outcome, shortlist_ids=packet_ids, release_story_ids=same_release)
            == ()
        ), case.case_id
        verdict: VerifiedEvent = make_verified(
            candidate=case.candidate,
            decision=case.expected_decision,
            canonical_event_id=target,
            confirmed_event_date=case.expected_event_date,
            material_change=case.expected_decision is VerificationDecision.UPDATE,
            report_eligible=case.expected_report_eligible,
            should_track=case.expected_should_track,
            verified_at=datetime(2026, 9, 25, 9, 0, tzinfo=UTC) + timedelta(minutes=step),
        )
        (applied,) = apply_plans((plan_for(verdict),), (verdict,), ledger)
        touched.append(applied.event_id)
    return touched


class TestLifecycleReplay:
    def test_every_stage_of_one_period_is_one_story(
        self, cases: tuple[VerificationCase, ...], tmp_ledger: StoryLedger
    ) -> None:
        touched = _replay(cases, tmp_ledger)

        first = touched[0]
        assert touched[:5] == [first] * 5
        assert touched[5] not in (None, first)
        assert touched[6] is None
        assert len(tmp_ledger) == 2

    def test_the_history_keeps_every_stage_in_order(
        self, cases: tuple[VerificationCase, ...], tmp_ledger: StoryLedger
    ) -> None:
        story_id = _replay(cases, tmp_ledger)[0]
        story = tmp_ledger.get(story_id or "")

        stages = [(m.release.kind, m.release.issuer_id) for m in story.milestones if m.release]
        assert stages == [
            (ReleaseKind.FORECAST, "imf"),
            (ReleaseKind.FORECAST, "cbuae"),
            (ReleaseKind.FORECAST, "imf"),
            (ReleaseKind.ACTUAL, "fcsc"),
            (ReleaseKind.REVISION, "fcsc"),
        ]
        assert story.release_identity is not None
        assert story.release_identity.key == "uae-gdp|2025"

    def test_the_story_reconstructs_expectations_and_outturns(
        self, cases: tuple[VerificationCase, ...], tmp_ledger: StoryLedger
    ) -> None:
        story_id = _replay(cases, tmp_ledger)[0]
        history = release_history(tmp_ledger.get(story_id or ""))
        assert history is not None

        def value(stage: Any) -> float:
            return float(stage.release.figure("real-growth-yoy-pct").value)

        assert [(s.release.issuer_id, value(s)) for s in history.original_expectations] == [
            ("imf", 5.1),
            ("cbuae", 4.5),
        ]
        assert sorted((s.release.issuer_id, value(s)) for s in history.latest_expectations) == [
            ("cbuae", 4.5),
            ("imf", 4.0),
        ]
        assert history.actual is not None and value(history.actual) == 4.4
        assert [value(s) for s in history.revisions] == [4.6]
        assert history.latest_outturn is not None
        assert history.latest_outturn.release.kind is ReleaseKind.REVISION
        assert {
            (c.forecast_issuer_id, c.forecast_value, c.result) for c in history.comparisons
        } == {
            ("imf", 4.0, ForecastComparison.ABOVE_EXPECTATION),
            ("cbuae", 4.5, ForecastComparison.ABOVE_EXPECTATION),
        }

    def test_the_previous_period_is_kept_only_as_stated(
        self, cases: tuple[VerificationCase, ...], tmp_ledger: StoryLedger
    ) -> None:
        _replay(cases, tmp_ledger)

        identities = {
            s.release_identity.key for s in tmp_ledger.list_stories() if s.release_identity
        }
        assert identities == {"uae-gdp|2025", "uae-gdp|2026"}
        story = next(
            s
            for s in tmp_ledger.list_stories()
            if s.release_identity and s.release_identity.reference_period == "2025"
        )
        history = release_history(story)
        assert history is not None and history.actual is not None
        stated = history.actual.release.figure("real-growth-yoy-pct")
        assert stated is not None
        assert (stated.previous_value, stated.previous_period) == (3.8, "2024")
        # The revision stated no previous value, so the latest outturn carries none.
        assert history.previous_comparable == ()

    def test_the_fixture_labels_the_lifecycle_it_proves(
        self, cases: tuple[VerificationCase, ...]
    ) -> None:
        assert [c.expected_decision for c in cases] == [
            VerificationDecision.NEW,
            VerificationDecision.UPDATE,
            VerificationDecision.UPDATE,
            VerificationDecision.UPDATE,
            VerificationDecision.UPDATE,
            VerificationDecision.NEW,
            VerificationDecision.DUPLICATE,
        ]
        for case in cases:
            offered = tuple(m.event_id for m in case.packet().shortlist)
            expected = case.expected_matched_story_id
            assert offered == ((expected,) if expected else ()), case.case_id


# --- the comparison rules ----------------------------------------------------------


def _stage(kind: ReleaseKind, issuer: str, **figures: float) -> Any:
    release = IndicatorRelease(
        indicator_id="uae-gdp",
        reference_period="2025",
        kind=kind,
        issuer_id=issuer,
        figures=tuple(
            {"measure": measure.replace("_", "-"), "value": value}
            for measure, value in figures.items()
        ),
    )
    return make_milestone(release=release)


def _story(*milestones: Any) -> Any:
    first = milestones[0].release
    return make_story(release_identity=first.identity, milestones=milestones)


class TestComparisonRules:
    def test_a_story_that_is_not_a_release_has_no_history(self) -> None:
        assert release_history(make_story()) is None

    def test_only_the_same_measure_is_compared(self) -> None:
        story = _story(
            _stage(ReleaseKind.FORECAST, "imf", real_growth_yoy_pct=4.0),
            _stage(ReleaseKind.ACTUAL, "fcsc", non_oil_real_growth_yoy_pct=5.6),
        )

        history = release_history(story)

        assert history is not None and history.comparisons == ()

    @pytest.mark.parametrize(
        ("actual", "expected"),
        [
            (4.0, ForecastComparison.IN_LINE),
            (3.9, ForecastComparison.BELOW_EXPECTATION),
            (4.1, ForecastComparison.ABOVE_EXPECTATION),
        ],
    )
    def test_the_relation_is_exact(self, actual: float, expected: ForecastComparison) -> None:
        story = _story(
            _stage(ReleaseKind.FORECAST, "imf", real_growth_yoy_pct=4.0),
            _stage(ReleaseKind.ACTUAL, "fcsc", real_growth_yoy_pct=actual),
        )

        history = release_history(story)

        assert history is not None
        assert [c.result for c in history.comparisons] == [expected]

    def test_a_forecast_after_an_outturn_is_not_an_expectation(self) -> None:
        story = _story(
            _stage(ReleaseKind.ESTIMATE, "fcsc", real_growth_yoy_pct=4.2),
            _stage(ReleaseKind.FORECAST, "imf", real_growth_yoy_pct=4.0),
        )

        history = release_history(story)

        assert history is not None
        assert history.latest_expectations == () and history.comparisons == ()
        assert history.estimates and history.actual is None
        assert history.latest_outturn is not None
        assert history.latest_outturn.release.kind is ReleaseKind.ESTIMATE

    def test_forecasts_only_have_no_outturn(self) -> None:
        story = _story(_stage(ReleaseKind.FORECAST, "imf", real_growth_yoy_pct=4.0))

        history = release_history(story)

        assert history is not None and history.latest_outturn is None
        assert history.previous_comparable == ()

    def test_milestones_without_release_facts_are_skipped(self) -> None:
        story = _story(
            _stage(ReleaseKind.FORECAST, "imf", real_growth_yoy_pct=4.0),
            make_milestone(occurred_on=date(2026, 1, 1)),
        )

        history = release_history(story)

        assert history is not None and len(history.stages) == 1
