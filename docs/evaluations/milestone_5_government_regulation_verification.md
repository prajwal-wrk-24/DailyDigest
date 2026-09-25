# Milestone 5 - Government & Regulation verification baseline

> **Superseded in part (ADR-0026).** MONITOR may now be report-eligible. This domain's verification was re-run against the changed shared prompt; the current labels, results and adjudication are in [`milestone_6_monitor_semantics.md`](milestone_6_monitor_semantics.md).

The accepted verification baseline for Government & Regulation. It also records the
effect of the shared-prompt change on Shipping & Maritime, measured against
[`milestone_4_baseline.md`](milestone_4_baseline.md). Raw run output lives in the
gitignored `evals/results/`; this page is the record.

## Configuration

| | |
|---|---|
| Model | `gpt-6-sol`, reasoning effort `high` (unchanged from Milestone 4) |
| Verifier | the shared `CandidateVerifier`, with Government & Regulation materiality and source hierarchy |
| Prompt | `prompts/verification.md`, shared by every domain, after the one correction below |
| Fixture | `evals/cases/government_regulation_verification_v1.jsonl` - 14 cases, 8 prior stories in a shared pool |
| Labelling | every label committed in `129229a` before any live call |
| Harness | `python -m daily_digest.verification.evaluate --domain GOVERNMENT_REGULATION` - frozen evidence, no search |
| Accepted run | 2026-09-23 11:52 UTC, exit code 0 |

## Results

Same gates as Milestone 4. A zero denominator reads NOT_MEASURABLE. No gate was changed.

| Gate | Threshold | First run (original shared prompt) | Accepted run (corrected prompt) | Passed |
|---|---|---|---|---|
| Schema reliability | 100% | 100% (14/14) | 100% (14/14) | yes |
| Verification decision accuracy | ≥ 90% | 100% (14/14) | 100% (14/14) | yes |
| Historical match accuracy | ≥ 90% | 100% (14/14) | 100% (14/14) | yes |
| False-positive historical matches | reported | 0 | 0 | - |
| Event-date accuracy | ≥ 90% | 100% (11/11) | 100% (11/11) | yes |
| Invented dates | = 0 | 0 (of 3 undated; 3 null) | 0 (of 3 undated; 3 null) | yes |
| Report-eligibility accuracy | ≥ 90% | 100% (14/14) | 100% (14/14) | yes |
| Tracking accuracy | ≥ 90% | 100% (14/14) | 100% (14/14) | yes |

Accepted run: provider 0, schema 0, semantic contradictions 0, repair attempts 0 (14 model
calls). Usage was 45,683 input tokens (10,112 cached) and 5,777 output tokens, of which
3,073 were reasoning. Average 6.1 s per case, 85.2 s in total.

Every expected match was offered by the unchanged Milestone 4 shortlist, so there were no
shortlist misses. The shortlist needed no generalisation for this domain.

### What the fixture covers

NEW regulation (grv-01) · proposal → adoption UPDATE (02) · adoption → effective UPDATE (03)
· major implementation delay UPDATE (04) · DUPLICATE second publisher (05) · STALE
explainer of an old, untracked rule, dated (06) · MONITOR consultation, trackable and not
reportable (07) · REJECT government PR (08) · REJECT minor circular (09) · same regulator,
unrelated policy, NEW and reportable but not trackable (10) · media contradicting clear
official text, NEW on the official version (11) · reportable but not trackable NEW (12) ·
DUPLICATE restated agreement (13) · STALE undated background (14).

## The one correction, and why

The shared verifier prompt was first edited with neutral wording plus two additions: a
sentence saying the domain's materiality is supplied, and a rule that the event date is
the date of the development the event type names. The Shipping re-run under that version
still passed every gate, but it disagreed with the 4.1 baseline on two cases. A
controlled check followed, running each prompt three times per case:

| Case | Milestone 4.1 prompt | First Milestone 5 prompt | Corrected prompt |
|---|---|---|---|
| vcase-07 (fleet delivery, tracked, not reportable) | tracked 3/3 | tracked **0/3** (one REJECT) | tracked 2/3 |
| vcase-24 (insurance change, NEW) | NEW 1/3 | NEW 1/3 | not re-tested |

**Classification.** vcase-24 is sampling variance: it is unstable under both prompts, and
the Milestone 4 baseline already recorded it as a verifier judgement error in v1. vcase-07
was a consistent shift caused by the prompt edit, which is a **prompt defect** for this
milestone's purposes: Government & Regulation must not change Shipping behaviour.

**Correction.** Both additions were removed. Neither was needed. The context already
names the domain's guidance. The date semantics already reach the verifier through the
candidate's event-type description, which is shown to it. The Government & Regulation
evaluation was re-run under the corrected prompt and is unchanged: 100% on every gate, and
event dates 11/11 without the rule. The Shipping labels were not touched.

## Shipping & Maritime, re-evaluated

`evals/cases/shipping_verification_v2.jsonl`, 28 cases, frozen evidence:

| Gate | 4.1 baseline | M5, first prompt | M5, corrected prompt (accepted) |
|---|---|---|---|
| Schema reliability | 100% | 100% (28/28) | 100% (28/28) |
| Decision accuracy | 100% | 96% (27/28) | 100% (28/28) |
| Historical match | 100% | 100% | 100% (28/28) |
| Event date | 100% (11/11) | 100% (11/11) | 100% (11/11) |
| Invented dates | 0 of 10 | 0 of 10 | 0 of 10 |
| Report eligibility | 100% | 96% (27/28) | 100% (28/28) |
| Tracking | 100% | 96% (27/28) | 96% (27/28) |
| False-positive matches | 0 | 0 | 0 |

All gates pass. The remaining difference from 4.1 is **vcase-07's tracking decision**,
which is tracked in 2 of 3 targeted runs under the corrected prompt and was not tracked
in the full run. It sits on a boundary the 4.1 baseline already flagged: an Asia-Europe
delivery with no Gulf service effect, tracked only as the first of a series. It was not
tuned further.

Accepted Shipping usage: 86,483 input tokens (25,461 cached) and 14,550 output tokens
(9,251 reasoning), 7.7 s average per case.

## Live smoke test

`python -m daily_digest.verification.smoke --domain GOVERNMENT_REGULATION --max-candidates 4`,
2026-09-23 12:03 UTC. It used plans only, and the canonical ledger hash was unchanged.

| Stage | What happened |
|---|---|
| Queries | 4 scoped queries: `theme:uae-cabinet-decree-law`, `theme:customs-rules`, `source:wam-ae`, `source:spa-gov-sa`. The other 18 mandatory sources were NOT_ATTEMPTED. |
| Brave | 40 results, 0 errors, 2.4 s |
| Luna | 40 calls, 13 candidates (9 `REGULATION_ADOPTED`, 3 `REGULATION_EFFECTIVE`, 1 fallback), 91,657 input / 10,382 output tokens, 198 s |
| Shortlist | 0 tracked stories to compare against (the canonical ledger is empty) |
| Evidence | 9 Brave verification searches over 4 candidates, including `site:moet.gov.ae` found through a source alias |
| Sol | 4 calls, all **STALE**, not reportable, not tracked. Two established old dates (2022-11-04, 2025-10-01) and two left the date null. 15,836 input / 4,205 output tokens (3,102 reasoning), 56 s |
| Mutation plans | 4 × NONE |
| Errors | none |

**Finding.** Live Government & Regulation retrieval returns many static, undated
legislation-portal pages and old rules, and extraction admits them because it cannot tell
their age. Verification correctly marked all four it saw as stale, so nothing wrong would
reach the ledger. The cost is Sol calls spent on old material. Two ways to address this,
neither applied here because one smoke run is not evaluation evidence:

- narrow the themes that return legislation listings, such as the Cabinet/decree-law
  theme;
- add a deterministic pre-verification filter on extracted event dates well before the
  run.

## Known limitations

- **One accepted run on 14 hand-made cases.** 100% means no disagreement on this set, not
  a perfect verifier. Most of this fixture's decisions are clear-cut. The boundary cases
  (07 tracking, 10/12 not-trackable) did not flip here, but vcase-07 in Shipping shows
  how sensitive tracking can be.
- **Frozen, snippet-level evidence.** Real decrees are long, and the verifier sees
  titles and snippets. The media-versus-official case (grv-11) is only as realistic as
  its snippets.
- **The shortlist over-weights shared geography for this domain.** Almost every UAE story
  shares "United Arab Emirates". In grv-02 the correct story ranked second, tied on
  signal count with an unrelated Dubai Customs story. It was still offered, but a ledger
  with many UAE stories could push the right one past the five-story limit. No shortlist
  change was made, because no evaluation case failed.
- **A story's event type is fixed at creation** (ADR-0015). A tracked proposal remains
  `REGULATION_PROPOSED` after it is adopted; its milestones carry the progression.
- **No cost figure** until real pricing is configured.
