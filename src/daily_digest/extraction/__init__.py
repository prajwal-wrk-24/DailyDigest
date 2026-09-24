"""Candidate event extraction from retrieved search results.

Converts a normalised ``SearchResult`` into a validated ``CandidateEvent``
using a configured model, and nothing more: no verification, no
deduplication, no materiality decisions, no Story Ledger writes (ADR-0011).
Nothing in this package imports :mod:`daily_digest.ledger`.
"""

from daily_digest.extraction.artifacts import write_extraction_artifacts
from daily_digest.extraction.evaluation import (
    CaseOutcome,
    EvaluationReport,
    LabelledCase,
    load_cases,
    score,
)
from daily_digest.extraction.extractor import (
    EXTRACTION_STAGE,
    CandidateExtractor,
    ExtractionAssemblyError,
    parse_possible_event_date,
)
from daily_digest.extraction.schema import ExtractionOutcome, schema_for_event_types

__all__ = [
    "EXTRACTION_STAGE",
    "CandidateExtractor",
    "CaseOutcome",
    "EvaluationReport",
    "ExtractionAssemblyError",
    "ExtractionOutcome",
    "LabelledCase",
    "load_cases",
    "parse_possible_event_date",
    "schema_for_event_types",
    "score",
    "write_extraction_artifacts",
]
