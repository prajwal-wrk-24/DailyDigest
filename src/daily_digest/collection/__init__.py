"""Retrieval of external source material.

Produces transient collection data only. Nothing here writes to the Story
Ledger, and nothing here calls a language model - that is the point of the
stage (ADR-0008).
"""

from daily_digest.collection.artifacts import (
    run_directory,
    write_raw_payload,
    write_run_artifacts,
)
from daily_digest.collection.queries import build_shipping_queries
from daily_digest.collection.runner import ShippingCollector, research_run_for

__all__ = [
    "ShippingCollector",
    "build_shipping_queries",
    "research_run_for",
    "run_directory",
    "write_raw_payload",
    "write_run_artifacts",
]
