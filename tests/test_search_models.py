"""Search contracts: shape, date discipline, and what they are not."""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from daily_digest.models import CandidateEvent, ProviderUsage, new_research_run_id
from daily_digest.models.enums import QueryKind
from daily_digest.models.search import (
    CollectionError,
    CollectionResult,
    SearchQuery,
    SearchResult,
)

NOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


def make_result(**overrides: object) -> SearchResult:
    fields: dict[str, object] = {
        "title": "Carrier adds Jebel Ali call",
        "url": "https://example.com/a",
        "publisher": "Example",
        "snippet": "A weekly service.",
        "publication_date": date(2026, 2, 25),
        "retrieved_at": NOW,
        "provider": "brave",
        "query_id": "carrier:maersk",
    }
    return SearchResult(**(fields | overrides))


class TestSearchResult:
    def test_valid_construction(self) -> None:
        assert make_result().provider == "brave"

    def test_publication_date_is_optional(self) -> None:
        assert make_result(publication_date=None).publication_date is None

    def test_publication_date_and_retrieval_time_are_separate(self) -> None:
        # The distinction the whole recycled-coverage check turns on.
        result = make_result(publication_date=date(2025, 8, 1))

        assert result.publication_date != result.retrieved_at.date()

    def test_naive_retrieval_timestamp_rejected(self) -> None:
        with pytest.raises(ValidationError, match="timezone-aware"):
            make_result(retrieved_at=datetime(2026, 3, 1, 9, 0))

    def test_invalid_url_rejected(self) -> None:
        with pytest.raises(ValidationError, match="url"):
            make_result(url="not-a-url")

    def test_blank_title_rejected(self) -> None:
        with pytest.raises(ValidationError):
            make_result(title="")

    def test_snippet_defaults_to_empty(self) -> None:
        fields = {
            "title": "t",
            "url": "https://e.com/a",
            "retrieved_at": NOW,
            "provider": "brave",
            "query_id": "q",
        }
        assert SearchResult(**fields).snippet == ""

    def test_is_frozen(self) -> None:
        with pytest.raises(ValidationError):
            make_result().title = "changed"  # type: ignore[misc]

    def test_is_not_a_candidate_event(self) -> None:
        # Turning retrieved material into a proposed development is
        # Milestone 3's job; conflating them would let a retrieval bug
        # masquerade as an extraction bug.
        assert not issubclass(SearchResult, CandidateEvent)
        assert not hasattr(make_result(), "intelligence_domain")
        assert not hasattr(make_result(), "event_type")


class TestSearchQuery:
    def test_valid_construction(self) -> None:
        query = SearchQuery(query_id="carrier:maersk", text="Maersk", kind=QueryKind.CARRIER)

        assert query.subject is None

    def test_blank_text_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SearchQuery(query_id="q", text="", kind=QueryKind.THEMATIC)

    def test_unknown_kind_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SearchQuery(query_id="q", text="t", kind="GUESSING")


class TestCollectionResult:
    def _usage(self) -> ProviderUsage:
        return ProviderUsage(run_id=new_research_run_id(), provider="brave", stage="collection")

    def test_counts_are_derived_from_contents(self) -> None:
        result = CollectionResult(
            run_id="run_1",
            queries=(SearchQuery(query_id="q", text="t", kind=QueryKind.THEMATIC),),
            results=(make_result(), make_result(url="https://e.com/2")),
            usage=self._usage(),
        )

        assert result.query_count == 1
        assert result.result_count == 2

    def test_empty_run_is_valid(self) -> None:
        result = CollectionResult(run_id="run_1", usage=self._usage())

        assert result.query_count == 0
        assert result.result_count == 0

    def test_errors_are_structured(self) -> None:
        error = CollectionError(query_id="q", error_type="ProviderAuthError", message="401")

        assert error.error_type == "ProviderAuthError"

    def test_collections_are_tuples(self) -> None:
        result = CollectionResult(run_id="run_1", usage=self._usage())

        assert isinstance(result.results, tuple)
        assert isinstance(result.coverage, tuple)
