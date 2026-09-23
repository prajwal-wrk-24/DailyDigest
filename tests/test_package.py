"""The package is genuinely installed, not merely importable from the tree."""

from importlib.metadata import version

import daily_digest


def test_package_imports() -> None:
    assert daily_digest.__name__ == "daily_digest"


def test_version_matches_installed_distribution() -> None:
    # Fails if the package was never installed, which is the real signal here:
    # a bare sys.path import would fall back to the "0.0.0+unknown" sentinel.
    assert daily_digest.__version__ == version("daily-digest")
    assert daily_digest.__version__ != "0.0.0+unknown"
