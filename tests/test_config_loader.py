"""The loader reads the real config files and fails loudly on bad input."""

from pathlib import Path

import pytest

from daily_digest.config import (
    ConfigError,
    load_app_config,
    load_materiality_config,
    load_models_config,
    load_yaml,
)
from daily_digest.models.enums import MonitoringDomain


def test_real_app_config_loads(config_dir: Path) -> None:
    config = load_app_config(config_dir)

    assert config.environment == "development"
    assert config.logging.level == "INFO"
    assert config.paths.state_dir == Path("state")


def test_real_models_config_loads(config_dir: Path) -> None:
    config = load_models_config(config_dir)

    # The four stages named in build brief section 4.1, plus duplicate
    # adjudication (ADR-0030).
    assert set(config.stages) == {
        "candidate_extraction",
        "duplicate_adjudication",
        "verification",
        "daily_writer",
        "weekly_writer",
    }
    # V1 serves every pinned stage from OpenAI (ADR-0013). The Daily Digest
    # writer is Sol (ADR-0025), and so is the weekly writer (ADR-0027).
    assert config.stages["candidate_extraction"].provider == "openai"
    # The adjudicator is the cheap extraction model, never Sol.
    assert config.stages["duplicate_adjudication"].provider == "openai"
    assert (
        config.stages["duplicate_adjudication"].model == config.stages["candidate_extraction"].model
    )
    assert config.stages["verification"].provider == "openai"
    assert config.stages["daily_writer"].provider == "openai"
    assert config.stages["daily_writer"].model == config.stages["verification"].model
    assert config.stages["weekly_writer"].provider == "openai"
    assert config.stages["weekly_writer"].model == config.stages["verification"].model
    assert all(stage.model for stage in config.stages.values())


def test_only_the_extraction_stage_skips_reasoning_effort(config_dir: Path) -> None:
    # The split is by value: extraction is high-volume; verification and the
    # one-call-a-day digest writer are where reasoning pays.
    stages = load_models_config(config_dir).stages

    assert stages["verification"].reasoning_effort == "high"
    assert stages["daily_writer"].reasoning_effort == "high"
    assert stages["weekly_writer"].reasoning_effort == "high"
    assert stages["candidate_extraction"].reasoning_effort is None
    assert stages["duplicate_adjudication"].reasoning_effort is None


def test_real_reporting_config_loads(config_dir: Path) -> None:
    reporting = load_app_config(config_dir).reporting

    assert reporting.timezone == "Asia/Dubai"
    assert reporting.daily.max_body_items == 12
    assert reporting.weekly.max_body_items == 12
    assert reporting.weekly.max_watch_ahead_items == 3
    assert reporting.daily.max_watchlist_items == 3
    assert reporting.daily.max_summary_bullets == 5
    assert reporting.daily.max_sources_per_item == 2


def test_accepts_str_and_path_config_dir(config_dir: Path) -> None:
    assert load_app_config(str(config_dir)) == load_app_config(config_dir)


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_app_config(tmp_path)


def test_malformed_yaml_raises(tmp_path: Path) -> None:
    (tmp_path / "app.yaml").write_text("environment: [unclosed\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="invalid YAML"):
        load_app_config(tmp_path)


def test_empty_file_raises(tmp_path: Path) -> None:
    (tmp_path / "app.yaml").write_text("", encoding="utf-8")

    with pytest.raises(ConfigError, match="empty"):
        load_app_config(tmp_path)


def test_non_mapping_root_raises(tmp_path: Path) -> None:
    (tmp_path / "app.yaml").write_text("- one\n- two\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="expected a mapping"):
        load_app_config(tmp_path)


def test_validation_failure_names_the_field(tmp_path: Path) -> None:
    (tmp_path / "app.yaml").write_text(
        "environment: development\nlogging:\n  level: CHATTY\n", encoding="utf-8"
    )

    with pytest.raises(ConfigError, match=r"logging\.level"):
        load_app_config(tmp_path)


def test_load_yaml_returns_mapping(tmp_path: Path) -> None:
    path = tmp_path / "thing.yaml"
    path.write_text("a: 1\nb: two\n", encoding="utf-8")

    assert load_yaml(path) == {"a": 1, "b": "two"}


def test_directory_instead_of_file_raises(tmp_path: Path) -> None:
    (tmp_path / "app.yaml").mkdir()

    with pytest.raises(ConfigError, match="could not read"):
        load_app_config(tmp_path)


def test_real_materiality_config_loads(config_dir: Path) -> None:
    config = load_materiality_config(config_dir)

    # Guidance, not machinery: lists of prose per monitoring domain.
    for domain in MonitoringDomain:
        guidance = config.for_domain(domain)
        assert guidance.normally_reportable
        assert guidance.normally_trackable
        assert guidance.normally_below_threshold


def test_materiality_requires_every_list(tmp_path: Path) -> None:
    (tmp_path / "materiality.yaml").write_text(
        "domains:\n  SHIPPING_MARITIME:\n"
        "    normally_reportable: [something]\n    normally_trackable: [something]\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="normally_below_threshold"):
        load_materiality_config(tmp_path)


def test_materiality_rejects_an_empty_list(tmp_path: Path) -> None:
    (tmp_path / "materiality.yaml").write_text(
        "domains:\n  SHIPPING_MARITIME:\n"
        "    normally_reportable: []\n"
        "    normally_trackable: [something]\n"
        "    normally_below_threshold: [something]\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="normally_reportable"):
        load_materiality_config(tmp_path)
