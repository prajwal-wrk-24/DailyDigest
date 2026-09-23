"""Write an extraction run's output to the gitignored ``runs/`` directory.

Extends the same run bundle collection writes (``collection/artifacts.py``):
``candidates.jsonl`` traces ``SearchResult -> decision -> CandidateEvent | none``
for every result processed, including no-candidate decisions - the trace
instruction 12 asks for. ``extraction_usage.json`` and
``extraction_errors.jsonl`` follow the same pattern.

No chain-of-thought, no raw provider payload, no API keys - same rule as
collection (ADR-0008), extended to this stage.
"""

import json
from pathlib import Path

from daily_digest.collection.artifacts import run_directory
from daily_digest.logging_setup import get_logger
from daily_digest.models.extraction import ExtractionRunResult

logger = get_logger(__name__)

CANDIDATES_FILENAME = "candidates.jsonl"
EXTRACTION_USAGE_FILENAME = "extraction_usage.json"
EXTRACTION_ERRORS_FILENAME = "extraction_errors.jsonl"


def write_extraction_artifacts(
    result: ExtractionRunResult,
    *,
    runs_dir: Path | str,
    run_id: str | None = None,
) -> Path:
    """Persist an extraction run's transient output and return its directory.

    Args:
        run_id: write into an existing run directory - typically the
            collection run these results came from - rather than
            ``result.run_id``'s own directory. Extraction and collection are
            separate stages with separate run identities (ADR-0011), but
            their artefacts belong together for one end-to-end run.
    """
    directory = run_directory(runs_dir, run_id or result.run_id)
    directory.mkdir(parents=True, exist_ok=True)

    (directory / CANDIDATES_FILENAME).write_text(
        "".join(decision.model_dump_json() + "\n" for decision in result.decisions),
        encoding="utf-8",
    )
    (directory / EXTRACTION_ERRORS_FILENAME).write_text(
        "".join(error.model_dump_json() + "\n" for error in result.errors),
        encoding="utf-8",
    )
    (directory / EXTRACTION_USAGE_FILENAME).write_text(
        json.dumps(json.loads(result.usage.model_dump_json()), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    logger.info(
        "extraction artefacts written",
        extra={"run_id": result.run_id, "directory": str(directory)},
    )
    return directory
