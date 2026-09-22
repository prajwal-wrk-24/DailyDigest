"""Live Brave Search check. Never runs in CI.

Deselected by default via ``-m "not integration"`` in ``pyproject.toml``, and
skipped even then without a key. Run it deliberately:

    BRAVE_SEARCH_API_KEY=... pytest -m integration

One query, three results, to keep the cost of running it near zero.
"""

import os

import pytest

from daily_digest.providers.base import SearchRequest
from daily_digest.providers.brave import BraveSearchProvider

pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    not os.environ.get("BRAVE_SEARCH_API_KEY"),
    reason="BRAVE_SEARCH_API_KEY is not set",
)
def test_live_shipping_search_returns_normalised_results() -> None:
    from daily_digest.config import Settings

    with BraveSearchProvider(Settings().brave_search_api_key) as provider:
        response = provider.search(
            SearchRequest(query='"Jebel Ali" container shipping service', max_results=3),
            query_id="integration:jebel-ali",
        )

    assert response.provider == "brave"
    assert response.results, "expected at least one result for a broad shipping query"
    for result in response.results:
        assert result.title
        assert str(result.url).startswith("http")
        assert result.retrieved_at.tzinfo is not None
