"""Verification, deduplication and tracking decisions (Milestone 4).

Answers what a candidate *means* relative to what is already known: the
underlying event, its best-supported date, whether it matches a tracked story,
its lifecycle decision, whether it is report-eligible and whether it is worth
tracking. Python owns search, shortlisting, identifiers, validation and
persistence; the model judges the evidence it is handed.
"""

from daily_digest.verification.artifacts import (
    write_consolidation_artifacts,
    write_verification_artifacts,
)
from daily_digest.verification.consolidation import (
    ConsolidationInvariantError,
    check_group_plans,
    consolidate,
    consolidation_entity_key,
)
from daily_digest.verification.evidence import EvidenceGatherer, build_verification_queries
from daily_digest.verification.mutations import apply_plan, apply_plans, plan_for
from daily_digest.verification.preflight import CreateCollisionError, find_create_collisions
from daily_digest.verification.schema import VerificationOutcome, schema_for_shortlist
from daily_digest.verification.shortlist import shortlist_stories
from daily_digest.verification.validation import repair_instruction, semantic_conflicts
from daily_digest.verification.verifier import (
    VERIFICATION_STAGE,
    CandidateVerifier,
    SemanticValidationError,
    parse_confirmed_date,
)

__all__ = [
    "VERIFICATION_STAGE",
    "CandidateVerifier",
    "ConsolidationInvariantError",
    "CreateCollisionError",
    "EvidenceGatherer",
    "SemanticValidationError",
    "VerificationOutcome",
    "apply_plan",
    "apply_plans",
    "build_verification_queries",
    "check_group_plans",
    "consolidate",
    "consolidation_entity_key",
    "find_create_collisions",
    "parse_confirmed_date",
    "plan_for",
    "repair_instruction",
    "schema_for_shortlist",
    "semantic_conflicts",
    "shortlist_stories",
    "write_consolidation_artifacts",
    "write_verification_artifacts",
]
