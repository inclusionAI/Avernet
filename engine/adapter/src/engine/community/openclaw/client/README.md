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

## Per-request chat lifetime

`chat_stream.py` forwards events for one request. The Adapter does not retain
a session-wide dispatch lock or an unconfirmed-execution block after the
request ends. A later user request is forwarded to the Gateway; it is not an
automatic replay of the earlier message. Native Gateway queueing and caller
idempotency keys remain authoritative. Concurrent requests to the same session
are not serialized by the Adapter.

The stream waits up to 20 minutes for its next matching event by default, or
the caller's `timeout_ms`. On silence it returns `AGENT_TIMEOUT` and removes
that request's listeners; it neither aborts nor retries the upstream task.
This is not an execution-completion guarantee or an effective-progress timer.
An upstream task may still be running when a subsequent request is admitted.
The caller must inspect prior side effects before resubmitting work.

This rollback removes the dispatch/completion scheme introduced in #4340 and
its recovery/late-observer follow-ups (#4540, #4594). Independent ACK, approval
forwarding, connection recovery and child-result handling remain.
The older compaction/early-empty-final limitations return: an empty final can
close a stream after its grace period, and a compaction attempt's terminal can
be mistaken for the end of the response. It does not claim to solve these
cases. See [rollback regression tests](tests/test_dispatch_rollback.py),
[ACK/approval tests](tests/test_chat_ack.py) and the child-run tests below.

## Cancellation transcript boundary

The OpenClaw plugin closes a confirmed `chat.abort` with a native Gateway
`chat.inject` assistant audit entry. This preserves cancelled history while
preventing Gateway orphan-user recovery from merging the cancelled request
into the next prompt. An abort that reports no cancellation writes no entry;
a failed audit write is returned as a failure.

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
