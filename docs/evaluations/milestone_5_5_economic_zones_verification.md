# Milestone 5.5 - Economic Zones & Industrial Cities verification baseline

> **Superseded in part (ADR-0026).** MONITOR may now be report-eligible. This domain's verification was re-run against the changed shared prompt; the current labels, results and adjudication are in [`milestone_6_monitor_semantics.md`](milestone_6_monitor_semantics.md).

**Status: every gate passed on the first run.** No calibration round was used. Raw output
is in the gitignored `evals/results/`; this page is the record. The verifier prompt is
shared, so compare any later verifier, prompt or materiality change against this page
*and* every other domain's baseline.

## Configuration

| | |
|---|---|
| Model | `gpt-6-sol`, reasoning effort `high`, through the shared `OpenAIProvider` |
| Verifier | the shared `CandidateVerifier` and the shared `prompts/verification.md` (unchanged) |
| Guidance | `materiality.yaml` `ECONOMIC_ZONES_INDUSTRIAL_CITIES`, including the source hierarchy |
| Shortlist | the shared entity key with competitors first and economic zones second (ADR-0020), plus the corridor key; limit 5 |
| Fixture | `evals/cases/economic_zones_verification_v1.jsonl`: 18 cases over one shared 9-story zone ledger |
| Labelling | committed in `7c91345`, before any live call |
| Harness | `python -m daily_digest.verification.evaluate --domain ECONOMIC_ZONES_INDUSTRIAL_CITIES` |
| Run | 2026-09-24 15:13 UTC, one gated run, exit code 0 |

The 9 stories are:
1. an EV assembly plant at King Abdullah Economic City;
2. Dubai Industrial City's three-phase expansion (phase one released);
3. SILZ phase-one construction;
4. an aluminium rolling mill at SOHAR Freezone (mechanically complete);
5. a steel pipe plant at KEZAD;
6. RAKEZ Al Hamra phase two;
7. a distribution centre at Dubai South;
8. Jafza Logistics Park phase one;
9. a float-glass plant at KEZAD.

The candidates name several zones differently from the stories:
- "Riyadh Special Integrated Logistics Zone" for SILZ;
- "Sohar Free Zone" for SOHAR Freezone;
- "Khalifa Economic Zones Abu Dhabi" for KEZAD;
- "Jebel Ali Free Zone" for Jafza.

Every expected match is shortlisted under the zone key. A test pins that ezv-03 shares an
entity *only* through the zone alias.

## Results

| Gate | Threshold | Result | Passed |
|---|---|---|---|
| Schema reliability | 100% | 100% (18/18) | yes |
| Decision accuracy | ≥ 90% | 100% (18/18) | yes |
| Historical match accuracy | ≥ 90% | 100% (18/18) | yes |
| Event-date accuracy (where measurable) | ≥ 90% | 100% (14/14) | yes |
| Invented dates | = 0 | 0 (4 undated cases, 4 returned null) | yes |
| Report eligibility | ≥ 90% | 100% (18/18) | yes |
| Tracking | ≥ 90% | 100% (18/18) | yes |
| False-positive matches (reported) | - | **0** | |

There were no semantic contradictions and no repair attempts.

**Usage:**
- 18 Sol calls;
- 58,422 input tokens (6,772 cached);
- 7,512 output tokens, 4,040 of them reasoning;
- 8.3 s average per case, 150.0 s in total.

Mutation plans were produced (CREATE, UPDATE, NONE) and not applied.

## Historical matching

The traps below all put a related story in front of the verifier through a shared entity.
Every one was ruled out correctly:

| Case | Trap | Outcome |
|---|---|---|
| ezv-10 | same zone (KEZAD), different tenant; two KEZAD stories shortlisted | NEW, no match |
| ezv-11 | same tenant (Nordwind), different zone (RAKEZ vs KAEC) | NEW, no match |
| ezv-12 | same operator (DP World), different project (Berbera vs Jafza) | NEW, no match |
| ezv-13 | Jafza alias pair, but a different, completed facility | NEW, reportable, not trackable |
| ezv-14 | SOHAR operator shared with a tenant story; a study is not a commitment | MONITOR, trackable, not reportable |
| ezv-16 | two KEZAD tenant stories shortlisted; only the tenant decides | UPDATE to the float-glass plant, not the pipe plant |
| ezv-18 | tenant expansion inside RAKEZ vs RAKEZ's own zone expansion | NEW, no match |
| ezv-06 | an old KAEC opening republished, with a KAEC tenant story in front | STALE, dated 2015 |

Zone identity is a reason to compare, never a match. Zone identity alone never produced a
match.

ezv-17 tested the source hierarchy. A secondary outlet reported a $3bn plant signed on
9 September. The tenant's own page said $300m, 7 September, and called the report
incorrect. The verifier took the first-party date.

## Live smoke test

`python -m daily_digest.verification.smoke --domain ECONOMIC_ZONES_INDUSTRIAL_CITIES
--max-candidates 8`, plans only, 2026-09-24 15:15 UTC. It ran six queries:
- three zone queries: KEZAD, Jafza, Duqm;
- two themes: zone expansion, factory investment;
- the WAM sweep.

| | |
|---|---|
| Raw results / unique pages | 10 / 10 (no repeated canonical URL) |
| Luna candidates | 3 |
| Consolidated groups | 2 (two outlets' Orbitworks KEZAD satellite-production copies grouped) |
| Verifier decisions | NEW 1, STALE 1 (UPDATE, DUPLICATE, MONITOR, REJECT 0) |
| Reportable / trackable | 1 / 0 |
| Mutation plans | 2 × NONE |
| CREATE collisions blocked | 0 (preflight clear; no CREATE in the batch) |
| Errors | 0 |
| Searches | 6 discovery + 5 evidence (Brave) |
| Luna | 10 calls, 28,648 in / 1,806 out tokens, 41.0 s |
| Sol | 2 calls, 7,809 in / 1,431 out (852 reasoning), 28.1 s |
| Wall time | 76 s |

What the live run showed:
- **Orbitworks (STALE).** Two UAE space-strategy articles mentioned a satellite maker's
  production at its KEZAD facility. The evidence dated the facility's opening to
  November 2025, and September 2026 coverage showed no new milestone. Consolidation grouped
  both copies, so this took one Sol call, not two.
- **GalvaHub (NEW, reportable, not trackable).** A hot-dip galvanising plant began
  operating at Metal Park in KEZAD. Operations had begun, and no further phases were
  identified.

The canonical `state/story_ledger.jsonl` was checked by hash before and after and is
unchanged. `mutation_preflight.json` reported `clear`.

## Within-run duplicates and the CREATE preflight

The M5.4.1 layers stay active and unchanged in principle.

One general tightening was made to consolidation during this milestone. A deterministic
test showed one tenant's two different RAKEZ projects (a battery-pack plant and a
spare-parts warehouse) merging. The cause was the words "Ras Al Khaimah", which spell out
the shared zone and were counted as further shared evidence.

The words of a shared identity's canonical name are now excluded from the shared-word
count. This only removes evidence, so it can only keep pairs apart. The frozen
`within_run_consolidation_v1` fixture still scores 24/24 with zero false merges, scored
under the production key with zones included. The rule that a two-sided exclusive
headline name keeps a pair apart is untouched.

New deterministic tests:
- several outlets on one zone launch, including aliases, form one group;
- first-party and wire coverage of one factory, across the KEZAD / Khalifa Economic Zones
  Abu Dhabi alias, form one group, with the zone's own page as the representative;
- same zone with different tenants, and same tenant with different projects, stay apart;
- a zone expansion and a tenant investment on its land stay apart;
- three conservative-miss copies of one factory investment, all NEW and trackable, are
  refused whole by the preflight. The ledger file is never created, and the result is the
  same in every order;
- three independent CREATEs (two tenants in one zone, a zone launch elsewhere) pass the
  preflight and are all written.

**Shadow finding: an unconfigured tenant under two names.** Exa's results contained the
SABIC Agri-Nutrients Jubail FID twice, as "Sabic Agri-Nutrients" and "SABIC AN". The shadow
harness verifies without consolidation, so both copies were judged NEW and trackable.

A deterministic reconstruction shows how the production path would treat this:
- if both copies name the same zone string, consolidation groups them and the preflight
  would refuse them;
- if the only link is the tenant written two ways, neither layer fires, and two CREATEs
  could be written.

This follows from the ADR-0019 design, which requires a shared canonical identity, and is
recorded as a known limitation rather than tuned. Company aliases are out of scope; there
is no tenant database.

## Other domains

No shared prompt, materiality or verifier change was made, so no other domain was re-run.
Deterministic regressions pin that the zone registry moved nothing, for each of Shipping,
Government & Regulation, Competitors & Infrastructure and Trade Corridors:
- the verification-fixture shortlist is identical with and without the zone key;
- the verification queries are identical with and without zones;
- the query set is identical with and without zones.

The Shipping golden inputs are untouched. Trade Corridors remains
**IMPLEMENTED - CLOSURE DEFERRED** at its 89% report-eligibility result.

## Known limitations

- **The fixture is clean.** 18/18 on every gate means the guidance and identity handling
  are coherent. It is not a claim that live judgement is perfect; the Trade Corridors misses
  were on thinner, more ambiguous evidence than any case here.
- **The live smoke was small.** 10 pages and 2 verified developments; the week's zone
  news was thin on the six smoke queries.
- **Unlisted tenant aliases** can still escape both duplicate layers. Listed ones no
  longer can (see the closeout below).
- **The 30-query set sits exactly at the run cap.** A new zone or theme would trim a theme.

## Closeout: tenant lifecycle continuity and known aliases

**Status: M5.5 can close.** All ten closeout acceptance points hold. The extraction,
routing and verification gates above are unchanged and still passing:
- no prompt, taxonomy, materiality or verifier change was made;
- a test pins every frozen shortlist identical with the aliases.

### What was added
- **`config/entity_aliases.yaml`** (ADR-0020 amendment). This is an explicit, evidenced
  list of companies known under several names, not a company database.
  - It starts with one group: SABIC Agri-Nutrients Company = SABIC Agri-Nutrients =
    SABIC AN. The company's own 2023 annual report is cited as evidence.
  - `ambiguous_names` (SABIC, AN) can never resolve.
  - Matching is exact only.
  - The group folds into the shortlist, consolidation and preflight keys.
- **Two consolidation tightenings** (ADR-0019), both found by the new tests as real false
  merges:
  - one tenant's battery-cell and recycling plants announced in one zone on one day
    merged on "build, plant";
  - "Gulf Cables" and "Gulf Cables & Wires" merged on name words.

  Both now stay apart. The frozen consolidation fixture still scores **24/24 with zero
  false merges**. A first attempt that also excluded all unshared-name words split two
  labelled true merges (evt-05 and the Fujairah case) and was withdrawn.

### Deterministic proof (`tests/test_tenant_lifecycle.py`)
One tenant project runs through the real shortlist, `plan_for`, `apply_plans`, preflight
and a `tmp_path` ledger. Stages are named under the full name, "Levant Battery" and
"LBMC", and extracted under three different types:
- announcement → CREATE;
- construction start, completion, production start and later expansion → 4 UPDATEs to the
  same `event_id`.

At the end the ledger holds 3 stories, and the other two (a recycling plant in the same
zone, a cathode plant in another zone) are untouched. The history reconstructs the project
without any new field:

| Question for M6/M7 | Where it is |
|---|---|
| What was announced | `canonical_title`, `event_date`, first milestone (`NEW`) |
| Latest known stage | last milestone's description and date; `current_summary` |
| Sequence of milestones | `milestones` in order: occurred-on dates, descriptions, decisions, source URLs |

**Alias regressions (all pass):**
- SABIC Agri-Nutrients ↔ SABIC AN ↔ SABIC Agri-Nutrients Company;
- full legal name ↔ short name;
- "SABIC" does not resolve;
- "Levant Battery Trading" and "Gulf Cables & Wires" do not match;
- names that are not listed keep exactly their previous keys;
- a story opened as "SABIC Agri-Nutrients" is shortlisted with `SHARED_ENTITY` for
  "SABIC AN", and only with the alias.

**The M5.5 shadow shape is now caught within a run.** Two SABIC FID copies under the two
names, with no zone, behave differently before and after the alias:

| | Groups | Preflight collisions | CREATEs written |
|---|---|---|---|
| Before | 2 | 0 | 2 |
| After | 1 | 1 (the batch is refused if they are kept apart) | 0 |

**Same tenant, different project:**
- across runs, each project gets its own story;
- within one run on one day, consolidation keeps the two apart. The preflight refuses the
  batch for review; that is its designed broadness, and it merges nothing.

### Live check (`evals/cases/economic_zones_tenant_lifecycle_v1.jsonl`)
Labelled and committed before the run, scored by the unchanged harness
(`verification.evaluate --fixture`), `gpt-6-sol` high, 2026-09-24 16:03 UTC. The fixture
has 7 cases over a story pool that grows stage by stage. From completion on, the same
tenant's recycling-plant story ranks *above* the project story in the shortlist, so only
the verifier's reading of the project decides.

| Gate | Result |
|---|---|
| Decision / historical match | 100% (7/7) / 100% (7/7) |
| Event date | 100% (6/6) |
| Report eligibility / tracking | 100% (7/7) / 100% (7/7) |
| False-positive matches | 0 |
| Invented dates | NOT_MEASURABLE (no undated-but-scored case) |

Per case:
- construction start, completion, production start and later expansion: each an UPDATE to
  the project story;
- recycling plant (same tenant, same zone): NEW;
- cathode plant (same tenant, SOHAR Freezone): NEW;
- SABIC AN coverage: DUPLICATE of the story opened under "SABIC Agri-Nutrients".

Usage: 7 calls, 21,726 input and 3,051 output tokens, 74 s.

### Taxonomy
It is unchanged. `TENANT_INVESTMENT` plus milestones represents the lifecycle, and stage
drift in extraction (completion as `ZONE_INFRASTRUCTURE_MILESTONE`, production as
`ZONE_OPERATIONS_START`) does not break continuity, because the tenant links the stage.

No `TENANT_CONSTRUCTION_START`, `TENANT_COMPLETION` or `TENANT_OPERATIONS_START` was added.

### Unchanged
- Shipping golden files, the canonical ledger (empty, untouched) and every other domain's
  frozen shortlists and query sets.
- Trade Corridors remains IMPLEMENTED - CLOSURE DEFERRED.

