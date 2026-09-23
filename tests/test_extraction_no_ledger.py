"""Extraction never imports the Story Ledger.

Same enforcement as collection's (``test_collection_runner.py``'s
``TestLedgerIsolation``), extended to this package: extraction answers only
"does this contain a candidate, and what" (ADR-0011). Whether it is worth
tracking is Milestone 4's decision, made with the ledger in view - not
something extraction can reach even by accident.
"""

import ast
from pathlib import Path


def test_no_extraction_module_imports_the_ledger() -> None:
    """Checked against the import graph, not the file text, so a docstring
    mentioning the ledger does not trip it and a real import cannot hide in
    one."""
    import daily_digest.extraction as package

    offenders: list[str] = []
    for path in Path(package.__path__[0]).glob("*.py"):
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

    assert offenders == []
