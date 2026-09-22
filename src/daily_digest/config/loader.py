"""Load and validate the YAML files under ``config/``."""

from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from daily_digest.config.errors import ConfigError
from daily_digest.config.schema import AppConfig, EventTypesConfig, ModelsConfig

APP_CONFIG_FILENAME = "app.yaml"
MODELS_CONFIG_FILENAME = "models.yaml"
EVENT_TYPES_CONFIG_FILENAME = "event_types.yaml"


def load_yaml(path: Path) -> dict[str, object]:
    """Read a YAML file and return its top-level mapping.

    Raises:
        ConfigError: the file is missing, unreadable, not valid YAML, or does
            not have a mapping at its root.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"configuration file not found: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"could not read configuration file {path}: {exc}") from exc

    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc

    if parsed is None:
        raise ConfigError(f"configuration file is empty: {path}")
    if not isinstance(parsed, dict):
        raise ConfigError(f"expected a mapping at the root of {path}, got {type(parsed).__name__}")
    return parsed


def _validate[ModelT: BaseModel](
    model: type[ModelT], data: dict[str, object], path: Path
) -> ModelT:
    """Build ``model`` from ``data``, reporting field paths on failure."""
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
            for error in exc.errors()
        )
        raise ConfigError(f"invalid configuration in {path}: {problems}") from exc


def load_app_config(config_dir: Path | str) -> AppConfig:
    """Load and validate ``<config_dir>/app.yaml``."""
    path = Path(config_dir) / APP_CONFIG_FILENAME
    return _validate(AppConfig, load_yaml(path), path)


def load_models_config(config_dir: Path | str) -> ModelsConfig:
    """Load and validate ``<config_dir>/models.yaml``."""
    path = Path(config_dir) / MODELS_CONFIG_FILENAME
    return _validate(ModelsConfig, load_yaml(path), path)


def load_event_types_config(config_dir: Path | str) -> EventTypesConfig:
    """Load and validate ``<config_dir>/event_types.yaml``."""
    path = Path(config_dir) / EVENT_TYPES_CONFIG_FILENAME
    return _validate(EventTypesConfig, load_yaml(path), path)
