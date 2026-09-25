# Milestone 5.4 - Trade Corridors verification baseline

> **Superseded in part (ADR-0026).** MONITOR may now be report-eligible. This domain's verification was re-run against the changed shared prompt; the current labels, results and adjudication are in [`milestone_6_monitor_semantics.md`](milestone_6_monitor_semantics.md).

**Status: one gate not met.** After the single permitted calibration round, report
eligibility was 89% (16/18), below the ≥ 90% gate by one case. Every other gate passed:
- decision 94%;
- historical match 100%, with 0 false-positive matches;
- event date 93%;
- tracking 100%;
- invented dates 0.

Per the milestone rules, the gates were not changed and there was no second tuning round.
This page records the outcome as it is. Raw output is in the gitignored `evals/results/`.

## Configuration

| | |
|---|---|
| Model | `gpt-6-sol`, reasoning effort `high`, through the shared `OpenAIProvider` |
| Verifier | the shared `CandidateVerifier` and the shared `prompts/verification.md` (unchanged) |
| Guidance | `materiality.yaml` `TRADE_CORRIDORS`, including the source hierarchy |
| Shortlist | competitor-aware entity key plus the corridor-aware key (ADR-0018), limit 5 |
| Fixture | `evals/cases/trade_corridors_verification_v1.jsonl`: 18 cases over one shared 8-story corridor ledger |
| Labelling | committed in `4f6fbe1`, before any live call |
| Harness | `python -m daily_digest.verification.evaluate --domain TRADE_CORRIDORS` |

The 8 stories are:
1. the Development Road framework agreement;
2. Hafeet Rail's construction start;
3. the UAE-Saudi GCC Railway section under construction;
4. the Middle Corridor through service;
5. the Jebel Ali rail-terminal connection;
6. the Fujairah-ICAD service;
7. the IMEC MoU (MONITORING);
8. the Saudi Landbridge design contract.

The candidates use different corridor wording from the stories:
- "Oman-Etihad Rail" for Hafeet Rail;
- "GCC Rail" for GCC Railway;
- "Iraq-Türkiye Development Road" for the Iraq Development Road;
- "Middle Corridor" for "Trans-Caspian International Transport Route";
- "Etihad Rail network" for the UAE National Rail Network.

A test pins that each of these pairs shares a corridor only under the corridor key.

## Results

| Gate | Threshold | Run 1 (as labelled) | Run 2 (after calibration) | Passed |
|---|---|---|---|---|
| Schema reliability | 100% | 100% (18/18) | 100% (18/18) | yes |
| Decision accuracy | ≥ 90% | 89% (16/18) | **94% (17/18)** | yes |
| Historical match | ≥ 90% | 100% (18/18) | **100% (18/18)** | yes |
| False-positive matches | reported | 0 | **0** | - |
| Event-date accuracy | ≥ 90% | 86% (12/14) | **93% (13/14)** | yes |
| Invented dates | = 0 | 0 (of 3) | **0 (of 3)** | yes |
| Report eligibility | ≥ 90% | 83% (15/18) | **89% (16/18)** | **no** |
| Tracking | ≥ 90% | 94% (17/18) | **100% (18/18)** | yes |

There were no provider, schema or semantic failures and no repair attempts in either run.
There were no shortlist misses: every expected match was on the shortlist.

**Usage:**

| | Run 1 | Run 2 |
|---|---|---|
| Sol calls | 18 | 18 |
| Input tokens / cached | 60,623 / 10,089 | 61,469 / 30,037 |
| Output tokens / reasoning | 12,191 / 8,336 | 9,932 / 6,194 |
| Wall time | 188.4 s | 156.2 s |

A diagnostic rerun of the five run-1 misses took 5 further Sol calls. It was needed
because the results file did not yet keep per-case verdicts; it does now.

## Calibration (the one round)

Each run-1 miss was classified before any change:

| Case | Miss | Class | Action |
|---|---|---|---|
| tcv-02 | date null (expected 30 Aug) | **fixture error**: "Hafeet Rail said on 30 August that it had completed…" does not establish the completion date; Sol said so | wording made unambiguous; label unchanged |
| tcv-10 | date null (expected 26 Aug) | **fixture error**: the wire snippet said "on Tuesday", but 26 August 2026 is a Wednesday; Sol recorded the conflict | weekday corrected |
| tcv-12 | report false | **model judgement**: the Habur closure is reported only by secondary sources; the diagnostic rerun said report true | none |
| tcv-14 | NEW, report, track (expected REJECT) | **domain-boundary ambiguity**: Sol treated Grand Faw's first container berths as a milestone for the Development Road gateway; the Trade Corridors guidance never said a port development on its own belongs to Competitors & Infrastructure | one Trade Corridors `normally_below_threshold` line |
| tcv-18 | MONITOR (expected NEW) | **evidence issue**: a ministry decision reported by one lower-tier outlet; Sol's MONITOR is defensible under the prompt's "credible but insufficient, prefer MONITOR" | none; label kept |

Two more weekday slips of the same kind (tcv-01, tcv-14) were corrected in the same pass.
Neither had caused a miss. No label was changed.

The one materiality line added to `TRADE_CORRIDORS.normally_below_threshold`:

> A port or terminal development on its own, such as a port opening or new berths, that
> adds no new corridor connection or service. It is a Competitors & Infrastructure
> development even when the port is a planned corridor node.

It is a general boundary rule, not a case fix, and applies only to Trade Corridors. The
shared verifier prompt and every other domain's guidance are unchanged, so the other
domains' baselines are not affected (see "Other domains" below).

**After calibration (run 2)** tcv-14 became REJECT, and the fixture errors resolved. Two
misses remain, both evidence-strength judgements:
- **tcv-12:** Sol again judged the Habur closure not report-eligible. Its report
  eligibility flipped between runs, with 2 of 3 runs saying false.
- **tcv-18:** Sol judged the realignment MONITOR, with no confirmed date.

The rules allow no second round, so the report-eligibility gate stays at 89%.

## Historical matching

- **18/18 correct links, 0 false positives, 0 shortlist misses,** in both runs.
- All five UPDATEs attached to the right story through alias corridor wording. They are:
  - tcv-02, the Hafeet-Sohar link;
  - tcv-03, the first UAE-Saudi freight train, after long construction;
  - tcv-10, the Development Road rail contract;
  - tcv-13, the Middle Corridor frequency increase;
  - tcv-15, the first Jebel Ali rail-sea train.
- **The same-geography, same-operator and same-port traps held.** Each put a plausible
  story on the shortlist, and none was matched:
  - tcv-09 is a UAE-Oman road lane, with Hafeet Rail's story on the shortlist;
  - tcv-11 is a different Etihad Rail route;
  - tcv-16 is a different service from the same Fujairah terminal;
  - tcv-06 is a different GCC Railway section;
  - tcv-17 is an unconfirmed Development Road spur;
  - tcv-05 is the 2017 Baku-Tbilisi-Kars opening, which Sol judged STALE rather than
    linking it to the Middle Corridor service story.
- **Ranking note.** In tcv-03 and tcv-15, the more recent Fujairah-ICAD service story
  (#6) ranks above the correct story. It shares an operator, the event type and date
  proximity. Sol chose correctly both times. The shortlist is a question, not an answer,
  so this is recorded and not changed.

## Live smoke test

`python -m daily_digest.verification.smoke --domain TRADE_CORRIDORS --max-candidates 10`,
2026-09-24 09:19 UTC. Plans only; the canonical ledger was read, not written, and was
byte-identical before and after (empty, md5 `d41d8cd9…`).

| Stage | Result |
|---|---|
| Queries | 6: `corridor:middle-corridor`, `corridor:iraq-development-road`, `corridor:india-middle-east-europe-economic-corridor`, `theme:etihad-rail-freight`, `theme:rail-sea-intermodal`, `theme:border-crossing-freight`; the 8 sweeps were recorded `NOT_ATTEMPTED` (deliberately scoped run) |
| Search results | 47 |
| Luna | 47 calls, **20 candidates**: 19 `CORRIDOR_SERVICE_LAUNCH`, 1 `CORRIDOR_CAPACITY_CHANGE`; 0 fallback; 0 errors |
| Shortlist | 0 tracked stories, so none |
| Evidence | 3 Brave searches per candidate; the primary-source query aimed at `site:adportsgroup.com` (a configured competitor precedes the Etihad Rail source) |
| Sol | 10 calls: 10 NEW, 10 report-eligible, 2 trackable; 0 errors, 0 repairs |
| Plans | 2 CREATE, 8 NONE, none applied |

**Usage:**
- Brave: 6 discovery searches and 30 evidence searches.
- Luna: 139,490 input tokens (98,794 cached) and 13,384 output tokens, 179.1 s.
- Sol: 46,509 input and 8,106 output tokens (5,199 of them reasoning), 106.9 s.
- About 5 minutes of wall time.

The corridor queries returned mostly commentary:
- Middle Corridor and Central Asia route analysis;
- IMEC explainers after a US political endorsement;
- Development Road progress pieces.

Luna correctly extracted no candidate from any of them. All 20 candidates came from the
two UAE rail themes.

### The M5.3 rail-service case

The Etihad Rail / AD Ports Fujairah-ICAD service, which fell into Competitors' fallback in
Milestone 5.3, is now handled as a Trade Corridors development:
- extraction types it `CORRIDOR_SERVICE_LAUNCH` (19 of 20 copies; 1 was
  `CORRIDOR_CAPACITY_CHANGE`);
- Sol judges it NEW and **report-eligible** in every copy, as "a material new
  port-to-inland freight link";
- Sol judges it **not trackable** in 8 of 10 copies, because it is an operating
  service with no phased rollout or pending milestone.

This matches the materiality guidance: a major intermodal service is reportable, and a
one-off operating launch is not normally a tracked programme. No special-case rule was
written for it. The frozen fixtures carry the same shape: tc-23 in extraction, and tcv-11
and tcv-16 as reportable-not-trackable in verification.

### Within-run duplicates

This is the Milestone 5.3 limitation, now more visible:
- **All 20 candidates are one development**, from 20 URLs across about 15 outlets.
- **Every verified copy was NEW**, because deduplication runs against tracked stories and
  the ledger was empty.
- **Tracking was inconsistent across copies**: 2 of 10 said `should_track = true`. Applied
  to a ledger, the run would have created two separate stories for the same service.
- **Corridor themes amplify it.** `theme:etihad-rail-freight` and
  `theme:rail-sea-intermodal` both return the same articles:
  - 47 results became 20 candidates;
  - several URLs (zawya, indexbox, cyprusshippingnews, gulfbusiness) were extracted twice,
    once per query;
  - when one operator is in the news, every rail-flavoured query returns the same story.

No within-run deduplication was built, per the milestone rules. The run artefacts keep
each candidate's verdict, so this can be traced per run:
- `runs/<run_id>/candidates.jsonl`;
- `verification_results.jsonl`;
- `ledger_mutations.jsonl`.

The shadow report now keeps every verified candidate's verdict too. The evidence for a
future within-run collapse before verification is recorded here:
- identical URLs across queries;
- the same underlying development under several headlines.

## Other domains

- **Unchanged:** the shared verifier prompt, the Shipping, Government & Regulation and
  Competitors & Infrastructure taxonomies and materiality, and their extraction prompts.
- **Unchanged under the new keys:** every existing verification fixture's shortlist is
  identical with and without the corridor key, and a test pins that.
- **Primary-source queries unchanged:** no existing fixture candidate names a Trade
  Corridors-only source, and a test pins that too.
- **Shipping golden files unchanged:** these are the query set, the extraction input and
  schema, the prompt hash and the verifier input.

The one materiality change is inside the Trade Corridors section, which no other domain's
verifier is given. No other domain's baseline needed re-running.

## Independent adjudication of the residual report-eligibility misses

After the calibration round, the two remaining report-eligibility disagreements were
adjudicated once, independently of the gate. Each was judged only on the frozen material
the verifier received in run 2:
- the candidate and its evidence;
- the 8-story ledger;
- the Trade Corridors materiality guidance and source hierarchy as of `6d2a27c`;
- the shared prompt's definitions of NEW, MONITOR and `report_eligible`.

The allowed outcomes were a label correction or a minimum evidence correction, and only
for an objective defect. Strengthening evidence because the verifier was cautious was
ruled out, and so were new rules and changes to guidance, the hierarchy, the prompt or
the gate.

### tcv-12: Habur crossing closure (label NEW, report true, track true)

1. **Development evaluated.** Turkish authorities suspended truck transit through the
   Habur crossing to Iraq on 16 September 2026, with no reopening date.
2. **Direct support:**
   - Example Wire (17 Sep) gives the date, the acting authority, the reason, the queues,
     the absence of a reopening date, and says Habur carries most of Türkiye's road
     freight to Iraq.
   - Example Iraq Business (18 Sep) independently confirms the closure date and that
     deliveries from Türkiye stopped.
3. **Highest-quality source.** Example Wire, a wire report of an official action, which
   is level 3 in the hierarchy. There is no official or operator source.
4. **Is it established?** Yes. The closure is a past event, reported specifically and
   consistently by two independent outlets. Both were published within two days of the
   event and describe it, not merely mention it.
5. **Materially significant?** Partly:
   - The guidance's reportable line is "a corridor disruption with commercial
     consequences for GCC cargo flows".
   - The commercial consequence the evidence establishes is to Türkiye–Iraq road freight.
   - The only GCC link is prospective: importers "were considering routing cargo through
     Gulf ports".
   - Habur is not a configured corridor, and the candidate names none.
   - The trackable line ("a corridor disruption whose duration or resolution remains
     open") plainly applies.
6. **Does the guidance support `report_eligible = true`?** Not unambiguously. Both
   answers can be argued from the same line. The reading turns on whether a
   non-GCC crossing closure with a possible Gulf-port diversion is a consequence "for GCC
   cargo flows".
7. (NEW vs MONITOR applies to tcv-18 only.) Both runs agreed on NEW and on tracking. Only
   report eligibility disagreed, and across three verifier runs it came out false, true,
   false.
8. **Classification: genuinely ambiguous boundary.**
   - There is no fixture-label defect: the label is a defensible reading.
   - There is no construction defect: nothing intended for the scenario is missing or
     misstated. The GCC link was written as prospective and is represented as written.
   - There is no clear verifier error: the verifier's answer is also a defensible
     reading, and its run-to-run instability reflects the boundary.
   - **No change.**

### tcv-18: Iraqi grain imports moved overland (label NEW, report true, track true)

1. **Development evaluated.** Iraq's Ministry of Trade decided to route state grain
   imports overland from Mersin through Türkiye instead of by sea to Umm Qasr, from 1
   September 2026. About 40% of its import volume is expected to shift, and the
   arrangement will be reviewed in December.
2. **Direct support.** One item: Example Iraq Business (2 Sep), attributing the decision
   on the record to the Ministry of Trade.
3. **Highest-quality source.** A specialist business and trade publication (level 4)
   relaying a ministry statement (level 1). The ministry's own statement is not in the
   evidence.
4. **Is it established?** The decision is established as an on-record ministry statement,
   reported specifically. This is unlike tcv-17's anonymous, unconfirmed talks. The
   realignment itself is not established:
   - the wording is prospective ("would move", "expected to shift");
   - nothing confirms that cargo actually moved after 1 September;
   - there is no second source.
5. **Materially significant?** If established, yes. "A major route realignment" is on
   the reportable list, and moving about 40% of a state import stream away from a Gulf
   seaport is major. Its GCC relevance is indirect, through Gulf shipping disruption and
   a Gulf gateway losing cargo.
6. **Does the guidance support `report_eligible = true`?** Only if the decision counts as
   the development. The event type allows that: its date is when the change "took effect
   or was decided".
7. **NEW or MONITOR?** Both are consistent with the current definitions:
   - NEW is "a current, sufficiently supported development". An on-record ministry
     decision, reported with specific terms, can meet that.
   - MONITOR is for "unconfirmed developments". Rule 8 prefers MONITOR "where evidence is
     credible but insufficient".
   - A single level-4 relay of a forward-looking decision, with its implementation
     unconfirmed, is fairly read either way. The source hierarchy says what outranks
     what; it does not settle whether one specialist report is sufficient.
8. **Classification: genuinely ambiguous boundary.**
   - There is no fixture-label defect: NEW is a defensible reading of an on-record
     decision.
   - There is no construction defect: the single-source design was deliberate and is
     represented as intended, and no official source was dropped.
   - There is no clear verifier error: its MONITOR follows rule 8 on a reasonable view of
     sufficiency.
   - **No change.**

### Outcome

Neither disagreement is a fixture or evidence defect. No fixture was changed, so no
fixture-correction rerun was due. The final gates are those of run 2:

| Gate | Result | Passed |
|---|---|---|
| Schema reliability | 100% (18/18) | yes |
| Decision accuracy | 94% (17/18) | yes |
| Historical match | 100% (18/18), 0 false positives | yes |
| Event-date accuracy | 93% (13/14) | yes |
| Invented dates | 0 | yes |
| Report eligibility | **89% (16/18)** | **no** |
| Tracking | 100% (18/18) | yes |

**Milestone 5.4 stays implemented but not closed.** Both residual cases sit on the same
boundary: how much single- or secondary-only evidence, or an indirect GCC consequence, is
enough for reporting. Settling that would be a guidance decision, to be made and
re-evaluated across every domain as a change of its own. It is not a fixture correction.

## Known limitations

- **The report-eligibility gate is not met** (89%). Both residual misses are cases where
  Sol weighs single-source or secondary-only evidence more conservatively than the
  labels. Options that would each need their own evaluation, not a quiet second tuning
  round:
  1. strengthen those two fixtures' evidence and re-freeze as v2;
  2. state in the Trade Corridors source hierarchy how much a single established
     secondary report can support;
  3. accept 89% with this analysis.
- **Synthetic, single-snippet evidence,** as in earlier domains. The live run shows real
  evidence is noisier and mostly undated.
- **Non-determinism.** tcv-12's report eligibility changed between runs.
- **The empty-ledger smoke run** exercised no UPDATE or DUPLICATE live. Those are measured
  only by the frozen fixture.
- **Within-run duplication** is large for corridor themes, as above.
