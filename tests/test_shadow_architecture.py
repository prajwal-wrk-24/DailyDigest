"""Shadow operation boundaries and the workflow that runs it (Milestone 9A).

* Nothing in the product depends on the shadow orchestration.
* The shadow package writes a Story Ledger only through ``apply_plans`` (on
  a staged copy), then promotes that file whole; it never calls a ledger
  write operation itself.
* The workflow can be run by hand, is serialised on the shadow state, reads
  its credentials from secrets, delivers nothing, and has no schedule yet.
"""

import ast
from pathlib import Path
from typing import Any

import yaml

import daily_digest
import daily_digest.shadow as shadow_package
from daily_digest.config.schema import ShadowConfig

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / ".github" / "workflows" / "shadow.yml"
_WRITES = {"create_story", "append_milestone", "update_state", "add_sources", "_write"}


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_no_product_module_depends_on_the_shadow_orchestration() -> None:
    root = Path(daily_digest.__path__[0])
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if not {"shadow", "e2e"} & set(path.relative_to(root).parts)
        and any(m.startswith("daily_digest.shadow") for m in _imports(path))
    ]
    assert offenders == []


def test_the_shadow_package_never_calls_a_ledger_write_operation() -> None:
    for path in Path(shadow_package.__path__[0]).glob("*.py"):
        called = {
            node.func.attr
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert not called & _WRITES, path.name


def test_only_the_command_builds_live_providers() -> None:
    reaching = sorted(
        path.name
        for path in Path(shadow_package.__path__[0]).glob("*.py")
        if any(
            m.startswith(("daily_digest.providers.openai", "daily_digest.providers.brave", "httpx"))
            for m in _imports(path)
        )
    )
    assert reaching == ["__main__.py"]


def _workflow() -> dict[Any, Any]:
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_workflow_is_manual_only_until_m9b() -> None:
    triggers = _workflow()[True]  # YAML 1.1 reads the key "on" as true
    assert set(triggers) == {"workflow_dispatch"}
    for name in (".github/workflows/ci.yml", ".github/workflows/shadow.yml"):
        text = (REPO / name).read_text(encoding="utf-8")
        live = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
        assert not any(line.strip().startswith("schedule:") for line in live), name


def test_the_workflow_serialises_every_state_mutating_run() -> None:
    workflow = _workflow()
    assert workflow["concurrency"] == {"group": "shadow-state", "cancel-in-progress": False}
    assert workflow["permissions"] == {"contents": "write"}


def test_the_workflow_uses_the_configured_branch_and_secrets_only() -> None:
    workflow = _workflow()
    job = workflow["jobs"]["shadow"]
    assert job["env"]["SHADOW_BRANCH"] == ShadowConfig().state_branch
    checkout = next(s for s in job["steps"] if s.get("with", {}).get("path") == "shadow-state")
    assert checkout["with"]["ref"] == ShadowConfig().state_branch
    run = next(s for s in job["steps"] if s.get("id") == "run")
    assert run["env"]["BRAVE_SEARCH_API_KEY"] == "${{ secrets.BRAVE_SEARCH_API_KEY }}"
    assert run["env"]["OPENAI_API_KEY"] == "${{ secrets.OPENAI_API_KEY }}"
    # Inputs reach the script through the environment, never interpolated into it.
    assert "${{" not in run["run"]


def test_the_workflow_delivers_nothing() -> None:
    text = WORKFLOW.read_text(encoding="utf-8").lower()
    for channel in ("smtp", "sendgrid", "slack", "teams", "mailgun", "webhook", "pages"):
        assert channel not in text


def test_the_shadow_checkout_is_ignored_by_main() -> None:
    assert "shadow-state/" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
