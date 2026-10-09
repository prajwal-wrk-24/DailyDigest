"""Shadow operation boundaries and the workflow that runs it (Milestone 9A).

* Nothing in the product depends on the shadow orchestration.
* The shadow package writes a Story Ledger only through ``apply_plans`` (on
  a staged copy), then promotes that file whole; it never calls a ledger
  write operation itself.
* The workflow runs on its M9B schedule and by hand, is serialised on the
  shadow state, reads its credentials from secrets and delivers nothing. A
  scheduled event carries no workflow_dispatch inputs, so the kind is derived
  from the cron that fired.
"""

import ast
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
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


def test_the_scheduled_workflow_keeps_the_git_runtime() -> None:
    """M9B runs on the Git shadow branch: the workflow selects no runtime, so the command's
    default (git) applies, and it holds no PostgreSQL setting or credential."""
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "--runtime" not in text
    assert "DATABASE_URL" not in text and "postgres" not in text.lower()


def _workflow() -> dict[Any, Any]:
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


DAILY_CRON = "0 1 * * *"
"""05:00 Asia/Dubai (UTC+4, no daylight saving)."""
WEEKLY_CRON = "30 3 * * 0"
"""Sunday 07:30 Asia/Dubai, after Sunday's daily."""


def _evaluate(expression: str, context: dict[str, str]) -> str:
    """The subset of GitHub's expression language the workflow's kind mapping
    uses: ``||`` of ``&&`` chains over ``x == 'literal'``, literals and context
    lookups, with GitHub's value semantics (``a && b`` is ``b`` when ``a`` is
    truthy, else ``a``; ``a || b`` is the first truthy operand)."""
    body = expression.strip()
    assert body.startswith("${{") and body.endswith("}}"), expression
    body = " ".join(body[3:-2].split())

    def operand(text: str) -> str | bool:
        text = text.strip()
        if "==" in text:
            left, right = (part.strip() for part in text.split("=="))
            return operand(left) == operand(right)
        if text.startswith("'") and text.endswith("'"):
            return text[1:-1]
        assert re.fullmatch(r"[a-z_]+(\.[a-z_]+)*", text), text
        return context.get(text, "")

    for alternative in body.split("||"):
        value: str | bool = True
        for term in alternative.split("&&"):
            value = operand(term)
            if not value:
                break
        if value:
            return str(value)
    return ""


def _event(name: str, *, schedule: str = "", kind: str = "") -> dict[str, str]:
    return {"github.event_name": name, "github.event.schedule": schedule, "inputs.kind": kind}


def test_the_workflow_is_scheduled_and_still_manual() -> None:
    triggers = _workflow()[True]  # YAML 1.1 reads the key "on" as true
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert [entry["cron"] for entry in triggers["schedule"]] == [DAILY_CRON, WEEKLY_CRON]
    kind = triggers["workflow_dispatch"]["inputs"]["kind"]
    assert kind["options"] == ["daily", "weekly", "status", "init"]
    assert kind["default"] == "daily"
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert not any(line.strip().startswith("schedule:") for line in ci.splitlines())


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        (_event("schedule", schedule=DAILY_CRON), "daily"),
        (_event("schedule", schedule=WEEKLY_CRON), "weekly"),
        *((_event("workflow_dispatch", kind=k), k) for k in ("daily", "weekly", "status", "init")),
        # Never guessed: an unexpected cron or event yields no kind, which the
        # Run step refuses.
        (_event("schedule", schedule="0 2 * * *"), ""),
        (_event("push"), ""),
    ],
)
def test_the_kind_is_resolved_for_every_event(event: dict[str, str], expected: str) -> None:
    job = _workflow()["jobs"]["shadow"]
    assert _evaluate(job["env"]["KIND"], event) == expected
    assert _evaluate(job["name"].removeprefix("Shadow "), event) == (expected or "unknown")


def test_nothing_reads_the_dispatch_kind_except_the_mapping() -> None:
    job = _workflow()["jobs"]["shadow"]
    text = yaml.safe_dump(job["steps"])
    assert "inputs.kind" not in text
    run = next(s for s in job["steps"] if s.get("id") == "run")
    assert "KIND" not in run["env"]
    checkout = next(s for s in job["steps"] if s.get("with", {}).get("path") == "shadow-state")
    assert checkout["if"] == "env.KIND != 'init'"
    upload = next(s for s in job["steps"] if "upload-artifact" in s.get("uses", ""))
    assert upload["if"] == "always() && env.KIND != 'init' && env.KIND != 'status'"
    assert upload["with"]["name"].startswith("shadow-${{ env.KIND }}-")
    assert upload["with"]["retention-days"] == 30


def _run_script(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """The Run step's script under bash, with ``python`` and ``git`` stubbed
    to print their arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for tool in ("python", "git"):
        stub = bin_dir / tool
        stub.write_text(f'#!/usr/bin/env bash\necho "{tool} $*"\n', encoding="utf-8")
        stub.chmod(0o755)
    run = next(s for s in _workflow()["jobs"]["shadow"]["steps"] if s.get("id") == "run")
    defaults = {
        "SHADOW_BRANCH": "shadow-state",
        "STATE_DIR": "shadow-state",
        "RUN_DATE": "",
        "WEEK_ENDING": "",
        "RETRY_BLOCKED": "",
        "GITHUB_EVENT_NAME": "schedule",
    }
    return subprocess.run(
        ["bash", "-c", run["run"]],
        env={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", **defaults, **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"KIND": "daily"}, ["python -m daily_digest.shadow daily --state-dir shadow-state"]),
        ({"KIND": "weekly"}, ["python -m daily_digest.shadow weekly --state-dir shadow-state"]),
        (
            {"KIND": "daily", "RUN_DATE": "2026-09-30", "RETRY_BLOCKED": "true"},
            [
                "python -m daily_digest.shadow daily --state-dir shadow-state --date 2026-09-30 "
                "--retry-blocked"
            ],
        ),
        (
            {"KIND": "weekly", "WEEK_ENDING": "2026-10-04"},
            [
                "python -m daily_digest.shadow weekly --state-dir shadow-state "
                "--week-ending 2026-10-04"
            ],
        ),
        ({"KIND": "status"}, ["python -m daily_digest.shadow status --state-dir shadow-state"]),
        (
            {"KIND": "init"},
            [
                "git worktree add --orphan -b shadow-state shadow-state",
                "python -m daily_digest.shadow init --state-dir shadow-state",
            ],
        ),
    ],
)
def test_the_run_step_builds_each_command(
    tmp_path: Path, env: dict[str, str], expected: list[str]
) -> None:
    result = _run_script(tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected


@pytest.mark.parametrize("kind", ["", "resolve", "allow-distinct"])
def test_the_run_step_refuses_an_unresolved_kind(tmp_path: Path, kind: str) -> None:
    result = _run_script(tmp_path, KIND=kind)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "unknown kind" in result.stderr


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
