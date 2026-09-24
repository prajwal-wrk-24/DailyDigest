"""Verification evidence: what Python searches for, and what it assembles.

Python constructs and executes the queries; the model never browses. These
tests pin the query budget and the shape of the packet, and prove a failing
search degrades the evidence rather than losing the candidate.
"""

import httpx
import pytest

from daily_digest.config.schema import VerificationConfig
from daily_digest.providers.brave import BraveSearchProvider
from daily_digest.verification.evidence import EvidenceGatherer, build_verification_queries
from tests.factories import make_candidate, make_source, make_story
from tests.factories_extraction import make_carriers_config, make_sources_config
from tests.factories_search import brave_payload, brave_result, json_response


def gatherer_for(
    *responses: httpx.Response, config: VerificationConfig | None = None
) -> tuple[EvidenceGatherer, list[httpx.Request]]:
    requests: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    from pydantic import SecretStr

    provider = BraveSearchProvider(
        SecretStr("test-brave-key-not-a-real-credential"),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )
    return (
        EvidenceGatherer(
            provider,
            carriers=make_carriers_config(),
            sources=make_sources_config(),
            config=config or VerificationConfig(),
        ),
        requests,
    )


class TestQueryConstruction:
    def test_the_first_query_targets_the_event_itself(self) -> None:
        candidate = make_candidate(headline="Maersk launches a new Jebel Ali service")

        queries = build_verification_queries(
            candidate, carriers=make_carriers_config(), sources=make_sources_config(), max_queries=3
        )

        assert "Maersk launches" in queries[0]
        assert " a " not in f" {queries[0]} "

    def test_a_configured_carrier_gets_a_primary_source_query(self) -> None:
        candidate = make_candidate(entities=("Maersk",))

        queries = build_verification_queries(
            candidate, carriers=make_carriers_config(), sources=make_sources_config(), max_queries=3
        )

        assert any(query.startswith("site:maersk.com") for query in queries)

    def test_an_alias_also_resolves_to_the_official_domain(self) -> None:
        candidate = make_candidate(entities=("ONE",))

        queries = build_verification_queries(
            candidate, carriers=make_carriers_config(), sources=make_sources_config(), max_queries=3
        )

        assert any(query.startswith("site:one-line.com") for query in queries)

    def test_an_unconfigured_entity_gets_no_primary_source_query(self) -> None:
        candidate = make_candidate(entities=("Some Unlisted Operator",))

        queries = build_verification_queries(
            candidate, carriers=make_carriers_config(), sources=make_sources_config(), max_queries=3
        )

        assert not any(query.startswith("site:") for query in queries)

    def test_thin_evidence_earns_a_third_recency_query(self) -> None:
        candidate = make_candidate(entities=("Maersk",), sources=(make_source(),))

        queries = build_verification_queries(
            candidate, carriers=make_carriers_config(), sources=make_sources_config(), max_queries=3
        )

        assert len(queries) == 3
        assert queries[2].endswith("latest")

    def test_well_sourced_candidates_skip_the_recency_query(self) -> None:
        candidate = make_candidate(
            entities=("Maersk",),
            sources=(
                make_source(url="https://a.example.com/1"),
                make_source(url="https://b.example.com/2"),
                make_source(url="https://c.example.com/3"),
            ),
        )

        queries = build_verification_queries(
            candidate, carriers=make_carriers_config(), sources=make_sources_config(), max_queries=3
        )

        assert len(queries) == 2

    def test_the_budget_is_respected(self) -> None:
        candidate = make_candidate(entities=("Maersk",), sources=(make_source(),))

        assert (
            len(
                build_verification_queries(
                    candidate,
                    carriers=make_carriers_config(),
                    sources=make_sources_config(),
                    max_queries=1,
                )
            )
            == 1
        )

    def test_a_zero_budget_issues_nothing(self) -> None:
        assert (
            build_verification_queries(
                make_candidate(),
                carriers=make_carriers_config(),
                sources=make_sources_config(),
                max_queries=0,
            )
            == ()
        )

    def test_queries_are_deterministic(self) -> None:
        candidate = make_candidate(entities=("Maersk",))

        first = build_verification_queries(
            candidate, carriers=make_carriers_config(), sources=make_sources_config(), max_queries=3
        )
        second = build_verification_queries(
            candidate, carriers=make_carriers_config(), sources=make_sources_config(), max_queries=3
        )

        assert first == second


class TestGathering:
    def test_collects_results_and_shortlists_stories(self) -> None:
        gatherer, requests = gatherer_for(json_response(brave_payload(brave_result())))
        story = make_story()

        packet = gatherer.gather(make_candidate(), stories=[story])

        assert packet.verification_results
        assert packet.shortlist_ids == (story.event_id,)
        assert packet.queries_issued
        assert len(requests) == len(packet.queries_issued)

    def test_no_prior_stories_yields_an_empty_shortlist(self) -> None:
        gatherer, _ = gatherer_for(json_response(brave_payload(brave_result())))

        packet = gatherer.gather(make_candidate(), stories=[])

        assert packet.shortlist == ()
        assert packet.shortlist_ids == ()

    def test_the_shortlist_is_capped_by_configuration(self) -> None:
        gatherer, _ = gatherer_for(
            json_response(brave_payload(brave_result())),
            config=VerificationConfig(max_shortlist_stories=2),
        )
        stories = [make_story() for _ in range(6)]

        packet = gatherer.gather(make_candidate(), stories=stories)

        assert len(packet.shortlist) == 2

    def test_a_failed_search_degrades_evidence_rather_than_losing_the_candidate(self) -> None:
        gatherer, _ = gatherer_for(httpx.Response(401, text="{}"))

        packet = gatherer.gather(make_candidate(), stories=[])

        assert packet.verification_results == ()
        assert packet.candidate is not None

    def test_the_search_budget_bounds_the_requests_made(self) -> None:
        gatherer, requests = gatherer_for(
            json_response(brave_payload(brave_result())),
            config=VerificationConfig(max_searches_per_candidate=1),
        )

        gatherer.gather(make_candidate(entities=("Maersk",)), stories=[])

        assert len(requests) == 1


def test_verification_searches_are_not_freshness_limited() -> None:
    # Confirming an event often means finding the original announcement,
    # which predates the coverage that surfaced it.
    gatherer, requests = gatherer_for(json_response(brave_payload(brave_result())))

    gatherer.gather(make_candidate(), stories=[])

    assert "freshness" not in str(requests[0].url)


@pytest.mark.parametrize("entity", ["Maersk", "maersk", "MAERSK"])
def test_carrier_matching_is_case_insensitive(entity: str) -> None:
    queries = build_verification_queries(
        make_candidate(entities=(entity,)),
        carriers=make_carriers_config(),
        sources=make_sources_config(),
        max_queries=3,
    )

    assert any(query.startswith("site:maersk.com") for query in queries)
