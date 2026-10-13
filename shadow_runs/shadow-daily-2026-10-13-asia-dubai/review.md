# Shadow run review: shadow-daily-2026-10-13-asia-dubai

- **Outcome:** FAILED_PROVIDER
- **Status recorded:** FAILED
- **Window (Asia/Dubai):** 2026-10-12 00:00 to 2026-10-13 00:00
- **Attempts:** 1
- **Error (quota_exhausted):** verification: ProviderQuotaExhaustedError: OpenAI reports the account's quota is exhausted (insufficient_quota, HTTP 429); not retried

## Duplicate adjudication (automatic; ADR-0030)

- SHIPPING_MARITIME: `dfp_35124c757a16806e3dfb1d092ef066a2` **DIFFERENT_DEVELOPMENT**
  - `grp_01a1342f-2a1a-738a-99a0-58fc0e042488` Strait of Hormuz reported closed
  - vs `grp_01a13431-004e-7076-b1cd-caf2872e8086` War-risk insurance premiums spike for Strait of Hormuz shipping
  - reason: Group A reports the Strait of Hormuz being closed, while Group B reports rising war-risk insurance premiums and tanker shipping costs. These are distinct developments, even though both concern Hormuz shipping.
- SHIPPING_MARITIME: `dfp_ac0bcd923ffb13ef824456fca9faed8d` **DIFFERENT_DEVELOPMENT**
  - `grp_01a13432-8d27-73c5-be65-fece47e445af` Attacks on vessels surge around the Strait of Hormuz
  - vs `grp_01a13432-dea1-7156-adbc-891422736486` US blockade of Iranian ports and attacks disrupt shipping around the Strait of Hormuz
  - reason: Group A reports Iranian attacks on tankers and a container ship, including six struck on Sunday. Group B reports US enforcement of a blockade of Iranian ports, including ships disabled and vessels turned back; these are distinct actions, despite both disrupting shipping around the Strait of Hormuz.
- GOVERNMENT_REGULATION: `dfp_dc3ca78ea99e937fce6607e6a119ee89` **SAME_DEVELOPMENT**, cached
  - `grp_01a13437-661c-7154-9954-3e492afcad2c` US sanctions UAE-based ship managers over alleged Iranian oil transport
  - vs `grp_01a13437-c33c-72e8-b563-c8b2f055a004` US sanctions UAE firms over trade in Iranian petrochemical products
  - reason: Both reports describe the same U.S. sanctions action against UAE firms tied to Iranian trade, naming Horizon Ship Management and the similarly named Hasonite/Hessonite Ship Management. Group B adds ArabianPro Materials and details the alleged activity, but does not indicate a separate sanctions event.
- GOVERNMENT_REGULATION: `dfp_39ba059573fe8ce8d64710a4cf5678ff` **SAME_DEVELOPMENT**
  - `grp_01a13438-f910-73da-87b9-0fbc000ee737` UAE-EAEU Economic Partnership Agreement enters into force
  - vs `grp_01a13439-1688-7179-b628-533485b22b38` UAE–EAEU Economic Partnership Agreement enters into force
  - reason: Both reports describe the UAE–EAEU Economic Partnership Agreement entering into force. Group B’s mention of Armenia adds detail about the participating markets, not a separate event.
- GOVERNMENT_REGULATION: `dfp_4b12b49fe92fd119acdab0ee6b913953` **DIFFERENT_DEVELOPMENT**
  - `grp_01a13438-f910-73da-87b9-0fbc000ee737` UAE-EAEU Economic Partnership Agreement enters into force
  - vs `grp_01a13439-2d2e-7008-b506-190ac7888eb6` UAE and Thailand conclude negotiations for a Comprehensive Economic Partnership Agreement
  - reason: Group A reports the UAE–EAEU Economic Partnership Agreement entering into force, while Group B reports the UAE and Thailand concluding negotiations for a separate agreement. The parties and stages differ.
- GOVERNMENT_REGULATION: `dfp_b78bb91b69e84dcdfccb40ebc41d56a7` **DIFFERENT_DEVELOPMENT**
  - `grp_01a13438-f910-73da-87b9-0fbc000ee737` UAE-EAEU Economic Partnership Agreement enters into force
  - vs `grp_01a13439-3b64-7162-92f9-e3e3d32b84c8` UAE and Thailand conclude CEPA negotiations
  - reason: Group A reports the UAE–EAEU Economic Partnership Agreement entering into force; Group B reports the UAE and Thailand concluding negotiations on a separate CEPA. The parties and the agreement milestone differ.
- GOVERNMENT_REGULATION: `dfp_910d4dedb83e4e98d4c01741c5216cd9` **DIFFERENT_DEVELOPMENT**
  - `grp_01a13438-f910-73da-87b9-0fbc000ee737` UAE-EAEU Economic Partnership Agreement enters into force
  - vs `grp_01a13439-6b3f-7160-869a-2bb4e3dc37bb` UAE and Azerbaijan sign a Comprehensive Economic Partnership Agreement
  - reason: Group A reports the UAE–EAEU agreement entering into force, while Group B reports the UAE signing a trade agreement with Azerbaijan. These are different agreements and actions.
- GOVERNMENT_REGULATION: `dfp_848ddb01f2c983d0c5d123b909c87960` **DIFFERENT_DEVELOPMENT**
  - `grp_01a13439-1688-7179-b628-533485b22b38` UAE–EAEU Economic Partnership Agreement enters into force
  - vs `grp_01a13439-2d2e-7008-b506-190ac7888eb6` UAE and Thailand conclude negotiations for a Comprehensive Economic Partnership Agreement
  - reason: Group A reports the UAE–EAEU agreement entering into force, with Armenia named as a participating market. Group B reports the separate UAE–Thailand CEPA negotiations concluding, before signing and ratification.
- GOVERNMENT_REGULATION: `dfp_a2e457f87e35666b08d24df5269ec6ea` **DIFFERENT_DEVELOPMENT**
  - `grp_01a13439-1688-7179-b628-533485b22b38` UAE–EAEU Economic Partnership Agreement enters into force
  - vs `grp_01a13439-3b64-7162-92f9-e3e3d32b84c8` UAE and Thailand conclude CEPA negotiations
  - reason: Group A reports the UAE–EAEU agreement entering into force, naming Armenia as a participating market. Group B reports the UAE and Thailand concluding negotiations on a separate agreement, involving different parties and a different milestone.
- GOVERNMENT_REGULATION: `dfp_a42a765ddace86f98e51b0f3a478133a` **DIFFERENT_DEVELOPMENT**
  - `grp_01a13439-1688-7179-b628-533485b22b38` UAE–EAEU Economic Partnership Agreement enters into force
  - vs `grp_01a13439-6b3f-7160-869a-2bb4e3dc37bb` UAE and Azerbaijan sign a Comprehensive Economic Partnership Agreement
  - reason: Group A reports the UAE–Eurasian Economic Union agreement entering into force, while Group B reports the UAE signing a separate agreement with Azerbaijan. The parties and action/stage differ.
- GOVERNMENT_REGULATION: `dfp_20effce8afa7593622dcab0467e6ec81` **SAME_DEVELOPMENT**
  - `grp_01a13439-2d2e-7008-b506-190ac7888eb6` UAE and Thailand conclude negotiations for a Comprehensive Economic Partnership Agreement
  - vs `grp_01a13439-3b64-7162-92f9-e3e3d32b84c8` UAE and Thailand conclude CEPA negotiations
  - reason: All reports describe the UAE and Thailand concluding negotiations on the same Comprehensive Economic Partnership Agreement on 2026-10-08. Differences are limited to wording and added detail about expected benefits and the agreement’s later signing and ratification.
- GOVERNMENT_REGULATION: `dfp_c736003a25788dbda08f017c31f7663b` **DIFFERENT_DEVELOPMENT**
  - `grp_01a13439-2d2e-7008-b506-190ac7888eb6` UAE and Thailand conclude negotiations for a Comprehensive Economic Partnership Agreement
  - vs `grp_01a13439-6b3f-7160-869a-2bb4e3dc37bb` UAE and Azerbaijan sign a Comprehensive Economic Partnership Agreement
  - reason: Group A reports the conclusion of CEPA negotiations between the UAE and Thailand. Group B reports the UAE signing a trade deal with Azerbaijan, a different counterparty and a different agreement event.
- GOVERNMENT_REGULATION: `dfp_ab924e7fcad01a3c27d0b24ee5266368` **DIFFERENT_DEVELOPMENT**, cached
  - `grp_01a13439-3b64-7162-92f9-e3e3d32b84c8` UAE and Thailand conclude CEPA negotiations
  - vs `grp_01a13439-6b3f-7160-869a-2bb4e3dc37bb` UAE and Azerbaijan sign a Comprehensive Economic Partnership Agreement
  - reason: Group A reports the UAE concluding CEPA negotiations with Thailand, while Group B reports the UAE signing a trade deal with Azerbaijan. The counterparties and agreement actions differ.
- COMPETITORS_INFRASTRUCTURE: `dfp_d4119bbc02f531323ff0bdddf561579e` **SAME_DEVELOPMENT**
  - `grp_01a1343b-a8cd-7296-b648-2d0bde474944` DP World signs 15-year concession for New Mooring Container Terminal at Chittagong port
  - vs `grp_01a1343d-fb0d-7320-9983-50b46021868a` DP World expected to sign a 15-year agreement to operate Chittagong Port’s NCT
  - reason: Both reports concern DP World’s 15-year concession to operate the same New Mooring Container Terminal at Chittagong Port. One says it was signed, while the other describes the expected signing of that same agreement and its prior approval, rather than a separate concession.
- COMPETITORS_INFRASTRUCTURE: `dfp_2980622916db4d330797fd15eb3654d5` **SAME_DEVELOPMENT**
  - `grp_01a1343c-c10e-72b8-b8ed-b52c3579289b` Saudi Global Ports launches a terminal operating system for its dedicated multipurpose terminal
  - vs `grp_01a1343c-d35a-7253-aeb2-6a0cfc867dbe` Saudi Global Ports launches Terminal Operating System at King Abdulaziz Port multipurpose terminals
  - reason: All reports describe Saudi Global Ports launching a terminal operating system at the multipurpose terminal(s) in Dammam’s King Abdulaziz Port. The differences are naming and detail, not a distinct launch.
- COMPETITORS_INFRASTRUCTURE: `dfp_2c4edcdbd738d82adfb3eb2b78391c52` **SAME_DEVELOPMENT**
  - `grp_01a1343c-c10e-72b8-b8ed-b52c3579289b` Saudi Global Ports launches a terminal operating system for its dedicated multipurpose terminal
  - vs `grp_01a1343c-e3df-7117-b462-185b4dd6a294` Mawani and Saudi Global Ports launch a new terminal operating system at King Abdulaziz Port
  - reason: Both groups describe Saudi Global Ports' launch of a terminal operating system at the multipurpose terminals of King Abdulaziz Port in Dammam. The references to a dedicated terminal and Dammam multipurpose terminals are consistent with the same facility and launch.
- COMPETITORS_INFRASTRUCTURE: `dfp_4cb19f2fd72202da59b8baf66f7d2b0b` **SAME_DEVELOPMENT**
  - `grp_01a1343c-d35a-7253-aeb2-6a0cfc867dbe` Saudi Global Ports launches Terminal Operating System at King Abdulaziz Port multipurpose terminals
  - vs `grp_01a1343c-e3df-7117-b462-185b4dd6a294` Mawani and Saudi Global Ports launch a new terminal operating system at King Abdulaziz Port
  - reason: Both groups describe SGP’s launch of a Terminal Operating System at the multipurpose terminals of King Abdulaziz Port in Dammam. The wording and publication dates differ, but the action and facility are the same.
- COMPETITORS_INFRASTRUCTURE: `dfp_31b060abd245826f2510eb783fcc7380` **SAME_DEVELOPMENT**
  - `grp_01a1343d-7ede-7309-a3a2-9a4146010b9c` RSGT International expresses interest in Chittagong port terminal projects
  - vs `grp_01a1343d-c9a1-70cc-b33d-cb8cabb8052d` RSGT International expressed interest in Chittagong port terminal projects
  - reason: Both reports describe RSGT International expressing interest in the same three Chittagong port terminal projects under the PPP model. The different publication dates, headlines, and event-type labels do not indicate different actions.
- COMPETITORS_INFRASTRUCTURE: `dfp_0130b299b78c91ffea20d71a69c85d18` **SAME_DEVELOPMENT**, cached
  - `grp_01a13440-0e71-70f1-a2dc-18ec7ef043c6` BlackRock discloses a 5% stake in HPH Trust
  - vs `grp_01a13440-24ee-73d1-886a-dd1b053431ba` BlackRock reaches 5% holding in Hutchison Port Holdings Trust
  - reason: Both reports describe BlackRock reaching a 5% stake in Hutchison Port Holdings Trust (HPH Trust), the same entity. Group B adds the investment value, but no different transaction or period is indicated.
- COMPETITORS_INFRASTRUCTURE: `dfp_a0311e11d4d68961d172c01becf3adfa` **SAME_DEVELOPMENT**
  - `grp_01a13440-f38b-7135-ba87-76c84d60efac` MTC and APM Terminals advance a US$231 million expansion of Callao’s North Dock
  - vs `grp_01a13441-1748-7107-9c66-ede3429c2e9d` APM Terminals Callao plans a USD 231 million North Terminal expansion, including construction of Pier 5C.
  - reason: Both reports describe APM Terminals Callao’s planned US$231 million expansion of Callao’s North Terminal, with B specifying Pier 5C as part of that expansion. The differences are in detail and wording, not the development.
- COMPETITORS_INFRASTRUCTURE: `dfp_13e18475164dc2a6037e0e52784fa391` **DIFFERENT_DEVELOPMENT**, cached
  - `grp_01a13440-f38b-7135-ba87-76c84d60efac` MTC and APM Terminals advance a US$231 million expansion of Callao’s North Dock
  - vs `grp_01a13441-63a6-7128-8b2d-18b4e471b35c` APM Terminals Callao commenced phase 3B of the North Multipurpose Terminal modernization, which will expand capacity
  - reason: Group A reports discussions about a US$231 million investment, while Group B reports the start of phase 3B of a US$570 million modernization project. The different amounts and distinct stages mean the reports do not establish the same specific development.
- COMPETITORS_INFRASTRUCTURE: `dfp_10826bfb9c4820c318b9ad589b6b6276` **DIFFERENT_DEVELOPMENT**, cached
  - `grp_01a13441-1748-7107-9c66-ede3429c2e9d` APM Terminals Callao plans a USD 231 million North Terminal expansion, including construction of Pier 5C.
  - vs `grp_01a13441-63a6-7128-8b2d-18b4e471b35c` APM Terminals Callao commenced phase 3B of the North Multipurpose Terminal modernization, which will expand capacity
  - reason: Group A reports a USD 231 million expansion centered on building Pier 5C, while Group B reports commencement of Phase 3B of a USD 570 million modernization with specified capacity increases. The reports do not establish that these are the same project or phase.

## Metrics

| | |
|---|---|
| searches | 75 |
| raw_results | 362 |
| unique_pages | 311 |
| luna_candidates | 65 |
| developments_verified | 49 |
| verdicts | {'DUPLICATE': 27, 'NEW': 2, 'REJECT': 5, 'STALE': 14, 'UPDATE': 1} |
| plans | {'CREATE': 1, 'NONE': 47, 'UPDATE': 1} |
| ledger_created | 1 |
| ledger_updated | 1 |
| reportable | 2 |
| errors | {'collection': 0, 'extraction': 0, 'verification': 0} |
| collision | {'status': 'clear', 'waived': []} |
| duplicate_adjudication | {'ambiguous_pairs': 22, 'adjudicator_calls': 17, 'cache_hits': 5, 'same': 10, 'different': 12, 'uncertain': 0, 'errors': 0, 'merged_clusters': 8, 'input_tokens': 20855, 'output_tokens': 1409} |
| retries | 0 |
| runtime_seconds | 2259.4 |

## Reviewer feedback (M9B; not read by the pipeline)

- [ ] missed important story:
- [ ] irrelevant story included:
- [ ] wrong prominence:
- [ ] digest too long / too short:
- [ ] duplicated or repetitive:
- [ ] early warning useful:
- [ ] early warning too late:
- [ ] Watchlist / Watch Ahead useful or not:
- [ ] weak 'Why it matters':
- [ ] incorrect emphasis:
- [ ] Weekly progression useful or not:
- [ ] macro section too detailed / not detailed enough:
- [ ] source conflict should have been surfaced:
