# Milestone 5.7 - Macroeconomic & Trade Releases extraction baseline

This is the extraction and cross-domain routing baseline for the Macroeconomic & Trade
Release Tracker (ADR-0024). The first extraction run passed every quality gate but failed
schema reliability. After the one calibration round it passed every gate. Routing passed
first time. Raw run output lives in the gitignored `evals/results/` and is not an archive;
this page is the record. Judge later changes to the prompt, taxonomy, indicator registry
or model against these numbers.

## Configuration

| | |
|---|---|
| Model | `gpt-6-luna` (OpenAI Responses API, through the shared `OpenAIProvider`); no reasoning effort configured for this stage |
| Extractor | the shared `CandidateExtractor`. It gets the Macroeconomic & Trade Releases profile, `corridors.for_domain(MACROECONOMICS_TRADE)` (the three maritime lanes, context only) and the indicator registry (`profile.indicators_for`). That switches on `ReleaseExtractionOutcome`, the registry context block and release assembly. |
| Fixture | `evals/cases/macro_trade_extraction_v1.jsonl`, version 1: 30 cases (22 releases, 8 not) |
| Routing fixture | `evals/cases/macro_trade_routing_v1.jsonl`, version 1: 8 cases, 18 checks |
| Prompt | `prompts/macroeconomics_trade_extraction.md` - as committed in `2731fa7` (run 1), then with the calibration of `1429967` (run 2) |
| Taxonomy | the 4 `MACROECONOMICS_TRADE` release-stage types in `config/event_types.yaml`, no fallback |
| Registry | `config/economic_indicators.yaml`: 18 issuers, 20 indicators |
| Labelling | every label committed in `2731fa7`, before any live call; no label was changed afterwards |
| Harness | `python -m daily_digest.extraction.evaluate --domain MACROECONOMICS_TRADE` and `python -m daily_digest.extraction.routing --fixture evals/cases/macro_trade_routing_v1.jsonl` |
| Runs | 2026-09-25 05:35 UTC (run 1), 05:38 UTC (run 2, after calibration), 05:39 UTC (routing) |

## Gates

The Milestone 3 and 5 gates applied unchanged. Four release gates were added **before the
first run** (`extraction/evaluation.py`, `RELEASE_GATE`):
- release-stage accuracy, indicator accuracy and reference-period accuracy, each at least
  90%;
- invented previous values at zero - a figure carrying a previous value on a case whose
  result states none.

Issuer accuracy is reported but not gated. No gate was changed after a run.

## Results

| Gate | Threshold | Run 1 | Run 2 (after calibration) | Passed |
|---|---|---|---|---|
| Schema reliability | 100% | **70% (21/30)** | 100% (30/30) | yes (run 2) |
| Relevant-event recall | ≥ 90% | 100% (13/13 valid) | 100% (22/22) | yes |
| Candidate precision | ≥ 80% | 100% (13/13) | 100% (22/22) | yes |
| Event-type (stage) accuracy | ≥ 85% (release gate 90%) | 100% (13/13) | 100% (22/22) | yes |
| Indicator accuracy | ≥ 90% | 100% (13/13) | 100% (22/22) | yes |
| Reference-period accuracy | ≥ 90% | 100% (13/13) | 100% (22/22) | yes |
| Invented dates | = 0 | 0 | 0 | yes |
| Invented previous values | = 0 | 0 | 0 | yes |
| Issuer accuracy (reported) | - | 100% (13/13) | 100% (22/22) | - |
| Cross-domain routing | 100% | - | 100% (18/18) | yes |

In run 2 there were no provider failures, schema failures or retries. What else held:

- **Event dates:** the extracted date matched the label in all 21 labelled candidates. The
  one release with no stated date (mte-25, the Saudi PMI) returned none.
- **The publication-date vs reference-period trap** (mte-22) held: Qatar's Q1 2026 GDP,
  published by the NPC on 31 August and reported on 1 September, gave period `2026-Q1`
  and event date 2026-08-31.
- **The quarterly vs annual trap** (mte-23) held: a Q2 2026 GDP release that also quotes
  2025's annual growth gave `2026-Q2`.
- **Units:** "AED1.937 trillion" became 1937 in `value-aed-bn`. USD figures stayed out of
  AED measures.

**Previous comparable values.** Every stated previous value was captured with its period
(8 of 8 cases), and none was invented on the 14 cases that state none:

| Case | Stated | Captured |
|---|---|---|
| mte-04 Oman Q2 GDP | 3.0% in Q1 2026 | `real-growth-yoy-pct` 5.1, previous 3.0 for `2026-Q1` |
| mte-06 Saudi CPI | unchanged from 1.8% in July | 1.8, previous 1.8 for `2026-07` |
| mte-07 UAE PMI | from 52.7 in July | 55.3, previous 52.7 for `2026-07` |
| mte-09 Saudi non-oil exports | from SAR 25.1 billion in July 2025 | 27.4, previous 25.1 for `2025-07` |
| mte-10 UAE non-oil trade | AED1.713 trillion in H1 2025 | 1937, previous 1713 for `2025-H1` |
| mte-12 UAE FDI | USD 45.6 billion in 2024 | 48.2, previous 45.6 for `2024` |
| mte-24 Qatar PMI | from 51.4 in July | 51.5, previous 51.4 for `2026-07` |
| mte-26 Saudi FDI | SAR 21.9 billion in Q2 2025 | 22.4, previous 21.9 for `2025-Q2` |

The two traps held:
- the revised forecast's "from 3.5%" (mte-02) is the same period's earlier forecast, not
  a previous-period value, and was left out;
- the revision's replaced 3.0% (mte-05) was left out too.

**Usage (run 2):**

| | Extraction |
|---|---|
| Model calls | 30 |
| Input tokens | 172,429 (84,883 cached) |
| Output tokens | 11,724 |
| Time | 3.77 s average per call, 113 s in total |

Run 1 used 119,967 input and 7,408 output tokens. The estimated cost reads $0.00 because
no per-token pricing is configured in `config/models.yaml`, not because the runs were
free.

## Calibration (the one round)

**Failure classification.** All nine run-1 failures were the same `ValidationError`:
`CandidateEvent.reason_for_candidate` must have at least one character, and the model
returned it empty. The cases were mte-01, 06, 10, 11, 13, 15, 23, 24 and 25.

The prompt never asked for a reason, while it asked for every release field in detail.
None of the brief's failure classes (indicator, geography, period, stage, source,
matching, judgement) applies: this is a **prompt contract defect**. It is general to the
domain, not specific to any case.

**Correction** (`1429967`): one numbered rule asks for one sentence naming the indicator,
the issuer and the stage. Nothing else changed: no label, no gate, no fixture input.

Run 2 is the accepted baseline. Its precision and recall are over all 22 releases, not
the 13 that validated in run 1.

## What the fixture covers

| Category | Case | Expected |
|---|---|---|
| GDP forecast (CBUAE, 2026 of 2026-27) | mte-01 | FORECAST `uae-gdp` `2026` `cbuae` |
| Revised GDP forecast (World Bank, Saudi) | mte-02 | FORECAST `saudi-gdp` `2026` `world-bank` |
| Preliminary GDP estimate (GASTAT flash) | mte-03 | ESTIMATE `saudi-gdp` `2026-Q2` |
| Actual GDP release (Oman NCSI) | mte-04 | ACTUAL `oman-gdp` `2026-Q2` |
| Revision of actual (FCSC Q1) | mte-05 | REVISION `uae-gdp` `2026-Q1` |
| CPI release | mte-06 | ACTUAL `saudi-cpi` `2026-08` |
| PMI release (UAE) | mte-07 | ACTUAL `uae-pmi` `2026-08` |
| Industrial production (preliminary) | mte-08 | ESTIMATE `saudi-industrial-production` `2026-07` |
| Merchandise and non-oil trade | mte-09 | ACTUAL `saudi-merchandise-trade` `2026-07` |
| Non-oil trade (UAE, announced by the Prime Minister) | mte-10 | ACTUAL `uae-non-oil-trade` `2026-H1` `uae-government` |
| Emirate monthly trade (Abu Dhabi) | mte-11 | ACTUAL `abu-dhabi-non-oil-trade` `2026-06` |
| FDI release (UNCTAD) | mte-12 | ACTUAL `uae-fdi` `2025` |
| Dubai indicator | mte-13 | ACTUAL `dubai-gdp` `2026-Q1` `dsc` |
| Abu Dhabi indicator (preliminary) | mte-14 | ESTIMATE `abu-dhabi-gdp` `2026-Q2` |
| GCC regional forecast (IMF) | mte-15 | FORECAST `gcc-gdp` `2026` |
| Old figure repeated in a new article (minister's speech) | mte-16 | no candidate |
| Economist opinion | mte-17 | no candidate |
| Generic outlook | mte-18 | no candidate |
| Unconfigured private forecast (ICAEW/Oxford Economics) | mte-19 | no candidate |
| Corporate result | mte-20 | no candidate |
| Policy change (Investment Law) - Government & Regulation's | mte-21 | no candidate |
| Publication date vs reference period | mte-22 | ACTUAL `qatar-gdp` `2026-Q1`, dated 31 Aug |
| Quarterly vs annual | mte-23 | ACTUAL `saudi-gdp` `2026-Q2` |
| PMI with a stated previous (QFC) | mte-24 | ACTUAL `qatar-pmi` `2026-08` |
| PMI with no stated date (Riyad Bank) | mte-25 | ACTUAL `saudi-pmi` `2026-08`, undated |
| Quarterly FDI (GASTAT) | mte-26 | ACTUAL `saudi-fdi` `2026-Q2` |
| Unconfigured indicator (Kuwait CPI) | mte-27 | no candidate |
| Tenant investment - Economic Zones' | mte-28 | no candidate |
| Ministry budget forecast (Saudi MoF) | mte-29 | FORECAST `saudi-gdp` `2027` `saudi-mof` |
| IMF Article IV forecast (Kuwait) | mte-30 | FORECAST `kuwait-gdp` `2026` `imf` |

The fixture's figures and outlets are plausible but synthetic (`example-*` domains). The
official issuer domains are the verified ones in the registry.

## Cross-domain routing

Each owner accepted its case and the other domain rejected it (18/18):

| Case | Owner | Checked against |
|---|---|---|
| mtr-01 quarterly FDI statistics | Macro | Government & Regulation |
| mtr-02 Investment Law amendments quoting FDI figures | Government & Regulation | Macro |
| mtr-03 tenant investment in KEZAD, "adds to FDI" | Economic Zones | Macro |
| mtr-04 DHL logistics hub citing trade growth | Logistics | Macro |
| mtr-05 Hafeet Rail first commercial freight | Trade Corridors | Macro |
| mtr-06 UAE H1 non-oil trade release | Macro | Trade Corridors, Logistics |
| mtr-07 customs duty cut citing export growth | Government & Regulation | Macro |
| mtr-08 UAE FDI aggregate (UNCTAD) | Macro | Economic Zones, Government & Regulation |

## Known limits

- **One result, one release.** A result covering several indicators or periods yields the
  one its headline is about, or the earliest open period of a multi-year forecast
  (ADR-0024). The fixture's multi-period cases (mte-01, mte-15, mte-30) each expect that
  one.
- **The stage is the extractor's reading of the text.** Outlets sometimes call an official
  figure "preliminary" (see the retrieval baseline's Oman case).
