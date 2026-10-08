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
