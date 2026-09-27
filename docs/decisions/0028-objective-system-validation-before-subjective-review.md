# ADR-0028: M8 validates system correctness objectively; subjective product review is M9's

- **Status:** Accepted
- **Date:** 2026-09-27
- **Milestone:** 8

## Context

The brief's original Milestone 8, "End-to-End Digest Evaluation", mixed two questions:
- **Does the system behave correctly?** Identity, lifecycle, routing, eligibility,
  windows, state, provenance, grounding, failure behaviour. These are contracts the
  architecture already states. They can be decided mechanically.
- **Is the product good?** Important-event recall, DP World relevance, length,
  prominence, tone, how useful "why it matters" is. These are judgements.

M6 and M7 measured both on their frozen fixtures, including editorial gates
(MUST_INCLUDE coverage, SHOULD_OMIT). Those gates are useful single-milestone baselines,
but they are subjective and model-dependent. Tuning prompts until they pass would
optimise for the fixture author's taste, and a stochastic writer can drop a valid item
on one run and keep it on the next.

No harness existed that exercised the whole pipeline across consecutive runs on one
persistent ledger. `verification/smoke.py` runs one live domain run. The M6 and M7
fixtures start from pre-built verdicts. So the question the system most needs answered
before it is scheduled was unanswerable: does state stay correct as the days go by?

## Decision

**M8 answers only objective questions.** "Objective End-to-End System Validation":
- **One frozen scenario** runs the real pipeline across a simulated week on one scratch
  Story Ledger: extraction, consolidation, shortlist, evidence, verification, mutation
  planning, the CREATE-collision preflight, the ledger, Daily Digests each day and Weekly
  Digests at the end (`daily_digest.e2e`, `evals/cases/e2e_week_v1.json`).
- **Only what crosses the network is frozen:** search results, verification evidence
  and model answers. A replayed verifier names its matched story by key, and the harness
  resolves the key to the id minted earlier in the run. So a story the real shortlist
  fails to offer fails verification exactly as it would in production. The digest
  writers are replaced by a deterministic draft builder behind the same interface, and
  their validation, composition and rendering are the real code.
- **Every gate is objectively decidable** and grouped A-E: pipeline, state, Daily,
  Weekly, operational. None scores editorial choice. A valid development the writer
  left out is never a failure. Hard structural limits stay, because they are code
  contracts.
- **The same scenario can run with live models** (`--models live`). Search stays frozen,
  so live search variability never enters the baseline. A missed gate there is
  classified (fixture, harness, implementation, model variance within an accepted
  baseline, architecture) and never tuned away.
- **Subjective review is M9's**, on real shadow output: too long, missed item, wrong
  prominence, weak explanation, useful early warning. M8 records what M9 must capture
  for it.
- **M6 and M7 editorial baselines remain historical.** They are not recalibrated.

An objective failure that exposes an implementation defect is fixed with the smallest
change that restores an already stated contract, and recorded.

## Consequences

- The roadmap reads **M8 Objective End-to-End System Validation → M9 Scheduled Shadow
  Operation + Human Product Review → M10 V1 Production**.
- A future session must not turn M8 back into report tuning: no MUST_INCLUDE, length,
  tone or preference gate, and no writer prompt change for a subjective reason.
- The frozen scenario is a regression test in CI (network-free, about 2 seconds), so a
  change that breaks state continuity or reporting contracts fails the build.
- The harness is an orchestrating layer above every package, like the smoke command.
  Nothing in the product imports it, and it writes the ledger only through
  `apply_plans`. Tests enforce both.
- The replayed verdicts decide the NEW/UPDATE judgement in CI. The CI baseline
  therefore proves the Python system given a judgement, not the verifier's judgement.
  The verifier's accuracy stays measured by the domain baselines and by the live-model
  run of the same scenario.
- Three defects were found and fixed (evaluation doc):
  - `apply_plans` was not all-or-nothing on a mid-batch failure;
  - reporting could read a batch the preflight refused;
  - the Daily writer was shown `StoryStatus`.

## Alternatives considered

- **Keep the original evaluation (recall, relevance, citation quality) as M8's gates.**
  Rejected: subjective and stochastic, and without real shadow output it measures a
  fixture author's taste. M9 has real output to judge.
- **Build the baseline on live search.** Rejected: a quiet news day or a ranking change
  would move the baseline, and domain logic would drift towards whatever the live day
  looked like. Live retrieval is a separate, bounded smoke.
- **Seven independent days on seven fresh ledgers.** Rejected: it cannot see the defects
  that matter most here: matching against earlier state, lifecycle continuity, a
  refused batch's effect on the next day, and history leaking across windows.
- **Freeze whole verdicts including story ids (as M7's fixture did).** Rejected for the
  system baseline: the ids would be written by hand, so the real shortlist, mutation
  layer and preflight would never be exercised across days.
