"""Collapse search hits that are the same page before anything interprets them.

Two queries - a corridor theme and an operator theme, say - often return the
same article. Extracting it twice buys nothing and, before Milestone 5.4.1,
sent the same development down two independent verification paths. This is
the cheap half of within-run duplicate protection: pages that are literally
the same, recognised by :func:`~daily_digest.models.search.canonical_url`.
Different pages describing one development are a separate problem, handled
after extraction by ``verification.consolidation`` (ADR-0019).

Nothing is thrown away: every query that surfaced a page stays attached to
the hit that is kept, so provenance survives the collapse.
"""

from daily_digest.models.search import ResultOrigin, SearchResult


def deduplicate_results(
    results: tuple[SearchResult, ...],
) -> tuple[tuple[SearchResult, tuple[ResultOrigin, ...]], ...]:
    """Each distinct page once, with the origins of every repeat of it.

    The first occurrence is kept - collection order is query-plan order, so
    this is deterministic - and the result order is that of first
    occurrence. A page seen once is returned with no duplicates, unchanged.
    """
    kept: dict[str, SearchResult] = {}
    duplicates: dict[str, list[ResultOrigin]] = {}
    for result in results:
        key = result.canonical_url
        if key in kept:
            duplicates[key].append(result.origin)
        else:
            kept[key] = result
            duplicates[key] = []
    return tuple((result, tuple(duplicates[key])) for key, result in kept.items())
