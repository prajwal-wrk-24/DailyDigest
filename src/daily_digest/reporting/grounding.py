"""Check that every number and date the writer states was supplied to it.

Numbers and dates are where a fluent summary goes wrong most quietly, so the
check is mechanical rather than a matter of reading well. Each entry's
supplied facts are its **support**; a number or a date in the writer's text
for that entry must appear in that support. A number worked out from supplied
figures - a difference, a percentage change, a converted unit - is not in the
support, and is refused as surely as an invented one.

Deliberately literal:

* A number is a run of digits, with thousands separators and a decimal part.
  A one- or two-digit integer attached to a preceding letter ("Q2", "CT2",
  "E03") is a name, not a quantity. Values compare after dropping separators and trailing zeros,
  so "4.0" and "4", or "1,730.5" and "1730.5", are the same number.
* A date is a day and month name (with or without a year), a month name and
  year, or an ISO date. A day and month match a supplied day and month; with a
  year they must match that full date.

Words for numbers ("two", "second") are not checked, and neither is a month
named without a day or year. The check is a floor, not a fact-checker.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Final

_NUMBER: Final = re.compile(r"(?<![0-9.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")
_SHORT_INTEGER: Final = re.compile(r"\d{1,2}")

_MONTHS: Final = {
    name: index
    for index, names in enumerate(
        (
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ),
        start=1,
    )
    for name in names
}
_MONTH: Final = r"(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_ORDINAL: Final = r"(?:st|nd|rd|th)?"
_DAY_MONTH: Final = re.compile(
    rf"\b(\d{{1,2}}){_ORDINAL}\s+(?:of\s+)?{_MONTH}(?:,?\s+(\d{{4}}))?\b", re.IGNORECASE
)
_MONTH_DAY: Final = re.compile(
    rf"\b{_MONTH}\s+(\d{{1,2}}){_ORDINAL}\b(?!\d)(?:,?\s+(\d{{4}}))?", re.IGNORECASE
)
_MONTH_YEAR: Final = re.compile(rf"\b{_MONTH}\s+(\d{{4}})\b", re.IGNORECASE)
_ISO: Final = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def normalise_number(token: str) -> str:
    """A number token in a canonical form: no separators, no trailing zeros."""
    try:
        value = Decimal(token.replace(",", ""))
    except InvalidOperation:  # pragma: no cover - the pattern only yields digits
        return token
    return format(value.normalize(), "f")


def numbers_in(text: str) -> tuple[str, ...]:
    """Every number token in ``text``, normalised, in order.

    A one- or two-digit integer written straight after a letter is part of a
    name - "Q2", "H1", "CT2", "E03" - and is skipped. Anything longer or with a
    decimal part is a quantity wherever it is written ("AED1.2bn")."""
    tokens = []
    for match in _NUMBER.finditer(text):
        token = match.group(1)
        start = match.start(1)
        if start > 0 and text[start - 1].isalpha() and _SHORT_INTEGER.fullmatch(token):
            continue
        tokens.append(normalise_number(token))
    return tuple(tokens)


@dataclass(frozen=True)
class DateMention:
    """One date stated in text. ``day`` or ``year`` is ``None`` when unstated."""

    text: str
    month: int
    day: int | None = None
    year: int | None = None


def _valid(year: int | None, month: int, day: int | None) -> bool:
    if day is None:
        return True
    try:
        date(year or 2000, month, day)
    except ValueError:
        return False
    return True


def _mention(text: str, month: str, day: str | None, year: str | None) -> DateMention:
    return DateMention(
        text, _MONTHS[month.lower()], int(day) if day else None, int(year) if year else None
    )


def dates_in(text: str) -> tuple[DateMention, ...]:
    """Every date mention in ``text``: day-month (with or without a year), or
    month-year, or ISO. A month-year inside a longer day-month-year is not
    counted twice."""
    mentions: list[DateMention] = []
    covered: list[tuple[int, int]] = []

    def _add(mention: DateMention, span: tuple[int, int]) -> None:
        if any(start <= span[0] and span[1] <= end for start, end in covered):
            return
        if _valid(mention.year, mention.month, mention.day):
            mentions.append(mention)
            covered.append(span)

    for match in _ISO.finditer(text):
        y, m, d = (int(g) for g in match.groups())
        if 1 <= m <= 12:
            _add(DateMention(match.group(0), m, d, y), match.span())
    for match in _DAY_MONTH.finditer(text):
        day_text, month_name, year_text = match.groups()
        _add(_mention(match.group(0), month_name, day_text, year_text), match.span())
    for match in _MONTH_DAY.finditer(text):
        month_name, day_text, year_text = match.groups()
        _add(_mention(match.group(0), month_name, day_text, year_text), match.span())
    for match in _MONTH_YEAR.finditer(text):
        month_name, year_text = match.groups()
        _add(_mention(match.group(0), month_name, None, year_text), match.span())
    return tuple(mentions)


@dataclass
class Support:
    """What one entry's supplied facts establish: its numbers and its dates."""

    numbers: set[str] = field(default_factory=set)
    full_dates: set[tuple[int, int, int]] = field(default_factory=set)
    day_months: set[tuple[int, int]] = field(default_factory=set)
    month_years: set[tuple[int, int]] = field(default_factory=set)

    @classmethod
    def from_texts(cls, *texts: str) -> "Support":
        support = cls()
        for text in texts:
            support.add_text(text)
        return support

    def add_text(self, text: str) -> None:
        self.numbers.update(numbers_in(text))
        for mention in dates_in(text):
            if mention.day is not None:
                self.day_months.add((mention.month, mention.day))
                if mention.year is not None:
                    self.full_dates.add((mention.year, mention.month, mention.day))
            if mention.year is not None:
                self.month_years.add((mention.year, mention.month))

    def merge(self, other: "Support") -> "Support":
        return Support(
            numbers=self.numbers | other.numbers,
            full_dates=self.full_dates | other.full_dates,
            day_months=self.day_months | other.day_months,
            month_years=self.month_years | other.month_years,
        )

    def supports_date(self, mention: DateMention) -> bool:
        if mention.day is None:
            assert mention.year is not None  # a month alone is never a mention
            return (mention.year, mention.month) in self.month_years
        if mention.year is None:
            return (mention.month, mention.day) in self.day_months
        return (mention.year, mention.month, mention.day) in self.full_dates


def unsupported_numbers(text: str, support: Support) -> tuple[str, ...]:
    """Numbers in ``text`` that the support does not contain, each once."""
    return tuple(dict.fromkeys(n for n in numbers_in(text) if n not in support.numbers))


def unsupported_dates(text: str, support: Support) -> tuple[str, ...]:
    """Date mentions in ``text`` that the support does not establish, each once."""
    return tuple(dict.fromkeys(m.text for m in dates_in(text) if not support.supports_date(m)))
