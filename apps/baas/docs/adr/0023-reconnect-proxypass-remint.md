# ADR-0023: Reconnect re-mints the proxypass credential snapshot

## Status

accepted

## Date

2026-12-22

## Applies to

community

## Context

Pooled chat clients authenticate the WebSocket upgrade to the sandbox proxy
with an `x-proxypass-token` JWT minted when the connection is created. The
token has a short TTL (300 s for the env secret plugin). After the sandbox
proxy began rejecting WebSocket handshakes with missing, mis-signed or
expired tokens, any disconnect more than one TTL after mint made
`ChatTransportBase.reconnect()` replay the expired construction-time
snapshot: the proxy answered HTTP 403, the single retry reused the same
stale token, and the client logged
`[AsyncChatClient] All 1 reconnect attempts exhausted, giving up`.

The stale-credential mechanism had been diagnosed internally before
(an intake defect from Nov 2026); a full, broader fix (PR #3758, 19 files)
was closed after a reviewer asked for a minimal change that only fetches
the latest token on reconnect, and that minimal change never landed. Request
legs already keep their own isolation contract: `send`/`inject`/`abort`/
`interaction dispatch` never mint, and the pool refreshes outbound auth
per request.

## Decision

The credential snapshot is owned by `ChatTransportBase`. A main reconnect
re-mints that snapshot through the same token minter the pool already
injects into the transport factory before rebuilding the wire client
(`_refresh_minted_auth`, one mint per reconnect attempt, bounded by
`asyncio.wait_for(…, 10.0)`). Mint failure or timeout logs a warning and
raises `ChatCredentialRefreshError` so the attempt fails on the refresh
itself instead of replaying a snapshot that is known to be rejected; an
empty result (direct/no-proxy deployments) keeps the last-known token and
never raises. The reconnect loop classifies a terminus that never reached
the wire handshake (`Reconnect abandoned: no fresh proxypass credential
available`, WARNING) apart from real handshake budget exhaustion
(`All N reconnect attempts exhausted, giving up`, ERROR). The off-mode
bootstrap selection no longer drops the injected minter, and the A2A
transport forwards it to the base class.

Request legs keep the never-mint invariant unchanged; the WS fallback leg
still never mints and inherits the refreshed snapshot; WS still receives
no per-request HTTP auth refresh and no A2A resolve arguments.

## Consequences

**Positive:**

- A reconnect that was previously rejected because of an expired token
  now presents a freshly minted token; pooled connections survive
  drop-and-reconnect cycles instead of dying permanently.

**Negative:**

- Reconnect latency gains at most one bounded mint call per attempt; the
  mint is a resolve/signature pipeline with real I/O on the BaaS
  binding path.

**Risks:**

- A minter outage now fails the reconnect on the mint itself. If the
  failure is brief and the last-known token would still have been valid
  (dropped far inside the token TTL), the old replay once reconnected
  where the refresh error now terminates the connection; the pool rebuilds
  on demand instead. Post-fix production sampling of every refresh
  failure observed idle connections past the TTL failing 403 on replay,
  so the fallback was never load-bearing in the fleet wave samples.

**Evidence (refresh-failure replay, Dec 2026 reopen rounds):**

- Production chain (Beijing 2026-12-28 10:15:59, multiple hosts in the
  same second): `Reconnect attempt 1/1` → `proxypass re-mint on reconnect
  failed; using last-known token` (resolve answered `No active devices`,
  `device_statuses=['UPDATING']` during a sandbox maintenance wave) →
  connect replayed the 44-minute-old snapshot → HTTP 403 → exhaustion
  ERROR at fleet scale (≥11 hosts per second).

## Evidence

- Root-cause reproduction: production link traces captured for the Dec
  2026 intake defect show connect at T+0, a drop after more than one
  token TTL, then "Reconnect attempt 1 failed: server rejected WebSocket
  connection: HTTP 403" and "All 1 reconnect attempts exhausted". In an
  independent second sample, 20+ pooled connections to one sandbox
  dropped in the same second and every single reconnect was rejected
  with the same HTTP 403 (2/2 sample windows, 100% of reconnect
  attempts).
- Enforcement side: sandbox-proxy WS-handshake JWT verification (PR
  #4152); token TTL: `plugins/secret/env/_env_secret.py`
  (`generate_proxy_token`, default 300 s).
- Implementation: `_async_chat_transport_base.py`
  (`_refresh_minted_auth` in `reconnect`), `_async_chat_client_a2a.py`
  (`__init__` forwards the minter), `bootstrap/_chat_transport.py`
  (off-mode selection passes `proxypass_token_minter`).
- Counterexample tests: `tests/unit/core/service/bot_run/
  test_async_chat_transport_contract.py` (fresh-token reconnect, mint
  exception/timeout/empty fallbacks, minter-less reconnect, A2A grey/on
  legs); old-red re-run against the pre-fix base shows those 8 cases
  failing while the pre-existing 14 stay green.
