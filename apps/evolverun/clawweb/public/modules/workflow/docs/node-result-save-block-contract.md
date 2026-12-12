# Node result-save dispatch and failure (internal engine API)

`PUT /api/internal/node-executions/:flowId/:nodeId/:attempt/result-save-blocked`
requires the configured internal engine signature, even on a local dev socket
or when the host's legacy internal middleware permits unsigned requests. The
standalone public host exposes dispatch, failure and legacy block at this mount.
The block operation remains available for older integrations; current engines
use terminal failure instead of continuing or redispatching an unconfirmed execution.

Send exactly `{ "retry_epoch": 0, "dispatch_token": "<dispatch-uuid>" }`
with the epoch and the actual UUID captured at dispatch in place of the placeholder. Never rebase a request
to a newer parent epoch using an older token. `retry_epoch` is a nonnegative
safe integer (including zero), and `attempt` is a positive decimal safe integer.
Malformed input is HTTP 400. The dispatch token is case-sensitive and must match
`resultSaveDispatchToken` in the row's parsed `system_context_json` exactly. It
is not a substitute for internal authentication.

The transaction locks the exact parent before reading the node and rejects
ambiguous parent matches. The parent must be `running`, `waiting` or `blocked`,
with a null `completed_at` and the requested
`retry_epoch` (a legacy null epoch means zero). The exact flow, node and attempt
must identify one row in the parent's workflow. Its parsed `system_context_json`
`resultSaveRetryEpoch` must be a nonnegative safe integer equal to `retry_epoch`.
An absent marker on the target row denotes the legacy baseline epoch zero;
an invalid marker never does. A higher attempt is ignored only if its own
context has a valid, strictly older epoch. Missing, invalid, same or newer
markers on higher attempts cause a conflict, even if those rows are terminal.
The target must still be `running` and have no completion timestamp (null or the
tracker's zero reset sentinel). Duplicate rows, previous attempts and siblings
are never used as a fallback. The update checks the row's version
and changes only `status` to `blocked`, `error_text` to
`节点执行结果未能确认保存；为避免重复执行，已暂停，请先核对本次执行。`,
plus the version and `gmt_modified`. It preserves result, usage, context and
completion data, and does not settle or update the parent.

For a valid authenticated request the operation returns HTTP 200 `{ "outcome": "…" }`:

| Outcome | Meaning |
| --- | --- |
| `applied` | The guarded update committed. |
| `already_applied` | The same current token, `blocked` status and exact reason were found; nothing was rewritten. |
| `conflict` | The epoch, state, token, current projection or row version no longer allows the block, or audited retry owns the run. |
| `not_found` | The exact parent or attempt was not found. |
| `unsupported` | No persistence repository is configured, or a known older schema lacks a required fence column. |

Unexpected persistence errors are HTTP 500, not receipts. An older host can
return HTTP 404 for the endpoint itself. No outcome or transport error authorizes
re-execution or fallback to a legacy insert, progress or completion write. For protected attempts, see the legacy writer rules below.

Nonzero-epoch callers must persist `resultSaveRetryEpoch` with the dispatch token
on node starts and retain it on terminal rows so later epochs can distinguish
historical attempts. Unmarked higher history is not assumed to be old.

The endpoint needs no schema migration on a current installation. SQLite uses
its immediate write transaction; MySQL/ZDAS use locking reads and the version
CAS on one transaction connection. MySQL tables must use transactional storage.
See [audited retry](audited-retry-contract.md#legacy-write-isolation) for the
separate ownership fence.

## Register a dispatch before execution

`PUT /api/internal/node-executions/:flowId/:nodeId/:attempt/result-save-dispatch`
uses the same required engine signature. The engine awaits this PUT before
calling the executor. For workflows using this capability, emit ordinary start
observations without issuing a competing tracker insert after confirmation.

```json
{
  "retry_epoch": 0,
  "dispatch_token": "<dispatch-uuid>",
  "workflow_id": "workflow-id",
  "executor_type": "embedded-agent"
}
```

Optional start metadata, accepted as strings or null: `node_title`,
`progress_message`, `input_json`, `session_key`, `session_id`,
`embedded_session_key`, `system_context_json`, and `resolved_prompt`.
`input_json` is the tracker's serialized input; `system_context_json`, if
provided as a string, must encode a JSON object. The server preserves that
object's other fields and sets `resultSaveDispatchToken` and
`resultSaveRetryEpoch` from the request and `resultSaveDispatchPrepared: true`. As with tracker writes, the embedded
session key is limited to 512 UTF-16 code units. Node title and session IDs/keys
must fit their 255-character columns. Omitted metadata defaults to null apart
from the server-owned dispatch context. Unknown fields and malformed values
produce HTTP 400.

Registration uses the same parent eligibility, exact identity, higher-attempt
rule, audited-retry fence and transactional locks as the block operation.
The requested workflow must match the parent. A missing exact attempt is
inserted as `running` with version 1. An existing attempt in the current epoch
is confirmed only if it is still running without completion, has the same
executor type and exact token, and has an explicit matching epoch marker. An
exact same-token legacy row is CAS-promoted to the prepared flag (no metadata
replacement) before acknowledgement. A
marked older tuple may be reused with a fresh token and a version CAS: its
start metadata is replaced and the previous outcome, usage and completion
are cleared. An unmarked or invalid marker never authorizes adoption, even at
baseline epoch zero. Start with a positive attempt number and do not reuse an
older token with a newer epoch.

Valid authenticated calls return **HTTP 200**
`{ "success": true, "data": { "outcome": "…" } }`, unlike block's top-level
outcome. `applied` means an insert or reset committed; `already_applied` is a
read-only confirmation of the exact running dispatch. `conflict` is a refused
registration (including a same-epoch terminal attempt), `not_found` means no
exact parent was found, and `unsupported` means storage cannot safely provide
the capability. Unexpected driver and commit errors are HTTP 500. An engine
may explicitly log and degrade for an older host returning HTTP 404/405/501
for the route. These are not registration receipts, and a typed refusal or
other error on a host that exposes the route must not be treated as success.

The shared legacy routes retain their behavior for unrelated unprotected
rows. For a marked attempt or an already protected block, legacy inserts
cannot create a second row. A same-dispatch running replay can acknowledge
its existing ID without rewriting. Legacy completion by attempt or row ID can settle a prepared running row
only with its exact token and epoch, a terminal status and completion time,
and the same uncancelled parent generation. The original dispatch proof and
prepare flag survive completion. Ordinary tracker rows without the prepare
flag may accept tokenless late terminal callbacks in their exact current parent
epoch (with explicit mismatching proof refused); callbacks cannot replace the
stored proof or overwrite an applied block. Exclusively use dedicated prepare
for node types whose completion callbacks carry the original dispatch token. This fence does not replace authoritative cancel or reconcile.

## Fail the exact dispatches and parent atomically

`PUT /api/internal/node-executions/:flowId/:nodeId/:attempt/result-save-failed`
requires the same engine signature as registration. The path is anchored at one
failed dispatch. Send:

```json
{
  "retry_epoch": 0,
  "dispatch_token": "<dispatch-uuid>",
  "targets": [
    { "node_id": "anchor-node", "attempt": 1, "dispatch_token": "<dispatch-uuid>" },
    { "node_id": "sibling-node", "attempt": 2, "dispatch_token": "<sibling-dispatch-uuid>" }
  ]
}
```

Omitting `targets` means just the anchor. If present, it must contain the exact
anchor and the complete set of affected dispatches (up to 1000 distinct node
IDs); it is not an incremental append. Each must identify the exact token,
attempt, workflow and explicit epoch, including epoch zero. Only a running,
unfinished dispatch or a previous result-save block can be failed. The parent
must be an uncompleted active flow of that generation, not an audited retry.
Previous, cancelled, succeeded, ordinary failed, unrelated and ambiguous rows
cannot authorize a failure. As with registration, higher attempts conflict
unless their context explicitly proves a strictly older epoch.

In a single parent-first transaction, lock nodes in sorted node-ID order,
validate the entire set and CAS each version; then mark the parent failed.
Each selected node receives `status='failed'`, the error below, completion
seconds and a version increment; parent receives `status='failed'`, the same
completion seconds, one increment of `failed_count` per selected node, and a
receipt in `result_json`. Result data, usage, and dispatch context remain
unchanged. Both parent and node writes update modification timestamps. Failed
CAS or unexpected driver/commit error never yields a partial successful receipt.

The fixed error is
`节点执行结果未能确认保存；本次流程已失败，为避免重复执行，请先核对本次执行。`.
The durable parent receipt has fields `reason: "result_save_failed"`,
`resultSaveUnconfirmed: true`, `error` (fixed text), `retryEpoch`, `failureId`,
and `attempts` (objects `{nodeId,attempt,dispatchToken}` sorted by node ID).
`failureId` is lowercase SHA-256 of UTF-8
`JSON.stringify({flowId,retryEpoch,attempts})` with precisely that property
ordering and target keys. Both direct SQL and HTTP compute the same identity.
The ordinary-write/retry fence recognizes only the dedicated reason, boolean
flag, safe nonnegative numeric epoch and a 64-hex ID, not a matching business
reason alone. Repeated requests additionally validate the exact identity,
full roster and terminal node state; they do not change counts or timestamps.

Optional `state_json` is a serialized native failed checkpoint: matching
workflow and generation, empty `activeNodes`, and each target state with
matching attempts, `status: "failed"`, `waitKind: "recovery-result-save"`
and exact error. In ordinary flows it is mirrored atomically in `state_json`
and any existing embedded `_clawmind_state`. When omitted, failure/receipt
still commit and state mirrors remain unchanged. If a current canonical or
embedded checkpoint or the incoming state contains fanout-owned fields
(`subworkflowFanouts`, `fanoutOrigin`, or managed-child `_fanout*` identity,
revision or started flag), the optional mirror is omitted rather than bypass
fanout-specific authority; status and receipt still commit. Engines should omit the
optional mirror when it would exceed the host's request size limit; that is
not grounds for an ordinary completion fallback. No raw checkpoint or token
is included in log messages.

The five HTTP 200 outcomes use the block envelope (`{"outcome":"…"}`), not
the dispatch registration envelope. `applied` means the whole transaction
committed, `already_applied` verifies the same complete failure receipt,
`conflict` means no changes, `not_found` means an exact parent/target is missing,
and `unsupported` means persistence cannot implement the guarded projection.
Malformed requests are 400, unverified signatures 401 (missing host key 503),
and unexpected storage errors 500. An older host may not expose this route;
report the missing capability rather than falling back to existing completion
or retry. This is a system result-save failure, not a business failure retry
or Guardian signal. Legacy flow/node writes, retry request registration/claim,
retry resume/checkpoint, audited retry and ordinary recovery actions must not
reopen the protected run. There is no restore or re-execution endpoint.
