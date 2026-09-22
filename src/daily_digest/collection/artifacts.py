"""Write a collection run's output to the gitignored ``runs/`` directory.

Normalised results, the queries issued, coverage, usage and structured errors
are written every run - they are small, and they are what makes a run
reviewable afterwards.

Complete provider responses are **not**. They are large, they are mostly
noise, and accumulating them would turn the working tree into an archive of
web-search results. They are written only when explicitly requested for
debugging, or when a response could not be parsed - the one case where the
raw bytes are the only way to find out why. See ADR-0008.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from daily_digest.logging_setup import get_logger
from daily_digest.models.operations import ResearchRun
from daily_digest.models.search import CollectionResult

logger = get_logger(__name__)

RUN_FILENAME = "run.json"
QUERIES_FILENAME = "queries.json"
RESULTS_FILENAME = "results.jsonl"
COVERAGE_FILENAME = "coverage.json"
ERRORS_FILENAME = "errors.json"
RAW_DIRNAME = "raw"


def run_directory(runs_dir: Path | str, run_id: str) -> Path:
    """Where one run's artefacts live."""
    return Path(runs_dir) / run_id


def write_run_artifacts(
    result: CollectionResult,
    *,
    runs_dir: Path | str,
    research_run: ResearchRun | None = None,
) -> Path:
    """Persist a run's transient output and return its directory."""
    directory = run_directory(runs_dir, result.run_id)
    directory.mkdir(parents=True, exist_ok=True)

    summary: dict[str, object] = {
        "run_id": result.run_id,
        "written_at": datetime.now(UTC).isoformat(),
        "query_count": result.query_count,
        "result_count": result.result_count,
        "error_count": len(result.errors),
        "usage": json.loads(result.usage.model_dump_json()),
    }
    if research_run is not None:
        summary["research_run"] = json.loads(research_run.model_dump_json())
    _write_json(directory / RUN_FILENAME, summary)

    _write_json(
        directory / QUERIES_FILENAME, [json.loads(q.model_dump_json()) for q in result.queries]
    )
    _write_json(
        directory / COVERAGE_FILENAME, [json.loads(c.model_dump_json()) for c in result.coverage]
    )
    _write_json(
        directory / ERRORS_FILENAME, [json.loads(e.model_dump_json()) for e in result.errors]
    )

    (directory / RESULTS_FILENAME).write_text(
        "".join(item.model_dump_json() + "\n" for item in result.results), encoding="utf-8"
    )

    logger.info(
        "run artefacts written",
        extra={"run_id": result.run_id, "directory": str(directory)},
    )
    return directory


def write_raw_payload(payload: str, *, runs_dir: Path | str, run_id: str, query_id: str) -> Path:
    """Write one unparsed provider body, for debugging only.

    Called when raw capture is explicitly enabled, or when a response could
    not be parsed. Never on a normal successful run.
    """
    directory = run_directory(runs_dir, run_id) / RAW_DIRNAME
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{query_id.replace(':', '_')}.json"
    path.write_text(payload, encoding="utf-8")
    return path


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
