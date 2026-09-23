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
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from daily_digest.collection.artifacts import run_directory
from daily_digest.logging_setup import get_logger
from daily_digest.models.verification import EvidencePacket, VerificationRunResult

logger = get_logger(__name__)

EVIDENCE_FILENAME = "verification_evidence.jsonl"
RESULTS_FILENAME = "verification_results.jsonl"
USAGE_FILENAME = "verification_usage.json"
ERRORS_FILENAME = "verification_errors.jsonl"
MUTATIONS_FILENAME = "ledger_mutations.jsonl"


def write_verification_artifacts(
    result: VerificationRunResult,
    *,
    runs_dir: Path | str,
    packets: tuple[EvidencePacket, ...] = (),
    run_id: str | None = None,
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
    """
    directory = run_directory(runs_dir, run_id or result.run_id)
    directory.mkdir(parents=True, exist_ok=True)

    _write_lines(directory / EVIDENCE_FILENAME, packets)
    _write_lines(directory / RESULTS_FILENAME, result.verified)
    _write_lines(directory / ERRORS_FILENAME, result.errors)
    _write_lines(directory / MUTATIONS_FILENAME, result.plans)

    (directory / USAGE_FILENAME).write_text(
        json.dumps(json.loads(result.usage.model_dump_json()), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    logger.info(
        "verification artefacts written",
        extra={"run_id": result.run_id, "directory": str(directory)},
    )
    return directory


def _write_lines(path: Path, records: Sequence[BaseModel]) -> None:
    path.write_text(
        "".join(record.model_dump_json() + "\n" for record in records), encoding="utf-8"
    )
