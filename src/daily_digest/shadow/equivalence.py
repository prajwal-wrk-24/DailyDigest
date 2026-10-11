"""Logical equivalence of two runtime states (ADR-0031 section 17).

The Git/file runtime and the PostgreSQL runtime are two representations of one logical state.
A :class:`StateView` is that logical state as Python objects: the stories, the run records and
their attempts, the reviewed decisions, the canonical verdicts and digests of completed runs, and
the duplicate-adjudication cache. :func:`compare` says exactly where two views differ, and
:func:`input_mismatches` goes one step further and shows that the Daily and Weekly inputs the
reporting layer would assemble from each are the same.

Pure: no connection and no file reads. The two ways of building a view (from the validated
source, from PostgreSQL rows) live next to what they read, in ``importer`` and
``import_postgres``.

**What is deliberately not compared** is what the two runtimes represent differently on purpose:
the Git runtime's opaque tokens (ledger checksums, base commits), which a database holds as
integer versions or not at all; both views are normalised with them removed (``without_tokens``),
and the originals are listed in ``imports.checksums``.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from pydantic import BaseModel

from daily_digest.config.schema import (
    WEEKDAYS,
    DailyDigestLimits,
    EconomicIndicatorsConfig,
    EventTypesConfig,
    MonitoringDomainsConfig,
    Weekday,
    WeeklyDigestLimits,
)
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.story import StoryEvent
from daily_digest.models.verification import DuplicateAdjudication
from daily_digest.reporting.assembler import DigestInputError, assemble_daily_input
from daily_digest.reporting.weekly_assembler import assemble_weekly_input
from daily_digest.shadow.pipeline import Registries
from daily_digest.shadow.records import (
    CollisionDecision,
    RunKind,
    RunRecord,
    RunStatus,
    completed_dailies,
    weekly_window,
)

CACHE_KEY = tuple[str, str, str]
"""The adjudication cache's key: fingerprint, model, prompt checksum."""


@dataclass(frozen=True)
class Mismatch:
    """One place two states differ."""

    area: str
    detail: str

    def __str__(self) -> str:
        return f"{self.area}: {self.detail}"


@dataclass(frozen=True)
class StateView:
    """A runtime's logical state."""

    stories: tuple[StoryEvent, ...]
    records: Mapping[str, RunRecord]
    decisions: Mapping[str, CollisionDecision]
    verdicts: Mapping[str, tuple[VerifiedEvent, ...]]
    """Each COMPLETED daily's verdicts, in the order the Weekly Digest reads them."""

    digests: Mapping[str, tuple[dict[str, Any], str]]
    """Each COMPLETED run's digest (as JSON) and the checksum of its Markdown."""

    adjudications: Mapping[CACHE_KEY, DuplicateAdjudication]


def compare(source: StateView, target: StateView) -> list[Mismatch]:
    """Every difference between ``source`` and ``target``, empty when they are equivalent."""
    found: list[Mismatch] = []
    found += _stories(source.stories, target.stories)
    found += _by_key("run records", source.records, target.records)
    found += _by_key("decisions", source.decisions, target.decisions)
    found += _by_key("verified developments", source.verdicts, target.verdicts)
    found += _by_key("digests", source.digests, target.digests)
    found += _by_key("duplicate adjudications", source.adjudications, target.adjudications)
    return found


def _stories(source: Sequence[StoryEvent], target: Sequence[StoryEvent]) -> list[Mismatch]:
    if [s.event_id for s in source] != [t.event_id for t in target]:
        return [
            Mismatch(
                "stories",
                f"the source has {len(source)} in id order, the target {len(target)}: the "
                "sets or their order differ",
            )
        ]
    return [
        Mismatch("stories", f"{s.event_id} differs ({_first_difference(s, t)})")
        for s, t in zip(source, target, strict=True)
        if s != t
    ]


def _first_difference(left: Any, right: Any) -> str:
    """Which field of two models differs first, for a message that can be acted on."""
    names = (n for n in type(left).model_fields if getattr(left, n) != getattr(right, n))
    return str(next(names, "unknown field"))


def _by_key(area: str, source: Mapping[Any, Any], target: Mapping[Any, Any]) -> list[Mismatch]:
    found: list[Mismatch] = []
    for key in sorted(set(source) - set(target), key=str):
        found.append(Mismatch(area, f"{key} is in the source and missing from the target"))
    for key in sorted(set(target) - set(source), key=str):
        found.append(Mismatch(area, f"{key} is in the target and not in the source"))
    for key in sorted(set(source) & set(target), key=str):
        if source[key] != target[key]:
            found.append(Mismatch(area, f"{key} differs{_record_field(source[key], target[key])}"))
    return found


def _record_field(left: Any, right: Any) -> str:
    if isinstance(left, BaseModel):
        return f" ({_first_difference(left, right)})"
    return ""


# ---------------------------------------------------------------------------
# The inputs the reporting layer would assemble
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InputConfig:
    """What input assembly needs besides the state: configuration, never state."""

    event_types: EventTypesConfig
    domains: MonitoringDomainsConfig
    indicators: EconomicIndicatorsConfig
    daily_limits: DailyDigestLimits
    weekly_limits: WeeklyDigestLimits
    timezone: str
    week_ends_on: Weekday

    @classmethod
    def of(cls, registries: Registries) -> "InputConfig":
        app = registries.app
        return cls(
            event_types=registries.event_types,
            domains=registries.domains,
            indicators=registries.indicators,
            daily_limits=app.reporting.daily,
            weekly_limits=app.reporting.weekly,
            timezone=app.reporting.timezone,
            week_ends_on=app.shadow.week_ends_on,
        )


@dataclass(frozen=True)
class InputComparison:
    """What the Daily and Weekly input comparison covered, and where the two states differ."""

    mismatches: list[Mismatch]
    daily_inputs: int
    """Completed days whose Daily input was assembled from both states and compared."""

    weekly_inputs: tuple[date, ...]
    """The week-end days whose Weekly input was assembled from both states and compared."""

    weekly_with_stories: tuple[date, ...]
    """Those weeks whose input (from the source) holds at least one story bundle: a comparison
    of an empty input proves little, so it is counted apart."""


def input_mismatches(source: StateView, target: StateView, config: InputConfig) -> list[Mismatch]:
    """Where the Daily and Weekly inputs assembled from the two states differ (empty when equal).
    See :func:`compare_inputs`."""
    return compare_inputs(source, target, config).mismatches


def compare_inputs(source: StateView, target: StateView, config: InputConfig) -> InputComparison:
    """Assemble each completed day's Daily input, and the Weekly input of every week that holds
    at least one completed day, from both views, and report any pair that is not equal.

    A day is assembled from its own verdicts and the stories as the view now holds them: that is
    what the code would do next, which is what equivalence is about. A *historical* packet saw
    the ledger as it then was and is not reproducible from any single final state (for example a
    story's ``event_date``, which is filled in later and which the assembler does not cut at the
    window's end). A week need not be settled to be compared: the Weekly input is a function of
    the verdicts and stories alone, so any week with a completed day has one to compare. Both
    sides are assembled with no provider and no clock.
    """
    found: list[Mismatch] = []
    dailies = completed_dailies(dict(source.records))
    for record in dailies:
        pair = [
            _daily(view, record, config) for view in (source, target)
        ]  # one input per view, or the reason it could not be assembled
        if pair[0] != pair[1]:
            found.append(Mismatch("daily input", f"{record.run_id}: the two states disagree"))
    weeks = week_ends(source.records, config)
    with_stories: list[date] = []
    for end_day in weeks:
        window = weekly_window(end_day, timezone=config.timezone, week_ends_on=config.week_ends_on)
        pair = [_weekly_input(view, end_day, window, config) for view in (source, target)]
        if pair[0] != pair[1]:
            found.append(
                Mismatch("weekly input", f"week ending {end_day}: the two states disagree")
            )
        if getattr(pair[0], "bundles", ()):
            with_stories.append(end_day)
    return InputComparison(found, len(dailies), tuple(weeks), tuple(with_stories))


def _daily(view: StateView, record: RunRecord, config: InputConfig) -> Any:
    assert record.window is not None  # completed_dailies only lists runs with a window
    try:
        return assemble_daily_input(
            view.verdicts.get(record.run_id, ()),
            stories=view.stories,
            window=record.window,
            event_types=config.event_types,
            domains=config.domains,
            indicators=config.indicators,
            limits=config.daily_limits,
        )
    except DigestInputError as exc:
        return f"{type(exc).__name__}: {exc}"


def week_ends(records: Mapping[str, RunRecord], config: InputConfig) -> list[date]:
    """The week-end day of every week that holds at least one COMPLETED daily run."""
    target = WEEKDAYS.index(config.week_ends_on)
    ends = {
        record.run_date + timedelta(days=(target - record.run_date.weekday()) % 7)
        for record in records.values()
        if record.kind is RunKind.DAILY and record.status is RunStatus.COMPLETED
    }
    return sorted(ends)


def _weekly_input(view: StateView, end_day: date, window: Any, config: InputConfig) -> Any:
    dailies = [r for r in completed_dailies(dict(view.records)) if r.run_date <= end_day]
    verified = tuple(v for r in dailies for v in view.verdicts.get(r.run_id, ()))
    try:
        return assemble_weekly_input(
            verified,
            stories=view.stories,
            window=window,
            event_types=config.event_types,
            domains=config.domains,
            indicators=config.indicators,
            limits=config.weekly_limits,
        )
    except DigestInputError as exc:
        return f"{type(exc).__name__}: {exc}"
