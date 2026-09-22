# ADR-0007: HTTP client and the search provider abstraction

- **Status:** Accepted
- **Date:** 2026-09-22
- **Milestone:** 2

## Context

Milestone 2 is the first code to leave the process. It needs an HTTP client, an
interface that keeps Brave replaceable (brief section 4.1 requires provider
neutrality), and a failure model that distinguishes what is worth retrying from what is
not.

Two constraints pull against each other. ADR-0002 set a deliberately small runtime
dependency budget - three packages - and a new one needs justification. But the brief
requires handling rate limits, transient failures and retries properly, and normal CI
must make no external API calls, which means every provider test needs a way to script
HTTP responses.

## Decision

**`httpx` as the HTTP client**, taking the runtime dependency count to four.

The decisive reason is testing, not ergonomics. `httpx.MockTransport` lets a test
supply a handler function that receives a real `Request` and returns a real `Response`,
exercising the entire client stack with **no additional test dependency**. The
alternatives each need a second package to reach the same place: `requests` needs
`responses` or `requests-mock`; `urllib` needs hand-rolled monkeypatching that tests the
patch rather than the code. Counting test dependencies as well as runtime ones, httpx is
the *smaller* choice.

**A minimal ABC, not a plugin framework.** `SearchProvider` declares a `name` and one
`search()` method. `SearchRequest` carries only what varies per query - query text,
result count, freshness - while credentials, timeout and region are constructor
arguments, because they do not change between queries. There is no registry, no
discovery, no capability negotiation: nothing has a second provider yet, and the brief
warns against abstractions for hypothetical requirements (section 13).

**The error hierarchy encodes the retry policy.** `ProviderError` carries a `retryable`
flag; `ProviderRateLimitError` and `ProviderTransientError` set it, and
`ProviderAuthError`, `ProviderResponseError` and `ProviderNotConfiguredError` do not.
Retries are bounded by configuration (default 3 attempts), use exponential backoff with
jitter, and honour `Retry-After` when the provider sends one. The sleep function is
injected so tests exercise backoff without waiting.

**The API key is required at construction**, read from `BRAVE_SEARCH_API_KEY` via
`Settings` and never from YAML.

## Consequences

Every provider test runs against `MockTransport`, so the suite is fast, deterministic
and free. Combined with the autouse fixture that blocks real transports, "CI makes no
external API calls" is enforced rather than promised.

Classifying failures by type means the retry decision is made once, at the point where
the HTTP status is known, instead of being re-derived by every caller. A caller catches
`ProviderError` and gets a useful classification; it never branches on a status code.

Requiring the key at construction means a missing credential fails at the moment
something tries to search, with a message naming the variable - not at import time,
where it would block unrelated commands, and not mid-run with a confusing 401.

The costs:

- **A fourth runtime dependency**, and httpx pulls in `httpcore`, `anyio`, `certifi`,
  `h11` and `idna`. That is a real increase in install surface, accepted because the
  testing story is worth more than the transitive count.
- **The ABC is a guess about the second provider.** If a replacement needs pagination,
  streaming or async, the interface will have to change. That is cheap now, with one
  implementation; it gets more expensive with each one added.
- **Synchronous only.** Queries run one after another. Fine at 19 queries per run; if
  collection grows enough for latency to matter, httpx supports async, but nothing needs
  it yet.
- **Retry timing is untested against reality.** Backoff is verified against an injected
  sleep, which proves the delays computed but not that they suit Brave's actual limits.
  Only live running will tell.

## Alternatives considered

**`requests` + `responses`.** The most familiar combination, but two dependencies to
httpx's one, and `requests` has no async path if one is ever needed.

**Standard library `urllib.request`.** Zero dependencies. Rejected: retries, timeouts,
connection pooling and header handling would all be hand-written, and testing would mean
monkeypatching `urlopen` - so the tests would verify the monkeypatch as much as the code.
Unlike the UUIDv7 helper in ADR-0006, this is not forty lines of pure logic; it is a
meaningful amount of network plumbing that is easy to get subtly wrong.

**A `Protocol` instead of an ABC.** Structurally lighter, no inheritance required.
Rejected narrowly: an ABC states the contract where the replacement provider is written,
and gets checked when the class is defined rather than at the call site.

**A provider registry with configuration-driven selection.** Would match how
`config/models.yaml` selects model providers. Deferred until there is a second search
provider to select between - building the switch before the thing being switched to is
exactly the speculative abstraction the brief rules out.
