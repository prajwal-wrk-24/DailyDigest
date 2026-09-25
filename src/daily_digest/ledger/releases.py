"""Read a release story's history back as expectations, outturns and comparisons.

A release story (Milestone 5.7, ADR-0024) is one indicator for one reference
period, and its milestones are the stages that reached the ledger: forecasts,
estimates, the official figure and revisions, each with its own issuer and
figures. This module derives, from that history alone, what the Daily and
Weekly Digests will need to say - "came in at X against an earlier forecast of
Y, after Z in the previous period" - without a time series, a new query or a
model.

Pure and read-only: a story in, a view out. Nothing here writes, estimates,
interpolates or fills a gap. A comparison exists only where a forecast and an
outturn state the *same configured measure*, so real and nominal, total and
non-oil, and year-on-year and quarter-on-quarter figures are never compared,
and its result is the plain numeric relation - no tolerance band, no score, no
judgement of whether the result was good.
"""

from datetime import date
from enum import StrEnum

from daily_digest.models.common import DomainModel, UtcDatetime
from daily_digest.models.enums import ReleaseKind
from daily_digest.models.release import IndicatorFigure, IndicatorRelease, ReleaseIdentity
from daily_digest.models.story import StoryEvent

_OUTTURNS = frozenset({ReleaseKind.ESTIMATE, ReleaseKind.ACTUAL, ReleaseKind.REVISION})


class ForecastComparison(StrEnum):
    """How an outturn compares numerically with one earlier forecast.

    Exact comparison of two values of the same configured measure. ``IN_LINE``
    means equal, nothing looser; how close counts as "in line" is the digest
    writer's wording, not this module's arithmetic."""

    ABOVE_EXPECTATION = "ABOVE_EXPECTATION"
    IN_LINE = "IN_LINE"
    BELOW_EXPECTATION = "BELOW_EXPECTATION"


class ReleaseStage(DomainModel):
    """One milestone of a release story, with its release facts."""

    milestone_id: str
    recorded_at: UtcDatetime
    occurred_on: date | None = None
    release: IndicatorRelease


class ExpectationComparison(DomainModel):
    """The latest outturn beside one issuer's latest earlier forecast, for one
    measure both state."""

    measure: str
    outturn_kind: ReleaseKind
    outturn_value: float
    forecast_issuer_id: str
    forecast_value: float
    result: ForecastComparison


class ReleaseHistory(DomainModel):
    """What a release story's history establishes, stage by stage."""

    identity: ReleaseIdentity
    stages: tuple[ReleaseStage, ...]
    """Every release milestone, in the order the ledger recorded them."""

    original_expectations: tuple[ReleaseStage, ...]
    """Each issuer's first forecast made before any outturn, in record order."""

    latest_expectations: tuple[ReleaseStage, ...]
    """Each issuer's last forecast made before any outturn, in record order.
    Attribution is kept: several institutions' forecasts are never averaged."""

    estimates: tuple[ReleaseStage, ...]
    actual: ReleaseStage | None
    """The first official figure, which a revision never replaces here."""

    revisions: tuple[ReleaseStage, ...]
    latest_outturn: ReleaseStage | None
    """The most recent estimate, official figure or revision."""

    comparisons: tuple[ExpectationComparison, ...]
    """The latest outturn against each latest expectation, per shared measure."""

    @property
    def previous_comparable(self) -> tuple[IndicatorFigure, ...]:
        """The latest outturn's figures that state a previous comparable value.

        Only what the source stated; the previous period is never looked up,
        and never becomes a story of its own."""
        if self.latest_outturn is None:
            return ()
        return tuple(
            figure
            for figure in self.latest_outturn.release.figures
            if figure.previous_value is not None
        )


def _compare(outturn: float, forecast: float) -> ForecastComparison:
    if outturn > forecast:
        return ForecastComparison.ABOVE_EXPECTATION
    if outturn < forecast:
        return ForecastComparison.BELOW_EXPECTATION
    return ForecastComparison.IN_LINE


def _per_issuer(stages: list[ReleaseStage], *, first: bool) -> tuple[ReleaseStage, ...]:
    chosen: dict[str, ReleaseStage] = {}
    for stage in stages:
        issuer = stage.release.issuer_id
        if first:
            chosen.setdefault(issuer, stage)
        else:
            chosen[issuer] = stage
    return tuple(sorted(chosen.values(), key=stages.index))


def release_history(story: StoryEvent) -> ReleaseHistory | None:
    """The release view of ``story``, or ``None`` when it is not a release story."""
    if story.release_identity is None:
        return None
    stages = [
        ReleaseStage(
            milestone_id=milestone.milestone_id,
            recorded_at=milestone.recorded_at,
            occurred_on=milestone.occurred_on,
            release=milestone.release,
        )
        for milestone in story.milestones
        if milestone.release is not None
    ]
    first_outturn = next(
        (i for i, stage in enumerate(stages) if stage.release.kind in _OUTTURNS), len(stages)
    )
    expectations = [
        stage for stage in stages[:first_outturn] if stage.release.kind is ReleaseKind.FORECAST
    ]
    outturns = [stage for stage in stages if stage.release.kind in _OUTTURNS]
    latest_outturn = outturns[-1] if outturns else None
    latest_expectations = _per_issuer(expectations, first=False)

    comparisons: list[ExpectationComparison] = []
    if latest_outturn is not None:
        for figure in latest_outturn.release.figures:
            for forecast in latest_expectations:
                expected = forecast.release.figure(figure.measure)
                if expected is None:
                    continue
                comparisons.append(
                    ExpectationComparison(
                        measure=figure.measure,
                        outturn_kind=latest_outturn.release.kind,
                        outturn_value=figure.value,
                        forecast_issuer_id=forecast.release.issuer_id,
                        forecast_value=expected.value,
                        result=_compare(figure.value, expected.value),
                    )
                )

    return ReleaseHistory(
        identity=story.release_identity,
        stages=tuple(stages),
        original_expectations=_per_issuer(expectations, first=True),
        latest_expectations=latest_expectations,
        estimates=tuple(s for s in stages if s.release.kind is ReleaseKind.ESTIMATE),
        actual=next((s for s in stages if s.release.kind is ReleaseKind.ACTUAL), None),
        revisions=tuple(s for s in stages if s.release.kind is ReleaseKind.REVISION),
        latest_outturn=latest_outturn,
        comparisons=tuple(comparisons),
    )
