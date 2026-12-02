# ADR-0020: Target-bound ARCA instance observation

## Status

proposed

## Date

2026-12-02

## Applies to

all

## Context

A caller observing runtime readiness may need to check the lifecycle of a
specific ARCA instance. Device info first opens an SDK connection, which can
obscure whether the provider instance query returned an HTTP response.

## Decision

Offer a read-only observation of the provider response for an exact device
route. Accept a short-lived signed token whose target names the observation
operation and includes the complete device route, including its template suffix.
Use the existing sandbox-proxy signing trust. The operation-specific target
prevents ordinary sandbox proxy tokens from authorizing observation.

Return the upstream status separately from the BaaS HTTP status. Include a
lifecycle value only when the response identifies the exact instance. Providers
without direct observation return unknown. Recovery policy belongs to callers.

## Consequences

- **Positive:** Provider and BaaS failures remain distinguishable.
- **Negative:** Callers must mint an operation-specific token.
- **Risks:** All trusted signers can mint observation tokens. Tokens carry an
  expiry and authorize only the named route.

## Evidence

- community: `src/secbaas/community/adapters/web/routers/paas_service/paas_facade_router.py`
- community: `src/secbaas/community/spi/sandbox/arca/_protocols.py`
