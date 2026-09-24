"""CandidateExtractor: registry enforcement, fallback substitution, date
parsing, validation-as-schema-failure, and usage aggregation.

Every test drives a mocked ``OpenAIProvider`` on ``httpx.MockTransport`` -
nothing here touches the network.
"""

from datetime import date

import httpx
import pytest
from pydantic import ValidationError

from daily_digest.config.schema import (
    CorridorsConfig,
    EventTypesConfig,
    SourcesConfig,
    StageModelConfig,
)
from daily_digest.extraction.extractor import (
    CandidateExtractor,
    ExtractionAssemblyError,
    parse_possible_event_date,
)
from daily_digest.models.enums import CollectionMethod, IntelligenceDomain, SourceTier, SourceType
from daily_digest.providers.openai import OpenAIProvider
from tests.factories_extraction import (
    make_corridors_config,
    make_event_types,
    make_profile,
    make_search_query,
    make_search_result,
    make_sources_config,
    mock_openai_provider,
)
from tests.factories_openai import openai_output_text, openai_response
from tests.factories_search import json_response


def make_extractor(
    provider: OpenAIProvider,
    *,
    event_types: EventTypesConfig | None = None,
    corridors: CorridorsConfig | None = None,
    sources: SourcesConfig | None = None,
    pricing: StageModelConfig | None = None,
    prompts_dir: str = "prompts",
) -> CandidateExtractor:
    return CandidateExtractor(
        provider,
        profile=make_profile(),
        event_types=event_types or make_event_types(),
        corridors=corridors or make_corridors_config(),
        sources=sources or make_sources_config(),
        prompts_dir=prompts_dir,
        pricing=pricing,
    )


def _outcome(**overrides: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "is_candidate": True,
        "headline": "Maersk adds Jebel Ali call",
        "summary": "A weekly service change.",
        "possible_event_date": "2026-02-24",
        "entities": ("Maersk",),
        "countries": ("United Arab Emirates",),
        "business_lines": (),
        "event_type": "SERVICE_LAUNCH",
        "corridors": (),
        "reason_for_candidate": "Concrete service change.",
    }
    return fields | overrides


class TestParsePossibleEventDate:
    def test_valid_iso_date(self) -> None:
        assert parse_possible_event_date("2026-02-24") == date(2026, 2, 24)

    def test_none_is_none(self) -> None:
        assert parse_possible_event_date(None) is None

    def test_blank_is_none(self) -> None:
        assert parse_possible_event_date("") is None

    def test_unparseable_text_is_none_not_an_error(self) -> None:
        # Mirrors Brave's own defensive date parsing: uncertain beats wrong.
        assert parse_possible_event_date("sometime last spring") is None


class TestNoCandidateDecision:
    def test_valid_no_candidate_produces_no_candidate_and_no_error(self) -> None:
        provider = mock_openai_provider(
            json_response(
                openai_response(
                    output=[
                        openai_output_text(
                            _outcome(
                                is_candidate=False,
                                headline=None,
                                summary=None,
                                possible_event_date=None,
                                event_type=None,
                                reason_for_candidate=None,
                            )
                        )
                    ]
                )
            )
        )
        extractor = make_extractor(provider)

        decision, usage = extractor.extract_one(make_search_result())

        assert decision.is_candidate is False
        assert decision.candidate is None
        assert usage.model_calls == 1


class TestSuccessfulExtraction:
    def test_produces_a_valid_candidate(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result())

        assert decision.is_candidate is True
        assert decision.candidate is not None
        assert decision.candidate.headline == "Maersk adds Jebel Ali call"
        assert decision.candidate.event_type == "SERVICE_LAUNCH"

    def test_candidate_id_is_freshly_minted_not_from_the_model(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.candidate_id.startswith("cnd_")

    def test_publication_date_comes_from_the_search_result_not_the_model(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(
            make_search_result(publication_date=date(2026, 2, 20))
        )

        assert decision.candidate is not None
        assert decision.candidate.publication_date == date(2026, 2, 20)

    def test_publication_date_absent_on_the_result_stays_absent_on_the_candidate(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result(publication_date=None))

        assert decision.candidate is not None
        assert decision.candidate.publication_date is None

    def test_possible_event_date_is_parsed_from_the_model(self) -> None:
        provider = mock_openai_provider(
            json_response(
                openai_response(
                    output=[openai_output_text(_outcome(possible_event_date="2026-01-15"))]
                )
            )
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.possible_event_date == date(2026, 1, 15)

    def test_collection_method_is_always_search(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.collection_method is CollectionMethod.SEARCH

    def test_query_context_is_accepted_without_error(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result(), query=make_search_query())

        assert decision.is_candidate is True


class TestEventTypeRegistryEnforcement:
    def test_configured_event_type_is_used_directly(self) -> None:
        provider = mock_openai_provider(
            json_response(
                openai_response(output=[openai_output_text(_outcome(event_type="BLANK_SAILING"))])
            )
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.event_type == "BLANK_SAILING"
        assert decision.used_fallback_event_type is False

    def test_unconfigured_event_type_falls_back(self) -> None:
        provider = mock_openai_provider(
            json_response(
                openai_response(output=[openai_output_text(_outcome(event_type="NOT_A_REAL_TYPE"))])
            )
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.event_type == "OTHER_SHIPPING_EVENT"
        assert decision.used_fallback_event_type is True

    def test_intelligence_domain_is_derived_from_the_resolved_event_type(self) -> None:
        provider = mock_openai_provider(
            json_response(
                openai_response(output=[openai_output_text(_outcome(event_type="NOT_A_REAL_TYPE"))])
            )
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result())

        assert decision.candidate is not None
        assert decision.candidate.intelligence_domain is IntelligenceDomain.OCEAN_CARRIERS

    def test_no_fallback_and_no_match_raises_assembly_error(self) -> None:
        # A taxonomy with no is_fallback member at all.
        no_fallback_types = EventTypesConfig.model_validate(
            {"event_types": [{"id": "SERVICE_LAUNCH", "label": "x", "domain": "OCEAN_CARRIERS"}]}
        )
        provider = mock_openai_provider(
            json_response(
                openai_response(output=[openai_output_text(_outcome(event_type="NOT_A_REAL_TYPE"))])
            )
        )
        extractor = make_extractor(provider, event_types=no_fallback_types)

        with pytest.raises(ExtractionAssemblyError, match="no fallback"):
            extractor.extract_one(make_search_result())


class TestSourceClassification:
    def test_matches_a_configured_mandatory_source(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(
            provider,
            sources=make_sources_config("example-shipping-news.com"),
        )

        decision, _usage = extractor.extract_one(
            make_search_result(url="https://www.example-shipping-news.com/a")
        )

        assert decision.candidate is not None
        source = decision.candidate.sources[0]
        assert source.tier is SourceTier.TIER_1
        assert source.source_type is SourceType.GOVERNMENT

    def test_unmatched_domain_gets_an_honest_default(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider, sources=make_sources_config("wam.ae"))

        decision, _usage = extractor.extract_one(
            make_search_result(url="https://www.some-random-blog.example/a")
        )

        assert decision.candidate is not None
        source = decision.candidate.sources[0]
        assert source.tier is SourceTier.TIER_3
        assert source.source_type is SourceType.OTHER

    def test_missing_publisher_falls_back_to_unknown(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        decision, _usage = extractor.extract_one(make_search_result(publisher=None))

        assert decision.candidate is not None
        assert decision.candidate.sources[0].publisher == "Unknown"


class TestValidationFailureIsASchemaFailure:
    def test_blank_headline_raises_validation_error(self) -> None:
        # is_candidate=True but no usable headline: a well-formed
        # ExtractionOutcome that still cannot become a valid CandidateEvent.
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome(headline=None))]))
        )
        extractor = make_extractor(provider)

        with pytest.raises(ValidationError, match="headline"):
            extractor.extract_one(make_search_result())


class TestExtractAll:
    def test_processes_every_result(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        result = extractor.extract_all(
            (
                make_search_result(query_id="a"),
                make_search_result(query_id="b", url="https://www.example-news.com/other"),
            )
        )

        assert len(result.decisions) == 2
        assert len(result.candidates) == 2

    def test_a_provider_failure_is_recorded_and_the_batch_continues(self) -> None:
        provider = mock_openai_provider(httpx.Response(401, text="{}"), max_attempts=1)
        extractor = make_extractor(provider)

        result = extractor.extract_all((make_search_result(query_id="a"),))

        assert result.decisions == ()
        assert len(result.errors) == 1
        assert result.errors[0].error_type == "ProviderAuthError"

    def test_a_schema_failure_is_recorded_and_the_batch_continues(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome(headline=None))]))
        )
        extractor = make_extractor(provider)

        result = extractor.extract_all((make_search_result(query_id="a"),))

        assert result.decisions == ()
        assert len(result.errors) == 1
        assert result.errors[0].error_type == "ValidationError"

    def test_mixed_success_and_failure(self) -> None:
        provider = mock_openai_provider(
            httpx.Response(401, text="{}"),
            json_response(openai_response(output=[openai_output_text(_outcome())])),
            max_attempts=1,
        )
        extractor = make_extractor(provider)

        result = extractor.extract_all(
            (
                make_search_result(query_id="a"),
                make_search_result(query_id="b", url="https://www.example-news.com/other"),
            )
        )

        assert len(result.errors) == 1
        assert len(result.decisions) == 1

    def test_usage_is_aggregated_across_calls(self) -> None:
        payload = json_response(
            openai_response(
                output=[openai_output_text(_outcome())],
                usage={
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "input_tokens_details": {"cached_tokens": 5},
                },
            )
        )
        provider = mock_openai_provider(payload)
        extractor = make_extractor(provider)

        result = extractor.extract_all(
            (
                make_search_result(query_id="a"),
                make_search_result(query_id="b", url="https://www.example-news.com/other"),
            )
        )

        assert result.usage.input_tokens == 200
        assert result.usage.output_tokens == 40
        assert result.usage.cached_tokens == 10

    def test_usage_model_reflects_what_actually_responded(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        result = extractor.extract_all((make_search_result(),))

        assert result.usage.model == "gpt-6-luna"

    def test_usage_model_is_none_when_every_call_failed(self) -> None:
        provider = mock_openai_provider(httpx.Response(401, text="{}"), max_attempts=1)
        extractor = make_extractor(provider)

        result = extractor.extract_all((make_search_result(),))

        assert result.usage.model is None

    def test_estimated_cost_uses_configured_pricing(self) -> None:
        payload = json_response(
            openai_response(
                output=[openai_output_text(_outcome())],
                usage={"input_tokens": 1000, "output_tokens": 500, "input_tokens_details": {}},
            )
        )
        provider = mock_openai_provider(payload)
        pricing = StageModelConfig(
            provider="openai",
            model="gpt-6-luna",
            input_price_per_million_tokens=2.0,
            output_price_per_million_tokens=8.0,
        )
        extractor = make_extractor(provider, pricing=pricing)

        result = extractor.extract_all((make_search_result(),))

        # (1000 * 2.0 + 500 * 8.0) / 1_000_000
        assert result.usage.estimated_cost_usd == pytest.approx(0.006)

    def test_estimated_cost_is_zero_without_configured_pricing(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        result = extractor.extract_all((make_search_result(),))

        assert result.usage.estimated_cost_usd == 0.0

    def test_no_candidate_count(self) -> None:
        provider = mock_openai_provider(
            json_response(
                openai_response(
                    output=[
                        openai_output_text(
                            _outcome(
                                is_candidate=False,
                                headline=None,
                                summary=None,
                                possible_event_date=None,
                                event_type=None,
                                reason_for_candidate=None,
                            )
                        )
                    ]
                )
            )
        )
        extractor = make_extractor(provider)

        result = extractor.extract_all((make_search_result(),))

        assert result.no_candidate_count == 1
        assert result.candidates == ()

    def test_run_result_has_its_own_run_id_distinct_from_per_call_usage(self) -> None:
        provider = mock_openai_provider(
            json_response(openai_response(output=[openai_output_text(_outcome())]))
        )
        extractor = make_extractor(provider)

        result = extractor.extract_all((make_search_result(),))

        assert result.usage.run_id == result.run_id
