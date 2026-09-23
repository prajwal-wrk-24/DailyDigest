"""Strategic intelligence monitoring and digest generation for DP World GCC.

The public surface of this package grows one milestone at a time. At Milestone 0
it exposes only the configuration and logging foundations; collection, extraction,
verification, ledger and reporting packages are added by the milestone that first
implements them (see ``docs/architecture.md``).
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("daily-digest")
except PackageNotFoundError:  # pragma: no cover - only hit when running from a source tree
    __version__ = "0.0.0+unknown"

__all__ = ["__version__"]
