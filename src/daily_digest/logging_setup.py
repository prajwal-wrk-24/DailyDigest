"""Application logging foundation.

Standard-library logging only - no third-party dependency. Two formats are
supported: ``text`` for readable local development and ``json`` for automated
runs, where log lines are parsed rather than read.

Named ``logging_setup`` rather than ``logging`` so that readers are never left
wondering which module an import refers to.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from daily_digest.config.schema import LogFormat, LogLevel

_HANDLER_NAME = "daily_digest"

# Attributes present on every LogRecord; anything else was supplied by the
# caller via `extra=` and is worth carrying into structured output.
_STANDARD_RECORD_KEYS = frozenset(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {
    "message",
    "asctime",
    "taskName",
}


class JsonFormatter(logging.Formatter):
    """Render a log record as a single-line JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        extras = {
            key: value for key, value in record.__dict__.items() if key not in _STANDARD_RECORD_KEYS
        }
        if extras:
            payload["extra"] = extras

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str)


def configure_logging(level: LogLevel = "INFO", fmt: LogFormat = "text") -> None:
    """Install a single stderr handler on the root logger.

    Idempotent: calling this again replaces the handler it previously installed
    instead of stacking a second one, so repeated configuration cannot duplicate
    output. Handlers installed by anything else are left untouched.
    """
    root = logging.getLogger()

    for existing in [h for h in root.handlers if h.name == _HANDLER_NAME]:
        root.removeHandler(existing)
        existing.close()

    handler = logging.StreamHandler(sys.stderr)
    handler.name = _HANDLER_NAME
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s %(levelname)-8s %(name)s - %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%S%z",
            )
        )

    root.addHandler(handler)
    root.setLevel(level)


def get_logger(name: str) -> logging.Logger:
    """Return the named logger.

    A thin wrapper so modules have a single import to reach for, and so the
    logger factory can gain behaviour later without touching call sites.
    """
    return logging.getLogger(name)
