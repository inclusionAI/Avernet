# Edge log context boundary

## Purpose

A small, log-only async scope for friendship and directed-edge diagnostics. It is
not a business Service API, an authentication source, or a general tracing SDK.

## Provides and consumes

- `EdgeLogContext`, `EdgeLogSubject`, `with_edge_log_context` and
  `current_edge_log_context`; only Tokio is a runtime dependency.
- HTTP adapters snapshot the existing request/trace identity. Verified friendship
  callers are set at ingress; the directed application supplies the Provider
  subject only after authenticating the Provider-admin credential.
- Relationship stores and the directed application read the scope for log fields
  only. Core/repo commands retain explicit authorization operands and never read
  the scope to authorize, choose an environment, build SQL or decide a result.
- No token, network carrier, span/provider implementation, database connection,
  ID generation, identity lookup, or business crate dependency belongs here.

## Lifetime and impact

The scope is attached to future polling, not a thread. Concurrent requests are
isolated; nested/error/cancelled futures restore the enclosing scope. Spawned
background tasks do not implicitly inherit attribution. Missing values remain
explicit. Tests in `tests/context.rs` pin these semantics.

Only adapters/application/stores emitting relationship logs depend on this crate
in production. Integration tests opt in separately. `bcs-service-api` neither
imports nor re-exports it. The dependency gate rejects boundary regressions.
