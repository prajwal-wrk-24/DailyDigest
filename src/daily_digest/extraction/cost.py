"""Cost estimation, isolated and configuration-driven.

One small pure function. Token prices live in ``config/models.yaml``
(``StageModelConfig.input_price_per_million_tokens`` /
``output_price_per_million_tokens``), never scattered through application
code (brief section 15). A stage whose pricing is unset reports ``0.0``
rather than a guessed number - this is not full financial accounting, just
enough to fill ``ProviderUsage.estimated_cost_usd`` when a rate is known.
"""

_TOKENS_PER_MILLION = 1_000_000


def estimate_cost_usd(
    *,
    input_tokens: int,
    output_tokens: int,
    input_price_per_million_tokens: float | None,
    output_price_per_million_tokens: float | None,
) -> float:
    """Estimate a call's cost from configured per-million-token rates.

    Returns ``0.0`` if either rate is unset, rather than estimating from a
    partial price - a half-known cost is not a useful number.
    """
    if input_price_per_million_tokens is None or output_price_per_million_tokens is None:
        return 0.0
    return (
        input_tokens * input_price_per_million_tokens
        + output_tokens * output_price_per_million_tokens
    ) / _TOKENS_PER_MILLION
