# bcs-config-api Context

## Provides

- `UplinkConfig` defines the default-empty deployment allowlist of fixed
  `native_mcp`/`mcporter_mcp` profiles. Only explicit V3 negotiation may select
  them; it contains no per-Bot persistence or runtime tool mappings.

- `FixedLoopLimits` defines positive compiler limits for nesting depth, iterations,
  body nodes, expanded nodes and plan bytes. Bootstrap validates and injects the limits;
  configuring them does not enable v2 Run execution.

`queued_provider_headers` defines the explicit non-sensitive routing allowlist,
credential-name restrictions and bounded canonical snapshots shared by bootstrap
validation and queued application preparation. It does not acquire credentials.

DeliveryPolicy's environment-level max_context_messages/max_context_bytes use
24/131072 defaults for legacy JSON; validated positive bounded values constrain
only each Send's appended Inject history, not ingress backlog or model tokens.

DeliveryPolicy defines persisted business values, including default policy, partial
Bot overrides and Group/System readiness validation. Management updates must set
`flow_enabled.group` and `flow_enabled.system` to the same boolean; mismatched
values fail with `queue_group_system_switch_mismatch`. Both disabled retains the
legacy transport behavior for new work; already admitted deliveries still drain.
Task is ready under its independent `flow_enabled.task` switch and the same
per-Bot mode/limits. Task-only enforce also requires healthy scheduler supervision.
Direct A2A and State-machine remain unready. These business values are configured
through the durable policy API, not the deprecated TOML policy fields.

The application loader upgrades older durable policies by assigning System the
Group value, committing a version-incrementing CAS with the migration actor
`system:group-system-policy-migration` before publishing it. Startup, master
takeover and periodic reconciliation share this loader. A concurrent edit causes
a reload, never an unconditional overwrite. Migration does not normalize new
management requests, silently ignore database failures, or change other fields.
The removed lock_path field is rejected as unknown; deployment owns scheduler
instance exclusivity.

- Typed configuration contract objects for BCS runtime assembly.
- LogOutputFormat::Raw is a message-only output format; the default
  message-delivery and a2a-http-client-digest logging outputs use it for
  fixed-column monitoring and digest records.
  Existing Text/Json formats and the default Text deserialization remain unchanged.
- Config-facing value objects and secrets wrappers shared across bootstrap and services.
- A stable schema boundary for configuration-related evolution.
- Fail-fast validation and host-pattern matching semantics for Eventing private
  endpoint allowlist entries.
- Default-off managed-delivery flow switches, Bot limits and code-owned
  readiness validation. This is new-admission policy, not recovery filtering.

## Consumes

- Serialization, secrets, and CIDR parsing primitives only.

## Allowed dependencies

- Value-object, serialization, and secrets crates
- No other workspace role beyond contract-only helpers

## Forbidden dependencies

- `bootstrap/bcs`
- `adapters/*`
- `services/*`
- `plugin-api/*` and `plugins/*`
- `external-clients/*`

## Configuration

- This crate defines config schema only.
- It must not load files, inspect env, or choose implementations.

## Runtime ownership

The crate owns configuration contract types and their semantics. It does not own runtime wiring or config source discovery.

## Tests

- `cargo test --package bcs-config-api --manifest-path apps/bcs/Cargo.toml`
- `cargo check --package bcs-config-api --all-targets --manifest-path apps/bcs/Cargo.toml`

## Eventing polling configuration

Optional `fanout_idle_poll_max_interval_ms` and
`delivery_idle_poll_max_interval_ms` ceilings default to their respective base
intervals when absent. Explicit values must be at least the base and at most
60,000 ms. Equal ceilings disable backoff; larger values trade cold-event latency
for fewer idle database calls. Eventing and logging definitions have private
modules with existing root type re-exports preserved.

## V1 API authentication configuration (`[api.auth]`)

`api_auth.rs` declares the INDEPENDENT V1 API auth chain schema — kept
deliberately separate from `auth.rs` (the frozen legacy `[auth]`
contract). `ApiConfig` carries only `auth` today; an ABSENT `[api.auth]`
subsection is a raw-input/offline representation only (a DB-only config
can still be parsed and read by `bcs-admin`), NOT a startable V1
deployment: bootstrap requires it and rejects an absent section before
secret/database/port side effects. A PRESENT section must be
complete: `chain` is required, ordered, unique, non-empty, and every
name must pass `is_valid_api_source_name` (lowercase-start, then
lowercase letters/digits/underscores). Reserved public fields
(`RESERVED_API_AUTH_FIELD_NAMES`) are typed struct fields; every other
key under `[api.auth]` is a plugin parameter table retained verbatim in
`ApiAuthConfig::plugins` for the bootstrap registry phase — unknown
tables and unknown fields are rejected THERE (registry `validate`),
because serde `deny_unknown_fields` cannot be combined with `flatten`.
`validate_idle_timeout_minutes` converts the positive
`session_idle_timeout_minutes` to seconds ONCE with checked
multiplication (default 30 → 1800s); downstream consumers receive the
normalized result and never re-convert. Value-domain enforcement
(no floats/datetimes/nulls in the `api.auth` subtree) lives in the shared
bootstrap config-parse entry, not here. The wire-level deployment
contract, the three configuration shapes (gateway-only, OAuth-only,
mixed), and the "a present provider table is not enablement" rule are
pinned in `apps/bcs/api-contracts/v1/authentication/contract.md`.
