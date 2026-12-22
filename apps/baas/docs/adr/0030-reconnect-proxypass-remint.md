# ADR-0030: Reconnect re-mints the proxypass credential snapshot

## Status

accepted

## Date

2026-12-22

## Applies to

community (apps/baas chat transports)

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

The stale-credential mechanism was previously diagnosed under Dima
bug 2026110600120398622; the full fix (PR #3758, 19 files) was closed after
a reviewer asked for a minimal change that only fetches the latest token on
reconnect, and that minimal change never landed. Request legs already keep
their own isolation contract: `send`/`inject`/`abort`/`interaction dispatch`
never mint, and the pool refreshes outbound auth per request.

## Decision

The credential snapshot is owned by `ChatTransportBase`. A main reconnect
re-mints that snapshot through the same token minter the pool already
injects into the transport factory before rebuilding the wire client
(`_refresh_minted_auth`, one mint per reconnect attempt, bounded by
`asyncio.wait_for(…, 10.0)`). Mint failure, timeout or an empty result
(direct/no-proxy deployments) logs a warning and keeps the last-known
token so the attempt proceeds and consumes the existing retry budget
explicitly. The off-mode bootstrap selection no longer drops the injected
minter, and the A2A transport forwards it to the base class.

Request legs keep the never-mint invariant unchanged; the WS fallback leg
still never mints and inherits the refreshed snapshot; WS still receives
no per-request HTTP auth refresh and no A2A resolve arguments.

## Consequences

- A reconnect that is rejected because of an expired token now presents a
  freshly minted token instead of a guaranteed-stale one.
- Reconnect latency gains at most one bounded mint call per attempt; the
  retry count, backoff and exhaustion error surfaces are unchanged.
- `docs/async-chat-transports.md` is amended where it asserted that WS
  connections never mint: request legs still never mint, only the main
  reconnection re-mints the credential snapshot.
