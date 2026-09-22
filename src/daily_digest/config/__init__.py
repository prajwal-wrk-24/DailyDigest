"""Configuration foundation: typed YAML schemas plus environment settings."""

from daily_digest.config.errors import ConfigError
from daily_digest.config.loader import (
    APP_CONFIG_FILENAME,
    EVENT_TYPES_CONFIG_FILENAME,
    MODELS_CONFIG_FILENAME,
    load_app_config,
    load_event_types_config,
    load_models_config,
    load_yaml,
)
from daily_digest.config.schema import (
    AppConfig,
    Environment,
    EventTypeDefinition,
    EventTypesConfig,
    LogFormat,
    LoggingConfig,
    LogLevel,
    ModelsConfig,
    PathsConfig,
    Provider,
    StageModelConfig,
)
from daily_digest.config.settings import Settings

__all__ = [
    "APP_CONFIG_FILENAME",
    "EVENT_TYPES_CONFIG_FILENAME",
    "MODELS_CONFIG_FILENAME",
    "AppConfig",
    "ConfigError",
    "Environment",
    "EventTypeDefinition",
    "EventTypesConfig",
    "LogFormat",
    "LogLevel",
    "LoggingConfig",
    "ModelsConfig",
    "PathsConfig",
    "Provider",
    "Settings",
    "StageModelConfig",
    "load_app_config",
    "load_event_types_config",
    "load_models_config",
    "load_yaml",
]
