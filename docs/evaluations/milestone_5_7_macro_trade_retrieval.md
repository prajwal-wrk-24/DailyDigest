# Milestone 5.7 - Macroeconomic & Trade Releases: indicator universe, queries and live smoke

This records three things:
- how the indicator universe and its sources were chosen and verified;
- what the live query checks showed about query design;
- what the live end-to-end smoke run produced.

**Brave remains the production default.** No Brave vs Exa sub-test was run; the brief made
it optional, and nothing here depends on it.

## Indicator universe

An indicator entered `config/economic_indicators.yaml` only if all four held, checked
live in September 2026 with Brave searches:
1. it is published on a regular schedule;
2. it is strategically relevant to DP World GCC (activity, trade, prices, investment);
3. it is announced through official releases or reliable news;
4. the search layer can find it.

**20 indicator families:**

| Level | Indicators |
|---|---|
| Regional | GCC GDP |
| UAE | GDP, non-oil foreign trade, PMI, FDI inflows |
| Dubai | GDP, PMI |
| Abu Dhabi | GDP, non-oil foreign trade |
| Saudi Arabia | GDP, CPI, merchandise and non-oil exports, industrial production, PMI, FDI inflows |
| Oman, Qatar, Bahrain, Kuwait | GDP each; Qatar PMI |

**Dropped:**
- **Dubai non-oil trade:** no recurring standalone release in 2026. The UAE-wide figure
  is announced instead, through the Dubai Media Office.
- **Qatar CPI:** published by the NPC, but the search layer surfaced only data-aggregator
  pages, never release coverage.

**Kept with a caveat:**
- **Kuwait GDP:** CSB's own releases are thinly covered (aggregators and bank notes), but
  IMF and World Bank forecasts reach it.

**18 issuers**, each domain confirmed with a `site:` search returning the institution's
own pages:

| Kind | Issuers (domain) |
|---|---|
| Statistics offices | FCSC (`fcsc.gov.ae`), Dubai Statistics Center (`dsc.gov.ae`), SCAD (`scad.gov.ae`), GASTAT (`stats.gov.sa`), NCSI (`ncsi.gov.om`), NPC (`npc.qa`), iGA (`iga.gov.bh`), CSB Kuwait (`csb.gov.kw`), GCC-Stat (`gccstat.org`) |
| Central bank, ministries, government | CBUAE (`centralbank.ae`), UAE Government / Cabinet (`uaecabinet.ae`), UAE Ministry of Investment (`invest.gov.ae`), Saudi Ministry of Finance (`mof.gov.sa`) |
| Supranational | IMF (`imf.org`), World Bank (`worldbank.org`), UNCTAD (`unctad.org`) |
| Survey compilers | S&P Global (`pmi.spglobal.com`) for the UAE, Dubai and Riyad Bank Saudi PMIs; Qatar Financial Centre (`qfc.qa`) for its PMI |

No commercial bank, consultancy or rating agency is an issuer. Their forecasts are
rejected, which the extraction and verification fixtures test.

## Query design

**Quoted names ORed together return nothing.** The pattern competitor and zone queries use
- `("UAE GDP" OR "UAE non-oil GDP" OR ...) (growth OR ...)` - returned **zero** Brave
results, even over 31 days. Sources write "the UAE's GDP" or "UAE real GDP", not the exact
phrase. Plain keyword queries returned current release coverage:

| Query | 31-day check |
|---|---|
| `("UAE GDP" OR "UAE non-oil GDP" OR "UAE economic growth") (growth OR ... OR "first half")` | 0 results |
| `"UAE GDP" (growth OR forecast)` | 6, mostly commentary |
| `UAE non-oil foreign trade` | H1 2026 release coverage (Gulf News, Emirates 24/7, Nukta) |
| `UAE PMI non-oil private sector` | August PMI coverage (Zawya, Gulf News, Gulf Today) |
| `Saudi inflation GASTAT` | August CPI coverage (Arab News, Saudi Gazette) |
| `Oman GDP growth NCSI` | Q2 2026 GDP coverage (Muscat Daily) |

So each indicator carries **one plain-keyword query written by a person** (`query` in the
registry). The profile switch `tracks_indicator_releases` issues them:
- 5 mandatory sweeps: WAM, Dubai Media Office, The National, Gulf News, Saudi Press
  Agency;
- 20 indicator queries;
- 3 themes: IMF forecast, World Bank Gulf Economic Update, GCC-Stat;
- **28 queries** in all, under the 30 cap.

There is no indicator × geography × stage product. Plain queries are noisy (Wikipedia and
data-aggregator pages); extraction filters them.

## Live smoke run (plans only)

| | |
|---|---|
| Command | `python -m daily_digest.verification.smoke --domain MACROECONOMICS_TRADE --max-candidates 6` |
| Run | 2026-09-25 05:48 UTC, 7-day freshness, `run_01a0d71a-563a-71eb-8ff0-807e537d797e` (gitignored) |
| Queries (6) | `indicator:uae-gdp`, `indicator:uae-pmi`, `indicator:saudi-cpi`, `indicator:saudi-merchandise-trade`, `indicator:oman-gdp`, `theme:imf-gcc-forecast` |
| Canonical ledger | unchanged (empty; SHA-256 identical before and after) |

**Flow:**
- 6 queries returned 60 results, 10 each;
- 53 unique canonical URLs (7 repeated pages not re-extracted);
- 53 Luna calls produced 4 candidates;
- consolidation made 3 developments;
- 9 evidence searches (3 avoided) fed 3 Sol calls;
- 3 plans: CREATE ×2, NONE ×1;
- the CREATE preflight was clear (0 collisions);
- no extraction, verification or collection errors.

| Candidate release | Found by | Group | Evidence | Decision |
|---|---|---|---|---|
| CBUAE forecast: UAE real GDP growth 5.6% in 2026 (`uae-gdp\|2026`, FORECAST, `cbuae`) | a GitHub issue page summarising reports | 1 | the `site:centralbank.ae` query found the March 2026 Quarterly Economic Review | **STALE**: the forecast dates from March, and nothing new was released |
| GASTAT July merchandise trade (`saudi-merchandise-trade\|2026-07`, ACTUAL, no figures in the snippet) | Arab News | 1 | Arab News, Economy Middle East | **NEW**, reportable, tracked, date unknown |
| NCSI: Oman real GDP +5.1% in Q2 2026, after 3.0% in Q1 (`oman-gdp\|2026-Q2`, ACTUAL) | Muscat Daily and its PressReader copy | **2, consolidated** (same release, stage and issuer) | Muscat Daily | **NEW**, reportable, tracked, dated 20 September; conflict recorded - one outlet calls the data "preliminary" |

- **Duplicate coverage.** Two outlets' pages of one Oman release became one development,
  one evidence packet and one verification.
- **Forecast-to-actual links.** None could arise: the canonical ledger is empty, so
  nothing was shortlisted. The lifecycle fixture proves the link (verification baseline).
- **Stage ambiguity.** Luna read the Oman figure as ACTUAL. Sol recorded that another
  report calls it preliminary, but does not relabel (ADR-0024 known limit).
- **Quiet week.** The August PMIs (3 September) and Saudi CPI (15 September) were
  outside the 7-day window. Those queries correctly yielded no candidate: the Saudi CPI
  query surfaced construction-cost and operating-revenue indices, which are not
  configured. Nothing was tuned for volume.

**Usage:**

| Stage | Calls | Input tokens (cached) | Output tokens (reasoning) | Time |
|---|---|---|---|---|
| Brave collection | 6 searches | - | - | 3.6 s |
| Luna extraction | 53 | 306,230 (155,131) | 10,822 | 147.6 s |
| Brave evidence | 9 searches | - | - | - |
| Sol verification | 3 | 13,369 (4,680) | 3,418 (2,516) | 60.5 s |

Estimated cost reads $0.00 because no pricing is configured.
