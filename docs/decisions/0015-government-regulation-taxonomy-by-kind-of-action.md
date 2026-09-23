# ADR-0015: Government & Regulation events are typed by the kind of government action

- **Status:** Accepted
- **Date:** 2026-09-23
- **Milestone:** 5 (Government & Regulation)

## Context

The milestone instructions suggested an initial Government & Regulation taxonomy of about
eighteen types, and asked for each to be reviewed rather than adopted blindly. Two things
about the suggestion needed deciding.

**It mixes two axes.** Some types name a *stage*: `REGULATION_ANNOUNCEMENT`, `_ENACTED`,
`_AMENDMENT`, `_EFFECTIVE`, `IMPLEMENTATION_DEADLINE_CHANGE`. Others name a *subject*:
`CUSTOMS_RULE_CHANGE`, `TARIFF_CHANGE`, `FOREIGN_OWNERSHIP_CHANGE`,
`INVESTMENT_POLICY_CHANGE`, `FREE_ZONE_POLICY_CHANGE`, `ECONOMIC_ZONE_POLICY_CHANGE`,
`INDUSTRIAL_POLICY_CHANGE`. One article then fits two types. "Dubai Customs enacts new
re-export rules effective 1 July" is `CUSTOMS_RULE_CHANGE`, `REGULATION_ENACTED` and
arguably `REGULATION_EFFECTIVE`. The subjects also overlap each other: a free-zone
ownership rule is both a free-zone change and an ownership change. The extraction gate
requires 85% event-type accuracy, and the Milestone 3.1 lesson was that adjacent types
need definitions a model can separate.

**Regulatory developments have several dates.** Announced, approved, published, effective
and deadline dates are all common. `CandidateEvent.possible_event_date` and
`StoryEvent.event_date` must hold the date of the development actually being reported,
and the instructions ask not to add a regulatory date model unless evaluation proves one
is needed.

## Decision

**Types name the kind of government action that happened, not the policy subject.** There
are eight:

| Type | The development, and its event date |
|---|---|
| `REGULATION_PROPOSED` | A draft, a consultation, or an announced intention to adopt a *specific* rule. Dated when issued or announced. |
| `REGULATION_ADOPTED` | A binding rule approved, issued or enacted, including amendments, repeals, tariffs, customs procedures, and ownership and zone rules. Dated when approved or issued, **never its future effective date**. |
| `REGULATION_EFFECTIVE` | An already adopted rule entering into force. A new rule that merely states a future start date is `REGULATION_ADOPTED`. Dated when it takes effect. |
| `IMPLEMENTATION_TIMELINE_CHANGE` | An adopted rule's deadline postponed, extended, accelerated or re-phased. Dated when the change was decided, **not the new deadline**. |
| `SANCTIONS_CHANGE` | Security or foreign-policy sanctions and export controls on specific parties. Ordinary tariffs and trade rules are `REGULATION_ADOPTED`. |
| `TRADE_AGREEMENT` | Any milestone of an intergovernmental trade agreement. Takes precedence over the stage types. |
| `INCENTIVE_PROGRAMME` | An incentive, subsidy or support programme with specific terms, as distinct from a change to binding obligations. |
| `OTHER_REGULATORY_DEVELOPMENT` | The domain's controlled fallback. |

"Regulation" covers any binding government rule or measure. The subject (customs,
tariffs, ownership, zones, logistics) stays in the headline and summary. The materiality
guidance, which is written by subject, weighs it.

**The type fixes the date.** The event date is the date of the development the type
names. A rule announced on 5 May and in force on 1 July is `REGULATION_ADOPTED` dated 5
May, and its entry into force is a later `REGULATION_EFFECTIVE` development dated 1 July.
That later development becomes an UPDATE milestone on the tracked story. No new date
fields are added. The rule lives in the type descriptions, which both extraction and the
verifier see, and in the extraction prompt. It agrees with the existing Shipping labels:
`SERVICE_LAUNCH` is dated by the launch. A copy in the shared verifier prompt was tried and
removed because it shifted a Shipping decision without improving this domain (ADR-0014).

**Kept from the suggestion:** proposal, enactment (renamed adopted), effective, the
deadline change (widened to any timeline change), sanctions, trade agreement, and the
fallback.

**Dropped or merged, with reasons:**

- `REGULATION_ANNOUNCEMENT` is ambiguous between a proposal and an adoption.
- `REGULATION_AMENDMENT` is the same underlying event as an adoption: a binding rule
  change decided.
- The seven subject types are subjects, not events.
- `GOVERNMENT_PROGRAM` and `BUSINESS_INCENTIVE` merge into `INCENTIVE_PROGRAMME`.
- `GOVERNMENT_NEWS` was never added.

## Consequences

Each article has one natural type, and choosing it identifies which date to extract. The
stage is visible, which is what the MONITOR decision for drafts and the UPDATE decision
for adoption → effective progressions depend on.

The costs:

- **A story's type is the type it was created with.** A story opened by a
  `REGULATION_PROPOSED` candidate keeps that type after later milestones adopt and bring
  the rule into force. The history lives in its milestones, as it does for Shipping,
  where a suspension story records its resumption as an UPDATE. The shortlist's
  same-type signal is therefore absent across stages. Entity, country, title and date
  signals still apply.
- **The event type cannot answer subject queries.** "All customs changes" cannot be
  answered from `event_type`. If a digest needs subject grouping, that is a separate,
  evidence-driven addition.
- **Two precedence rules must hold.** Trade agreements take precedence over stages, and
  sanctions are separated from ordinary trade rules. They are stated in the descriptions
  and tested.

## Alternatives considered

**The suggested mixed list.** Rejected because of the double-fit ambiguity above.

**Subject types only**, with the stage expressed through the verification decision and
milestones. This is better for grouping by subject. It was rejected because the date
problem, which the instructions called out, would then rest on prose, and the stage
distinctions the instructions emphasise would be measured by no gate.

**A regulatory date model** with separate announced, effective and deadline fields.
Rejected for now, as instructed. The existing event and milestone model represents the
cases in the evaluation fixtures, and nothing yet shows that it cannot.
