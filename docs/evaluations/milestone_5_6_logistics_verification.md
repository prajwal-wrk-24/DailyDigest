# Milestone 5.6 - Logistics verification baseline

> **Superseded in part (ADR-0026).** MONITOR may now be report-eligible. This domain's verification was re-run against the changed shared prompt; the current labels, results and adjudication are in [`milestone_6_monitor_semantics.md`](milestone_6_monitor_semantics.md).

**Status: every gate passes on the adjudicated fixture (v3), in one run. M5.6 can close.**

The history:
- The first run on v1 scored 16/20.
- A calibration round then produced v2, which added evidence after the run and scored
  20/20.
- A closeout adjudication (below) found that all four v1 misses were **label** defects
  under the policy that existed before the run, and **rejected v2**.
- v3 keeps every v1 input byte for byte and corrects only those four labels. It was run
  once.

Raw output is in the gitignored `evals/results/`; this page is the record. The verifier
prompt is shared, so compare any later verifier, prompt or materiality change against this
page *and* every other domain's baseline.

## Configuration

| | |
|---|---|
| Model | `gpt-6-sol`, reasoning effort `high`, through the shared `OpenAIProvider` |
| Verifier | the shared `CandidateVerifier` and the shared `prompts/verification.md` (unchanged) |
| Guidance | `materiality.yaml` `LOGISTICS`, including the source hierarchy |
| Shortlist | the shared entity key; logistics providers are `competitors.yaml` entries (ADR-0021), then zones, then known aliases; plus the corridor key; limit 5 |
| Fixtures | v1 (first run, the record); v2 (rejected at adjudication, kept as a record only); **v3 (the default)**: v1's inputs with four corrected labels. 20 cases over one shared 10-story ledger |
| Labelling | v1 labels were committed in `b4818f1`, before any live call. The v3 labels were committed before v3's single run, and a test pins that v3's inputs equal v1's. |
| Harness | `python -m daily_digest.verification.evaluate --domain LOGISTICS` |
| Runs | v1 at 2026-09-24 19:07 UTC (exit 1); v2 at 19:14 UTC (exit 0, superseded); v3 at 2026-09-25 02:39 UTC (exit 0) |

The 10 stories are:
1. DHL Supply Chain's Sulay multi-user hub in Riyadh (announced);
2. Kuehne+Nagel's Dubai e-commerce fulfilment centre (under construction);
3. Aramex's agreed acquisition of Tamkeen Freight (awaiting approval);
4. CEVA Logistics' Falcon Motors inbound contract;
5. DHL Supply Chain's Jebel Ali cold-chain hub (opened);
6. GWC's Logistics Village Qatar expansion;
7. the ROSHN and Agility Logistics Parks Jeddah joint venture;
8. **an Economic Zones story**: ParcelPoint's regional distribution centre in Dubai South
   (`TENANT_INVESTMENT`);
9. Aramex's Noon fulfilment contract in Saudi Arabia;
10. AD Ports Group's agreed acquisition of MBS Logistics.

Three candidates name a provider differently from the story they match:
- "DHL" for "DHL Supply Chain" (lgv-02, lgv-06);
- "Kuehne + Nagel" for "Kuehne+Nagel" (lgv-03).

They share an entity **only** through the registry, and a test pins that. Every expected
match is shortlisted under the production key.

## Results

| Gate | Threshold | v1 (first run) | v2 (rejected) | Passed (v2) |
|---|---|---|---|---|
| Schema reliability | 100% | 100% (20/20) | 100% (20/20) | yes |
| Decision accuracy | ≥ 90% | **80% (16/20)** | 100% (20/20) | yes |
| Historical match accuracy | ≥ 90% | 100% (20/20) | 100% (20/20) | yes |
| Event-date accuracy (where measurable) | ≥ 90% | **87% (13/15)** | 100% (15/15) | yes |
| Invented dates | = 0 | 0 (5 undated, 5 null) | 0 (5 undated, 5 null) | yes |
| Report eligibility | ≥ 90% | **80% (16/20)** | 100% (20/20) | yes |
| Tracking | ≥ 90% | 95% (19/20) | 100% (20/20) | yes |
| False-positive matches (reported) | - | **0** | **0** | |

Neither run had a semantic contradiction or a repair attempt.

**Usage:**

| | v1 | v2 |
|---|---|---|
| Sol calls | 20 | 20 |
| Input tokens | 68,650 (8,634 cached) | 69,106 (59,665 cached) |
| Output tokens | 10,797 (6,720 reasoning) | 8,479 (4,398 reasoning) |
| Time | 13.2 s average per case, 264.8 s in total | 9.1 s average per case, 181.9 s in total |

Mutation plans were produced (CREATE, UPDATE, NONE) and not applied.

## Calibration round (v2) - superseded; see the closeout adjudication below

The four v1 misses were classified before anything changed:

| Case | v1 verdict | Classification | Why |
|---|---|---|---|
| lgv-15 reportable-not-trackable contract | MONITOR, not reportable (tracking correct) | fixture defect: source/evidence | The only evidence was one general-media report, and the verifier asked for customer or provider confirmation. |
| lgv-16 trackable phased campus | MONITOR, not reportable (tracking correct) | fixture defect: source/evidence | The only evidence was one trade report of an unconfigured company. |
| lgv-19 same customer, new contract | MONITOR, no date (no false link to the Saudi Noon story) | fixture defect: source/evidence | The only evidence was one general-media report. |
| lgv-17 first-party vs secondary conflict | REJECT | fixture defect: construction | The candidate claimed an *opening* that the first-party source contradicts. |

**The three source/evidence cases.** The domain's own source hierarchy says general media
"is for discovery and corroboration only". Declining to report on one such report is that
guidance applied, not a misjudgement. In each case the verifier got right the dimension
the case was built to test. Every expected-NEW case in the other domains' fixtures carries
a first-party or wire source. The one that did not, Trade Corridors' tcv-18, is one of
that milestone's two residual ambiguities.

**The construction case.** Rejecting the opening claim was correct, because a verifier
does not re-type a candidate. The established conflict case (Economic Zones' ezv-17)
conflicts on details under one event type.

**Correction.** `logistics_verification_v2.jsonl` changes the inputs of these four cases
only:
- a first-party source for lgv-15, 16 and 19;
- lgv-17 rebuilt as the announcement it is: 60,000 vs 45,000 sqm, and 10 vs 12 September,
  in the ezv-17 pattern.

Every id and every expected label is unchanged. No prompt, materiality, taxonomy, config
or gate changed.

**Caveat.** The v2 score is on a fixture corrected after its first run, so it is weaker
evidence than a first-run pass. The finding it leaves is real and worth carrying forward:
**the verifier will not report a logistics development on a lone secondary report**. In
production the evidence gatherer aims a `site:` query at a configured provider's own
domain, which usually supplies that confirmation. For an unconfigured company it may not.

## Closeout adjudication (supersedes the calibration above)

The four v1 misses were re-examined against the frozen v1 record and the policy that
existed before the run:
- the Logistics materiality guidance and source hierarchy as of `4a0a555`;
- the shared `prompts/verification.md`, unchanged since M5.

The v2 result was set aside while doing so.

**Was the lone-source setup deliberate?** Yes. The fixture generator wrote lgv-15, 16 and
19 each as a closed one-item evidence list. That is the same construction as lgv-11, 12
and 14, whose single item is first-party. Nothing indicates an omitted item: there is no
placeholder, stray reference or second URL. There is therefore no objective basis for
calling v2's added first-party sources a correction of accidental omission.

**The policy that applies:**
- the Logistics hierarchy: general media "is for discovery and corroboration only", and
  "for a contract, the customer's own announcement establishes the customer's
  commitment";
- the shared rule: "Where evidence is credible but insufficient, prefer MONITOR over
  NEW";
- the shared REJECT definition, which includes a claim "contradicted by stronger
  evidence".

| | lgv-15 | lgv-16 | lgv-17 | lgv-19 |
|---|---|---|---|---|
| Intended test | reportable, not trackable contract | trackable phased campus | first-party vs secondary conflict | same provider and customer, new contract elsewhere (not a renewal or UPDATE) |
| v1 evidence | one report, Example Retail News | one report, Example Saudi Economy | Example Business Daily says "opened, 60,000 sqm"; Kuehne+Nagel says "will build, 45,000 sqm, opening 2028" | one report, Example Gulf Business |
| Strongest source | a retail-industry outlet: neither provider, customer, wire nor logistics trade press | regional general business media | the provider's own announcement | regional general business media |
| Sufficient under the pre-existing hierarchy? | no: no customer or provider confirmation of the contract | no | yes, and it contradicts the candidate | no |
| Decision that follows | MONITOR | MONITOR | REJECT: the opening is contradicted by stronger evidence. The announced project is a different development that this candidate does not assert. | MONITOR |
| report_eligible | false | false | false | false |
| v1 label consistent? | no (NEW, reportable) | no (NEW, reportable) | no (NEW, reportable, tracked, dated to the announcement, which would open a story asserting an opening) | no (NEW, reportable) |
| What v2 changed | added a DHL first-party release | added a Najm first-party release | rewrote the candidate as the announcement, and the secondary as a details-only conflict | added an Aramex first-party release |
| v2 change was | evidence strengthening after observing model behaviour | the same | changing the case's inputs to fit the original label (the conflict was deliberate: the v1 summary reads "is reported as open") | evidence strengthening after observing model behaviour |
| v2 accepted? | **rejected** | **rejected** | **rejected** | **rejected** |
| Classification | fixture-label defect | fixture-label defect | fixture-label defect (the inputs are well formed and realistic: a false secondary report contradicted by the company) | fixture-label defect |

**Corrected labels (v3):**
- lgv-15: MONITOR, not reportable, not tracked; the evidence says no further phases or
  milestones.
- lgv-16: MONITOR, not reportable, tracked; a phased campus with future milestones.
- lgv-17: REJECT, not reportable, not tracked; no date, because the claimed opening did
  not happen.
- lgv-19: MONITOR, not reportable, tracked; a rollout still ahead.

Each date the evidence states for the reported development is kept, as the labelling rule
requires. The tracking labels follow from each case's own evidence, not from any verdict.
No input changed.

**The v3 run (once):**

| Gate | Threshold | v3 | Passed |
|---|---|---|---|
| Schema reliability | 100% | 100% (20/20) | yes |
| Decision accuracy | ≥ 90% | 100% (20/20) | yes |
| Historical match accuracy | ≥ 90% | 100% (20/20) | yes |
| Event-date accuracy | ≥ 90% | 100% (14/14) | yes |
| Invented dates | = 0 | 0 (6 undated, 6 returned null) | yes |
| Report eligibility | ≥ 90% | 100% (20/20) | yes |
| Tracking | ≥ 90% | 95% (19/20) | yes |
| False-positive matches | - | 0 | |

Usage: 20 Sol calls; 68,650 input tokens (5,033 cached); 11,672 output tokens (7,629
reasoning); 10.8 s average per case, 215.5 s in total.

**The one miss is lgv-15's tracking.** The verifier chose to follow the unconfirmed
contract "for independent confirmation". Its v1 run on the identical input chose not to
track. The label (not tracked) was fixed before the run and stands. It is a borderline
judgement on which the verifier itself varies between runs, and it is recorded rather than
tuned.

**Consequences for coverage.** No case now exercises "reportable but not trackable"; lgv-15
was meant to and cannot on its evidence. The fixture test was relaxed for that one
assertion, and the gap is recorded here. The v2 20/20 is **not** a valid baseline, and
nothing below that cites v2 should be read as one.

## Historical matching

The traps below all put a related story in front of the verifier through a shared entity
(10 trap cases in total). Every one was ruled out correctly in both runs:

| Case | Trap | Outcome |
|---|---|---|
| lgv-11 | same provider (CEVA), different customer (Nordwind vs Falcon) | NEW, no match |
| lgv-12 | same provider (DHL Supply Chain), different facility (Dammam vs Riyadh) | NEW, no match |
| lgv-14 | same acquirer (AD Ports Group), different target (Najd Cargo vs MBS) | NEW, no match |
| lgv-19 | same provider **and** customer (Aramex, Noon), new contract in another country | MONITOR, no match (v1 and v3) |
| lgv-04 | a new acquisition, with Aramex's pending acquisition shortlisted first | NEW, no match |
| lgv-07 | an old GWC park featured again, with a GWC story in front | STALE, dated 14 March 2018 |
| lgv-18 | a routine renewal, with DHL Supply Chain stories in front | REJECT |

**Lifecycles.**
- **Facility.** The construction start (lgv-02) and the start of operations (lgv-03) each
  UPDATEd their facility story, through the aliases.
- **Acquisition.** The completion (lgv-05) UPDATEd Aramex's agreed acquisition, not
  another Aramex story.
- **Cross-domain.** A Logistics candidate for ParcelPoint's Dubai South DC opening
  (lgv-13) UPDATEd the Economic Zones tenant story. The one ledger kept one story for one
  facility seen by two domains.

A company is a reason to compare, never a match.

## Live smoke test

`python -m daily_digest.verification.smoke --domain LOGISTICS --max-candidates 8`, plans
only. It ran six queries: DHL Group, DSV and Aramex, plus three themes (logistics hubs,
contract logistics, distribution centres). It ran twice, before and after adding GWC's
evidenced group names as aliases (below).

| | Run 1 (19:14 UTC) | Run 2 (19:25 UTC, with the GWC aliases) |
|---|---|---|
| Raw results / unique pages | 31 / 31 | 31 / 31 |
| Luna candidates | 4 | 3 |
| Consolidated groups | 3 | 2 |
| Verifier decisions | NEW 2, STALE 1 | MONITOR 1, STALE 1 |
| Reportable / trackable | 2 / 1 | 0 / 1 |
| Mutation plans | 1 CREATE (ACTIVE), 2 NONE | 1 CREATE (MONITORING), 1 NONE |
| CREATE collisions | 0 (preflight clear) | 0 (preflight clear) |
| Errors | 0 | 0 |
| Searches (Brave) | 6 discovery + 8 evidence | 6 discovery + 6 evidence |
| Luna | 31 calls, 88,718 in / 8,211 out, 113.6 s | 31 calls, 88,718 in / 7,634 out, 110.4 s |
| Sol | 3 calls, 12,457 in / 2,074 out (1,258 reasoning), 32.1 s | 2 calls, 8,543 in / 1,655 out (1,245 reasoning), 26.3 s |
| Wall time | 154 s | 141 s |

**What the live runs showed:**

- **One GWC development, two names (run 1).** GWC's two new UAE subsidiaries were
  reported as "GWC" and as "GWC Group". "GWC Group" was not an alias, so consolidation kept
  the copies apart.
  - The "GWC" group's evidence included a `site:gwclogistics.com` query. It found GWC's
    earlier release, and the verdict was STALE.
  - The other copy's entity string, "Gulf Warehousing Company (GWC Group)", matched no
    registry entry. It got no primary-source query, missed that release, and was judged
    NEW and trackable, so a CREATE was planned.
  - GWC's own releases name the company "Gulf Warehousing Company Q.P.S.C. (GWC Group)",
    so `GWC Group` and `Gulf Warehousing Company Q.P.S.C.` were added as exact aliases,
    with the release cited (commit `a04d45f`).
  - In run 2 the two copies grouped and were verified once, as STALE.
  - The combined "Name (Alias)" string still resolves to nothing. ADR-0020 rejects parsing
    it, and a test pins that. This is recorded as a known limitation.
- **The Aramex warehouse expansion (run 2) was MONITOR.** It was a reported expansion
  target with no committed facility.
- **DHL's Bahrain-Johannesburg air lane (run 1) was NEW, reportable, not trackable.**
- **Dior's regional DC at Dubai South (9 pages) was not extracted.** This is consistent
  with the boundary: a brand's own DC in a zone is an Economic Zones tenant development,
  not a logistics provider's. It is also 7,200 sqm.
- **DHL Global Forwarding's CIO appointment was not extracted.**

The canonical `state/story_ledger.jsonl` was checked by SHA-256 before and after every
run and is unchanged. Both `mutation_preflight.json` files reported `clear`.

## Within-run duplicates and the CREATE preflight

The M5.4.1 layers are unchanged. **No consolidation rule was changed in this milestone.**
The deterministic logistics cases pass under the existing rules. The frozen
`within_run_consolidation_v1` fixture is untouched and still passes.

New deterministic tests in `tests/test_logistics_pipeline.py` cover within-run grouping:
- one Riyadh hub from the provider, a ministry account and trade press ("DHL Supply
  Chain", "DHL", "DHL Group") forms one group, represented by the provider's own release;
- one contract reported by the customer and by the provider forms one group;
- "Kuehne+Nagel" and "Kuehne + Nagel" copies form one group, and never do without the
  registry;
- these stay apart:
  - the same provider's three different facilities, including DHL Express vs DHL Supply
    Chain;
  - the same customer's contracts with two providers;
  - one provider's same-day contracts with two customers;
  - an acquisition agreement and its completion.

They also cover the CREATE preflight and lifecycles:
- two CREATEs for one hub that consolidation keeps apart are refused whole by the
  preflight, and nothing is written;
- two independent CREATEs by one provider are both written;
- a facility lifecycle (announce, construction, completion, operations, expansion) and an
  acquisition lifecycle (agreed, approved, completed) each make one CREATE followed by
  UPDATEs to one story. The stages are reported under different names of the same
  company. Another story by the same provider is left untouched.

## Other domains

No shared prompt, materiality or verifier change was made, so no other domain was re-run.
A before/after snapshot of every existing domain's deterministic model-facing inputs (455
items) was identical. It covered:
- query sets;
- every verification-fixture shortlist and verification query;
- extraction inputs and source classification.

`tests/test_logistics_pipeline.py` pins the same, with and without the logistics entries.
The Shipping golden inputs are untouched. Trade Corridors remains **IMPLEMENTED - CLOSURE
DEFERRED** at its 89% report-eligibility result.

## Known limitations

- **The final fixture was adjudicated after the first run.** Only labels changed, each on the pre-existing policy, and v3 was run once. It is still a post-run correction, which the history above records.
- **No case exercises reportable but not trackable** (see the adjudication).
- **Lone secondary reports are not reported.** An unconfigured company's development
  seen only in trade press will tend to MONITOR.
- **Combined entity strings escape identity.** An entity written "Name (Alias)" is
  compared as a new name. In run 1 of the smoke this caused one wrong NEW (and would have
  caused a CREATE). A general fix, such as a prompt rule to name each entity once or
  deterministic splitting of parenthesised names, touches every domain and ADR-0020. It is
  left for a decision. *Resolved in M5.6.1 (ADR-0022): the form resolves when both parts
  name the same entry. See `milestone_5_6_1_name_alias_normalization.md`.*
- **Overlap with Economic Zones.** EZ's unchanged `TENANT_INVESTMENT` still names "a
  logistics or distribution centre in a zone". A provider's zone facility can therefore be
  seen by both domains. The shared ledger resolves the second sighting (lgv-13), but only
  once the first has been tracked.
- **The live smoke was small.** 31 pages, and 3 then 2 verified developments.
