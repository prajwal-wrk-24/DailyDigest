"""Logging foundation: formats, level filtering, and idempotent setup."""

import json
import logging
from collections.abc import Iterator

import pytest

from daily_digest.logging_setup import configure_logging, get_logger

_HANDLER_NAME = "daily_digest"


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    """Leave the root logger exactly as it was found."""
    root = logging.getLogger()
    original_handlers = root.handlers[:]
    original_level = root.level
    yield
    root.handlers[:] = original_handlers
    root.setLevel(original_level)


def _our_handlers() -> list[logging.Handler]:
    return [h for h in logging.getLogger().handlers if h.name == _HANDLER_NAME]


def test_installs_exactly_one_handler() -> None:
    configure_logging()

    assert len(_our_handlers()) == 1


def test_repeat_calls_do_not_duplicate_handlers() -> None:
    configure_logging()
    configure_logging(level="DEBUG", fmt="json")

    assert len(_our_handlers()) == 1


def test_foreign_handlers_are_left_alone() -> None:
    foreign = logging.NullHandler()
    foreign.name = "someone-elses-handler"
    logging.getLogger().addHandler(foreign)

    configure_logging()

    assert foreign in logging.getLogger().handlers


def test_json_format_emits_parseable_records(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", fmt="json")
    get_logger("daily_digest.test").info("hello world")

    line = capsys.readouterr().err.strip()
    payload = json.loads(line)

    assert payload["level"] == "INFO"
    assert payload["logger"] == "daily_digest.test"
    assert payload["message"] == "hello world"
    assert payload["timestamp"]


def test_json_format_carries_extra_fields(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", fmt="json")
    get_logger("daily_digest.test").info("run finished", extra={"run_id": "abc123"})

    payload = json.loads(capsys.readouterr().err.strip())

    assert payload["extra"] == {"run_id": "abc123"}


def test_json_format_includes_exception_text(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="ERROR", fmt="json")
    try:
        raise ValueError("boom")
    except ValueError:
        get_logger("daily_digest.test").exception("it failed")

    payload = json.loads(capsys.readouterr().err.strip())

    assert "ValueError: boom" in payload["exception"]


def test_text_format_is_human_readable(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", fmt="text")
    get_logger("daily_digest.test").warning("careful")

    err = capsys.readouterr().err

    assert "WARNING" in err
    assert "daily_digest.test - careful" in err


def test_level_is_honoured(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="WARNING", fmt="json")
    logger = get_logger("daily_digest.test")
    logger.info("suppressed")
    logger.warning("emitted")

    lines = [line for line in capsys.readouterr().err.splitlines() if line.strip()]

    assert len(lines) == 1
    assert json.loads(lines[0])["message"] == "emitted"


def test_get_logger_returns_named_logger() -> None:
    assert get_logger("daily_digest.test").name == "daily_digest.test"
