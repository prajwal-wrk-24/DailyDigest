# ADR-0003: Configuration and secrets split

- **Status:** Accepted
- **Date:** 2026-09-21
- **Milestone:** 0

## Context

The brief requires that changing intelligence requirements live in configuration files
rather than Python code (section 9), and that credentials exist only in environment
variables or GitHub Secrets, with `.env.example` containing names only (section 16).

That gives two configuration sources. The usual approach is to layer them - environment
variables override file values - but layering requires a documented precedence chain,
and every key that exists in both places becomes a question of "which one won?" at
debugging time. The brief's audit requirements (section 4.5, section 8) make silent,
hard-to-trace configuration behaviour especially costly.

## Decision

We will keep the two sources **disjoint**. No key appears in both.

- **`config/*.yaml`** owns application behaviour: environment, logging, paths, and
  per-stage model assignment. Version-controlled, never secret. Typed by
  `daily_digest.config.schema`, loaded by `daily_digest.config.loader`.
- **Environment and `.env`** own credentials and deployment context: `APP_ENV`,
  `CONFIG_DIR`, and the three provider API keys. Typed by
  `daily_digest.config.Settings`.

Because the sets do not intersect, there is no precedence rule to define.

Supporting choices:

- Config models are `extra="forbid"` and `frozen=True`.
- The loader raises a single `ConfigError` for missing files, malformed YAML,
  non-mapping roots and schema violations, naming the offending field path.
- Credentials are `SecretStr | None` and all optional.
- `Settings` uses no `env_prefix`, so variable names match brief section 16 exactly.

## Consequences

Answering "where does this value come from" requires no precedence reasoning - the key's
location determines it.

`extra="forbid"` means a misspelled YAML key raises instead of silently falling back to
a default. This is the main practical benefit: a silently ignored `loging:` block would
otherwise mean the system runs with unintended behaviour and no signal, which is exactly
the failure mode section 8 forbids for source coverage.

Frozen models mean configuration cannot be mutated after load, so a value read at
startup is the value in force later in the run.

The cost is a lost convenience: `LOG_LEVEL=DEBUG` cannot override `app.yaml` from the
shell, because `log level` lives only in YAML. If that proves annoying in practice,
Milestone 1 can add a narrow, documented set of overrides - but adding them later is
easy, whereas removing a precedence chain people already rely on is not.

Optional credentials mean an unset key fails at the point of use in a later milestone
rather than blocking unrelated commands at startup. The milestone introducing a provider
is responsible for requiring its key there.

## Alternatives considered

**Full layering (env > .env > YAML > defaults).** Flexible and conventional, and the
right answer for a mature deployment. Rejected for now as machinery without a current
requirement - see brief section 13 on not building for hypothetical needs.

**Everything in environment variables.** Avoids the split entirely, but section 9
explicitly requires intelligence configuration in files, and YAML is far better suited
to the nested competitor, carrier and corridor lists arriving in Milestones 2-5.

**Everything in YAML, including secrets.** Rejected outright by section 16.
