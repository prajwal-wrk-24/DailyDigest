"""Configuration error types."""


class ConfigError(Exception):
    """Raised when configuration cannot be located, parsed or validated.

    The loader deliberately collapses missing files, malformed YAML and schema
    validation failures into this single type so callers have one thing to catch
    and users get one consistent message format.
    """
