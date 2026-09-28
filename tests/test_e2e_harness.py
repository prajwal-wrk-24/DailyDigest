"""The end-to-end harness itself: its boundaries, its fixture loader and its CLI.

The harness sits above every other package, like ``verification/smoke.py``.
Nothing in the product may depend on it, it writes the Story Ledger only
through ``apply_plans``, and it never runs on the canonical state directory.
"""

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import daily_digest
import daily_digest.e2e as e2e_package
from daily_digest.config import Settings
from daily_digest.e2e import evaluate as cli
from daily_digest.e2e.replay import daily_draft, weekly_draft
from daily_digest.e2e.scenario import Scenario, load_scenario, not_a_candidate
from daily_digest.providers.openai import OpenAIProvider
from daily_digest.shadow.pipeline import load_registries

REPO = Path(__file__).resolve().parent.parent
FIXTURE = REPO / "evals" / "cases" / "e2e_week_v1.json"
_WRITES = {"create_story", "append_milestone", "update_state", "add_sources", "_write"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_no_product_module_depends_on_the_harness() -> None:
    root = Path(daily_digest.__path__[0])
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "e2e" not in path.parts and any(m.startswith("daily_digest.e2e") for m in _imports(path))
    ]
    assert offenders == []


def test_the_harness_writes_the_ledger_only_through_apply_plans() -> None:
    for path in Path(e2e_package.__path__[0]).glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        called = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert not called & _WRITES, path.name


def test_only_the_cli_can_reach_a_live_provider() -> None:
    reaching = sorted(
        path.name
        for path in Path(e2e_package.__path__[0]).glob("*.py")
        if any(
            m.startswith(
                (
                    "daily_digest.providers.openai",
                    "daily_digest.providers.brave",
                    "daily_digest.providers.exa",
                    "httpx",
                )
            )
            for m in _imports(path)
        )
    )
    assert reaching == ["evaluate.py"]


def _raw() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return loaded


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda r: r["runs"].append(r["runs"][0]), "run ids repeat"),
        (lambda r: r["runs"].insert(0, r["runs"].pop()), "not in time order"),
        (
            lambda r: r["runs"][0]["developments"].append(r["runs"][1]["developments"][0]),
            "repeats",
        ),
        (lambda r: r["runs"][0]["developments"][0]["results"].append("nope"), "not candidates"),
        (lambda r: r["runs"][0]["developments"][0]["expect"].update(story="nope"), "unknown story"),
        (lambda r: r["runs"][0]["developments"].clear(), "candidates and developments differ"),
        (
            lambda r: r["runs"][0]["results"].append(r["runs"][0]["results"][0]),
            "result keys repeat",
        ),
        (lambda r: r["runs"][0].update(rerun_of="nope"), "unknown rerun_of"),
        (lambda r: r["dailies"][0]["runs"].append("nope"), "unknown runs"),
        (lambda r: r["dailies"][0]["omit"].append("nope"), "unknown development"),
        (
            lambda r: r["weeklies"][0]["bundles"].update(
                nope=r["weeklies"][0]["bundles"]["tc-imec"]
            ),
            "unknown bundle key",
        ),
        (
            lambda r: r["weeklies"][0]["bundles"]["tc-imec"].update(latest="nope"),
            "unknown development",
        ),
        (lambda r: r["weeklies"][0]["excluded_stories"].append("nope"), "unknown story"),
        (lambda r: r["stories"][0]["milestones"].append("nope"), "unknown development"),
        (lambda r: r["untracked"].append("nope"), "unknown untracked"),
        (lambda r: r["ledger_after"].update(nope={"stories": 0, "milestones": 0}), "unknown run"),
    ],
)
def test_the_fixture_loader_refuses_unresolved_references(mutation: Any, message: str) -> None:
    raw = _raw()
    mutation(raw)
    with pytest.raises(ValidationError, match=message):
        Scenario.model_validate(raw)


def test_the_frozen_fixture_loads_and_its_accessors_resolve() -> None:
    scenario = load_scenario(FIXTURE)
    assert scenario.development_run("tc-hafeet-track").id == "d5-tc"
    assert scenario.story("mac-qatar-2025").release
    assert not_a_candidate(with_release=True)["release"] is None
    assert "release" not in not_a_candidate(with_release=False)


def test_the_cli_runs_the_replay_and_writes_a_summary(tmp_path: Path) -> None:
    workdir = tmp_path / "e2e"

    code = cli.main(["--workdir", str(workdir)])

    assert code == cli.EXIT_OK
    summary = json.loads((workdir / cli.SUMMARY_FILENAME).read_text(encoding="utf-8"))
    assert all(gate["passed"] for gate in summary["gates"])
    before, after = summary["canonical_ledger_sha256"].values()
    assert before == after
    assert summary["usage"]["stages"]["verification"]["model_calls"] == 47


def test_the_cli_fails_when_a_gate_fails(tmp_path: Path) -> None:
    raw = _raw()
    raw["dailies"][1]["status"] = "LOW_NEWS"
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(raw), encoding="utf-8")

    code = cli.main(["--scenario", str(broken), "--workdir", str(tmp_path / "e2e")])

    assert code == cli.EXIT_FAILED


def test_the_cli_needs_a_fresh_workdir(tmp_path: Path) -> None:
    (tmp_path / "leftover").write_text("x", encoding="utf-8")
    assert cli.main(["--workdir", str(tmp_path)]) == cli.EXIT_USAGE


def test_a_live_run_fails_only_on_a_broken_invariant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live models are measured, not tuned: an expectation miss is reported
    for classification and does not fail the run; a broken invariant does."""
    from daily_digest.e2e.harness import replay_models

    monkeypatch.setattr(cli, "live_models", lambda *_args: replay_models())
    raw = _raw()
    raw["dailies"][1]["sections"]["log-gwc-park"] = "UPDATES"
    miss = tmp_path / "miss.json"
    miss.write_text(json.dumps(raw), encoding="utf-8")

    args = ["--models", "live", "--scenario", str(miss)]
    assert cli.main([*args, "--workdir", str(tmp_path / "a")]) == cli.EXIT_OK
    monkeypatch.setattr(cli, "failed", lambda gates, invariants_only=False: tuple(gates)[:1])
    assert cli.main([*args, "--workdir", str(tmp_path / "b")]) == cli.EXIT_FAILED


@pytest.mark.usefixtures("clean_env")
def test_a_live_run_needs_a_key(tmp_path: Path) -> None:
    assert cli.main(["--models", "live", "--workdir", str(tmp_path / "x")]) == cli.EXIT_USAGE


def test_live_models_are_the_configured_openai_stages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    models = cli.live_models(Settings(), load_registries(REPO / "config"))
    providers = (models.extraction, models.verification, models.daily, models.weekly)
    assert all(isinstance(p, OpenAIProvider) for p in providers)
    assert not models.replay


def test_the_replayed_drafts_respect_the_caps() -> None:
    registries = load_registries(REPO / "config")
    limits = registries.app.reporting
    tight = limits.daily.model_copy(update={"max_body_items": 1, "max_watchlist_items": 0})
    from tests.factories_reporting import assemble, verdict

    packet = assemble([verdict(should_track=False), verdict(should_track=False)])
    draft = daily_draft(packet, limits=tight)
    assert len(draft.body_items) == 1 and len(draft.omitted_entries) == 1
    from tests.factories_weekly import weekly_packet

    week = weekly_packet()
    draft_w = weekly_draft(week, limits=limits.weekly.model_copy(update={"max_body_items": 2}))
    assert len(draft_w.body_items) == 2
    assert len(draft_w.omitted_entries) == len(week.bundles) - 2


def test_live_writer_calls_are_read_from_recorded_usage() -> None:
    import httpx

    from daily_digest.e2e.harness import _writer_calls
    from daily_digest.models.identifiers import new_research_run_id
    from daily_digest.models.operations import ProviderUsage
    from tests.factories_openai import mock_model_provider

    provider, _ = mock_model_provider(httpx.Response(500))
    usage = ProviderUsage(
        run_id=new_research_run_id(), provider="openai", stage="daily_writer", model_calls=2
    )
    assert _writer_calls(provider, 0, usage) == 2
    assert _writer_calls(provider, 0, None) == 0


def test_every_frozen_extraction_is_grounded_in_its_search_result() -> None:
    """The extractor sees a result's title and snippet, nothing more. A frozen
    extraction may therefore state only figures its input states; otherwise a
    live model is asked to find facts it was never shown."""
    from daily_digest.reporting.grounding import Support, unsupported_numbers

    scenario = load_scenario(FIXTURE)
    ungrounded = []
    for run in scenario.runs:
        for result in run.results:
            if result.extraction is None:
                continue
            support = Support.from_texts(result.title, result.snippet)
            text = f"{result.extraction.headline}\n{result.extraction.summary}"
            if missing := unsupported_numbers(text, support):
                ungrounded.append(f"{result.key}: {missing}")
    assert ungrounded == []
