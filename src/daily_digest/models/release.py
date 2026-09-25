"""Typed facts about one economic indicator release (Milestone 5.7, ADR-0024).

The Macroeconomic & Trade Release Tracker follows a curated set of indicators.
Its unit of memory is one **release story**: one indicator (which fixes the
geography) for one reference period - "UAE GDP | 2026", "Saudi CPI | 2026-08".
A forecast, a flash estimate, the official figure and a later revision of that
same period are stages of that one story; the next period is a new story.

These contracts carry only what that needs: which indicator and period, which
stage, who published it, and the headline figures with any previous comparable
value the source itself stated. Nothing here is a time series, and nothing is
ever reconstructed - a previous value is kept only because a source stated it.
"""

import re
from typing import Annotated, Final, Literal

from pydantic import StringConstraints, model_validator

from daily_digest.models.common import DomainModel
from daily_digest.models.enums import ReleaseKind

SLUG_PATTERN: Final = r"^[a-z0-9]+(-[a-z0-9]+)*$"

Slug = Annotated[str, StringConstraints(pattern=SLUG_PATTERN)]
"""A configured registry id: an indicator, issuer or measure."""

REFERENCE_PERIOD_PATTERN: Final = r"^\d{4}(/\d{2}|-(Q[1-4]|H[12]|9M|0[1-9]|1[0-2]))?$"

ReferencePeriod = Annotated[str, StringConstraints(pattern=REFERENCE_PERIOD_PATTERN)]
"""The period a figure measures, in the smallest form that keeps granularity.

``2026`` a calendar year, ``2025/26`` a fiscal year spanning two calendar
years, ``2026-H1`` or ``2026-H2`` a half, ``2026-9M`` the first nine months,
``2026-Q2`` a quarter, ``2026-08`` a month. A year-to-date period is named by
where it ends: the first three months are ``Q1``, six ``H1``, nine ``9M`` and
twelve the year. Two periods are the same period only when the strings are
equal, so an annual figure never matches a quarterly one.
"""

PeriodGranularity = Literal["year", "fiscal_year", "half", "nine_months", "quarter", "month"]

_FISCAL = re.compile(r"^(\d{4})/(\d{2})$")


def period_granularity(period: str) -> PeriodGranularity:
    """Which kind of period a valid :data:`ReferencePeriod` names.

    Raises:
        ValueError: ``period`` is not a valid reference period.
    """
    if not re.fullmatch(REFERENCE_PERIOD_PATTERN, period):
        raise ValueError(f"not a reference period: {period!r}")
    if len(period) == 4:
        return "year"
    if "/" in period:
        return "fiscal_year"
    suffix = period[5:]
    if suffix.startswith("H"):
        return "half"
    if suffix == "9M":
        return "nine_months"
    if suffix.startswith("Q"):
        return "quarter"
    return "month"


def valid_reference_period(period: str) -> bool:
    """Whether ``period`` is a well-formed reference period.

    A fiscal year must span consecutive years: ``2025/26`` is one, ``2025/27``
    is not."""
    try:
        period_granularity(period)
    except ValueError:
        return False
    fiscal = _FISCAL.fullmatch(period)
    return fiscal is None or (int(fiscal.group(1)) + 1) % 100 == int(fiscal.group(2))


def earlier_comparable(previous: str, current: str) -> bool:
    """Whether ``previous`` is an earlier period of the same granularity.

    Within one granularity the canonical strings sort chronologically, so the
    comparison is a string comparison and nothing more."""
    return (
        valid_reference_period(previous)
        and valid_reference_period(current)
        and period_granularity(previous) == period_granularity(current)
        and previous < current
    )


class ReleaseIdentity(DomainModel):
    """What makes two release stages one story: indicator and period.

    The indicator is a configured registry entry, and each entry has exactly
    one geography, so geography is part of the identity without being
    compared separately.
    """

    indicator_id: Slug
    reference_period: ReferencePeriod

    @model_validator(mode="after")
    def _fiscal_years_are_consecutive(self) -> "ReleaseIdentity":
        if not valid_reference_period(self.reference_period):
            raise ValueError(f"reference_period {self.reference_period!r} is not valid")
        return self

    @property
    def key(self) -> str:
        """``indicator|period``: the one string two stages must share."""
        return f"{self.indicator_id}|{self.reference_period}"


class IndicatorFigure(DomainModel):
    """One headline figure a release states, in its measure's configured unit."""

    measure: Slug
    """A measure configured for the indicator. The id fixes the basis and
    unit - real or nominal, total or non-oil, year on year or quarter on
    quarter - so two figures are comparable exactly when their ids are equal."""

    value: float

    previous_value: float | None = None
    """The previous comparable value, only where the source itself states it.
    Never looked up, and never turned into a story of its own."""

    previous_period: ReferencePeriod | None = None
    """The period ``previous_value`` refers to, where the source states it."""

    @model_validator(mode="after")
    def _period_needs_a_value(self) -> "IndicatorFigure":
        if self.previous_period is not None and self.previous_value is None:
            raise ValueError("previous_period is set but previous_value is not")
        return self


class IndicatorRelease(DomainModel):
    """One stage of one release story: who published which figures, and when
    in the lifecycle."""

    indicator_id: Slug
    reference_period: ReferencePeriod
    kind: ReleaseKind
    issuer_id: Slug
    """The configured institution that published these figures. Several
    institutions may forecast one period; each stays attributed."""

    figures: tuple[IndicatorFigure, ...] = ()

    @model_validator(mode="after")
    def _coherent(self) -> "IndicatorRelease":
        if not valid_reference_period(self.reference_period):
            raise ValueError(f"reference_period {self.reference_period!r} is not valid")
        measures = [figure.measure for figure in self.figures]
        repeated = sorted({m for m in measures if measures.count(m) > 1})
        if repeated:
            raise ValueError(f"a measure is stated more than once: {', '.join(repeated)}")
        for figure in self.figures:
            previous = figure.previous_period
            if previous is not None and not earlier_comparable(previous, self.reference_period):
                raise ValueError(
                    f"previous_period {previous!r} is not an earlier "
                    f"{period_granularity(self.reference_period)} than {self.reference_period!r}"
                )
        return self

    @property
    def identity(self) -> ReleaseIdentity:
        return ReleaseIdentity(
            indicator_id=self.indicator_id, reference_period=self.reference_period
        )

    def figure(self, measure: str) -> IndicatorFigure | None:
        """The figure stated for ``measure``, if any."""
        return next((f for f in self.figures if f.measure == measure), None)
