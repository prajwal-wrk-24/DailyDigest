# Milestone 8 - Objective End-to-End System Validation

M8 answers one question: **does the complete V1 system behave correctly according to its
architecture and contracts when it runs across several consecutive days on one persistent
Story Ledger?** It validates machine and system correctness only. Subjective editorial
and executive-usefulness review is deliberately deferred to M9, on real shadow output
(ADR-0028).

Raw output is in the gitignored `evals/results/e2e/`; this page is the record.

## Verdict

- **Frozen replay baseline.** All 58 objective gates pass: 37 invariants and 21
  scenario expectations. It runs in CI's normal test suite, network-free, in under a
  second.
- **Live models on the same frozen scenario.** Search stayed frozen. **0 of 37
  invariants broke.** 14 expectation gates missed. Every miss is classified below, and
  none is a system defect.
- **Bounded live smoke** (real Brave, Luna, Sol, Daily and Weekly) succeeded.
- **Defects.** M8 found four implementation defects and fixed each with the smallest
  change that restores an already stated contract. It also found two defects in its own
  harness and fixture, corrected once and committed before the rerun.
- **Canonical Story Ledger:** byte-identical before and after every run.
- **M8 can close.** M9, Scheduled Shadow Operation + Human Product Review, is next.

## 1. The objective / subjective boundary

| M8 may fail on (objective) | M8 never fails on (M9's human review) |
|---|---|
| wrong decision flow, duplicate or merged stories, wrong historical match | a different valid story selected |
| lifecycle, alias, dedup, collision, atomicity, idempotency | digest length, tone, headline wording |
| ineligible, REJECT, STALE or DUPLICATE content in a report | a valid MAY-include item omitted for space |
| wrong section, Watchlist or Watch Ahead state, window leakage | how insightful "why it matters" is |
| unknown story, milestone or source reference; missing provenance | preferred prominence |
| invented number or date; macro period or issuer mismatch | |
| ledger change by a read-only step; partial write after a failure | |

M6 and M7's editorial gates (MUST_INCLUDE, SHOULD_OMIT) remain historical baselines.
They were not rerun or recalibrated. Hard structural limits (caps, word limits, status
language) stay enforced, because they are code contracts. No writer prompt was changed.

**Comparative wording (brief point 34) is a known limitation, not a gate.** Grounding
cannot see an unsupported comparative ("longer", "stronger"). The M7 prompt rule stays.
M9 reviewers check it.

## 2. The harness

`daily_digest.e2e` sits above every package, like `verification/smoke.py`. Nothing in the
product imports it, and it writes the ledger only through `apply_plans`. Tests enforce
both.

```text
frozen search results ─► CandidateExtractor.extract_all   real; model replayed or live
                      ─► consolidate                      real
                      ─► EvidenceGatherer                 real shortlist; frozen evidence
                      ─► CandidateVerifier                real; model replayed or live
                      ─► check_group_plans ─► preflight ─► apply_plans ─► ONE scratch ledger
                      ─► run artefacts                    real writers, scratch runs/
per day:  read_verified ─► assemble_daily_input ─► DailyDigestWriter ─► compose ─► render
per week: read_verified ─► assemble_weekly_input ─► WeeklyDigestWriter ─► compose ─► render
```

- **Frozen at the network boundary only:** search results, verification evidence and
  model answers. Every Python stage is the production code.
- **Story keys, not ids.** A replayed verdict names its matched story by key. The
  harness resolves the key to the id the mutation layer minted earlier in the run. So a
  story the real shortlist fails to offer fails verification exactly as in production.
- **Replayed writers** are a deterministic draft builder behind the same `ModelProvider`
  interface. It selects within the caps and words each item only from its own facts.
  Watch Ahead is written first, so developing-signal wording is always validated.
  Schema binding, validation and repair, composition and rendering are real.
- **The harness is the clock.** Each verdict is revalidated with the scenario's fixed
  Asia/Dubai run time before its plan is applied. Nothing else reads the wall clock.
- **Order.** Runs execute in time order on one ledger. Each Daily Digest is built when
  its window closes. The Weekly Digests are built at the end, from a ledger that already
  holds history recorded after their windows.

```bash
python -m daily_digest.e2e.evaluate                 # replay (also in the test suite)
python -m daily_digest.e2e.evaluate --models live   # frozen search, real models
```

On replay every gate must pass. With live models only the invariants must: an
expectation miss is classified by a person and never tuned away.

## 3. The frozen scenario (`evals/cases/e2e_week_v1.json`)

The scenario is synthetic. Official domains are real and media domains are `example-*`.
Real configured entities are used only where identity (aliases) is under test.

| Timeline (Asia/Dubai) | Runs |
|---|---|
| 14 Aug 2026 (history) | Ports, Macro |
| Sat 12 Sep (day 0, before the week) | Government, Zones, Macro |
| Sun 13 - Sat 19 Sep (days 1-7) | 24 runs, all seven domains, including one rerun and one refused batch |
| Sun 20 Sep (day 8, after the week) | Logistics |

| | |
|---|---|
| Runs / search results / candidates | 34 / 52 / 50 (one repeated page is not re-extracted) |
| Developments verified | 47: NEW 19, UPDATE 16, MONITOR 6, DUPLICATE 4, STALE 1, REJECT 1 |
| Plans | 24 CREATE, 16 UPDATE, 7 NONE (3 of the CREATEs belong to the refused batch) |
| Stories at the end | 22 (plus one reportable, untracked development) |
| Daily Digests | 9 (days 0-8): 8 published, 1 low-news |
| Weekly Digests | week 13-19 Sep (21 candidate stories), a quiet week (2), an empty week (0) |
| Windows | Daily: 24 h ending 07:00. Weekly: Sunday 00:00 to Sunday 00:00. Contract `[start, end)` |

Expectations are frozen beside the inputs:
- per development: its group, plan, story key and new status;
- per day: the section or exclusion reason of every development;
- per story: milestones in order, status, domain, event date, release stages and
  sources;
- per week: every bundle's section, lifecycle, carry-forward, developments,
  start-of-week and latest milestone, and the excluded stories;
- ledger counts after every run;
- alias probes.

The fixture, its expectations and the gates were committed (`9eae68e`) before any live
model run.

### Required cases and where they are

| Case (brief) | Scenario | Result (replay) |
|---|---|---|
| A. MONITOR → confirmation | CMA CGM shuttle reported day 1, announced day 3 | one story; day 1 Watchlist, day 3 Updates; one weekly bundle, ESTABLISHED |
| B. MONITOR → collapse | Asyad talks on a Duqm terminal stake, ended day 4 | one story; status still MONITORING, weekly ESTABLISHED, not Watch Ahead, latest milestone "will not proceed" |
| Non-reportable MONITOR | Kuwait Ports Authority tariff consultation | tracked; excluded daily and weekly (`NO_REPORTABLE_DEVELOPMENT`); the day-6 repeat is shortlisted against it → DUPLICATE |
| Weak rumour | Unnamed-source ONE exit blog | REJECT, not tracked, reported nowhere |
| Established future action | MSC service announced day 2 (sailing day 6), first sailing day 7; ZATCA draft (day 0) adopted with 1 Jan 2027 effect | NEW then UPDATE; story date stays the announcement date; the adoption is an UPDATE, never a MONITOR |
| NEW → UPDATE lifecycles | AD Ports Jazan award → quay → operations; GWC park → construction → opening; Voltra plant → production; IMEC protocol → committee | one story each |
| Same entity, different project | AD Ports Ras Al-Khair (same country, same run as a Jazan update); Voltra recycling (same tenant, same zone) | separate stories, though each shortlist offered the other |
| Alias continuity | "Gulf Warehousing Company" → "…(GWC Group)" → "GWC"; "KEZAD" → "Khalifa Economic Zones Abu Dhabi (KEZAD)" | one story; negatives "Gulf Agency Company (GAC)", "GWC (Agility)", "Gulf Warehousing (Qatar)", "Voltra Cells (KEZAD)" do not resolve |
| Within-run duplicates | DHL Riyadh hub: 3 outlets plus a `utm_` repeat; NPC release plus wire coverage | 3 extraction calls for 4 hits; one group, one Sol call, one CREATE, 3 sources on the story |
| CREATE collision | Day-4 corridor run: two copies of the Hafeet track milestone (one never names the node) plus a legitimate IMEC update | batch refused; ledger checksum unchanged; nothing reportable; day 5 creates it once and applies the update |
| Independent CREATEs | Day-1 logistics run: GWC, DSV, Kuehne+Nagel | all three written |
| DUPLICATE / STALE | Second publisher of the MSC service; July Maersk recap | no mutation, not reported; day 6 is LOW_NEWS |
| Macro lifecycle | `qatar-gdp\|2025`: IMF 2.4 (Aug), World Bank 2.1 (day 0), IMF 2.6, NPC estimate 2.5, NPC actual 2.7 (2024: 1.7 stated), NPC revision 2.8 | one story, six stages kept; expectations paired by issuer (IMF 2.4→2.6, WB 2.1→2.1); revision ABOVE both latest forecasts |
| New macro periods | `qatar-gdp\|2026` (IMF 3.4), `qatar-gdp\|2026-Q2` (NPC 3.1, previous 2.9 for 2025-Q2) | three separate stories; neither is ever shortlisted against another period |
| Daily omission | Aramex Kuwait same-day delivery (reportable, untracked), left out of day 3 for space | offered in the weekly packet |
| Carry-forward | SEZAD green-steel talks (day 0), unchanged all week | Watch Ahead, marked carry-forward; Saudi Landbridge shortlist (day 5) is Watch Ahead as an open signal |
| Future-ledger leakage | GWC opening recorded day 8 | on the ledger, never in the week; the week's latest state stays the construction milestone |
| Source conflict | UAE e-commerce decree, effective-date conflict recorded | carried as recorded data (section 9) |
| Idempotent rerun | Day-3 ports run re-executed on identical inputs | shortlist offers the two stories just written; both DUPLICATE; ledger bytes unchanged |
| Empty and quiet | Day 6; day 7 (one entry); quiet week (2 stories); empty week | LOW_NEWS with 0 writer calls; the quiet ones valid |

## 4. The acceptance matrix

Thresholds were set before execution. **I** is an invariant: it must hold for any model
behaviour. **E** is a scenario expectation: a hard gate on replay; with live models it is
measured and classified.

| Gate | | Threshold | Replay | Live |
|---|---|---|---|---|
| **A. Intelligence pipeline** | | | | |
| Domain routing: candidates carry their run's intelligence domains | I | 100% | 50/50 | 40/40 |
| Extraction contract: every frozen candidate assembled as frozen | E | 100% | 50/50 | 36/50 |
| Canonical-URL dedup: one extraction call per page | I | 100% | 34/34 | 34/34 |
| Consolidation false merges | E | 0 | 0 | 0 |
| Consolidation grouping as expected | E | 100% | 47/47 | 37/47 |
| Historical matching: expected story shortlisted | E | 100% | 20/20 | 16/18 |
| Another release period shortlisted | I | 0 | 0 | 0 |
| Verification: decision per development as expected | E | 100% | 47/47 | 40/47 |
| Mutation plans as expected | E | 100% | 47/47 | 41/47 |
| Group-plan invariant violations | I | 0 | 0 | 0 |
| One verifier call per development | I | 100% | 34/34 | 34/34 |
| **B. State** | | | | |
| Unintended duplicate stories | E | 0 | 0 | 5 |
| False story merges | E | 0 | 0 | 0 |
| Lifecycle continuity: milestones, order, status, domain | E | 100% | 22/22 | 12/22 |
| Event dates as established | E | 100% | 22/22 | 7/22 |
| Release stages and sources preserved | E | 100% | 4/4 | 3/4 |
| Wrong macro period links: one story per indicator and period | I | 0 | 0 | 0 |
| Alias continuity | I | 100% | 4/4 | 4/4 |
| Unsafe alias resolutions | I | 0 | 0 | 0 |
| CREATE-collision preflight refuses exactly the expected batches | E | 100% | 34/34 | 33/34 |
| Partial writes after a refused batch | I | 0 | 0 | 0 |
| Independent CREATEs in one batch all written | E | 100% | 2/2 | 1/1 |
| Idempotent rerun: no mutation | E | 100% | 1/1 | 1/1 |
| Ledger counts after each run | E | 100% | 34/34 | 1/34 |
| **C. Daily reporting** (9 digests) | | | | |
| Status as expected; LOW_NEWS exactly when nothing is eligible | E | 100% | 9/9 | 9/9 |
| Writer called on a low-news day, or not called on a published one | I | 0 | 0 | 0 |
| Ineligible (window, flag or decision) developments reaching the writer | I | 0 | 0 | 0 |
| REJECT / STALE / DUPLICATE in a report | I | 0 | 0 | 0 |
| Section routing of every eligible development | E | 100% | 35/35 | 28/35 |
| Exclusions and their reasons | E | 100% | 10/10 | 4/10 |
| Reportable MONITOR in the Watchlist, written as developing | I | 0 | 0 | 0 |
| Duplicate Daily body story | I | 0 | 0 | 0 |
| Unknown story / milestone / source references | I | 0 | 0 | 0 |
| Provenance completeness: item → story → milestone → verdict → source | I | 100% | 34/34 | 12/12 |
| Invented numbers / invented dates | I | 0 | 0 / 0 | 0 / 0 |
| Ledger changed by Daily reporting | I | 0 | 0 | 0 |
| Windows differ from the explicit case | I | 0 | 0 | 0 |
| **D. Weekly reporting** (3 digests) | | | | |
| Status as expected; LOW_NEWS exactly when no story qualifies | E | 100% | 3/3 | 3/3 |
| Writer called for an empty week, or not for a published one | I | 0 | 0 | 0 |
| One bundle per story: section, lifecycle, carry-forward, developments | E | 100% | 23/23 | 17/23 |
| Start-of-week and end-of-week state | E | 100% | 23/23 | 23/23 |
| Chronology reversals | I | 0 | 0 | 0 |
| Unresolved reportable MONITOR in Watch Ahead, written as developing | I | 0 | 0 | 0 |
| Resolved MONITOR in Watch Ahead | I | 0 | 0 | 0 |
| History after the window leaking into the week | I | 0 | 0 | 0 |
| Macro: periods separate, issuer pairing and comparisons exact | I | 0 | 0 | 0 |
| Daily independence: omissions still offered; packet ignores Daily output | I | 100% | 4/4 | 5/5 |
| Ineligible or non-reportable developments in the body | I | 0 | 0 | 0 |
| Duplicate Weekly body story | I | 0 | 0 | 0 |
| Unknown story / milestone / source references | I | 0 | 0 | 0 |
| Provenance completeness | I | 100% | 14/14 | 12/12 |
| Invented numbers / invented dates | I | 0 | 0 / 0 | 0 / 0 |
| Ledger changed by Weekly reporting | I | 0 | 0 | 0 |
| Windows differ from the explicit case | I | 0 | 0 | 0 |
| **E. Operational** | | | | |
| Artefacts written outside the scratch workdir | I | 0 | 0 | 0 |
| Canonical Story Ledger changed | I | 0 | 0 | 0 |

**Every gate has a negative control** (`tests/test_e2e_gates.py`). Each one breaks the
contract, in the expectations or in a copy of the trace, and asserts that the gate
reports it. A gate with nothing to measure never passes, so a scenario that stopped
exercising a case cannot pass it silently.

## 5. Tests beyond the scenario

| Area | Tests | Result |
|---|---|---|
| Window boundaries, Daily and Weekly | start−1 s, start, end−1 µs, end, end+1 s, built with `ZoneInfo("Asia/Dubai")` | `[start, end)` exactly; no leakage |
| Future-ledger leakage | milestones at and after the window's end in the snapshot | never shown, Daily or Weekly |
| Determinism | two full runs, minted ids normalised | identical groups, shortlists, plans, ledger serialisation, Daily and Weekly packets, Markdown |
| Failures | extraction, verifier, writer and evidence-search provider errors; a contradictory verdict after its repair; an invalid draft after its repair; a group-plan invariant violation; a story the shortlist cannot offer | error surfaced; no fake success; no ledger write for the failed item; no digest or artefact published; a quiet day still publishes its fixed text |
| Atomicity | a failing plan and a failing write mid-batch; no-change and nested `atomic()` blocks | file and in-memory ledger unchanged; no write when nothing changed |
| Architecture | the product never imports `e2e`; the harness never calls a ledger write; only the CLI can reach a live provider; the harness refuses the canonical state directory | enforced |
| Fixture integrity | the loader refuses 16 kinds of unresolved reference; every number a frozen extraction states is in its search result | enforced |
| Exhausted OpenAI credit | a 429 `insufficient_quota` | still a retryable `ProviderRateLimitError`, retried to the attempt limit. Pinned as the documented current behaviour, an M9 prerequisite |

## 6. Defects found and fixed

Each defect was shown failing on real pipeline output, or in a failing regression test,
before its fix (`tests/test_m8_regressions.py`). Each is classified as an **existing
implementation defect** against a contract the architecture already stated.

1. **`apply_plans` was not all-or-nothing on a mid-batch failure.**
   - The contract: CLAUDE.md and ADR-0019 say "keep `apply_plans` all-or-nothing".
   - The code: that held only for the preflight's refusal. Each ledger operation wrote
     separately: a CREATE made 2 writes and an UPDATE 3.
   - The effect: a failing plan (missing target, invalid story, full disk) left earlier
     plans persisted. A failed write left a story in memory that the file did not have.
   - The fix: `StoryLedger.atomic()` defers every write in the block to one atomic
     replace. It restores the in-memory state on any failure, and writes nothing when
     nothing changed. `apply_plans` applies its batch inside it. No new write path was
     added.
2. **Reporting could read a batch the preflight refused.**
   - The code: `read_verified` accepted a run whose `mutation_preflight.json` was
     `blocked`.
   - The effect, on scenario output: the two colliding copies became two Daily entries
     for one development, beside an UPDATE the ledger never recorded.
   - The fix: `read_verified` raises `BlockedRunError`, and both CLIs exit 1. The
     operator leaves the run out until it is reviewed, which is what ADR-0019's "stops
     automation for a person to review" requires.
3. **The Daily writer was shown `StoryStatus`.** A story confirmed that morning was
   presented as "status MONITORING" beside its confirming UPDATE. ADR-0026 says no
   consumer may read MONITORING as unresolved, and the Weekly writer never sees it. The
   status is no longer rendered into the Daily writer's input. Routing was always
   correct.
4. **A test wrote run artefacts into the repository.**
   - `test_smoke_runs_a_release_through_the_whole_pipeline` (M5.7) ran the smoke command
     without redirecting its artefact writers, so every test run added a directory
     under the gitignored `runs/`.
   - It now uses the redirection its sibling tests use.
   - A session guard in `conftest.py` fails the run if any test writes into the repo's
     `runs/` or `digests/`.

**Harness and fixture corrections, made once, between the two live runs and committed
before the second (`c1a3bd7`).** Both were independently demonstrable.
- **Fixture defect.** 25 of 50 frozen search results used their title as the snippet.
  The facts their frozen extractions state ("40% stake", "AED 1.2 billion") were
  therefore never in the extractor's input, and live Luna rightly declined many of them.
  - A lint test now pins that every number a frozen extraction states appears in its
    search result.
  - Only snippets changed. No expectation moved.
- **Harness defect.** Three reporting gates compared against *expected* outcomes rather
  than recorded state: the provenance link, Watch Ahead resolved and unresolved, and the
  weekly macro context. So a legitimate verifier judgement read as a reporting failure;
  for example, Sol choosing not to track the DHL hub read as "lost story link". That
  would be a hidden, stricter standard on model decisions (brief point 47).
  - They now check the recorded state.
  - Every gate was classified as an invariant or an expectation.

## 7. Idempotency: which stage owns it

| Where | Owner | Guarantee | Evidence |
|---|---|---|---|
| Repeated hits within a run | collection dedup (`canonical_url`) | one extraction per page | 4 hits → 3 calls |
| Coverage of one development within a run | consolidation | one group, one verification, at most one plan | DHL group; NPC release group |
| The same news on a later run | shortlist (deterministic) + verifier (DUPLICATE) | no new story or milestone | replay rerun; live smoke pass 2 (two real DUPLICATEs on the same story ids) |
| Reporting | assemblers and writers | read-only; the same inputs give the same packets | ledger checksums; determinism test |
| Ledger operations | `add_sources`, `record_digest_appearance` | idempotent by URL and by digest | existing tests |
| Re-applying one verdict batch | nobody | **not idempotent, and never promised** | recorded for M9: a retried job needs a run-completion marker |

**A related limitation.** A development judged reportable but not worth tracking has no
story. A second run inside the same Daily window that re-verifies it as NEW would give a
second entry, because no story exists to match it against. V1 runs each domain once a
day. M9 must keep it that way, or add the same run marker.

## 8. Determinism

Two replay runs give identical, id-normalised output for:
- the consolidation groups;
- the shortlist of every group, by story key;
- every mutation plan;
- the whole ledger file;
- all nine Daily packets and three Weekly packets;
- all twelve rendered Markdown documents.

The only differences are the minted UUIDs. Model wording is not required to be stable,
and is not compared.

## 9. Source conflicts (brief point 35)

1. **Preserved in typed data?** Yes. `VerifiedEvent.evidence_conflicts` is a typed tuple
   recorded in `verification_results.jsonl`. It is carried into `DigestDevelopment` and
   into the weekly bundle, and shown to both writers as recorded data. It is not on
   `StoryMilestone`, so the ledger keeps the milestone and not the conflict.
2. **Traceable into reporting without parsing prose?** Yes. Every published item's
   provenance holds its `development_id`, which joins to the recorded verdict and its
   `evidence_conflicts`. A test walks that path. The conflict's *content* is verifier
   prose, and nothing parses it.
3. **Lost material state?** No. It is a product-presentation limitation: the conflict
   travels with the development through reporting, and the ledger's milestone records
   the verifier's settled judgement. A structured conflict record (fact, values,
   sources), or a machine-readable conflict flag on published items, is for M9 review
   to justify or V2 to build. Nothing was built in M8.

## 10. Status transitions (the question architecture section 9.5a left for M8)

**V1 does not need a status-transition rule.**
- No consumer's objective behaviour depends on `StoryStatus`: routing, lifecycle and
  Watch Ahead all come from verified milestones.
- The one consumer still shown status was the Daily writer, and it no longer is (defect
  3).
- In the scenario, three stories end MONITORING yet ESTABLISHED (the CMA shuttle, the
  Asyad collapse, the ZATCA rules), and every gate that could misread them passes.

## 11. Live models on the frozen scenario

The same scenario and frozen search ran with real `gpt-6-luna`, `gpt-6-sol` (verifier,
high effort) and the Sol writers. Search never varied.

| | Run 1 (`9eae68e`) | Run 2 (`c1a3bd7`, the record) |
|---|---|---|
| Invariants broken | before the split, 4 reporting gates failed (Daily and Weekly provenance, resolved Watch Ahead, weekly macro); all 4 were the harness defect above | **0 of 37** |
| Expectation misses | - | 14 of 21 |
| Candidates extracted (of 50) | 33 | 36 |
| Stories at the end (replay 22) | 15 | 19 |
| Writer repairs | 0 | 0 |

**Classification of run 2's misses.** Nothing was tuned.

| Miss | Cause | Classification |
|---|---|---|
| 11 frozen results not admitted as candidates, **including 4 of the 6 developing signals** (SEZAD talks, CMA shuttle report, Asyad talks, Landbridge shortlist), the rumour and the STALE recap | Luna judged them not concrete developments | **upstream model variance.** Rumour and STALE out is the right outcome anyway. The developing signals are a real observation: the Watchlist depends on extraction admitting them, and no fixture measures that before verification. **M9 must measure it** |
| 3 different event types (Ras Al-Khair CONCESSION_AWARDED, IMEC committee OTHER, Voltra production ZONE_OPERATIONS_START) | taxonomy boundary judgements | model variance within the extraction baselines |
| Grouping, shortlist, plan, section, exclusion, ledger-count and bundle misses | downstream of the candidates above: a story never opened cannot be shortlisted, so its confirmation is a correct NEW | consequence, not an independent failure |
| `tc-hafeet-track`: 2 stories | Luna listed places ("Sohar", "Abu Dhabi") as entities on one copy and "Mubadala" on the other. The preflight's two-sided unrelated-entity rule kept the CREATE pair apart, as specified | **accepted heuristic boundary** (ADR-0019: conservative, needs plausibility on identity). Not an implementation defect. Recorded as a limitation for M9 to monitor |
| Voltra production and GAC opening judged MONITOR | Sol read "trial production" and a trade-press opening as not yet established | model variance, within the M6 MONITOR baseline |
| 15 event dates null or different | Sol gave no confirmed date where only a publication date existed (prompt rule 2). For two announced services it used the start date (5 Oct, 18 Sep), not the announcement date | model behaviour consistent with its prompt. The contract does not pin which date an announced future action carries. **Recorded as a limitation**; 0 invented dates |

The system invariants all held under the live verdicts:
- 0 ineligible, REJECT, STALE or DUPLICATE items reported;
- 0 unknown references, 100% provenance, 0 invented numbers or dates;
- 0 duplicate body stories, 0 leakage, 0 chronology reversals;
- 0 ledger writes by reporting, and the canonical ledger unchanged.

Every writer draft validated on its first attempt. Three Daily omissions were each still
offered to the week.

## 12. Bounded live smoke

Real Brave, Luna and Sol, applied to a scratch ledger (`evals/results/e2e/smoke-ledger`),
then the Daily and Weekly commands on it. 27 September 2026.

| Pass | Domain | Verdicts | Ledger |
|---|---|---|---|
| 1 | Shipping & Maritime | 1 NEW reportable, not tracked (Maersk Khorfakkan rerouting); 2 STALE | 0 stories |
| 1 | Competitors & Infrastructure | 1 NEW tracked (Etihad Rail / AD Ports Fujairah rail service); 1 STALE | 1 |
| 1 | Logistics | 1 STALE (GWC subsidiaries) | 1 |
| 1 | Macroeconomic & Trade | 1 MONITOR reportable and tracked (GASTAT July exports, with a stage conflict); 1 STALE; 1 REJECT | 2 |
| 2 | Competitors & Infrastructure | the rail service again: **DUPLICATE of the same story id**; 1 STALE | 2 |
| 2 | Macroeconomic & Trade | the GASTAT release again: **DUPLICATE of the same story id** (`SAME_RELEASE` shortlisted); 1 STALE; 1 REJECT | 2 |

- **Daily** (window ending 28 Sep 00:00, Asia/Dubai): 14 verdicts → 3 entries.
  - The untracked NEW and the tracked NEW went to New Developments.
  - The MONITOR went to the Watchlist, written as unconfirmed, with its recorded
    conflict.
  - The 11 DUPLICATE, STALE and REJECT verdicts were excluded.
  - One writer call, valid first time, 307 words.
- **Weekly:** the same 3 stories (2 New Developments, 1 Watch Ahead), one call, valid
  first time.
- The scratch ledger's checksum was identical before and after both reporting steps. A
  real UPDATE did not arise: live news gave no second milestone on the same day, and
  none was fabricated.

## 13. Usage and runtime (recorded, not gated)

| Stage | Replay | Live scenario, run 2 |
|---|---|---|
| Luna extraction calls | 51 | 51 (160k in / 17k out tokens, 201 s) |
| Sol verification calls | 47 | 38 (167k in / 24k out, 16k reasoning, 381 s) |
| Daily writer calls | 8 (1 low-news day: none) | 8 (27k in / 9k out, 123 s) |
| Weekly writer calls | 2 (empty week: none) | 2 (15k in / 7k out, 87 s) |
| Evidence searches (frozen) | 136 | 107 |
| Runtime | 0.6 s | 793 s |

The live smoke, over its six runs, used 172 Luna calls, 14 Sol verification calls and 2
Sol writer calls, with real Brave collection and evidence searches. Estimated cost reads
$0 because no pricing is configured, not because the runs were free.

## 14. State isolation

- `state/story_ledger.jsonl` (sha256 `e3b0c442…`) was byte-identical before and after:
  - both live runs, where it is a gate;
  - the smoke;
  - every test session, where the existing guard checks it.
- All M8 artefacts sit in gitignored scratch directories: `evals/results/e2e/`, `runs/`
  and `digests/`. Tests use `tmp_path`, and a new session guard enforces it (defect 4).
- Committed: the fixture, the harness, tests, ADR-0028 and documentation. No provider
  traces.

## 15. Regression

- `ruff check`, `ruff format --check` and strict `mypy` are clean.
- **2,169 tests pass with 100% coverage** (2,058 before M8).
- No domain configuration, prompt, golden file or earlier fixture changed.
- Every earlier milestone's tests pass unmodified, with one exception, the artefact
  redirection in one M5.7 smoke test (defect 4). The Daily writer input changed by one
  clause, the status: the M6 editorial baseline stays historical, and every M6 test
  passes.

## 16. Known limitations

- **CI proves the Python system given a judgement.** The replayed verdicts decide NEW
  and UPDATE. Model accuracy stays with the domain baselines and the live-model run.
- **Duplicate stories through extraction variance.** Two CREATEs of one development can
  both survive when the extractor lists unrelated names on each copy (section 11).
- **Extraction may drop developing signals** before verification can make them MONITOR
  (section 11).
- **Which date an announced future action carries** (announcement or start) is not
  pinned by the contract.
- **Re-applying a verdict batch is not idempotent**, and untracked reportable
  developments are not deduplicated across runs in one window (section 7).
- **Comparative wording** is not mechanically checked (section 1).
- **Source conflicts** are prose, not structured (section 9).
- **The frozen scenario is synthetic**, and the replayed writers are a
  deterministic stand-in: the replay never judges editorial quality.

## 17. M9 carry-forward

**Prerequisites before scheduled shadow operation:**
- **Exhausted OpenAI credit.** `insufficient_quota` must fail fast instead of being
  retried as a rate limit. It is pinned by a test documenting current behaviour.
- **Run-completion marker.** A retried or crashed job must not re-apply a batch or
  re-report an untracked development.
- **A refused batch** (`BlockedRunError`) needs an operating procedure: it halts that
  day's reporting until reviewed.

**Each shadow run should retain, for human review:**
- the rendered Daily and Weekly digests, and their `digest_input.json` and
  `weekly_input.json`;
- the selected items, and every omitted report-eligible candidate with the writer's
  reason;
- Watchlist and Watch Ahead items, carry-forwards marked;
- per-item provenance (development, story, milestone, decision, source URLs) and
  recorded source conflicts;
- verification results, mutation plans, preflight status and consolidation summaries;
- processing metrics: candidates, groups, stories created or updated, exclusions by
  reason;
- model usage by stage, search calls, retries, failures by stage, run timings;
- the canonical ledger checksum before and after.

**For later human feedback (not gates):** too long; missed important item; irrelevant
item; wrong prominence; useful early warning; weak explanation. Also worth measuring:
- extraction's admission of developing signals;
- duplicate stories that got through;
- which date a future action carries.

## 18. Completion

Every completion criterion in the brief is met:
- the scenario runs on one ledger across a simulated week;
- all seven domains are represented;
- every lifecycle, identity, dedup, collision, macro and reporting case passes on replay;
- the determinism, atomicity, idempotency and failure tests pass;
- 0 invented dates or numbers and 0 unknown references, with 100% provenance;
- the canonical ledger is unchanged, and artefacts are isolated;
- the full regression suite passes;
- the roadmap separation is documented (ADR-0028, brief, architecture, CLAUDE.md,
  README), and the M9 capture requirements are recorded;
- the live smoke succeeded.

**M8 can close. M9 (Scheduled Shadow Operation + Human Product Review) is next, and was
not started.**
