# Run recovery: rerun and retry

Run recovery sends a new command to the Bot that started a run. It is separate
from terminal callback compensation, which re-delivers a notification and
never starts or resumes execution.

## Single-run controls in Run Detail

The actionable Run Detail shows **重试失败节点** beside **重跑** (when the
original Bot is known). Retry remains visible but disabled when the run is not
failed, the original Bot is unknown, no node's latest execution is failed, or
the retry generation is invalid. The summary explains why without requiring a
hover. Read-only details do not show these controls.

`RunDetail` accepts `recoveryExecutionEnabled` (default `true`). A host that
does not expose single-run recovery can pass `false` to disable the summary's
rerun and retry controls without sending a request. A concrete retry eligibility
problem takes precedence over the host-level explanation for that action. This
UI setting does not replace server authorization or eligibility checks.

A host can opt in to `verifyRecoveryCapabilities` for the actionable detail.
The controls then require a successful, uncached
`GET /api/runs/:flowId/recovery-capabilities` for the displayed Run. The UI expects
`{ flowId, rerun, retry }`. Each decision has `allowed: true` or
`{ allowed: false, reason }`. An allowed retry also returns `failedNodeIds`
(the eligible nodes based on each node's latest recorded attempt) and
`expectedEpoch` (the run's observed generation). The safe reason codes are `forbidden`,
`unavailable`, `launch_unverified`, `invalid_source`, `not_eligible`,
`target_unavailable`, or `retry_protocol_unavailable`. The response is
advisory: it carries no execution token, and POSTs must still authorize and
validate the requested action independently. The client shows only its own
messages for those codes, never raw server diagnostics.

While checking, and when the route is absent, fails, or returns an invalid
response, the opt-in controls remain disabled. A changed run or retry
generation requires a fresh check. An unverified retry also discards any open
confirmation. Read-only details, the explicit `recoveryExecutionEnabled={false}`
setting, and the public default make no capability request. Older clients may
ignore the additional retry fields. The operator's POST still uses the generation
and node they explicitly reviewed; the read never silently rebases their selection.

## HTTP service API

The browser client sends JSON, `X-Run-Recovery-CSRF: 1` and an `Origin` from
the host allowlist on every POST. It must be authenticated by the host's
verified principal resolver. A user header or a decoded, unverified IAM cookie
is not a principal. Reads in these endpoints are not cacheable.

Single-run operations allow a verified administrator, or the recorded Bot owner
with execute permission for the workflow and that Bot. The same Bot and
lifecycle stage are used as recorded in the run. The server generates the request
ID and validates the target and launch input; the browser does not supply the
command, Bot, stage, or session.

| Route | Body | Meaning |
| --- | --- | --- |
| `GET /api/runs/:flowId/recovery-capabilities` | None; no query parameters | Read advisory rerun and retry decisions. Uses the same verified principal and run authorization as POST; never sends, creates a dispatch capability, or writes an audit event. |
| `POST /api/runs/:flowId/rerun` | `{}` | Replay the original launch against the original Bot in a fresh session. Never overwrite the original run. |
| `POST /api/runs/:flowId/retry` | `{ "nodeId": "content-analysis", "expectedEpoch": 0 }` | Send a retry for the selected failed node to the original Bot/session, retaining the same run ID. |

`expectedEpoch` is captured from the displayed Run Detail's `retry_epoch` when
opening the retry confirmation. It must be a nonnegative safe integer below
`Number.MAX_SAFE_INTEGER`, so the next generation can also be represented.
Only an omitted `retry_epoch` in a complete legacy Run Detail is interpreted as
`0`; an invalid value (including `null`) does not enable confirmation. If the
displayed run changes before submission, the operator must review it again.
The request never switches silently to a newer generation. If the stored
generation has changed, the API returns `409 not_eligible` without sending a
command. Reload the run before deciding whether to retry the newer failure.

A BaaS receipt confirms **acceptance**, not successful execution. The single
rerun response returns `messageId` as a receipt and `newFlowId: null`; check the
run list for the new execution. A message ID is never a flow ID.
Inputs that cannot be faithfully replayed (or unauthorized/non-launch recorded
commands) fail closed. TaskGuard's facade display text is not replayed as an
invocation; structured launch parameters take precedence when that is the only
accurate record. Missing retry session, a stale node, or a Bot whose recovery
protocol is not enabled also fail closed. The Web service uses the latest node
execution for eligibility; a launch or retry-admission checkpoint may still
show the node as pending. The compatible runtime independently validates the
failed node in its native state before reopening a run.
A transport uncertainty is not retried automatically by the adapter.

Batch routes are under `/api/workflows/:workflowId/run-recoveries` and require a
verified administrator. The API returns a machine-readable error `code` and a
safe display `message` for rejected requests.

| Route | Meaning |
| --- | --- |
| `GET /capabilities` | `{allowed}` for executable batch support; `{allowed: true, previewOnly: true}` advertises only the read-only preview. `entireRange: true` advertises the range UI. |
| `GET /preview` | Optional read-only preview for the same scope as POST, supplied as five query parameters. Returns `{previewOnly: true, items}` (plus `range.hasMore` when supported) without a preview ID, a persisted batch, or a Bot request. |
| `POST /preview` | `{mode, from, to, maxRounds, intervalSeconds}`; UTC ISO-8601 times based on `completed_at`, inclusive, up to 31 days; mode `rerun` or `retry`; 1–3 rounds; interval 60, 300 or 600 seconds. Returns an expiring preview and eligible/skipped items without sending. Only an opted-in host accepts `executionScope: "range"` with one round. |
| `POST /batches` | `{previewId}`; confirms the execution scope stored with the preview for its owner within ten minutes, with one active batch per workflow/environment. Repeating the same valid confirmation does not create another batch. If confirmation is uncertain, the UI queries only the original ID and can retry confirmation only with that same ID. |
| `GET /batches/latest` | Most recently activated batch for this workflow/environment, or `null`. |
| `GET /batches/:batchId` | Current round, item status, next round time, linked Run where known. Range execution adds the current page, `hasMore`, and previous-page counts. |
| `POST /batches/:batchId/stop` | `{}`; prevent new sends. A dispatch already claimed may finish, and accepted commands are not revoked. |

The router exposes `GET /preview` only when the host supplies
`RecoveryBatchServiceApi.previewReadOnly`. It passes the verified actor and the
validated workflow ID and scope. All five query parameters are required exactly
once; unknown keys are rejected. Times must be valid UTC timestamps ending in
`Z` (seconds, optionally with three fractional digits). Rounds and interval must
be exact decimal strings: `1`, `2`, or `3` and `60`, `300`, or `600` respectively.
The batch dialog shows the same four stages in both modes: scope, data
preview, batch progress, and final results. The read-only dialog sends `1` and
`60` without exposing execution settings. When execution is unavailable, it
explains why and marks the last two stages unavailable; it does not look up
batch history or offer confirmation or stop controls.
The capability can also advertise `singleRoundOnly:true`; in this mode the form
fixes the round count at one and requires a manual confirmation.
A host opting into read-only or manual single-round mode must enforce its own execution restrictions;
neither capability metadata nor hiding browser controls authorizes a write.

Only failed runs are previewed; child and repair trial runs are skipped. A batch
retry requires one unambiguous failed node; multiple failed nodes must be handled
individually in Run Detail. The worker rechecks status, generation, launch
inputs and routing before sending.

- **Fixed preview (default):** Confirmation fixes the list of original runs.
  Windows matching more than 200 runs must be narrowed.
- **Entire selected range:** Hosts opt in with `entireRange: true` on
  `RunRecoveryBatchService`. The client must explicitly send `executionScope:
  "range"` at preview with `maxRounds: 1`; omission (including by older assets)
  retains the fixed-preview behavior. The first page is a sample, not the
  total. It can be confirmed with no ready items if `range.hasMore` is true.
  The confirmed worker walks the same failure-time range in descending immutable
  run row ID order, capped at the last complete second when preview starts.
  Later registrations do not enter the remaining pages. Eligibility is evaluated
  per page; a processed run cannot reappear even if its completion time changes.
  Each settled page rolls into cumulative counts and the worker advances without
  additional confirmation, including over entirely skipped pages. The list shows
  current-page details and the total remains unknown until scanning completes.
  Each run is sent at most once per range confirmation, and stopping prevents
  advancing to another page. No scheduled executions are created.

Hosts that implement read-only previews define their own diagnostic listing of
failed runs. A listed run is not evidence of execution eligibility. The dialog
counts matched failures and displays any recorded failed node and diagnostic
reason, without interpreting item statuses as dispatch decisions.

## Bot/BaaS contract and round semantics

The precise retry command is:

```text
/workflow retry --node <nodeId> --flowId <originalFlowId> --recovery-epoch <failedEpoch> --reason cortex-recovery:<requestId>
```

`--flowId` is case-sensitive. The additional `--recovery-epoch` flag selects
the failed generation that the operator saw; do not remove it or downgrade to
manual retry. Older TaskGuard parsers reject the new flag. The Bot must load the
failed run in its original session and verify the failed node and generation
before retry admission. The API writer uses `PUT
/api/internal/runs/:flowId/recovery-retry-resume/device-v1` (an older writer does
not expose this path; the client never falls back). The signed GET on that path can negotiate
`clawweb-fenced-retry.v1`; supplying `epoch`, `requestId`, and `nodeId` reads
only the exact receipt for that admission. A receipt verifies admission, not
workflow or node execution. PUT is never replayed to retrieve a receipt. Signed GET with the same selectors and
`authorize=1` checks the host’s exact short-lived operator grant and returns
`authorize: 1` on a match without writing anything. The engine must obtain
this confirmation before creating local retry state. It also checks a signed
`GET /api/internal/node-executions/:flowId/:nodeId/1/recovery-result-save-dispatch`
for the exact node and protocol. The latter is only a read-only writer
capability check; it neither reads an execution row nor reserves a dispatch.
Neither check can be replaced by legacy writer acknowledgements. The enterprise policy
also requires a separate device signature on the exact operation, selector,
and PUT checkpoint; the shared engine key alone does not authorize it. The
PUT rechecks the injected `authorizeRecoveryRetry` policy inside the original-Run
CAS transaction and requires a checkpoint matching the request ID and protocol.
Both checks use the persisted workflow snapshot to validate downstream history.
An unmarked historical `skipped` row in a downstream node is ambiguous and
blocks admission before the epoch changes; a node with no history does not.
Without that host policy the route does not admit a retry. A writer-confirmed
non-admission can return HTTP 409 with `code: "retry_not_admitted"` and `data`
containing exactly `flowId`, `protocol`, `epoch`, `requestId`, and `nodeId`.
A bare 409, authentication failure or ambiguous response does not prove
non-admission. The BaaS `message_id` is the generated
per-attempt request ID. An audit reason alone never authorizes admission. The
batch stores a durable dispatch claim before calling the BaaS adapter. Custom
recovery senders with asynchronous transport preparation must call the supplied
`authorizeSend` guard after that preparation and immediately before the actual
send. A false result or error prevents sending. Unknown delivery (including an
interrupted claim) is recorded without resending.

In fixed-preview mode, only newly correlated terminal failures are sent in a subsequent round. Retry
requires the next `retry_epoch` in the original run and a
`node_recovery_retry_admitted` receipt written atomically with that generation,
matched on exact request, node, and run in one read snapshot. The receipt also
records the selected node's execution-ID watermark at admission. A terminal
run is not evidence of retry execution until an exact matching node execution
has a higher ID and itself reaches `succeeded` or `failed` with a completion
timestamp and an executor-completion stamp bound to the reserved generation
and dispatch token. A prepared `running` row, generic status reconciliation,
an update to an old attempt, running a different node, or an older receipt
without a watermark cannot confirm execution. After admission the engine uses
signed `PUT /api/internal/node-executions/:flowId/:nodeId/:attempt/recovery-result-save-dispatch`
and accepts only an explicit `clawweb-fenced-retry.v1` success. The ordinary
prepare and legacy retry routes cannot borrow a fenced generation. Rerun requires one new root run for the
same workflow and Bot in the fresh session acknowledged by BaaS and must also
match the independently recorded launch origin; mutable session columns alone
do not suffice.
Known BaaS planned session forms can correlate to their materialized IDs only
when the UUID is the receipt's exact message ID. Subsequent rounds target the
newly failed run. Ambiguous runs, explicit BaaS rejection, cancellation,
and unconfirmed results do not enter later rounds. Observation stops after four
hours. A stop cancels queued commands and future rounds while continuing to
observe already-accepted commands. Pausing or closing the browser does not stop
the background batch.

The database retains batch metadata, source fingerprints, attempt IDs/receipts,
and prior-round outcomes for audit. For range execution it stores the current
page and cumulative result counts; earlier pages do not retain item details in
the batch snapshot. Recovery payloads, commands, credentials,
and adapter response bodies are not copied into the batch store or exposed by
batch routes. Expired, unconfirmed previews are purged separately.

## Deployment and validation

Same-origin read-only previews can use the secured route with no configured POST
origins. They still require a verified administrator and use the same origin and
no-cache middleware as the existing batch routes. The existing POST origin,
JSON, and CSRF requirements are unchanged.

The public bootstrap permits host-authorized rerun through
`createClawWebBootstrap({ runRecovery: { principal, trustedOrigins } })`.
Its legacy `supportsFencedRetry` option does not enable retry. A fenced retry
integration needs a paired host with authenticated exact-device delivery, a
private operator grant issued only on an authorized send, and the corresponding
grant verifier on the signed writer. Verify the versioned reservation before
invoking executors; attempt 1 must get a new execution ID. A direct writer can
reuse the old ID, and a database with a unique `(flow_id, node_id, attempt)` key
can reject a fresh row. Neither confirms execution. A rerun replays the inputs
and workflow ID under the original Bot’s normal resolution; it does not pin
the historical published workflow version.
Configure exact browser origins, not values derived from `Host` or forwarded
headers. The default public batch binding requires both managed MySQL migrations:

- `public/shared/scripts/sql/migrate_v165_run_recovery_batch_mysql.sql` stores
  batch and attempt coordination state.
- `public/shared/scripts/sql/migrate_v166_run_recovery_launch_origin_mysql.sql`
  adds a private, write-once snapshot of the original Bot ID, session ID and
  session key from trusted engine registration. It does not copy credentials,
  native checkpoints or workflow inputs. It does not backfill old rows from
  mutable origin columns. A historical run remains recoverable only when its
  existing launch evidence meets the checks for the requested operation.

For a managed host that intentionally does not use v166, configure the
registration writer and recovery reader separately. Enable the event writer
**only** on the trusted, signature-required engine registration mount:

```ts
import { FlowRunRepository } from '@avernet/workflow/server/repositories/flow-run-repository';
import { createRunRecoveryBatchBindings } from '@avernet/workflow/server/services/run-recovery-batch/bindings';

const engineRuns = new FlowRunRepository(db, { captureLaunchOrigin: false, recordLaunchOriginEvent: true });
const recoveryRuns = new FlowRunRepository(db, { captureLaunchOrigin: false });
const { store, source } = createRunRecoveryBatchBindings(db, { launchOrigin: 'legacy-no-column' });
```

Wire `engineRuns` to the existing engine `POST /api/internal/runs` handler
and `recoveryRuns` to `createRunRecoveryActions` (single and batch). Upgrade
all event writers to reject the reserved launch event before enabling this
mode. An eligible running root registration inserts its run and an append-only,
server-owned `flow_events` entry in one transaction. It stores only a digest
of the Bot ID, session ID and session key, scoped to that run incarnation;
no checkpoint, credentials or input is copied. The normal registration and
completion payloads need no additional field. Ordinary session or state
updates, generic event writes, repair trials, ordinary request association,
and child registration cannot create this evidence. A missing or mismatching
event is not backfilled or bypassed: pre-deploy runs without the event cannot
use executable recovery in this mode, even if their mutable columns match.

A host using external launch evidence can supply `onRecoveryLaunch` in the
internal runs router's `observers` argument. The observer receives the original
registration body and a copy of the exact stored row. Only a newly inserted,
direct, `pending` or `running` root launched as `workflow` or
`facade:<command>` with explicitly supplied device proof invokes the observer.
The legacy v166 launch snapshot still accepts only `running`. The router awaits it before replying. Observer errors do not fail an
otherwise successful registration; the router logs only a fixed diagnostic and
does not echo the proof. The host is responsible for authenticating and
validating any proof and for storing it securely.

Pass `readLaunchEvidence` to `createRunRecoveryBatchBindings` to replace the
built-in legacy event reader for both batch fingerprints and rerun observation.
The host should return the canonical provenance digest only after verifying
its external proof for that row. Both reads supply the run incarnation,
lineage, provenance, `input_json`, `triggered_by`, `env`, and `tag`. A `null`
result never falls back to the built-in event; it makes a source ineligible,
and an observed rerun can remain pending until proof becomes available or the
observation deadline passes. Configure the same evidence policy in the host's
single-run recovery reader. Public bindings and legacy bindings without the
callback keep their built-in evidence policies.

Pass both v165 bindings to `RunRecoveryBatchService`. Use a distinct host-owned
`environment` value that is not nested under a default worker's scope prefix
(for example `legacy-recovery-pre`, not `pre:legacy-recovery`). Do not switch
bindings or evidence policies on an active queue. Batch execution still
requires the v165 table and unique active-scope key, plus the existing run,
node, trial and event schema. The bindings perform no DDL and never fall back
after SQL errors. Batch fingerprints include launch evidence; rerun observation
requires a newly registered run with evidence matching the acknowledged Bot
and session. Retry observation still requires the fenced admission receipt.
The bindings do not configure host authentication, transport or worker startup.
Batch execution still requires manual confirmation of a persisted preview.

SQLite applies both through the normal migration runner. Batch availability
checks do not perform DDL. Test with a mocked BaaS adapter
first; then use a new synthetic failure on an approved pre-production Bot.
Verify both Run Detail and a confirmed one-item batch: rerun must create a
new root Run in a new session, and retry must append a terminal execution for
the selected node on the original Run. Neither operation is complete merely
because BaaS acknowledges it. Before rolling back, stop new sends and drain
or reconcile all pending intents and admitted nonterminal generations; do not
allow an older writer or runtime to take over such generations.

Roll out the recovery-enabled Web assets with the matching server. Legacy shared
`api.runs.rerun` consumers must migrate to the recovery API client (JSON plus the
CSRF header); the server does not accept the older write format or trust user
headers to keep older assets working.
