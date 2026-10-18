# ADR-0033: An optional Flex service tier for the verification stage

- **Status:** Accepted (capability merged disabled; enabling it is a separate configuration change)
- **Date:** 2026-10-18
- **Milestone:** Cost reduction, after the V2 PostgreSQL production activation

## Context

Verification (`gpt-6-sol`, `reasoning_effort: high`) is about half of a Daily's cost: about
85 calls at a measured $0.0236 each on the Standard tier. OpenAI's Flex tier prices both Sol
and Luna at exactly half of Standard in every column (pricing page, 2026-10-18), at the
price of slower responses and occasional capacity refusals. A Luna triage gate that would
have skipped some of these calls was evaluated and rejected (it missed ledger UPDATEs), so the
saving has to come from the tier, not from fewer verifications.

Facts that constrain the design:

- The provider is hand-rolled `httpx` (ADR-0010). There is no SDK, and `httpx` retries nothing
  by default, so every retry is `OpenAIProvider`'s own loop and is visible to the telemetry
  client (ADR-0032).
- OpenAI documents a Flex capacity refusal as "429 Resource Unavailable" and says it is not
  charged. It does not document the body. The existing 429 path treats any 429 as a rate limit
  and retries on the same tier.
- A timed-out request may still complete and be billed, so a different-tier retry after one
  could be paid twice.
- Telemetry already records the tier the *response* reports, and pricing already selects an
  entry by that tier; a tier with no entry is left unpriced (NULL), never guessed.

## Decision

- `StageModelConfig.service_tier` is `standard` (default; no `service_tier` is sent, so the
  request is byte-for-byte what it was) or `flex`. `OpenAIProvider(service_tier="flex")` sends
  `"service_tier": "flex"`. Nothing else in the request changes: model, effort, prompt,
  schema and evidence are untouched.
- **One fallback only.** A 429 on a Flex request whose error `code`, `type` or `message`
  contains "resource unavailable" is answered with one Standard request, immediately, and the
  rest of that call stays on Standard. It does not spend a retry attempt. Everything else
  follows the existing same-tier rules and is never answered with a different tier: timeouts,
  connection errors, 5xx, ordinary rate limits, a spent quota and any 429 whose body is not
  clearly a capacity refusal. The refusal is detected by an internal exception that is neither
  a rate-limit nor a transient error, so no generic retry path can swallow it.
- Cost is attributed from the tier the successful response reports. A Flex request served on
  Standard is priced at Standard. Flex entries are added to `config/pricing.yaml` for
  `gpt-6-sol` only (effective 2026-10-18); a Flex response for a model without an entry stays
  unpriced. `ModelResponse.service_tier` carries the reported tier for callers.
- Flex requests use a 900 s per-request timeout (`FLEX_SOL_TIMEOUT_SECONDS`) instead of 300 s.
- The shipped `config/models.yaml` keeps verification on `standard`. Enabling Flex is the
  one-line change in `docs/operations/flex.md`, made after the smoke gate.
- No schema, migration, run-status, idempotency or atomicity change. A fallback is two
  `provider_calls` rows of one logical call (the refusal with `http_status` 429, then the served
  request); the run's completion transaction is untouched.

## Consequences

- Verification cost halves at the same model and effort. Verification takes about 3x longer
  (measured median 27.9 s against 7.8 s), which lengthens a Daily by roughly half an hour.
- The capacity-refusal body shape is not documented, so detection is deliberately strict. If a
  real refusal does not contain the words "resource unavailable", it is not recognised: the
  call retries on Flex up to the usual attempts and then fails the run (never silently
  upgrades). That is the safe failure, and the first Flex Daily must be checked for it.
- A fallback is uncharged to refuse but charged on Standard, so the cost saving shrinks by the
  share of calls that fall back.
- Flex is limited to the verification stage. Writers, extraction and adjudication stay on
  Standard.

## Alternatives considered

- **Fall back on any failure.** Rejected: a timeout may be billed, so a Standard retry could
  pay twice, and it would hide a real outage behind a quiet price increase.
- **Retry Flex with backoff on a capacity refusal.** Valid per OpenAI and cheaper, but it can
  stall a Daily for an unbounded time. Immediate Standard keeps the run's duration bounded.
- **A Luna pre-verification gate.** Evaluated and rejected: 97.8% useful recall on an
  untouched holdout and two missed ledger UPDATEs, against thresholds of 99% and zero.
- **Priority or batch tiers.** Batch is asynchronous and cannot serve a pipeline that
  verifies in sequence; Priority costs more.
