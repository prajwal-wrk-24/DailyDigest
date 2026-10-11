"""The estimated cost of one provider request, as an immutable snapshot (ADR-0032).

Pure and ``Decimal``-only: no binary float touches money here. A request is *priced* only
when everything the arithmetic needs is known - the usage it depends on, the processing
tier, the context band, and a matching entry in ``config/pricing.yaml`` in force on the
day the request was made. Otherwise there is no estimate: the caller stores NULL, never
zero, because "unpriced" and "free" are different facts.

The result carries the exact rates, quantities and assumptions it used (``basis``), and the
caller stores them with the row. Nothing ever recomputes an old row from today's file.

A token-priced call::

    ordinary_input = input_tokens - cached_input_tokens - cache_write_tokens

    cost = ordinary_input    x input rate
         + cached_input      x cached-input rate
         + cache_write       x cache-write rate
         + output_tokens     x output rate          (per million tokens)

Reasoning tokens are already inside ``output_tokens`` and are never charged again. A
request-priced call is ``request_units x per-thousand-requests rate / 1000``.

The total is rounded once, to eight decimal places (``provider_calls.estimated_cost_usd`` is
``numeric(14, 8)``), with ``ROUND_HALF_EVEN`` (banker's rounding): an exact tie goes to the
even digit, so rounding does not drift upwards across many small calls.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Final

from daily_digest.config.schema import ContextBand, PriceEntry, PricingConfig
from daily_digest.telemetry.records import Observation

_PER_MILLION: Final = Decimal(1_000_000)
_PER_THOUSAND: Final = Decimal(1_000)
_EIGHT_PLACES: Final = Decimal("0.00000001")
"""The eight decimal places of ``provider_calls.estimated_cost_usd``."""
_DIGEST_LENGTH: Final = 8
"""Hex characters of the entry digest kept in ``pricing_version`` (32 bits: it tells apart
the few entries of one price file, it is not a security boundary)."""


@dataclass(frozen=True)
class Estimate:
    """An estimated cost and the snapshot that justifies it."""

    cost: Decimal
    version: str
    basis: dict[str, Any]


def estimate(config: PricingConfig, call: Observation, *, at: datetime) -> Estimate | None:
    """The estimate for ``call`` made at ``at``, or ``None`` when it cannot be priced."""
    day = at.astimezone(UTC).date()
    if call.model is not None:
        entry = config.entry_for(call.provider, call.model, call.service_tier, day)
        return _tokens(entry, call) if entry is not None and entry.bands else None
    entry = config.entry_for(call.provider, call.operation, None, day)
    return _requests(entry, call) if entry is not None and entry.requests is not None else None


def _version(entry: PriceEntry, band: ContextBand | None) -> str:
    """``provider/product/tier[/band]@effective_from#digest``.

    The readable part says which price; the digest says *exactly which version of it*, so
    rates edited in place under an unchanged ``effective_from`` can never share a version
    with the rates they replaced. The full snapshot stays in ``pricing_basis``.
    """
    parts = [entry.provider, entry.product, entry.service_tier or "none"]
    if band is not None:
        parts.append(band.name)
    return f"{'/'.join(parts)}@{entry.effective_from.isoformat()}#{entry_digest(entry)}"


def entry_digest(entry: PriceEntry) -> str:
    """A short, stable SHA-256 digest of what makes a price entry *this* price.

    It covers the identity (provider, product, tier, effective date), the source, every band
    and rate, and the request rate. It deliberately leaves out ``note`` (commentary) and
    ``retrieved_on`` (re-checking an unchanged price is not a price change; the snapshot on
    each row still records it). Rates are hashed by value (``2.0`` and ``2.00`` agree), and
    the digest is taken over canonical JSON, so YAML formatting and key order do not matter.
    """
    material = {
        "provider": entry.provider,
        "product": entry.product,
        "service_tier": entry.service_tier,
        "effective_from": entry.effective_from.isoformat(),
        "source": entry.source,
        "bands": [
            {
                "name": band.name,
                "max_input_tokens": band.max_input_tokens,
                "tokens": {
                    name: _canonical(value) for name, value in band.tokens.model_dump().items()
                },
            }
            for band in entry.bands
        ],
        "requests": (
            {"per_thousand_requests": _canonical(entry.requests.per_thousand_requests)}
            if entry.requests is not None
            else None
        ),
    }
    text = json.dumps(material, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_DIGEST_LENGTH]


def _canonical(rate: Decimal | None) -> str | None:
    """A rate by value, not by how it was written: ``2.0`` and ``2.00`` are one price."""
    return None if rate is None else format(rate.normalize(), "f")


def _band(entry: PriceEntry, input_tokens: int) -> ContextBand | None:
    for band in entry.bands:
        if band.max_input_tokens is None or input_tokens <= band.max_input_tokens:
            return band
    return None


def _rounded(cost: Decimal) -> Decimal:
    return cost.quantize(_EIGHT_PLACES, rounding=ROUND_HALF_EVEN)


def _tokens(entry: PriceEntry, call: Observation) -> Estimate | None:
    if call.input_tokens is None or call.output_tokens is None:
        return None
    band = _band(entry, call.input_tokens)
    if band is None:
        return None
    rates = band.tokens
    assumptions: list[str] = []
    cached = call.cached_input_tokens
    written = call.cache_write_tokens
    if cached is None:
        # A completed OpenAI response reports cached_tokens, so its absence is unknown, not
        # zero: cached input is priced at a tenth of ordinary input, and pricing a call
        # whose split is unknown would present a guess as an estimate. The usage stays on
        # the row; only the cost is left NULL.
        return None
    if written is None:
        written = 0
        assumptions.append("cache_write_tokens not reported: treated as 0 for pricing")
    if (cached > 0 and rates.cached_input_per_million is None) or (
        written > 0 and rates.cache_write_per_million is None
    ):
        return None  # a quantity with no configured rate is unpriced, not guessed
    ordinary = call.input_tokens - cached - written  # never negative: Observation checks it
    cached_rate = rates.cached_input_per_million or Decimal(0)
    write_rate = rates.cache_write_per_million or Decimal(0)
    cost = _rounded(
        (
            ordinary * rates.input_per_million
            + cached * cached_rate
            + written * write_rate
            + call.output_tokens * rates.output_per_million
        )
        / _PER_MILLION
    )
    basis: dict[str, Any] = {
        "kind": "tokens",
        "provider": entry.provider,
        "product": entry.product,
        "service_tier": entry.service_tier,
        "band": band.name,
        "max_input_tokens": band.max_input_tokens,
        "effective_from": entry.effective_from.isoformat(),
        "retrieved_on": entry.retrieved_on.isoformat(),
        "source": entry.source,
        "rates_per_million_tokens": {
            "input": str(rates.input_per_million),
            "cached_input": _text(rates.cached_input_per_million),
            "cache_write": _text(rates.cache_write_per_million),
            "output": str(rates.output_per_million),
        },
        "quantities": {
            "input_tokens": call.input_tokens,
            "ordinary_input_tokens": ordinary,
            "cached_input_tokens": cached,
            "cache_write_tokens": written,
            "output_tokens": call.output_tokens,
            "reasoning_tokens_within_output": call.reasoning_tokens,
        },
        "assumptions": assumptions,
    }
    return Estimate(cost, _version(entry, band), basis)


def _requests(entry: PriceEntry, call: Observation) -> Estimate | None:
    rate = entry.requests
    if rate is None or call.request_units is None:
        return None
    cost = _rounded(call.request_units * rate.per_thousand_requests / _PER_THOUSAND)
    basis: dict[str, Any] = {
        "kind": "requests",
        "provider": entry.provider,
        "product": entry.product,
        "effective_from": entry.effective_from.isoformat(),
        "retrieved_on": entry.retrieved_on.isoformat(),
        "source": entry.source,
        "rate_per_thousand_requests": str(rate.per_thousand_requests),
        "quantities": {"request_units": call.request_units},
        "assumptions": [],
    }
    return Estimate(cost, _version(entry, None), basis)


def _text(rate: Decimal | None) -> str | None:
    return str(rate) if rate is not None else None
