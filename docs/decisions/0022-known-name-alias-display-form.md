# ADR-0022: Known "Name (Alias)" display forms resolve only when both parts name the same entry

- **Status:** Accepted
- **Date:** 2026-09-25
- **Milestone:** 5.6.1

## Context

Sources, and so extraction, often write an entity as one of its names followed by another
in parentheses:

- "Gulf Warehousing Company (GWC Group)" (GWC's own releases);
- "SABIC Agri-Nutrients Company (SABIC AN)" (the company's annual report);
- "Trans-Caspian International Transport Route (TITR)" (M5.4 extraction).

Each part is a configured, evidenced name. The combined string was not, so it matched no
registry entry. Every identity consumer asks the registries' `find()`: the shortlist key,
the consolidation key (which the CREATE preflight also uses), `canonical_key`, and the
primary-source evidence query. So a combined string escaped all of them. The M5.6 live
smoke showed the cost:
- the combined-name copy of one GWC development got no `site:gwclogistics.com` query;
- it missed GWC's earlier release and was judged NEW where its twin was STALE;
- a CREATE was planned.

ADR-0021 recorded this as a known limitation left for a decision, and a test pinned it.

Corridors already had a special case (ADR-0018). `CorridorsConfig.find` split "Name
(ACRONYM)" and resolved when *any* part named a corridor and no part named another. That
is looser than identity needs: "Unconfigured wording (TITR)" resolved to the Middle
Corridor on the strength of the parenthesis alone. That is the "Company A (NewCo)" merge
this decision must rule out.

ADR-0020 rejects inferring aliases from "Full Name (ABBR)" text. That rule stands.

## Decision

We will resolve the display form "A (B)" once, in `config/schema.py`, with one rule that
every identity registry's `find()` uses: sources, carriers, competitors, economic zones,
known entity aliases and corridors.

1. Match the whole text exactly, as before. A configured name that itself contains
   parentheses ("WAM (Emirates News Agency)") still matches whole.
2. If nothing matched and the text is exactly one name followed by one terminal
   parenthetical, match A and B exactly, each with the registry's own matcher.
3. Resolve only when both matched, and matched the same entry. Otherwise the text is
   unresolved and compared by its own casefolded spelling, exactly as before.

Details:
- **Shape.** `_DISPLAY_FORM` accepts exactly one parenthetical, at the end. It rejects
  nested, repeated or leading parentheses, trailing text and empty `()`. There is no
  recursion.
- **Descriptive text.** Descriptions ("formerly X", "subsidiary of X", "UAE", "operator",
  "50% owned") need no keyword list. They are not configured names, so they fail step 3.
- **What is never tried.** No acronym inference, prefix, similarity, fuzzy matching or
  model.
- **Reserved names.** `ambiguous_names` and zone `reserved_names` can never be aliases, so
  they can never satisfy step 3 either.
- **One registry at a time.** The rule applies inside one registry. Registries are
  disjoint (tests enforce it), so a competitor beside a zone resolves in neither.
- **Corridors.** The corridor special case is removed. Corridors use the shared rule.

This is normalization of identities already known, not alias discovery. No registry,
config file, key-builder order, consolidation rule, preflight rule, prompt or verifier
changes.

## Consequences

- A combined form of two known names now:
  - shares an identity in the historical shortlist;
  - groups in within-run consolidation;
  - is caught by the CREATE preflight;
  - gets the entity's primary-source query.

  The GWC shape from the M5.6 smoke and the SABIC AN lifecycle shape are pinned in
  `tests/test_display_form_identity.py`.
- Stored entity strings are never rewritten. Only equality changes.
- **Trade Corridors narrows.** A corridor written as an unconfigured name with a known
  alias in parentheses ("Unconfigured wording (TITR)") no longer resolves. The forms
  observed in real runs still resolve, because both parts are configured. No fixture
  contains such a string. A before/after snapshot of every fixture's identity keys,
  shortlists and verification queries (543 items) was identical.
- Carriers and source authorities benefit because they share `find()`. No Shipping golden
  input moved.
- An unlisted variant is still a conservative miss. "Gulf Warehousing Company (GWC
  Qatar)" resolves only once a person lists "GWC Qatar" with evidence.

## Alternatives considered

**Keep the corridor special case and add company and zone copies.** Rejected. That is
three rules, and the corridor rule's one-sided match is the unsafe merge.

**Resolve on either part** (the old corridor behaviour). Rejected. A parenthesis would
become enough to join an unknown name to a known identity.

**A prompt rule telling extraction to name each entity once.** Rejected as the fix. It
changes every domain's model input and golden files, and it still depends on the model
complying. Identity belongs in deterministic code (ADR-0017).

**Split "A (B)" into two entity strings.** Rejected. It rewrites the model's entity
strings, and when B is descriptive it produces a false entity.

**Resolve across registries in the key builders.** Not needed. Registries are disjoint,
so a cross-registry pair can never be the same identity. Working per registry keeps the
evidence query, which calls `find()` directly, covered too.
