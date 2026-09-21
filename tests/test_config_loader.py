"""The loader reads the real config files and fails loudly on bad input."""

from pathlib import Path

import pytest

from daily_digest.config import (
    ConfigError,
    load_app_config,
    load_models_config,
    load_yaml,
)


def test_real_app_config_loads(config_dir: Path) -> None:
    config = load_app_config(config_dir)

    assert config.environment == "development"
    assert config.logging.level == "INFO"
    assert config.paths.state_dir == Path("state")


def test_real_models_config_loads(config_dir: Path) -> None:
    config = load_models_config(config_dir)

    # The four stages named in build brief section 4.1.
    assert set(config.stages) == {
        "candidate_extraction",
        "verification",
        "daily_writer",
        "weekly_writer",
    }
    assert config.stages["verification"].provider == "anthropic"
    assert all(stage.model for stage in config.stages.values())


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
