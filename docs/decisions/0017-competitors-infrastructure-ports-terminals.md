# ADR-0017: Competitors & Infrastructure - ports and terminals, typed by kind of development, with deterministic competitor identity

- **Status:** Accepted
- **Date:** 2026-09-24
- **Milestone:** 5.3

## Context

Competitors & Infrastructure is the third monitoring domain (brief section 12, M5). This
milestone scopes it to ports, terminals, concessions and closely related competitor
infrastructure. Economic zones, corridors, logistics, macroeconomics and geopolitics are
later domains. It runs through the shared pipeline (ADR-0014), and three things about it
were new.

**It is entity-heavy.** One operator runs many terminals, and one port hosts many
operators. The same company appears under several names ("AD Ports", "Abu Dhabi Ports",
"AD Ports Group"). The shortlist compared entities by exact casefolded string, so two names
for one company were two entities, while one operator's unrelated terminals were one.

**First-party evidence lives on company sites.** Carriers already had an
`official_domain` for the primary-source verification query. Competitors had nothing
equivalent, and their own pages were classified as unclassified `TIER_3`.

**The suggested taxonomy overlapped.** The instructions suggested sixteen types and asked
for independent review. Several are the same event seen from two sides, or a subject
rather than an event:

- `TERMINAL_EXPANSION` vs `CAPACITY_EXPANSION`;
- `TERMINAL_ACQUISITION` vs `TERMINAL_DIVESTMENT` vs `OWNERSHIP_CHANGE`;
- `PORT_INVESTMENT`;
- `STRATEGIC_PARTNERSHIP` vs `OPERATING_AGREEMENT`.

## Decision

**Competitors are to this domain what carriers are to Shipping.** A new
`config/competitors.yaml` holds 13 competitors. Each has a canonical name, unambiguous
aliases, verified official domains, a headquarters and a one-line reason for inclusion.
Every domain was confirmed with a live `site:` search, never taken from memory. The
competitor set gives:

- one name-and-alias query per competitor, not a competitor × event-type product;
- a primary-source verification query aimed at the competitor's first official domain,
  checked after carriers (so Shipping queries do not move) and before authorities;
- first-party classification (`TIER_1`, `COMPANY_NEWSROOM`) of a page on a competitor
  domain;
- deterministic identity: `CompetitorsConfig.canonical_key`.

**Identity is resolved at comparison time and never by a model.**

- `shortlist_stories` takes an `entity_key`. The competitor-aware key maps a configured
  competitor's name or alias to its canonical name. Anything else is casefolded, exactly as
  before.
- The model's entity strings are never rewritten.
- The model is never asked for a canonical identity.
- An unconfigured company is still extracted from evidence and compared by name.
- Validation rejects an alias that would name two companies.

A shared operator or port remains *a reason to compare, never a match* (the Milestone 4
shortlist rule). The verifier rules out the operator's other terminals. The verification
fixture measures that directly.

**Twelve types, named by the kind of development, with the date fixed by the type**
(the ADR-0015 approach):

| Type | Development | Event date |
|---|---|---|
| `CONCESSION_TENDER` | tender, shortlist or preferred bidder, before award | the step reported |
| `CONCESSION_AWARDED` | concession, lease or long-term operating agreement granted or signed, including to build a new terminal | award or signing |
| `CONCESSION_EXTENDED` | renewed, extended, re-awarded to the incumbent, or renegotiated | the step reported |
| `CONCESSION_ENDED` | lost, terminated, revoked, expired | the step reported |
| `OWNERSHIP_TRANSACTION` | stake acquired or sold, at any stage, in either direction | the stage reported |
| `NEW_TERMINAL_PROJECT` | a new port or terminal announced, committed or given an investment decision | announcement or commitment |
| `CAPACITY_EXPANSION` | an existing port or terminal expands | announcement or commitment |
| `CONSTRUCTION_MILESTONE` | financing, main contract, construction start, major completion | the milestone |
| `OPERATIONS_START` | commercial operation or first commercial call | start of operations |
| `TERMINAL_AUTOMATION` | a capability-changing automation or technology programme | announcement or go-live |
| `PARTNERSHIP_AGREEMENT` | a binding company-to-company commitment to a port or terminal | the agreement |
| `OTHER_PORT_TERMINAL_DEVELOPMENT` | the fallback | |

**Precedence rules, stated in the descriptions:**

- A concession type beats a project type.
- A stake purchase is an `OWNERSHIP_TRANSACTION`, never a partnership.
- A new terminal is a `NEW_TERMINAL_PROJECT`, never an expansion.

A project's later stages (a construction milestone, the start of operations) are later
developments. Each is an UPDATE milestone on the story the project opened.

**Dropped or merged from the suggested list:**

- `TERMINAL_EXPANSION` merges into `CAPACITY_EXPANSION`.
- `TERMINAL_ACQUISITION`, `TERMINAL_DIVESTMENT` and `OWNERSHIP_CHANGE` merge into
  `OWNERSHIP_TRANSACTION`.
- `PORT_INVESTMENT` is a subject, not an event.
- `STRATEGIC_PARTNERSHIP` and `OPERATING_AGREEMENT` split into `CONCESSION_AWARDED` (a grant
  from an authority) and `PARTNERSHIP_AGREEMENT` (between companies).
- `INFRASTRUCTURE_COMMISSIONED` and `_CONSTRUCTION_MILESTONE` are renamed.

A tender stage is added, because it is the MONITOR-shaped stage.

**Sources.** The domain checks the four sources brief section 8 names for every domain,
plus the Saudi Ports Authority, which grants concessions. That makes five sweeps. There are
no new sources.

**Unchanged:**
- `CandidateEvent` and `StoryEvent`;
- the shared verifier prompt;
- the Shipping and Government & Regulation taxonomies and materiality.

## Consequences

Adding the domain was configuration plus four small, optional, domain-neutral parameters:
- `competitors` on the query builder, the extractor and the evidence gatherer;
- `entity_key` on the shortlist.

Each defaults to the previous behaviour. Two things prove Shipping and Government &
Regulation unchanged:

- The Shipping golden files still pass.
- A regression test shows every Shipping and Government & Regulation verification-fixture
  shortlist is identical with and without the competitor key.

The costs:

- **The competitor list is a curated set that needs maintenance.** A competitor missing
  from it is still extracted, but is compared by exact name and gets no primary-source
  query.
- **Generic port vocabulary weakens `TITLE_OVERLAP`.** Words like "ports" and "terminal"
  give unrelated titles in this domain a title signal. Ranking still puts the right story
  first, and the stopword list is shared with Shipping, so it is recorded rather than
  changed (see `tests/test_shortlist_entities.py`).
- **A story's type is the type it was created with,** as in ADR-0015. A project opened as
  `NEW_TERMINAL_PROJECT` keeps that type after it starts operating, and the stages live in
  its milestones.
- **Asset subtypes are not typed.** Container, RoRo and bulk live in the headline, so the
  event type cannot answer "all RoRo developments".

## Alternatives considered

**A separate competitor pipeline or verifier.** Ruled out by the brief and ADR-0014.

**Asking the model to canonicalise company names.** Rejected. Identity would become
non-deterministic and uninspectable, and the instructions forbid it.

**Rewriting extracted entities to canonical names after extraction.** Deferred. It would
make stored stories more uniform, but it rewrites model output and changes what verified
stories record. Comparison-time resolution gives the matching benefit without that.

**Competitor newsrooms as mandatory `site:` sweeps.** Rejected for now. Milestone 5.1
showed sweeps return little fresh content. Name-and-alias queries reach the same
companies through news coverage, and each extra sweep is an extra query every run.

**Canonicalising carrier aliases too.** Rejected in this milestone. It would change
Shipping shortlists, which needs its own evidence and re-evaluation.
