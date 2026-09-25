# Milestone 5.6.1: Known Name (Alias) normalization

Cross-domain identity correctness. Not a monitoring domain. Decision: ADR-0022.

## What changed

`config/schema.py` has one resolver, `_resolve`. Every identity registry's `find()` now
uses it: sources, carriers, competitors, economic zones, entity aliases and corridors.
The corridor-specific "Name (ACRONYM)" split was removed.

"A (B)" resolves only when:
- the whole text matches no configured name;
- the text is exactly one name followed by one terminal parenthetical;
- A and B each match exactly;
- both match the same entry.

No other module changed. The shortlist, consolidation, the CREATE preflight,
`canonical_key` and the evidence query all reach the rule through `find()`.

## Deterministic results

No model or network call is involved, so there is no live evaluation. All results come
from `pytest` (1577 passed, 100% coverage), with `ruff`, `ruff format` and `mypy --strict`
clean.

`tests/test_display_form_identity.py` pins the rule.

These forms resolve:

| Form | Registry |
|---|---|
| "Gulf Warehousing Company (GWC Group)" | competitors |
| "SABIC Agri-Nutrients Company (SABIC AN)" | entity aliases |
| "Khalifa Economic Zones Abu Dhabi (KEZAD)" | zones |
| "Trans-Caspian International Transport Route (TITR)" | corridors |
| "A.P. Moller-Maersk (Maersk)" | carriers |
| "Emirates News Agency (WAM)" | sources |

These stay unresolved, and are compared by their own spelling:
- an inferred acronym: "International Logistics Company (ILC)";
- one known part beside an unknown one: "… (NewCo)", "NewCo (GWC)";
- two different entries: "AD Ports Group (DP World)", "Middle Corridor (IMEC)";
- a competitor beside a zone: "AD Ports Group (KEZAD)";
- descriptive text: "formerly", "subsidiary of", a country, "operator", "50% owned";
- an ambiguous or reserved name: "(SABIC)", "(Jebel Ali)";
- a malformed shape: nested, repeated, leading or empty parentheses, or trailing text.

The same file drives the rule through real code:
- the shortlist gives `SHARED_ENTITY` against a GWC story opened under "GWC";
- consolidation groups the two M5.6 smoke copies into one;
- the preflight refuses two CREATEs that differ only by the form, and nothing is written;
- the combined form gets `site:gwclogistics.com`, the query the smoke copy missed;
- a SABIC AN lifecycle (CREATE, then a stage reported as the combined form) UPDATEs one
  story, and its stored entity strings are unchanged.

Two existing pins were updated because they encoded the old behaviour:
- `test_logistics_pipeline.py`: the combined GWC form now resolves.
- `test_corridors_config.py`: "Unconfigured wording (TITR)" no longer resolves. It
  relied on the old one-sided corridor match.

## No frozen input moved

A scratch snapshot was taken before and after the change, over every `evals/cases/*.jsonl`
fixture. It covered:
- every entity, corridor and geography string, under the shortlist key, the corridor key
  and the consolidation key;
- every verification case's shortlist, with ids and reasons;
- every verification case's verification queries.

It held 543 items and was **identical** before and after. No fixture contains a
parenthesised entity or corridor string. `within_run_consolidation_v1` still scores 100%
with zero false merges. The Shipping golden inputs are untouched, and so is the canonical
ledger.

No prompt, materiality, verifier, consolidation or preflight rule changed, so no domain
was re-run. Every domain's accepted baseline stands. Trade Corridors stays **implemented,
closure deferred**.

## Known limitations

- Only a known pair resolves. "Gulf Warehousing Company (GWC Qatar)" stays a separate
  name until someone adds "GWC Qatar" with evidence.
- A combined form whose parts sit in two registries never resolves. Registries are
  disjoint, so such a pair is never one identity.
- Trade Corridors narrowed slightly: an unconfigured corridor name with a known alias in
  parentheses no longer resolves. No fixture or observed run used that shape.
