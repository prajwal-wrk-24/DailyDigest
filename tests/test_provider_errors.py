"""The provider error hierarchy is the retry policy (Milestone 9A adds quota).

Retryable: throttling and transient failures. Never retried: credentials,
exhausted quota, missing configuration and unusable responses.
"""

import pytest

from daily_digest.providers.errors import (
    ProviderAuthError,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransientError,
)


@pytest.mark.parametrize(
    ("error", "retryable", "classification"),
    [
        (ProviderRateLimitError("x"), True, "rate_limited"),
        (ProviderTransientError("x"), True, "transient"),
        (ProviderQuotaExhaustedError("x"), False, "quota_exhausted"),
        (ProviderAuthError("x"), False, "auth"),
        (ProviderNotConfiguredError("x"), False, "not_configured"),
        (ProviderResponseError("x"), False, "response"),
        (ProviderError("x"), False, "provider"),
    ],
)
def test_each_error_says_whether_to_retry_and_why(
    error: ProviderError, retryable: bool, classification: str
) -> None:
    assert error.retryable is retryable
    assert error.classification == classification
    assert error.attempts is None
