-- 0002: provider-call telemetry (ADR-0032).
--
-- Additive only: one new table, two indexes and one grant. Nothing in 0001 changes.
--
-- provider_calls is NON-AUTHORITATIVE operational telemetry. No runtime decision reads
-- it: it never determines Story state, run status, a digest, the version check or
-- ledger_version, and a failure to write it never fails a run.
--
-- Applied by the migration role, which owns the table. The runtime role
-- (dailydigest_app, named literally as in 0001) gets SELECT and INSERT only, so the
-- table is append-only.
--
-- One row is ONE ACTUAL EXTERNAL REQUEST. A retry is another row. Rows that belong to
-- one logical invocation (one generate() or search() call, however many requests it
-- took) share logical_call_id; retry_number is the request's place in it (0 is the first
-- request). A repair is a new prompt, so a new logical call.

CREATE TABLE dailydigest.provider_calls (
    -- Identity: the logical call and the request within it. No surrogate key.
    logical_call_id     text NOT NULL
                        CHECK (logical_call_id ~ '^pcl_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
    retry_number        smallint NOT NULL CHECK (retry_number >= 0),

    -- Correlation (soft: NO foreign keys, see the table comment). A paid request happens
    -- before any run, attempt or domain-run row exists, and for a failed or uncommitted
    -- attempt those rows may never exist.
    invocation_id       text NOT NULL
                        CHECK (invocation_id ~ '^inv_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
    run_id              text NOT NULL CHECK (run_id <> ''),
    run_kind            text NOT NULL CHECK (run_kind IN ('daily', 'weekly')),
    attempt_number      integer NOT NULL CHECK (attempt_number >= 1),
    domain              text CHECK (domain <> ''),
    -- The stage is an identifier shape, not an enum: a new pipeline stage must not
    -- need a migration.
    stage               text NOT NULL CHECK (stage ~ '^[a-z][a-z0-9_]*$'),

    provider            text NOT NULL CHECK (provider ~ '^[a-z][a-z0-9_]*$'),
    operation           text NOT NULL CHECK (operation ~ '^[a-z][a-z0-9_]*$'),
    model               text CHECK (model <> ''),
    served_model        text CHECK (served_model <> ''),
    service_tier        text CHECK (service_tier <> ''),
    reasoning_effort    text CHECK (reasoning_effort <> ''),

    started_at          timestamptz NOT NULL,
    latency_ms          integer NOT NULL CHECK (latency_ms >= 0),

    -- success: the provider answered with a completed response (an HTTP 2xx whose body
    -- does not report the response as failed or incomplete). It is NOT a verdict on
    -- whether the pipeline could use the content: a refusal or a schema mismatch is
    -- found later, costs the same, and is still success = true here. A failure names
    -- its error_type; a success may not need one, so that is the only link enforced.
    success             boolean NOT NULL,
    http_status         smallint CHECK (http_status BETWEEN 100 AND 599),
    error_type          text CHECK (error_type <> ''),
    error_code          text CHECK (error_code <> ''),
    provider_request_id text CHECK (provider_request_id <> ''),

    -- Usage. NULL = the provider did not report it / unknown. 0 = the provider said zero.
    -- Never write an unknown as 0.
    input_tokens        integer CHECK (input_tokens >= 0),
    cached_input_tokens integer CHECK (cached_input_tokens >= 0),
    cache_write_tokens  integer CHECK (cache_write_tokens >= 0),
    output_tokens       integer CHECK (output_tokens >= 0),
    reasoning_tokens    integer CHECK (reasoning_tokens >= 0),
    request_units       integer CHECK (request_units >= 0),
    raw_usage           jsonb CHECK (jsonb_typeof(raw_usage) = 'object'),

    -- An estimate at configured list prices, with the price snapshot used. All three are
    -- NULL (unpriced: never 0) or all three are set.
    estimated_cost_usd  numeric(14, 8) CHECK (estimated_cost_usd >= 0),
    pricing_version     text CHECK (pricing_version <> ''),
    pricing_basis       jsonb CHECK (jsonb_typeof(pricing_basis) = 'object'),

    created_at          timestamptz NOT NULL DEFAULT now(),

    PRIMARY KEY (logical_call_id, retry_number),

    CONSTRAINT provider_calls_answered_has_status CHECK (NOT success OR http_status IS NOT NULL),
    CONSTRAINT provider_calls_failure_names_error CHECK (success OR error_type IS NOT NULL),
    CONSTRAINT provider_calls_code_needs_error CHECK (error_code IS NULL OR error_type IS NOT NULL),
    -- Cache reads and writes are parts of the input count; reasoning is part of the
    -- output count. Each is checked only when both numbers are known.
    CONSTRAINT provider_calls_cached_within_input CHECK (
        input_tokens IS NULL
        OR coalesce(cached_input_tokens, 0) + coalesce(cache_write_tokens, 0) <= input_tokens
    ),
    CONSTRAINT provider_calls_reasoning_within_output CHECK (
        output_tokens IS NULL OR reasoning_tokens IS NULL OR reasoning_tokens <= output_tokens
    ),
    CONSTRAINT provider_calls_priced_together CHECK (
        (estimated_cost_usd IS NULL) = (pricing_version IS NULL)
        AND (pricing_version IS NULL) = (pricing_basis IS NULL)
    )
);

-- Cost per Daily or Weekly, and failed-run spend: everything one attempt spent. A
-- retried attempt number is told apart by invocation_id.
CREATE INDEX provider_calls_run_idx ON dailydigest.provider_calls (run_id, attempt_number);
-- Trends and date-bounded totals by provider, model or stage.
CREATE INDEX provider_calls_started_idx ON dailydigest.provider_calls (started_at);

COMMENT ON TABLE dailydigest.provider_calls IS
    'Non-authoritative provider-call telemetry (ADR-0032): one row per ACTUAL external request, never read by a run to decide anything. Intentionally has no foreign keys to runs, run_attempts or domain_runs: provider spend happens before those rows exist and must stay visible when they never do. Append-only for the runtime role (SELECT, INSERT). Differs from ProviderUsage and domain_runs.usage by design: it includes retries, failed and rejected responses, evidence searches and aborted domains.';
COMMENT ON COLUMN dailydigest.provider_calls.logical_call_id IS
    'Groups the actual requests of one logical provider invocation (one generate() or search()). A repair is a separate logical call.';
COMMENT ON COLUMN dailydigest.provider_calls.retry_number IS
    '0 for the first request of the logical call, then 1, 2, ... one per actual request.';
COMMENT ON COLUMN dailydigest.provider_calls.invocation_id IS
    'One command execution. Tells apart two executions that claim the same (run_id, attempt_number), for example after a persistence failure left the attempt number unconsumed.';
COMMENT ON COLUMN dailydigest.provider_calls.attempt_number IS
    'The attempt the command was making. It may never become a durable run_attempts row.';
COMMENT ON COLUMN dailydigest.provider_calls.stage IS
    'The pipeline stage that made the call (collection, candidate_extraction, duplicate_adjudication, verification_evidence, verification, daily_writer, weekly_writer, ...). An identifier shape, not an enum.';
COMMENT ON COLUMN dailydigest.provider_calls.model IS
    'The model the request asked for (the configured id). NULL for a search provider.';
COMMENT ON COLUMN dailydigest.provider_calls.served_model IS
    'The model the response says served it, when it says.';
COMMENT ON COLUMN dailydigest.provider_calls.success IS
    'The provider answered with a completed response. Not a judgement on whether the content was usable.';
COMMENT ON COLUMN dailydigest.provider_calls.input_tokens IS
    'All input tokens, including cached_input_tokens and cache_write_tokens. NULL = not reported or unknown, never 0 by default.';
COMMENT ON COLUMN dailydigest.provider_calls.cached_input_tokens IS
    'Input tokens read from the provider cache. Part of input_tokens.';
COMMENT ON COLUMN dailydigest.provider_calls.cache_write_tokens IS
    'Input tokens written to the provider cache, where reported. Part of input_tokens.';
COMMENT ON COLUMN dailydigest.provider_calls.output_tokens IS
    'All output tokens, including reasoning_tokens.';
COMMENT ON COLUMN dailydigest.provider_calls.reasoning_tokens IS
    'Output tokens spent on reasoning. Part of output_tokens: never charged again on top of it.';
COMMENT ON COLUMN dailydigest.provider_calls.request_units IS
    'Billable request quantity for a request-priced provider (Brave Search). 1 for a billable request, 0 for a response known not to be billed, NULL when billing cannot be established (for example a timeout). NULL for a token-priced provider.';
COMMENT ON COLUMN dailydigest.provider_calls.raw_usage IS
    'The provider''s own usage object, verbatim, where it returned one. Never a response body or a prompt.';
COMMENT ON COLUMN dailydigest.provider_calls.estimated_cost_usd IS
    'ESTIMATED cost at the configured published list prices (config/pricing.yaml) when the call was recorded. Not billed, invoiced or actual cost: credits, discounts and later adjustments are not applied. NULL = unpriced, never 0.';
COMMENT ON COLUMN dailydigest.provider_calls.pricing_version IS
    'Stable pricing-entry identifier in the form provider/product/tier/band@effective_from#<price-entry-hash>.';
COMMENT ON COLUMN dailydigest.provider_calls.pricing_basis IS
    'An immutable snapshot of the rates, billable quantities and assumptions used to estimate this row. Later changes to config/pricing.yaml never change it.';

-- Append-only for the runtime role: no UPDATE, no DELETE, no TRUNCATE. Retention is a
-- later maintenance task for the owner role.
GRANT SELECT, INSERT ON dailydigest.provider_calls TO dailydigest_app;
