"""Numbers and dates the writer states must be ones it was given."""

import pytest

from daily_digest.reporting.grounding import (
    DateMention,
    Support,
    dates_in,
    normalise_number,
    numbers_in,
    unsupported_dates,
    unsupported_numbers,
)


class TestNumbers:
    def test_tokens_are_normalised(self) -> None:
        assert numbers_in("grew 4.0% to AED 1,730.5 billion, 30-year, 2026") == (
            "4",
            "1730.5",
            "30",
            "2026",
        )

    @pytest.mark.parametrize(
        ("token", "expected"), [("4.20", "4.2"), ("100", "100"), ("0.50", "0.5")]
    )
    def test_normalise(self, token: str, expected: str) -> None:
        assert normalise_number(token) == expected

    def test_short_integers_in_names_are_not_quantities(self) -> None:
        assert numbers_in("Q2 H1 CT2 E03-S1 9M") == ("9",)

    def test_a_decimal_after_letters_is_still_a_quantity(self) -> None:
        assert numbers_in("AED1.2bn and USD300m") == ("1.2", "300")

    def test_a_derived_number_is_unsupported(self) -> None:
        support = Support.from_texts("Actual 4.2 percent against a forecast of 4.0 percent.")
        assert unsupported_numbers("4.2%, above the 4% forecast", support) == ()
        assert unsupported_numbers("0.2 points above the forecast", support) == ("0.2",)

    def test_a_converted_unit_is_unsupported(self) -> None:
        support = Support.from_texts("1,730.5 AED billion")
        assert unsupported_numbers("AED 1.73 trillion", support) == ("1.73",)

    def test_each_unsupported_number_is_reported_once(self) -> None:
        assert unsupported_numbers("7 and 7 and 8", Support()) == ("7", "8")


class TestDates:
    def test_mention_forms(self) -> None:
        text = (
            "On 1 January 2027, September 24, 2026, from 5th of May, in October 2026 "
            "and 2026-09-24; not 31 February."
        )
        assert dates_in(text) == (
            DateMention("2026-09-24", 9, 24, 2026),
            DateMention("1 January 2027", 1, 1, 2027),
            DateMention("5th of May", 5, 5, None),
            DateMention("September 24, 2026", 9, 24, 2026),
            DateMention("October 2026", 10, None, 2026),
        )

    def test_abbreviated_months(self) -> None:
        assert dates_in("from 1 Oct. and Sept 30") == (
            DateMention("1 Oct", 10, 1, None),
            DateMention("Sept 30", 9, 30, None),
        )

    def test_support(self) -> None:
        support = Support.from_texts("Event date: 24 September 2026. Effective 1 January 2027.")
        assert unsupported_dates("from 24 September, 1 Jan 2027, in January 2027", support) == ()
        assert unsupported_dates("on 2 January and 24 September 2025", support) == (
            "2 January",
            "24 September 2025",
        )

    def test_a_month_and_year_needs_a_supplied_date_in_that_month(self) -> None:
        support = Support.from_texts("August 2026")
        assert unsupported_dates("in August 2026", support) == ()
        assert unsupported_dates("in July 2026", support) == ("July 2026",)

    def test_merge(self) -> None:
        merged = Support.from_texts("4.2 on 1 May 2026").merge(Support.from_texts("3.9"))
        assert unsupported_numbers("4.2 and 3.9", merged) == ()
        assert unsupported_dates("1 May", merged) == ()
