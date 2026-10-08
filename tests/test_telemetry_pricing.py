"""Estimated cost: Decimal arithmetic, the right band and tier, and an immutable snapshot."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from daily_digest.config.schema import PricingConfig
from daily_digest.telemetry.pricing import estimate
from daily_digest.telemetry.records import Observation
from tests.factories_telemetry import (
    STANDARD_PRICING,
    pricing,
    request_price,
    token_price,
)

AT = datetime(2026, 10, 7, 12, tzinfo=UTC)
EIGHT_PLACES = -8


def call(**changes: Any) -> Observation:
    fields: dict[str, Any] = {
        "provider": "openai",
        "operation": "responses",
        "model": "gpt-6-sol",
        "service_tier": "default",
        "success": True,
        "http_status": 200,
        "input_tokens": 100_000,
        "output_tokens": 100_000,
        "cached_input_tokens": 0,
        "cache_write_tokens": 0,
    }
    return Observation(**(fields | changes))


def cost(config: PricingConfig = STANDARD_PRICING, at: datetime = AT, **changes: Any) -> Decimal:
    priced = estimate(config, call(**changes), at=at)
    assert priced is not None
    return priced.cost


class TestTheFormula:
    def test_ordinary_input_and_output_are_priced_at_their_own_rates(self) -> None:
        # 100k ordinary input at $2.00 + 100k output at $10.00 per million.
        assert cost() == Decimal("1.20")

    def test_cached_input_is_split_out_at_the_cached_rate(self) -> None:
        # 60k ordinary x 2.00 + 40k cached x 0.20 per million; no output.
        assert cost(input_tokens=100_000, cached_input_tokens=40_000, output_tokens=0) == Decimal(
            "0.128"
        )

    def test_cache_writes_are_split_out_at_the_cache_write_rate(self) -> None:
        # 70k x 2.00 + 10k cached x 0.20 + 20k written x 2.50 per million.
        assert cost(
            input_tokens=100_000,
            cached_input_tokens=10_000,
            cache_write_tokens=20_000,
            output_tokens=0,
        ) == Decimal("0.192")

    def test_reasoning_tokens_are_not_charged_again(self) -> None:
        plain = cost(output_tokens=50_000)
        reasoning = cost(output_tokens=50_000, reasoning_tokens=45_000)
        assert plain == reasoning == Decimal("0.70")

    def test_the_result_is_exact_decimal_to_eight_places(self) -> None:
        # One token is a ten-millionth of a dollar at $0.10 per million: float would smear it.
        luna = pricing(
            token_price(
                "gpt-6-luna",
                bands=[
                    {
                        "name": "short",
                        "tokens": {"input_per_million": "0.10", "output_per_million": "0.50"},
                    }
                ],
            )
        )
        priced = estimate(luna, call(model="gpt-6-luna", input_tokens=1, output_tokens=0), at=AT)
        assert priced is not None
        assert priced.cost == Decimal("0.00000010")
        assert priced.cost.as_tuple().exponent == EIGHT_PLACES
        assert isinstance(priced.cost, Decimal)

    def test_an_unaccumulated_float_error_cannot_appear(self) -> None:
        assert cost(input_tokens=3, output_tokens=0, cached_input_tokens=0) == Decimal("0.00000600")

    def test_a_reported_zero_cache_read_is_priced_normally(self) -> None:
        priced = estimate(
            STANDARD_PRICING,
            call(cached_input_tokens=0, cache_write_tokens=0, output_tokens=0),
            at=AT,
        )
        assert priced is not None and priced.cost == Decimal("0.20")
        assert priced.basis["assumptions"] == []
        assert priced.basis["quantities"]["cached_input_tokens"] == 0

    def test_a_cache_read_count_that_was_not_reported_is_unknown_not_zero(self) -> None:
        # The input and output are known, but how much of the input was cached is not: cached
        # input costs a tenth of ordinary input, so any figure here would be a guess.
        assert estimate(STANDARD_PRICING, call(cached_input_tokens=None), at=AT) is None
        assert (
            estimate(STANDARD_PRICING, call(cached_input_tokens=None, cache_write_tokens=7), at=AT)
            is None
        )

    def test_a_missing_cache_write_count_is_priced_as_zero_and_says_so(self) -> None:
        priced = estimate(
            STANDARD_PRICING,
            call(cached_input_tokens=0, cache_write_tokens=None, output_tokens=0),
            at=AT,
        )
        assert priced is not None and priced.cost == Decimal("0.20")
        assert [a.split(":")[0] for a in priced.basis["assumptions"]] == [
            "cache_write_tokens not reported"
        ]

    def test_a_quantity_with_no_configured_rate_is_unpriced(self) -> None:
        bands = [
            {
                "name": "short",
                "tokens": {"input_per_million": "2.00", "output_per_million": "10.00"},
            }
        ]
        config = pricing(token_price(bands=bands))
        assert estimate(config, call(cached_input_tokens=5), at=AT) is None
        assert estimate(config, call(cache_write_tokens=5), at=AT) is None
        assert estimate(config, call(), at=AT) is not None  # nothing needs the missing rates


class TestContextBands:
    def test_the_short_band_covers_up_to_and_including_the_limit(self) -> None:
        priced = estimate(STANDARD_PRICING, call(input_tokens=272_000, output_tokens=0), at=AT)
        assert priced is not None and priced.basis["band"] == "short"
        assert priced.version.startswith("openai/gpt-6-sol/default/short@2020-01-01#")

    def test_one_token_over_the_limit_is_the_long_band(self) -> None:
        priced = estimate(STANDARD_PRICING, call(input_tokens=272_001, output_tokens=0), at=AT)
        assert priced is not None and priced.basis["band"] == "long"
        assert "/long@2020-01-01#" in priced.version
        assert priced.cost == Decimal("272001") * Decimal("4.00") / 1_000_000

    def test_the_band_is_chosen_on_total_input_cached_tokens_included(self) -> None:
        priced = estimate(
            STANDARD_PRICING,
            call(input_tokens=300_000, cached_input_tokens=290_000, output_tokens=0),
            at=AT,
        )
        assert priced is not None and priced.basis["band"] == "long"

    def test_input_beyond_every_bounded_band_is_unpriced(self) -> None:
        bands = [
            {
                "name": "short",
                "max_input_tokens": 100,
                "tokens": {"input_per_million": "1", "output_per_million": "1"},
            }
        ]
        assert estimate(pricing(token_price(bands=bands)), call(input_tokens=101), at=AT) is None


class TestWhichEntryApplies:
    def test_the_service_tier_must_match_what_the_response_reported(self) -> None:
        assert estimate(STANDARD_PRICING, call(service_tier="flex"), at=AT) is None
        assert estimate(STANDARD_PRICING, call(service_tier="priority"), at=AT) is None

    def test_a_response_that_reported_no_tier_is_unpriced_from_a_tiered_entry(self) -> None:
        assert estimate(STANDARD_PRICING, call(service_tier=None), at=AT) is None

    def test_a_tier_that_is_configured_is_priced_separately(self) -> None:
        config = pricing(
            token_price(tier="default"),
            token_price(
                tier="flex",
                bands=[
                    {
                        "name": "all",
                        "tokens": {"input_per_million": "1.00", "output_per_million": "5.00"},
                    }
                ],
            ),
        )
        assert cost(config, service_tier="default") == Decimal("1.20")
        assert cost(config, service_tier="flex") == Decimal("0.60")

    def test_the_model_must_be_configured(self) -> None:
        assert estimate(STANDARD_PRICING, call(model="gpt-9-unknown"), at=AT) is None

    def test_the_entry_in_force_on_the_day_is_used(self) -> None:
        later = token_price(
            effective_from="2026-12-01",
            bands=[
                {
                    "name": "short",
                    "tokens": {"input_per_million": "1.00", "output_per_million": "1.00"},
                }
            ],
        )
        config = pricing(token_price(effective_from="2026-10-01"), later)
        before = datetime(2026, 11, 30, 23, 59, tzinfo=UTC)
        after = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
        assert cost(config, at=before) == Decimal("1.20")
        assert cost(config, at=after) == Decimal("0.20")
        priced = estimate(config, call(), at=before)
        assert priced is not None and "@2026-10-01#" in priced.version

    def test_a_call_before_the_first_entry_is_unpriced(self) -> None:
        config = pricing(token_price(effective_from="2026-10-06"))
        assert estimate(config, call(), at=datetime(2026, 10, 5, 23, 59, tzinfo=UTC)) is None

    def test_the_day_is_the_utc_day(self) -> None:
        config = pricing(token_price(effective_from="2026-10-06"))
        late_in_dubai = datetime.fromisoformat("2026-10-06T02:00:00+04:00")  # 2026-10-05 22:00Z
        assert estimate(config, call(), at=late_in_dubai) is None

    def test_an_empty_price_list_prices_nothing(self) -> None:
        assert estimate(PricingConfig(prices=()), call(), at=AT) is None


class TestUnpricedMeansNullNeverZero:
    def test_unknown_usage_is_not_priced(self) -> None:
        assert estimate(STANDARD_PRICING, call(input_tokens=None), at=AT) is None
        assert estimate(STANDARD_PRICING, call(output_tokens=None), at=AT) is None

    def test_a_failure_with_no_usage_is_not_priced(self) -> None:
        failure = Observation(
            provider="openai",
            operation="responses",
            model="gpt-6-sol",
            success=False,
            error_type="timeout",
        )
        assert estimate(STANDARD_PRICING, failure, at=AT) is None


class TestRequestPricing:
    def brave(self, units: int | None) -> Observation:
        return Observation(
            provider="brave",
            operation="web_search",
            success=True,
            http_status=200,
            request_units=units,
        )

    def test_a_billable_request_costs_its_share_of_a_thousand(self) -> None:
        priced = estimate(STANDARD_PRICING, self.brave(1), at=AT)
        assert priced is not None
        assert priced.cost == Decimal("0.00500000")
        assert priced.version.startswith("brave/web_search/none@2020-01-01#")
        assert priced.basis["kind"] == "requests"
        assert priced.basis["rate_per_thousand_requests"] == "5.00"

    def test_a_known_zero_is_priced_as_a_real_zero(self) -> None:
        priced = estimate(STANDARD_PRICING, self.brave(0), at=AT)
        assert priced is not None and priced.cost == Decimal("0.00000000")

    def test_unknown_billing_is_unpriced(self) -> None:
        assert estimate(STANDARD_PRICING, self.brave(None), at=AT) is None

    def test_an_operation_with_no_entry_is_unpriced(self) -> None:
        assert estimate(pricing(token_price()), self.brave(1), at=AT) is None

    def test_a_token_priced_entry_does_not_price_a_request(self) -> None:
        config = pricing(request_price())
        assert estimate(config, call(), at=AT) is None


VERSION_SHAPE = r"^openai/gpt-6-sol/default/short@2026-10-06#[0-9a-f]{8}$"


def version_of(price: dict[str, Any]) -> str:
    priced = estimate(pricing(price), call(input_tokens=100, output_tokens=100), at=AT)
    assert priced is not None
    return priced.version


class TestThePricingVersionIdentifiesThePriceEntry:
    def entry(self, **changes: Any) -> dict[str, Any]:
        return token_price(effective_from="2026-10-06") | changes

    def test_it_names_the_price_and_ends_in_a_short_digest_of_the_entry(self) -> None:
        assert re.match(VERSION_SHAPE, version_of(self.entry()))

    def test_the_same_material_entry_has_the_same_version_however_it_is_written(self) -> None:
        plain = self.entry()
        # Keys in another order, rates written differently but equal in value, and the two
        # fields that are not part of the price: commentary and the re-check date.
        reordered = dict(reversed(list(plain.items())))
        reordered["bands"] = [
            {
                "tokens": dict(reversed(list(band["tokens"].items()))),
                **{k: v for k, v in band.items() if k != "tokens"},
            }
            for band in plain["bands"]
        ]
        reordered["bands"][0]["tokens"]["input_per_million"] = "2.0"
        reordered["note"] = "re-checked, unchanged"
        reordered["retrieved_on"] = "2026-12-31"

        assert version_of(reordered) == version_of(plain)

    def test_the_digest_is_a_fixed_sha256_not_pythons_salted_hash(self) -> None:
        # Pinned: it must be the same in every process and every Python run. A change to this
        # value means the canonical content of an entry changed, and every earlier row's
        # version would no longer be reproducible from the file.
        assert version_of(self.entry()) == "openai/gpt-6-sol/default/short@2026-10-06#202892d0"

    def test_a_rate_changed_under_the_same_effective_date_is_a_different_version(self) -> None:
        before = self.entry()
        after = self.entry()
        after["bands"][0] = {
            **after["bands"][0],
            "tokens": {**after["bands"][0]["tokens"], "output_per_million": "10.01"},
        }

        assert version_of(before) != version_of(after)
        assert version_of(before).split("#")[0] == version_of(after).split("#")[0]

    def test_a_changed_source_or_band_limit_or_other_band_is_a_different_version(self) -> None:
        base = version_of(self.entry())
        assert version_of(self.entry(source="https://example.test/other")) != base
        limited = self.entry()
        limited["bands"] = [
            {**limited["bands"][0], "max_input_tokens": 100_000},
            limited["bands"][1],
        ]
        assert version_of(limited) != base
        long_band = self.entry()
        long_band["bands"] = [
            long_band["bands"][0],
            {
                **long_band["bands"][1],
                "tokens": {**long_band["bands"][1]["tokens"], "input_per_million": "4.01"},
            },
        ]
        assert version_of(long_band) != base  # the entry is the unit, not just the band used

    def test_a_request_rate_has_its_own_digest(self) -> None:
        def brave(per_thousand: str) -> str:
            priced = estimate(
                pricing(request_price("2026-10-06", per_thousand)),
                Observation(
                    provider="brave",
                    operation="web_search",
                    success=True,
                    http_status=200,
                    request_units=1,
                ),
                at=AT,
            )
            assert priced is not None
            return priced.version

        assert re.match(r"^brave/web_search/none@2026-10-06#[0-9a-f]{8}$", brave("5.00"))
        assert brave("5.00") == brave("5.0")
        assert brave("5.00") != brave("6.00")

    def test_each_row_still_carries_the_complete_snapshot(self) -> None:
        priced = estimate(pricing(self.entry()), call(), at=AT)
        assert priced is not None
        assert priced.basis["rates_per_million_tokens"]["output"] == "10.00"
        assert priced.basis["effective_from"] == "2026-10-06"


class TestTheSnapshot:
    def test_the_basis_records_the_rates_quantities_and_source(self) -> None:
        priced = estimate(
            STANDARD_PRICING,
            call(
                input_tokens=1000,
                cached_input_tokens=100,
                cache_write_tokens=50,
                output_tokens=40,
                reasoning_tokens=10,
            ),
            at=AT,
        )
        assert priced is not None
        assert priced.basis["rates_per_million_tokens"] == {
            "input": "2.00",
            "cached_input": "0.20",
            "cache_write": "2.50",
            "output": "10.00",
        }
        assert priced.basis["quantities"] == {
            "input_tokens": 1000,
            "ordinary_input_tokens": 850,
            "cached_input_tokens": 100,
            "cache_write_tokens": 50,
            "output_tokens": 40,
            "reasoning_tokens_within_output": 10,
        }
        assert priced.basis["source"] == "https://example.test/pricing"
        assert priced.basis["service_tier"] == "default" and priced.basis["band"] == "short"

    def test_a_later_price_change_does_not_touch_an_estimate_already_made(self) -> None:
        first = estimate(STANDARD_PRICING, call(), at=AT)
        assert first is not None
        snapshot = (first.cost, first.version, dict(first.basis))

        changed = pricing(
            token_price(
                effective_from="2026-10-07",
                bands=[
                    {
                        "name": "short",
                        "tokens": {"input_per_million": "9.00", "output_per_million": "9.00"},
                    }
                ],
            ),
            token_price(effective_from="2020-01-01"),
        )
        second = estimate(changed, call(), at=AT)

        assert second is not None and second.cost == Decimal("1.80")
        assert (first.cost, first.version, first.basis) == snapshot  # the old snapshot stands
        assert first.cost == Decimal("1.20")

    def test_the_date_helper_is_a_plain_date(self) -> None:
        assert STANDARD_PRICING.entry_for("openai", "gpt-6-sol", "default", date(2026, 1, 1))
