"""The database documentation says what the tests prove."""

import re
from pathlib import Path

import pytest

from tests.postgres_rows import VERDICTS_IN_ORDER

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
