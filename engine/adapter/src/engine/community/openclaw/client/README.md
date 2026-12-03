# OpenClaw Gateway Connection Recovery

`OpenClawGatewayClient` retains the RPC, event subscription and chat-stream API.
`GatewayConnection` owns the socket, handshake and connection lifecycle.

- Connect and disconnect are serialized per client, not across the entire pool.
- A stale connected flag without a socket must initiate a new handshake.
- Failed or cancelled handshakes clean up sockets, receive tasks and stale state.
- Old receive loops cannot invalidate a replacement socket.
- Reconnection preserves event listeners, but fails requests still awaiting a
  response on the old connection. It does not resend any application request,
  including `chat.send` or `cron.run`.
- The pool returns only a connected client; failure of one slot can fall through
  to another slot.

OpenClaw cron queries distinguish absence from upstream failure: a successfully
decoded empty `cron.list` result can produce `404 Task not found`. Transport,
RPC and malformed-list failures propagate through the existing HTTP error path
(500), never as an empty result or a false 404. Other engine implementations and
successful response schemas are unchanged.

## Direct chat completion (OpenClaw 2026.5.12)

Generation still uses `chat.send`. For the validated 2026.5.12 protocol,
`chat_serialization.py` queues requests per Gateway URL and canonical session
across pool/token clients in one Adapter process. Different sessions remain
concurrent. An immediately dispatched request forwards its upstream ACK.
A queued request receives one Adapter admission ACK (`status=queued`), before
waiting for its slot, so BaaS's 120-second ACK deadline does not expire. This is
not a Gateway execution or completion acknowledgement. Later rejection, queue
timeout, or cached replay is reported through the stream, not a second ACK. `chat.abort`
cancels matching unsent requests and still forwards to Gateway for active runs.
`/stop` and `/abort` commands bypass this queue. Native collect/steer merging is replaced
by individually dispatched turns for these Adapter-managed requests.

`chat_dispatch.py` holds root lifecycle terminals and chat finals until a
read-only `agent.wait(runId, timeoutMs=0)` confirms the entire direct dispatch.
A positive wait is unsafe in this version: it can return an intermediate
lifecycle result before compaction/retry completes. Queries start at the first
terminal, retry transient query failures while the original connection is intact, and
never resend generation. Subsequent same-run assistant text supplies the final
answer when the retry has no second chat final. Existing child/announce handling
still runs before the session slot is released.

Caller disconnect/ACK delivery failure drops delivery, not the execution
observer or session slot. Token-client retirement waits for its observers.
Explicit queued cancellation never sends that request. A queued request whose
admission was acknowledged survives consumer disconnect; an unacknowledged one
is removed when the consumer leaves. Admission is bounded to 1024
active/unconfirmed sessions and 32 requests per session; slow-consumer output
is capped at 1.5 MiB while the observer continues independently.

Default delivery expires after 20 consecutive minutes without correlated progress,
not 20 minutes of total runtime. New assistant text and tool inputs/results on
the direct run or an exactly registered live child (including changed partial tool
output, excluding wrapper timing metadata), plus newly accepted child
completion/announce receipts, extend the window. Heartbeats, status/process
polls, duplicate snapshots and unrelated session traffic do not. An explicit
`timeoutMs` remains a fixed budget; queue admission and ACK limits do not change.
The deadline ends only delivery:
it reports `DISPATCH_UNCONFIRMED` once and detaches the caller. The original
worker keeps the session lock, root identity, child receipts and announce
listeners until the **whole turn** settles. No old generation is retried and no
late reply is sent to the closed caller. New requests during late observation
are rejected without dispatch; already admitted requests keep their bounded
queue wait. Verified late completion releases the slot even if the user returns
after Gateway's completion cache expires. There is no separate five-minute
recovery cutoff. Observers remain subject to the process-wide admission cap.

Root completion alone cannot release running children or outstanding announces,
including children spawned after delivery expires. A root failure ends delivery
but retains the observer for unresolved children. An announce arriving before
root verification is held, preserving its answer, not turned into an early final.
Diagnostics distinguish `delivery_expired_observing` from
`late_observation_finished` (`settled=true/false`).

Limits:

- Only the validated version with advertised `agent.wait` enables this behavior;
  other versions retain the previous event handling, pending protocol validation.
- Another Adapter process, cron/channel/BCS writer, or Adapter restart bypasses
  the local queue. Native queued empty finals have no reliable next-run identity.
  They are reported as `DISPATCH_UNCONFIRMED`, never guessed from session/time.
- Connection loss/replacement terminates observation without unlocking. A new
  socket or caller cannot recover solely from a root `agent.wait` result: child
  events may have been missed. Malformed/rejected completion results, unknown
  cached ACKs and execution without correlated start/answer evidence also remain
  blocked. Missing terminal/announce evidence on an intact connection keeps the
  observer and lock; elapsed time alone never proves completion.
  Operator recovery must first verify the original execution; restarting an
  Adapter clears only local state and does not cancel Gateway work.
- Cached ACKs are not proof the original task ended. For queued requests already
  acknowledged locally, a cached upstream response becomes `CHAT_REQUEST_CACHED`
  rather than a second ACK or a fabricated successful answer.
  Only a recent completion verified in this process allows an ACK-only replay to
  release the slot (bounded 1024-entry, five-minute positive-result cache).

## Child run completion

Each chat stream registers accepted `sessions_spawn` results by exact child
run ID and session key. Matching child `chat` final/error/aborted frames update
that child once before parent-stream filtering; they are not parent replies.
Parent continuation never decrements the child count. This supports several
children completing in one parent run or one subsequent parent continuation.

Child completion alone never forwards a deferred parent final. A subsequent
parent continuation and final, or correlated v1 announce finals, must complete
the response. Announce IDs must match a registered child's full identity;
duplicate and foreign frames cannot settle another child. Direct children
covered by a subsequent parent final are not awaited again in mixed announce
fan-in. Bounded early terminal buffering handles fast children and ACK races.

These observations prove child execution completion and a later parent result,
not that the model consumed every queued result. After an observed child
completion, an unknown same-parent continuation is associated by session/time;
the Gateway protocol does not expose a causal child-delivery identity for that
path. Missing frames retain the existing explicit timeout behavior.
