# Bot WS streaming slot: stale-slot recovery and cleanup ownership

Date: 2026-12-17

## Failure shape (preprod)

Two WS lifecycle defects were reproduced against the preprod Bot WebSocket
V3 endpoint with production `handle_connection`, a real axum WS server and
the real `BotConnectionRegistry`:

1. **Stale-slot wedge.** A Bot whose token was revoked/recycled (or whose
   transport half-opened) keeps its `connection_registry` streaming slot
   until its own dead socket runs the disconnect handler. Nothing in
   production forces that to happen: the new same-token `bot.connect` is
   answered with `already_connected` and the Bot stays offline indefinitely.
2. **Late-cleanup eviction.** After the slot is released out-of-band (token
   expiry scanner order: registry entry, then runtime slot) a newer socket
   re-registers and works. When the OLD socket finally closes, its cleanup
   deleted the NEWER connection's registry entry and released the newer
   runtime slot — the newer connection's deliveries then fail.

Both arms were reproduced locally with real sockets against production
`handle_connection` and confirmed by preprod probe logs.

## Fix

### 1. Stale-slot recovery (`bcs-bot-store`)

`reconnect_streaming` distinguishes liveness instead of refusing every
occupied slot:

- LIVE occupant (heartbeat within `BOT_EXPIRY`, 300 s): refusal stands — a
  duplicate same-token connect keeps failing `already_connected`; live
  connections are never displaced.
- STALE occupant (`last_heartbeat` past `BOT_EXPIRY`): the dead transport can
  no longer prove liveness, so the very Bot the presented token resolves to
  recovers the slot. `connect_or_promote_streaming`'s duplicate/anti-hijack
  refusals are untouched.

Both the memory and persistent stores implement the same rule. Bots refresh
`last_heartbeat` through `bot.status` frames (`update_status`), which is the
existing liveness signal the registry already uses for expiry.

### 2. Cleanup ownership (`bcs-ws`)

`BotConnectionRegistry` entries already carried a per-connection `identity`;
that identity is now issued to the handler and enforced at cleanup:

- `connect_with_protocol` returns the identity issued to the admitted socket.
- `disconnect_owned(bot_id, identity)` removes the entry only while it still
  belongs to THAT socket.
- `handle_connection`'s disconnect cleanup is ownership-guarded: a socket
  superseded by a stale-slot recovery (or displaced by any future
  scanner/re-admission order) no longer deletes the newer connection's
  registry entry nor releases the newer runtime slot. Owner cleanups are
  unchanged.

## Test evidence

- `bcs-ws/tests/token_expiry_e2e.rs`
  - `late_cleanup_of_displaced_socket_spares_newer_connection` (reproduces
    failure arm 2 end-to-end and asserts the newer socket survives with
    delivery intact)
  - `takeover_displaced_socket_cleanup_is_ownership_guarded` (transport-level
    replacement; displaced socket's cleanup is a no-op and frames route to
    the newest sender)
- `bcs-bot-store tests/unit/reconnect_takeover*.rs`
  - live occupant keeps refusing duplicate same-token reconnect (memory +
    persistent)
  - heartbeat-expired occupant is recovered by the same-token reconnect
    (memory + persistent)
- All existing conformance (`conformance_bot_repo`, streaming regressions,
  token expiry scanner suite) pass unchanged: the live-occupant refusal
  contract is preserved verbatim.

## Client-facing note

`bcs-bridge` README now documents the split rule: duplicates of a live
connection still fail `already_connected`; a 5-minute-stale slot is recovered
automatically by the next same-token connect.
