"""Closed vocabularies that application logic branches on.

These are Python enums rather than configuration because code depends on their
members: a new lifecycle state or business line changes behaviour, not just
data. The taxonomy that *is* expected to churn - business event types - lives in
``config/event_types.yaml`` instead.

All are :class:`~enum.StrEnum` so that persisted JSONL stays readable.
"""

from enum import StrEnum


class VerificationDecision(StrEnum):
    """Disposition of a single piece of incoming evidence (brief section 6).

    Describes what the verifier concluded about a candidate, *not* the state of
    any stored development - see :class:`StoryStatus` for that.
    """

    NEW = "NEW"
    """No corresponding underlying event exists in the Story Ledger."""

    UPDATE = "UPDATE"
    """A known event has experienced a material new milestone or change."""

    DUPLICATE = "DUPLICATE"
    """New coverage exists but the underlying event has not materially changed."""

    STALE = "STALE"
    """Newly published, but describes an older event with no new development."""

    MONITOR = "MONITOR"
    """Potentially relevant but not yet developed or verified enough to publish."""

    REJECT = "REJECT"
    """Irrelevant, insufficiently supported, or below materiality."""


class StoryStatus(StrEnum):
    """Lifecycle state of a canonical persisted development.

    Deliberately a different vocabulary from :class:`VerificationDecision`. A
    story is never "rejected" or "duplicate" - those describe evidence. Status
    is set explicitly by application logic and is never inferred from a
    candidate decision alone.
    """

    ACTIVE = "ACTIVE"
    """Tracked and publication-eligible."""

    MONITORING = "MONITORING"
    """Tracked but not yet developed or verified enough to publish."""

    CLOSED = "CLOSED"
    """Concluded or no longer developing. May reopen on new evidence."""


class IntelligenceDomain(StrEnum):
    """The ten high-level monitoring domains (brief section 5)."""

    GOVERNMENT_REGULATION = "GOVERNMENT_REGULATION"
    PORTS_TERMINALS = "PORTS_TERMINALS"
    ECONOMIC_ZONES_INDUSTRIAL_CITIES = "ECONOMIC_ZONES_INDUSTRIAL_CITIES"
    LOGISTICS = "LOGISTICS"
    MARINE_SERVICES = "MARINE_SERVICES"
    OCEAN_CARRIERS = "OCEAN_CARRIERS"
    TRADE_CORRIDORS = "TRADE_CORRIDORS"
    MACROECONOMICS_TRADE = "MACROECONOMICS_TRADE"
    FREIGHT_SHIPPING_MARKETS = "FREIGHT_SHIPPING_MARKETS"
    GEOPOLITICS_SECURITY = "GEOPOLITICS_SECURITY"


class MonitoringDomain(StrEnum):
    """A unit of monitoring run end to end through the one shared pipeline.

    Distinct from :class:`IntelligenceDomain`, which classifies *events*. A
    monitoring domain is what a run is scoped to - its queries, mandatory
    sources, extraction prompt and materiality guidance - and its candidates
    are classified into one or more intelligence domains through their event
    types. Shipping & Maritime spans two (``OCEAN_CARRIERS`` and
    ``FREIGHT_SHIPPING_MARKETS``); Government & Regulation, Competitors &
    Infrastructure, Trade Corridors, Economic Zones & Industrial Cities,
    Logistics and Macroeconomic & Trade Releases each map to exactly one.

    An enum rather than configuration because code branches on it: how a
    domain's query set is constructed. Everything else about a domain lives in
    ``config/monitoring_domains.yaml`` (ADR-0014).
    """

    SHIPPING_MARITIME = "SHIPPING_MARITIME"
    GOVERNMENT_REGULATION = "GOVERNMENT_REGULATION"
    COMPETITORS_INFRASTRUCTURE = "COMPETITORS_INFRASTRUCTURE"
    TRADE_CORRIDORS = "TRADE_CORRIDORS"
    ECONOMIC_ZONES_INDUSTRIAL_CITIES = "ECONOMIC_ZONES_INDUSTRIAL_CITIES"
    LOGISTICS = "LOGISTICS"
    MACROECONOMICS_TRADE = "MACROECONOMICS_TRADE"


class ReleaseKind(StrEnum):
    """The stage of an indicator release (Milestone 5.7, ADR-0024).

    One tracked release story is one indicator, geography and reference
    period, and these are the stages that can attach to it. Code branches on
    them - an expectation is compared with an outturn, never the reverse - so
    they are an enum. Each ``MACROECONOMICS_TRADE`` event type names exactly
    one of them in ``config/event_types.yaml``.
    """

    FORECAST = "FORECAST"
    """A configured institution's projection for a period whose figure is not
    yet published. A revised forecast is another FORECAST."""

    ESTIMATE = "ESTIMATE"
    """A flash, preliminary or provisional figure for a period that has ended,
    published as subject to replacement."""

    ACTUAL = "ACTUAL"
    """The official figure for the period."""

    REVISION = "REVISION"
    """A later release that explicitly revises a previously published figure
    (an estimate or an actual) for the same period."""


class BusinessLine(StrEnum):
    """DP World business relevance (brief section 5)."""

    PORTS = "PORTS"
    PARKS_AND_ZONES = "PARKS_AND_ZONES"
    LOGISTICS = "LOGISTICS"
    MARINE_SERVICES = "MARINE_SERVICES"
    CROSS_BUSINESS = "CROSS_BUSINESS"


class CollectionMethod(StrEnum):
    """How a candidate was retrieved (brief section 4.2)."""

    DIRECT_SOURCE = "DIRECT_SOURCE"
    """Known government source, newsroom, carrier advisory, RSS feed."""

    SEARCH = "SEARCH"
    """External search API, for broader coverage."""

    DEEP_RESEARCH = "DEEP_RESEARCH"
    """Selective deeper research for conflicting or poorly sourced events."""


class SourceTier(StrEnum):
    """How authoritative a source is, ordered most to least."""

    TIER_1 = "TIER_1"
    """Primary: government, regulator, or the company the story is about."""

    TIER_2 = "TIER_2"
    """Established media and specialist trade press."""

    TIER_3 = "TIER_3"
    """Aggregators and secondary reporting."""


class SourceType(StrEnum):
    """What kind of publisher a source is."""

    GOVERNMENT = "GOVERNMENT"
    COMPANY_NEWSROOM = "COMPANY_NEWSROOM"
    CARRIER_ADVISORY = "CARRIER_ADVISORY"
    NEWS_MEDIA = "NEWS_MEDIA"
    TRADE_PRESS = "TRADE_PRESS"
    INDUSTRY_BODY = "INDUSTRY_BODY"
    MARKET_DATA = "MARKET_DATA"
    OTHER = "OTHER"


class SourceCheckStatus(StrEnum):
    """Outcome of checking one source during a run (brief section 8).

    A failed check must never silently count as successful coverage, which is
    why failure has its own explicit values rather than being absence of a
    record.

    The two failure values divide on *whose* failure it was: we could not
    complete the check, versus the source itself is not there.
    """

    CHECKED = "CHECKED"
    """The check succeeded and returned at least one item."""

    NO_NEW_CONTENT = "NO_NEW_CONTENT"
    """The check succeeded and matched nothing.

    Zero results is a valid answer, not a failure.
    """

    SOURCE_FAILED = "SOURCE_FAILED"
    """*We* could not complete the check.

    Timeout, HTTP 5xx, rate limit exhausted, authentication or provider error,
    unparseable response. Also the honest answer whenever the distinction from
    ``SOURCE_UNAVAILABLE`` is uncertain.
    """

    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    """The *source itself* could not be reached or no longer exists.

    DNS failure, retired domain, discontinued publication. Rare while
    collection goes through a search provider rather than fetching sources
    directly - searching *about* a source cannot establish that the source is
    down. Becomes meaningful when direct source monitoring arrives.
    """

    NOT_ATTEMPTED = "NOT_ATTEMPTED"
    """The check was deliberately not run because *this run* was scoped.

    For an intentionally small run - the collection PoC, for instance - a
    mandatory source outside that run's chosen subset was never meant to be
    checked, which is different from failing to check it. This must never be
    used to paper over query-budget trimming on a full run: there, an
    uncovered mandatory source stays ``SOURCE_FAILED``, because silently
    incomplete coverage is exactly what section 8 forbids. See ADR-0009.
    """


class RunStatus(StrEnum):
    """Lifecycle of a single research run."""

    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class DigestType(StrEnum):
    """Which intelligence product a digest is."""

    DAILY = "DAILY"
    WEEKLY = "WEEKLY"


class RelevanceLevel(StrEnum):
    """How directly a development bears on DP World GCC."""

    DIRECT = "DIRECT"
    """Affects DP World GCC operations, customers or competitive position."""

    INDIRECT = "INDIRECT"
    """Affects the markets or corridors DP World GCC operates in."""

    CONTEXTUAL = "CONTEXTUAL"
    """Useful background with no identified operational consequence."""


class QueryKind(StrEnum):
    """What a constructed search query is looking for."""

    CARRIER = "CARRIER"
    """Activity by one configured ocean carrier."""

    THEMATIC = "THEMATIC"
    """A shipping theme: surcharges, alliances, war risk, capacity."""

    CORRIDOR = "CORRIDOR"
    """Developments on one configured trade corridor."""

    MANDATORY_SOURCE = "MANDATORY_SOURCE"
    """A site-scoped sweep of a source that must be checked every run."""

    COMPETITOR = "COMPETITOR"
    """Activity by one configured competitor, searched by name and aliases.

    Port operators for Competitors & Infrastructure, logistics providers for
    Logistics: ``Competitor.monitored_by`` decides which domain searches whom."""

    ZONE = "ZONE"
    """Activity at one configured economic zone, searched by name and aliases."""

    INDICATOR = "INDICATOR"
    """Releases of one configured economic indicator, by name and aliases."""
