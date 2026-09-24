# Milestone 5.4.1: within-run duplicate protection

A cross-domain pipeline correctness milestone, not a new domain. Design and rationale:
[ADR-0019](../decisions/0019-within-run-duplicate-protection.md) and
`docs/architecture.md` §9.7.

**Status: complete.** All of the closure conditions set for this milestone are met (see
"Write-path guard" and "Quality checks").

**Status of Milestone 5.4 is unchanged:** Trade Corridors is IMPLEMENTED - CLOSURE
DEFERRED, with report eligibility at 16/18 = 89%. No Milestone 5.4 fixture, label, gate
or adjudication was touched, and no domain was recalibrated.

## The problem, as observed live

| Run | Search results | Candidates | Same development | Verified | NEW | `should_track` | CREATE plans for it |
|---|---|---|---|---|---|---|---|
| M5.3 smoke (Competitors) | 12 | 6 | 5 (Fujairah-ICAD rail) | 6 | 6 | 0 of the 5 | 0 |
| M5.4 smoke (Trade Corridors) | 47 | 20 | 20 (Fujairah-ICAD rail) | 10 | 10 | 2 | **2** |

Applied to a ledger, the M5.4 run would have opened two canonical stories for one rail
service.

## What was built

```text
Brave results (all kept in results.jsonl)
  -> canonical-URL dedup      one Luna call per page; repeats kept as duplicate_origins
  -> Luna extraction
  -> within-run consolidation deterministic, conservative, complete-linkage
  -> one representative per group, carrying up to 5 members' sources
  -> historical shortlist     unchanged
  -> evidence                 unchanged code, once per group
  -> Sol                      once per group
  -> plan_for                 once per group, then check_group_plans before anything applies
```

The representative is chosen by, in order:
1. the strongest source tier (first-party or official first);
2. a known occurrence date;
3. more entities;
4. extraction order.

## Frozen grouping fixture

`evals/cases/within_run_consolidation_v1.jsonl` has 24 scenarios. They were labelled and
committed (`e7426a3`) before any implementation. No model is involved in scoring; the
scorer is `tests/test_within_run_consolidation.py`, which runs in CI.

| Gate | Target | Result |
|---|---|---|
| Canonical-URL duplicate detection (6 scenarios) | 100% | **6/6** |
| Expected event groupings (8 positive scenarios) | 100% | **8/8** |
| False merges (10 trap scenarios, plus the positives' separate groups) | 0 | **0** |
| Deterministic output and order (repeated runs) | 100% | **24/24** |
| Representative matches the label | 100% | **every group** |

### URL scenarios

| Case | Expected |
|---|---|
| url-01 same URL from two queries | 1 page (both query ids kept) + 1 other |
| url-02 `utm_*` and `gclid` variants | 1 page |
| url-03 fragment and trailing slash | 1 page |
| url-04 scheme and host case | 1 page |
| url-05 `?id=101` vs `?id=102` (+ a `utm_campaign` variant of 101) | 2 pages; the query string is kept |
| url-06 two paths on one host, and a `www.` / bare-host variant | 3 pages. Kept apart deliberately: `www.` is not stripped |

### Positive event scenarios (representative first)

| Case | Shape | Groups |
|---|---|---|
| evt-01 | first-party newsroom + aggregator, entity spellings differ (ICAD vs Industrial City of Abu Dhabi) | [official, wire] |
| evt-02 | competitor alias (AD Ports Group / Abu Dhabi Ports), paraphrased headlines | [canonical, alias] |
| evt-03 | corridor acronym (TITR / Middle Corridor) | [acronym, full] |
| evt-04 | same service, different headlines | [a, b] |
| evt-05 | one undated, one dated | [dated, undated] |
| evt-06 | carrier alias (Maersk / A.P. Moller-Maersk) | [short, long] |
| evt-07 | authority alias (ZATCA / Zakat, Tax and Customs Authority), official + press | [official, press] |
| evt-08 | the M5.4 shape: four launch copies + one typed `CORRIDOR_CAPACITY_CHANGE` | [c1, c2, c3, c4], [c5]. The event-type split is recorded as a disagreement |

### Trap scenarios, and the rules that keep each pair apart

The rules are numbered as in `verification/consolidation.py`:
1. event type;
2. dates;
3. countries;
4. shared identity;
5. two-sided exclusive entity;
6. two-sided exclusive headline name;
7. shared evidence.

| Case | Rules that fire |
|---|---|
| neg-01 same company, different terminal (APM Terminals: Maasvlakte II / Moín) | 3, 5, 6 |
| neg-02 same port, different operator (Khalifa Port: AD Ports / TIL) | 5, 6 |
| neg-03 same corridor, different milestone, same day | 1, 5 |
| neg-04 same corridor (by alias), different project | 3, 5, 6, 7 |
| neg-05 same operator, same day, two acquisitions | 3, 5, 6 |
| neg-06 same carrier and type, different geography | 3, 6 |
| neg-07 same country, unrelated projects | 4, 5, 6, 7 |
| neg-08 near-identical headline, different nodes (Fujairah-ICAD / Khalifa Port-Ruwais), same operators and date | 6 |
| neg-09 identical titles, event dates three months apart | 2 |
| neg-10 one authority, one day, two concessions | 5, 6 |

neg-08 and neg-09 are each stopped by a single rule, by construction: they are the cases
where every other signal agrees.

### What changed during implementation (labels unchanged)

These were adjustments to rules, never to labels. Each is recorded because it was made
after seeing a score:
- **Rule 7.** The first version demanded at least one shared word beyond the shared
  names even when three identities matched. evt-08's c3/c4 share both operators and the
  Fujairah Terminals asset, and nothing else outside those names. Rule 7 became a single
  total: shared identities plus shared distinctive words must reach 3. The requirement
  for one or two shared identities is unchanged.
- **Representative richness.** The plan listed summary length as a tie-break. On evt-06
  it would have picked the other candidate on a 10-character difference, which is noise,
  so richness is entity count only, before extraction order.
- **Names made of domain words.** After the live run, the gate analysis showed that
  "AD Ports Group" (all generic words) never counted as an exclusive entity, leaving
  neg-02 on rule 6 alone. The fix treats such a name by its plain words. The fixture
  still scores 24/24, and replaying the live run's candidates offline gives the same
  groups.

## Pipeline regression (offline, CI)

`tests/test_within_run_dedup_pipeline.py` drives `verification.smoke.main --domain
TRADE_CORRIDORS` with mocked transports that count every call. It uses the M5.4 shape:
two rail themes return three outlets' copies of one launch, one page twice (once with
tracking parameters), plus a commentary page.

| Measure | Result |
|---|---|
| Brave results → unique pages | 5 → 4 |
| Luna calls | 4 (one per page; the repeated page once) |
| Candidates → groups | 3 → 1 |
| Sol calls | 1 |
| Evidence searches | 2 (9 if each candidate had been verified alone) |
| Plans | 1 CREATE |
| Applied to a scratch ledger | 1 story, carrying all three outlets as sources |
| Artefacts | every query id and URL, including the tracked variant, in `consolidation.jsonl`; the repeat's origin in `candidates.jsonl` |

The same file checks that a broken plan invariant exits before anything is applied.

## Live Trade Corridors regression

`python -m daily_digest.verification.smoke --domain TRADE_CORRIDORS --max-candidates 10`
ran on 2026-09-24 at 11:37 UTC. It used the same command and query subset as the M5.4
smoke, two hours later, so the results differ. Plans only. The canonical ledger read 0
stories and was byte-identical before and after (md5 `d41d8cd9…`).

| Stage | M5.4 (09:19 UTC) | M5.4.1 (11:37 UTC) |
|---|---|---|
| Discovery searches | 6 | 6 |
| Search results | 47 | 47 |
| Unique canonical URLs | not measured | **41** (6 repeats) |
| Luna calls | 47 | **41** |
| Candidates | 20 (all Fujairah-ICAD) | 15 (14 Fujairah-ICAD, 1 MSC / Port of Kuryk) |
| Groups | - | **4**: 1 × 12 (Fujairah-ICAD), 3 × 1 |
| Verifications (Sol calls) | 10 (capped at 10) | **4** (none capped) |
| Evidence searches | 30 | **11** (45 without consolidation) |
| Decisions | 10 NEW | MONITOR (MSC/Kuryk), NEW × 3 (Fujairah-ICAD) |
| Plans | 2 CREATE + 8 NONE | 1 CREATE (MSC/Kuryk, MONITORING) + 3 NONE |
| CREATE plans for Fujairah-ICAD | **2** | **0** |
| Groups with more than one CREATE | - | 0 |
| Event-type disagreements / issues | - | 0 / 0 |
| Luna usage | 139,490 in (98,794 cached), 13,384 out, 179.1 s | 121,771 in (84,080 cached), 10,692 out, 170.9 s |
| Sol usage | 46,509 in, 8,106 out (5,199 reasoning), 106.9 s | 17,614 in, 2,667 out (1,557 reasoning), 40.9 s |
| Wall time | ~5 min | 3 min 42 s |

The Fujairah-ICAD group's representative is AD Ports Group's own newsroom page (TIER_1),
with a known date of 2026-09-20. It carried 5 sources and so issued 2 evidence searches.
Its 12 members came from both rail themes. **Every member is the Fujairah-ICAD launch,
so there were no false merges.**

**Two copies stayed separate: known conservative misses.**
- *"… linking Fujairah terminals with Abu Dhabi's industrial heartland"* lists "Abu
  Dhabi's industrial heartland" as an entity where the others name ICAD. Each side
  names a node the other never mentions (rule 5).
- *"… linking the UAE's East Coast maritime gateway with Abu Dhabi"* never names
  Fujairah or ICAD (rule 6).

Recognising either would need to know that a description denotes a named node. That is
language interpretation, not something the rules can do safely. Relaxing either rule is
what would let neg-08 (Fujairah-ICAD vs Khalifa Port-Ruwais) merge. So 14 copies reached
verification as **3 paths instead of 14**. In this run none of the 3 was judged
trackable. Had two been, two CREATEs would still have been possible (see limitations).

No money figures are given. `config/models.yaml` carries no prices, so the cost
estimate is 0, and raw usage is reported instead.

## Write-path guard: CREATE-collision preflight

The live run showed that consolidation's conservative misses can still reach the
ledger. The two unmerged Fujairah-ICAD copies each went to Sol. In that run none was
judged trackable, but had two been, two stories would have opened for one launch.

A preflight now runs inside `apply_plans` before any write. It is broader than
consolidation (ADR-0019), and on a possible duplicate it refuses the whole batch and
records why. Tests are in `tests/test_mutation_preflight.py` and in the pipeline file.

| Gate | Result |
|---|---|
| The three live Fujairah-ICAD paths, forced NEW + `should_track`: 3 CREATE plans | all 3 pairs collide; batch refused |
| Ledger after the refused batch (pre-populated with one story) | byte-identical |
| Mixed batch: the 3 colliding CREATEs + an unrelated CREATE + an UPDATE | refused whole; nothing written |
| Same event as 2 CREATEs | detected |
| Same event as 5 CREATEs (fixture evt-08, including the copy typed differently) | all 10 pairs detected |
| Every positive shape in the consolidation fixture, as CREATEs | 8/8 detected |
| Legitimate independent batches (ownership + unrelated concession; two corridors; one competitor, two assets; same type, different geography; two terminal projects the same day) | 5/5 pass; all 10 CREATEs applied as 10 stories |
| Consolidation fixture traps, as CREATE pairs | 9/10 pass. neg-08 (same operators and day, nodes only in the text) is refused for review. That is the intended direction: nothing distinguishes it from one launch reported twice |
| Every permutation of the batch and plan order | identical result |
| Two UPDATEs to one story in one run | still applied |
| End to end, `smoke.main --apply-to` with the three live paths | 3 developments, 3 Sol calls, 3 CREATE plans. `MUTATION PREFLIGHT (BLOCKED)`, exit 1, scratch directory empty, `mutation_preflight.json` shows `blocked` with 3 collisions |

The collision rule is in `verification/preflight.py`. After the first run, one
adjustment was made: country words no longer count as mentioning an entity, so a
border agency named after its country ("Kazakhstan State Revenue Committee") is not
"mentioned" by any story set in Kazakhstan. Before that change, neg-03 collided.
Consolidation, its fixture and every upstream stage are unchanged by this patch. No
new live run was needed; the regression is built from the live run's own candidates.

## Cross-domain regression

- `tests/golden/*` (Shipping's extraction and verification inputs, schema and queries)
  are unchanged. So are every prompt, `config/*.yaml` (event taxonomy, materiality,
  models, sources, corridors) and every existing `evals/cases/*` fixture: `git diff
  origin/main` over those paths is empty.
- Every existing test passes unchanged, including each domain's pipeline tests
  (`test_*_pipeline.py`) and the shortlist and alias tests. The shortlist's
  `_normalise` / `_date_gap` became the public `significant_words` / `date_gap` with
  identical bodies.
- Three `TestExtractAll` tests passed one URL twice to mean "two results". Under this
  milestone that is a duplicate, so they now use two distinct URLs, which keeps their
  intent.
- `TestCrossDomainRegression`, for a unique candidate in each of Shipping, Government &
  Regulation, Competitors & Infrastructure and Trade Corridors, checks two things:
  consolidation returns the same object, and the verifier input is byte-identical.
- Evaluation harnesses call `extract_one` and verify fixtures directly, so no frozen
  evaluation input moved. No domain was re-evaluated or recalibrated.

## Quality checks

- `ruff check .`, `ruff format --check .` and `mypy` (strict) are clean.
- `pytest`: 1260 passed, coverage 100%.
- No test makes a network call.
- The canonical ledger is unchanged, and the session fixture that guards it passed.
- `runs/` and `.venv/` are ignored, and no run artefact was committed.

## Known limitations

- **Consolidation recall is incomplete by design.** Descriptions of a node instead of
  its name, and copies that name different parts of one development, stay separate and
  are verified separately. When more than one is judged trackable, the preflight refuses
  the batch. A person resolves it; nothing resolves it automatically.
- **The preflight can refuse legitimate batches** (neg-08's shape). That costs a review,
  never a wrong write.
- **The preflight cannot catch copies that share no canonical identity**, for example
  two extractions that name entirely different parties for one event. Neither layer
  sees those as related.
- **Event-type splits are recorded, not merged.** In M5.4, 1 of 20 copies was typed
  `CORRIDOR_CAPACITY_CHANGE`. That copy would be verified separately.
- **The rules lean on extraction conventions**: sentence-case headlines, and entities
  listing operators then assets. A drift to title case would lower recall, not safety.
- **One live run.** Retrieval changes by the hour, and the fixture is synthetic.
- **The shadow tool (`verification/shadow.py`) is deliberately unchanged**, so its Brave
  vs Exa comparison stays like-for-like.
- **Corroborating sources travel on a CREATEd story** through the existing CREATE path.
  No ADD_SOURCES mutation was added, and ledger provenance was not redesigned.
