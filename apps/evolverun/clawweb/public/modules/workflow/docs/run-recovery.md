# Run recovery: rerun and retry

Recovery can replay a launch in a new Run or resume a failed node in the same
Run. It is separate from terminal callback compensation, which re-delivers a
notification and never starts or resumes execution.

See [verified browser Run actions](run-actions.md) for the metadata-only per-run
capabilities endpoint and its separate analysis/diagnosis/delete browser guards.

## Single-run controls in Run Detail

The actionable Run Detail shows **重试失败节点** beside **重跑** (when the
original Bot is known). Retry remains visible but disabled when the run is not
failed, the original Bot is unknown, no node's latest execution is failed, or
the retry generation is invalid. The summary explains why without requiring a
hover. Read-only details do not show these controls.

On a chat-delivery host, an authorized Run Detail (`GET /api/runs/:flowId`)
can include an optional `retrySourceBlocker` for a failed run. The same
verified principal must have both run view and recovery execution access. The
server checks persisted source evidence without contacting the Bot or creating
a retry. `unverified_launch` means the configured recovery journal could not
verify the run's original launch; `invalid_original_route` means the recorded
Bot or original session could not be validated by this recovery path.
`not_eligible` indicates an ineligible run, and `source_check_unavailable` a
temporary failure to read or check the source. The browser disables the
failed-node retry control when a blocker is returned and preserves older
servers' behavior when it is omitted. Temporary unavailability can be
checked again with a read-only refresh. A definitive `invalid_source` from a
retry POST invalidates that confirmation and refreshes the detail without
resending. The response contains no journal data.
A source check does not reserve an attempt or prove delivery: the retry POST
still independently checks authorization, source, node, epoch and transport.
This check does not change the full-run replay path.

`RunDetail` accepts `recoveryExecutionEnabled` (default `true`). A host that
does not expose single-run recovery can pass `false` to disable the summary's
rerun and retry controls without sending a request. A concrete retry eligibility
problem takes precedence over the host-level explanation for that action. This
UI setting does not replace server authorization or eligibility checks.

## HTTP service API

The browser client sends JSON, `X-Run-Recovery-CSRF: 1` and an `Origin` from
the host allowlist on every POST. It must be authenticated by the host's
verified principal resolver. A user header or a decoded, unverified IAM cookie
is not a principal. Reads in these endpoints are not cacheable.

Single-run operations allow a verified administrator, or the recorded Bot owner
with execute permission for the workflow and that Bot. Run-ID retry and Bot-scoped chat delivery additionally
checks the verified operator’s view permission on the specific Run. For chat
delivery the service validates and uses the recorded Bot and lifecycle stage and
generates the request ID. The browser never supplies a command, Bot, stage or
session.

| Route | Body | Meaning |
| --- | --- | --- |
| `POST /api/runs/:flowId/rerun` | `{}` | Replay the original launch against the original Bot in a fresh session. Never overwrite the original run. |
| `POST /api/runs/:flowId/retry` | `{ "nodeId": "content-analysis", "expectedEpoch": 0, "requestId": "web-retry-<UUID>" }` | On a Run-ID host, durably queue the exact node/epoch for the native owner. Returns `202` with `outcome: "queued"` and the same Run, node and request ID. |
| `POST /api/runs/:flowId/retry` | `{ "nodeId": "content-analysis", "expectedEpoch": 0 }` | Send to the original session on a legacy chat-delivery host. |
| `POST /api/runs/:flowId/retry` | `{ "nodeId": "content-analysis", "expectedEpoch": 0, "retryDelivery": "new-session-message" }` | Ask the original Bot to retry this node in a fresh conversation. Requires the corresponding server capability. |
| `GET /api/runs/:flowId/retry/:requestId` | — | Read the original submitter's exact request status (`queued`, `admitted`, `not_admitted`, or `expired`). Requires current view and execute access to the Run. |

`expectedEpoch` is captured from the displayed Run Detail's `retry_epoch` when
opening the retry confirmation. It must be a nonnegative safe integer below
`Number.MAX_SAFE_INTEGER`; the mailbox path also requires it to be below
`2,147,483,647` (the storage limit). The next generation must be representable.
Only an omitted `retry_epoch` in a complete legacy Run Detail is interpreted as
`0`; an invalid value (including `null`) does not enable confirmation. If the
displayed run changes before submission, the operator must review it again.
The request never switches silently to a newer generation. If the stored
generation has changed, the API returns `409 not_eligible` without sending a
command. Reload the run before deciding whether to retry the newer failure.

### Run-ID mailbox (`web-v1`)

Opt-in hosts expose `retryDelivery: "run-id-mailbox"` to authorized viewers on
eligible standalone Run Details with an authorized worker for the recorded Bot.
Other Bots keep the host’s configured chat-delivery behavior. This selects the **single** failed-node action;
rerun and batch behavior are unchanged. No signed chat-launch record, BaaS lookup,
or remapped chat session is used for this action, including for BCS-origin runs
if the compatible ClawMind worker still owns the recorded native state. The
original definition and checkpoint remain authoritative. A shared mirror is not
executable. The UI says queued, not started or successful, and shows progress
from the original Run. The older intervention shortcut is not an alternate
transport for a failed Run on these hosts.

- The request binds the exact Run, workflow, recorded Bot, selected failed
  node, original epoch, verified actor, and server-selected environment to a unique browser request ID. New
  rows are scoped to that attempt; identical replays acknowledge the existing
  request without re-enqueueing, and mismatches or competing open retries
  conflict. The Run and its latest target execution are checked transactionally.
- Only the authenticated `web-v1` worker routes can claim these rows. A worker
  must prove its configured installation, Bot and environment using a signing
  key separate from the fleet-wide signature. The environment stored at enqueue
  must match the worker's authorized environment at every mailbox step. The
  worker offers local Run IDs and rechecks native owner/session, node and epoch
  under the per-Run recovery lock. The browser cannot choose the worker or the environment.
  It resumes through the distinct `web-v1` admission route; server-side CAS
  checks the claim and generation and records the receipt in the same
  transaction as the new checkpoint. After a crash or lost reply, the
  native journal can reconcile the same admission, not open a new one.
  If an exact denial and unchanged predecessors cannot be proven, the engine
  leaves the retry paused rather than overwriting newer state or starting
  uncertain work. Legacy mailbox consumers cannot claim or settle these rows;
  there is no fallback to chat or legacy admission.
- A queued request alone is neither proof that a worker still owns the Run nor
  proof of execution. Unadmitted requests expire after ten minutes, are not
  reassigned automatically, and cannot be withdrawn via the Run's abort action
  (the Run is still failed while queued). The UI may allow another confirmation
  after an authoritative `not_admitted`/`expired` status, not from a local timer
  or a missing response. If the original engine state is gone, the workflow
  cannot continue from its Web mirror. If the prior attempt is unresolved,
  reconcile it rather than retrying an ambiguous execution.
- Upgrade the Web server and UI and verify the matching worker protocol on the
  target lifecycle environment before enabling. Keep the feature off on mixed
  Web hosts. During rollbacks stop admitting new requests first and keep the
  signed worker endpoints available until outstanding requests are reconciled.
  Verify with a dedicated test Run, not an affected business Run.

### Chat delivery

A BaaS receipt confirms **acceptance**, not successful execution. The single
rerun response returns `messageId` as a receipt and `newFlowId: null`; check the
run list for the new execution. A message ID is never a flow ID.
Inputs that cannot be faithfully replayed (or unauthorized/non-launch recorded
commands) fail closed. TaskGuard's facade display text is not replayed as an
invocation; structured launch parameters take precedence when that is the only
accurate record. A stale node or an unverified target fails closed. Hosts that target the
original session also refuse a missing session. The Web service uses the latest node
execution for eligibility; a launch or retry-admission checkpoint may still
show the node as pending. TaskGuard independently validates the failed node in
its native state before reopening a run.
A transport uncertainty is not retried automatically by the adapter.

#### OpenClaw message-delivery hosts

Hosts can opt into `deliveryMode: "openclaw-message"` when they provide a
`resolveSender` that checks the original Bot and route are OpenClaw. Both
single and batch actions then use the same command and sender:

- Rerun sends the validated launch (typically `/workflow run …`) without a
  session ID so the transport starts a fresh conversation on the original Bot.
  A validated facade invocation is addressed by the exact workflow ID, not an
  alias that could resolve to another workflow by delivery time.
- Retry sends `/workflow retry --flowId <originalFlowId> --node <nodeId>`.
  Legacy message hosts verify and address the original conversation. If the
  lookup fails, the single endpoint returns `409 original_session_unavailable`;
  batch preview skips it.

With `retryInNewSession: true`, the host instead verifies the recorded OpenClaw
Bot and owner against independently verified host-side device ownership,
current device, stage and environment. Matching self-reported IDs alone do not
establish that authority. The resolver supplies a private route fingerprint to
bind each direct preview ticket to the same publication and binding at send. For both single and direct-batch actions, retry and rerun omit the
session ID. An otherwise eligible historical Run without a launch journal or
old conversation can be used; conflicting evidence cannot. Rerun still needs
replayable original inputs and pins the workflow ID. Retry needs the selected
failed node, not the original launch text. Authorized Run Details advertise
`retryDelivery: "new-session-message"` for this retry path; explicitly configured
Run-ID mailboxes still take precedence for their owners. The single retry POST
and initial direct retry preview must echo this delivery mode. A mismatch
requires a fresh confirmation; neither endpoint silently switches transports. `expectedEpoch` checks
for stale pages; it is not an engine-side fence on the manual command.

For a shared database read by websites with different launch-evidence keys,
there is a separate, explicit host policy: `sourceEvidence: "native-run"` on
`RunRecoveryDependencies`. It is legal only with `retryInNewSession: true`,
`deliveryMode: "openclaw-message"`, and `resolveSender` (not `sendIntervention`
or `supportsFencedRetry`). Invalid combinations and unknown policy values fail
at construction, including from untyped callers. Omitting the option preserves
all existing behavior: even a fresh-message host rejects a present foreign-key
or damaged journal instead of treating it as absent.

The native policy skips only the website launch-event read, using
`findFullByFlowIdStrict(flowId, { forBotRecovery: true,
includeRecoveryLaunchEvidence: false })`. It neither authenticates the shared
DB row nor substitutes matching metadata for native authority. The trusted
host resolver **must verify the original Run on the independently authorized
Bot during preparation**, and its returned sender **must repeat that native
verification immediately before the final send**. Verification includes the
selected failed node for retry and the original replay inputs for rerun. A
native denial prevents sending; inability to verify is not permission to fall
back to a website journal, another Bot, or the old conversation.

Strict storage errors propagate. Trial, child/fanout and contradictory metadata
checks, latest failed-node/epoch checks and faithful rerun-input validation
remain enforced. Existing column `launch_origin_json` evidence is not cleared
or relaxed. Read-only source inspection checks metadata only and does not claim
that native verification succeeded; a direct preview still calls `prepare`
and may issue a ready ticket only after the host resolver succeeds.

For direct batches, supply the same `sourceEvidence: "native-run"` to
`RunRecoveryBatchSource`. It affects **only** `freshMessageSource`; legacy
`sourceFingerprint`, execution observation and launch-evidence writes retain
their existing policy. Actions and source expose a fixed, non-writable
`sourceEvidence`, captured and validated at construction rather than read back
from mutable options. `createDirectRunRecoveryService` rejects mismatched
source/actions policies before any database read or native probe. This is not
a general-purpose switch for disabling verification or a persisted-batch opt-in.

Both preview tickets and continuation tokens bind this policy in their MAC
domain. Existing fresh-message hosts retain `fresh-message:v2`; native hosts
use `fresh-message:native-run:v1` (the original-session domain stays `v1`).
Default and native policies cannot exchange either token, even with the same
signing key, an absent journal, and identical source fingerprints. Re-preview
and reconfirm after changing policy; no database migration or HMAC algorithm
change is required. Website launch-evidence keys need not match for native
recovery, but host authentication, native verification, and token signing are
still required.

If the host confirms the Bot but cannot verify the original Run on it (including
its failed node for retry or original launch inputs for rerun), it may raise
`RunRecoveryError("bot_run_unverified")` during preparation or the final check
**before sending**. The single endpoint returns `409` with only this code; direct
batches skip the item. Do not use this code for an uncertain delivery or expose
raw Bot responses or inputs.

A matched receipt gives single actions `outcome: "sent"` and batch items a
terminal `sent` status (**已发送**). It means the transport accepted the command
for delivery, not that the Bot has handled it or that a run succeeded. Rejected
and uncertain delivery remain distinct, and neither is automatically resent.

#### Direct batches without storage

OpenClaw hosts can mount `createDirectRunRecoveryRouter` instead of the durable
batch router. It advertises `directSend: true` together with `singleRoundOnly`
and `deliveryMode`. A verified administrator previews a sample of the actual
failed runs, then confirms the **entire selected failure-time range** once.
The browser reads further pages and sends one POST per eligible run,
sequentially. A page is not a retry round: each candidate is visited at most
once in a confirmation, and uncertain or rejected sends are not repeated.
No new table, migration, queue, worker, or stored receipt is used. Before
sending, the server revalidates the source, failed generation, and, for retry,
the selected failed node. Hosts targeting the old conversation also recheck the session.

- The first `POST /preview` takes the same scope body below with `maxRounds: 1`,
  `paging: true`, and no `executionScope`. It evaluates up to 16 candidates, with fixed
  failure-completion bounds capped at the last full second at preview time.
  The response is `{items, snapshot, hasMore, continuation, expiresAt}`.
  `snapshot` maps eligible run IDs to individually signed, ten-minute tickets
  scoped to the verified administrator, workflow, action and source fingerprint.
  `hasMore` indicates more candidates, not whether any of them can be sent.
  Even if all sample rows are skipped, the operator can confirm when more rows
  exist. Preview never sends a command.
- Subsequent `POST /preview` requests take only `{continuation}`. The signed,
  expiring cursor binds the same administrator, workflow, mode and time bounds,
  and resumes below the previous page's immutable run row ID. Newer rows do not
  enter the remaining pages. Each page gets fresh tickets. The scan reads live
  status, not a stored snapshot of the entire range. An expired or failed page
  read stops the browser sequence instead of treating partial results as complete.
- `POST /send` takes `{flowId, snapshot}` where `snapshot` is that run's ticket.
  The only successful delivery status is `sent`. This endpoint does not accept
  a browser-supplied command, Bot or session.
- Progress stays in the dialog, with details for the current or last page and
  counts across all scanned pages; earlier unknown results remain visible for
  manual verification. The range total is not known during scanning.
  Stop, close or navigation prevents scheduling more requests; a request already
  in flight can finish. This mode does not guarantee cross-tab, cross-request or
  post-reload deduplication; verify uncertain sends before confirming again.
- The direct router does not mount persisted batch history, stop or activation
  routes. Stop old workers before switching a host to direct delivery; old
  persisted entries are left untouched. Other hosts may keep durable batches.

For rolling releases, requests without `paging` retain the old fixed-preview
shape and 200-item limit. New assets fall back to that read-only request only
on a structured old-host scope rejection before confirmation. There is no
fallback after confirmation: if a continuation hits an older instance, the
browser stops, preserves known results and asks the operator to reconcile
before any new confirmation. To guarantee uninterrupted range sends, complete
the server rollout before using the paged UI.

Both modes use `/api/workflows/:workflowId/run-recoveries` and require a verified
administrator. The table below describes the persisted mode (plus shared
capabilities and read-only preview). The API returns a machine-readable error `code` and a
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

## Fenced retry contract and execution-observing batches

The precise retry command is:

```text
/workflow retry --node <nodeId> --flowId <originalFlowId> --recovery-epoch <failedEpoch> --reason cortex-recovery:<requestId>
```

`--flowId` is case-sensitive. The additional `--recovery-epoch` flag selects
the failed generation that the operator saw; do not remove it or downgrade to
manual retry. Older TaskGuard parsers reject the new flag. The Bot must load the
failed run in its original session and verify the failed node and generation
before retry admission. The API writer uses `PUT
/api/internal/runs/:flowId/recovery-retry-resume` (an older API returns 404,
never the legacy admission route). The BaaS `message_id` is the generated
per-attempt request ID. An audit reason alone never authorizes admission. The
batch stores a durable dispatch claim before calling the BaaS adapter. Custom
recovery senders with asynchronous transport preparation must call the supplied
`authorizeSend` guard after that preparation and immediately before the actual
send. A false result or error prevents sending. Unknown delivery (including an
interrupted claim) is recorded without resending.

In fixed-preview mode, only newly correlated terminal failures are sent in a subsequent round. Retry
requires the next `retry_epoch` in the original run and a
`node_recovery_retry_admitted` receipt written atomically with that generation,
matched on exact request, node, and run in one read snapshot. Legacy retry
cannot borrow the same generation. Rerun requires one new root run for the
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

For executable recovery, the host must supply
`createClawWebBootstrap({ runRecovery: { principal, trustedOrigins, supportsFencedRetry } })`.
The verified `callbackCompensation`
host contract can supply authentication and origins for rerun, but retry is
opt-in per Bot and lifecycle stage via `supportsFencedRetry`. Hosts without
verified authentication/origins deny recovery; Bots with unknown protocol
support never receive a recovery retry. Upgrade and verify the ClawWeb engine
API and the exact Bot/stage before enabling retry. Private engine adapters must
implement the same contract before being opted in; do not assume compatibility
from the historical slash command alone. A mixed fleet sharing a direct DB must
not run an old direct writer for a Bot/stage opted in to fenced retry.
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
mode. An eligible running root registration, or a signed OpenClaw workflow/
facade root registered initially as `pending`, inserts its run and an append-only,
server-owned `flow_events` entry in one transaction. It stores only a digest
of the Bot ID, session ID and session key, scoped to that run incarnation;
no checkpoint, credentials or input is copied. The normal registration and
completion payloads need no additional field. Ordinary session or state
updates, generic event writes, repair trials, ordinary request association,
and child registration cannot create this evidence. The journal is never backfilled. Legacy journal-bound hosts reject missing
or mismatching evidence even if their mutable columns match.

Without relying on a clean cutover of the event table, hosts can supply the
same server-only `launchEvidenceKey` to the registration repository, recovery
repository and batch binding. This opt-in authenticates the journal and rejects
digest-only records rather than falling back. It records evidence only for
OpenClaw launches, uses the existing reserved event namespace, and does not
change the engine request or response. Use a separate batch scope when adopting
this policy; a host key change makes previous evidence unverifiable.

For a direct OpenClaw host, use `RunRecoveryBatchSource` with `exactIds: true`,
`launchOrigin: 'legacy-no-column'` and the same `launchEvidenceKey` if using the
existing journal. A host using the native policy instead must explicitly set
`sourceEvidence: "native-run"` on both source and fresh-session actions and
implement the native verification obligations above. Pass the source and
single-run actions to `createDirectRunRecoveryService`. In this assembly, initialize the managed
schema with `runRecoveryBatchStorage: 'omit'` (and `runRecoveryLaunchOrigin:
'omit'` for the journal-based host). Omitting these migrations does not drop
existing schema. Direct hosts retain the journal requirement by default. The Bot-scoped
`retryInNewSession` policy described above permits an otherwise eligible
historical Run without a journal; ignoring website-specific journal evidence
additionally requires `sourceEvidence: "native-run"`. Neither changes persisted
batch policy.

For a persisted host, pass both v165 bindings to `RunRecoveryBatchService`. Use a distinct host-owned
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
first; check a real Bot/session receipt and TaskGuard association in a controlled
pre-production rollout rather than treating an HTTP 200 as recovery success.

Roll out the recovery-enabled Web assets with the matching server. Legacy shared
`api.runs.rerun` consumers must migrate to the recovery API client (JSON plus the
CSRF header); the server does not accept the older write format or trust user
headers to keep older assets working.
