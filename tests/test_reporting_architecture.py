"""The reporting layer cannot bypass verification (ADR-0025).

Checked against the import graph: the reporting package has no way to search,
extract or verify, and it reads the Story Ledger without ever writing it.
"""

import ast
from pathlib import Path

import pytest

import daily_digest.reporting as reporting_package

_FORBIDDEN = (
    "daily_digest.collection",
    "daily_digest.extraction.extractor",
    "daily_digest.providers.brave",
    "daily_digest.providers.exa",
    "daily_digest.providers.factory",
    "daily_digest.verification.evidence",
    "daily_digest.verification.shortlist",
    "daily_digest.verification.verifier",
    "daily_digest.verification.mutations",
    "daily_digest.verification.consolidation",
    "daily_digest.verification.preflight",
)


def _imports() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in Path(reporting_package.__path__[0]).glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        modules = found.setdefault(path.name, [])
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.append(node.module)
            elif isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
    return found


def test_reporting_cannot_search_extract_or_verify() -> None:
    offenders = [
        f"{name}: {module}"
        for name, modules in _imports().items()
        for module in modules
        if module.startswith(_FORBIDDEN)
    ]
    assert offenders == []


def test_only_the_entry_point_opens_the_ledger_and_nothing_writes_it() -> None:
    """The assembler reads release views; the command opens the ledger to read
    a snapshot. No reporting module calls a ledger write operation."""
    ledger_imports = sorted(
        f"{name}: {module}"
        for name, modules in _imports().items()
        for module in modules
        if module.startswith("daily_digest.ledger")
    )
    assert ledger_imports == [
        "assembler.py: daily_digest.ledger.releases",
        "daily.py: daily_digest.ledger.store",
        "weekly.py: daily_digest.ledger.store",
        "weekly_assembler.py: daily_digest.ledger.releases",
    ]
    writes = {
        "create_story",
        "append_milestone",
        "update_state",
        "add_sources",
        "record_digest_appearance",
    }
    for path in Path(reporting_package.__path__[0]).glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        called = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert not called & writes, path.name


@pytest.mark.parametrize("module", ["writer.py", "weekly_writer.py"])
def test_the_writer_stage_has_no_retrieval_capability(module: str) -> None:
    """A writer module talks to a ModelProvider and nothing else outside
    reporting - no search provider, no HTTP client of its own."""
    modules = _imports()[module]
    external = [
        m
        for m in modules
        if m.startswith("daily_digest.")
        and not m.startswith(
            ("daily_digest.reporting", "daily_digest.models", "daily_digest.config")
        )
    ]
    assert set(external) <= {
        "daily_digest.extraction.cost",
        "daily_digest.logging_setup",
        "daily_digest.providers.model",
    }
    assert "httpx" not in modules
