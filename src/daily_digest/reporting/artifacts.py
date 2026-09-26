"""Write a Daily Digest's output to the gitignored ``digests/`` directory.

Each digest gets its own directory, ``digests/daily/<date>/<digest_id>/``:

* ``digest_input.json`` - the deterministic packet the writer was given, with
  every excluded development and why it was excluded;
* ``daily_digest.json`` - the validated digest: every item's provenance back
  to story, milestone, verification decision and evidence URLs, the selection
  rationale, and each omitted entry with its reason;
* ``daily_digest.md`` - the rendered report.

A Weekly Digest (Milestone 7) gets ``digests/weekly/<date>/<digest_id>/``,
where the date is the local date at the window's end:

* ``weekly_input.json`` - the story bundles, with every excluded development
  and every story that had activity but nothing reportable;
* ``weekly_digest.json`` - the validated digest, with per-item provenance,
  supporting milestones, selection rationale and each omission's reason;
* ``weekly_digest.md`` - the rendered report.

These are run artefacts, never canonical state: nothing here touches the
Story Ledger, and nothing is committed. No raw provider payload and no
reasoning content is ever written.
"""

from pathlib import Path

from daily_digest.logging_setup import get_logger
from daily_digest.models.digest import DailyDigest, DailyDigestInput
from daily_digest.models.weekly import WeeklyDigest, WeeklyDigestInput

logger = get_logger(__name__)

DAILY_DIRNAME = "daily"
INPUT_FILENAME = "digest_input.json"
DIGEST_FILENAME = "daily_digest.json"
MARKDOWN_FILENAME = "daily_digest.md"

WEEKLY_DIRNAME = "weekly"
WEEKLY_INPUT_FILENAME = "weekly_input.json"
WEEKLY_DIGEST_FILENAME = "weekly_digest.json"
WEEKLY_MARKDOWN_FILENAME = "weekly_digest.md"


def digest_directory(digests_dir: Path | str, digest: DailyDigest) -> Path:
    return Path(digests_dir) / DAILY_DIRNAME / digest.digest_date.isoformat() / digest.digest_id


def write_digest_artifacts(
    digest: DailyDigest,
    *,
    packet: DailyDigestInput,
    markdown: str,
    digests_dir: Path | str,
) -> Path:
    """Persist one digest's packet, structured result and Markdown."""
    directory = digest_directory(digests_dir, digest)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / INPUT_FILENAME).write_text(packet.model_dump_json(indent=2) + "\n", "utf-8")
    (directory / DIGEST_FILENAME).write_text(digest.model_dump_json(indent=2) + "\n", "utf-8")
    (directory / MARKDOWN_FILENAME).write_text(markdown, "utf-8")
    logger.info(
        "daily digest artefacts written",
        extra={"digest_id": digest.digest_id, "directory": str(directory)},
    )
    return directory


def weekly_digest_directory(digests_dir: Path | str, digest: WeeklyDigest) -> Path:
    return (
        Path(digests_dir)
        / WEEKLY_DIRNAME
        / digest.window.digest_date.isoformat()
        / digest.digest_id
    )


def write_weekly_artifacts(
    digest: WeeklyDigest,
    *,
    packet: WeeklyDigestInput,
    markdown: str,
    digests_dir: Path | str,
) -> Path:
    """Persist one weekly digest's packet, structured result and Markdown."""
    directory = weekly_digest_directory(digests_dir, digest)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / WEEKLY_INPUT_FILENAME).write_text(packet.model_dump_json(indent=2) + "\n", "utf-8")
    (directory / WEEKLY_DIGEST_FILENAME).write_text(
        digest.model_dump_json(indent=2) + "\n", "utf-8"
    )
    (directory / WEEKLY_MARKDOWN_FILENAME).write_text(markdown, "utf-8")
    logger.info(
        "weekly digest artefacts written",
        extra={"digest_id": digest.digest_id, "directory": str(directory)},
    )
    return directory
