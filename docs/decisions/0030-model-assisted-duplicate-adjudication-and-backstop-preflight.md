# ADR-0030: A cheap model adjudicates the ambiguous duplicate tail; the CREATE-collision preflight becomes a backstop

- **Status:** Accepted
- **Date:** 2026-09-29
- **Milestone:** 9A (closeout)
- **Amends:** ADR-0019 (within-run duplicate protection), ADR-0029 (shadow operation)

## Context

ADR-0019 built two layers against one development opening two stories in one run:
- **deterministic consolidation**, precision-first, which merges only when its rules are
  sure;
- **a CREATE-collision preflight**, deliberately broader, which refuses the whole batch
  when two CREATEs *might* be one development and waits for a person.

That trade was right while every run was attended. M9A's live readiness showed it is
wrong for unattended daily operation:
- Both fixed-window attempts on 2026-09-27 were BLOCKED in Competitors & Infrastructure
  by genuine multi-outlet duplicates that consolidation kept apart:
  - L'IMAD's stake in AD Ports Group ("L'IMAD Holding Company" vs "L'imad");
  - TiL's selection for Dunkirk's second container terminal (three outlets, one French).
- The diagnostic reproduction showed the same split for cases A, B and C.
- ALLOW_DISTINCT (ADR-0029 6a) is the wrong tool for a genuine duplicate, so the only
  way through was abandoning the day, which discards every domain's work.

The product owner decided the system must run fully automatically:
- no human SAME_DEVELOPMENT workflow;
- a model is uncertain → never block the day on that alone;
- false duplicates are preferable to false merges;
- the expensive Sol call must come after consolidation, and a cheap model is called
  only for the small ambiguous tail.

## Decision

### 1. A duplicate-adjudication stage between consolidation and verification

```text
extract -> consolidate (deterministic, unchanged)
        -> find_ambiguous_pairs (deterministic)
        -> cheap model per ambiguous pair (cache first)
        -> SAME_DEVELOPMENT clusters merged (complete linkage)
        -> evidence -> Sol -> plans -> preflight backstop -> apply
```

`verification/adjudication.py`. `consolidation.py` itself is unchanged and still has no
model: ADR-0019's rules, fixture and guarantees stand.

**Which pairs reach the model.** A pair of *groups* is ambiguous when the preflight's own
plausibility rule (`preflight.possible_duplicate_reasons`, extracted unchanged from the
collision check) fires on their representatives, using the extractor's dates. So:
- a pair consolidation merged is already one group: **zero calls**;
- a pair the rule rejects (disjoint countries, dates more than a day apart, no shared
  canonical identity, an unrelated entity on both sides, too little shared evidence) is a
  different development: **zero calls**;
- indicator-release pairs are never adjudicated: their identity is exact configuration
  (ADR-0024).

**The question.** One narrow structured answer, `DuplicateAdjudicationOutcome`:
`verdict` ∈ {`SAME_DEVELOPMENT`, `DIFFERENT_DEVELOPMENT`, `UNCERTAIN`} and a short
`reason`. The prompt (`prompts/duplicate_adjudication.md`) shows both groups' extracted
material report by report: headline, summary, event type, entities, countries,
corridors, extracted date, publisher, title, URL and the search snippet (up to six
reports per side). It never asks about novelty, materiality, tracking or the ledger.

**The model.** Stage `duplicate_adjudication` in `config/models.yaml`: `gpt-6-luna`, no
reasoning effort, served by the existing `OpenAIProvider` (ADR-0013). No new provider,
router, embeddings, vector search, database or agent framework.

**Verdicts.**
- `SAME_DEVELOPMENT` merges the two groups. Merging is **complete-linkage**: a cluster
  joins another only if every pair across them was adjudicated SAME, so A~B and B~C never
  chain A into C. The merged group is rebuilt by consolidation's own `_build_group`: the
  same representative ranking, and the same five-source bundle, now led by each merged
  group's representative so every outlet stays attributed. Every member's queries and
  URLs stay in `consolidation.jsonl`, and absorbed members record
  `adjudicated SAME_DEVELOPMENT (dfp_…): <reason>`. One group then gets one shortlist,
  one evidence packet, one Sol call and at most one plan (`check_group_plans`,
  unchanged).
- `DIFFERENT_DEVELOPMENT` keeps the groups exactly as consolidated.
- `UNCERTAIN` keeps them apart, is flagged in `review.md`, and the run continues.
- **A failure is UNCERTAIN.** A malformed or refused answer (`ProviderResponseError`) or
  an empty reason is recorded as UNCERTAIN with its error, never cached and never merged.
  A failure of the account or service (quota, auth, exhausted retries) aborts the shadow
  run through the existing fail-fast wrapper (`FAILED_PROVIDER`), exactly as for every
  other stage.

**Cache.** A decision's fingerprint is `dfp_` + a hash of both sides' canonical page
URLs, built like `collision_fingerprint`: never an id, entity or word. In shadow
operation, decisions live in `duplicate_adjudications/<fp>.json` on the shadow branch,
committed with the run's outcome. A cached decision is reused only for the same model
and prompt hash; errors are never cached. The exact same pair of pages is never asked
twice.

**Recorded.** Each domain run writes `duplicate_adjudication.jsonl` (every pair: signals,
verdict, reason, cache hit, tokens, error) and adds the counts to
`consolidation_summary.json`. The run summary and `record.json` carry
`duplicate_adjudication` (ambiguous pairs, adjudicator calls, cache hits, SAME,
DIFFERENT, UNCERTAIN, errors, merged clusters, tokens), and usage by stage includes
`duplicate_adjudication`.

### 2. The CREATE-collision preflight becomes a backstop

The preflight rule is unchanged. What happens to its findings changes, and only for the
shadow/production path:
- `apply_plans(..., collision_policy=)`. The default, `REFUSE_ALL`, is ADR-0019 exactly:
  the smoke command, the M8 harness, evaluation and every existing caller are unchanged.
- The shadow `run_domain` passes `REFUSE_HARD_ONLY`. After deterministic consolidation
  and adjudication, a remaining possible duplicate is **applied as separate stories and
  reported**:
  - in `mutation_preflight.json` (`status: "flagged"`, `possible_duplicates`);
  - as `preflight: flagged` on the record's domain run;
  - under `summary.collision.possible_duplicates`;
  - in `review.md` under "Possible duplicate stories".

  `read_verified` refuses only `blocked`, so a flagged run is reportable.
- **Exactly one collision still blocks:** a *hard* collision
  (`preflight.is_hard_collision`), two CREATEs for one indicator release identity. That
  is an existing ledger invariant, not a judgement about duplication: one indicator and
  reference period is one story by definition (ADR-0024), and verification already
  refuses a second story beside an existing one. Opening two would corrupt the release
  history the Daily and Weekly Digests read. The BLOCKED procedure and ALLOW_DISTINCT
  (ADR-0029 6a) remain for it.

**The exact boundary.** A shadow daily stops on a duplicate question only when two
release stories for one indicator and period would be opened. It never stops because a
model was uncertain, and never because an ordinary pair *might* be one development.

## Consequences

- The genuine multi-outlet duplicates that blocked M9A are settled automatically when the
  model judges them SAME. When it does not, the day still completes, with two stories and
  a flag for M9B review.
- **Accepted risk: duplicate stories.** An UNCERTAIN or wrong-DIFFERENT pair becomes two
  stories, and possibly two Daily entries. That is the product owner's chosen failure
  direction, visible in every run's review.
- **Accepted risk: a model-judged merge.** A wrong SAME would hide a development behind
  another's verdict. It is bounded by:
  - the deterministic ambiguity gate;
  - complete linkage;
  - a prompt that treats related-but-distinct as DIFFERENT and uncertainty as UNCERTAIN;
  - the frozen trap cases (`evals/cases/duplicate_adjudication_v1.jsonl`);
  - every merge recorded with its reason and fingerprint.
- **Cost.** Zero model calls for everything deterministic code settles; one Luna call per
  ambiguous pair otherwise, before any Sol call; zero for a cached pair.
- **ADR-0019's "no model deciding sameness" alternative is reversed for the ambiguous
  tail only**, with the objections it raised answered: auditable (the reason,
  fingerprint and signals are recorded), reproducible for a repeated pair (cache), and
  bounded in cost (deterministic gate).
- A merged group's event type is its representative's; Sol verifies it on the group's
  behalf as before.
- Non-shadow callers keep ADR-0019 unchanged; the M8 harness and its gates are
  untouched.

## Alternatives considered

- **A human SAME_DEVELOPMENT decision** (the M9A section 15 proposal). It keeps a person
  in the daily loop, and blocks the day until one acts. Rejected by the product owner.
- **Loosen deterministic consolidation.** The same loosening that merges "L'IMAD" and
  "L'IMAD Holding Company" merges "Gulf Cables" and "Gulf Cables & Wires" (ADR-0019,
  M5.5 closeout). Rules cannot see what the text says.
- **Adjudicate every pair of groups.** O(n²) calls a day for pairs code already knows are
  different.
- **Adjudicate after verification.** It spends the Sol calls the merge was meant to save,
  and has to reconcile two verdicts on one development.
- **Keep blocking on UNCERTAIN.** It is the M9A failure mode under another name.
- **Merge on UNCERTAIN, or drop one side.** It is a silent false merge.
- **Embeddings or fuzzy clustering.** A threshold nobody can explain for any one merge
  (ADR-0019).
- **Use Sol.** It would be more expensive for a narrow classification; the design needs
  the cheap class.

## Amendment (V2 wiring): the one hard collision is not waivable

`BLOCKED_COLLISION` arises only for a hard collision (two stories for one indicator release
identity). ADR-0029 decision 6a let a reviewer ALLOW_DISTINCT any pair a BLOCKED run
reported, which for this pair contradicts "one release identity, one story" (ADR-0024). It no
longer can: `allow-distinct` refuses a hard pair before recording anything, and a retry
ignores an older decision on one. See the ADR-0029 amendment. Possible duplicates are
unaffected: they are adjudicated, merged or flagged, never blocked.
