"""Search provider failures.

The class split *is* the retry policy: :class:`ProviderRateLimitError` and
:class:`ProviderTransientError` are worth trying again, and nothing else is.
Retrying an authentication failure or a malformed response only wastes quota
and delays the real error.
"""


class ProviderError(Exception):
    """Base for every search provider failure."""

    retryable = False


class ProviderNotConfiguredError(ProviderError):
    """The provider cannot run because a credential or setting is missing."""


class ProviderAuthError(ProviderError):
    """The provider rejected our credentials (HTTP 401/403).

    Never retried: the key will not become valid by asking again.
    """


class ProviderRateLimitError(ProviderError):
    """The provider is throttling us (HTTP 429)."""

    retryable = True

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        """Seconds the provider asked us to wait, when it said."""


class ProviderTransientError(ProviderError):
    """A server-side or network failure that may not recur (HTTP 5xx, timeout)."""

    retryable = True


class ProviderResponseError(ProviderError):
    """The provider replied, but not with something we can parse.

    Not retryable - a malformed body is very unlikely to fix itself, and
    retrying hides the defect. Carries a truncated copy of the payload,
    because that is the only way to diagnose it after the fact.
    """

    _SNIPPET_LIMIT = 2_000

    def __init__(self, message: str, *, raw_payload: str | None = None) -> None:
        super().__init__(message)
        self.raw_payload = raw_payload

    @property
    def payload_snippet(self) -> str | None:
        """A bounded excerpt of the offending payload, safe to log."""
        if self.raw_payload is None:
            return None
        return self.raw_payload[: self._SNIPPET_LIMIT]
