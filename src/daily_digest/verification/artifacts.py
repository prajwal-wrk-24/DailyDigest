"""Write a verification run's output to the gitignored ``runs/`` directory.

Extends the bundle collection and extraction already write, completing the
audit trail brief section 4.5 asks for:

    SearchResult -> CandidateEvent -> EvidencePacket -> VerifiedEvent
                                                      -> LedgerMutationPlan

Each of those is one file, so a published (or rejected) story can be walked
back to the evidence and the shortlist that produced the judgement.

No chain-of-thought, no hidden reasoning, no raw provider payloads, no API
keys - the same rule as collection (ADR-0008) and extraction. Reasoning
*token counts* are recorded in usage; reasoning *content* is never requested
and never stored.
"""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel

from daily_digest.collection.artifacts import run_directory
from daily_digest.logging_setup import get_logger
from daily_digest.models.events import VerifiedEvent
from daily_digest.models.verification import (
    ConsolidationResult,
    CreateCollision,
    EvidencePacket,
    VerificationRunResult,
)

logger = get_logger(__name__)

EVIDENCE_FILENAME = "verification_evidence.jsonl"
RESULTS_FILENAME = "verification_results.jsonl"
USAGE_FILENAME = "verification_usage.json"
ERRORS_FILENAME = "verification_errors.jsonl"
MUTATIONS_FILENAME = "ledger_mutations.jsonl"
PREFLIGHT_FILENAME = "mutation_preflight.json"
CONSOLIDATION_FILENAME = "consolidation.jsonl"
CONSOLIDATION_SUMMARY_FILENAME = "consolidation_summary.json"


def write_verification_artifacts(
    result: VerificationRunResult,
    *,
    runs_dir: Path | str,
    packets: tuple[EvidencePacket, ...] = (),
    run_id: str | None = None,
    collisions: tuple[CreateCollision, ...] | None = None,
    possible_duplicates: tuple[CreateCollision, ...] = (),
) -> Path:
    """Persist a verification run's transient output and return its directory.

    Args:
        packets: the evidence each verdict was reached on. Written separately
            from the verdicts because it is the larger half and the half that
            explains the other.
        run_id: write into an existing run directory - typically the
            collection run these candidates came from - rather than this
            stage's own. Stages have separate run identities but one
            end-to-end run's artefacts belong together.
        collisions: the mutation preflight's result for these plans, when it
            ran. Written next to ``ledger_mutations.jsonl`` as
            ``mutation_preflight.json``: ``blocked`` with every possible
            duplicate CREATE pair and why, or ``clear``.
        possible_duplicates: collisions a backstop policy let through as
            separate stories (ADR-0030). Listed under ``possible_duplicates``
            with status ``flagged`` when nothing refused the batch.
    """
    directory = run_directory(runs_dir, run_id or result.run_id)
    directory.mkdir(parents=True, exist_ok=True)

    _write_lines(directory / EVIDENCE_FILENAME, packets)
    _write_lines(directory / RESULTS_FILENAME, result.verified)
    _write_lines(directory / ERRORS_FILENAME, result.errors)
    _write_lines(directory / MUTATIONS_FILENAME, result.plans)
    if collisions is not None:
        record: dict[str, object] = {
            "status": "blocked" if collisions else "flagged" if possible_duplicates else "clear",
            "collisions": [json.loads(c.model_dump_json()) for c in collisions],
        }
        if possible_duplicates:
            record["possible_duplicates"] = [
                json.loads(c.model_dump_json()) for c in possible_duplicates
            ]
        (directory / PREFLIGHT_FILENAME).write_text(
            json.dumps(
                record,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    (directory / USAGE_FILENAME).write_text(
        json.dumps(json.loads(result.usage.model_dump_json()), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    logger.info(
        "verification artefacts written",
        extra={"run_id": result.run_id, "directory": str(directory)},
    )
    return directory


def verdicts_path(run_dir: Path) -> Path:
    """A run's ``verification_results.jsonl``.

    Raises:
        FileNotFoundError: the directory has no verification results.
    """
    path = run_dir / RESULTS_FILENAME
    if not path.exists():
        raise FileNotFoundError(f"{path} does not exist; is {run_dir} a verified run?")
    return path


def read_verdicts(path: Path) -> tuple[VerifiedEvent, ...]:
    """The validated verdicts in one results file, in file order."""
    return tuple(
        VerifiedEvent.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )


def _write_lines(path: Path, records: Sequence[BaseModel]) -> None:
    path.write_text(
        "".join(record.model_dump_json() + "\n" for record in records), encoding="utf-8"
    )


def write_consolidation_artifacts(
    consolidation: ConsolidationResult,
    *,
    runs_dir: Path | str,
    run_id: str,
    verification: VerificationRunResult | None = None,
    summary: Mapping[str, object] | None = None,
) -> Path:
    """Persist how one run's candidates were grouped, and what each group became.

    ``consolidation.jsonl`` has one line per group: its representative, every
    member with the queries and URLs that found it and why it was grouped,
    and - where the group was verified - the decision and the mutation plan.
    That is enough to walk any verdict back to every page that fed it.
    ``consolidation_summary.json`` holds the run's before/after counts.
    """
    directory = run_directory(runs_dir, run_id)
    directory.mkdir(parents=True, exist_ok=True)

    verdicts = verification.decisions_by_id if verification is not None else {}
    plans = {p.candidate_id: p for p in verification.plans} if verification is not None else {}
    errors = {e.candidate_id: e for e in verification.errors} if verification is not None else {}

    lines: list[str] = []
    for group in consolidation.groups:
        lead = group.representative.candidate_id
        verdict = verdicts.get(lead)
        plan = plans.get(lead)
        error = errors.get(lead)
        record: dict[str, object] = {
            "group_id": group.group_id,
            "representative_candidate_id": lead,
            "representative_headline": group.representative.headline,
            "member_count": len(group.members),
            "member_candidate_ids": list(group.member_candidate_ids),
            "urls": list(group.urls),
            "query_ids": list(group.query_ids),
            "representative_sources": [str(s.url) for s in group.representative.sources],
            "members": [json.loads(m.model_dump_json()) for m in group.members],
            "decision": str(verdict.decision) if verdict is not None else None,
            "report_eligible": verdict.report_eligible if verdict is not None else None,
            "should_track": verdict.should_track if verdict is not None else None,
            "plan_action": str(plan.action) if plan is not None else None,
            "verification_error": error.message if error is not None else None,
        }
        lines.append(json.dumps(record, sort_keys=True) + "\n")
    (directory / CONSOLIDATION_FILENAME).write_text("".join(lines), encoding="utf-8")

    payload: dict[str, object] = {
        "candidates": consolidation.candidate_count,
        "groups": len(consolidation.groups),
        "event_type_disagreements": [
            json.loads(d.model_dump_json()) for d in consolidation.event_type_disagreements
        ],
        "issues": list(consolidation.issues),
        **(summary or {}),
    }
    (directory / CONSOLIDATION_SUMMARY_FILENAME).write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return directory
