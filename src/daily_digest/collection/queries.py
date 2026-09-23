"""Deterministic query construction.

Pure: configuration in, an ordered tuple of queries out. No network, no
model. Brief section 3 keeps deterministic work in Python, and a query set
that a person can read and predict is worth far more here than a clever one -
when a development is missed, the first question is "what did we actually
ask?", and the answer is written to every run directory.

Shipping & Maritime's set is built here from carriers, corridors and fixed
themes (Milestone 2). Every other monitoring domain's set is configuration
only (``config/monitoring_domains.yaml``): see
:func:`build_configured_queries`.
"""

import re
from typing import Final

from daily_digest.config.schema import (
    CarriersConfig,
    CorridorsConfig,
    MonitoringDomainConfig,
    MonitoringDomainsConfig,
    SourcesConfig,
)
from daily_digest.models.enums import MonitoringDomain, QueryKind
from daily_digest.models.search import SearchQuery

GULF_SCOPE: Final = '("Jebel Ali" OR "United Arab Emirates" OR Gulf OR "Middle East")'

THEMATIC_QUERIES: Final[tuple[tuple[str, str], ...]] = (
    (
        "service-change",
        f'container shipping ("port call" OR "service rotation" OR "new service" '
        f"OR suspended) {GULF_SCOPE}",
    ),
    (
        "alliance",
        f'container shipping (alliance OR "vessel sharing agreement" OR "slot charter") '
        f"{GULF_SCOPE}",
    ),
    (
        "surcharge",
        f'container shipping (surcharge OR "peak season surcharge" OR "rate increase") '
        f"{GULF_SCOPE}",
    ),
    (
        "insurance-risk",
        'shipping ("war risk" OR "marine insurance" OR premium) '
        '("Strait of Hormuz" OR "Red Sea" OR Gulf)',
    ),
    (
        "fleet-capacity",
        f'container shipping ("fleet order" OR newbuilding OR "vessel delivery" '
        f'OR "capacity deployment") {GULF_SCOPE}',
    ),
    (
        "jebel-ali-port",
        '"Jebel Ali" port container shipping (service OR volumes OR terminal OR congestion)',
    ),
    (
        "jebel-ali-carriers",
        '"Jebel Ali" (carrier OR liner OR vessel) (schedule OR omission OR "blank sailing")',
    ),
)
"""Themes the brief names, one query each.

Carriers are *not* crossed with themes. That product would be 35 queries for
this configuration and would grow multiplicatively with every addition, which
is exactly the combinatorial blow-up to avoid in a proof of concept.
"""

MANDATORY_SOURCE_TERMS: Final = "(shipping OR port OR container OR maritime OR logistics)"


def _slug(value: str) -> str:
    """A stable, filesystem-safe fragment of a name."""
    return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")


def build_shipping_queries(
    *,
    carriers: CarriersConfig,
    corridors: CorridorsConfig,
    sources: SourcesConfig,
    max_queries: int | None = None,
) -> tuple[SearchQuery, ...]:
    """Build the Shipping & Maritime query set.

    Ordered carrier, thematic, corridor, mandatory-source, and deterministic:
    the same configuration always yields the same queries in the same order,
    so two runs differ only in what the web returned.

    Args:
        max_queries: hard cap from ``CollectionConfig``. Applied last, so a
            low cap trims corridor and mandatory-source coverage rather than
            silently reshuffling priorities - and the run's coverage rows make
            any trimmed mandatory source visible.
    """
    queries: list[SearchQuery] = [
        SearchQuery(
            query_id=f"carrier:{_slug(carrier.name)}",
            text=f'"{carrier.name}" container shipping {GULF_SCOPE}',
            kind=QueryKind.CARRIER,
            subject=carrier.name,
        )
        for carrier in carriers.carriers
    ]

    queries.extend(
        SearchQuery(
            query_id=f"theme:{theme_id}",
            text=text,
            kind=QueryKind.THEMATIC,
            subject=theme_id,
        )
        for theme_id, text in THEMATIC_QUERIES
    )

    queries.extend(
        SearchQuery(
            query_id=f"corridor:{_slug(corridor.name)}",
            text=" ".join(f'"{term}"' for term in corridor.terms)
            + " container shipping (service OR route OR transit)",
            kind=QueryKind.CORRIDOR,
            subject=corridor.name,
        )
        for corridor in corridors.corridors
    )

    queries.extend(
        SearchQuery(
            query_id=f"source:{_slug(source.domain)}",
            text=f"site:{source.domain} {MANDATORY_SOURCE_TERMS}",
            kind=QueryKind.MANDATORY_SOURCE,
            subject=source.domain,
        )
        for source in sources.mandatory
    )

    if max_queries is not None:
        queries = queries[:max_queries]
    return tuple(queries)


class QueryBudgetError(ValueError):
    """The mandatory-source sweeps alone need more queries than the run cap.

    Raised rather than silently dropping a mandatory check: brief section 8
    makes those checks non-negotiable, so a budget too small to hold them is a
    configuration error to fix, not a run to degrade.
    """


def build_configured_queries(
    profile: MonitoringDomainConfig,
    *,
    sources: SourcesConfig,
    max_queries: int | None = None,
) -> tuple[SearchQuery, ...]:
    """Build a configuration-only query set for one monitoring domain.

    Mandatory-source sweeps come first and are **reserved**: the cap trims
    only the discretionary thematic queries, so a mandatory source is never
    dropped because the discretionary budget ran out.

    Args:
        sources: the mandatory sources this domain checks - already filtered
            with :meth:`SourcesConfig.for_domain`.
        max_queries: the run cap from ``CollectionConfig``.

    Raises:
        QueryBudgetError: the sweeps alone exceed ``max_queries``.
    """
    terms = f" {profile.source_sweep_terms}" if profile.source_sweep_terms else ""
    sweeps = [
        SearchQuery(
            query_id=f"source:{_slug(source.domain)}",
            text=f"site:{source.domain}{terms}",
            kind=QueryKind.MANDATORY_SOURCE,
            subject=source.domain,
        )
        for source in sources.mandatory
    ]
    themes = [
        SearchQuery(
            query_id=f"theme:{theme.id}",
            text=theme.text,
            kind=QueryKind.THEMATIC,
            subject=theme.id,
        )
        for theme in profile.thematic_queries
    ]

    if max_queries is not None:
        if len(sweeps) > max_queries:
            raise QueryBudgetError(
                f"{len(sweeps)} mandatory-source sweeps exceed the run cap of {max_queries}; "
                "raise collection.max_queries_per_run or check fewer sources"
            )
        themes = themes[: max_queries - len(sweeps)]
    return (*sweeps, *themes)


def build_domain_queries(
    domain: MonitoringDomain,
    *,
    domains: MonitoringDomainsConfig,
    sources: SourcesConfig,
    carriers: CarriersConfig,
    corridors: CorridorsConfig,
    max_queries: int | None = None,
) -> tuple[SearchQuery, ...]:
    """The full query set for one monitoring domain's run.

    The one place the domains differ in *how* queries are built. ``sources``
    is the whole configured set; it is narrowed to the domain here.
    """
    domain_sources = sources.for_domain(domain)
    if domain is MonitoringDomain.SHIPPING_MARITIME:
        return build_shipping_queries(
            carriers=carriers,
            corridors=corridors,
            sources=domain_sources,
            max_queries=max_queries,
        )
    return build_configured_queries(
        domains.get(domain), sources=domain_sources, max_queries=max_queries
    )
