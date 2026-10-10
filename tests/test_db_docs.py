"""The database documentation says what the tests prove."""

import re
from pathlib import Path

import pytest

from daily_digest.shadow.postgres import ADVISORY_LOCK_KEY, VERDICTS_IN_ORDER

DOCUMENTS = ("docs/operations/database.md", "docs/DATABASE_RUNTIME_ARCHITECTURE_V2.md")


def squeezed(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@pytest.mark.parametrize("document", DOCUMENTS)
def test_the_documented_verdict_order_is_the_one_the_tests_read_back_in(
    repo_root: Path, document: str
) -> None:
    # The query is the contract for the future store: run order, domain position,
    # verification order. If it changes, the documents and the tests change together.
    text = (repo_root / document).read_text(encoding="utf-8")

    assert squeezed(VERDICTS_IN_ORDER) in squeezed(text)


def test_the_schema_is_documented_as_amended_before_it_was_frozen(repo_root: Path) -> None:
    text = (repo_root / DOCUMENTS[1]).read_text(encoding="utf-8")

    assert "story_milestones.candidate_id` is removed" in text
    assert "Amended before migration 0001 was frozen" in text


def test_the_runtime_lock_key_is_the_documented_constant(repo_root: Path) -> None:
    # Every state-changing command takes this one key; changing it would let an old and a
    # new version of the code run at once. It is documented, so changing it is deliberate.
    assert ADVISORY_LOCK_KEY == 0x444452756E74696D == int.from_bytes(b"DDRuntim", "big")
    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")
    assert "DDRuntim" in text and "0x444452756E74696D" in text


def test_the_telemetry_stages_and_tables_are_documented(repo_root: Path) -> None:
    from daily_digest.telemetry.context import Stage

    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")

    assert "provider_calls" in text and "0002_provider_call_telemetry" in text
    for stage in Stage:
        assert f"`{stage.value}`" in text, stage
    assert "ADR-0032" in text and "estimated_cost_usd" in text


def test_the_telemetry_semantics_the_review_pinned_are_documented(repo_root: Path) -> None:
    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")

    assert "One row is one\n`httpx.Client.send` invocation" in text and "redirects" in text
    assert "ROUND_HALF_EVEN" in text and "eight decimal places" in text
    assert "`load_pricing_config(config_dir)`" in text and "part of the recorded" in text
    assert "`provider/product/tier/band@effective_from#digest`" in text
    assert "omits `cached_tokens` altogether is **unpriced**" in text


def test_the_postgres_runtime_wiring_is_documented(repo_root: Path) -> None:
    from daily_digest.shadow.__main__ import RUNTIME_DSN_ENV
    from daily_digest.shadow.records import EXIT_CODES, Outcome

    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")
    runbook = (repo_root / "docs/operations/shadow_runbook.md").read_text(encoding="utf-8")

    assert RUNTIME_DSN_ENV == "DAILYDIGEST_RUNTIME_DATABASE_URL" and RUNTIME_DSN_ENV in text
    assert "--runtime postgres" in text and "`--runtime git` is the default" in text
    assert "A command never migrates" in text and "migration(s) behind" in text
    assert "RUNTIME_BUSY" in text and EXIT_CODES[Outcome.RUNTIME_BUSY] == 9
    assert "`RUNTIME_BUSY` | 9" in runbook
    assert "UNCERTAIN" in text and "ALREADY_COMPLETED" in text
    assert "release-identity collision is never waivable" in text
    assert "service_tier" in text and "No import of the Git history" in text
    env_example = (repo_root / ".env.example").read_text(encoding="utf-8")
    assert f"{RUNTIME_DSN_ENV}=" in env_example and "postgresql://" not in env_example


def test_the_exit_code_list_in_the_architecture_includes_runtime_busy(repo_root: Path) -> None:
    from daily_digest.shadow.records import EXIT_CODES, Outcome

    text = (repo_root / "docs/architecture.md").read_text(encoding="utf-8")

    assert EXIT_CODES[Outcome.RUNTIME_BUSY] == 9
    assert "9 RUNTIME_BUSY" in text and "advisory lock" in text
    for code, outcome in ((8, Outcome.WAITING_ON_DAILY), (7, Outcome.FAILED_STATE_PERSISTENCE)):
        assert f"{code} {outcome}" in text  # the existing codes are unchanged


def test_the_uncertain_persistence_advice_is_documented_per_outcome(repo_root: Path) -> None:
    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")

    assert "a **completed** run" in text and "a **failed or blocked attempt**" in text
    assert "a **control change**" in text and "inspect `status` first" in text


def test_the_importer_is_documented_with_its_gaps(repo_root: Path) -> None:
    from daily_digest.shadow.importer import GAPS

    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")

    assert "## Importing Git state into PostgreSQL" in text
    assert "import-state --source-dir" in text and "verify-import --source-dir" in text
    assert "not a cutover" in text and "never a live working tree" in text
    assert "Empty-target rule" in text and "One transaction" in text
    assert "runtime role" in text and "is produced by exactly one verdict" in text
    assert "imports.checksums.gaps" in text and "run_tokens" in text
    assert len(GAPS) >= 8 and all(isinstance(gap, str) and gap for gap in GAPS)
    assert "Verified on the real M9B state" in text
    assert "`--dry-run`" in text and "`--allow-plain-directory`" in text
    assert "git ls-tree -r HEAD" in text and "--no-optional-locks" in text
    assert "column by column" in text and "deterministic bootstrap" in text
    assert "never a live working tree" in text
