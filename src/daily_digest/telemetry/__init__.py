"""Provider-call telemetry (ADR-0032).

One non-authoritative row per actual external provider request: what was asked, how it
went, what usage the provider reported and an estimated list-price cost. Observational
only. Nothing here decides a run's status, a Story, a digest, the version check or
``ledger_version``, and nothing here may ever fail a run.

* :mod:`~daily_digest.telemetry.context` - who is asking: the command, domain and
  logical call, as scoped context.
* :mod:`~daily_digest.telemetry.client` - observes every request at the injected
  ``httpx`` client boundary, so the providers' own retry loops are untouched.
* :mod:`~daily_digest.telemetry.observe` - reads one request/response pair per provider.
* :mod:`~daily_digest.telemetry.pricing` - the estimated cost, as a ``Decimal`` snapshot.
* :mod:`~daily_digest.telemetry.sink` - where finished records go.
"""
