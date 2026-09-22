"""Ledger queries: single filters, combinations, and date ranges.

Search is deliberately literal - exact, case-insensitive membership. Semantic
matching and embeddings belong to a later milestone.
"""

from datetime import UTC, date, datetime

import pytest

from daily_digest.ledger import StoryLedger
from daily_digest.models import BusinessLine, IntelligenceDomain, StoryStatus
from tests.factories import make_story


@pytest.fixture
def populated(tmp_ledger: StoryLedger) -> StoryLedger:
    """Three stories spread across entities, types, domains and dates."""
    tmp_ledger.create_story(
        make_story(
            canonical_title="Carrier A service launch",
            entities=("Carrier A", "Jebel Ali"),
            geographies=("United Arab Emirates",),
            event_type="SERVICE_LAUNCH",
            intelligence_domains=(IntelligenceDomain.OCEAN_CARRIERS,),
            business_lines=(BusinessLine.PORTS,),
            corridors=("Gulf-North Europe",),
            event_date=date(2026, 1, 10),
            first_seen=datetime(2026, 1, 11, 8, 0, tzinfo=UTC),
            last_material_update=datetime(2026, 1, 11, 8, 0, tzinfo=UTC),
            current_status=StoryStatus.ACTIVE,
        )
    )
    tmp_ledger.create_story(
        make_story(
            canonical_title="Carrier B blank sailing",
            entities=("Carrier B",),
            geographies=("Oman",),
            event_type="BLANK_SAILING",
            intelligence_domains=(IntelligenceDomain.OCEAN_CARRIERS,),
            business_lines=(BusinessLine.MARINE_SERVICES,),
            corridors=("Gulf-Asia",),
            event_date=date(2026, 3, 15),
            first_seen=datetime(2026, 3, 16, 8, 0, tzinfo=UTC),
            last_material_update=datetime(2026, 3, 16, 8, 0, tzinfo=UTC),
            current_status=StoryStatus.MONITORING,
        )
    )
    tmp_ledger.create_story(
        make_story(
            canonical_title="Carrier A congestion",
            entities=("Carrier A",),
            geographies=("Saudi Arabia",),
            event_type="PORT_CONGESTION",
            intelligence_domains=(IntelligenceDomain.FREIGHT_SHIPPING_MARKETS,),
            business_lines=(BusinessLine.PORTS, BusinessLine.LOGISTICS),
            corridors=(),
            event_date=date(2026, 6, 1),
            first_seen=datetime(2026, 6, 2, 8, 0, tzinfo=UTC),
            last_material_update=datetime(2026, 6, 2, 8, 0, tzinfo=UTC),
            current_status=StoryStatus.CLOSED,
        )
    )
    return tmp_ledger


def titles(ledger: StoryLedger, **filters: object) -> set[str]:
    return {story.canonical_title for story in ledger.search(**filters)}  # type: ignore[arg-type]


class TestSingleFilters:
    def test_no_filters_returns_everything(self, populated: StoryLedger) -> None:
        assert len(populated.search()) == 3

    def test_by_entity(self, populated: StoryLedger) -> None:
        assert titles(populated, entity="Carrier A") == {
            "Carrier A service launch",
            "Carrier A congestion",
        }

    def test_entity_match_is_case_insensitive(self, populated: StoryLedger) -> None:
        assert len(populated.search(entity="carrier a")) == 2

    def test_entity_match_is_exact_not_substring(self, populated: StoryLedger) -> None:
        assert populated.search(entity="Carrier") == ()

    def test_by_event_type(self, populated: StoryLedger) -> None:
        assert titles(populated, event_type="BLANK_SAILING") == {"Carrier B blank sailing"}

    def test_by_domain(self, populated: StoryLedger) -> None:
        assert len(populated.search(domain=IntelligenceDomain.OCEAN_CARRIERS)) == 2

    def test_by_business_line(self, populated: StoryLedger) -> None:
        assert len(populated.search(business_line=BusinessLine.PORTS)) == 2

    def test_by_geography(self, populated: StoryLedger) -> None:
        assert titles(populated, geography="Oman") == {"Carrier B blank sailing"}

    def test_by_corridor(self, populated: StoryLedger) -> None:
        assert titles(populated, corridor="Gulf-Asia") == {"Carrier B blank sailing"}

    def test_by_status(self, populated: StoryLedger) -> None:
        assert titles(populated, status=StoryStatus.CLOSED) == {"Carrier A congestion"}

    def test_unmatched_filter_returns_nothing(self, populated: StoryLedger) -> None:
        assert populated.search(entity="Nobody") == ()


class TestDateRanges:
    def test_from_bound_is_inclusive(self, populated: StoryLedger) -> None:
        assert len(populated.search(event_date_from=date(2026, 3, 15))) == 2

    def test_to_bound_is_inclusive(self, populated: StoryLedger) -> None:
        assert len(populated.search(event_date_to=date(2026, 3, 15))) == 2

    def test_closed_window(self, populated: StoryLedger) -> None:
        assert titles(
            populated, event_date_from=date(2026, 2, 1), event_date_to=date(2026, 4, 1)
        ) == {"Carrier B blank sailing"}

    def test_window_with_no_matches(self, populated: StoryLedger) -> None:
        assert populated.search(event_date_from=date(2027, 1, 1)) == ()

    def test_first_seen_window_is_distinct_from_event_date(self, populated: StoryLedger) -> None:
        # Event date and when we first saw it are different axes; a weekly
        # digest queries the latter.
        assert titles(
            populated,
            first_seen_from=datetime(2026, 6, 1, tzinfo=UTC),
            first_seen_to=datetime(2026, 6, 30, tzinfo=UTC),
        ) == {"Carrier A congestion"}


class TestCombinations:
    def test_filters_combine_with_and(self, populated: StoryLedger) -> None:
        assert titles(populated, entity="Carrier A", event_type="PORT_CONGESTION") == {
            "Carrier A congestion"
        }

    def test_contradictory_filters_return_nothing(self, populated: StoryLedger) -> None:
        assert populated.search(entity="Carrier B", event_type="SERVICE_LAUNCH") == ()

    def test_the_candidate_matching_query(self, populated: StoryLedger) -> None:
        # Entity + event type + date window is what verification will use to
        # find stories a new candidate might belong to.
        assert titles(
            populated,
            entity="Carrier A",
            event_type="SERVICE_LAUNCH",
            event_date_from=date(2026, 1, 1),
            event_date_to=date(2026, 1, 31),
        ) == {"Carrier A service launch"}

    def test_domain_status_and_window(self, populated: StoryLedger) -> None:
        assert titles(
            populated,
            domain=IntelligenceDomain.OCEAN_CARRIERS,
            status=StoryStatus.MONITORING,
            event_date_from=date(2026, 1, 1),
        ) == {"Carrier B blank sailing"}


class TestOrdering:
    def test_results_keep_canonical_id_order(self, populated: StoryLedger) -> None:
        results = populated.search()

        assert [s.event_id for s in results] == sorted(s.event_id for s in results)


class TestUpperBoundExclusion:
    def test_first_seen_to_excludes_later_stories(self, populated: StoryLedger) -> None:
        assert titles(populated, first_seen_to=datetime(2026, 1, 31, tzinfo=UTC)) == {
            "Carrier A service launch"
        }
