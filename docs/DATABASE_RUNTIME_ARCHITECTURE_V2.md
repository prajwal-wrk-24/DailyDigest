# V2 Database and Runtime Architecture (analysis)

- **Status:** The architecture direction is accepted. Nothing here is implemented. The
  binding decisions are recorded in ADR-0031; this document is the supporting analysis.
- **Date:** 2026-10-01 (revised 2026-10-01 after review)
- **Branch:** `infra/v2-postgres-runtime` (based on `9fd6128`, M9B scheduling merged)
- **Scope:** Phase 1 is a read-only inventory of current persistent state, then a proposed
  PostgreSQL + VPS runtime that preserves V1 behaviour.
- **Authority:** PostgreSQL is a V2 / Later Backlog item (`docs/BUILD_BRIEF.md` section
  18; ADR-0005 "Alternatives"). ADR-0031 (`docs/decisions/0031-v2-postgresql-vps-runtime-persistence.md`)
  authorises it for the V2 runtime. ADR-0032
  (`docs/decisions/0032-provider-call-telemetry-and-cost-accounting.md`) brings provider-call
  usage and cost telemetry forward and supersedes this document's earlier deferral of it
  to M10. Where this document and an ADR differ, the ADR wins.

---

## 1. Executive summary

DailyDigest has two kinds of state that matter, and V1 writes both as files that a Git
commit makes durable.

1. **The Story Ledger** is a JSONL snapshot of `StoryEvent` records with embedded
   milestone and source history (`ledger/store.py`). Two copies exist:
   - the canonical `state/story_ledger.jsonl` on `main`, which is empty (0 bytes);
   - the shadow ledger, `state/story_ledger.jsonl` on the orphan `shadow-state` branch.
     This is the only populated ledger: 36 stories after the first two M9B days, in the
     local copy of `origin/shadow-state` at `198a0dc`.
2. **Run-control state** consists of:
   - `shadow_runs/<run_id>/record.json`, which records COMPLETED / BLOCKED / FAILED /
     ABANDONED, attempts and the window;
   - `collision_decisions/cfp_*.json`, the human ALLOW_DISTINCT decisions;
   - `duplicate_adjudications/dfp_*.json`, the Luna decision cache.

A third category is easy to miss: **the verified developments
(`runs/<run>/verification_results.jsonl`) are reporting inputs, not just diagnostics.**
- **Daily.** The Daily Digest reads them for its own run.
- **Weekly.** The Weekly Digest reads them for *every* completed daily run up to the
  week's end (`shadow/orchestrator.py:581`).
- **Provenance.** Reporting links a verdict to its story and milestone only by exact
  equality of `verified_at` with `recorded_at` / `first_seen` (plus headline)
  (`reporting/assembler.py:138-176`). No table or file records "candidate X created story
  Y".

**Current durability point.** All of this becomes durable together in **one Git commit,
pushed without force, with a compare-and-swap on the branch head**
(`shadow/gitstate.py`). That commit is the transaction boundary. A COMPLETED daily
promotes its staged ledger (`os.replace`), writes the record last, and then commits; a
BLOCKED or FAILED daily commits only its record and diagnostics.

**Recommendation.**
- **Keep the in-memory working model.** The intelligence code already works on
  in-memory snapshots: `list_stories()`, pure shortlist, consolidation, preflight and
  assemblers, with `StoryLedger.atomic()` for each batch. Keep that model unchanged.
- **Replace two seams:**
  - **(a)** the Story Ledger's private file I/O (`_read` / `_write`);
  - **(b)** the shadow state store (`StateStore.verify` / `persist`, plus the
    record/decision file helpers and `read_verified`).
- **PostgreSQL becomes the durable home** of stories, milestones, sources, run records,
  attempts, verified developments, collision decisions, the adjudication cache, digest
  metadata and an artefact index.
- **The filesystem keeps write-once artefacts:** search results, evidence packets,
  candidates, rendered Markdown, review packets and input packets.
- **Authority boundary.** Anything a future run needs to make a decision lives in
  PostgreSQL. Filesystem artefacts are never authoritative inputs (section 10.5).
- **The completion transaction.**
  - No durable Story/run transaction is held open across provider or model calls.
  - Canonical Story and run changes are committed only in the final, short completion
    transaction, with an optimistic version check that replaces the Git CAS.
  - During the run the process may still:
    - hold a dedicated PostgreSQL session for the advisory lock. This session holds no
      transaction;
    - read and write the duplicate-adjudication cache;
    - make short read-only queries.
- **The lock.** A PostgreSQL session advisory lock replaces the GitHub Actions
  concurrency group.

**Store interfaces.** No StoryStore / RunStore / DigestStore / EvidenceStore quartet is
needed. The invariant that matters crosses objects: ledger, verdicts, digest and run
status commit together. That calls for **one ledger backend seam and one runtime state
store with a single commit**, not four repositories.

**Largest migration risk.** The single Git commit currently makes the ledger, record,
verdicts, digest and cache durable *together*. V2 splits that between PostgreSQL and
files. If anything a later run *reads* stays in files, or a file is treated as
authoritative, Weekly inputs, verdict provenance and same-window idempotency can break.
The authority rule in section 10.5 is the guard against this.

---

## 2. Scope and non-goals

**In scope:**
- an inventory of current persistent state from code and tests;
- a proposed persistence boundary, logical schema, transactions, locking, file layout,
  import, equivalence tests, VPS layout and backups;
- the decisions that need the user, and the ones that should wait for M9B.

**Not in scope.** This task does not:
- change any code, tests, configuration, workflow, ledger or `shadow-state`;
- install anything or add any dependency;
- create migrations or SQL models;
- touch M9B. The M9B path (`.github/workflows/shadow.yml` on `main` → `shadow-state`)
  must stay byte-for-byte untouched while it runs.

**Out of scope for V2 runtime work** (section 24): intelligence redesign,
orchestration frameworks, containers, queues and new domains.

---

## 3. Current runtime architecture

```text
GitHub Actions (shadow.yml, cron 0 1 * * * daily, 30 3 * * 0 weekly; concurrency group shadow-state)
  ├─ checkout main                         → code + config/ + prompts/
  ├─ checkout shadow-state → ./shadow-state → durable state (orphan branch)
  └─ python -m daily_digest.shadow {daily|weekly|status|init}
        └─ orchestrator.run_daily / run_weekly / abandon / allow_distinct
              ├─ GitStateStore.verify()        clean? on branch? marker? HEAD == remote head?
              ├─ refusal checks                ALREADY_COMPLETED / ABANDONED / BLOCKED / WAITING_* / order
              ├─ stage: copy ledger → .staging/story_ledger.jsonl
              ├─ 7 × pipeline.run_domain       collect → extract → consolidate → adjudicate (Luna, cache)
              │                                 → evidence → verify (Sol) → stamp logical time
              │                                 → write runs/<run>/… → preflight → apply_plans(staged ledger)
              ├─ read_verified(run dirs) → assemble → writer (Sol) → validate → render → digests/…
              ├─ os.replace(staged → state/story_ledger.jsonl)   (COMPLETED only)
              ├─ write review.md, record.json (last)
              └─ GitStateStore.persist()       fetch head == base? → git add --all → commit → push (no force)
```

Other entry points write runtime files too, but none of them is on the scheduled path:
- `collection.poc`, `extraction.smoke` and `verification.smoke` write to the gitignored
  `runs/`. `verification.smoke --apply-to <dir>` refuses the canonical `state/`
  directory.
- `reporting.daily` and `reporting.weekly` read verdict run directories and a ledger
  (default `state/`), and write to `digests/`.
- The `e2e` harness and the evaluation commands write to scratch directories and
  `evals/results/`.

---

## 4. Current persistence inventory

The final column uses these shorthand labels: **PG** is PostgreSQL, **FS** is the
filesystem, **Git** is Git/config, and **Eph** is ephemeral.

### 4.1 Story state (canonical)

| Object | Python type / module | Format & location | Writer | Readers | Lifecycle | Uniqueness | Relationships | Atomicity | Class | V2 | Migration concerns |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Story | `StoryEvent`, `models/story.py` | One JSONL line per story, sorted by `event_id`, in `<state>/story_ledger.jsonl`. Canonical: `state/` on `main` (empty). Shadow: `state/` on `shadow-state`. | Only `StoryLedger` (`create_story`, `_replace`), called only from `verification/mutations.py` (`_create`, `_update`) | `StoryLedger.list_stories/get` → shortlist / evidence (`pipeline.py:344`), `mutations._update`, both assemblers, `e2e` harness | Created by CREATE plan; extended by UPDATE plan; never deleted; status never changed in production (below) | `event_id` (`evt_<uuid7>`), duplicate refused (`DuplicateStoryError`), duplicate on load = `LedgerCorruptionError` | 1→N milestones, 1→N sources, 1→N digest appearances; optional `release_identity` | Whole-file atomic rewrite (temp + fsync + `os.replace`); a batch is one write via `atomic()` | **Canonical** | PG | Preserve ids verbatim, tuple orders, tz-aware UTC timestamps (microseconds), `omit_when_absent` release fields |
| Milestone | `StoryMilestone` | Embedded tuple in story line | `StoryLedger.append_milestone` | Assemblers (`produced_milestone`, story context, release context), weekly lifecycle | Append-only | `milestone_id` (`mst_<uuid7>`); *no* uniqueness enforced across stories | Belongs to one story; `source_urls` reference story sources by URL; `release` facts for release stories | Part of story write | **Canonical** | PG | Order is append order, not always `recorded_at` order; preserve as `seq` |
| Story source | `Source`, `models/events.py` | Embedded tuple | `create_story`, `add_sources` (dedup on `dedupe_key`, keeps stored copy) | Shortlist/evidence, assemblers (`approved_sources`) | Append-only | `(story, dedupe_key)` in code | Story | Part of story write | **Canonical** | PG | Keep raw `url` and derived `dedupe_key` |
| Digest appearance | `DigestAppearance` | Embedded tuple | `record_digest_appearance` - **never called in production** (M6 decision) | none | - | `(story, digest_id)` idempotent | Story ↔ digest | - | Canonical (unused) | PG (JSONB until first use) | Always empty today |
| Release identity / facts | `ReleaseIdentity`, `IndicatorRelease`, `models/release.py` | Fields on story / milestone | `mutations._create/_milestone` | `ledger/releases.py`, assemblers, shortlist, preflight | Identity fixed at creation | One story per `indicator_id|reference_period` (validation + hard collision) | Story | Validated on every write (`_releases_belong_to_this_story`) | **Canonical** | PG (identity as columns, facts JSONB) | 2 release stories in shadow ledger |

**StoryStatus vs latest-milestone state.**
- **Creation.** `current_status` is set once, when a story is created: NEW→ACTIVE,
  MONITOR→MONITORING (`mutations.py:47`).
- **No production transitions.** `update_state(status=...)` is never called in
  production; `_update` deliberately leaves status alone.
- **Unused transition table.** `ALLOWED_STATUS_TRANSITIONS` is exercised only by tests.
- **No consumer reads it.** ADR-0026 and M8 section 10 establish that no reporting
  consumer reads `StoryStatus`. Lifecycle comes from the **latest verified milestone's
  decision** (`StoryLifecycle`: MONITOR = DEVELOPING; NEW/UPDATE = ESTABLISHED).

So `current_status` is a **creation-time label, kept for compatibility**, and the
canonical lifecycle signal is the milestone history. The following fields are also
frozen at creation:
- `entities`;
- `geographies`;
- `business_lines`;
- `intelligence_domains` (always one element);
- `event_type`;
- `corridors`;
- `canonical_title`;
- `dpworld_relevance`.

`_update` does not revise them. Only these fields change:
- `current_summary`;
- `last_material_update`;
- `event_date` (fill-only);
- `milestones`;
- `sources`.

`StoryLedger.search()` exists but no production code calls it; matching is the pure
`shortlist_stories` over `list_stories()`.

### 4.2 Run-control state (shadow)

| Object | Python type / module | Format & location | Writer | Readers | Lifecycle | Uniqueness | Atomicity | Class | V2 | Migration concerns |
|---|---|---|---|---|---|---|---|---|---|---|
| Run record | `RunRecord`, `shadow/records.py` | `shadow_runs/<run_id>/record.json` (pretty, sorted keys) | `write_record` (temp + `os.replace`, no fsync), called last by `run_daily`/`run_weekly`/`abandon` | `_refusal` (ALREADY_COMPLETED/ABANDONED), `blocked_dailies`, `completed_dailies` (order check, weekly inputs), `allow_distinct` (reads `summary.collision.pairs`), `status` CLI | Created on first durable outcome; rewritten per attempt (attempts appended); terminal: COMPLETED, ABANDONED | `run_id` (deterministic, e.g. `shadow-daily-2026-09-30-asia-dubai`); validator ties window to id | Made durable by the Git commit | **Run-control** | PG | `summary` is a free-form dict; part of it is control data |
| Attempt | `Attempt` | Inside record | as above | review, status | Append-only per run | `number` | - | Run-control | PG | `base_commit` becomes a state version |
| Domain run ref | `DomainRunRef` | Inside record (`domain_runs`, and per attempt) | as above | Weekly (`run_dirs` of COMPLETED dailies) | - | `run_dir` = `runs/<research_run_id>` | - | Run-control | PG | Only the **latest attempt** of a COMPLETED run is a reporting input |
| Collision decision | `CollisionDecision` | `collision_decisions/<cfp_…>.json` | `write_decision` (plain write, not atomic) via `allow_distinct` only | `run_daily` → `allowed` set → `apply_plans(allowed_collisions)` | Insert-once, never edited | `fingerprint` (refused if present) | Commit | **Canonical (human decision)** | PG | Never auto-created |
| Adjudication decision cache | `DuplicateAdjudication`, `verification/adjudication.py` | `duplicate_adjudications/<dfp_…>.json`, one file per fingerprint (overwritten when re-asked under another model/prompt) | `DirectoryAdjudicationCache.put` during the run, *before* the run outcome | `DirectoryAdjudicationCache.get` (hit only if same model + `prompt_sha256` and no error) | Errors never cached | `fingerprint` | None per se; committed with whatever outcome commits | **Cache** (affects model-call counts, and through them merges) | PG | 47 entries after 2 days |
| Shadow marker / layout | `.shadow-state`, `README.md`, `.gitignore` | Branch root | `write_layout` (init) | `verify()` | Once | - | - | Configuration | Eph / not needed | Replaced by DB schema version |
| Staged ledger | file | `.staging/story_ledger.jsonl` (branch-ignored) | `StoryLedger` during a daily | `os.replace` at promotion | Deleted every run | - | `os.replace` | **Ephemeral** | Eph (in-memory working copy) | - |

### 4.3 Verification and pipeline outputs (per domain run, `runs/<research_run_id>/`)

The writers are `collection/artifacts.py`, `extraction/artifacts.py`,
`verification/artifacts.py` and `shadow/pipeline.py`. Each one is written once per
domain run, and every file is committed to `shadow-state` whatever the outcome
(COMPLETED, BLOCKED or FAILED).

| File | Content (type) | Readers | Class today | Size after 2 days (14 runs) | V2 |
|---|---|---|---|---|---|
| `verification_results.jsonl` | `VerifiedEvent` per verified group | `read_verified` → Daily *and* Weekly assemblers, e2e | **Reporting input (de facto canonical)** | 313 KiB | **PG** (structured columns + full JSONB payload) |
| `ledger_mutations.jsonl` | `LedgerMutationPlan` per verdict | review, e2e | Audit | 21 KiB | PG (columns on the verdict row) |
| `mutation_preflight.json` | `clear` / `flagged` / `blocked` + collisions | **`read_verified` refuses a `blocked` run** (control read from an artefact) | Control + diagnostic | 2 KiB | PG (`domain_runs.preflight` + JSONB) and FS |
| `verification_evidence.jsonl` | `EvidencePacket` (shortlist + evidence results) | humans | Diagnostic | 1.6 MiB (largest) | FS |
| `results.jsonl` | `SearchResult`s | humans; `run_domain` snippets in-memory | Diagnostic | 1.1 MiB | FS |
| `candidates.jsonl` | extraction decisions | humans | Diagnostic | 450 KiB | FS |
| `consolidation.jsonl`, `consolidation_summary.json` | groups, adjudication metrics | humans, review | Diagnostic | 277 KiB | FS (metrics also in run summary) |
| `duplicate_adjudication.jsonl` | `DuplicateAdjudication` per pair this run | humans | Diagnostic | 72 KiB | FS (cache rows hold the decisions) |
| `queries.json`, `coverage.json`, `errors.json`, `run.json` | queries, `SourceCoverage`, errors, `ResearchRun` + usage | humans, review | Diagnostic / telemetry | ~130 KiB | FS; selected counts/usage in PG `domain_runs` |
| `extraction_usage.json`, `verification_usage.json`, `*_errors.jsonl` | `ProviderUsage`, errors | review | Telemetry | ~11 KiB | FS; usage JSONB in PG |
| `collision_waivers.json` | waived pairs | review | Audit | rare | FS + `attempts.waivers_used` |
| `raw/<query>.json` | raw provider bodies, only on parse failure or debug | humans | Debug | rare | FS, short retention |

The whole `shadow-state` tree was 299 files and 4.3 MiB after two daily runs, about
**2.1 MiB per day** uncompressed.

### 4.4 Reporting outputs

| Object | Type | Location | Writer | Readers | Class | V2 |
|---|---|---|---|---|---|---|
| Daily input packet | `DailyDigestInput` | `digests/daily/<date>/<dig>/digest_input.json` (~57 KiB) | `write_digest_artifacts` | humans, review | Generated artefact (deterministic, reproducible from PG) | FS + checksum in PG |
| Daily digest (structured) | `DailyDigest` incl. `DigestRecord`, item provenance, omissions, writer usage | `…/daily_digest.json` (~16 KiB) | same | review, summary | **Generated artefact of record** (model output, not reproducible) | PG JSONB + FS copy |
| Daily Markdown | str | `…/daily_digest.md` | same | humans | Generated artefact | FS (+ checksum) |
| Weekly packet / digest / Markdown | `WeeklyDigestInput`, `WeeklyDigest` | `digests/weekly/<date>/<dig>/…` | `write_weekly_artifacts` | humans | as daily | as daily |
| Review packet | Markdown | `shadow_runs/<run_id>/review.md` | `shadow/review.py` via orchestrator | humans (M9B) | Diagnostic, generated | FS |
| Run summary | `dict` | `record.json → summary` | orchestrator | humans, `allow_distinct` | Telemetry + one control field | PG JSONB (+ structured collision pairs) |

### 4.5 Configuration and code (Git, unchanged in V2)

The following stay in Git:
- **configuration:** `config/*.yaml` (registries, materiality, models, app);
- **prompts:** `prompts/*.md`;
- **frozen fixtures:** `evals/cases/*`;
- **golden inputs:** `tests/golden/`.

Every run record carries `config_fingerprint`, a sha256 over `config/*.yaml` and
`prompts/*.md`, and `code_version` (`GITHUB_SHA` or `git rev-parse HEAD`). Secrets come
from the environment (`Settings`). Evaluation results (`evals/results/`) are
gitignored, reproducible artefacts.

### 4.6 Ephemeral

The following are never persisted:
- collection, extraction and consolidation objects in memory;
- evidence packets in memory;
- `AppliedMutation` results, of which only counts reach `DomainRun` and the summary;
- `ProviderUsage` objects, except as serialised into the files above;
- the staged ledger;
- `MemoryAdjudicationCache`;
- the in-memory `StoryLedger` snapshot.

**Defined but not persisted.** `ResearchRun` appears only inside `run.json`;
`SourceCoverage` only in `coverage.json`; `DigestRecord` only inside the digest JSON.
`MarketObservation` is defined and **unused**; it is deferred V2 structured data and
out of scope here.

### 4.7 Identifiers

| Id | Format | Minted by | Persisted in |
|---|---|---|---|
| story | `evt_<uuid7>` | `new_story_event_id` in `_create` | ledger, verdict `canonical_event_id`, digest provenance |
| milestone | `mst_<uuid7>` | `new_milestone_id` | ledger, digest provenance |
| candidate | `cnd_<uuid7>` | extractor | verdicts, plans, collisions, digest `development_id` |
| research (domain) run | `run_<uuid7>` | collector | `runs/` dir name, `DomainRunRef.run_dir` |
| group | `grp_…` derived from the candidate id | consolidation | consolidation artefacts, collisions |
| digest | `dig_<uuid7>` | orchestrator / CLI | digest dir, `RunRecord.digest_dir` |
| shadow run | `shadow-{daily-D|weekly-S-E}-asia-dubai` | deterministic from the date and window | record path, commit message |
| collision pair | `cfp_<sha256[:32]>` of both sides' canonical source URLs | preflight | decisions, record summary |
| adjudication pair | `dfp_<sha256[:32]>` of both groups' canonical page URLs | adjudication | cache |

---

## 5. Daily read/write lifecycle (code order, `shadow/orchestrator.py:272`)

1. **Identity.** `day` = `--date` or today in Asia/Dubai. `run_id = daily_run_id(day)`
   and `window = [D-1 00:00, D 00:00)`. A window that has not ended returns
   `FAILED_CONFIG`, with no record.
2. **Isolation + base.**
   - `check_isolation()` refuses any state directory that is, contains or sits inside
     the canonical `state/`.
   - `store.verify()` (Git) requires a clean checkout, on the branch, with the marker,
     and HEAD equal to the remote head. It returns `base`.
3. **Refusals (read-only; no provider is built yet).**
   - **COMPLETED** returns `ALREADY_COMPLETED`; **ABANDONED** returns `ABANDONED`.
   - **BLOCKED** without `--retry-blocked` returns `BLOCKED_COLLISION`.
   - **Another BLOCKED daily** returns `WAITING_ON_BLOCKED`.
   - **Any COMPLETED daily with `run_date >= D`** returns `FAILED_CONFIG` (out of order).
4. **Reads.** `load_decisions` gives the `allowed` fingerprints. It also takes the
   sha256 of the canonical and shadow ledgers.
5. **Stage.** It copies the shadow ledger to `.staging/story_ledger.jsonl` and opens one
   `StoryLedger(staged)`, shared by all seven domains in `DOMAIN_ORDER`. A later domain
   sees an earlier domain's new stories.
6. **For each domain** (`pipeline.run_domain`), in order:
   - collect, then extract;
   - consolidate (pure);
   - adjudicate. This reads and **writes the cache immediately**;
   - gather evidence. It reads `ledger.list_stories()` *once per domain*;
   - verify;
   - stamp `verified_at` from `logical_stamps(window)`: one second apart, from an hour
     before the window ends;
   - **write the domain's artefact files under `runs/`**;
   - run the preflight;
   - `apply_plans(..., collision_policy=REFUSE_HARD_ONLY)` in `ledger.atomic()`. That is
     **one staged-file write per domain batch, or none**. A hard collision stops the
     run: `BLOCKED_COLLISION`.
7. **Report.**
   - `read_verified` reads this attempt's seven `verification_results.jsonl` files, and
     refuses a `blocked` preflight file.
   - `assemble_daily_input(verified, stories=staged.list_stories(), window)`.
   - The writer (Sol) is called only if there are entries; then validate and render.
   - **Digest files** are written under `digests/daily/<date>/<dig>/`.
8. **Outcome.** Any exception is classified: `FAILED_PROVIDER`, `FAILED_VALIDATION`,
   `FAILED_PIPELINE`, or `FAILED_STATE_PERSISTENCE` if the canonical ledger hash moved.
9. **Promote (COMPLETED only).** `os.replace(staged, shadow ledger)`. Otherwise
   `digest_dir` is dropped from the record; for a non-COMPLETED run, digest files written
   before the failure may still exist in the tree. Staging is removed.
10. Outcomes with no durable status (`FAILED_CONFIG`, `FAILED_STATE_PERSISTENCE`) return
    here: **nothing is recorded or committed**.
11. **Record.** Build the `Attempt` and the `RunRecord`: shadow ledger hashes before and
    after, the canonical hash, config fingerprint, code version and summary. Write
    `review.md`, then **`record.json` last**.
12. **Persist.** `store.persist(base)`:
    - re-check that the remote head equals `base`;
    - `git add --all`, commit, and push (no force);
    - on a failure, return `FAILED_STATE_PERSISTENCE`.

**How a completed window costs zero provider calls.** Two things guarantee it:
- **The provider factory is lazy.** `providers: Callable[[], Providers]` is only called
  inside `_daily_work`, after step 3.
- **The completion check comes first.** Steps 1-3 are a pure function of the run id,
  then a read of the committed record.

M9A section 16.6 measured it: 0 Brave, 0 Luna, 0 adjudicator and 0 Sol calls, no
commit. The only network call on a no-op is `git ls-remote` inside `verify()`.

**Recovery after restart.**
- **GitHub Actions.** The runner disk is discarded, so whatever was not pushed never
  happened, and the next job starts from the remote head.
- **A persistent host (the V2 case).** It is not covered. A local commit whose push
  failed, or files written before a crash, leave the checkout dirty or ahead of the
  remote, and `verify()` refuses every later run until a person repairs it.

---

## 6. Weekly read/write lifecycle (`orchestrator.py:525`)

1. **Window and identity.**
   - `end_day` = `--week-ending` or `latest_closed_week_end`.
   - The window is Sunday 00:00 to Sunday 00:00, Asia/Dubai.
   - The id is `shadow-weekly-<start>-<end>-asia-dubai`.
   - A window that has not closed, or does not end on a Sunday, is `FAILED_CONFIG`.
2. **Checks.** The weekly runs the same `verify()` and isolation checks, and the same
   ALREADY_COMPLETED / ABANDONED refusal.
3. **Waiting.**
   - A BLOCKED daily with `run_date <= end_day` returns `WAITING_ON_BLOCKED`.
   - Any of the seven days not COMPLETED or ABANDONED returns `WAITING_ON_DAILY`.
4. **Inputs.**
   - `dailies` = **every** COMPLETED daily with `run_date <= end_day`, not just the seven.
   - `run_dirs` = their latest-attempt `domain_runs`.
   - `read_verified(run_dirs)` gives all historical verdicts, which the assembler
     filters by window and uses for carry-forward. Carry-forward has no age threshold.
5. **Ledger.** `StoryLedger(shadow_ledger).list_stories()`, read-only.
6. **Report.** Assemble the weekly input, then call the writer only if there are
   bundles (the provider factory is called only then). Validate and render, then write
   `digests/weekly/<date>/<dig>/…`.
7. **Ledger check.** If the canonical *or* the shadow ledger hash changed, return
   `FAILED_STATE_PERSISTENCE` and record nothing.
8. **Record.** Write the record (COMPLETED or FAILED; `shadow_ledger_before == after`)
   and `review.md`, then persist.

**Reads, writes and cost.**
- A weekly never writes a ledger.
- Its cost grows with history: it rereads every retained daily verdict file.

---

## 7. Canonical vs derived state

| Category | Items | Rebuildable from? |
|---|---|---|
| **Canonical** (loss = loss of memory or human decisions) | stories, milestones, story sources, release identities and facts, collision decisions | nothing - must be backed up |
| **Canonical reporting inputs** (de facto) | verified developments of COMPLETED runs (incl. untracked report-eligible ones, which have *no* story) | nothing - verifier output is not reproducible |
| **Run-control** | run records, attempts, latest-attempt domain-run refs, ledger version | partly (from records); must be backed up |
| **Generated artefacts of record** | validated Daily/Weekly digest JSON (writer output) | not reproducible (model output) |
| **Cache** | adjudication decisions | loss costs Luna calls and may change merges on rerun |
| **Derived / reproducible** | input packets, rendered Markdown, review packets, run summaries, consolidation summaries | from canonical state + config + code version |
| **Diagnostic** | search results, candidates, evidence packets, coverage, errors, usage, raw payloads, FAILED/BLOCKED attempts' verdicts | no, but disposable by policy |
| **Configuration** | `config/`, `prompts/`, fixtures | Git |
| **Ephemeral** | staging, in-memory pipeline objects | - |

**StoryStatus is not a source of truth for lifecycle.** The latest milestone's decision
is. Keep `current_status` as a stored column for round-trip fidelity, and do not build
anything on it.

---

## 8. Current persistence pain points

1. **Durability depends on GitHub.**
   - A daily (about an hour of Brave, Luna and Sol spend) is lost if the final push
     fails, or if GitHub is unavailable.
   - On a persistent VPS checkout, a failed push leaves a local commit ahead of the
     remote. `verify()` then refuses all later runs until a person repairs the checkout.
2. **The branch grows without bound.** It grows about 2 MiB a day uncompressed, and the
   history cannot be pruned without a force-push, which the runbook forbids. ADR-0029
   deferred retention to M10.
3. **Reporting inputs live in "diagnostic" files.** ADR-0008 calls run artefacts
   transient, but Weekly depends on `verification_results.jsonl` from every completed
   daily, and a control decision is read from `mutation_preflight.json`
   (`read_verified`).
4. **Verdict → story provenance is implicit.**
   - It relies on exact timestamp equality (`recorded_at == verified_at`,
     `first_seen == verified_at`) and headline equality.
   - `AppliedMutation` (the minted `event_id`) is never persisted.
   - It works because logical stamps are unique per run, and windows are disjoint across
     runs.
5. **Control data sits inside a free-form summary.** `allow_distinct` reads
   `record.summary["collision"]["pairs"]`.
6. **Ledger writes rewrite the whole file**, O(n). That is fine at the current scale
   (61 KiB for 36 stories), but each run also loads and parses the whole ledger.
7. **Weekly cost grows with history.** It reads every historical daily run directory.
8. **Isolation is by path checks and checksums.** Production and shadow share a format,
   and are separated only by directory rules (`check_isolation`, the canonical sha256
   check).
9. **There is no lock.** Concurrency is entirely the GitHub concurrency group, and
   `StoryLedger` is documented as single-process with no file locking.
10. **Recovery is fragile without Git.**
    - **Promotion and record are two steps.** The ledger is promoted
      (`os.replace`) *before* `record.json` is written. With `LocalStateStore`, a crash
      between the two leaves a promoted ledger with no COMPLETED record, so a retry
      would re-apply the day.
    - **Non-atomic writes.** `write_decision` and the adjudication cache `put` are plain
      `write_text` (no temp + replace).
    - **Missing fsync.** `write_record` uses temp + replace, without fsync.
11. **Naming and model drift.** There are two `RunStatus` enums (`models.enums.RunStatus`:
    RUNNING/COMPLETED/FAILED for a `ResearchRun`; `shadow.records.RunStatus` for shadow
    runs). `DigestRecord`, `ResearchRun` and `SourceCoverage` are defined but persisted
    only inside files.
12. **Two ledgers, one format.** The canonical `main` ledger is empty and unused by the
    scheduled path; the shadow ledger is the real memory. A V2 import must name its
    source explicitly.

---

## 9. Required invariants for V2

These must hold under any backend. Each is pinned by an existing test or document.

1. **A model never writes state.** Mutation is only `plan_for` → `apply_plans` →
   `StoryLedger` operations (`test_verification_architecture`, ADR-0013).
2. **Ids are minted by application code.** They are preserved verbatim on import, and
   never re-minted.
3. **History is append-only.** Milestones and sources are never truncated or
   reordered; `event_date` is fill-only (ADR-0012); `last_material_update` never rewinds.
4. **Every write re-validates** the resulting `StoryEvent` (`_replace`). An invalid
   story is refused with the state untouched.
5. **A batch is all-or-nothing** (`apply_plans` in `atomic()`). Duplicate plan ids or
   a refused collision write nothing (M8 `test_a_failing_*_leaves_nothing_written`).
6. **Only a COMPLETED daily changes the durable ledger.** BLOCKED and FAILED runs leave
   it exactly as it was; a retry starts clean.
7. **The record is "written last".** No durable COMPLETED status may exist without the
   promoted ledger and digest it implies, and the promoted ledger may not exist without
   it.
8. **The window is a pure function of the run id.** A completed or abandoned window
   costs zero provider and model calls, and has no side effect.
9. **Sequencing.** Days run in window order. A BLOCKED daily pauses later dailies and the
   weeklies that cover it. A weekly needs seven settled days.
10. **Logical time.** `verified_at`, `first_seen` and `recorded_at` carry the run's
    logical stamps, and real times live in attempts. Timestamp equality must survive
    storage exactly: UTC, microsecond precision.
11. **Reporting never writes the ledger.** Weekly is independent of Daily output, and
    reads only verdicts of COMPLETED runs' final attempts.
12. **ALLOW_DISTINCT names exactly one fingerprint.** It is created only by a person, at
    most once, and never by entity or wildcard.
13. **The adjudication cache hits only for the same fingerprint, model and prompt
    hash.** Errors are never cached; only SAME merges.
14. **Isolation.** Shadow state can never touch production or canonical state, and a
    test can never touch either.
15. **The test suite makes no external calls**, and the canonical-ledger guard fixture
    still applies.

Two further invariants are new in V2. They are established by ADR-0031, not by an
existing test:

16. **Transaction discipline.** No durable Story/run transaction is held open across
    provider or model calls. Canonical Story and run changes are committed only in the
    final, short completion transaction (sections 10.4, 12).
17. **Filesystem non-authority.** Everything a future run needs for a control, state,
    idempotency, Story, provenance, Daily-input or Weekly-input decision lives in
    PostgreSQL. Losing artefact files never changes such a decision (section 10.5).

---

## 10. Recommended persistence boundary

### 10.1 Clean boundaries that already exist

| Seam | Where | Why it is clean |
|---|---|---|
| `StoryLedger` public API | `ledger/store.py` | All file I/O is in `_read` (load whole file), `_write` (rewrite whole file) and `atomic()` (defer + snapshot/restore). Every rule (validation, transitions, fill-only date, source dedup, release consistency) is backend-independent and already operates on the in-memory `dict[str, StoryEvent]`. |
| Pure intelligence functions | `shortlist`, `consolidation`, `preflight`, `adjudication.find_ambiguous_pairs`, `assemble_daily_input`, `assemble_weekly_input`, `ledger/releases.py` | Take `Sequence[StoryEvent]` and `tuple[VerifiedEvent, ...]`; no I/O. |
| `mutations.apply_plans` | `verification/mutations.py` | Talks only to the `StoryLedger` API. |
| `StateStore` Protocol | `shadow/gitstate.py` | `verify() -> base` and `persist(message, base)` are exactly "begin with a version" and "commit everything with CAS". |
| `AdjudicationCache` Protocol | `verification/adjudication.py` | `get`/`put` by fingerprint; already two implementations. |
| Lazy provider factory | `orchestrator.Providers` callable | The zero-call guarantee does not depend on storage. |

### 10.2 Where persistence is mixed into workflow logic

- **`orchestrator.run_daily` / `run_weekly`** mix workflow with filesystem mechanics:
  - staging copy and `os.replace`;
  - sha256 of files as a version;
  - `load_records` / `write_record` / `load_decisions`;
  - `review.md` writes;
  - Git persistence.

  This is the main place to change.
- **`pipeline.run_domain`** calls the artefact writers inline and writes
  `duplicate_adjudication.jsonl` and `collision_waivers.json` directly. That is
  acceptable: those are diagnostics, but the verdicts must *also* reach the store.
- **`reporting.daily.read_verified(run_dirs)`** reads verdicts and a control status
  from files. The Daily and Weekly CLIs also build `StoryLedger(path)` directly.
- **`shadow/records.py`** couples the record model with filesystem layout helpers.

### 10.3 Do we need StoryStore / RunStore / DigestStore / EvidenceStore?

No:
- **Evidence** is diagnostic, written once and never read back by code. It needs a file
  writer and an index row, not a store abstraction.
- **Digest metadata** is written once, in the same transaction as the run's completion,
  and is never read back for control. A separate DigestStore would only split that
  transaction.
- **Stories and runs must commit together.** Story mutations and run completion are one
  unit (invariant 7). Separate `StoryStore` and `RunStore` objects would each need
  transaction coordination: a unit-of-work, which is the thing we actually need.

### 10.4 Proposed boundary: two seams

```text
existing intelligence logic (unchanged)
   shortlist · consolidation · adjudication · verification · mutations.apply_plans · assemblers
        │  uses StoryLedger API, AdjudicationCache, VerifiedEvent tuples
        ▼
(1) StoryLedger  ── keeps every rule, in memory ──►  LedgerBackend   load() / save(changes)
                                                        ├─ JsonlLedgerBackend   (today's _read/_write, byte-identical)
                                                        └─ (no durable Story write during a run: see below)
        ▼
(2) RuntimeStore  (evolves today's StateStore + records.py helpers + read_verified)
        begin()                    -> base version              (verify)
        records() / decisions()    -> run-control reads          (load_records / load_decisions)
        adjudication_cache()       -> AdjudicationCache
        ledger_snapshot()          -> StoryLedger working copy (memory) + version
        verified(run_ids)          -> tuple[VerifiedEvent, ...]  (Weekly: COMPLETED runs only)
        commit(RunOutcome, base)   -> one atomic commit with CAS (persist)
            ├─ GitRuntimeStore     (today: files + git commit/push)  - M9B path, unchanged
            ├─ LocalRuntimeStore   (today's LocalStateStore, dev/tests)
            └─ PostgresRuntimeStore (V2)
```

`RunOutcome` is a plain value assembled by the orchestrator. It holds:
- the `RunRecord` with its new attempt;
- for a COMPLETED daily, the stories changed by this run: the working copy's diff
  against its snapshot;
- this attempt's verdicts with their plans and applied mutations;
- the domain-run refs;
- the digest metadata;
- the artefact index entries.

**Why not a PostgreSQL `LedgerBackend` that writes durable stories during the run?**
- Per-domain `atomic()` writes would become per-domain transactions against the durable
  database, and invariant 6 says nothing durable changes until the whole day completes.
- The staged copy is exactly an in-memory working ledger, loaded from the snapshot and
  discarded or committed at the end.

So in V2, `StoryLedger` runs over a **memory backend**: `atomic()` keeps its
snapshot/restore semantics, and `save` is a no-op that marks the batch dirty. The
`RuntimeStore.commit` writes the net diff once. The JSONL backend remains for
development, the M8 harness and the M9B Git path.

**The rule.** No durable Story/run transaction is held open across provider or model
calls. Canonical Story and run changes are committed only in the final, short completion
transaction (section 12). That rule does not mean "no database access during a run". A
V2 run talks to PostgreSQL in exactly these ways:

| Access during a run | Kind | When |
|---|---|---|
| **Advisory-lock session** | A dedicated connection in autocommit mode that holds `pg_try_advisory_lock`. It is **idle, with no open transaction**, for the whole run. | Taken before the refusal checks, released after COMMIT (section 14) |
| **Start-of-run reads** | One short read-only `REPEATABLE READ` transaction, closed straight away: refusal checks, collision decisions, the story snapshot and `runtime_state.version` (so the snapshot matches the base version) | Before any provider is built |
| **Adjudication cache** | `get` is a single-statement autocommit read; `put` is a single-row autocommit upsert, outside the completion transaction | During each domain's adjudication |
| **Other read-only queries** | Short autocommit statements, only where a stage needs durable data it was not handed (none is needed today) | As needed |
| **The completion transaction** | Short read-write transaction (T1-T3) | After every provider and model call has finished |

None of these leaves a transaction open while a provider is called, so a run's database
footprint while it waits on Brave or OpenAI is one idle connection holding one session
lock.

### 10.5 Authority boundary: PostgreSQL vs filesystem

**Governing rule.**
- Any persisted information that a future run needs to make one of these decisions must
  live in PostgreSQL:
  - control;
  - state;
  - idempotency;
  - Story;
  - verification provenance;
  - Daily reporting input;
  - Weekly reporting input.
- Filesystem artefacts must not be authoritative inputs to future pipeline behaviour.
- Losing any filesystem artefact must not corrupt canonical intelligence state or
  change a future Daily or Weekly decision. It may lose diagnostic or human-review
  detail.

**The filesystem may keep:**
- evidence packets, search results and candidates;
- diagnostics, coverage files, and usage and error files;
- rendered Markdown, input packets and review packets;
- copies or exports of structured records already held in PostgreSQL. For example, the
  digest JSON copy, or a JSONL ledger export.

Code reads none of these back to make a decision.

**Within one run.**
- A run may pass what it computed in memory to its own later stages: this attempt's
  verdicts go to its Daily packet, and the search snippets go to adjudication.
- That is not persisted information, and it needs no PostgreSQL round-trip.
- In V2, the Daily Digest is assembled from the attempt's in-memory verdicts and the
  working ledger. It does not re-read `verification_results.jsonl`, as `read_verified`
  does today.

**Conformance of the proposed schema.** Every future-run read in the current code maps
to PostgreSQL:

| Future-run decision | Current source | V2 source |
|---|---|---|
| Completed / abandoned / blocked / waiting / order (control, idempotency) | `shadow_runs/*/record.json` | `runs`, `run_attempts` |
| Base version for compare-and-swap | Git branch head | `runtime_state.version` |
| Story snapshot, matching, mutation (Story) | `state/story_ledger.jsonl` | `stories`, `story_milestones`, `story_sources` |
| ALLOW_DISTINCT waivers applied to a batch (control) | `collision_decisions/*.json` | `collision_decisions` |
| Is a fingerprint one the BLOCKED run reported? (`allow-distinct`) | `record.summary["collision"]["pairs"]` | `domain_runs.collisions` (written by T2 for BLOCKED runs) |
| Reuse an adjudication decision (merges, call counts) | `duplicate_adjudications/*.json` | `duplicate_adjudications` |
| Was a run's batch refused? (`BlockedRunError`) | `runs/<run>/mutation_preflight.json` | `domain_runs.preflight`, and `runs.status` |
| Weekly inputs: verdicts of every COMPLETED daily, carry-forward history | `runs/<run>/verification_results.jsonl` via `record.domain_runs` | `verified_developments` joined to `runs` |
| Verdict → story / milestone provenance | timestamp rule over ledger + verdict files | the same rule over `stories` + `verified_developments`; also the explicit `applied_event_id`, `applied_milestone_id` (the one provenance authority; `story_milestones` carries no pointer back) |
| Ledger unchanged during a weekly | sha256 of ledger files | `runtime_state.ledger_version` |
| Which digest a COMPLETED run produced | `record.digest_dir` | `digests.run_id` |
| Artefact retention sweep | - | `artifacts` (PostgreSQL decides; files are only deleted) |

**Remaining exceptions** after V2 cutover, inside the V2 runtime: **none**. The
following are outside the rule by design, not exceptions to it:
- **Configuration, prompts and code** (Git) decide behaviour, but are not runtime state.
  Every run records `config_fingerprint` and `code_version`.
- **Secrets and DSN** (`/etc/dailydigest/runtime.env`) are deployment context.
- **The importer** (section 16) reads Git and the filesystem as its *source*, once, before
  cutover. It is never part of a run.
- **The M9B Git path** (`GitRuntimeStore`) keeps today's file-based authority until
  cutover. After cutover `shadow-state` is frozen and never read by a run.
- **Developer and evaluation commands** (`reporting.daily --run-dir`, smoke, the e2e
  harness, `evals/`) keep reading scratch files. They never run against a V2 database,
  and nothing they read feeds the V2 runtime.

The intelligence code learns no SQL. Changes are confined to:
- `ledger/store.py`, where `_read` / `_write` are delegated to a backend;
- `shadow/orchestrator.py` and `shadow/records.py`, which move to the store;
- `reporting/daily.read_verified`, which gets a store-backed sibling for Weekly. The
  Daily path uses the attempt's in-memory verdicts (section 10.5);
- the CLI wiring.

---

## 11. Proposed PostgreSQL logical schema

> **Amended before migration 0001 was frozen** (review of the foundation layer). Below,
> the schema is as built. Differences from the first proposal:
> - **Dedicated schema `dailydigest`**, owned by the migration role.
> - **Calendar windows:** the `runs` window rule validates local calendar boundaries, not
>   elapsed duration, so a Daily or Weekly across a DST change (23, 24 or 25 elapsed hours)
>   and a skipped-midnight transition are valid, and a noon-to-noon window is not (11.5).
> - **One provenance authority:** `story_milestones.candidate_id` is removed;
>   `verified_developments.applied_milestone_id` is the link, tied to its story by a
>   composite key (11.3, 11.8).
> - **Stored domain order:** `domain_runs.position` (11.7, 11.8).
> - **No `verified_developments.domain`:** the domain is `domain_runs.domain`.
> - **No `stories.row_version`:** the global `runtime_state` version is the one
>   compare-and-swap.
> - **`ledger_version`** is defined as the `version` of the last commit that changed
>   stories (11.1).
> - **The duplicate cache is insert-only**, keyed `(fingerprint, model, prompt_sha256)`
>   (11.10, item 8 of section 21.2).
> - **Attempts:** `run_attempts.outcome` is constrained, and artefacts reference their
>   attempt (11.6, 11.12).
> - **Roles:** `dailydigest_app` is a privilege role that deployment login roles join
>   (section 21.2, item 17).

> **Implemented behaviour** (the first runtime slice, `shadow/postgres.py`). Where the
> store differs from, or settles, something this document proposed:
> - **The persist payload** is `shadow.outcome.RunOutcome`, passed as
>   `persist(..., outcome=)` and built by the orchestrator only for a store with
>   `wants_outcome`. It carries domain runs, verdicts with their applied story and
>   milestone, the digest and the artefact index. Run records, decisions and the promoted
>   stories reach the store through `save_record`, `save_decision` and
>   `promote_staged_ledger` as before.
> - **Story changes are diffed, not sent:** `db.stories.net_changes(committed, promoted)`.
> - **Applied provenance is explicit:** `AppliedMutation.milestone_id`; nothing is inferred
>   from timestamps.
> - **The cache** is `get(fingerprint, model, prompt_sha256)` on every cache, so the
>   protocol is the same for the file and PostgreSQL caches.
> - **Review packets** are written to `shadow_runs/<run_id>/attempt-NN/review.md`, one per
>   attempt, and indexed with the attempt. A committed attempt's packet is not rewritten;
>   a persist that fails consumes no attempt number, so its retry rewrites the same path.
> - **`runs.summary`** drops `collision.pairs` (their authority is `domain_runs.collisions`)
>   and keeps the `canonical_ledger` stamp under a reserved key, so a record round-trips.
> - **One story per indicator release** (the unique index) is enforced, and since the
>   wiring milestone a *release-identity* collision cannot be allowed at all: `allow-distinct`
>   refuses a hard pair and a retry ignores an older decision on one
>   (`docs/operations/database.md`). The index is the backstop, not the guard.
> - **The runtime is selected with `--runtime postgres`** (default `git`), from
>   `DAILYDIGEST_RUNTIME_DATABASE_URL`; a busy runtime is `RUNTIME_BUSY` (exit 9); a lost
>   connection during the final commit is an UNCERTAIN outcome, resolved by running the same
>   command again. See `docs/operations/database.md`, "Running a command against PostgreSQL".
>   No import or cutover has been done.

Target: PostgreSQL 16 (Ubuntu 24.04 default), one instance, one database per mode
(section 21). All identifiers are `text` with `CHECK` patterns, so that `evt_…`, `mst_…`
and the shadow run ids are preserved verbatim and nothing is converted to the `uuid`
type. Every timestamp column is `timestamptz` (microsecond precision matches Python),
and every date column is `date`. There is no ORM: the backend maps rows to the existing
Pydantic models. **Expected volume** is about 10-30 new stories a day and tens of
verdicts a day: megabytes a year. Tuning is for safety, not scale.

### 11.1 `runtime_state` - the commit version (replaces the Git base commit)

| | |
|---|---|
| Purpose | One row; `version` bumps on every committed outcome. CAS target. |
| PK | `id smallint = 1` (`CHECK (id = 1)`) |
| Columns | `version bigint not null`, `ledger_version bigint not null`, `updated_at`, `last_run_id text` |
| Notes | `commit` does `UPDATE runtime_state SET version = version+1 … WHERE id=1 AND version=$base`; 0 rows = lost race = `FAILED_STATE_PERSISTENCE`. `ledger_version` replaces `shadow_ledger_before/after` hashes and the weekly "ledger changed" check. |

**Definitions.**
- `version` is the monotonically increasing version of committed runtime state. Every
  committed outcome moves it by one.
- `ledger_version` is the value of `version` at the most recent committed transaction
  that changed Story state. A commit that changes stories sets it to the version it
  writes; any other commit leaves it. So `ledger_version <= version` (a `CHECK`), and an
  unchanged ledger is an unchanged `ledger_version`.
- A `RuntimeStore.ledger_version()` token stays opaque: the file layouts keep returning a
  checksum, and a PostgreSQL store returns this counter as a string.
- `last_run_id` is a pointer, not an authority (no decision reads it): the run of the most
  recent commit that added a run attempt, whatever its outcome (COMPLETED, FAILED or
  BLOCKED). A commit that adds no attempt (`abandon`, `allow-distinct`) leaves it alone.

### 11.2 `stories` - canonical

| | |
|---|---|
| PK | `event_id text` (`^evt_[0-9a-f-]{36}$`) |
| Columns | `canonical_title text`, `event_date date null`, `first_seen timestamptz`, `last_material_update timestamptz`, `current_status text CHECK IN (ACTIVE, MONITORING, CLOSED)`, `event_type text CHECK (shape)`, `current_summary text`, `entities text[]`, `geographies text[]`, `business_lines text[]`, `intelligence_domains text[]`, `corridors text[]`, `dpworld_relevance jsonb null`, `release_indicator_id text null`, `release_reference_period text null`, `digest_appearances jsonb not null default '[]'`, `created_run_id text FK runs null`, `last_run_id text FK runs null` |
| Constraints | `CHECK (last_material_update >= first_seen)`; `CHECK ((release_indicator_id IS NULL) = (release_reference_period IS NULL))`; **partial unique** `(release_indicator_id, release_reference_period) WHERE release_indicator_id IS NOT NULL`. This is a backstop for ADR-0024's "one story per release"; it must never fire if application logic holds. |
| Indexes | `first_seen`, `last_material_update`, GIN on `entities` (future query interface only; not needed by the pipeline, which loads all stories) |
| JSONB | `dpworld_relevance` (two fields, never filtered), `digest_appearances` (unused today; promote to a table when M10 first records appearances) |
| Retention | Forever |

`event_type` membership stays a config check in `StoryLedger`, not a DB foreign key,
because the taxonomy is configuration.

### 11.3 `story_milestones` - canonical, append-only

| | |
|---|---|
| PK | `milestone_id text` |
| FK | `event_id → stories` (`ON DELETE RESTRICT`) |
| Columns | `seq int` (position in the tuple), `occurred_on date null`, `recorded_at timestamptz`, `description text`, `decision text CHECK IN (NEW, UPDATE, DUPLICATE, STALE, MONITOR, REJECT)`, `source_urls text[]`, `release jsonb null` |
| Unique | `(event_id, seq)`; `(event_id, milestone_id)`, the target of the provenance key (11.8) |
| Indexes | `(event_id, recorded_at)`, `recorded_at` |
| Retention | Forever; no UPDATE or DELETE grants for the app role (append-only enforced by privileges) |

**Provenance has one authority.**
- Today the milestone→verdict link is the `recorded_at == verified_at` rule.
- It is made explicit once, on the verdict: `verified_developments.applied_event_id` and
  `applied_milestone_id` (11.8), with a composite key so the milestone must belong to that
  story.
- A milestone carries no pointer back. A second column for the same fact could disagree
  with the first, and a key in that direction would close a cycle.
- Reporting keeps using the timestamp rule, so behaviour stays equivalent; an equivalence
  check asserts that the rule and `applied_milestone_id` agree on every milestone.

### 11.4 `story_sources` - canonical, append-only

| | |
|---|---|
| PK | `(event_id, seq)` |
| FK | `event_id → stories` |
| Columns | `url text`, `dedupe_key text`, `title`, `publisher`, `publication_date date null`, `tier text`, `source_type text`, `retrieved_at timestamptz` |
| Unique | `(event_id, dedupe_key)`, the DB mirror of `add_sources` dedup |
| Index | `dedupe_key` (cross-story "where else did this URL appear?") |

### 11.5 `runs` - run control

| | |
|---|---|
| PK | `run_id text` |
| Columns | `kind text CHECK IN (daily, weekly)`, `mode text CHECK IN (shadow, production)`, `timezone text`, `run_date date`, `window_start timestamptz`, `window_end timestamptz`, `status text CHECK IN (COMPLETED, BLOCKED, FAILED, ABANDONED)`, `code_version text`, `config_fingerprint text`, `ledger_version_before bigint`, `ledger_version_after bigint`, `summary jsonb`, `resolution text null`, `resolved_at timestamptz null`, `created_at`, `updated_at` |
| Constraints | `runs_window_length`: **local calendar boundaries**, as `daily_window`/`weekly_window` build them. Both `window_start` and `window_end` must be a local day boundary (local 00:00, or, where a clock change skips local midnight such as America/Santiago or Asia/Beirut, the instant that midnight resolves to), and the local calendar dates must be 1 apart (daily) or 7 apart (weekly). Elapsed time is therefore not the rule: a Daily may be 23, 24 or 25 hours, a Weekly likewise varies, and a noon-to-noon or shifted window is refused (the date difference alone would accept it). **Limitation:** PostgreSQL reads the legacy names `CET`, `EET`, `MET`, `WET` as fixed offsets where Python applies DST, so configure a region name such as `Europe/Paris`; the schema does not special-case them; `status = ABANDONED ⇔ resolution IS NOT NULL` |
| Indexes | `(kind, status, run_date)` (blocked/completed scans, ordering check), unique `(kind, mode, window_start, window_end)` |
| JSONB | `summary` (telemetry, review metrics) |

The run-id↔window rule stays in `RunRecord`'s validator. The database stores both and
the loader re-validates them.

**`runs` carries no `digest_id`.** The single run↔digest relationship is
`digests.run_id` (section 11.11).
- **Why no reverse key.** The current application needs nothing more. `RunRecord` holds
  `digest_dir`, a path, not a digest id, and no code navigates from a digest back to its
  run.
- **Rebuilding a record.** A completed run resolves its digest with
  `SELECT … FROM digests WHERE run_id = $1`, and `RunRecord.digest_dir` is rebuilt from
  `digests` and `artifacts`.
- **"COMPLETED ⇒ exactly one digest"** is a cross-table rule. T1 enforces it by
  inserting the run and its digest in one transaction. The reconciliation and
  equivalence checks assert it with a query (sections 16, 17), rather than through a
  circular foreign key or a trigger.

### 11.6 `run_attempts`

| | |
|---|---|
| PK | `(run_id, number)` |
| FK | `run_id → runs` |
| Columns | `started_at`, `finished_at`, `outcome text CHECK IN (COMPLETED, BLOCKED_COLLISION, FAILED_PROVIDER, FAILED_VALIDATION, FAILED_PIPELINE)` (exactly `shadow.records.STATUS_OF`: a no-op, wait or refusal records no attempt), `error text null`, `error_classification text null`, `base_version bigint`, `waivers_used text[]`, `host text`, `pid int` |
| Retention | Forever |

### 11.7 `domain_runs`

| | |
|---|---|
| PK | `research_run_id text` (`run_<uuid7>`) |
| FK | `(run_id, attempt_number) → run_attempts` |
| Columns | `domain text`, `position smallint CHECK >= 0` (the domain's place in the attempt's domain order, `DOMAIN_ORDER`), `preflight text CHECK IN (clear, flagged, blocked)`, `started_at`, `finished_at`, `queries int`, `search_results int`, `unique_pages int`, `candidates int`, `groups int`, `created int`, `updated int`, `errors jsonb` (counts by stage), `usage jsonb` (ProviderUsage by stage), `collisions jsonb` (blocking + flagged pairs with fingerprints and sources), `artifact_dir text` |
| Unique | `(run_id, attempt_number, domain)`; `(run_id, attempt_number, position)` |

**Why `collisions` are structured.** `allow_distinct` validates a fingerprint against
the pairs a BLOCKED run reported. In PG it can read `domain_runs.collisions` instead of
digging into `summary`.

### 11.8 `verified_developments` - reporting input

| | |
|---|---|
| PK | `candidate_id text` |
| FK | `(research_run_id, run_id) → domain_runs`; `canonical_event_id → stories` (nullable); `(applied_event_id, applied_milestone_id) → story_milestones (event_id, milestone_id)` (both null when the plan applied nothing, so the milestone must belong to the story) |
| Columns | `ordinal int` (verification order within the domain run), `verified_at timestamptz`, `decision text`, `report_eligible bool`, `should_track bool`, `confirmed_event_date date null`, `confidence double precision`, `material_change bool`, `intelligence_domain text`, `event_type text`, `headline text`, `release_indicator_id`, `release_reference_period` (null), `plan_action text CHECK IN (NONE, CREATE, UPDATE)`, `plan_target_event_id text null`, `plan_new_status text null`, `plan_reason text`, `applied_event_id text null`, `applied_milestone_id text null`, `event_date_filled date null`, `payload jsonb not null` (full `VerifiedEvent.model_dump(mode="json")`) |
| Constraints | `CHECK (decision NOT IN (UPDATE, DUPLICATE) OR canonical_event_id IS NOT NULL)`; `CHECK (decision <> 'NEW' OR canonical_event_id IS NULL)`; `CHECK (decision NOT IN (REJECT, STALE, DUPLICATE) OR NOT report_eligible)` (mirrors `validation.py`; a backstop) |
| Indexes | `verified_at`, `(run_id)`, `canonical_event_id`, `applied_event_id` |
| JSONB | `payload` is the fidelity copy the reporting layer validates back into `VerifiedEvent` (candidate, sources, evidence conflicts, rationale); relational columns exist for constraints, joins and window queries |
| Rows | **Only for COMPLETED runs**, inserted in the completion transaction. FAILED/BLOCKED attempts' verdicts stay in their artefact files (diagnostic), which keeps every FK valid. A FAILED attempt may reference a story only its staged ledger created. |

Weekly input is the verdicts of every run with `kind='daily' AND status='COMPLETED' AND
run_date <= $end`, read in the stored order below. That is the same set as today, with
no file scan.

**There is no `domain` column.** A verdict has no domain of its own; it is
`domain_runs.domain`, reached through the key to its domain run.

**Ordering is stored, and this is the retrieval order.** Today `read_verified` returns
verdicts in the order of runs (as the caller lists them), then each run's domains, then
file lines. PostgreSQL stores each level explicitly: the caller's run order, then
`domain_runs.position`, then `verified_developments.ordinal`. Domain name, timestamps and
enum order are never used:

```sql
SELECT v.candidate_id, v.payload
FROM unnest(%(run_ids)s::text[]) WITH ORDINALITY AS wanted(run_id, n)
JOIN dailydigest.verified_developments v ON v.run_id = wanted.run_id
JOIN dailydigest.domain_runs d
  ON d.research_run_id = v.research_run_id AND d.run_id = v.run_id
ORDER BY wanted.n, d.attempt_number, d.position, v.ordinal
```

The weekly passes every completed daily with `run_date <= $end` in window order, so it
reads the same sequence as the file layout. Verdict rows exist only for a completed
attempt, so `d.attempt_number` only keeps the order total. The assemblers still sort by
`verified_at` and candidate id where order matters; the equivalence tests confirm that
order-insensitivity rather than assume it (section 17).

### 11.9 `collision_decisions` - canonical human decisions

| | |
|---|---|
| PK | `fingerprint text CHECK (^cfp_[0-9a-f]{32}$)` |
| FK | `run_id → runs` |
| Columns | `decision text CHECK = 'ALLOW_DISTINCT'`, `reviewer`, `reason`, `decided_at`, `headlines jsonb`, `sources jsonb`, `collision_reasons text[]` |
| Retention | Forever; insert-only |

### 11.10 `duplicate_adjudications` - cache

| | |
|---|---|
| PK | `(fingerprint, model, prompt_sha256)`, `fingerprint CHECK (^dfp_…)`. A hit needs the same model and prompt (as `DirectoryAdjudicationCache` callers check), and asking under another adds a row; the file cache's one-record-per-fingerprint overwrite is not reproduced (item 8) |
| Columns | `verdict text`, `reason text`, `model text`, `prompt_sha256 text`, `group_ids text[]`, `headlines jsonb`, `urls jsonb`, `signals text[]`, `input_tokens int`, `output_tokens int`, `first_run_id text null`, `decided_at timestamptz` |
| Write | **Insert-only** (`ON CONFLICT DO NOTHING`; the application role has no `UPDATE`), **autocommit, immediately** (as today: written before the run outcome) |
| Retention | Forever (small); cheap to clear, which only costs re-asking |

### 11.11 `digests`

| | |
|---|---|
| PK | `digest_id text` |
| FK | `run_id text UNIQUE NOT NULL → runs.run_id`. This is the only run↔digest link. A digest row exists only for a COMPLETED Daily or Weekly run; FAILED, BLOCKED and ABANDONED runs have none. |
| Columns | `digest_type text CHECK IN (DAILY, WEEKLY)`, `digest_date date`, `window_start`, `window_end`, `status text` (PUBLISHED / low-news), `generated_at`, `writer_model text null`, `writer_usage jsonb null`, `story_ids text[]` (`DigestRecord`), `item_count int`, `digest jsonb` (validated `DailyDigest`/`WeeklyDigest`), `markdown_sha256 text` |
| Retention | Forever |

The digest JSON is kept in PG because it is model output, cannot be reproduced and
carries item provenance (about 16 KiB per day). The packet and the Markdown stay files.

### 11.12 `artifacts` - file index

| | |
|---|---|
| PK | `artifact_id bigint generated always as identity` |
| FK | `(run_id, attempt_number) → run_attempts` (so it also reaches `runs`); `research_run_id → domain_runs` (null); `digest_id → digests` (null) |
| Columns | `attempt_number int`, `kind text` (`search_results`, `candidates`, `evidence`, `verification_results`, `mutations`, `preflight`, `consolidation`, `adjudication_log`, `coverage`, `usage`, `errors`, `raw_payload`, `digest_input`, `digest_markdown`, `digest_json`, `review`), `relative_path text unique`, `sha256 text`, `bytes bigint`, `created_at`, `retention_class text CHECK IN (permanent, standard, diagnostic, debug)`, `expires_at timestamptz null`, `deleted_at timestamptz null` |
| Index | `(run_id)`, `(retention_class, expires_at)` |

### 11.13 `imports` and `schema_migrations`

- **`imports`** records each import:
  - `import_id`;
  - `source` (`shadow-state@<sha>`);
  - `source_kind`;
  - `started_at`, `finished_at`;
  - `counts jsonb`, `checksums jsonb`;
  - `status`.
- **`schema_migrations`** is maintained by the migration runner.

### 11.14 Deliberately not tables (yet)

Each of these waits for its first real use:
- **`provider_usage` aggregate rows.** `ProviderUsage` stays JSONB on `domain_runs` and
  `digests` (the compatibility summary). It is not normalised into rows. Granular usage
  and cost is a different table, below.

**Implemented, and not yet used by any command: `provider_calls`** (ADR-0032, migration
0002, `docs/operations/database.md`, "Provider-call telemetry"). It is **non-authoritative
operational telemetry**: one append-only row per actual external provider request, with
retries as further rows grouped by `logical_call_id`, and soft correlation columns
(`run_id`, `attempt_number`, `invocation_id`, `domain`, `stage`) and no foreign keys to
`runs`, `run_attempts` or `domain_runs`. It carries normalised usage fields plus the
provider's raw usage, and an `estimated_cost_usd` with the price snapshot it used. It never
determines Story state, run status, digest state, the version check or `ledger_version`, and
a failure to write it never fails a run. It is written on its own connection, never the
advisory-lock session. This document specifies none of its columns: ADR-0032 records the
decisions and migration 0002 holds the schema. No command creates the sink yet (that is CLI
wiring, step 5), so no run records telemetry today.
- **`source_coverage`.** It stays in `coverage.json` and the summary until a review needs
  coverage queries.
- **`candidates`, `search_results`, `evidence_packets`.** These stay files: diagnostic,
  large, and never read by code.
- **`market_observations`.** Structured data is out of scope.
- **Story merge/close tables.** Wait for M9B evidence (section 22).

---

## 12. Transaction boundaries

**Rule.** No durable Story/run transaction is held open across provider or model calls.
Canonical Story and run changes are committed only in the final, short completion
transaction.

T1-T5 are short, and opened only after all of that command's provider and model work
has finished. During a run, the database is touched only as described in section 10.4:
- the advisory-lock session (autocommit, no open transaction);
- one short read-only start-of-run snapshot;
- adjudication cache autocommit statements (T6).

No transaction or row lock is ever held across a Brave or OpenAI call.

| # | Operation | Must succeed or fail together | Today's mechanism |
|---|---|---|---|
| **T1** | **Daily COMPLETED commit** (the important one) | `runtime_state` CAS (`version`, `ledger_version`); upsert `runs` (status COMPLETED, ledger versions, summary) + insert `run_attempts`; insert `domain_runs`; upsert changed `stories`; insert new `story_milestones`/`story_sources`; insert `verified_developments` for all seven domain runs (with plans + applied ids); insert `digests` (`run_id` → this run); insert `artifacts` rows | staged ledger `os.replace` + `record.json` last + one Git commit/push with CAS |
| T2 | Daily BLOCKED / FAILED commit | CAS; upsert `runs` (BLOCKED/FAILED) + `run_attempts` + diagnostic `domain_runs` (with `preflight` and `collisions`, which `allow-distinct` reads) + `artifacts`; **no** story, verdict or digest rows | record + diagnostics in one Git commit; staged ledger discarded |
| T3 | Weekly commit (COMPLETED/FAILED) | CAS with `ledger_version` unchanged since start; `runs` + `run_attempts`; `digests` (if COMPLETED, `run_id` → this run); `artifacts` | hash checks + one Git commit |
| T4 | Abandon | CAS; `runs` status ABANDONED + resolution (insert if the day never ran) | record + commit |
| T5 | ALLOW_DISTINCT | CAS; insert `collision_decisions` (PK refuses a second) after verifying the fingerprint against the BLOCKED run's `domain_runs.collisions` | decision file + commit |
| T6 | Adjudication cache put | single-row upsert, autocommit | file write, committed later with the outcome |
| T7 | Import | the entire import into an empty database, plus the `imports` row | - |

**Inside T1, the order is:**
1. Files are written and fsynced to their final, attempt-scoped paths *before* the
   transaction opens.
2. The transaction inserts rows parent-first, as the table above lists, so every foreign
   key is satisfied without deferred constraints:
   1. the CAS on `runtime_state`;
   2. `runs`, then `run_attempts`, then `domain_runs`;
   3. stories, milestones and sources;
   4. `verified_developments`;
   5. `digests`;
   6. `artifacts`.
3. `COMMIT` is the durability point.

A crash before COMMIT leaves orphan files and no rows. A retry writes a new attempt
directory, and a sweep removes orphan directories (files with no `artifacts` row older
than N days). The "record written last" invariant becomes "COMMIT is last". The current
two-step window between promotion and record disappears.

**The per-domain `apply_plans` batch** keeps its in-memory all-or-nothing semantics
(`StoryLedger.atomic()` snapshot/restore). It is not a database transaction, exactly as
today it is a write to a *staged* file, not to durable state.

**The diff.** The commit writes the working copy's net change:
- changed and new stories, by `event_id`;
- milestones not present in the snapshot;
- sources not present.

Because the history is append-only, a milestone or source present in the snapshot but
missing from the working copy is impossible. The commit asserts this and aborts if it
happens.

---

## 13. Idempotency mapping

| Guarantee | Current mechanism | V2 mechanism |
|---|---|---|
| Completed window is a no-op with zero provider calls | `_refusal` reads `record.json` before the lazy provider factory is called | `SELECT status FROM runs WHERE run_id=$1` under the runtime lock, before the factory; same code order |
| Abandoned window is a no-op | `_refusal` | same query |
| Retried FAILED day starts clean | staged copy discarded; durable ledger untouched | working copy discarded; no story rows written by T2 |
| BLOCKED needs `--retry-blocked` | record status | `runs.status` |
| Later days wait on BLOCKED | `blocked_dailies(records)` | `SELECT … WHERE kind='daily' AND status='BLOCKED'` |
| Days in window order | `completed_dailies` with `run_date >= D` | `SELECT max(run_date) … status='COMPLETED'` |
| Weekly waits for seven settled days | record lookup per day | one query over seven run ids |
| Two concurrent runs never both commit | GitHub concurrency group + Git CAS on branch head | advisory lock (section 14) + `runtime_state.version` CAS |
| Same story not created twice | `DuplicateStoryError` on id | same + `stories` PK |
| Same source not added twice | `add_sources` dedup | same + unique `(event_id, dedupe_key)` |
| Digest appearance once per digest | `record_digest_appearance` | same (JSONB) / future PK `(event_id, digest_id)` |
| Collision decision once | file existence check | same check + PK |
| Same ambiguous pair never re-asked (same model/prompt) | cache file | cache row |
| Two plans for one candidate refused | `apply_plans` check | same (in memory) + `verified_developments` PK |
| Re-applying a verdict batch | not idempotent, never promised (M8 section 7) | unchanged: still guarded only by run status. Do not "fix" by upserting verdicts, which would hide a real double-run |

---

## 14. Concurrency and locking model

**Current assumptions:**
- one process at a time;
- serialisation by the GitHub Actions concurrency group `shadow-state`
  (`cancel-in-progress: false`), with at most one pending run;
- Git compare-and-swap at push as the backstop;
- `StoryLedger` has no locking ("Single-process use is assumed");
- ADR-0029 rejected a STARTED claim, because a crash would leave a stale lock.

**Risks on a VPS without a replacement:**

| Scenario | What would happen without a lock |
|---|---|
| Scheduled daily starts twice (timer + `Persistent=` catch-up, or a manual `systemctl start`) | systemd refuses to start a unit already active, so the same unit is safe, but a CLI invocation outside systemd is not; both would run the full pipeline (double spend), and the second commit would lose the CAS, *after* an hour of provider calls |
| Manual daily while the scheduled daily runs | Same as above; if the manual one targets a *different* date, both may pass refusals, both stage from the same version, one loses at commit |
| Daily and Weekly overlap | Weekly may read an older committed state (fine, it would `WAITING_ON_DAILY` or read the previous state) but its commit loses the CAS if the daily commits first, giving a spurious `FAILED_STATE_PERSISTENCE` |
| Two processes mutating one story | Cannot be partial (whole-snapshot working copies + CAS), but the loser's work is wasted; without CAS it would be a lost update |
| Same window requested twice | Both see "not completed" before either commits; both spend; one commits; the other loses CAS (or, if it committed after, would double-apply - the CAS prevents this) |

**Recommendation: the simplest model that keeps today's semantics.**

1. **One global advisory lock** for every state-changing command (`daily`, `weekly`,
   `abandon`, `allow-distinct`, `import`): `pg_try_advisory_lock(<constant key>)`.
   - Take it on a dedicated session **before** the refusal checks, and hold it until
     after COMMIT.
   - **The lock connection is not an open transaction.** It runs in autocommit mode.
     After `pg_try_advisory_lock` returns, it sits idle until the unlock, or until the
     process exits. Nothing else runs on it: the snapshot read, cache statements and
     the completion transaction use their own short-lived connection or connections.
   - It is session-scoped, so a crashed or killed process releases it when its
     connection drops. That removes ADR-0029's objection to a STARTED claim: there is
     no stale lock to clear.
   - Do not use transaction-level locks (`pg_advisory_xact_lock`). They would force a
     transaction open across provider calls.
2. **If the lock is busy, return at once** with a new no-op outcome (for example
   `BUSY`, with a distinct exit code), before any provider call. The alternative is to
   wait for a bounded time, which is how the Actions group behaves (section 21).
3. **Keep the CAS** on `runtime_state.version` in every commit as the backstop, exactly
   as Git CAS is the backstop today.
4. **Read-only commands** (`status`) take no lock.
5. **Keep systemd units serial.** Order the weekly timer after the daily, and rely on
   the lock rather than on timing.

Row-level locking, `SERIALIZABLE` isolation and queue tables are not needed: there is
one writer by construction. The commit transaction can be `READ COMMITTED` with the CAS
row update first (`SELECT … FOR UPDATE` on `runtime_state` gives the same effect).

---

## 15. Filesystem artefact strategy

**What stays on disk** (write-once, non-authoritative under the section 10.5 rule; losing
a file loses review detail, never state or a future decision):
- search results, candidates, evidence packets and consolidation detail;
- the adjudication log, coverage, usage, error files and preflight JSON;
- raw provider payloads (debug only);
- digest input packets and rendered Markdown;
- a copy of the digest JSON;
- review packets;
- import manifests and source snapshots;
- evaluation results, as today (`evals/results/`).

**Proposed layout** (a proposal only; nothing is created):

```text
/var/lib/dailydigest/                     owned by the dailydigest system user, 0750
  <mode>/                                 shadow | production (never shared)
    runs/<run_id>/attempt-<n>/<research_run_id>/   the existing per-domain files, unchanged names
    digests/daily/<date>/<digest_id>/              digest_input.json, daily_digest.json, daily_digest.md
    digests/weekly/<date>/<digest_id>/             weekly_input.json, weekly_digest.json, weekly_digest.md
    reviews/<run_id>/attempt-<n>/review.md
  imports/<import_id>/                    source tree snapshot (read-only) + reconciliation report
  tmp/                                    scratch; cleaned on start
```

`/var/lib` is the right place for a system service. If the runtime stays under the `pj`
user for simplicity, the same tree works under `/home/pj/services/dailydigest/data/`
(section 21). The attempt directory level is new. Today a retried FAILED day's run
directories already differ by `research_run_id`, so this only makes ownership explicit
and prevents a retry from colliding with an orphan.

**What PostgreSQL keeps per file** (`artifacts`):
- `run_id`, `attempt_number`, and the `research_run_id` and `digest_id` where they
  apply;
- `kind`;
- `relative_path` (relative to `<mode>/`, so the root can move);
- `sha256` and `bytes`;
- `created_at`;
- `retention_class` and `expires_at`.

**Retention classes** (the policy needs a decision; section 21):

| Class | Contents | Suggested |
|---|---|---|
| `permanent` | digest JSON + Markdown, review packets | keep |
| `standard` | verification results/evidence/mutations/preflight, consolidation, digest inputs | keep ≥ 1 year (small) |
| `diagnostic` | search results, candidates, coverage, usage, errors | 90-180 days |
| `debug` | raw payloads, FAILED attempts' extra files | 14-30 days |

A sweep job deletes expired files and stamps `deleted_at`. An integrity check compares
`sha256` with disk for a sample, and reports index rows with no file and files with no
row.

---

## 16. Migration and import strategy

**Source.**
- **The source is an explicit Git commit of `shadow-state`**, the end-of-M9B head (or
  whichever commit is chosen).
- The `main` ledger may also be imported, if the user wants a production database
  seeded from it. It is empty today.
- The importer never reads a live working checkout.

**Steps** (`python -m daily_digest.<importer>` later; not implemented now):

1. **Snapshot.**
   - `git archive <sha>` into `imports/<id>/source/` (read-only).
   - Record the commit SHA, the tree hash, and the sha256 of every file.
2. **Parse with the existing strict loaders**, never ad-hoc JSON:
   - `StoryLedger(path)`, which raises `LedgerCorruptionError` on any bad line or
     duplicate id;
   - `load_records`, where the `RunRecord` validator re-checks every window against its
     run id;
   - `load_decisions`;
   - `DirectoryAdjudicationCache` (`DuplicateAdjudication`);
   - for each COMPLETED daily, the latest attempt's `domain_runs` →
     `verification_results.jsonl` → `VerifiedEvent`, plus `ledger_mutations.jsonl` and
     the preflight files;
   - the digest JSON per COMPLETED run.
3. **Cross-validate before writing** (refuse the import on any failure):
   - **Ledger hash.** The latest COMPLETED record's `shadow_ledger_after` equals the
     sha256 of the ledger file. The chain of `shadow_ledger_before`/`after` across
     COMPLETED dailies in window order is continuous.
   - **Verdict links.** Every COMPLETED run's verdicts resolve through `story_for` and
     `produced_milestone` against the ledger. UPDATE/DUPLICATE targets exist, and every
     CREATE plan maps to exactly one story.
   - **Ids.** Story, milestone and candidate ids are globally unique, and every id
     matches its pattern.
   - **Releases.** Release identities are unique.
   - **Digests.** Every COMPLETED run's `digest_dir` holds exactly one digest whose JSON
     validates. That digest becomes the run's single `digests` row (`run_id` = that
     run). Digest files left by a non-COMPLETED attempt become `debug` artefacts only,
     never `digests` rows.
   - **References.** Every collision decision's run exists. No BLOCKED record lacks its
     collision pairs. Those pairs become `domain_runs.collisions`, which `allow-distinct`
     reads after cutover.
   - **Modes.** The canonical (main) and shadow ledgers stay separate (ADR-0031): each
     mode imports only into its own database.
4. **Write** in one transaction (T7) into an **empty** database (refuse if `stories` or
   `runs` is non-empty), preserving:
   - every id;
   - tuple order (`seq`);
   - every timestamp exactly;
   - each run's attempts and status;
   - `collision_decisions`, the cache, verdict rows, digest rows and artefact rows.

   Copy run, digest and review files into the artefact tree and index them with their
   checksums. Set `runtime_state.version` to the number of imported outcomes, counted in
   commit order, and `ledger_version` to the ordinal of the last imported outcome that
   changed the ledger (the last whose `shadow_ledger_after` differs from its
   `shadow_ledger_before`), which is the new definition of `ledger_version`. Imported
   runs have no counter before or after (`NULL`); their checksums stay in
   `imports.checksums`.
5. **Reconcile** (and persist a reconciliation report):
   - **Ledger byte-exact.** Re-export the PostgreSQL stories through the existing JSONL
     serialiser. The output must be **byte-identical** to the source ledger. The format
     is deterministic (sorted by id, `model_dump_json`), so this is a strong, cheap
     check, even though byte equality is not required for runtime equivalence.
   - **Counts.** Stories, milestones, sources, runs by status, attempts, domain runs,
     verdicts by decision, plans by action, decisions, cache rows, digests and
     artefacts must equal the source counts.
   - **Packets.** Re-assemble each COMPLETED day's `DailyDigestInput`, and each weekly's
     input, from PostgreSQL. Each must be model-equal to the stored
     `digest_input.json` / `weekly_input.json`.
   - **Records.** Each `RunRecord` rebuilt from PostgreSQL must be model-equal to the
     source `record.json`. Its `digest_dir` is resolved through `digests.run_id` and
     `artifacts`. The one exception is `base_commit`, which is mapped to a version; the
     mapping is listed in the report.
   - **Digest link.** `SELECT` must find exactly one `digests` row per COMPLETED run,
     and none for any other status.
   - **Authority.** With the imported artefact tree moved aside, every packet
     re-assembly above must still succeed, and give the same result (section 10.5).

> **Implemented** (`import-state`, `verify-import`; `docs/operations/database.md`, "Importing
> Git state into PostgreSQL"). Deliberate differences from the plan above: the source is a
> prepared clean checkout directory the operator makes (no `git archive` snapshot is taken, and
> the importer fetches nothing); the artefact files are indexed, not copied (the tree moves at
> cutover); the reconciliation runs **inside** the import transaction, so a mismatch rolls the
> import back; the Daily and Weekly input comparison assembles both sides from the same final
> state rather than replaying a historical ledger; and `version` counts attempts, abandonments
> and decisions, ordered by their recorded times (a deterministic bootstrap, not Git's commit
> order or any history). The source must be a clean checkout of one commit (state files equal to
> `git ls-tree HEAD`), `--dry-run` is the same transaction rolled back, and every built row is
> compared with the stored row. Provenance uses `story_for` and
> `produced_milestone` and refuses anything not exact. The real M9B state at `0886463` imported
> and reconciled. No cutover has been done.

**Repeatable and fail-safe.**
- The importer runs against a scratch database (`dropdb` / `createdb`).
- It is deterministic for one source commit.
- It never writes to its source.
- It refuses a non-empty target.
- A failure rolls back the whole transaction. The copied files are removed, or left
  orphaned for the sweep; the database holds nothing.

**Cutover** (later, decision-dependent):
1. Stop the Actions schedule.
2. Wait for the last commit.
3. Import that SHA.
4. Run the reconciliation.
5. Run one `status` on the VPS.
6. Enable the timers.

`shadow-state` is then frozen (never deleted, and never written again).

---

## 17. Equivalence-testing strategy

**What is required.** Logical equivalence: the same decisions, ids where preserved,
history, links, windows and outcomes. Byte-identical files are not required, except for
the JSONL re-export check, which is a cheap bonus.

**Test levels:**

1. **Backend contract tests.** Parametrise the existing ledger tests (`test_ledger_write`,
   `test_ledger_read`, `test_ledger_event_date`, `test_release_lifecycle`, the atomicity
   tests in `test_m8_regressions`) over the JSONL backend and the PostgreSQL-backed
   store, so every rule is proven unchanged.
2. **M8 scenario on both backends.** Run `evals/cases/e2e_week_v1.json` (replay,
   deterministic) once with the JSONL ledger and once with the PostgreSQL store. Every
   gate in groups A-E must report identical measurements. The id-normalised traces must
   be equal (M8 section 8 already normalises minted UUIDs):
   - consolidation groups and shortlists;
   - plans;
   - the final ledger export;
   - all nine Daily and three Weekly packets;
   - all twelve rendered Markdown documents.
3. **Shadow orchestrator suite on both stores.** Parametrise `test_shadow_orchestrator`,
   `test_collision_decisions`, `test_duplicate_adjudication` (cache) and
   `test_shadow_cli`: the replay providers already count calls.
4. **Import reconciliation** on a real `shadow-state` snapshot (section 16, step 5).
5. **Fault injection** on the PostgreSQL store only:
   - kill the process after the files are written and before COMMIT;
   - force a COMMIT failure;
   - force a CAS conflict;
   - drop the lock connection mid-run.

   Each time, assert that no partial rows exist, that the retry is clean, and that orphan
   files are swept.

**What must be equivalent:**

| Area | Equivalence expectation | How proven |
|---|---|---|
| Story identity | Ids preserved on import; new ids minted only by `new_*_id`; one story per release identity | L1, L2 (id-normalised), L4 |
| Create/update outcomes | Same plans → same CREATE/UPDATE/NONE effects; fill-only `event_date`; `last_material_update` never rewinds | L1, L2 gate B |
| Milestones/history | Same milestones in the same order with the same `recorded_at`, decision, release facts; append-only | L1, L2, L4 byte re-export |
| Verification results | Same verdict set per COMPLETED run, same fields (payload round-trip), same order-insensitive results | L2, L4 |
| Duplicate behaviour | Same consolidation/adjudication merges; cache hit iff same fingerprint+model+prompt; same call counts; same flagged/blocked preflight | L2 gate A/B, L3 cache tests |
| Report eligibility | Same eligible/excluded sets with reasons; no REJECT/STALE/DUPLICATE in reports | L2 gates C/D |
| Provenance | Item → story → milestone → verdict → source resolves identically; timestamp rule and `applied_milestone_id` agree on every milestone | L2 provenance gates, L4 |
| Daily inputs | `DailyDigestInput` model-equal per window | L2, L4 |
| Weekly inputs | `WeeklyDigestInput` model-equal; carry-forward from earlier weeks unchanged; FAILED attempts never read | L2, L3, L4 |
| Reporting behaviour | Same status (published/low-news), same writer-call decision, same validation outcome | L2 gates C/D, L3 |
| Run windows | Window from run id only; identical logical stamps on retry | L3 (`test_a_retry_hours_later…`) |
| COMPLETED | Only after digest validation; ledger, verdicts, digest and status visible atomically; exactly one `digests` row whose `run_id` is the run, and no `digests` row for FAILED, BLOCKED or ABANDONED runs | L3, L5 |
| Filesystem non-authority | Deleting or moving the whole artefact tree between runs changes no refusal, snapshot, matching, mutation, Daily or Weekly packet, or provenance result. Only review detail is lost. | L3, L4, L5 |
| Transaction discipline | While any replayed provider or model call is in progress, the run's sessions show no open transaction (`pg_stat_activity.xact_start IS NULL`; the lock session is `idle`, never `idle in transaction`). No Story or run row changes before the completion COMMIT; only cache rows may. | L5 (probe inside the replay provider) |
| ALREADY_COMPLETED | Zero search/model calls, zero writes, unchanged `runtime_state.version` | L3 (call counters) |
| Same-window replay | No second application; untracked reportable development not published twice | L3 |
| Failure atomicity | FAILED/BLOCKED leave stories, verdicts and digests untouched; retry applies once | L1 atomic tests, L3, L5 |
| Collision behaviour | REFUSE_HARD_ONLY in shadow; ALLOW_DISTINCT exactly one fingerprint, once; BLOCKED sequencing | L3 `test_collision_decisions`, `test_duplicate_adjudication` |

**Test infrastructure constraint.**
- The suite must stay free of external calls.
- PostgreSQL-backed tests need a local, disposable PostgreSQL. They should be marked
  (for example `postgres`), deselected by default like `integration`, and run where a
  server exists: locally, the VPS, or a CI service container (section 21).
- The default `pytest` run stays at 100% coverage without a database. This needs a
  coverage decision for the PostgreSQL module.

---

## 18. VPS runtime architecture (proposal only)

> **Prepared** (production foundation, ADR-0031 amendment): the runtime is under `pj` in
> `/home/pj/dailydigest/` (separate pinned checkout, `env/`, `artifacts/`, `backups/`), not under
> a `dailydigest` service user or `/var/lib`; PostgreSQL stays local-only with `dailydigest_prod`
> and three logins; the units are oneshot with no retry, timers in `Asia/Dubai` with
> `Persistent=true`, journald logging; a backup unit and scripts exist. The diagram below is the
> original proposal; `docs/operations/vps_production.md` is what is prepared, and
> `cutover.md` is how it is switched on. None of it is installed.

```text
GitHub ── source, PRs, CI (ruff, mypy, pytest) ── tags/releases
   │ git fetch + checkout <tag>   (pull only; the VPS never pushes code or state)
   ▼
Hostinger VPS (Ubuntu 24.04, 2 vCPU, 8 GB)
   /home/pj/projects/DailyDigest       development checkout (pj), dev DB or JSONL backend
   /home/pj/projects/DailyDigest-db    this V2 worktree (pj)
   /home/pj/services/dailydigest       stable runtime checkout, pinned tag  (proposal; or /opt/dailydigest)
       .venv/                          Python 3.12 venv, `pip install .` (non-editable)
   /etc/dailydigest/runtime.env        0600: OPENAI_API_KEY, BRAVE_SEARCH_API_KEY, DSN, CONFIG_DIR
   /var/lib/dailydigest/<mode>/...     artefacts (section 15)
   PostgreSQL 16 (local, unix socket only, no TCP listener)
       databases: dailydigest_shadow, dailydigest_production (later), dailydigest_dev, scratch per test/import
       roles: dailydigest_app (privilege role: DML only; no UPDATE/DELETE on history tables), dailydigest_migrate (DDL),
               one LOGIN role per environment that is a member of dailydigest_app
   systemd
       dailydigest-daily.service    Type=oneshot, User=dailydigest, EnvironmentFile=…, WorkingDirectory=checkout,
                                    ExecStart=.venv/bin/python -m daily_digest.shadow daily --store postgres …,
                                    TimeoutStartSec=4h (mirrors the 240-minute job timeout)
       dailydigest-daily.timer      OnCalendar=*-*-* 05:00:00 Asia/Dubai
       dailydigest-weekly.service / .timer   Sun 07:30 Asia/Dubai
       dailydigest-backup.service / .timer   nightly
       dailydigest-sweep.service / .timer    retention sweep, weekly
   journald                         stdout/stderr of every unit; logging.format json for parsing
```

**Notes:**
- **Checkout.** `code_version()` already falls back to `git rev-parse HEAD`, so a
  checkout (not a wheel-only install) keeps run records traceable to a commit. The
  config fingerprint covers `config/` and `prompts/` from the same checkout.
- **Development and runtime isolation:**
  - separate checkouts and separate databases;
  - a separate system user for the service;
  - the runtime only moves by an explicit `git checkout <tag>` and reinstall;
  - the development checkout's `.env` never holds production DSNs;
  - the store refuses a DSN whose database name does not match the mode, which is the
    PostgreSQL analogue of `check_isolation`.
- **Keeping the canonical-ledger guard meaningful.** Tests still run from the
  development checkout and never see a runtime DSN.
- **Timers.**
  - systemd 255 supports a timezone in `OnCalendar`.
  - `Persistent=true` would run a missed daily after a reboot. That is safe because the
    run date defaults to "today" and the window comes from the run id, but it is a
    policy choice (section 21).
  - Missed earlier days are never backfilled automatically, and once a later day has completed an
    earlier missing one is out of order and can only be abandoned (the missed-day rule,
    `docs/operations/vps_production.md`).
- **Memory.** A run's memory use is small: the whole ledger in memory plus seven
  domains' candidates. PostgreSQL needs only modest settings, for example:
  - `shared_buffers = 512MB-1GB`;
  - `effective_cache_size = 4GB`;
  - `max_connections = 20`.
- **Docker is not justified.** There is one Python service, one database and no
  multi-host need.
- **Notifications** (failure alerts) are M10 scope. On the VPS they would be an
  `OnFailure=` unit, and they are not part of this design.
- **M9B coexistence.** Until cutover, the VPS must not run a shadow against the same
  OpenAI and Brave keys on the same schedule without a deliberate decision. It would
  double spend, and would produce a second, diverging shadow ledger.

---

## 19. Backup and recovery

- **What must be backed up:**
  - PostgreSQL: stories, milestones, sources, runs, attempts, verdicts, decisions,
    digests, the cache and the index;
  - the `permanent` and `standard` artefact classes.

  Config and code are in Git.
- **PostgreSQL.**
  - A nightly `pg_dump -Fc` per database (MB-scale) to `/var/backups/dailydigest/`.
  - Keep 7 daily, 4 weekly and 12 monthly copies.
  - Copy each dump off the host, to a destination the user chooses.
  - WAL archiving / point-in-time recovery is unnecessary at one commit a day: the
    recovery point is the last nightly dump, plus the fact that a lost day can be rerun
    while no later day has completed.
- **Artefacts.** A nightly `rsync`/`tar` of `/var/lib/dailydigest/<mode>/` excluding
  `debug`, with the same off-host copy.
- **Consistency.**
  - Take the dump outside run hours: after the weekly, and away from 05:00 Asia/Dubai.
  - Alternatively, take the runtime advisory lock for the duration of the backup.
  - The artefact index plus checksums makes a restored pair checkable.
- **Hostinger VPS snapshots** are a coarse extra layer, not the primary backup: they
  are crash-consistent only, and stored with the same provider.
- **Restore drill** (before enabling timers, then quarterly):
  1. Restore into a scratch database.
  2. Run the reconciliation from section 16 (JSONL re-export, counts, packet
     re-assembly).
  3. Run `status`.
- **Optional audit export.** A nightly JSONL ledger export (the existing serialiser)
  could be kept as a backup artefact, giving the human-readable, diffable history
  `git log` provided. It is an export only: never read back, and never a second
  canonical store (section 21).

---

## 20. Decisions supported directly by current code

1. **The persistent unit is the story, with embedded history.**
   - Relational `stories` / `story_milestones` / `story_sources` is a faithful
     decomposition.
   - Matching needs no SQL: `shortlist_stories` takes the whole snapshot.
2. **No durable Story/run transaction is held open across provider or model calls.**
   - Load a snapshot in one short read, compute in memory, and commit canonical Story
     and run changes once, in the final short completion transaction. This is exactly
     the staged-ledger model ADR-0029 already uses.
   - During the run, the process may still hold the advisory-lock session (no open
     transaction), use the adjudication cache, and make short read-only queries
     (section 10.4).
3. **The completion commit is a single cross-object transaction:** ledger, verdicts,
   digest, record and version together. This mirrors the single Git commit.
4. **Verified developments of COMPLETED runs must be durable rows.** Weekly and
   provenance read them, and untracked report-eligible developments exist nowhere
   else.
5. **Only terminal run statuses are recorded.** There is no RUNNING status: the
   advisory lock is the "running" signal and dies with the process.
6. **Optimistic CAS replaces Git compare-and-swap.** Semantics are the same: a lost race
   commits nothing, and the winner's state stands.
7. **Text ids with pattern checks.** Every id is a prefixed string, and the shadow run
   ids are not UUIDs.
8. **`StoryStatus` is stored but treated as a legacy creation label.** Lifecycle is
   derived from milestones, as today.
9. **The adjudication cache stays a cache:** upsert, autocommit, and model + prompt hash
   checked on read.
10. **PostgreSQL is the only authority for future-run decisions; files are
    non-authoritative** (section 10.5). Diagnostics stay files, indexed by checksum, and
    code never reads them back. This requires two changes:
    - move the `mutation_preflight.json` "blocked" read to `domain_runs.preflight`;
    - move the `allow-distinct` pair lookup from `record.summary` to
      `domain_runs.collisions`.
11. **One run↔digest relationship:** `digests.run_id` (unique, not null). `RunRecord`
    holds a path, not a digest id, so nothing needs a reverse key.
12. **Isolation by database/DSN per mode** replaces path-based isolation.
13. **No ORM, no repository layer per entity.** One backend seam and one runtime store.

---

## 21. Decisions requiring user input

### 21.1 Resolved by ADR-0031

| Former question | Decision (ADR-0031) |
|---|---|
| An ADR authorising PostgreSQL and the VPS runtime | Approved, for operational reliability, transactional state and VPS-native execution, not for data volume |
| Merge timing relative to M9B | V2 work stays on `infra/v2-postgres-runtime`. Nothing merges to `main` until M9B closes and equivalence is shown. |
| Driver and migrations | psycopg 3; no ORM; ordered SQL migration files plus a small project-owned runner. The dependency itself is added only when implementation starts; ADR-0002 is amended. |
| One database per mode | `dailydigest_shadow` and `dailydigest_production`; development and scratch databases are isolated from both |
| Fate of the Git state after cutover | `shadow-state` is frozen as historical evidence, never a writable store. A JSONL export may be kept as a backup/audit artefact only. |
| FAILED/BLOCKED attempts' verdicts | Diagnostic filesystem artefacts, unless evidence later justifies relational storage |
| Digest JSON | Durable PostgreSQL state; Markdown stays a file |
| Runtime shape | A dedicated service account, a stable runtime checkout, systemd timers, journald, local PostgreSQL, `/var/lib/dailydigest` or an equivalent service-data path, off-host backups |

### 21.2 Still open

The original item numbers are kept, so earlier references stay valid. None of these
blocks the next implementation step (the seam refactor). Items 4, 7 and 8 must be
settled before the PostgreSQL store is finished. Items 11 and 13 wait for M9B evidence
(ADR-0031).

4. **Seed data:**
   - import the final M9B `shadow-state` commit as the V2 shadow database (recommended
     for continuity); or
   - start V2 empty; or
   - seed production from it.

   The canonical `main` ledger is empty.
7. **Lock-busy behaviour.** Refuse immediately with a `BUSY` outcome (recommended), or
   wait a bounded time, as the Actions concurrency group does.
8. **Cache keying. Resolved in the pre-freeze review (migration 0001):** the PostgreSQL
   cache is insert-only, keyed `(fingerprint, model, prompt_sha256)`.
   - **Why.** A hit already needs the same model and prompt, and Git history used to keep
     every overwritten decision; insert-only keeps them too, and the application role
     needs no `UPDATE`.
   - **Consequence.** After a model is switched away and back, the earlier decision is
     reused rather than asked again. This is the one place call counts can differ from the
     file layout, and the equivalence tests must account for it.
   - **Still to do.** The Postgres cache adapter, whose `get` must pass the model and prompt.
11. **Artefact retention periods** per class, and whether raw payloads are kept at all.
    This waits for M9B evidence.
12. **The exact runtime paths.** ADR-0031 fixes a dedicated service account and a stable
    checkout; the path is still open: `/home/pj/services/dailydigest` or
    `/opt/dailydigest`, with data in `/var/lib/dailydigest` or an equivalent.
13. **Timer policy** (waits for M9B evidence). `Persistent=true` (catch up after downtime) or not, and whether a
    weekly that returned `WAITING_ON_DAILY` gets an automatic later retry.
14. **The off-host backup destination**, and who holds its credentials.
15. **The logging format on the VPS.** `logging.format: json` is application
    configuration in `config/app.yaml` (currently `text`), so switching it is a
    config-file change, or a deployment-specific config directory via `CONFIG_DIR`.
16. **CI for PostgreSQL tests.** Use a GitHub Actions service container, or a local/VPS
    marker only. This affects the 100%-coverage rule.
    **Resolved:** a required CI job, `PostgreSQL 16 tests`, on a service container, with the
    100% rule enforced by `tests/postgres.coveragerc` (`vps_production.md`, "CI").
17. **Runtime login roles. Decided for migration 0001:** `dailydigest_app` is the
    cluster-wide privilege role holding the runtime grants (named literally in the
    migration, with no templating). Each environment logs in as its own LOGIN role that is
    a member of it, with `CONNECT` granted only on the matching database. Creating those
    roles and databases waits for the VPS work (`docs/operations/database.md`, "Roles").

---

## 22. Decisions that should wait for M9B evidence

- **Story status transitions.** Should stories ever move ACTIVE↔MONITORING↔CLOSED? M8
  says no consumer needs them, and M9B review may disagree. The schema supports either.
- **Story merge/close tooling.** M9A saw 3 of 27 stories as residual false duplicates.
  Whether operators need a reviewed "merge stories" operation (new ledger operation and
  tables) depends on M9B's duplicate rate.
- **Retention periods.** What M9B reviewers actually open (evidence? search results?)
  should set the `standard` / `diagnostic` periods.
- **Growth rate.**
  - The data so far covers the first two M9B days in the local snapshot:
    - stories created: 28 on 2026-09-29 and 8 on 2026-09-30;
    - UPDATEs: none;
    - verdicts: 64 and 61.
  - Whole-snapshot loading stays trivially cheap for years at this rate. Confirm this
    before adding any query-side optimisation.
- **Hard-collision frequency.** How often BLOCKED days happen decides whether an
  operator interface beyond the CLI is worth anything.
- **Usage-limit enforcement.** Waits for M10 "API usage limits". (Provider-call usage and
  cost *telemetry* no longer waits: ADR-0032 brings it forward, ahead of CLI and runtime
  wiring. Billing reconciliation, dashboards, budget alerts, retention of the telemetry
  and retiring the `ProviderUsage` aggregates still wait.)
- **Digest appearances.** Whether delivery (M10) records appearances on stories.
- **Run duration.** The daily's real runtime across 7-14 days sets `TimeoutStartSec` and
  the backup window.
- **Cutover point.** Whether V2 continues the M9B ledger, or restarts from a clean ledger
  after M9B findings change behaviour.

---

## 23. Recommended implementation sequence

Each step is a milestone-sized, reviewable change. Nothing merges to `main` until M9B
closes and equivalence has been demonstrated (ADR-0031).

1. **ADR-0031: V2 PostgreSQL-backed VPS runtime persistence. Done.**
   - It authorises the work.
   - It amends ADR-0002 (psycopg 3).
   - It records that ADR-0005 and ADR-0029 stay valid for V1/M9B, and are replaced for
     the V2 runtime only.
2. **Refactor seams with zero behaviour change** (JSONL / Git / local only). The full
   existing suite and the golden inputs must stay unchanged throughout. Steps:
   - `StoryLedger` delegates `_read` / `_write` to a `LedgerBackend` (JSONL default,
     plus memory);
   - `StateStore` plus the `records.py` I/O helpers plus `read_verified` become
     `RuntimeStore`, with the Git and Local implementations;
   - read the blocked status from the record or store, not from
     `mutation_preflight.json`;
   - add structured collision pairs;
   - assemble the Daily packet from the attempt's in-memory verdicts (section 10.5).
3. **Add PostgreSQL:**
   - the schema;
   - a numbered SQL migration runner;
   - the `PostgresRuntimeStore` (snapshot load, diff commit with CAS, advisory lock,
     cache);
   - the artefact index writer.

   Tests run behind a `postgres` marker.

   **Status.** The schema and runner are done (migration 0001). The `PostgresRuntimeStore`
   is done as the first runtime-storage slice, tested against `dailydigest_test`, and
   **not wired in**: the shadow CLI still selects the Git/local stores only, and no
   command runs against PostgreSQL yet. See `docs/operations/database.md`, "The PostgreSQL
   runtime store", for what it does and where it deliberately differs from this proposal.
4. **Provider-call telemetry** (ADR-0032). **Done as a library slice, not wired in.**
   - Non-authoritative operational telemetry: it never gates a run and never uses the
     advisory-lock connection.
   - One row per actual provider request, instrumented at the injected HTTP client
     boundary, with a price snapshot per call.
   - Migration 0002 (`provider_calls`, append-only), `config/pricing.yaml`, the telemetry
     package and `PostgresTelemetrySink`, and `live_providers(..., telemetry=)`, which the
     CLI wiring will use to pass a sink to the live providers.
   - It comes before step 5 so the first PostgreSQL-powered live runs already have
     per-call usage and cost history.
5. **CLI and runtime wiring.** Let the shadow CLI select the PostgreSQL store, and create
   a telemetry sink for `live_providers(..., telemetry=)` (opened per command, closed at its
   end). Not started.
6. **The equivalence harness.** Run levels 1-3 and 5 of section 17. M8's gates and the
   shadow suite must be identical on both stores.
7. **The importer and reconciliation** (section 16), run against a copy of
   `shadow-state` into a scratch database, repeatedly.
8. **VPS provisioning,** with timers disabled:
   - the user, directories, PostgreSQL roles and databases;
   - the runtime checkout and venv;
   - the environment file;
   - backup and restore drill.
9. **Dry runs on the VPS:**
   - a replay-provider daily and weekly on a scratch database;
   - then one manual live `--date` daily on a scratch shadow database (cost
     acknowledged).
10. **Cutover after M9B closes** (section 16):
    - stop the Actions schedule;
    - import the final SHA;
    - reconcile;
    - enable the timers;
    - watch the first week.
11. **M10 production** (delivery, notifications, usage-limit enforcement) builds on the
    `production` database. It is out of scope here.

---

## 24. Explicit non-goals

This analysis does not propose, and V2 runtime work should not introduce:
- **platforms:** Kubernetes, Docker (no concrete reason in the code);
- **orchestration and queues:** Airflow, Prefect, Celery, Redis, Kafka, distributed
  workers, microservices;
- **retrieval infrastructure:** vector databases, embeddings-based persistence or
  matching;
- **an ORM or entity repositories:** an ORM, a generic repository layer, or one store
  class per entity;
- **scope growth:** new intelligence domains, structured market data or a new
  provider architecture;
- **intelligence changes:** any change to extraction, consolidation, adjudication,
  verification, mutation planning, reporting, prompts or materiality;
- **weakened rules:** any weakening of the CREATE-collision preflight, ALLOW_DISTINCT,
  window or sequencing rules;
- **features that belong elsewhere:** delivery or notifications (M10), and dashboards or
  query interfaces (V2 backlog);
- **changes to M9B:** any change to the M9B workflow, schedule or `shadow-state` branch.

---

## Appendix A: Discrepancies between documentation and code

| Documentation says | Code / tests do | Treat as |
|---|---|---|
| `config/app.yaml` `shadow.first_window_hours`: "the first daily run reports the 24 hours before it; every later daily window starts where the last completed one ended" | `first_window_hours` is defined in `config/schema.py:240` and **read nowhere**; windows are fixed calendar days from the run id (`records.daily_window`), per ADR-0029's closeout revision | Code. The config comment is stale. |
| ADR-0008 and `collection/artifacts.py`: run artefacts are transient, "never canonical state" | `verification_results.jsonl` of every COMPLETED daily is the Weekly Digest's input (`orchestrator.py:581-582`), and `mutation_preflight.json` drives `BlockedRunError` | Code: verdict files are de facto reporting inputs in shadow operation. |
| `docs/architecture.md` 6.1: `DigestRecord` "the stories it carried" is the reporting output record | `DigestRecord` exists only inside the digest JSON artefact; nothing persists or reads it as a record | Code (artefact-only). |
| `docs/architecture.md` 6.6: `add_sources` keeps the "earliest copy" | Keeps the copy *already stored* (first inserted), not the minimum `retrieved_at` | Code; equivalent in practice, since ingestion is chronological. |
| ADR-0029 section 3: "the record is written last, after everything it points at" | `review.md` and `record.json` are written after promotion, but the durability point is the Git commit; with `LocalStateStore` there is no atomicity between promotion and record | Code (the guarantee holds only with the Git store). |
| `ledger/store.py` and architecture 6.2: `StoryStatus` transitions | Production never changes status after creation; `search()` is unused in production | Code. |
| ADR-0002: "Runtime dependencies are limited to three" | ADR-0007 already raised it to four by adding `httpx`. `pyproject.toml` lists four (`httpx`, `pydantic`, `pydantic-settings`, `pyyaml`). | Consistent across ADRs, but ADR-0002's own sentence was stale. It is amended by ADR-0031, which authorises a fifth (`psycopg` 3) when V2 implementation adds it. |
| `models.enums.RunStatus` vs `shadow.records.RunStatus` | Two different enums with the same name (research run vs shadow run) | Code; name them distinctly in the schema (`domain_runs` has no status; `runs.status` is the shadow vocabulary). |

## Appendix B: Main modules inspected

- **Ledger:** `ledger/store.py`, `ledger/errors.py`, `ledger/releases.py` (via the
  assemblers).
- **Models:** `models/story.py`, `models/events.py`, `models/identifiers.py`,
  `models/common.py`, `models/enums.py`, `models/operations.py`,
  `models/verification.py`, `models/digest.py`, `models/weekly.py`,
  `models/release.py`.
- **Verification:** `verification/mutations.py`, `verification/preflight.py`,
  `verification/adjudication.py`, `verification/artifacts.py`,
  `verification/smoke.py`.
- **Collection and extraction artefacts:** `collection/artifacts.py`,
  `collection/runner.py`, `extraction/artifacts.py`.
- **Reporting:** `reporting/daily.py`, `reporting/weekly.py`, `reporting/assembler.py`,
  `reporting/weekly_assembler.py`, `reporting/artifacts.py`.
- **Shadow:** `shadow/orchestrator.py`, `shadow/pipeline.py`, `shadow/records.py`,
  `shadow/gitstate.py`, `shadow/providers.py`, `shadow/__main__.py`.
- **E2E harness:** `e2e/harness.py`, `e2e/gates.py`.
- **Configuration:** `config/settings.py`, `config/app.yaml`.
- **Workflows:** `.github/workflows/shadow.yml`, `.github/workflows/ci.yml`,
  `.gitignore`, `pyproject.toml`.
- **Tests:**
  - `tests/conftest.py` (the canonical-ledger guard);
  - `test_ledger_write`, `test_m8_regressions` (atomicity);
  - `test_mutation_preflight`, `test_collision_decisions`;
  - `test_duplicate_adjudication`;
  - `test_shadow_state`, `test_shadow_orchestrator`, `test_shadow_cli`;
  - `test_e2e_failures`.
- **Documents:**
  - `CLAUDE.md`;
  - `docs/BUILD_BRIEF.md` (sections 1, 9, 10, 18);
  - `docs/architecture.md` (section 6);
  - ADR-0005, ADR-0029, ADR-0030 (and ADR-0002, ADR-0008, ADR-0013, ADR-0019,
    ADR-0024 to ADR-0028 as referenced);
  - the M8 and M9A evaluations;
  - `docs/operations/shadow_runbook.md`.
- **Data:**
  - a read-only `git ls-tree` / `git show` of the local `origin/shadow-state` ref at
    `198a0dc`: 2 COMPLETED dailies, 36 stories, 299 files, 4.3 MiB;
  - nothing was fetched or modified.
