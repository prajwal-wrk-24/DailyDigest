-- 0001: the V2 runtime schema (ADR-0031, docs/DATABASE_RUNTIME_ARCHITECTURE_V2.md section 11).
--
-- Applied by the migration role, which owns every object created here. The runtime
-- role (dailydigest_app) gets only the explicit grants at the end of this file.
-- The runner has already created the schema and dailydigest.schema_migrations.
--
-- dailydigest_app is the cluster-wide PRIVILEGE role that holds the runtime grants. It
-- is named literally here because a migration is immutable text. A deployment logs in
-- as an environment-specific LOGIN role that is a member of it, with CONNECT granted
-- only on the matching database (docs/operations/database.md, "Roles").
--
-- Conventions:
--   * Every object is schema-qualified, so a wrong search_path can never put one in
--     another schema.
--   * Identifiers are text with CHECK patterns, so the ids the application mints
--     (evt_..., mst_..., cnd_...) and the shadow run ids are stored verbatim.
--   * Timestamps are timestamptz, dates are date. An occurrence date may be NULL
--     (ADR-0012): it is never defaulted.
--   * Each table lists its authority: what a future run may decide from it. Nothing a
--     run needs for control, state, idempotency, Story, provenance, or a Daily or
--     Weekly input lives only in a file (ADR-0031, decisions 6 and 7).
--   * Foreign keys form a tree from runs: there is no cycle, and in particular no
--     runs -> digests key (digests.run_id is the one run/digest relationship).

-- ---------------------------------------------------------------------------
-- Run control
-- ---------------------------------------------------------------------------

-- One row per logical Daily or Weekly window. A BLOCKED or FAILED run is retried
-- on the same row, so it is upserted; nothing deletes it.
CREATE TABLE dailydigest.runs (
    run_id                text PRIMARY KEY CHECK (run_id <> ''),
    kind                  text NOT NULL CHECK (kind IN ('daily', 'weekly')),
    mode                  text NOT NULL CHECK (mode IN ('shadow', 'production')),
    timezone              text NOT NULL CHECK (timezone <> ''),
    run_date              date NOT NULL,
    window_start          timestamptz NOT NULL,
    window_end            timestamptz NOT NULL,
    status                text NOT NULL
                          CHECK (status IN ('COMPLETED', 'BLOCKED', 'FAILED', 'ABANDONED')),
    code_version          text,
    config_fingerprint    text NOT NULL CHECK (config_fingerprint <> ''),
    ledger_version_before bigint CHECK (ledger_version_before >= 0),
    ledger_version_after  bigint CHECK (ledger_version_after >= 0),
    summary               jsonb NOT NULL DEFAULT '{}'::jsonb
                          CHECK (jsonb_typeof(summary) = 'object'),
    resolution            text CHECK (resolution <> ''),
    resolved_at           timestamptz,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    -- A window is whole local calendar days in the run's own timezone (shadow.records
    -- daily_window and weekly_window): both ends are local day boundaries, and a Daily
    -- covers exactly 1 local calendar date, a Weekly exactly 7. So its elapsed length may
    -- be 23, 24 or 25 hours (a Daily) around a clock change, and a noon-to-noon or
    -- shifted window is refused; the date difference alone would accept those.
    -- A boundary is local 00:00, or, where a clock change skips local midnight
    -- (America/Santiago, Asia/Beirut), the instant that midnight resolves to. An ambiguous
    -- midnight (America/Havana) reads 00:00 either way.
    -- Known limitation: PostgreSQL reads the legacy names CET, EET, MET and WET as fixed
    -- offsets where Python applies daylight saving, so a window in one of them cannot
    -- always agree. Configure a region name such as Europe/Paris, never CET.
    CONSTRAINT runs_window_length CHECK (
        (
            (window_start AT TIME ZONE timezone)::time = '00:00'
            OR window_start = (
                (window_start AT TIME ZONE timezone)::date::timestamp AT TIME ZONE timezone
            )
        )
        AND (
            (window_end AT TIME ZONE timezone)::time = '00:00'
            OR window_end = (
                (window_end AT TIME ZONE timezone)::date::timestamp AT TIME ZONE timezone
            )
        )
        AND (
            (window_end AT TIME ZONE timezone)::date
            - (window_start AT TIME ZONE timezone)::date
        ) = CASE kind
            WHEN 'daily' THEN 1
            WHEN 'weekly' THEN 7
        END
    ),
    CONSTRAINT runs_abandoned_iff_resolved CHECK ((status = 'ABANDONED') = (resolution IS NOT NULL)),
    CONSTRAINT runs_resolution_has_time CHECK ((resolution IS NULL) = (resolved_at IS NULL)),
    CONSTRAINT runs_window_key UNIQUE (kind, mode, window_start, window_end)
);
CREATE INDEX runs_kind_status_date_idx ON dailydigest.runs (kind, status, run_date);

COMMENT ON TABLE dailydigest.runs IS
    'One logical Daily or Weekly window and its durable status. Authority for: is this window settled, blocked, or waiting; days run in order; a weekly needs seven settled days.';
COMMENT ON COLUMN dailydigest.runs.ledger_version_before IS
    'runtime_state.ledger_version the run started from. NULL for a run imported from the Git shadow state, whose ledger version was a checksum (kept in imports.checksums).';
COMMENT ON COLUMN dailydigest.runs.ledger_version_after IS
    'runtime_state.ledger_version once the run committed: equal to ledger_version_before when the run changed no story (a weekly never does).';
COMMENT ON COLUMN dailydigest.runs.summary IS
    'Telemetry and review metrics. Control data is not read from here: collision pairs are domain_runs.collisions.';

-- Every attempt that did pipeline work for a run, kept for the audit trail.
CREATE TABLE dailydigest.run_attempts (
    run_id               text NOT NULL REFERENCES dailydigest.runs (run_id),
    number               integer NOT NULL CHECK (number >= 1),
    started_at           timestamptz NOT NULL,
    finished_at          timestamptz NOT NULL,
    -- Exactly the outcomes shadow/records.py STATUS_OF persists: an invocation that
    -- did pipeline work. No-ops, refusals, waits and configuration or persistence
    -- failures record no attempt.
    outcome              text NOT NULL CHECK (outcome IN (
                             'COMPLETED', 'BLOCKED_COLLISION',
                             'FAILED_PROVIDER', 'FAILED_VALIDATION', 'FAILED_PIPELINE')),
    error                text,
    error_classification text,
    base_version         bigint CHECK (base_version >= 0),
    waivers_used         text[] NOT NULL DEFAULT '{}',
    host                 text,
    pid                  integer,
    PRIMARY KEY (run_id, number)
);

COMMENT ON COLUMN dailydigest.run_attempts.base_version IS
    'runtime_state.version the attempt started from. NULL for an attempt imported from the Git shadow state, whose base was a commit.';

-- The optimistic version every commit compares and bumps. Exactly one row.
CREATE TABLE dailydigest.runtime_state (
    id             smallint PRIMARY KEY CHECK (id = 1),
    version        bigint NOT NULL CHECK (version >= 0),
    ledger_version bigint NOT NULL CHECK (ledger_version >= 0),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    last_run_id    text REFERENCES dailydigest.runs (run_id),
    CONSTRAINT runtime_state_ledger_within_version CHECK (ledger_version <= version)
);

COMMENT ON TABLE dailydigest.runtime_state IS
    'Compare-and-swap target: a commit does UPDATE ... WHERE version = <base>, and zero rows updated means another commit won.';
COMMENT ON COLUMN dailydigest.runtime_state.version IS
    'The monotonically increasing version of committed runtime state. Every committed outcome (completed, blocked, failed, abandon, allow-distinct) moves it forward by one.';
COMMENT ON COLUMN dailydigest.runtime_state.ledger_version IS
    'The value of version at the most recent committed transaction that changed Story state. A commit that changes stories sets it to the version that commit writes; any other commit leaves it. So it never exceeds version, and an unchanged ledger is an unchanged ledger_version.';

INSERT INTO dailydigest.runtime_state (id, version, ledger_version) VALUES (1, 0, 0);

-- ---------------------------------------------------------------------------
-- The Story Ledger
-- ---------------------------------------------------------------------------

-- A tracked development. Mutable current state; its history is the two tables below.
CREATE TABLE dailydigest.stories (
    event_id             text PRIMARY KEY
                         CHECK (event_id ~ '^evt_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
    canonical_title      text NOT NULL CHECK (canonical_title <> ''),
    event_date           date,
    first_seen           timestamptz NOT NULL,
    last_material_update timestamptz NOT NULL,
    current_status       text NOT NULL CHECK (current_status IN ('ACTIVE', 'MONITORING', 'CLOSED')),
    event_type           text NOT NULL CHECK (event_type ~ '^[A-Z][A-Z0-9_]*$'),
    current_summary      text NOT NULL CHECK (current_summary <> ''),
    entities             text[] NOT NULL DEFAULT '{}',
    geographies          text[] NOT NULL DEFAULT '{}',
    business_lines       text[] NOT NULL DEFAULT '{}',
    intelligence_domains text[] NOT NULL CHECK (cardinality(intelligence_domains) >= 1),
    corridors            text[] NOT NULL DEFAULT '{}',
    dpworld_relevance    jsonb CHECK (jsonb_typeof(dpworld_relevance) = 'object'),
    release_indicator_id text,
    release_reference_period text,
    digest_appearances   jsonb NOT NULL DEFAULT '[]'::jsonb
                         CHECK (jsonb_typeof(digest_appearances) = 'array'),
    created_run_id       text REFERENCES dailydigest.runs (run_id),
    last_run_id          text REFERENCES dailydigest.runs (run_id),
    CONSTRAINT stories_update_not_before_first_seen CHECK (last_material_update >= first_seen),
    CONSTRAINT stories_release_identity_complete CHECK (
        (release_indicator_id IS NULL) = (release_reference_period IS NULL)
    )
);
CREATE UNIQUE INDEX stories_release_identity_key
    ON dailydigest.stories (release_indicator_id, release_reference_period)
    WHERE release_indicator_id IS NOT NULL;
CREATE INDEX stories_first_seen_idx ON dailydigest.stories (first_seen);
CREATE INDEX stories_last_material_update_idx ON dailydigest.stories (last_material_update);

COMMENT ON TABLE dailydigest.stories IS
    'The Story Ledger: the persistent intelligence unit. Authority for Story matching and every Story-based decision.';
COMMENT ON COLUMN dailydigest.stories.current_status IS
    'Not the authoritative lifecycle: that comes from the latest milestone decision (ADR-0026, ADR-0027). It starts as the label verification gives a created story (ACTIVE for NEW, MONITORING for MONITOR). StoryLedger.update_state(status=) can technically change it, but no production code calls it with a status, so verification never moves it. It is shown as context (the verifier''s story summary, the Daily StoryContext) but no logic derives the lifecycle from it. Kept for round-trip fidelity.';
COMMENT ON COLUMN dailydigest.stories.event_date IS
    'When the event happened, or NULL when unknown. Fill-only: never defaulted, never overwritten once known (ADR-0012).';
COMMENT ON INDEX dailydigest.stories_release_identity_key IS
    'Backstop for ADR-0024: one story per indicator and reference period. Application logic must prevent it ever firing.';

-- A story's history. Append-only: the application role cannot update or delete.
CREATE TABLE dailydigest.story_milestones (
    milestone_id text PRIMARY KEY
                 CHECK (milestone_id ~ '^mst_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
    event_id     text NOT NULL REFERENCES dailydigest.stories (event_id),
    seq          integer NOT NULL CHECK (seq >= 0),
    occurred_on  date,
    recorded_at  timestamptz NOT NULL,
    description  text NOT NULL CHECK (description <> ''),
    decision     text NOT NULL
                 CHECK (decision IN ('NEW', 'UPDATE', 'DUPLICATE', 'STALE', 'MONITOR', 'REJECT')),
    source_urls  text[] NOT NULL DEFAULT '{}',
    release      jsonb CHECK (jsonb_typeof(release) = 'object'),
    CONSTRAINT story_milestones_order_key UNIQUE (event_id, seq),
    -- The target of verified_developments' applied-provenance key: a milestone is
    -- named together with the story it belongs to.
    CONSTRAINT story_milestones_event_milestone_key UNIQUE (event_id, milestone_id)
);
CREATE INDEX story_milestones_event_recorded_idx ON dailydigest.story_milestones (event_id, recorded_at);
CREATE INDEX story_milestones_recorded_idx ON dailydigest.story_milestones (recorded_at);

COMMENT ON TABLE dailydigest.story_milestones IS
    'Append-only story history in tuple order (seq). The latest milestone decision is the story lifecycle. It does not name the verdict that produced it: that link is verified_developments.applied_milestone_id, the one provenance authority.';

-- The pages that evidence a story. Append-only; a source already on record is kept.
CREATE TABLE dailydigest.story_sources (
    event_id         text NOT NULL REFERENCES dailydigest.stories (event_id),
    seq              integer NOT NULL CHECK (seq >= 0),
    url              text NOT NULL CHECK (url <> ''),
    dedupe_key       text NOT NULL CHECK (dedupe_key <> ''),
    title            text NOT NULL CHECK (title <> ''),
    publisher        text NOT NULL CHECK (publisher <> ''),
    publication_date date,
    tier             text NOT NULL CHECK (tier IN ('TIER_1', 'TIER_2', 'TIER_3')),
    source_type      text NOT NULL CHECK (source_type <> ''),
    retrieved_at     timestamptz NOT NULL,
    PRIMARY KEY (event_id, seq),
    CONSTRAINT story_sources_dedupe_key UNIQUE (event_id, dedupe_key)
);
CREATE INDEX story_sources_dedupe_idx ON dailydigest.story_sources (dedupe_key);

-- ---------------------------------------------------------------------------
-- What each domain run produced
-- ---------------------------------------------------------------------------

-- One monitoring domain's run inside an attempt. Also written for BLOCKED and FAILED
-- attempts, where it carries the diagnostics and the collision pairs a person decides on.
CREATE TABLE dailydigest.domain_runs (
    research_run_id text PRIMARY KEY
                    CHECK (research_run_id ~ '^run_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
    run_id          text NOT NULL,
    attempt_number  integer NOT NULL,
    domain          text NOT NULL CHECK (domain <> ''),
    position        smallint NOT NULL CHECK (position >= 0),
    preflight       text NOT NULL CHECK (preflight IN ('clear', 'flagged', 'blocked')),
    started_at      timestamptz NOT NULL,
    finished_at     timestamptz NOT NULL,
    queries         integer NOT NULL DEFAULT 0 CHECK (queries >= 0),
    search_results  integer NOT NULL DEFAULT 0 CHECK (search_results >= 0),
    unique_pages    integer NOT NULL DEFAULT 0 CHECK (unique_pages >= 0),
    candidates      integer NOT NULL DEFAULT 0 CHECK (candidates >= 0),
    groups          integer NOT NULL DEFAULT 0 CHECK (groups >= 0),
    created         integer NOT NULL DEFAULT 0 CHECK (created >= 0),
    updated         integer NOT NULL DEFAULT 0 CHECK (updated >= 0),
    errors          jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(errors) = 'object'),
    usage           jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(usage) = 'object'),
    collisions      jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(collisions) = 'array'),
    artifact_dir    text,
    FOREIGN KEY (run_id, attempt_number) REFERENCES dailydigest.run_attempts (run_id, number),
    CONSTRAINT domain_runs_domain_key UNIQUE (run_id, attempt_number, domain),
    CONSTRAINT domain_runs_position_key UNIQUE (run_id, attempt_number, position),
    CONSTRAINT domain_runs_run_key UNIQUE (research_run_id, run_id)
);

COMMENT ON TABLE dailydigest.domain_runs IS
    'Authority for: was this domain''s batch refused (preflight), and which pairs may ALLOW_DISTINCT decide (collisions). The mutation_preflight.json file is a diagnostic copy, never read back.';
COMMENT ON COLUMN dailydigest.domain_runs.position IS
    'The domain''s place in the attempt''s domain order (shadow.orchestrator.DOMAIN_ORDER), from 0. Stored, so the order is never recovered from the domain name, a timestamp or an enum. Verdicts are read in (run order, position, verified_developments.ordinal).';
COMMENT ON COLUMN dailydigest.domain_runs.collisions IS
    'The pairs the preflight refused or flagged: fingerprint, headlines, reasons and both sides'' source URLs (shadow.records.CollisionPair).';

-- Every verdict of a COMPLETED run, with the plan derived from it and what applying
-- it did. The Weekly Digest reads these for every completed daily; they are also the
-- only record of a report-eligible development that was not tracked. Append-only.
CREATE TABLE dailydigest.verified_developments (
    candidate_id             text PRIMARY KEY
                             CHECK (candidate_id ~ '^cnd_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
    research_run_id          text NOT NULL,
    run_id                   text NOT NULL,
    ordinal                  integer NOT NULL CHECK (ordinal >= 0),
    verified_at              timestamptz NOT NULL,
    decision                 text NOT NULL
                             CHECK (decision IN ('NEW', 'UPDATE', 'DUPLICATE', 'STALE', 'MONITOR', 'REJECT')),
    report_eligible          boolean NOT NULL,
    should_track             boolean NOT NULL,
    confirmed_event_date     date,
    confidence               double precision NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    material_change          boolean NOT NULL,
    intelligence_domain      text NOT NULL CHECK (intelligence_domain <> ''),
    event_type               text NOT NULL CHECK (event_type ~ '^[A-Z][A-Z0-9_]*$'),
    headline                 text NOT NULL CHECK (headline <> ''),
    release_indicator_id     text,
    release_reference_period text,
    canonical_event_id       text REFERENCES dailydigest.stories (event_id),
    plan_action              text NOT NULL CHECK (plan_action IN ('NONE', 'CREATE', 'UPDATE')),
    plan_target_event_id     text,
    plan_new_status          text CHECK (plan_new_status IN ('ACTIVE', 'MONITORING', 'CLOSED')),
    plan_reason              text NOT NULL CHECK (plan_reason <> ''),
    applied_event_id         text,
    applied_milestone_id     text,
    event_date_filled        date,
    payload                  jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    -- A verdict belongs to one domain run, and so to that domain run's run.
    -- The domain is domain_runs.domain: a verdict has no domain of its own.
    FOREIGN KEY (research_run_id, run_id)
        REFERENCES dailydigest.domain_runs (research_run_id, run_id),
    -- Explicit provenance: the story and the milestone this verdict applied, and the
    -- milestone must belong to that story. Both are NULL when nothing was applied
    -- (verified_plan_applied), so the key is then not checked.
    CONSTRAINT verified_applied_milestone_fk FOREIGN KEY (applied_event_id, applied_milestone_id)
        REFERENCES dailydigest.story_milestones (event_id, milestone_id),
    CONSTRAINT verified_ordinal_key UNIQUE (research_run_id, ordinal),
    CONSTRAINT verified_release_identity_complete CHECK (
        (release_indicator_id IS NULL) = (release_reference_period IS NULL)
    ),
    -- verification/validation.py and models/events.py: a matched story is required to
    -- UPDATE or DUPLICATE, and a NEW development has none.
    CONSTRAINT verified_story_match CHECK (
        (decision NOT IN ('UPDATE', 'DUPLICATE') OR canonical_event_id IS NOT NULL)
        AND (decision <> 'NEW' OR canonical_event_id IS NULL)
    ),
    -- DUPLICATE, STALE and REJECT are never report-eligible (ADR-0025, ADR-0026).
    CONSTRAINT verified_not_reportable CHECK (
        decision NOT IN ('REJECT', 'STALE', 'DUPLICATE') OR NOT report_eligible
    ),
    -- verification/mutations.py: what each plan does, and so what a COMPLETED run
    -- recorded. CREATE and UPDATE each add a milestone to the story they name; an
    -- UPDATE targets the story its verdict matched; NONE touches nothing.
    CONSTRAINT verified_plan_applied CHECK (
        (plan_action = 'NONE'
            AND plan_target_event_id IS NULL AND plan_new_status IS NULL
            AND applied_event_id IS NULL AND applied_milestone_id IS NULL
            AND event_date_filled IS NULL)
        OR (plan_action = 'CREATE'
            AND canonical_event_id IS NULL
            AND plan_target_event_id IS NULL AND plan_new_status IS NOT NULL
            AND applied_event_id IS NOT NULL AND applied_milestone_id IS NOT NULL
            AND event_date_filled IS NULL)
        OR (plan_action = 'UPDATE'
            AND canonical_event_id IS NOT NULL
            AND plan_target_event_id = canonical_event_id AND plan_new_status IS NULL
            AND applied_event_id = plan_target_event_id
            AND applied_milestone_id IS NOT NULL)
    )
);
CREATE INDEX verified_developments_verified_at_idx ON dailydigest.verified_developments (verified_at);
CREATE INDEX verified_developments_run_idx ON dailydigest.verified_developments (run_id);
CREATE INDEX verified_developments_canonical_idx ON dailydigest.verified_developments (canonical_event_id);
CREATE INDEX verified_developments_applied_idx ON dailydigest.verified_developments (applied_event_id);
CREATE UNIQUE INDEX verified_developments_milestone_key
    ON dailydigest.verified_developments (applied_milestone_id)
    WHERE applied_milestone_id IS NOT NULL;

COMMENT ON TABLE dailydigest.verified_developments IS
    'Authority for: Weekly input and carry-forward, the Daily input of a run, and verdict-to-story provenance. payload is the validated VerifiedEvent; the columns exist for constraints, joins and window queries. Rows exist only for COMPLETED runs: failed and blocked attempts'' verdict files are diagnostics.';
COMMENT ON COLUMN dailydigest.verified_developments.ordinal IS
    'Position within its domain run''s verification order. With domain_runs.position it reproduces the original read order exactly: run order, then domain position, then ordinal.';
COMMENT ON COLUMN dailydigest.verified_developments.applied_milestone_id IS
    'Explicit provenance: the milestone this verdict added, which belongs to applied_event_id (verified_applied_milestone_fk). The one verdict-to-milestone link: story_milestones carries no pointer back. Replaces matching recorded_at with verified_at by timestamp equality.';

-- ---------------------------------------------------------------------------
-- Human decisions and the duplicate cache
-- ---------------------------------------------------------------------------

-- A person's reviewed decision that one collision pair is two developments
-- (ADR-0029, 6a). Insert-only, and only a person creates one.
CREATE TABLE dailydigest.collision_decisions (
    fingerprint      text PRIMARY KEY CHECK (fingerprint ~ '^cfp_[0-9a-f]{32}$'),
    run_id           text NOT NULL REFERENCES dailydigest.runs (run_id),
    decision         text NOT NULL CHECK (decision = 'ALLOW_DISTINCT'),
    reviewer         text NOT NULL CHECK (reviewer <> ''),
    reason           text NOT NULL CHECK (reason <> ''),
    decided_at       timestamptz NOT NULL,
    headlines        jsonb NOT NULL
                     CHECK (jsonb_typeof(headlines) = 'array' AND jsonb_array_length(headlines) = 2),
    sources          jsonb NOT NULL
                     CHECK (jsonb_typeof(sources) = 'array' AND jsonb_array_length(sources) = 2),
    collision_reasons text[] NOT NULL DEFAULT '{}'
);

-- The cheap-model duplicate decisions (ADR-0030). One row per pair of pages, model and
-- prompt: a decision is reused only for the same model and prompt, and asking under
-- another adds a row instead of replacing one. Insert-only: nothing is ever updated.
-- Written as soon as a decision is made, before the run that asked has a row, so there
-- is no foreign key to runs. Errors are never cached.
CREATE TABLE dailydigest.duplicate_adjudications (
    fingerprint   text NOT NULL CHECK (fingerprint ~ '^dfp_[0-9a-f]{32}$'),
    verdict       text NOT NULL
                  CHECK (verdict IN ('SAME_DEVELOPMENT', 'DIFFERENT_DEVELOPMENT', 'UNCERTAIN')),
    reason        text NOT NULL CHECK (reason <> ''),
    model         text NOT NULL CHECK (model <> ''),
    prompt_sha256 text NOT NULL CHECK (prompt_sha256 <> ''),
    group_ids     text[] NOT NULL DEFAULT '{}',
    headlines     jsonb NOT NULL CHECK (jsonb_typeof(headlines) = 'array'),
    urls          jsonb NOT NULL CHECK (jsonb_typeof(urls) = 'array'),
    signals       text[] NOT NULL DEFAULT '{}',
    input_tokens  integer NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens integer NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    first_run_id  text,
    decided_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (fingerprint, model, prompt_sha256)
);

COMMENT ON TABLE dailydigest.duplicate_adjudications IS
    'A cache that is also an input: a hit (same fingerprint, model and prompt) decides whether two groups merge, and so how many model calls a run makes. Insert-only (INSERT ... ON CONFLICT DO NOTHING).';

-- ---------------------------------------------------------------------------
-- Reports, artefacts and imports
-- ---------------------------------------------------------------------------

-- The validated Daily or Weekly Digest. Model-written, so not reproducible: this is
-- the canonical copy. The rendered Markdown is a file, referenced by checksum.
CREATE TABLE dailydigest.digests (
    digest_id       text PRIMARY KEY
                    CHECK (digest_id ~ '^dig_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
    run_id          text NOT NULL REFERENCES dailydigest.runs (run_id),
    digest_type     text NOT NULL CHECK (digest_type IN ('DAILY', 'WEEKLY')),
    digest_date     date NOT NULL,
    window_start    timestamptz NOT NULL,
    window_end      timestamptz NOT NULL,
    status          text NOT NULL CHECK (status IN ('PUBLISHED', 'LOW_NEWS')),
    generated_at    timestamptz NOT NULL,
    writer_model    text,
    writer_usage    jsonb CHECK (jsonb_typeof(writer_usage) = 'object'),
    story_ids       text[] NOT NULL DEFAULT '{}',
    item_count      integer NOT NULL CHECK (item_count >= 0),
    digest          jsonb NOT NULL CHECK (jsonb_typeof(digest) = 'object'),
    markdown_sha256 text NOT NULL CHECK (markdown_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT digests_window_order CHECK (window_end > window_start),
    CONSTRAINT digests_run_id_key UNIQUE (run_id)
);

COMMENT ON TABLE dailydigest.digests IS
    'The sole run/digest relationship is digests.run_id (unique, not null): a COMPLETED run has exactly one digest and any other run has none. runs carries no digest key.';

-- An index of files on disk. The files are non-authoritative: this records where
-- they are and what they held, so loss or corruption can be noticed.
CREATE TABLE dailydigest.artifacts (
    artifact_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id          text NOT NULL,
    attempt_number  integer NOT NULL CHECK (attempt_number >= 1),
    research_run_id text REFERENCES dailydigest.domain_runs (research_run_id),
    digest_id       text REFERENCES dailydigest.digests (digest_id),
    kind            text NOT NULL CHECK (kind <> ''),
    relative_path   text NOT NULL CHECK (relative_path <> ''),
    sha256          text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    bytes           bigint NOT NULL CHECK (bytes >= 0),
    created_at      timestamptz NOT NULL DEFAULT now(),
    retention_class text NOT NULL
                    CHECK (retention_class IN ('permanent', 'standard', 'diagnostic', 'debug')),
    expires_at      timestamptz,
    deleted_at      timestamptz,
    CONSTRAINT artifacts_path_key UNIQUE (relative_path),
    -- Every file belongs to an attempt, and so (through it) to a run.
    CONSTRAINT artifacts_attempt_fk FOREIGN KEY (run_id, attempt_number)
        REFERENCES dailydigest.run_attempts (run_id, number)
);
CREATE INDEX artifacts_run_idx ON dailydigest.artifacts (run_id);
CREATE INDEX artifacts_retention_idx ON dailydigest.artifacts (retention_class, expires_at);

-- One row per completed import of the Git/JSONL state, written in the import's own
-- transaction (so a failed import leaves no row).
CREATE TABLE dailydigest.imports (
    import_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source      text NOT NULL CHECK (source <> ''),
    source_kind text NOT NULL CHECK (source_kind <> ''),
    started_at  timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    counts      jsonb NOT NULL CHECK (jsonb_typeof(counts) = 'object'),
    checksums   jsonb NOT NULL CHECK (jsonb_typeof(checksums) = 'object'),
    status      text NOT NULL CHECK (status <> '')
);

-- ---------------------------------------------------------------------------
-- Privileges
-- ---------------------------------------------------------------------------
-- The migration role owns everything above. The runtime role gets the minimum its
-- work needs, table by table; there is no ALL PRIVILEGES, no default privilege, and
-- nothing for PUBLIC. It owns nothing, so it cannot ALTER, DROP or TRUNCATE.
--
--   history is append-only:   SELECT, INSERT   (and the duplicate cache: insert-only)
--   mutable current state:    SELECT, INSERT, UPDATE   (stories, runs)
--   the version row:          SELECT, UPDATE           (inserted once, above)
--   migration bookkeeping:    SELECT                   (to refuse a database that is behind)
--
-- The role must exist before this migration runs; it is created by the operator.

GRANT USAGE ON SCHEMA dailydigest TO dailydigest_app;

GRANT SELECT, UPDATE ON dailydigest.runtime_state TO dailydigest_app;

GRANT SELECT, INSERT, UPDATE ON
    dailydigest.runs,
    dailydigest.stories
TO dailydigest_app;

GRANT SELECT, INSERT ON
    dailydigest.run_attempts,
    dailydigest.domain_runs,
    dailydigest.story_milestones,
    dailydigest.story_sources,
    dailydigest.verified_developments,
    dailydigest.collision_decisions,
    dailydigest.duplicate_adjudications,
    dailydigest.digests,
    dailydigest.artifacts,
    dailydigest.imports
TO dailydigest_app;

GRANT SELECT ON dailydigest.schema_migrations TO dailydigest_app;
