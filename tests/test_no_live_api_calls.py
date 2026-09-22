"""Proof that the normal test suite cannot reach an external API.

Two independent guarantees, because a promise nobody checks decays:
the autouse fixture blocks real transports, and the live test is deselected
by marker. Either alone would be enough; both means a mistake in one is
caught by the other.
"""

import subprocess
import sys
from pathlib import Path

import httpx
import pytest


class TestNetworkIsBlocked:
    def test_a_real_http_call_raises(self) -> None:
        # The autouse _no_real_network fixture in conftest is what stops an
        # accidental live call from silently spending API quota.
        with pytest.raises(RuntimeError, match="real network request"):
            httpx.Client().get("https://api.search.brave.com/res/v1/web/search")

    def test_mock_transport_still_works(self) -> None:
        client = httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, text="ok"))
        )

        assert client.get("https://api.search.brave.com/x").text == "ok"


class TestIntegrationTestsAreDeselected:
    def test_default_run_excludes_integration_tests(self, repo_root: Path) -> None:
        # Asserted by asking pytest itself, so the guarantee survives someone
        # editing addopts.
        collected = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q", "tests/"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )

        assert "test_brave_integration" not in collected.stdout

    def test_integration_test_exists_and_is_marked(self, repo_root: Path) -> None:
        source = (repo_root / "tests" / "test_brave_integration.py").read_text(encoding="utf-8")

        assert "pytest.mark.integration" in source
