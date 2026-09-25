"""The reporting layer: verified developments in, an executive report out.

Milestone 6 adds the Daily Executive Digest (ADR-0025). The intelligence
pipeline decides what is true, new and worth tracking; this layer only
selects among and presents what it verified:

    assembler  - the deterministic input packet: eligibility, routing,
                 grouping, bounded ledger context, release views
    context    - what the writer sees, and each entry's grounding support
    schema     - what the writer may decide (``DailyDigestDraft``)
    validation - publication rules: fail, never coerce
    writer     - one model call, one bounded repair
    compose    - the validated ``DailyDigest``, with provenance
    render     - deterministic Markdown

It never searches, never verifies and never writes the Story Ledger.
"""
