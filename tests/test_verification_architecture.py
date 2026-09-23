"""Architectural boundaries that Milestone 4 must not blur.

Verification is the first stage *allowed* to reach the Story Ledger, so the
isolation tests protecting collection and extraction stay in force, and the
new boundary - the model never writes, only the application does - gets its
own check.
"""

import ast
from pathlib import Path

import daily_digest.collection as collection_package
import daily_digest.extraction as extraction_package
import daily_digest.verification as verification_package


def _ledger_importers(package_path: str) -> list[str]:
    offenders: list[str] = []
    for path in Path(package_path).glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                "daily_digest.ledger"
            ):
                offenders.append(f"{path.name}: from {node.module}")
            elif isinstance(node, ast.Import):
                offenders.extend(
                    f"{path.name}: import {alias.name}"
                    for alias in node.names
                    if alias.name.startswith("daily_digest.ledger")
                )
    return offenders


def test_collection_still_cannot_reach_the_ledger() -> None:
    assert _ledger_importers(collection_package.__path__[0]) == []


def test_extraction_still_cannot_reach_the_ledger() -> None:
    assert _ledger_importers(extraction_package.__path__[0]) == []


def test_only_the_mutation_path_and_the_entry_point_touch_the_ledger() -> None:
    """Ledger access is confined to two named modules, not spread about.

    ``mutations.py`` is the only code that *writes*, which is what makes "the
    model never writes" checkable. ``smoke.py`` is an entry point: it reads
    the ledger to shortlist against, and writes only to a scratch directory
    the operator names explicitly. Everything in between - the verifier, the
    evidence gatherer, the shortlist - cannot reach persistence at all.
    """
    importers = _ledger_importers(verification_package.__path__[0])

    assert sorted(importers) == [
        "mutations.py: from daily_digest.ledger.store",
        "smoke.py: from daily_digest.ledger.store",
    ]


def test_the_verifier_does_not_import_the_ledger_directly() -> None:
    source = (Path(verification_package.__path__[0]) / "verifier.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    assert not any(
        isinstance(node, ast.ImportFrom) and (node.module or "").startswith("daily_digest.ledger")
        for node in ast.walk(tree)
    )
