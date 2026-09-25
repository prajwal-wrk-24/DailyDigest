# Milestone 5.3 - Competitors & Infrastructure verification baseline

> **Superseded in part (ADR-0026).** MONITOR may now be report-eligible. This domain's verification was re-run against the changed shared prompt; the current labels, results and adjudication are in [`milestone_6_monitor_semantics.md`](milestone_6_monitor_semantics.md).

This is the accepted verification baseline for Competitors & Infrastructure (ports and
terminals). It also records the live end-to-end smoke test. Raw run output lives in the
gitignored `evals/results/` and `runs/`; this page is the record.

## Configuration

| | |
|---|---|
| Model | `gpt-6-sol`, reasoning effort `high` (unchanged since Milestone 4) |
| Verifier | the shared `CandidateVerifier`, with Competitors & Infrastructure materiality and source hierarchy |
| Prompt | `prompts/verification.md`, shared by every domain, **unchanged in this milestone** |
| Shortlist | the shared deterministic shortlist, with the competitor-aware entity key (ADR-0017) |
| Fixture | `evals/cases/competitors_infrastructure_verification_v1.jsonl`, version 1: 16 cases over a shared pool of 9 prior stories |
| Labelling | every label committed in `09a95a8`, before any live call |
| Harness | `python -m daily_digest.verification.evaluate --domain COMPETITORS_INFRASTRUCTURE`: frozen evidence, no search |
| Run | 2026-09-24 08:04 UTC, one run, exit code 0 |

## Results

The gates are the same as Milestone 4. A zero denominator reads NOT_MEASURABLE. No gate
was changed.

| Gate | Threshold | Result | Passed |
|---|---|---|---|
| Schema reliability | 100% | 100% (16/16) | yes |
| Verification decision accuracy | ≥ 90% | 94% (15/16) | yes |
| Historical match accuracy | ≥ 90% | 100% (16/16) | yes |
| False-positive historical matches | reported | **0** | - |
| Missed matches (of which shortlist misses) | reported | 0 (0) | - |
| Event-date accuracy | ≥ 90% | 100% (14/14) | yes |
| Invented dates | = 0 | 0 (2 undated cases; both returned null) | yes |
| Report-eligibility accuracy | ≥ 90% | 100% (16/16) | yes |
| Tracking accuracy | ≥ 90% | 100% (16/16) | yes |

There were no provider failures, schema failures, semantic contradictions or repair
attempts, across 16 model calls.

**Usage:**
- 50,162 input tokens, 3,271 of them cached;
- 8,011 output tokens, 4,809 of them reasoning;
- 9.0 s average per case, 143.7 s in total.

### The one miss

**`civ-06-monitor-concession-tender`** was expected MONITOR and returned NEW. The case is
Mwani inviting expressions of interest for a planned Hamad Port terminal, with no tender
timetable or award date. The verifier's report and tracking flags matched the labels: it
judged the case not report-eligible and worth tracking. So it described a genuine,
current early-stage step and recorded it as a new tracked development rather than one to
watch.

**Classification: model judgement at a genuine boundary.** It is not a prompt, taxonomy or
evidence defect. The shared prompt reserves MONITOR for "credible but not yet mature"
developments, and an open call for expressions of interest is both concrete and immature.
The related `civ-14` (preferred bidder, not signed) and `civ-15` (feasibility study)
cases both returned MONITOR.

This is the same MONITOR/NEW boundary Milestone 4 recorded for Shipping. Changing the
shared prompt to move it would re-open every domain's baseline. As instructed, it is
recorded and not calibrated.

### What the fixture covers

Every candidate is compared against the same 9 prior stories:

- two AD Ports Group stories (Khalifa Port expansion, Karachi concession);
- COSCO at Khalifa Port;
- RSGT's second Jeddah terminal;
- APM Terminals' Salalah stake;
- a Kuwait tender;
- Saudi Global Ports' 2017 Dammam concession;
- Hutchison Sohar automation;
- Gulftainer Khorfakkan.

Candidates name companies by alias on purpose: "Abu Dhabi Ports", "RSGT", "APMT", "SGP".

| Case | What it tests | Expected | Result |
|---|---|---|---|
| civ-01 | NEW concession for an operator that already has two tracked stories elsewhere (alias) | NEW | NEW |
| civ-02 | Construction contract on a tracked expansion | UPDATE → story 1 | UPDATE → story 1 |
| civ-03 | Start of operations on a tracked project, by alias ("RSGT") | UPDATE → story 3 | UPDATE → story 3 |
| civ-04 | Re-reporting of a tracked expansion | DUPLICATE → story 4 | DUPLICATE → story 4 |
| civ-05 | Old project, same operator as a tracked story at another port | STALE, no match | STALE |
| civ-06 | Early-stage concession call for expressions of interest | MONITOR | **NEW** |
| civ-07 | Vague, non-binding MoU from a tracked operator | REJECT | REJECT |
| civ-08 | Routine throughput at a port with two tracked stories | REJECT | REJECT |
| civ-09 | Same competitor, same event type, different asset (APMT India vs tracked APMT Salalah) | NEW, no match | NEW |
| civ-10 | Same port, different terminal and operator (TiL at Khalifa Port) | NEW, no match | NEW |
| civ-11 | Acquisition progresses to close, by alias ("APMT") | UPDATE → story 5 | UPDATE → story 5 |
| civ-12 | Reportable, not trackable (concession ended, no follow-up) | NEW, report yes, track no | as expected |
| civ-13 | 2017 concession presented as new, by alias ("SGP") | DUPLICATE → story 7 | DUPLICATE → story 7 |
| civ-14 | Secondary "wins concession" vs first-party "preferred bidder, not signed" | MONITOR, conflict recorded | MONITOR |
| civ-15 | Early-stage project (feasibility study) | MONITOR | MONITOR |
| civ-16 | Concession extension on a tracked concession, by alias ("SGP") | UPDATE → story 7 | UPDATE → story 7 |

## Historical-match findings

- **False-positive matches: 0.** The four trap cases put a same-operator or same-port story
  in front of the verifier: civ-01, civ-05, civ-09 and civ-10. In civ-09 the only
  shortlisted story was the APMT Salalah transaction, which has the same operator and the
  same event type. The verifier matched none of them.
- **Missed matches: 0, shortlist misses: 0.** Every expected match was shortlisted under the
  competitor key. A fixture test enforces this, so a later configuration change that drops
  one fails CI.
- **Aliases matter to recall, not to safety.** Without the competitor key, a candidate
  naming "Abu Dhabi Ports" shares no entity with a story recorded as "AD Ports Group".
  With it, the same development across names is shortlisted. The key never adds a
  *match*; only the verifier matches.
- **No shortlist generalisation beyond the key.** Generic port vocabulary gives unrelated
  titles a `TITLE_OVERLAP` signal ("ports", "terminal"), but ranking still put the
  right story first in every fixture case. The stopword list is shared with Shipping, so
  it stays unchanged, recorded as a limitation (ADR-0017).

## Other domains unaffected

- The shared verifier prompt, the Shipping and Government & Regulation prompts, and their
  taxonomies and materiality are byte-identical to `main` (7b12bbf).
- The Shipping golden inputs (queries, extraction input and schema, prompt hash, verifier
  input) pass unchanged.
- `tests/test_shortlist_entities.py` shows every Shipping (28) and Government & Regulation
  (14) verification-fixture shortlist is identical with and without the competitor key.
  Their verifier inputs are therefore unchanged.
- The competitor-aware changes are all opt-in and default to the previous behaviour:
  queries, first-party classification, primary-source targeting after carriers, and the
  entity key.

With nothing shared moved, the Shipping and Government & Regulation live baselines were
not rerun. Their frozen evaluations would send byte-identical inputs to the model.

## Live smoke test

This was `python -m daily_digest.verification.smoke --domain COMPETITORS_INFRASTRUCTURE
--max-candidates 6`, run on 2026-09-24 at 08:05 UTC. It read the canonical ledger (0
stories) and applied nothing.

It exercised every stage: Brave collection, then Luna extraction to `CandidateEvent`, then
the historical shortlist, then Brave evidence, then Sol verification, then mutation plans
(not applied).

**Retrieval (Brave):**
- 5 queries:
  - `competitor:ad-ports-group`
  - `competitor:red-sea-gateway-terminal`
  - `theme:concession-awards`
  - `theme:capacity-expansion`
  - `source:mawani-gov-sa`
- 12 results.

**Candidates.** Luna made 12 calls and produced 6 candidates:
- 1 `OWNERSHIP_TRANSACTION`: L'imad acquires a further 23.08% of AD Ports Group;
- 5 on one Etihad Rail and AD Ports freight-rail service linking Fujairah Terminals, typed
  4× `OTHER_PORT_TERMINAL_DEVELOPMENT` and 1× `PARTNERSHIP_AGREEMENT`.

**Evidence.** There were 3 searches per candidate, and the primary-source query was aimed
at `site:adportsgroup.com` through the competitor configuration.

**Verification (Sol).** Sol made 6 calls:
- 6 NEW, 0 errors, 0 repairs;
- 6 report-eligible;
- 1 trackable: the stake acquisition, whose settlement is still pending.

For the stake acquisition, Sol recorded the headline-versus-settlement conflict ("some
headlines describe the stake as already acquired…") and returned a confirmed date.
It left the rail-service dates null.

**Mutation plans.** 1 CREATE and 5 NONE, none applied. The canonical ledger is unchanged.

**Usage:**
- Brave: 23 requests (5 discovery and 18 evidence).
- Luna: 32,183 input and 5,651 output tokens, 90.2 s.
- Sol: 27,011 input and 4,633 output tokens (2,812 of them reasoning), 56.5 s.
- About 158 s wall time.

**Observations, recorded and not calibrated:**

1. **The same development was surfaced five times.** Each copy was judged NEW because the
   ledger is empty and deduplication is against tracked stories. That is the documented
   pipeline behaviour; within-run collapsing is not built.
2. **The rail-service launch landed in the fallback.** This is a scope-boundary signal
   (Logistics and Trade Corridors are later domains), not a verifier error.
3. **Retrieval is dominated by one competitor's news cycle** when AD Ports is in the news.
   See the retrieval sub-test.

## Known limitations

- The fixture is synthetic, with one snippet per evidence item, and there was one run of
  a non-deterministic model.
- The MONITOR/NEW boundary for immature concession processes is the least stable
  decision, as above.
- The live smoke test ran against an empty ledger, so UPDATE, DUPLICATE and alias matching
  were exercised only by the frozen fixture.
- The competitor universe is a curated list of 13. An unconfigured operator is compared by
  exact name and gets no primary-source query.
