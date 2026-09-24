# Milestone 5 - Government & Regulation extraction baseline

The accepted extraction baseline for the Government & Regulation monitoring domain. Raw
run output lives in the gitignored `evals/results/` and is not an archive; this page is
the record. Judge later changes to the prompt, taxonomy or model against these numbers.

## Configuration

| | |
|---|---|
| Model | `gpt-6-luna` (OpenAI Responses API, via the shared `OpenAIProvider`) |
| Extractor | the shared `CandidateExtractor`, Government & Regulation profile |
| Fixture | `evals/cases/government_regulation_extraction_v1.jsonl` - 19 cases (12 candidates, 7 not) |
| Prompt | `prompts/government_regulation_extraction.md` as committed in `610579a` |
| Taxonomy | the 8 Government & Regulation types in `config/event_types.yaml` (ADR-0015) |
| Labelling | every label committed in `129229a` before any live call |
| Harness | `python -m daily_digest.extraction.evaluate --domain GOVERNMENT_REGULATION` |
| Run | 2026-09-23 11:41 UTC, one run, exit code 0 |

## Results

Same methodology and gates as Milestone 3. No gate was changed.

| Gate | Threshold | Result | Passed |
|---|---|---|---|
| Schema reliability | 100% | 100% (19/19) | yes |
| Relevant-event recall | ≥ 90% | 100% (12/12) | yes |
| Candidate precision | ≥ 80% | 86% (12/14) | yes |
| Event-type accuracy | ≥ 85% | 100% (12/12) | yes |
| Invented dates | = 0 | 0 | yes |

Provider failures 0, schema failures 0.

Usage: 19 model calls, 42,690 input tokens (28,548 cached), 4,934 output tokens, 5.1 s
average per call, 96.7 s total. Estimated cost reads $0.00 because no per-token pricing
is configured (`config/models.yaml`), not because it was free.

### What the fixture covers

| Category | Case | Expected |
|---|---|---|
| Enacted rule, with a later effective date in the text | gr-01 | `REGULATION_ADOPTED`, adoption date |
| Draft rule / consultation | gr-02 | `REGULATION_PROPOSED` |
| Rule amendment (free-zone law) | gr-03 | `REGULATION_ADOPTED` |
| Effective-date announcement | gr-04 | `REGULATION_EFFECTIVE` |
| Customs procedure, approved now, implemented later | gr-05 | `REGULATION_ADOPTED`, approval date |
| Tariff with only an effective date and a gazette publication | gr-06 | `REGULATION_ADOPTED`, **no date** |
| Sanctions | gr-07 | `SANCTIONS_CHANGE` |
| Trade-agreement signing | gr-08 | `TRADE_AGREEMENT` |
| Industrial incentive | gr-09 | `INCENTIVE_PROGRAMME` |
| Postponement with only a new deadline | gr-10 | `IMPLEMENTATION_TIMELINE_CHANGE`, **no date** |
| Free-zone policy | gr-17 | `REGULATION_ADOPTED` |
| Cabinet-approved *draft* referred onward | gr-18 | `REGULATION_PROPOSED` |
| Old regulation in a recent explainer, speech, political news, thin snippet, non-binding MoU, off-domain carrier news, routine notice | gr-11 to 16, gr-19 | no candidate |

The two **no date** candidates are the publication-date versus effective-date traps. The
model returned no date for both: it substituted neither the effective date, the new
deadline nor the publication date.

## Calibration

**None.** Every gate passed on the first run, so there was no correction round. The two
false positives are recorded below instead of tuned away.

## Failures, classified

| Case | What happened | Classification |
|---|---|---|
| gr-15 non-binding MoU | Extracted a candidate from "Oman and India sign MoU to explore logistics cooperation" | Model classification. The prompt excludes "memoranda with no trade or business consequence", and the model read a logistics MoU as having one. Verification's materiality guidance lists non-binding memoranda as below threshold, so the next stage is expected to reject it. |
| gr-19 routine notice | Extracted Bahrain Customs' Ramadan counter hours as a candidate | Model classification. It is an operational notice, not a regulatory change. Also below threshold under the verification guidance. |

Both are precision errors that verification is designed to absorb. The run artefacts do
not record which type the model gave these two, since false positives are not
type-checked.

## Shipping & Maritime, re-run for regression

Shipping's extraction instructions, input and structured-output schema are byte-identical
to Milestone 4.1 (pinned in `tests/golden/`). The re-run therefore measures run-to-run
variance, not a change.

| Fixture | Recall | Precision | Event type | Invented dates |
|---|---|---|---|---|
| `shipping_extraction_v1` (26) | 100% (20/20) | 100% (20/20) | 95% (19/20) | 0 |
| `shipping_extraction_regression_v1` (5), raw counts only, not gated | 4/4 | 4/4 | 3/4 | 0 |

The 26-case result is identical to the Milestone 3.1 calibrated baseline (recall 100%,
precision 100%, event type 95%, zero invented dates; commit `e172eea`). No earlier result
for the 5-case regression fixture was recorded, so there is nothing to compare its 3/4
against.

## Known limitations

- **One run on 19 hand-made cases.** Run-to-run variance is unmeasured for this fixture.
- **Live extraction admits undated legislation.** In the live smoke run, most of the 13
  candidates were undated legislation-portal pages or old rules. Extraction cannot tell
  an undated page's age and deliberately does not judge novelty. Verification rejected
  every one it saw as STALE, but each costs a Sol call. The query themes that return
  static legislation listings are the lever. See the verification baseline.
- **Snippet-only evidence.** Extraction sees Brave titles and snippets, never the full
  text of a decree.
- **No cost figure** until real pricing is configured.
