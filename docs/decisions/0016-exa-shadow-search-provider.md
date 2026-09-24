# ADR-0016: Exa as a second, shadow-only search provider

- **Status:** Accepted
- **Date:** 2026-09-24
- **Milestone:** 5.2

## Context

Brave has been the only search provider since Milestone 2 (ADR-0007). Its weakest
observed area is current official-source monitoring: the Government & Regulation work
(M5, M5.1) showed that official-site `site:` sweeps return few fresh, dated pages. An
external notebook comparison suggested Exa might retrieve more current and first-party
material, while Brave covers more domains.

That claim needed testing inside the real pipeline - same queries, same extraction, same
verification - before any production decision. Four things had to be settled.

1. Where a second provider plugs in.
2. How its date and domain filters are expressed without leaking provider specifics into
   the business models.
3. How a comparison holds its time window fixed.
4. What happens to the retry duplication ADR-0010 said to extract "if a third provider
   needs it".

## Decision

**Exa implements the existing `SearchProvider` contract**
(`providers/exa.py`, `ExaSearchProvider`). There is no separate pipeline, extractor,
verifier, ledger, router, blender or provider-specific result model. Exa results are
normalised into the existing `SearchResult` at the provider boundary, and nothing
downstream can tell which provider produced a result except the `provider` field. The
wire contract was verified against the official API reference, the `exa-py` SDK source
and one live probe:

- `POST https://api.exa.ai/search` with an `x-api-key` header;
- `type: "auto"`, `numResults`, and `startPublishedDate` for freshness;
- `includeDomains`, and `contents.highlights` capped at 400 characters, never full text.

Errors map onto the existing hierarchy, with no new type:

| Exa response | Provider error |
|---|---|
| 401, 403 | auth |
| 402 (out of credit) | auth: non-retryable, a property of the key |
| 429 | rate limit, honouring `Retry-After` |
| 5xx, network failure, timeout | transient |
| other 4xx, malformed body | response |

**Two provider-neutral contract additions, nothing provider-specific.**

- `SearchRequest.include_domains` restricts results to bare domains. A provider that
  cannot express it refuses it: Brave raises `ValueError` before any request, the same
  way it refuses an undocumented freshness value (M5.1), because silently ignoring a
  restriction would widen the search.
- `SearchResponse.reported_cost_usd` carries a provider's own per-request cost when it
  reports one. Exa does; Brave does not. It is never estimated.

**Freshness is expressed per provider, and a comparison pins its clock.** Brave keeps its
documented `pd`/`pw`/`pm`/`py` codes, unchanged. Exa sends
`startPublishedDate = reference_time - freshness_days`. `reference_time` is a constructor
argument, so a shadow run fixes one `RUN_NOW` and every query and every
inside/outside-window classification counts back from it. The classification is inclusive
by date, so a page dated exactly N days before the run day counts as inside. For both
providers, dates remain page-date metadata, never evidence that an event is current
(`docs/architecture.md` §7.1a). Exa documents `publishedDate` as an estimate, and a live
probe showed static regulation pages carrying recent crawl dates.

**Brave stays the production default.** `collection.search_provider: brave` in
`config/app.yaml` and the two-entry `build_search_provider` function select a provider.
`--provider {brave,exa}` exists only on the manual `collection.poc` and `extraction.smoke`
commands, and there is no "both" mode for production.

**The comparison is its own manual command, `verification/shadow.py`.** It runs the same
configured queries through both providers and keeps the results separate through the same
`CandidateExtractor` and a bounded `CandidateVerifier`. Verification evidence comes from
Brave for both arms, because that is production verification, and the discovery provider
must be the only variable. It does not import the Story Ledger.

**Retry/backoff is duplicated a third time, deliberately.** ADR-0010 said the Brave and
OpenAI retry logic should be extracted when a third provider needed it. Exa is that third
provider. The extraction is still deferred, because it would change the Brave adapter
during a milestone whose premise is that Brave's behaviour does not move. It is roughly
ten lines, now copied three times, and is the first refactor to make if Exa graduates
beyond shadow use.

## Consequences

A provider comparison is now a repeatable command rather than an external notebook, and
it measures what matters downstream: verified developments per result and per Sol call,
provider-unique findings, and first-party share by configuration. It does not rely on raw
result counts.

The search contract grows by two optional fields. Every existing request is unchanged,
which the Shipping golden files and Brave parameter tests pin.

The costs:

- **A second key and a second bill** exist only for evaluation until a decision is made.
- **The comparison is not perfectly symmetric.** Brave's `pw` counts back from Brave's
  clock, while Exa's window counts back from `RUN_NOW`. Brave's date filter is
  undocumented in precision and Exa's is an estimated date. Snippets differ in origin,
  Brave descriptions against Exa highlights capped to a comparable length. These are
  recorded, not engineered away.
- **Boolean query syntax is shared verbatim.** The configured queries were written for
  Brave, and Exa's neural search may read them differently. That is part of what is being
  measured, not corrected for.
- **Retry duplication** grows, as above.

## Alternatives considered

**A comparison script outside the package, as in the notebook.** Rejected. It would not
exercise the real normalisation, extraction and verification code, which is exactly what
the question is about.

**Blending, routing or fallback now.** Rejected, because those are the decisions this
evidence is meant to inform.

**`include_domains` translated to `site:` for Brave.** Rejected. It would silently change
Brave's query text, and Brave's existing mandatory-source sweeps already express the
restriction in the query.

**Recomputing "now" per request for Exa in evaluations.** Rejected. It would let the
window drift during a run and reintroduce the boundary error the notebook had.
