# ADR-0019: Within-run duplicate protection - canonical URLs before extraction, deterministic consolidation after it, a CREATE-collision preflight before persistence

- **Status:** Accepted
- **Date:** 2026-09-24
- **Milestone:** 5.4.1

## Context

Deduplication happened only against the Story Ledger (ADR-0013). The historical
shortlist compares a candidate with *tracked stories*, and a run's other candidates are
not tracked stories. So one development surfaced several times in one run went through
the pipeline several times.

Live runs showed this repeatedly:
- **Milestone 5.3**: the Etihad Rail / AD Ports Fujairah-ICAD rail service was extracted
  5 times and verified NEW 5 times.
- **Milestone 5.4**: 47 search results produced 20 candidates, all of them that same
  development. Ten were verified: all 10 NEW, 2 `should_track=true`. Applied, the run
  would have opened two canonical stories for one service. Several URLs were extracted
  twice, once per rail-flavoured query.

This is a write-path correctness problem, not only wasted spend. It also has two
different causes:
1. **The same page, reached twice.** Two queries return one URL, sometimes with
   tracking parameters or a fragment.
2. **Different pages, one development.** A newsroom, a wire and several trade outlets
   each describe the same launch.

Constraints:
- no prompt, model, taxonomy or materiality change;
- no new model call, embeddings, vector search or external service;
- the Story Ledger's semantics and provenance design stay as they are;
- every existing domain's frozen model inputs stay byte-identical.

## Decision

**Canonical-URL deduplication happens before extraction.** `models.search.canonical_url`
is a comparison key. It lowercases scheme and host and drops a default port, the
fragment, a trailing path slash, and click-tracking parameters (`utm_*`, `gclid`,
`fbclid` and similar). Every other query parameter is kept. It does not strip `www.` or
equate http with https: those are usually the same page but not always.

`CandidateExtractor.extract_all` extracts each canonical URL once
(`collection/dedup.py`). The queries and original URLs of the repeats are kept on the
decision as `duplicate_origins`. The original URL is never rewritten.

It belongs before extraction because this duplicate is a fact about URLs. No
interpretation is needed to recognise it, and a model call spent on a page already
extracted buys nothing.

**Event consolidation happens after extraction, deterministically.**
`verification/consolidation.py` groups one run's candidates before shortlisting. It
belongs after extraction because recognising one development in two pages needs what
extraction produced: event type, entities, corridors, countries and dates. It belongs
before verification because once candidates are verified separately, the duplicate
verdicts and plans already exist.

A pair is grouped only when all of the following hold:
- same event type;
- no known occurrence dates more than a day apart;
- no disjoint countries;
- at least one shared canonical entity or corridor. Competitor, carrier and authority
  aliases fold through the existing config lookups (`find`), and corridor aliases
  through `CorridorsConfig.canonical_key`, as the shortlist uses them;
- no two-sided exclusive entity (each side names an operator or asset the other neither
  shares nor mentions);
- no two-sided exclusive capitalised headline name;
- shared identities plus shared distinctive words reach three. The words of a shared
  identity's canonical name ("Ras Al Khaimah Economic Zone" for "RAKEZ") are that
  identity spelled out, and never count as further shared words (a Milestone 5.5
  tightening that fixed a false merge of one tenant's two projects in one zone; it can
  only keep pairs apart, and the frozen fixture still scores 24/24). The M5.5 closeout
  added two more tightenings of the same kind:
  - the zone-investment vocabulary ("plant", "factory", "build", "sign", "lease",
    "invest", "zone" and similar) is not shared evidence;
  - a company name that extends another with a distinctive word ("Gulf Cables & Wires"
    vs "Gulf Cables") keeps a pair apart. A generic suffix ("Company") does not.

  The headline-name rule is untouched, and the fixture still scores 24/24 with zero
  false merges.

Grouping is complete-linkage: a candidate joins a group only if it matches every
member, so nothing chains.

**Conservative on purpose.** A wrong merge hides a real development behind another
one's verdict and loses it silently. A missed merge costs one extra verification. Every
rule is therefore a reason to keep candidates apart, and:
- there is no event-type compatibility matrix. A pair split only by event type is
  recorded as an `EventTypeDisagreement`;
- a comparison that raises keeps the pair apart and is recorded as an issue;
- no candidate is ever dropped.

**Deterministic, not semantic.** Everything above is ordinary Python over fields that
already exist. It reuses the shortlist's word tokeniser and date gap (made public as
`significant_words` and `date_gap`, unchanged) and the configured alias lookups. It
adds no LLM call, embeddings or similarity search. A model deciding sameness would be
unauditable, non-reproducible and a new cost per pair. The pipeline's rule is that
models interpret language and code does what code can (brief section 3).

**One group, one of everything downstream.** The representative is chosen by source
tier, then a known occurrence date, then entity count, then extraction order. It is
verified on the group's behalf. Its `sources` carry up to five members' sources (its
own first, deduplicated), so the verifier sees the corroboration through the unchanged
prompt. Only URL, title, publisher and date are carried, never article text.

The existing thin-evidence rule then drops the recency search for a corroborated group.
One group gets one shortlist, one evidence packet, one Sol call and at most one
`LedgerMutationPlan`. `check_group_plans` refuses a plan for an absorbed member and more
than one CREATE or UPDATE per group. `apply_plans` refuses two plans for one candidate.
Two different groups may still update the same story, because two real milestones in
one run are legitimate.

A group of one returns the candidate object as extracted, so a development found once
is verified byte-identically to before.

**Historical matching stays separate.** Consolidation never reads the ledger and never
decides NEW, UPDATE or DUPLICATE. The shortlist still runs, unchanged, on each group's
representative. An empty ledger is not a substitute for within-run consolidation, and
consolidation is not a substitute for the verifier's historical judgement.

**Provenance is preserved in transient artefacts.** Each group records:
- its representative;
- every member's candidate id, headline, event type and the queries and URLs that
  found it;
- why each member was grouped;
- the verifier's decision and plan action.

These are written to `consolidation.jsonl`, with before/after counts in
`consolidation_summary.json`, in the gitignored run directory (ADR-0008). Groups are
never persisted to the ledger. A created story carries the representative's bundled
sources, through the existing CREATE, with no ADD_SOURCES mutation and no ledger schema
change. `group_id` is `grp_` plus the representative's id, minted by Python.

**Two layers, with opposite burdens of proof.** Consolidation is the first layer and
is precision-first: it needs confidence to merge, so it keeps copies apart. That
leaves one gap, which the live run exposed. Copies that consolidation could not
safely merge each reach the verifier, and if two are judged NEW and worth tracking,
each yields a CREATE. The second layer closes that gap on the write path.

**A CREATE-collision preflight runs before any mutation is applied**
(`verification/preflight.py`, enforced inside `apply_plans`). It examines every pair
of pending CREATE plans in a batch. If any pair plausibly records one development,
the **whole batch is refused before anything is written**: `CreateCollisionError`
carries a `CreateCollision` per pair. Each collision records:
- both candidate ids and group ids;
- the headlines, event types and dates;
- the entities and corridors;
- the reasons the rule fired.

The smoke command records this in `mutation_preflight.json` next to
`ledger_mutations.jsonl` and exits 1. Plan-only runs report what would be refused.

The guard never merges, never picks one CREATE, never turns one into NONE, never
invents a matched story and never drops evidence. It only stops automatic persistence
and asks a person.

It is deliberately **broader** than consolidation, because its errors cost less. A
wrong merge in consolidation corrupts a verdict silently. A false collision here costs
one manual review, and a missed one costs a duplicate story. So a pair collides when
all of the following hold:
- the same intelligence domain (the event type counts as evidence, not a gate);
- no conflicting occurrence dates, using the verifier's confirmed date where it gave
  one;
- no disjoint countries;
- a shared canonical identity;
- no two-sided *unrelated* entity. An entity counts as mentioned if any one of its
  distinctive words (country names aside) appears on the other side;
- shared identities, plus one for the same event type, plus shared distinctive words,
  reach 3.

Consolidation's headline-name rule is absent. That is exactly the rule that correctly
kept the node-less copy apart for verification.

The guard examines CREATE plans only. Two genuine milestones may still UPDATE one story
in one run, and one run may still open many stories. Historical matching is untouched:
consolidation → shortlist → verifier → plan → **preflight** → apply.

## Consequences

- **A development cannot be opened twice by one automatic batch** when its copies share
  an identity and nothing marks them as unrelated.
  - The three live Fujairah-ICAD paths, each forced to NEW and trackable, collide
    pairwise. Applying them writes nothing.
  - So does every positive shape in the frozen consolidation fixture, including the copy
    typed differently.
- **Some legitimate batches will be refused for review.** An example is two services by
  the same operators, same day, whose nodes appear only in the text (fixture neg-08).
  This is the intended failure direction.
- One real development surfaced by several queries or outlets no longer produces several
  independent NEW or CREATE paths when the rules can recognise it.
  - On the frozen fixture (`evals/cases/within_run_consolidation_v1.jsonl`, 24 scenarios
    labelled before implementation), every expected group is made with zero false
    merges.
  - Live, 14 copies of the Fujairah-ICAD launch became one group of 12 plus two
    singletons (see the Milestone 5.4.1 evaluation).
- **Recall is deliberately incomplete.** Some copies stay separate, for example:
  - a copy that never names the node ("the UAE's East Coast maritime gateway");
  - a copy that describes the node instead of naming it ("Abu Dhabi's industrial
    heartland").

  Those still reach verification separately. If more than one is judged trackable, the
  batch now produces more than one CREATE plan, and the preflight refuses to write it.
- The rules depend on extraction's conventions: sentence-case headlines, and entities
  that list operators then assets. A title-cased headline makes every word a name, which
  only ever keeps more candidates apart.
- `--max-candidates` in the smoke command now caps developments, not raw candidates.
- The shadow comparison (`verification/shadow.py`) calls `extract_one` and is
  unchanged, so its provider baseline stays comparable. It does not benefit from either
  stage.
- A verified group's corroborating sources are recorded on a CREATEd story. An UPDATE
  adds them through the existing `add_sources`, as it always added a candidate's
  sources.

## Alternatives considered

- **Loosen consolidation to catch the node-less copies.** The same loosening merges
  "Fujairah-ICAD" with "Khalifa Port-Ruwais". A false merge corrupts verification, while
  a refused write only waits for review.
- **Keep one CREATE and drop the others, or downgrade them to NONE.** That is a silent
  merge at write time: it chooses a winner and loses the loser's evidence without anyone
  judging it.
- **Allow only one CREATE per run.** One run legitimately reports several unrelated new
  developments.
- **Apply the non-colliding plans and hold back the rest.** A partial batch leaves the
  ledger half-updated, with the reason in a log. Refusing the whole batch keeps the
  ledger's state explainable by one artefact.

- **Rely on the verifier and the empty ledger.** This is what failed live: each copy is
  NEW against an empty ledger.
- **Verify each candidate, then deduplicate the verdicts.** This spends every Sol call
  and evidence search the duplicates cost. It also has to reconcile disagreeing verdicts
  on one development, which is exactly the 2-of-10 `should_track` split seen live.
- **Ask a model whether two candidates are the same.** This adds a call per pair or
  group, is non-reproducible and cannot be audited from structured signals. It is
  excluded by this milestone and by brief section 3.
- **Embedding or fuzzy-title clustering.** It would add a dependency and a threshold
  nobody can explain for any one merge. Similar wording is precisely the false-merge
  trap: "Etihad Rail launches Fujairah-ICAD freight service" and "… Khalifa Port-Ruwais
  freight service" differ by two words.
- **Single-linkage (union-find) grouping.** It is simpler, but A~B and B~C chain A and
  C together even when they conflict.
- **An event-type compatibility matrix.** This would recover the one live copy typed
  `CORRIDOR_CAPACITY_CHANGE` in Milestone 5.4. It would also be a second taxonomy to
  maintain, and a license to merge across a real distinction. Disagreements are recorded
  instead.
- **Aggressive URL normalisation** (strip `www.`, equate http/https, drop all query
  strings). It would catch a few more repeats, and would sometimes collapse two
  different pages. The shadow tool's `normalise_url` does this for overlap statistics,
  where a wrong merge is harmless. Here it is not.

## Amendment (Milestone 9A, ADR-0029): an audited decision for one reviewed pair

The preflight's rule is unchanged, and so is its behaviour for every caller that passes
nothing new. In shadow operation only, a person may record that **one exact collision
pair a BLOCKED run reported** is two distinct developments. The pair is identified by
`collision_fingerprint`: a hash of both sides' canonical source URLs, never an entity, a
word or a domain. `apply_plans(..., allowed_collisions=...)` then stops refusing for that
fingerprint alone; every other collision, including a near variant of the same pair with
any different source, still refuses the batch. The decision is written by
`python -m daily_digest.shadow allow-distinct` with a reviewer and a reason, committed to
the shadow state branch, and every run that relies on it records the fact. Nothing
decides a pair automatically.

## Amendment (Milestone 9A closeout, ADR-0030): model adjudication of the ambiguous tail; the preflight as a backstop

Consolidation (`consolidation.py`) is unchanged and still has no model. A separate stage,
`verification/adjudication.py`, runs between consolidation and verification in shadow
operation. It asks a cheap configured model (`duplicate_adjudication`, Luna) about each
pair of groups this ADR's *preflight* rule calls a possible duplicate, and nothing else;
it merges only SAME_DEVELOPMENT, by complete linkage. This reverses the "ask a model"
alternative above for that ambiguous tail only.

The preflight's rule is unchanged. `apply_plans` gained `collision_policy`: the default
`REFUSE_ALL` is this ADR's behaviour for every caller. The shadow orchestrator passes
`REFUSE_HARD_ONLY`: a possible duplicate is applied as separate stories and reported
(`mutation_preflight.json` status `flagged`), and only a hard collision - two CREATEs for
one indicator release identity (ADR-0024) - refuses the batch.
