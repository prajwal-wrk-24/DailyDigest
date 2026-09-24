# Milestone 5.3 - Competitors & Infrastructure extraction baseline

This is the accepted extraction baseline for the Competitors & Infrastructure monitoring
domain (ports and terminals). Raw run output lives in the gitignored `evals/results/` and
is not an archive; this page is the record. Judge later changes to the prompt, taxonomy,
competitor configuration or model against these numbers.

## Configuration

| | |
|---|---|
| Model | `gpt-6-luna` (OpenAI Responses API, through the shared `OpenAIProvider`); no reasoning effort configured for this stage |
| Extractor | the shared `CandidateExtractor`, with the Competitors & Infrastructure profile and the competitor set |
| Fixture | `evals/cases/competitors_infrastructure_extraction_v1.jsonl`, version 1: 22 cases (14 candidates, 8 not) |
| Prompt | `prompts/competitors_infrastructure_extraction.md`, as committed in `6ab2e6e` |
| Taxonomy | the 12 `PORTS_TERMINALS` types in `config/event_types.yaml` (ADR-0017) |
| Labelling | every label committed in `09a95a8`, before any live call |
| Harness | `python -m daily_digest.extraction.evaluate --domain COMPETITORS_INFRASTRUCTURE` |
| Run | 2026-09-24 08:01 UTC, one run, exit code 0 |

## Results

The methodology and gates are the same as Milestones 3 and 5. No gate was changed.

| Gate | Threshold | Result | Passed |
|---|---|---|---|
| Schema reliability | 100% | 100% (22/22) | yes |
| Relevant-event recall | ≥ 90% | 100% (14/14) | yes |
| Candidate precision | ≥ 80% | 100% (14/14) | yes |
| Event-type accuracy | ≥ 85% | 100% (14/14) | yes |
| Invented dates | = 0 | 0 | yes |

There were no provider failures, schema failures or retries.

**Usage:**
- 22 model calls;
- 57,472 input tokens, 38,178 of them cached;
- 4,428 output tokens;
- 3.4 s average per call, 74.3 s in total.

The estimated cost reads $0.00 because no per-token pricing is configured in
`config/models.yaml`, not because the run was free.

### What the fixture covers

| Category | Case | Expected |
|---|---|---|
| Concession award (GCC competitor abroad) | ci-01 | `CONCESSION_AWARDED`, award date |
| Concession extension | ci-02 | `CONCESSION_EXTENDED` |
| Terminal acquisition, agreed and awaiting approval (India) | ci-03 | `OWNERSHIP_TRANSACTION`, agreement date |
| Stake divestment, completed | ci-04 | `OWNERSHIP_TRANSACTION` |
| Capacity expansion, with a later completion year in the text | ci-05 | `CAPACITY_EXPANSION`, announcement date |
| Greenfield terminal, final investment decision | ci-06 | `NEW_TERMINAL_PROJECT` |
| Automation programme announced "this week" | ci-07 | `TERMINAL_AUTOMATION`, **no date** |
| Start of operations | ci-08 | `OPERATIONS_START` |
| Main construction contract | ci-09 | `CONSTRUCTION_MILESTONE` |
| Concession tender | ci-10 | `CONCESSION_TENDER` |
| Project announcement, undated | ci-11 | `NEW_TERMINAL_PROJECT`, **no date** |
| Concession ended | ci-12 | `CONCESSION_ENDED` |
| First-party release (competitor's own domain) | ci-22 | `CONCESSION_AWARDED` |
| Secondary report of the same event ("on Monday") | ci-23 | `CONCESSION_AWARDED`, **no date** |
| Project restatement, routine throughput, non-binding MoU, executive appointment, small equipment delivery, old deal repeated in a recent article, thin ambiguous snippet, same operator but an unrelated development (financial results) | ci-14 to ci-21 | no candidate |

The fixture has no `ci-13`. A partnership case was dropped while the fixture was being
written, to keep it within the 18-22 target, before any live call. `PARTNERSHIP_AGREEMENT`
is exercised in the pipeline unit tests and by the live smoke test.

**Date traps.** The three **no date** candidates are traps: relative dates ("this week",
"on Monday") and a planned completion year. The model returned no date for all three. It
substituted none of the publication date, the planned completion date or a guessed
absolute date.

## Calibration

None. Every gate passed on the first run, so no prompt, taxonomy or configuration change
was made in response to output.

## Known limitations

- **The fixture is synthetic and single-snippet,** as for the earlier domains. It measures
  whether the model separates stages and types when the snippet states the development.
  It does not measure thin or ambiguous real snippets, where the live smoke test shows
  more fallback use (see below).
- **Entities are labelled but not scored.** The harness scores candidacy, type and invented
  dates. The entity order in the prompt (operator, then asset, then counterparty) is not a
  gate.
- **A single run.** Luna is not fully deterministic, so a later rerun may differ by a case.
- **Live observation (smoke test, 2026-09-24).** An Etihad Rail and AD Ports rail-freight
  service linking Fujairah Terminals was extracted five times. Four of those were typed
  `OTHER_PORT_TERMINAL_DEVELOPMENT` and one `PARTNERSHIP_AGREEMENT`. Rail connectivity sits
  at the boundary with the later Logistics and Trade Corridors domains. It is recorded as a
  scope-boundary signal, and nothing was calibrated. If port-connectivity developments keep
  landing in the fallback, the taxonomy needs an explicit type (the fallback rule in
  `config/event_types.yaml`).
