# ADR-0032: Provider call telemetry and cost accounting

- **Status:** Accepted (a decision; nothing here is implemented yet)
- **Date:** 2026-10-06
- **Milestone:** V2 infrastructure (`infra/v2-postgres-runtime`). It supersedes the earlier
  plan to defer usage and cost tables to M10; it follows ADR-0031.

## Context

`docs/DATABASE_RUNTIME_ARCHITECTURE_V2.md` (sections 11.14 and 22) deferred normalised
provider usage and cost tables until M10's "API usage limits" and M9B's cost
observations. Usage stayed JSONB on `domain_runs` and `digests`.

That deferral has been reversed. The first live runs on the PostgreSQL runtime should
leave a clean, granular usage and cost history, and observability added after cutover
cannot recover the runs it missed.

A read-only inventory of the code showed that today's usage records cannot provide that
history:

- **`ProviderUsage` is an aggregate of successful logical calls.** It is built per stage
  and per domain run (and per digest for the writers) from `ModelResponse` and
  `SearchResponse`, and summed. It is not a record of requests.
- **Retries collapse into a count.** `retry_count` says how many retries there were. It does
  not say what each request returned, how long it took, or what it cost.
- **Billed requests whose result was refused are dropped.** A response that is
  `incomplete`, a refusal, a schema mismatch, or a verification or writer answer that
  fails validation after its one repair never reaches an aggregate, although the request
  was made.
- **A FAILED run loses the aborted domain.** `RunAbortedError` leaves `run_domain` before
  any usage object is built, so that domain's earlier spend is never recorded.
- **Evidence searches have no usage.** The targeted verification searches share the
  collection `search` provider. `search_requests` counts planned queries, and
  `evidence_searches` is a count of queries.
- **Unknown usage becomes zero.** A missing usage field is read as `0`, and a stage with
  no configured price reports an estimated cost of `0.0`, which is indistinguishable from
  "free".
- **There is no correlation key.** `ProviderUsage.run_id` is a fresh research-run id
  minted per object. It identifies no shadow run, attempt or domain run.
- **The retry loops are in the providers.** `OpenAIProvider.generate` and
  `BraveSearchProvider.search` each retry up to three times, and both already accept an
  injected `httpx.Client`.

## Decision

**Scope and timing**

1. **Provider-call telemetry is brought forward.** It is implemented after
   `PostgresRuntimeStore` and before PostgreSQL CLI and runtime wiring. The roadmap
   becomes: persistence seams, PostgreSQL foundation, `PostgresRuntimeStore`,
   **provider-call telemetry**, CLI and runtime wiring, import and equivalence, cutover.
   The earlier deferral of normalised usage and cost tables to M10 is superseded.
   Usage-limit *enforcement*, which is M10 scope, is not.

**Telemetry is not authority**

2. **Telemetry is non-authoritative operational data.** It never determines Story state,
   run status, Digest state, the version compare-and-swap, `ledger_version` or canonical
   verification state. No runtime decision reads it.
3. **Telemetry is fail-open.** If a request completes and its telemetry write fails, the
   failure is logged as a warning and the run continues. Telemetry may be disabled or
   degraded for the rest of the command, and is not retried aggressively. A telemetry
   failure never turns a Daily or Weekly that would have succeeded into a failure, and
   never reaches the advisory-lock connection.

**What a row is**

4. **One row per actual external request.** The future `provider_calls` table represents
   one real API or network request. It is not a `ProviderUsage` aggregate and not a
   pipeline stage. A retry is another row.
5. **Logical calls group retries.** `logical_call_id` groups the actual requests that
   belong to one logical provider invocation: one `generate()` or `search()`. A model call
   that is requested, then retried twice, is three rows with one `logical_call_id`
   (request 0, retry 1, retry 2). A **repair** is a separate logical call, because it is
   a new prompt and a new request.
6. **A command-level `invocation_id`** distinguishes separate executions of a command
   that refer to the same run and attempt identity. This matters for persistence failures,
   and for retries whose durable attempt number was never consumed, where two commands
   share a `(run_id, attempt_number)`.
7. **Correlation is soft: no foreign keys to canonical run tables.** `provider_calls`
   keeps `run_id`, `attempt_number`, `invocation_id`, `domain` and `stage` (with the run
   kind and the logical-call identity above), but has **no foreign key to `runs`,
   `run_attempts` or `domain_runs`**. A paid request happens before any canonical run row
   exists, and the spend of a failed or uncommitted attempt must stay observable even when
   that attempt's rows were never persisted. This is intentional.
   Candidate and Story identifiers are **not** recorded in V1 telemetry; the correlation
   level is run, attempt, domain and stage.

**Connection and instrumentation**

8. **Telemetry uses its own database connection,** never the `PostgresRuntimeStore`
   advisory-lock session. The connection is:
   - autocommit;
   - opened lazily, on the first telemetry write;
   - short in connect timeout and statement timeout;
   - closed when the command ends;
   - not pooled, at least initially.

   A command that makes no provider call, such as `ALREADY_COMPLETED`, therefore opens no
   telemetry connection.
9. **Instrument the HTTP request boundary, not the retry loops.** The preferred design
   observes every actual request through the existing injectable HTTP client seam of the
   providers, and leaves the Brave and OpenAI retry logic unchanged. The exact `httpx`
   wrapper is chosen at implementation after testing response-body and stream handling,
   but instrumentation stays outside the providers' retry business logic.
10. **Context is scoped application context,** most likely `contextvars`. It carries
    `invocation_id`, `run_id`, run kind, `attempt_number`, `domain`, `stage` and
    `logical_call_id` to the request boundary.

**Stages**

11. **The initial cost-producing stages** use the pipeline's own names:
    `collection`, `candidate_extraction`, `duplicate_adjudication`,
    `verification_evidence`, `verification`, `daily_writer` and `weekly_writer`. They are
    **not** a database enum or a list in a `CHECK`; adding a stage must not need a
    migration. The database enforces only a safe identifier shape. The evidence searches
    share the collection search provider today, so they must be labelled distinctly where
    they are called, not by changing a retry loop.

**What is recorded**

12. **Normalised fields plus the provider's own usage.** Each row carries the common
    fields needed for analytics, and a `raw_usage` JSONB holding the provider's usage
    object where one is returned (never a response body or prompt). The normalised fields
    include `input_tokens`, `cached_input_tokens`, `cache_write_tokens`, `output_tokens`,
    `reasoning_tokens` and `request_units`. Analytics should not depend on JSON extraction
    where a stable column is useful.
13. **NULL means unknown; 0 means the provider said zero.** A missing, partial, failed or
    ambiguous response leaves its fields NULL. Missing usage is never turned into zero,
    and an unknown-cost request is never recorded as zero-cost. A request that timed out
    after the server began work has unknown usage and unknown cost.
14. **Token relationships:**
    - `cached_input_tokens` are part of `input_tokens`;
    - `cache_write_tokens`, where reported, are also part of the input-token accounting;
    - `reasoning_tokens` are part of `output_tokens`.

    So reasoning tokens are never charged again on top of output tokens.
15. **One model for token-priced and request-priced providers.**
    - OpenAI may report token usage and related details.
    - Brave Search is request-oriented. Its token fields are NULL, and `request_units`
      holds the request quantity where it is determinable.

    The common model must not pretend every provider is token-based, and a further
    provider must not require redesigning the table.

**Cost**

16. **Estimated cost comes from versioned configuration, with a snapshot on each row.**
    Prices live in Git-controlled configuration, expected at `config/pricing.yaml`
    (created at implementation, not now). Historical estimates are **never** computed by
    joining old calls to today's prices.
17. **Each priced call keeps its price snapshot:** `estimated_cost_usd`, `pricing_version`
    and a `pricing_basis` JSONB holding the exact rates and assumptions used at capture
    time. A later change to the configuration does not alter an earlier row. A call with
    no matching price, or unknown usage, has no estimate (NULL), not zero.
18. **Terminology: `estimated_cost_usd`.** It is an estimate at configured public list
    prices. It is never called billed, invoice or actual cost, because credits,
    discounts, negotiated rates and later billing adjustments can differ, and this system
    performs no invoice reconciliation.
19. **The pricing configuration must be able to express:** provider; product or model;
    processing or service tier; effective date; input rate; cached-input rate;
    cache-write rate; output rate; and a context band where one applies. This ADR fixes
    **no** rate. Implementation verifies and enters only the rates the configured
    DailyDigest models and providers need.
20. **The conceptual formula** for a token-priced call:

    ```text
    ordinary_input_tokens = input_tokens - cached_input_tokens - cache_write_tokens

    estimated_cost = ordinary_input_tokens x input_rate
                   + cached_input_tokens   x cached_input_rate
                   + cache_write_tokens    x cache_write_rate
                   + output_tokens         x output_rate
    ```

    Reasoning tokens are already inside `output_tokens` and are not charged twice. A
    request-priced product uses its own request-unit formula instead.

**Storage and use**

21. **`provider_calls` is append-only.** The runtime role is expected to hold `SELECT` and
    `INSERT` only: no `UPDATE`, `DELETE` or `TRUNCATE`. Retention is a later maintenance
    concern.
22. **The initial raw table must support** these questions, with no aggregate or
    materialised tables:
    - total estimated cost per Daily and per Weekly;
    - cost by domain, by pipeline stage, and by provider and model;
    - input, output, cached and reasoning tokens;
    - retry spend;
    - the spend of failed runs;
    - usage and cost trends.

**Existing usage is unchanged**

23. **`ProviderUsage`, `domain_runs.usage`, `digests.writer_usage` and the existing usage
    artefacts stay as they are,** for backwards compatibility. They remain aggregate
    summaries of successful logical calls. `provider_calls` becomes the granular source
    for actual requests, retries, failed calls, evidence searches, aborted-domain spend,
    and token and cost analytics.
24. **The two representations may differ by design.** The aggregates leave out failed
    requests, retries, evidence searches and aborted domains, so their totals will not
    match `provider_calls`. `provider_calls` is the single authority for usage and cost;
    the aggregates are never a cost source. `ProviderUsage` is not deprecated, and
    deriving or retiring it is deferred.

**Still deferred**

25. **Not decided or built here:**
    - billing reconciliation and billing-export imports;
    - usage-limit enforcement (M10);
    - dashboards;
    - cost-budget alerts;
    - retention and partitioning;
    - analytics or materialised views;
    - Exa telemetry;
    - candidate-level and Story-level cost attribution;
    - a read-only analytics role;
    - derivation or removal of the `ProviderUsage` aggregates.

**This decision does not authorise:**
- any change to extraction, consolidation, adjudication, verification, mutation planning,
  reporting, prompts or materiality;
- any change to a provider's retry or backoff behaviour;
- any change to M9B, whose Git/JSONL runtime records no provider-call telemetry;
- anything that lets telemetry gate, delay or fail a run.

## Implementation notes

Added when the slice was built (2026-10-06). They settle details the decisions above left
open and change none of them.

- **The boundary is `httpx.Client.send`.** `TelemetryClient` subclasses `httpx.Client` and
  overrides `send`, the one method `get` and `post` both reach. A non-streamed body has been
  read by then, so observing it consumes nothing; a streamed response is returned unread.
  The providers' retry loops, backoff and constructors are unchanged. An injected client
  replaces the provider's own, so `live_providers` constructs it with the timeout the
  provider would have used, and tests pin that.
- **`success`** means the provider answered with a completed response (HTTP 2xx, body not
  reporting `failed` or `incomplete`). It is not a judgement on usability: a refusal or a
  schema mismatch is `success = true` with its usage kept. The schema requires only that a
  failure names an `error_type`; it does not force `success = (error_type IS NULL)`.
- **Brave units.** An answered request is `request_units = 1`. Brave bills only successful
  requests, so a received error response is a known `0`; a timeout or transport failure is
  NULL.
- **Tier and band.** The price entry is selected by the response's `service_tier` (so a
  response with no tier is unpriced) and by `input_tokens` including cached tokens, at the
  threshold OpenAI states on its pricing page. Only the Standard tier is listed; `default`
  is the response value for standard pricing.
- **Unreported cache fields** are treated as zero *for pricing only*, and the snapshot says
  so in `assumptions`; the columns stay NULL. A cached or cache-write quantity with no
  configured rate leaves the call unpriced.
- **Ids.** `pcl_` (logical call) and `inv_` (invocation) are minted like the other ids.
  A request outside any logical-call scope is kept as its own call under the stage
  `unscoped`, never dropped.
- **Where the scopes open.** The orchestrator opens the command scope around provider work
  (`run_daily`, `run_weekly`) and the domain scope around `run_domain`; the shadow
  `FailFast*Provider` wrappers open one logical-call scope per call and carry the stage.
  Evidence searches get their own wrapper over the same provider
  (`run_domain(evidence_search=)`), so they are labelled `verification_evidence`.
- **Stage labels are explicit.** Every `FailFast*Provider` takes a required `call_stage`
  (`Stage` enum); it is never derived from the abort label, which only happens to match for
  some stages.
- **One row is one `httpx.Client.send`.** The configured providers do not follow redirects,
  so one `send` is one external request. A future provider that follows redirects inside a
  `send` would hide hops inside one row; revisit the instrumentation then.
- **Cost is quantised once to eight decimal places with `ROUND_HALF_EVEN`** (column
  `numeric(14, 8)`).
- **`pricing_version` is `provider/product/tier/band@effective_from#digest`.** The digest
  (SHA-256 of the entry's canonical content, eight hex characters) makes the version name
  the actual entry, so a rate edited under an unchanged date cannot share a version. The
  rule "add an entry with a later `effective_from`" stands. `pricing_basis` is still the
  audit source.
- **Unreported `cached_tokens` leaves a call unpriced.** Reported zero prices normally; an
  absent `cache_write_tokens` is priced as 0 with the assumption recorded.
- **Pricing is not a core dependency.** `load_registries` does not load `pricing.yaml`;
  whatever enables telemetry loads it with `load_pricing_config` and passes it to
  `live_providers(settings, registries, telemetry, pricing)`. A command without telemetry
  needs no valid price file, so telemetry configuration cannot stop the M9B path. The file
  is still hashed into `config_fingerprint` with every other `config/*.yaml`.
- **Wired for the PostgreSQL runtime only.** `--runtime postgres` Daily and Weekly commands
  create a `PostgresTelemetrySink` on the runtime DSN, load `config/pricing.yaml`
  (`load_pricing_config`; a malformed file stops that command with exit 2 before any
  provider exists), and call `live_providers(settings, registries, sink, pricing, stack=)`.
  The command's `ExitStack` closes the telemetry clients, then the sink, then the store. The
  Git runtime passes no sink and needs no pricing file. The sink connects lazily, so
  `ALREADY_COMPLETED`, a busy runtime and control commands (`resolve`, `allow-distinct`)
  open no telemetry connection.
- **An unscoped request warns.** A request recorded inside a command but outside any
  logical-call scope still becomes an `unscoped` row, and now logs one warning per client.
  A complete Daily or Weekly produces none (tested).
- **First live run: read `service_tier` before changing anything.** Pricing is unchanged: a
  row is priced only when the response's `service_tier` matches a configured entry
  (`default`). The first real PostgreSQL run must inspect the recorded `service_tier` (and
  how many rows are unpriced) before anyone decides whether an explicit request tier should
  be configured. This milestone changes no provider request.

## Relationship to existing ADRs

- **ADR-0031 (V2 PostgreSQL runtime)** is **extended, not changed.** Its rules still hold:
  the advisory-lock connection is correctness-critical (decision 4), and usage and error
  *files* are non-authoritative diagnostics (decision 7). Telemetry adds a new,
  equally non-authoritative table beside them, on its own connection.
- **ADR-0013 and ADR-0010 (OpenAI-only V1, hand-rolled `httpx`)** are unchanged. The
  instrumentation uses the `client=` seam they left, and pricing and usage fields are
  verified against the provider's current documentation at implementation (ADR-0010).
- **ADR-0016 (Exa shadow provider)** is unchanged. Exa is not instrumented.
- **ADR-0029 (shadow operation)** is unchanged. A new `config/*.yaml` changes the
  recorded `config_fingerprint` value of runs made after it is added; it changes no
  behaviour.

## Consequences

**What gets easier:**
- Cost and usage by run, stage, domain and model, from the first live PostgreSQL run.
- The spend of FAILED and BLOCKED attempts, of retries, and of attempts that were never
  persisted, all visible.
- Historical estimates that do not move when prices change.
- A path to reconcile against a provider's own usage data later (nothing in the table
  prevents it; none is built now).

**What gets harder, or costs:**
- **A second database connection** per command that makes provider calls, with its own
  failure handling.
- **A new `config/pricing.yaml` to maintain.** Wrong or absent prices give wrong or NULL
  estimates, never an error.
- **Two usage representations that disagree by design.** Documentation and review text
  must say which is which.
- **Telemetry can be lost** if its connection fails (decision 3). It is an
  operational record, not an audit ledger. A local file of undelivered records, if ever
  wanted, is deferred.

## Alternatives considered

- **Keep deferring to M10.** Rejected: cutover would then start with no per-call
  history, and the first live runs are the ones worth measuring.
- **Aggregate rows built from `ProviderUsage`.** Rejected: that is the representation
  that loses retries, failed requests, evidence searches and aborted-domain spend.
- **Instrument inside the provider retry loops.** Rejected for now: those loops are
  exercised by M9B and every evaluation tool, and the `client=` seam already exists.
- **Foreign keys to the run tables.** Rejected: the paid request precedes the rows, and
  failed attempts would lose their spend.
- **Write telemetry on the lock connection, or inside the completion transaction.**
  Rejected: a telemetry error must never void the lock, and a rolled-back completion
  must not erase the spend it incurred.
- **A price-book table with effective dates.** Rejected as the first step: configuration
  in Git is simpler to review and needs no data migration, and a snapshot is still
  needed on each row.
- **Join calls to current prices at query time.** Rejected: it rewrites history whenever
  a price changes.
