"""Query construction: deterministic, bounded, and inspectable."""

from pathlib import Path

from daily_digest.collection.queries import build_shipping_queries
from daily_digest.config import (
    load_carriers_config,
    load_corridors_config,
    load_sources_config,
)
from daily_digest.config.schema import CarriersConfig, CorridorsConfig, SourcesConfig
from daily_digest.models.enums import MonitoringDomain, QueryKind
from daily_digest.models.search import SearchQuery
from tests.factories_search import make_carriers, make_corridors, make_sources

EXPECTED_THEME_COUNT = 7


def build(
    *,
    carriers: CarriersConfig | None = None,
    corridors: CorridorsConfig | None = None,
    sources: SourcesConfig | None = None,
    max_queries: int | None = None,
) -> tuple[SearchQuery, ...]:
    """The query set for a small default configuration."""
    return build_shipping_queries(
        carriers=carriers or make_carriers("Maersk", "MSC"),
        corridors=corridors or make_corridors("Gulf-Asia"),
        sources=sources or make_sources("wam.ae"),
        max_queries=max_queries,
    )


class TestStructure:
    def test_one_query_per_carrier(self) -> None:
        queries = build(carriers=make_carriers("Maersk", "MSC", "CMA CGM"))

        carrier_queries = [q for q in queries if q.kind is QueryKind.CARRIER]
        assert [q.subject for q in carrier_queries] == ["Maersk", "MSC", "CMA CGM"]

    def test_one_query_per_corridor(self) -> None:
        queries = build(corridors=make_corridors("Gulf-Asia", "Red Sea"))

        assert sum(1 for q in queries if q.kind is QueryKind.CORRIDOR) == 2

    def test_one_query_per_mandatory_source(self) -> None:
        queries = build(sources=make_sources("wam.ae", "gulfnews.com"))

        subjects = [q.subject for q in queries if q.kind is QueryKind.MANDATORY_SOURCE]
        assert subjects == ["wam.ae", "gulfnews.com"]

    def test_themes_are_independent_of_carrier_count(self) -> None:
        # Carriers are deliberately not crossed with themes: that product
        # grows multiplicatively and is the blow-up to avoid.
        few = build(carriers=make_carriers("Maersk"))
        many = build(carriers=make_carriers("A", "B", "C", "D", "E", "F"))

        for queries in (few, many):
            assert sum(1 for q in queries if q.kind is QueryKind.THEMATIC) == EXPECTED_THEME_COUNT

    def test_query_ids_are_unique(self) -> None:
        queries = build()

        ids = [q.query_id for q in queries]
        assert len(ids) == len(set(ids))

    def test_ordered_carrier_theme_corridor_source(self) -> None:
        kinds = [q.kind for q in build()]

        assert kinds[0] is QueryKind.CARRIER
        assert kinds[-1] is QueryKind.MANDATORY_SOURCE


class TestThemeCoverage:
    def test_every_theme_the_brief_names_is_present(self) -> None:
        ids = {q.query_id for q in build()}

        assert ids >= {
            "theme:service-change",
            "theme:alliance",
            "theme:surcharge",
            "theme:insurance-risk",
            "theme:fleet-capacity",
            "theme:jebel-ali-port",
            "theme:jebel-ali-carriers",
        }

    def test_carrier_queries_are_gulf_scoped(self) -> None:
        carrier = next(q for q in build() if q.kind is QueryKind.CARRIER)

        assert "Jebel Ali" in carrier.text

    def test_mandatory_source_queries_are_site_scoped(self) -> None:
        source = next(q for q in build() if q.kind is QueryKind.MANDATORY_SOURCE)

        assert source.text.startswith("site:wam.ae ")

    def test_corridor_terms_are_quoted_into_the_query(self) -> None:
        corridors = make_corridors()
        corridor = next(q for q in build(corridors=corridors) if q.kind is QueryKind.CORRIDOR)

        assert '"Gulf-Asia"' in corridor.text


class TestDeterminism:
    def test_same_configuration_yields_identical_queries(self) -> None:
        # Two runs must differ only in what the web returned.
        assert build() == build()

    def test_slugs_are_filesystem_safe(self) -> None:
        queries = build(carriers=make_carriers("A.P. Moller-Maersk / Sealand"))

        carrier = next(q for q in queries if q.kind is QueryKind.CARRIER)
        assert carrier.query_id == "carrier:a-p-moller-maersk-sealand"


class TestBudget:
    def test_max_queries_truncates(self) -> None:
        assert len(build(max_queries=4)) == 4

    def test_no_cap_returns_everything(self) -> None:
        assert len(build(max_queries=None)) == 1 + EXPECTED_THEME_COUNT + 1 + 1 + 1


class TestShippedConfiguration:
    def test_real_configuration_produces_the_expected_set(self, config_dir: Path) -> None:
        queries = build_shipping_queries(
            carriers=load_carriers_config(config_dir),
            corridors=load_corridors_config(config_dir).for_domain(
                MonitoringDomain.SHIPPING_MARITIME
            ),
            sources=load_sources_config(config_dir).for_domain(MonitoringDomain.SHIPPING_MARITIME),
        )

        counts = {kind: sum(1 for q in queries if q.kind is kind) for kind in QueryKind}
        assert counts == {
            QueryKind.CARRIER: 5,
            QueryKind.THEMATIC: 7,
            QueryKind.CORRIDOR: 3,
            QueryKind.MANDATORY_SOURCE: 4,
            QueryKind.COMPETITOR: 0,
            QueryKind.ZONE: 0,
            QueryKind.INDICATOR: 0,
        }
        assert len(queries) == 19

    def test_real_set_is_within_the_configured_cap(self, config_dir: Path) -> None:
        from daily_digest.config import load_app_config

        cap = load_app_config(config_dir).collection.max_queries_per_run
        queries = build_shipping_queries(
            carriers=load_carriers_config(config_dir),
            corridors=load_corridors_config(config_dir).for_domain(
                MonitoringDomain.SHIPPING_MARITIME
            ),
            sources=load_sources_config(config_dir).for_domain(MonitoringDomain.SHIPPING_MARITIME),
        )

        assert len(queries) <= cap
