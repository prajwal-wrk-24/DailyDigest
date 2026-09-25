"""Write a Daily Digest's output to the gitignored ``digests/`` directory.

Each digest gets its own directory, ``digests/daily/<date>/<digest_id>/``:

* ``digest_input.json`` - the deterministic packet the writer was given, with
  every excluded development and why it was excluded;
* ``daily_digest.json`` - the validated digest: every item's provenance back
  to story, milestone, verification decision and evidence URLs, the selection
  rationale, and each omitted entry with its reason;
* ``daily_digest.md`` - the rendered report.

These are run artefacts, never canonical state: nothing here touches the
Story Ledger, and nothing is committed. No raw provider payload and no
reasoning content is ever written.
"""

from pathlib import Path

from daily_digest.logging_setup import get_logger
from daily_digest.models.digest import DailyDigest, DailyDigestInput

logger = get_logger(__name__)

DAILY_DIRNAME = "daily"
INPUT_FILENAME = "digest_input.json"
DIGEST_FILENAME = "daily_digest.json"
MARKDOWN_FILENAME = "daily_digest.md"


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
