# Milestone 5.2 - Brave vs Exa shadow comparison

- **Status:** baseline recorded; no production change
- **Date:** 2026-09-24
- **Command:** `python -m daily_digest.verification.shadow` (defaults: `--max-verify 8`)
- **Raw report:** `evals/results/brave_vs_exa_shadow_20260924T055324Z.json` (gitignored)
- **Decision record:** ADR-0016
- **Runs:** one complete comparison (see Limitations)

## Question

Does Exa, run through the unchanged pipeline, discover more useful, verified
developments than Brave - especially from current official sources, Brave's known weak
point (M5, M5.1)? Brave remains the production default whatever the answer. This
document records evidence; it does not implement a recommendation.

## Setup

| | |
|---|---|
| `RUN_NOW` | `2026-09-24T05:53:24.750254Z` (pinned once for the whole run) |
| `WINDOW_START` | `2026-09-17T05:53:24.750254Z` (`RUN_NOW - 7 days`) |
| `WINDOW_END` | `RUN_NOW` |
| Window test | inclusive by date on `WINDOW_START.date()`; undated results are never inferred |
| `max_results` | 10 per query, both providers (`collection.max_results_per_query`) |
| Freshness | 7 days, both providers |
| Brave | unchanged production adapter: `GET /res/v1/web/search`, `count=10`, `freshness=pw` (M5.1 mapping). Its `pw` counts back from Brave's clock, not `RUN_NOW` |
| Exa | `POST https://api.exa.ai/search`, `type: "auto"`, `numResults: 10`, `startPublishedDate = RUN_NOW - 7d`, `contents.highlights.maxCharacters: 400` (no full text); `includeDomains` only in the official-source sub-test |
| Extraction | `gpt-6-luna`, the domain's unchanged prompt and profile, run separately per provider, deduplicated by URL within each provider and suite |
| Verification | `gpt-6-sol` (high effort), unchanged prompt; the first 8 candidates per provider per domain, in query order. **Evidence searches use Brave for both arms**, so the discovery provider is the only variable. The shortlist has no prior stories, because the canonical ledger is empty |
| Useful | `NEW` + `UPDATE` + `MONITOR` |
| First-party | host matches a configured non-`NEWS_MEDIA` source domain or a carrier `official_domain` - deterministic, from configuration |

Nothing changed in the Luna or Sol models, prompts, reasoning effort, materiality,
taxonomy, ledger semantics or mutation logic. Both arms receive exactly the same query
text.

### Query subset (configured queries, verbatim)

- **Shipping & Maritime (6):**
  - `theme:service-change`
  - `theme:jebel-ali-port`
  - `corridor:red-sea-suez`
  - `theme:insurance-risk`
  - `theme:surcharge`
  - `theme:fleet-capacity`
- **Government & Regulation (7):**
  - `theme:customs-rules`
  - `theme:tariffs-trade-measures`
  - `theme:foreign-investment`
  - `theme:free-economic-zones`
  - `theme:logistics-maritime-regulation`
  - `theme:sanctions`
  - `theme:implementation-dates`
- **Official-source sub-test (6):**
  - **Domains:** `wam.ae`, `dubaicustoms.gov.ae`, `moet.gov.ae`, `zatca.gov.sa`, `spa.gov.sa`, `mawani.gov.sa`.
  - **Brave:** the production sweep, `site:<domain> (regulation OR decree OR law OR resolution OR customs OR tariff OR "free zone" OR investment OR incentive OR trade)`.
  - **Exa:** the same terms, without `site:`, plus `includeDomains: [<domain>]`.

## Retrieval

| Suite | Provider | Results | Unique URLs | Repeated | Inside / outside / undated | Unique domains | Top-1 share | Top-3 share | First-party | Mean latency |
|---|---|---|---|---|---|---|---|---|---|---|
| Shipping | Brave | 47 | 45 | 2 | 47 / 0 / 0 | 34 | 13% | 28% | 1 (2%) | 0.59 s |
| Shipping | Exa | 60 | 55 | 5 | 60 / 0 / 0 | 32 | 20% | 40% | 4 (7%) | 1.83 s |
| Gov & Reg | Brave | 46 | 44 | 2 | 46 / 0 / 0 | 25 | 20% | 43% | 0 (0%) | 0.50 s |
| Gov & Reg | Exa | 70 | 60 | 10 | 69 / 0 / 1 | 51 | 9% | 19% | 2 (3%) | 2.24 s |
| Official | Brave | 0 | 0 | 0 | - | 0 | - | - | 0 | 0.31 s |
| Official | Exa | 13 | 13 | 0 | 13 / 0 / 0 | 2 | 77% | 100% | 13 (100%) | 1.25 s |

All 19 queries succeeded for both providers, with no provider errors and no retries.
Brave averaged 6.7 (Shipping) and 6.6 (Gov & Reg) results per query. Exa always
returned the full 10 per general query.

**Top domains.**

| Suite | Brave | Exa |
|---|---|---|
| Shipping | `en.wikipedia.org` 6, `dataportuaria.com` 5, `chrobinson.com` 2 | `infomarine.net` 12, `worldports.org` 8, `container-news.com` 4 |
| Gov & Reg | `en.wikipedia.org` 9, `gulfnews.com` 6, `gccbusinessnews.com` 5 | `jarayid.com` 6, `worldports.org` 4, `timesofoman.com` 3 |

Brave's `pw` filter admits Wikipedia pages, whose page age is a recent edit. Exa's
concentration comes from trade-press and aggregator sites.

## Official-source sub-test

| Domain | Brave results | Exa results | Exa inside window | Exa on-target |
|---|---|---|---|---|
| wam.ae | 0 | 10 | 10 | 10 |
| dubaicustoms.gov.ae | 0 | 0 | - | - |
| moet.gov.ae | 0 | 0 | - | - |
| zatca.gov.sa | 0 | 0 | - | - |
| spa.gov.sa | 0 | 3 | 3 | 3 |
| mawani.gov.sa | 0 | 0 | - | - |

**Retrieval.** Brave's production `site:` sweep returned nothing fresh for any of the six
sources in this window, which is consistent with M5.1's `NO_NEW_CONTENT` findings. Exa
returned 13 in-window pages from the two news-agency sources. It returned nothing from the
four ministry and authority sites. `includeDomains` precision was 100%: every result was
on the requested domain.

**Extraction.** Luna found **1 candidate among Exa's 13 official pages**, and 12 of them
were no-candidate results (agency news outside the domain's scope). The sub-test is not
Sol-verified (by design, because verification budget is spent on the discovery suites).
So Exa reaches current agency pages that Brave's sweep does not, but in this window that
reach yielded one extractable development, not a stream of them.

## Candidate extraction (Luna)

| Suite | Provider | Luna calls | Candidates | Per 10 results | No-candidate | Errors |
|---|---|---|---|---|---|---|
| Shipping | Brave | 45 | 18 | 3.83 | 27 | 0 |
| Shipping | Exa | 55 | 37 | 6.17 | 18 | 0 |
| Gov & Reg | Brave | 44 | 13 | 2.83 | 31 | 0 |
| Gov & Reg | Exa | 60 | 23 | 3.29 | 37 | 0 |
| Official | Exa | 13 | 1 | 0.77 | 12 | 0 |

Exa gives Luna more to work with, most strongly in Shipping, where it yielded twice
Brave's candidate count. There were no extraction failures in either arm.

## Verification (Sol)

Each verified candidate got one Sol call.

| Suite | Provider | Sol calls | NEW | UPDATE | DUP | STALE | MONITOR | REJECT | Useful | Report-eligible | Trackable | Useful per Sol call | Useful per result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Shipping | Brave | 8 | 1 | 0 | 0 | 6 | 0 | 1 | 1 | 1 | 1 | 0.13 | 0.021 |
| Shipping | Exa | 8 | 1 | 0 | 0 | 7 | 0 | 0 | 1 | 1 | 1 | 0.13 | 0.017 |
| Gov & Reg | Brave | 8 | 8 | 0 | 0 | 0 | 0 | 0 | 8 | 8 | 7 | 1.00 | 0.174 |
| Gov & Reg | Exa | 8 | 5 | 0 | 0 | 2 | 1 | 0 | 6 | 5 | 6 | 0.75 | 0.086 |

There were no verification errors and no repair attempts in either arm.

- **Shipping.** Sol judged most candidates `STALE` in both arms. The Red Sea, Hormuz and
  war-risk stories retrieved in this window are continuing situations with no new
  development.
- **Scope of the comparison.** Verification is bounded: only 8 of Brave's 18 Shipping
  candidates and 8 of Exa's 37 were verified. For Gov & Reg it was 8 of 13 and 8 of 23.
  Candidates beyond the budget are unjudged, so this compares the first eight each
  provider surfaced in query order, not whole result sets.

### Useful counts overstate distinct developments

Sol has no stories to deduplicate against (the ledger is empty), so repeat articles about
the same event each score as `NEW`. Counting by hand from the headlines:

| Suite | Provider | Useful verdicts | Distinct developments |
|---|---|---|---|
| Shipping | Brave | 1 | 1 - Bab al-Mandeb traffic reportedly halted (middleeastmonitor.com) |
| Shipping | Exa | 1 | 1 - CMA CGM reshapes CIMEX rotations, adding Sohar, Fujairah, Qingdao and Colombo (container-news.com) |
| Gov & Reg | Brave | 8 | 2 - Oman's special-economic-zone and free-zone executive regulations (5 articles); India extends anti-dumping duty on gypsum powder from GCC states (3 articles) |
| Gov & Reg | Exa | 6 | 2 to 3 - Oman's special-economic-zone and free-zone regulations (5 articles, including the RO10m strategic-project threshold and private free-zone rules as sub-aspects); Kuwait three-step customs release for chemical imports (`MONITOR`, not report-eligible) |

On distinct developments per Sol call, the two providers are level in this run.

## Provider-unique findings

Each useful development is matched against everything the other provider *extracted*:
- a normalised URL, or a headline word overlap of 0.5 or more, is a match;
- an overlap from 0.3 up to 0.5 is sent to manual review;
- a match the other side extracted but did not verify also goes to review.

| Suite | Both | Only Brave | Only Exa | Manual review |
|---|---|---|---|---|
| Shipping | 0 | 1 | 1 | 0 |
| Gov & Reg (Brave's 8) | 4 | 3 | - | 1 |
| Gov & Reg (Exa's 6) | 3 | - | 1 | 2 |

**Manual resolution of the review cases.** All three review cases are the Oman
free-zone regulations, which both providers found, so the review bucket resolves to
"both".

**Provider-unique developments.**

| Suite | Provider | Development | Assessment |
|---|---|---|---|
| Shipping | Brave | Bab al-Mandeb shipping halted | A single outlet, and "reportedly". Sol judged it `NEW` without corroborating contrary evidence |
| Shipping | Exa | CMA CGM CIMEX rotation changes with GCC port calls (Sohar, Fujairah) | A concrete carrier service change, squarely in the domain profile. Of the unique findings, this is the most directly relevant to DP World GCC |
| Gov & Reg | Brave | India's anti-dumping duty extension on GCC-origin gypsum | A trade measure affecting GCC exporters |
| Gov & Reg | Exa | Kuwait's chemical customs-release process | `MONITOR`, not report-eligible |

Each provider found one useful development the other missed in each domain.

## Usage

Each Sol call gathered evidence through Brave searches, in both arms.

| | Brave arm | Exa arm |
|---|---|---|
| Discovery searches | 19 (Brave) | 19 (Exa) |
| Evidence searches | 37 | 38 |
| Provider-reported search cost | not reported by Brave | **$0.105** (Exa `costDollars.total`, about $0.0055 per search) |
| Luna calls / input / output tokens | 89 / 198,071 / 25,302 (130,634 cached) | 128 / 288,919 / 41,868 (194,590 cached) |
| Luna time | 343 s | 549 s |
| Sol calls / input / output / reasoning tokens | 16 / 60,031 / 12,663 / 8,198 | 16 / 60,689 / 12,395 / 7,816 |
| Sol time | 150 s | 147 s |

No dollar cost is estimated for Brave or the models here. Exa's larger result sets cost
about 45% more Luna calls for the same queries. Search latency was 3-4x Brave's. The
whole run took about 21 minutes.

## Errors

- **Search providers:** none, and no search retries.
- **Luna and Sol:** none, and no validation failures or repair attempts. One OpenAI
  call failed transiently and succeeded on retry (06:02:09 UTC).

**Model-output issues recorded, not calibrated.**

- **Headline and URL disagree on the India story.** Brave's three India anti-dumping
  items have URLs about "Chinese decor paper", while Luna's headlines say calcined gypsum
  from Iran, Oman, Saudi Arabia and the UAE. The pages probably report several duty
  decisions at once. From the snippet alone, it cannot be confirmed which measure the
  article leads with.
- **One Brave item was report-eligible but not trackable.** Gov & Reg Brave shows
  report-eligible 8 and trackable 7, so one `NEW` was report-eligible but not tracked. The two flags are independent by design (ADR-0008).
- **Sol cannot deduplicate against a story ledger here.** Same-event articles each
  count as `NEW`; see "Useful counts overstate distinct developments" above.

## Limitations

1. **One run, one window.** A 7-day window on one day is a single sample. The
   provider-unique set is one development per provider per domain, too small to
   generalise. No further runs were made in this session: a second run minutes later
   would sample the same 7-day window, not a different time.
2. **Bounded verification.** Only the first 8 candidates per provider per domain were
   judged, so Exa's larger candidate pool is mostly unverified.
3. **The report stores metrics, not per-candidate verdicts.** The JSON holds aggregate
   decisions and the useful developments, but not the headlines of `STALE` or `REJECT`
   candidates. Why each Shipping candidate went stale is not inspectable after the fact.
4. **Asymmetric freshness.** Brave's `pw` counts from Brave's clock with undocumented
   precision. Exa counts from `RUN_NOW` on an estimated `publishedDate`. Both are page-date
   metadata, never event dates (`docs/architecture.md` §7.1a).
5. **Shared query syntax.** The queries were written for Brave's keyword and boolean
   matching. Exa's `auto` search may read the operators differently, and that effect is
   part of what was measured, not corrected for.
6. **The official sub-test covers retrieval only.** It checks what each provider
   reaches. Its one Exa candidate was not Sol-verified.
7. **The provider-unique matching is lexical.** A paraphrase below a 0.3 overlap would
   count as unique. The review cases were resolved by hand.

## Recommendation

**Outcome: B (complementary), provisional and low-confidence.** It sits close to D
(inconclusive) because this is one run.

- **Official-source reach favours Exa.** It returned 13 in-window, on-target agency pages
  where Brave's sweep returned none. But those pages yielded one extractable candidate,
  and no ministry or authority site returned anything from either provider.
- **General discovery is level.** On distinct useful developments per Sol call, the
  providers tie in both domains. Each found one useful development the other missed in
  each domain; Exa's Shipping find (the CMA CGM GCC rotation change) is the more directly
  relevant.
- **Exa costs more to run.** It gives more candidates but uses more Luna calls, has
  higher search latency, and adds a direct per-search charge.
- **Evidence for Exa as the default:** none. It did not clearly outperform Brave.
- **Evidence for a hybrid:** suggestive but insufficient. It points towards Exa for
  official and agency-source sweeps, with Brave for general discovery, but one window
  cannot establish it.
- **Next step:** Brave stays the default. Before any production decision, gather more
  shadow data:
  - several runs on different days;
  - ideally a larger `--max-verify`, so Exa's extra candidates are actually judged;
  - per-candidate verdicts recorded in the report.

Nothing is implemented from this recommendation.
