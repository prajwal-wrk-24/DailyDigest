# Shadow run review: shadow-daily-2026-10-10-asia-dubai

- **Outcome:** BLOCKED_COLLISION
- **Status recorded:** BLOCKED
- **Window (Asia/Dubai):** 2026-10-09 00:00 to 2026-10-10 00:00
- **Attempts:** 1
- **Error (collision):** MACROECONOMICS_TRADE: the CREATE-collision preflight refused the batch (1 possible duplicate pair(s)); nothing was applied

## Blocked by the CREATE-collision preflight

Domain MACROECONOMICS_TRADE; see `runs/run_01a124c0-bd90-704c-b155-f0ef1e719945/mutation_preflight.json`.

- pair `cfp_72b655ca7288f8054d9b0315d52d102e`
  - `grp_01a124c2-68f5-7057-a4a9-38e5dcd4e598` FCSC UAE GDP: real GDP reached AED 961.9bn in H1 2026, up 0.4% year on year
    - https://gulfnews.com/business/economy/uae-economy-reaches-dh9619-billion-in-first-half-of-2026-growing-04-1.500704442
    - https://www.emirates247.com/business/uae-gdp-hits-aed9619bn-in-h1-2026-as-non-oil-economy-grows-18-fcsc-says/6543
  - vs `grp_01a124c2-d2f6-7221-893c-10ed05a1740a` FCSC preliminary estimate: UAE real GDP grew 0.4% year on year in H1 2026
    - http://thepeninsulaqatar.com/article/09/10/2026/uae-economy-grows-04-pct-in-h1-2026-contracts-21-pct-in-q2
  - because: same intelligence domain: MACROECONOMICS_TRADE; same release: uae-gdp|2026-H1

Follow docs/operations/shadow_runbook.md before retrying.

## Duplicate adjudication (automatic; ADR-0030)

- SHIPPING_MARITIME: `dfp_a3afdd71de3b5ab642ccde1a30aa4d1a` **DIFFERENT_DEVELOPMENT**
  - `grp_01a12497-3454-71df-8014-9a0ddb3e9b24` Strait of Hormuz reported closed, with cargo routed via Fujairah and Khor Fakkan
  - vs `grp_01a12498-05a1-731a-9ab0-b2f6fad5734e` Disruption in the Strait of Hormuz drives freight rates and war-risk costs higher
  - reason: Group A reports the Strait’s closure and an alternative cargo-routing arrangement via Fujairah and Khor Fakkan. Group B reports record transit freight rates and rising war-risk and fuel costs—related effects of the disruption, but distinct developments.
- GOVERNMENT_REGULATION: `dfp_f06ae0e565d30e884fd1c1f6b117d49e` **DIFFERENT_DEVELOPMENT**
  - `grp_01a1249b-f467-711b-9843-8149f534ada1` UAE and Saudi Arabia sign rail and energy agreement to boost trade and connectivity
  - vs `grp_01a1249c-3332-711d-938b-fcabc30ffb27` UAE–EAEU trade agreement takes effect, granting preferential tariff access
  - reason: Group A reports the UAE and Saudi Arabia signing an agreement on rail links and electricity-grid integration. Group B reports the UAE–EAEU Economic Partnership Agreement entering into force, a distinct agreement with different parties and trade provisions.
- GOVERNMENT_REGULATION: `dfp_43b2bb9429ddb54ffdde7f364c932259` **DIFFERENT_DEVELOPMENT**
  - `grp_01a1249b-f467-711b-9843-8149f534ada1` UAE and Saudi Arabia sign rail and energy agreement to boost trade and connectivity
  - vs `grp_01a1249e-d3da-72d1-b980-83383a45dcd3` UAE and Thailand conclude CEPA negotiations
  - reason: Group A reports the UAE and Saudi Arabia signing an agreement on rail links and electricity-grid integration. Group B reports the UAE and Thailand concluding negotiations for a CEPA; these involve different counterparties and distinct actions.
- GOVERNMENT_REGULATION: `dfp_babb45333f1b6a41ced242817675e49c` **DIFFERENT_DEVELOPMENT**
  - `grp_01a1249c-3332-711d-938b-fcabc30ffb27` UAE–EAEU trade agreement takes effect, granting preferential tariff access
  - vs `grp_01a1249e-d3da-72d1-b980-83383a45dcd3` UAE and Thailand conclude CEPA negotiations
  - reason: Group A reports the UAE–EAEU agreement entering into force, while Group B reports the UAE and Thailand concluding negotiations for a separate agreement. The counterparties and actions differ.
- GOVERNMENT_REGULATION: `dfp_c500b05b4363bd3cc6834054a9bb7db2` **DIFFERENT_DEVELOPMENT**
  - `grp_01a1249c-444d-71af-9c80-eb5565a02801` UAE and Thailand conclude CEPA negotiations
  - vs `grp_01a1249e-8b3d-7177-9d49-b4a31e2e0cc1` UAE–Philippines CEPA signed
  - reason: Group A reports the UAE concluding CEPA negotiations with Thailand, while Group B reports the UAE signing a CEPA with the Philippines. These are agreements with different counterparties and distinct milestones.
- GOVERNMENT_REGULATION: `dfp_a2ecbd9522366b6f7d938bbf281c3be1` **SAME_DEVELOPMENT**
  - `grp_01a1249c-444d-71af-9c80-eb5565a02801` UAE and Thailand conclude CEPA negotiations
  - vs `grp_01a1249e-c4ad-71f2-8c71-985975cd37be` UAE and Thailand conclude negotiations on a Comprehensive Economic Partnership Agreement
  - reason: Both reports describe the UAE and Thailand concluding negotiations on the same Comprehensive Economic Partnership Agreement (CEPA), published on the same date. The wording and detail differ, but the parties, agreement, and milestone match.
- GOVERNMENT_REGULATION: `dfp_572d4d762bb7296b555c972f01e57d42` **DIFFERENT_DEVELOPMENT**
  - `grp_01a1249e-8b3d-7177-9d49-b4a31e2e0cc1` UAE–Philippines CEPA signed
  - vs `grp_01a1249e-c4ad-71f2-8c71-985975cd37be` UAE and Thailand conclude negotiations on a Comprehensive Economic Partnership Agreement
  - reason: Group A reports the UAE signing a CEPA with the Philippines, while Group B reports the UAE concluding negotiations on a separate CEPA with Thailand. The counterparties differ, and the reported stages differ as well.
- COMPETITORS_INFRASTRUCTURE: `dfp_ca1faf6118480878c4138b42cac32e5c` **SAME_DEVELOPMENT**
  - `grp_01a124a1-232a-726f-8e7c-39a092c347a9` DP World signs 15-year concession to operate Bangladesh’s New Mooring Container Terminal
  - vs `grp_01a124a5-47c9-70d2-b49e-9ee00a1a5873` DP World secures 15-year concession to operate New Mooring Container Terminal
  - reason: Both groups report DP World's 15-year concession to operate the same New Mooring Container Terminal at Chittagong/Chattogram. Group B adds details about the port authority and planned investment, but does not describe a different action or asset.
- COMPETITORS_INFRASTRUCTURE: `dfp_cb03fc7b762f5296c8549c6b155e8d86` **SAME_DEVELOPMENT**
  - `grp_01a124a1-4cf6-72b1-b15e-0e4c176a8483` AD Ports Group acquires Brazil’s CLI for $835 million
  - vs `grp_01a124a1-ebbf-7364-9d1e-9c534a45d371` AD Ports Group completes acquisition of Brazilian port operator CLI
  - reason: Both groups report AD Ports Group’s acquisition of Brazil’s CLI for approximately $835 million (AED 3.1 billion), adding its agri-bulk terminal operations at Santos and Itaqui. The reports differ only in wording and detail about completion and approvals.
- COMPETITORS_INFRASTRUCTURE: `dfp_80951910c1438f9db4193cb89fb50a01` **SAME_DEVELOPMENT**
  - `grp_01a124a1-ebbf-7364-9d1e-9c534a45d371` AD Ports Group completes acquisition of Brazilian port operator CLI
  - vs `grp_01a124a2-1aca-7154-b88f-ee8d66b7c582` AD Ports closes acquisition of Brazilian agri-bulk terminal operator CLI
  - reason: Both groups report AD Ports Group’s completion/closing of its approximately $835 million acquisition of Brazilian terminal operator CLI. Noatum’s operational role in Group B is additional detail about the same transaction, not a separate event.
- COMPETITORS_INFRASTRUCTURE: `dfp_cab9324b6045a61c97efc3a48fc3f1cc` **SAME_DEVELOPMENT**
  - `grp_01a124a2-7cfd-72ac-ba9d-f5045bf3b8ab` Saudi Global Ports launches TOS at King Abdulaziz Port multipurpose terminals
  - vs `grp_01a124a2-a835-73f2-b387-a7269ca77a1f` Saudi Global Ports launches Terminal Operating System at King Abdulaziz Port
  - reason: Both groups describe Saudi Global Ports launching the same Terminal Operating System at the multipurpose terminals of King Abdulaziz Port in Dammam. The differing publication dates and wording are coverage differences, not separate events.
- COMPETITORS_INFRASTRUCTURE: `dfp_9e80fa10f7a190d0de3934e2abdbc8d0` **SAME_DEVELOPMENT**
  - `grp_01a124a2-7cfd-72ac-ba9d-f5045bf3b8ab` Saudi Global Ports launches TOS at King Abdulaziz Port multipurpose terminals
  - vs `grp_01a124a2-f173-7293-a383-6a126efd779a` Saudi Global Ports launches a dedicated terminal operating system at Dammam multipurpose terminals
  - reason: All reports describe Saudi Global Ports launching a dedicated terminal operating system for its multipurpose terminals in Dammam; the references to King Abdulaziz Port and the level of detail are consistent.
- COMPETITORS_INFRASTRUCTURE: `dfp_8457a7a47d7bb50e2bbe77f0ba259744` **SAME_DEVELOPMENT**
  - `grp_01a124a2-7cfd-72ac-ba9d-f5045bf3b8ab` Saudi Global Ports launches TOS at King Abdulaziz Port multipurpose terminals
  - vs `grp_01a124a9-6fd4-704a-95d8-1d4fcdd36111` Mawani, SGP Launch TOS at Saudi Multipurpose Terminals to Boost Cargo-Handling Efficiency
  - reason: All reports describe Saudi Global Ports and Mawani launching a terminal operating system at Saudi Multipurpose Terminals at King Abdulaziz Port in Dammam. The differences are wording and publication dates, with no indication of separate systems or events.
- COMPETITORS_INFRASTRUCTURE: `dfp_101f4ec02c2a00b6e5760fbb24c89766` **SAME_DEVELOPMENT**
  - `grp_01a124a2-a835-73f2-b387-a7269ca77a1f` Saudi Global Ports launches Terminal Operating System at King Abdulaziz Port
  - vs `grp_01a124a2-f173-7293-a383-6a126efd779a` Saudi Global Ports launches a dedicated terminal operating system at Dammam multipurpose terminals
  - reason: Both groups describe Saudi Global Ports launching a Terminal Operating System at its multipurpose terminals in Dammam, identified in Group A as King Abdulaziz Port. The later publication date and reduced detail in Group B do not indicate a different event.
- COMPETITORS_INFRASTRUCTURE: `dfp_f963d6fa69d60a3a1da437d2defeeeac` **SAME_DEVELOPMENT**
  - `grp_01a124a2-a835-73f2-b387-a7269ca77a1f` Saudi Global Ports launches Terminal Operating System at King Abdulaziz Port
  - vs `grp_01a124a9-6fd4-704a-95d8-1d4fcdd36111` Mawani, SGP Launch TOS at Saudi Multipurpose Terminals to Boost Cargo-Handling Efficiency
  - reason: Both groups report SGP and Mawani launching the same Terminal Operating System at Saudi Multipurpose Terminals at King Abdulaziz Port to improve cargo-handling efficiency. The differing outlet, wording, and level of location detail do not indicate a separate event.
- COMPETITORS_INFRASTRUCTURE: `dfp_57403d165788093ce7b2a4abcdb5f620` **SAME_DEVELOPMENT**
  - `grp_01a124a2-f173-7293-a383-6a126efd779a` Saudi Global Ports launches a dedicated terminal operating system at Dammam multipurpose terminals
  - vs `grp_01a124a9-6fd4-704a-95d8-1d4fcdd36111` Mawani, SGP Launch TOS at Saudi Multipurpose Terminals to Boost Cargo-Handling Efficiency
  - reason: Both reports describe SGP’s launch of a terminal operating system at Saudi multipurpose terminals in Dammam. Group B adds Mawani and the efficiency goal, while Group A names the Dammam terminals more specifically; these are consistent details of the same launch.
- COMPETITORS_INFRASTRUCTURE: `dfp_7477685d62c91915b92d45e4cd6aee15` **SAME_DEVELOPMENT**
  - `grp_01a124a3-11ae-7358-b693-c9b6c773c42d` Saudi RSGTI named for proposed CCT operator appointment
  - vs `grp_01a124a3-6ff4-7371-84e7-96bc3909048c` Saudi RSGT moves toward appointment as Chattogram Container Terminal operator
  - reason: All reports describe Bangladesh’s move to appoint Saudi RSGT/RSGTI as operator of the same Chattogram Container Terminal, with the appointment still proposed and its terms to be determined later. The differences are in wording and detail, not the development.
- COMPETITORS_INFRASTRUCTURE: `dfp_0130b299b78c91ffea20d71a69c85d18` **SAME_DEVELOPMENT**, cached
  - `grp_01a124a5-d504-7203-84dd-e4855196cddd` BlackRock reaches a 5% holding in Hutchison Port Holdings Trust
  - vs `grp_01a124a5-f813-7354-926d-d702bd8472c8` BlackRock reports a 5% stake in HPH Trust
  - reason: Both reports describe BlackRock reaching a 5% stake in Hutchison Port Holdings Trust (HPH Trust), the same entity. Group B adds the investment value, but no different transaction or period is indicated.
- COMPETITORS_INFRASTRUCTURE: `dfp_788b64ed72f3aab4887cdef8c3eca859` **SAME_DEVELOPMENT**
  - `grp_01a124a6-680f-72bc-936e-2e9896409947` Contecon Manzanillo takes delivery of two STS cranes for expansion
  - vs `grp_01a124a6-8220-726c-949f-ec9197433412` Contecon Manzanillo adds two STS cranes, taking its fleet to 14
  - reason: Both reports describe Contecon Manzanillo taking delivery of two STS cranes for its fourth expansion phase, bringing its quay-crane fleet to 14. The wording and event-type labels differ, but the action, equipment, project phase, and result match.
- COMPETITORS_INFRASTRUCTURE: `dfp_13e18475164dc2a6037e0e52784fa391` **DIFFERENT_DEVELOPMENT**
  - `grp_01a124a6-9225-7061-a415-b9ad97cbf0c9` APM Terminals Callao and Peru’s Ministry of Transport and Communications discuss a US$231 million expansion and modernization of Callao’s North Multipurpose Terminal.
  - vs `grp_01a124a6-ca4b-7083-830e-e0b32f0005b1` APM Terminals Callao commences phase 3B of North Terminal modernization
  - reason: Group A reports discussions about a US$231 million investment, while Group B reports the start of phase 3B of a US$570 million modernization project. The different amounts and distinct stages mean the reports do not establish the same specific development.
- COMPETITORS_INFRASTRUCTURE: `dfp_1467ced0af725bb3b68f236adb6ca13b` **SAME_DEVELOPMENT**, cached
  - `grp_01a124a7-2a29-722f-9013-782c5f896e87` Terminal Investment Limited’s planned Valencia North Terminal investment rises to €1.656 billion
  - vs `grp_01a124a7-4471-735e-8155-4ada8f0e6afd` MSC raises planned investment in Valencia’s new North Terminal to €1.656 billion
  - reason: Both reports describe the same updated planned private investment by Valencia North Terminal in the Port of Valencia’s North Terminal project: €1.656 billion. The parties, asset, amount, and publication date align; the wording and attribution to MSC/TiL differ only in detail.
- TRADE_CORRIDORS: `dfp_330f313d329d387f093458f98f4e470b` **SAME_DEVELOPMENT**
  - `grp_01a124b0-4172-7119-8a53-9a8f996163d3` Rhenus plans up to 14 terminals along the Middle Corridor
  - vs `grp_01a124b0-7079-7061-9f96-8913481fbfc3` Rhenus plans up to 14 terminals along the Middle Corridor
  - reason: Both reports describe Rhenus’s plan to develop up to 14 terminals along the Middle Corridor. Group B adds that the plan includes an Aktau Hub, while Group A provides less detail; neither indicates a different action or stage.
- TRADE_CORRIDORS: `dfp_b73ca9cb0e783012ecf50d8cada9788a` **DIFFERENT_DEVELOPMENT**
  - `grp_01a124b0-4172-7119-8a53-9a8f996163d3` Rhenus plans up to 14 terminals along the Middle Corridor
  - vs `grp_01a124b0-aa77-7073-b3e3-0e86a89e1a9d` Decision to redirect part of TITR traffic to Turkmenistan
  - reason: Group A reports Rhenus planning up to 14 terminals along the Middle Corridor; Group B reports redirecting part of TITR traffic to Turkmenistan. These are distinct infrastructure-planning and route-realignment actions.
- TRADE_CORRIDORS: `dfp_e3b5d15665f3b55eb16f8de4961fcb18` **SAME_DEVELOPMENT**
  - `grp_01a124b0-4172-7119-8a53-9a8f996163d3` Rhenus plans up to 14 terminals along the Middle Corridor
  - vs `grp_01a124b0-d2f1-738d-8c1b-24d6181a5cb6` Rhenus Group plans 14 terminals along the Middle Corridor, starting with Aktau
  - reason: Both reports describe Rhenus’s plan for a network of 14 terminals along the Middle Corridor. Group B adds that the plan starts with a trimodal terminal in Aktau, which is a detail of the same plan, not a separate event.
- TRADE_CORRIDORS: `dfp_791fad92f1394f6327f857a6cedb8fc9` **DIFFERENT_DEVELOPMENT**
  - `grp_01a124b0-7079-7061-9f96-8913481fbfc3` Rhenus plans up to 14 terminals along the Middle Corridor
  - vs `grp_01a124b0-aa77-7073-b3e3-0e86a89e1a9d` Decision to redirect part of TITR traffic to Turkmenistan
  - reason: Group A reports Rhenus’s plan to develop up to 14 terminals, including Aktau Hub. Group B reports redirecting some TITR traffic to Turkmenistan—a route-allocation decision, not the terminal-development plan.
- TRADE_CORRIDORS: `dfp_f96390ec228dbb08a63a242fcfa3743f` **SAME_DEVELOPMENT**
  - `grp_01a124b0-7079-7061-9f96-8913481fbfc3` Rhenus plans up to 14 terminals along the Middle Corridor
  - vs `grp_01a124b0-d2f1-738d-8c1b-24d6181a5cb6` Rhenus Group plans 14 terminals along the Middle Corridor, starting with Aktau
  - reason: Both reports describe Rhenus Group's plan to develop a network of up to 14 terminals along the Middle Corridor, with Aktau as the initial hub or terminal. The differing detail about Aktau and wording does not indicate a separate action or milestone.
- ECONOMIC_ZONES_INDUSTRIAL_CITIES: `dfp_81d8310efa19a4d4bd256b58326cc345` **SAME_DEVELOPMENT**
  - `grp_01a124b6-fc95-7110-b3ba-afeb844384b6` JINGDONG Property and KEZAD to develop 150,000 sqm smart logistics facility in Abu Dhabi
  - vs `grp_01a124b7-19ce-7038-ae97-03d605d8b9a1` KEZAD and JINGDONG Property to develop 150,000 sqm smart logistics facility in Abu Dhabi
  - reason: Both groups describe KEZAD and JINGDONG Property developing the same 150,000 sqm smart logistics facility in Abu Dhabi, dated 28 September 2026. The differing event-type labels and report contexts do not indicate different developments.
- ECONOMIC_ZONES_INDUSTRIAL_CITIES: `dfp_2af2b119528f00b76bf88c0fab208111` **UNCERTAIN** **(flag: kept separate)**
  - `grp_01a124b7-c262-71f8-b4a9-6afc99db0f09` Dubai CommerCity plans 91,000 sqm expansion for the digital economy
  - vs `grp_01a124b8-011a-7206-abbb-446ccd768832` Dubai CommerCity unveils Dh1.8 billion expansion adding more than 91,000 sqm
  - reason: A1/A2 and B1 describe the same 91,000-plus-sqm, AED/Dh 1.8 billion second-phase expansion. But B2 reports a Dh1 billion expansion plan without details, so the material does not establish whether it is the same plan with a conflicting figure or a separate development.
- ECONOMIC_ZONES_INDUSTRIAL_CITIES: `dfp_c8273e38e2004ec4b582da6c45260f7a` **SAME_DEVELOPMENT**
  - `grp_01a124b7-c262-71f8-b4a9-6afc99db0f09` Dubai CommerCity plans 91,000 sqm expansion for the digital economy
  - vs `grp_01a124b8-11e3-7218-b26f-344e0b5afa3f` Dubai CommerCity launches $490.1 million expansion adding 91,000 sqm
  - reason: Both groups describe Dubai CommerCity’s Phase Two expansion, adding over 91,000 sqm and involving an investment of about AED 1.8 billion ($490 million). Differences are in wording and detail, not the development.
- ECONOMIC_ZONES_INDUSTRIAL_CITIES: `dfp_56d5cb3f85ea7277931c7dc3fc9a88ae` **SAME_DEVELOPMENT**
  - `grp_01a124b7-c262-71f8-b4a9-6afc99db0f09` Dubai CommerCity plans 91,000 sqm expansion for the digital economy
  - vs `grp_01a124bb-105e-71f5-b715-059268ac8b17` Dubai CommerCity launches Dhs 1.8 billion expansion for digital commerce
  - reason: Both groups report Dubai CommerCity’s AED/Dhs 1.8 billion expansion for digital commerce and the digital economy. Group A adds that it is the second phase and will provide over 91,000 sqm, consistent with Group B’s less detailed account.
- ECONOMIC_ZONES_INDUSTRIAL_CITIES: `dfp_0fc84e1a842be93872c5363d304b930a` **UNCERTAIN** **(flag: kept separate)**
  - `grp_01a124b8-011a-7206-abbb-446ccd768832` Dubai CommerCity unveils Dh1.8 billion expansion adding more than 91,000 sqm
  - vs `grp_01a124b8-11e3-7218-b26f-344e0b5afa3f` Dubai CommerCity launches $490.1 million expansion adding 91,000 sqm
  - reason: A1 matches B’s Phase Two expansion closely: both describe about 91,000 sqm and an investment of roughly Dh1.8 billion/$490 million. But A2 reports a Dh1 billion expansion, and the reports do not establish whether that is the same project with a conflicting figure or a separate plan.
- ECONOMIC_ZONES_INDUSTRIAL_CITIES: `dfp_063eda6c90b15644cc031eb228483fbd` **UNCERTAIN** **(flag: kept separate)**
  - `grp_01a124b8-011a-7206-abbb-446ccd768832` Dubai CommerCity unveils Dh1.8 billion expansion adding more than 91,000 sqm
  - vs `grp_01a124bb-105e-71f5-b715-059268ac8b17` Dubai CommerCity launches Dhs 1.8 billion expansion for digital commerce
  - reason: A1 and B both describe Dubai CommerCity’s Dh1.8 billion expansion, but A2 reports a Dh1 billion expansion plan and provides no details to establish whether it is the same project or a separate one.
- ECONOMIC_ZONES_INDUSTRIAL_CITIES: `dfp_766869802f036a48b1175fd1b09ef12d` **SAME_DEVELOPMENT**
  - `grp_01a124b8-11e3-7218-b26f-344e0b5afa3f` Dubai CommerCity launches $490.1 million expansion adding 91,000 sqm
  - vs `grp_01a124bb-105e-71f5-b715-059268ac8b17` Dubai CommerCity launches Dhs 1.8 billion expansion for digital commerce
  - reason: All reports describe Dubai CommerCity launching an expansion on October 4–5, 2026; the $490 million figure in A is consistent with B’s Dhs 1.8 billion figure, and A adds details about Phase Two and the 91,000 sqm of space.
- LOGISTICS: `dfp_4de45952c7cab99664ff83063b7b88e9` **SAME_DEVELOPMENT**
  - `grp_01a124bf-2334-7189-bdaa-8214628b77b7` FedEx earns pharma logistics certification for its Dubai World Central hub
  - vs `grp_01a124bf-45e0-71e0-9993-ab2c34c7f532` FedEx enhances pharmaceutical logistics capability at its Dubai World Central hub with IATA CEIV Pharma certification
  - reason: Both groups report FedEx’s Dubai World Central (DWC) hub receiving IATA CEIV Pharma certification. The reports differ only in wording, publication date, and added facility details.
- LOGISTICS: `dfp_b5d2d0d6c519243505d8fb2a7af3a2d1` **SAME_DEVELOPMENT**
  - `grp_01a124bf-2334-7189-bdaa-8214628b77b7` FedEx earns pharma logistics certification for its Dubai World Central hub
  - vs `grp_01a124bf-a693-735d-9748-fbad01a44238` FedEx’s DWC hub serving Africa gains pharma logistics certification
  - reason: All reports describe FedEx’s Dubai World Central (DWC) hub receiving IATA CEIV Pharma certification on the same date. The references to serving Africa and the UAE’s regional role are differences in detail, not separate actions.
- COMPETITORS_INFRASTRUCTURE: grp_01a124a1-ebbf-7364-9d1e-9c534a45d371 and grp_01a124a2-1aca-7154-b88f-ee8d66b7c582 judged SAME_DEVELOPMENT but kept apart: grp_01a124a1-4cf6-72b1-b15e-0e4c176a8483 vs grp_01a124a2-1aca-7154-b88f-ee8d66b7c582 is not a possible duplicate
- LOGISTICS: grp_01a124bf-2334-7189-bdaa-8214628b77b7 and grp_01a124bf-a693-735d-9748-fbad01a44238 judged SAME_DEVELOPMENT but kept apart: grp_01a124bf-45e0-71e0-9993-ab2c34c7f532 vs grp_01a124bf-a693-735d-9748-fbad01a44238 is not a possible duplicate

## Metrics

| | |
|---|---|
| searches | 178 |
| raw_results | 1002 |
| unique_pages | 798 |
| luna_candidates | 146 |
| developments_verified | 87 |
| verdicts | {'DUPLICATE': 51, 'MONITOR': 1, 'NEW': 7, 'REJECT': 4, 'STALE': 23, 'UPDATE': 1} |
| plans | {'CREATE': 4, 'NONE': 82, 'UPDATE': 1} |
| ledger_created | 2 |
| ledger_updated | 1 |
| reportable | 8 |
| errors | {'collection': 0, 'extraction': 0, 'verification': 0} |
| collision | {'status': 'blocked', 'domain': 'MACROECONOMICS_TRADE', 'pairs': [{'fingerprint': 'cfp_72b655ca7288f8054d9b0315d52d102e', 'headlines': ['FCSC UAE GDP: real GDP reached AED 961.9bn in H1 2026, up 0.4% year on year', 'FCSC preliminary estimate: UAE real GDP grew 0.4% year on year in H1 2026'], 'reasons': ['same intelligence domain: MACROECONOMICS_TRADE', 'same release: uae-gdp|2026-H1'], 'sources': [['https://gulfnews.com/business/economy/uae-economy-reaches-dh9619-billion-in-first-half-of-2026-growing-04-1.500704442', 'https://www.emirates247.com/business/uae-gdp-hits-aed9619bn-in-h1-2026-as-non-oil-economy-grows-18-fcsc-says/6543'], ['http://thepeninsulaqatar.com/article/09/10/2026/uae-economy-grows-04-pct-in-h1-2026-contracts-21-pct-in-q2']]}], 'waived': []} |
| duplicate_adjudication | {'ambiguous_pairs': 35, 'adjudicator_calls': 33, 'cache_hits': 2, 'same': 23, 'different': 9, 'uncertain': 3, 'errors': 0, 'merged_clusters': 12, 'input_tokens': 47388, 'output_tokens': 4642} |
| retries | 0 |
| runtime_seconds | 3419.1 |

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
