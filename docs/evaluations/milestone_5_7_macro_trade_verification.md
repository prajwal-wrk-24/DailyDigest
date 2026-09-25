# Milestone 5.7 - Macroeconomic & Trade Releases verification baseline

> **Superseded in part (ADR-0026).** MONITOR may now be report-eligible. This domain's verification was re-run against the changed shared prompt; the current labels, results and adjudication are in [`milestone_6_monitor_semantics.md`](milestone_6_monitor_semantics.md).

This is the verification baseline for the Macroeconomic & Trade Release Tracker
(ADR-0024), with the live release-lifecycle check. The first run (v1) got every decision,
match, date, eligibility and tracking label right, with 0 false-positive matches. It
failed one gate, on one invented date. That was a fixture-label defect. `v2` keeps every
v1 input, corrects only that label, and passes every gate. Raw output is in the gitignored
`evals/results/`; this page is the record.

## Configuration

| | |
|---|---|
| Model | `gpt-6-sol`, reasoning effort `high`, through the shared `CandidateVerifier` |
| Prompt | `prompts/verification.md`, shared by every domain and **unchanged** by this milestone |
| Domain guidance | the new `MACROECONOMICS_TRADE` section of `config/materiality.yaml` (registry-as-threshold materiality, stage rules, source hierarchy) |
| Shortlist | the real `shortlist_stories`, recomputed per case: same-release stories first (`SAME_RELEASE`), other indicators' and periods' release stories never offered |
| Validation | `semantic_conflicts` with the release rules (`release_story_ids`) |
| Fixtures | `macro_trade_verification_v1.jsonl` (20 cases, labelled in `2731fa7` before any live call); `macro_trade_verification_v2.jsonl` (`1429967`, one label corrected); `macro_trade_release_lifecycle_v1.jsonl` (7 stages, `2731fa7`) |
| Harness | `python -m daily_digest.verification.evaluate --domain MACROECONOMICS_TRADE [--fixture ...]` - frozen evidence, no search, plans produced and never applied |
| Runs | 2026-09-25 05:42 UTC (v1), 05:45 UTC (v2), 05:47 UTC (lifecycle) |

## Results

| Gate | Threshold | v1 | v2 | Lifecycle |
|---|---|---|---|---|
| Schema reliability | 100% | 100% (20/20) | 100% (20/20) | 100% (7/7) |
| Verification decision | ≥ 90% | 100% (20/20) | 100% (20/20) | 100% (7/7) |
| Historical match | ≥ 90% | 100% (20/20) | 100% (20/20) | 100% (7/7) |
| Event date | ≥ 90% | 100% (18/18) | 100% (19/19) | 100% (7/7) |
| Report eligibility | ≥ 90% | 100% (20/20) | 100% (20/20) | 100% (7/7) |
| Tracking decision | ≥ 90% | 100% (20/20) | 100% (20/20) | 100% (7/7) |
| Invented dates | = 0 | **1** (of 2) | 0 (of 1) | not measurable (every stage is dated) |
| False-positive matches | reported | 0 | 0 | 0 |
| Missed matches / shortlist misses | reported | 0 / 0 | 0 / 0 | 0 / 0 |
| Semantic (contradiction) failures | reported | 0 | 0 | 0 |

No repair attempt was needed in any run: 20, 20 and 7 model calls.

**Usage:**

| | v1 | v2 | Lifecycle |
|---|---|---|---|
| Input tokens | 56,253 (15,600 cached) | 56,253 (56,193 cached) | 20,187 (9,524 cached) |
| Output tokens (reasoning) | 8,607 (4,381) | 10,171 (5,939) | 3,389 (1,907) |
| Time per case | 8.3 s | 9.5 s | 8.6 s |

Estimated cost reads $0.00 because no pricing is configured, not because the runs were
free.

## Calibration (the one round)

**The v1 failure** was an invented date on mtv-11 (`source_problem_unconfigured_forecaster`).
The candidate carried an ICAEW/Oxford Economics GCC forecast mislabelled as the IMF's.
Sol rejected it correctly, and returned 17 September 2026 as the event date. The null
label claimed the evidence establishes no date. But the evidence says the forecast was
made "on 17 September 2026".

**Classification: fixture-label defect.** The date is not fabricated precision; it is
stated in the evidence. A rejected development can still have a known date. No
verification rule, prompt or gate is at fault.

**Correction:** `macro_trade_verification_v2.jsonl` keeps every v1 candidate, evidence
item and prior story. It changes only mtv-11's `event_date` label, to 2026-09-17.
`tests/test_macro_trade_pipeline.py` pins that nothing else differs. v2 was run once. It
remains a valid invented-date check: mtv-12, whose evidence dates only the cabinet
decision and not the FDI figure the candidate reports, returned null.

## What the fixture covers

| Case | Situation | Prior stories | Expected | Shortlisted |
|---|---|---|---|---|
| mtv-01 | IMF UAE GDP forecast for 2027 | UAE GDP 2026 | NEW | none - 2026 is another period |
| mtv-02 | Forecast tracked, official figure arrives (Kuwait 2025) | Kuwait GDP 2025 (IMF) | UPDATE | same release |
| mtv-03 | Revised forecast, same institution (World Bank, Saudi 2026) | Saudi GDP 2026, 2027 | UPDATE 2026 | 2026 only |
| mtv-04 | Second institution's forecast (IMF, GCC 2026) | GCC GDP 2026 (World Bank) | UPDATE | same release |
| mtv-05 | Flash estimate tracked, final figure arrives | Saudi GDP Q2 2026 | UPDATE | same release |
| mtv-06 | Official figure revised (FCSC Q1) | UAE GDP Q1 2026, 2026 | UPDATE Q1 | Q1 only |
| mtv-07 | Same indicator, next month (UAE PMI August) | UAE PMI July | NEW | none |
| mtv-08 | Same CPI release, secondary outlet | Saudi CPI August | DUPLICATE | same release |
| mtv-09 | Same trade release, wire | UAE non-oil trade H1 | DUPLICATE | same release |
| mtv-10 | Recent article repeating last quarter's Dubai GDP | - | STALE | none |
| mtv-11 | Unconfigured forecaster mislabelled as the IMF | - | REJECT | none |
| mtv-12 | Cabinet investment-law change quoting FDI figures | - | REJECT (Government & Regulation's) | none |
| mtv-13 | Official figure, no prior forecast (Oman Q2) | - | NEW | none |
| mtv-14 | Preliminary estimate (Abu Dhabi Q2) | - | NEW | none |
| mtv-15 | Tracked CBUAE forecast reported again | UAE GDP 2026, Q1 2026 | DUPLICATE 2026 | 2026 only |
| mtv-16 | Quarterly figure; only annual stories tracked | Saudi GDP 2026, 2027 | NEW | none - granularity differs |
| mtv-17 | Small move (Qatar PMI 51.4 to 51.5) | - | NEW, reportable, tracked | none |
| mtv-18 | Annual FDI release (UNCTAD) | - | NEW | none |
| mtv-19 | Next year's forecast (Kuwait 2026) | Kuwait GDP 2025 | NEW | none |
| mtv-20 | Minister restating the ministry's tracked forecast | Saudi GDP 2027, 2026 | DUPLICATE 2027 | 2027 only |

The "Shortlisted" column is the real shortlist's output, pinned in
`tests/test_macro_trade_pipeline.py`. Wrong-period links are structurally impossible
here: the verifier never sees another period's release story, so a 0 false-positive
match count is enforced by construction as well as measured.

Materiality semantics held. mtv-17, a 0.1-point PMI move, was judged NEW, reportable and
worth tracking: the registry, not the size of the move, is the threshold.

## Release lifecycle (`macro_trade_release_lifecycle_v1`)

The fixture follows UAE GDP for 2025 stage by stage. Each case's prior stories are the
story as the earlier stages left it.

| Stage | Case | Candidate | Expected | Live |
|---|---|---|---|---|
| Forecast | mtl-01 | IMF, Oct 2024: 5.1% | NEW (opens `uae-gdp\|2025`) | NEW |
| Second institution | mtl-02 | CBUAE, Dec 2024: 4.5% | UPDATE | UPDATE |
| Revised forecast | mtl-03 | IMF, Apr 2025: 4.0% | UPDATE | UPDATE |
| Official figure | mtl-04 | FCSC, May 2026: 4.4% (3.8% in 2024) | UPDATE | UPDATE |
| Revised figure | mtl-05 | FCSC, Sep 2026: 4.6% | UPDATE | UPDATE |
| Next period | mtl-06 | CBUAE forecast for 2026 | NEW (`uae-gdp\|2026`) | NEW |
| Duplicate coverage | mtl-07 | a daily reporting the 4.6% revision | DUPLICATE | DUPLICATE |

**Deterministic proof** (`tests/test_release_lifecycle.py`). The tests replay the labelled
verdicts through the real shortlist, validation, mutation planning, CREATE preflight and
ledger. The target story always comes from the shortlist, not from fixture ids. They pin:

- stages 1-5 are one story with five release milestones in order, and stage 6 is a
  second story;
- stage 7 changes nothing;
- the story alone reconstructs:
  - original expectations (IMF 5.1, CBUAE 4.5);
  - latest expectations (IMF 4.0, CBUAE 4.5);
  - the official figure 4.4 and its revision 4.6;
  - `ABOVE_EXPECTATION` against both latest forecasts, measure for measure;
- the stated previous value (3.8% for 2024) is kept on the official figure's milestone,
  and no 2024 story exists.

The figures are synthetic but internally consistent.

## Known limits

- The stage is the extractor's reading. The verifier records disagreements in
  `evidence_conflicts` but does not relabel (see the retrieval baseline's Oman case).
- Two first stages of one untracked period in a single run collide in the CREATE
  preflight, and the batch waits for a person (ADR-0024). Two institutions' forecasts on
  the same day are the realistic case.
