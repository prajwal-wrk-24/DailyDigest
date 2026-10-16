# Pre-cutover model effort review (2026-10-16)

**Outcome: no configuration change.** Both candidate savings were measured against the
frozen fixtures and both were rejected. `config/models.yaml` and `config/pricing.yaml` are
unchanged. The only code change is a `--reasoning-effort` override on the two evaluation
CLIs, so the experiments are repeatable.

Base: `cbcf1ad`. One run per arm, live, OpenAI only, no search, no prompt, schema or
business-logic change. Raw output is in the gitignored `evals/results/`.

## Baseline configuration

| Stage | Model | Effort sent |
|---|---|---|
| candidate_extraction | gpt-6-luna | none sent (the model's own default, **medium** per the OpenAI model page) |
| duplicate_adjudication | gpt-6-luna | none sent (unchanged, not evaluated) |
| verification | gpt-6-sol | high |
| daily_writer, weekly_writer | gpt-6-sol | high (unchanged) |

Finding: the production extraction path (`shadow/__main__.py`) builds the Luna provider
without passing the stage's `reasoning_effort`. Setting `reasoning_effort` on the
extraction stage in `models.yaml` alone would therefore have had no effect.

## Experiment 1: verification, Sol `high` vs `medium`

Fixtures: the seven domain verification fixtures plus `monitor_semantics_v2` (159 cases).
Plan columns are derived from the verdict with the `plan_for` rules (decision, match,
`should_track`).

| Fixture | Gate result high / medium | Differences medium vs high |
|---|---|---|
| shipping v3 | all PASS / all PASS | decision 28 -> 27, date 11 -> 10, report 27 -> 26, track 28 -> 27; plan CREATE -> NONE (vcase-07), NEW -> MONITOR (vcase-24) |
| government v2 | PASS / PASS | none |
| competitors v2 | PASS / PASS | none |
| trade corridors v1 | PASS / PASS | none |
| economic zones v1 | decision and tracking FAIL / same FAIL | none (see note) |
| logistics v5 | PASS / PASS | report eligibility 20 -> 19 (lgv-20) |
| macro v2 | PASS / **event date FAIL** | event date 19/19 -> 17/19 (gate 90%): mtv-10 and mtv-11 returned no date |
| monitor_semantics_v2 | PASS / PASS | decision 24 -> 23, date 11 -> 10, track 24 -> 23; mon-08 MONITOR -> REJECT (plan CREATE -> NONE) |

Medium held schema validity (no failures) and 0 invented dates and 0 false-positive matches
everywhere, but changed the ledger plan on three cases, failed the macro event-date gate,
and dropped dates on four more. **Rejected: verification stays `high`.**

Note: economic zones v1 failed its decision and tracking gates at 16/18 in the `high`
baseline too, where Milestone 5.5 recorded 18/18. Both arms matched case for case, so it
does not discriminate, but a single run of `high` is not a stable pass there. Not
investigated here.

Resource use (159 calls, same input tokens): output tokens 78,630 -> 56,512, reasoning
tokens 46,406 -> 24,043, summed call time 1,239 s -> 931 s.

## Experiment 2: extraction, Luna default vs `none`

OpenAI documents `none` as a supported `reasoning.effort` for gpt-6-luna (default
`medium`). Fixtures: the seven domain extraction fixtures plus
`shipping_extraction_regression_v1` (175 cases).

| Fixture | Default | `none` |
|---|---|---|
| Five of the eight fixtures (competitors, economic zones, logistics, macro, trade corridors) | gates PASS | identical metrics |
| macro extraction | 1 invented date | 1 invented date (same in both arms; Milestone 5.7 recorded 0, so this is run-to-run variance in the baseline) |
| government extraction | precision 12/14 | precision 12/13 (one fewer false candidate) |
| shipping extraction v1 | event type 18/20, **invented dates 0** | event type 19/20, **invented dates 1** |
| shipping regression v1 | event type 3/4 (FAIL) | same, FAIL |

On shipping v1, `none` changed `event_date` on 7 of 26 cases (case-01 returned 2026-02-20
for an expected 2026-03-15; case-07 returned a date where none is labelled). A rerun
reproduced it: invented dates 1 again, and recall fell to 19/20. The zero-invented-dates
gate is a hard gate. **Rejected: extraction keeps the default.**

The shipping regression fixture's event-type FAIL is identical in both arms and predates
this change.

Resource use (175 cases, same input tokens): output tokens 49,648 -> 24,148, summed call
time 796 s -> 493 s.

## Pricing

`config/pricing.yaml` was compared with OpenAI's pricing page (standard tier, short and long
bands, cached input, cache write, output) for gpt-6-sol and gpt-6-luna. Every rate matches,
so no entry changed. Brave's rate could not be re-verified from its public pages in this
review and is left as it was.

## Follow-up

If extraction cost matters later, `none` would need a date-handling change and its own
evaluation; that is out of scope here.
