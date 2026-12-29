# Internal workflow version contract

These routes are mounted below `/api/internal` and use the host's internal API authentication. They are consumed by ClawMind; they do not introduce a separate publishing model.

## Deployment snapshots

`GET /deploy-history/:workflowId/active` and `GET /deploy-history/:workflowId/versions/:version/snapshot` return a flat camelCase object, not a nested `record`:

```json
{
  "found": true,
  "workflowId": "example",
  "packId": "example-pack",
  "version": 2,
  "deployNumber": 5,
  "tagName": "deploy/example/#5",
  "action": "deploy",
  "specJson": "{\"id\":\"example\"}",
  "gmtCreate": 1700000000
}
```

The example shows the response envelope only; `specJson` contains the complete workflow spec. `version` is the deployment version, independently of any version declared inside the spec. `packId` identifies the historical snapshot's pack and allows callers to check an explicit pack pin. Both routes return `{ "found": false }` for absent snapshots. Non-success HTTP responses represent request/service failures, not absence.

## Bot-scoped workflow reads

ClawMind must use `POST /api/internal/reads/workflows`, not the browser workflow-list API. Its signed
body is exactly `{ "botOwnerId": "<owner>", "botId": "<bot>", "search": "<optional>" }`. It returns
`{ "success": true, "data": [ ...raw WorkflowSpecSummary rows ] }`, with `data: []` when the Bot has no
viewable grant. A row preserves the repository wire fields `{ workflow_id, pack_id, title, gmt_modified,
owner_id, resolved_owner_id }`. Absence of all permission records is fail-closed here; this route never
treats an unconfigured workflow ACL as public access.

Use `POST /api/internal/reads/workflow-spec` with exactly
`{ "botOwnerId": "<owner>", "botId": "<bot>", "workflowId": "<workflow>" }` to read one saved spec.
After the exact Bot/owner view check succeeds, it returns
`{ "success": true, "data": <raw WorkflowSpecRow> }`. The row preserves the repository wire fields
`{ id, workflow_id, pack_id, spec_json, gmt_create, gmt_modified, title, version, owner_id }`; ClawMind
parses `spec_json` itself. A denied view check is 403; an authorized but absent row is 404.

Both routes are mounted with the existing internal engine adapter, strict fail-closed input validation,
and the shared internal rate limit. They never grant execute or edit permission and do not change any
`/api/workflows` browser route.

## Fanout snapshot metadata is not a version selector

YAML top-level `version` (`childWorkflow.version` and `childResolved.spec.version`)
is business metadata, not an execution or deployment selector. Fanout persistence
imposes no type/value constraint on this field beyond the existing JSON snapshot
boundary: strings such as `'1'` or `'1.2.3'`, numbers, omission and `null` are
accepted without coercion. The existing `normalizeWorkflowSpec` producer converts
numeric versions to strings and defaults an omitted version to `'1'`; fanout must
accept that output without running normalization again or changing its spec/digest.

Keep the following version domains separate:

- `executor.version` selects a child workflow under the runtime's existing
  contract. For the default case with an already published deployment, an omitted
  selector uses the normal run's **latest** default: the currently active deployment
  in `workflow_deploy_history` with `is_active = 1`. Resolution takes that record's
  `version`, `deployNumber` and `tagName` (DB columns `version`, `deploy_number` and
  `tag_name`) and reuses normal tag materialization. It does **not** select
  `MAX(version)`, parse YAML metadata or copy a parent's version. This describes
  the existing published-deployment default, not a new fanout-specific `activeOnly`
  mode or fallback rule; behavior when no published deployment is available stays
  under the normal runtime's existing contract. Explicit selectors retain their
  existing validation and resolution rules.
- `deployVersion` / deployment-history `version` identifies a platform deployment,
  independently of YAML metadata. Resolved `workflowVersion` and `deployNumber`
  retain their existing metadata contracts; fanout storage does not resolve latest.
- Group `revision` is the durable CAS counter: creation uses revision `0` with
  `expectedRevision: null`; updates advance exactly one and stale writes conflict.
- Legacy `childPublishedVersion`, when supplied, still must be a positive safe
  integer. It is not derived from `childWorkflow.version`; release identity and
  digest checks remain unchanged.

The complete `childResolved.spec` must still match `childWorkflow`, including the
original metadata type and presence. After creation both snapshots remain frozen:
changing `'1'` to `1`, deleting `version`, or changing any other snapshot field is
not permitted even with a valid next revision. ID/executor structure, credential
safety, snapshot consistency and revision CAS checks are unchanged. This storage
compatibility rule does not change ClawMind parsing or ordinary explicit-version
contracts, nor relax legacy pinned dependency-lock validation.

## Run records

`POST /runs` accepts optional `workflow_version` and `workflow_deploy_number` fields alongside the existing required `flow_id`, `workflow_id`, and `status`. The route preserves both values in `flow_runs` and its response. Values must be positive safe integers within the signed 32-bit range or null, except that `workflow_version` also accepts `-1` (ClawMind's `DRAFT_VERSION`). This sentinel means this run is not bound to a published release, including Git remote snapshot runs; it does not mean the workflow has never been deployed. Do not replace it with the workflow's latest release number. `workflow_deploy_number` does not accept `-1`. Invalid values return HTTP 400 before insertion. Omitted fields remain null for older clients and unversioned runs. No schema migration is needed; deploy this API compatibility change to accept snapshot runs from current plugins.

These metadata changes are additive and require no schema migration: the two run
columns already exist. For metadata alone the backend must understand the fields
before the client uses them. **This is not permission to deploy the entire server
first:** this version also removes the former 4505 timeout guards. First pause or
isolate faulty old writers, then deploy the matching server/schema contract,
upgrade and validate Mind and legacy TaskGuard, and only then restore writes.
If isolation is impossible, do not deploy this check-removal server independently.
Nginx emergency filtering remains off by default; no built-in runtime feature
flag is introduced. Follow the [release gate](../../../../docs/workflow-timeout-write-policy.md#release-gate-and-rollback).

## Approval card creation inputs and notification targets (v161)

`POST /approval-cards` remains protected by the host's existing internal
API authentication. The writer reports resolved `notification_ids` and optional
positionally aligned `notification_names` as CSV strings. They are notification
**targets**, not delivery receipts. Omission preserves SQL NULL (unknown), for
both legacy writers and historical rows; never infer approvers, Owner or current
workflow defaults. Explicit null, names without IDs, invalid field types and an
explicitly empty card-web target list are rejected. Legacy null handling for
other optional display fields remains unchanged.

The creation success envelope is `{ "success": true, "data": { "id": <cardId>,
"snapshot_capability": "approval-input-snapshot-v45" } }`. The capability is
required by snapshot-aware ClawMind writers to distinguish this endpoint from
older servers that return only an ID. It is present on HTTP 201 for a committed
new card and HTTP 200 for successful pending-card reuse, including reuse after
a concurrent creation. It denotes the supported snapshot and recipient
persistence protocol, not a claim that legacy NULL snapshots were backfilled.
Failures and recipient reconciliation conflicts do not advertise success.

A pending `(flow_id, node_id)` card is reused only when both target lists are
unknown (both stored IDs and names are NULL and the request omits targets), or
known lists have exactly the same **ID/name pairs and duplicate multiplicity**.
Reordering whole ID/name pairs together is allowed; renaming, mismatched pairs,
reordering IDs alone, changed duplicate counts, historical known IDs with NULL
or misaligned names, and either known/unknown transition return HTTP 409 with
`NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED`. Leading zeros are not normalized
for this retry-persistence check: `00123` and `123` differ. The separate
permission-ID normalization contract is unchanged. Stored targets, names,
inputs and collection timestamp are never overwritten on reuse or conflict;
reconcile explicitly before sending to different pairs. Pending creation is
serialized in one transaction, and MySQL-compatible writers lock the owning
`flow_runs` row before the pending lookup, preventing a concurrent duplicate.

Only a genuinely new card reads `flow_runs.params_json` and `input_json` once,
sanitizes each field and stores them in `approval_cards` with `input_snapshot_at`
(Unix seconds). These are **run inputs collected when creating the approval
card** (审批卡创建时采集的运行输入), not a promise of the original startup-time
values and not a live-run join. Idempotent reuse neither rereads the source nor
refreshes inputs or timestamp. A missing source can produce NULL; a database
read/write failure fails creation rather than masquerading as missing history.
The request cannot supply an arbitrary replacement snapshot. Historical NULL
rows are not backfilled from newer run records.

The pure sanitizer checks each field's UTF-8 budget both **before parsing** and
**after sanitized serialization**: at most **16_777_215 bytes**, depth **64** and
**16_384 visited nodes**. It recursively removes entire `_clawmind_state`
runtime subtrees and redacts credential values as `[REDACTED]`; it never unwraps
runtime state. Missing, malformed, non-finite, over-budget or structurally unsafe
input becomes NULL per field, not truncated JSON. Valid JSON scalars, arrays and
objects survive. Key-based redaction is not a guarantee against secrets embedded
in arbitrary free text.

Workbench input visibility and keyword matching remain restricted to the actual
authenticated card approver or a verified administrator. A notifier-only user
can read card/personnel/task state but receives NULL inputs; nonempty
`inputKeyword` must not match hidden inputs. Authorization and sanitized keyword
matching precede pagination, preventing raw/hidden input matches from leaking
through results. A query role or target employee ID never grants input or
approval authority; approval actions still require the authenticated actor's
real permission. See the [workbench contract](approval-workbench.md) for the
two tabs, role-specific state and admin scope.

Workbench pagination also caps the total **authorized sanitized input retained per
page at 32 MiB** (the UTF-8 sum of returned `paramsJson` and `inputJson`, not a
whole-response size cap). `limit` is a maximum item count, not a promised page
length: a shorter page may still carry `nextCursor`, which callers must follow.
An overflowing matching card stays intact for the next page; the cursor remains
at the last returned card, so JSON is never truncated and no card is dropped.
Each field still permits **16_777_215 bytes**; two fields in one card fit just
below **32 MiB**. The production raw scan batch is **2** cards, at most about
**64 MiB** of raw input before JS string/JSON overhead. These are separate scan
and retained-page bounds, not a total 16 MiB page limit or permission to retain
100 maximum-size cards without a byte budget.

The unshipped approval migration uses **v161 only**. Preserve all published
v153–v160 identities, especially historical callback-compensation v160 with the
exact description `Add workflow terminal callback compensation metadata and leases`.
Although callback160 is absent from the current registry, real installations can
retain that ledger entry. Reusing160 would make the MAX(version) cursor skip the
new columns. The fix is a new161, not a warning, repurposed history or manual
ledger deletion/rewrite.

The current canonical old baseline has other migrations through v152 and still
uses its original assembly; **152 -> 161** is a legal gap without synthetic
v153–v160 entries. Authoritative GitHub `dev=8a2b43f573` currently registers v153
workflowAI, v154 botDiagnosis, v157 lineage, v158 distributed-lock and v159
approval-consumption. Formal dev assembles through `db/migrations-registry.ts`;
append this feature there without replacing existing assembly or guards.
**159 -> 161** is legal and does not fabricate160. An installation with historical
callback160 instead applies **160 -> 161**, preserving the old ledger identity.

Both roots have passed the full shared suite and typecheck. Real SQLite
regressions cover canonical152 -> 161, clean-dev159 -> 161 and installed legacy
callback160 -> new161, including reruns. They preserve historical approval rows,
callback tables/data/indexes and original ledger160, add nullable snapshot/target
columns and record161 only once. These are separate baseline results, not claims
of production MySQL/ZDAS migration, host wiring or rollout.

The unshipped v161 DDL is available as relative, handoff-ready scripts:
[MySQL](../../../shared/scripts/sql/migrate_v161_approval_inputs_mysql.sql) and
[SQLite](../../../shared/scripts/sql/migrate_v161_approval_inputs_sqlite.sql).
MySQL uses nullable MEDIUMTEXT for both input fields, BIGINT for the Unix-second
metadata, and TEXT for both notification fields. SQLite uses TEXT/INTEGER/TEXT.
The scripts also include a missing `comment TEXT` compatibility column for
older public installations. Inspect the physical schema and execute **only
missing-column statements**; skip existing columns and let the application
migration runner verify/write its ledger, never edit the ledger manually.
Before rollout verify actual column types and nullability, particularly any
preexisting input TEXT columns; column presence or a ledger version alone does
not prove the MEDIUMTEXT contract. No production migration, deployment or
historical backfill is asserted here. This approval-card migration does not
change the separate run-version and retry contracts below.

## Restart recovery retry compatibility

Execution generations are part of the terminal-closeout contract. Current ClawMind and
TaskGuard coordinate manual retries in their local execution state, freeze the original
attempt's next epoch, and call `PUT /runs/:flowId/retry-resume` with
`retry_epoch = original epoch + 1` before executing that attempt. The SQL admission
requires the preceding stored epoch atomically, preserves `started_at` and node history,
and clears `completed_at` only while advancing the epoch. A lost response can replay the
same running epoch without rewriting it; skipped/older epochs conflict with HTTP 409.
A read of the latest shared epoch is **not** permission to authorize a stale retry.

A state-bearing retry may include optional serialized-object `state_json`. Its
checkpoint `retryEpoch` (TaskGuard) or `recoveryEpoch` (Mind) must equal the
requested next epoch. At least one must be present; if both are present they must
agree, and any bad alias is rejected rather than falling back; a supplied
`workflowId` must match the run. The same transaction and single parent-row UPDATE
advance the epoch and persist canonical state and any existing
`params_json._clawmind_state`, preserving the embedded string/object form and
unrelated params. Invalid supplied JSON/identity/epoch is 400; contradictory saved
canonical/embedded identity, epoch or content is 409; database failures are 500
with rollback. No partial epoch advancement or unfenced `/state` fallback is
allowed. A running same-epoch replay is read-only and never rewinds a later
checkpoint. Omitting `state_json` keeps epoch-only compatibility behavior unchanged;
state-bearing Mind/TaskGuard clients include their checkpoint for atomic sync. Fanout origin and authoritative groups stay protected; managed-child
checkpoints still require revision CAS. Full [retry checkpoint semantics](../../../../docs/workflow-timeout-write-policy.md#retry-checkpoint-is-part-of-admission-not-a-later-mirror)
include saved-state compatibility and replay validation.

The default retry target is failed/blocked/waiting. Both engines' actual `handleRetry`
contracts also allow an explicit node ID to rerun a succeeded segment. Therefore an
explicit, locally authorized `retry-resume` may reopen a succeeded run **in a new
generation**; it is not a generic success-overwrite permission. Cancelled/canceled runs
cannot resume, including ordinary case/space variants. New business after cancellation
requires a new run. Ordinary `/status` cannot reopen any terminal row, including epoch
NULL/0. It is only a matching-epoch nonterminal status mirror.

State/phase mirrors also require the original generation: `/state` accepts
`{ state_json, retry_epoch? }` and `/phase` accepts `{ phase, retry_epoch? }`.
Omission means zero only. Positive state checkpoints must carry matching explicit
`retryEpoch`/`recoveryEpoch` aliases. A terminal mirror can only acknowledge the
same saved value read-only in the matching generation; changed values or wrong
epochs conflict. State mirrors synchronize any existing embedded checkpoint with
the trusted canonical fanout merge in one transaction, so progress does not make
a later retry fail canonical/embedded consistency. Do not reread the latest epoch
to authorize a stale mirror or downgrade failed retry admission to `/state`.

`retry-failed` is deprecated and read-only: an existing run returns HTTP 409 directing
the caller to coordinated `retry-resume`, a missing run returns 404, no repository
returns 503, and a database read failure returns 500. Neither nodes nor run fields are
reset. There is no epochless retry mutation fallback. `result-json` and `started-at`
are also deprecated at both routes and direct repositories: valid existing-run
requests409, missing404, noDB503, read failures500, no UPDATE/observer. Direct
methods return false after read-only lookup and propagate read errors. Only
completion owns final result, and retry-resume preserves original started_at.
Remove any engine retry dependency on resetStartedAt; do not restore the old
endpoint to reset an execution clock.

Omitted `retry_epoch` means epoch zero, not the latest epoch. Completion, watchdog and
reconciliation require an exact match; an omitted/zero epoch cannot affect a positive
attempt. Stored NULL is legacy zero for admission while its raw value remains fenced.
A genuinely epochless schema supports only epoch-zero closeout/mirrors; it cannot safely
advance a generation. Only a missing-column error enables closeout's legacy fallback;
other database failures propagate. The absent-column closeout/status fallback re-probes
inside a transaction and keeps the schema stable through the write, so a live migration
cannot remove epoch fencing between its SELECT and UPDATE. Historical `completed`
rows are protected as terminal even without `completed_at`; this does not add a new
completion wire status. No columns are added, dropped or altered here.
The existing migration 140 and stored epochs remain intact.

Keep old writers isolated throughout the server/schema deployment and both engine
upgrades; restore writes only after validating the coordinated contracts. Old
status-reopen and retry-failed callers fail closed rather than silently disabling epoch
protection. See the app's [terminal admission and timeout write policy](../../../../docs/workflow-timeout-write-policy.md)
for CAS, duplicate identity, phase and release-gate requirements.

## Run completion phase

`PUT /runs/:flowId/completion` maps `current_phase` to
`FlowRunCompletion.currentPhase`. For an admitted first settlement:

| Wire field | Phase persistence |
| --- | --- |
| Omitted (`undefined` before serialization) | Preserve the stored phase. |
| `null` | Clear the phase to SQL NULL. |
| String, including `""` or surrounding whitespace | Store verbatim. |
| Any other JSON type | HTTP 400 before repository admission or a write. |

Direct repository callers use the same undefined/null/string semantics. Phase
is not inferred from `result_json`, `input_json`, or `state_json`; accepted
status, phase and completion metadata are persisted in one fenced update.
Omitted `retry_epoch` means zero only (including stored NULL), never the latest
positive attempt. A positive attempt requires its captured, matching epoch.

A terminal replay is read-only: an omitted phase makes no new assertion, while
an explicit string or null must equal the saved phase. A different phase or
other conflicting settlement intent returns HTTP 409 without UPDATE or another
terminal observer. This also forbids backfilling a missing phase after closeout;
a failed row with no completion timestamp is not a supplement path. Identical
replays preserve the winning timestamp and final counts. This phase contract
does not change timeout/epoch implementations or deployment requirements; the
existing [terminal admission and release gate](../../../../docs/workflow-timeout-write-policy.md)
remain authoritative.

## Bot workflow launch v1 (historical journal protocol, opt-in)

The historical POST routes under `/api/internal/workflow-launch` are independent of the
existing permissions, deployment and Run APIs. They always require an engine
signature, including on a dev loopback socket. `resolveWorkflowLaunchHost` must
supply an independently authenticated tenant, environment, Bot and owner; never
infer them from a shared engine key, payload, forwarding headers or a Run label.
No resolver means unavailable. A tenant must have isolated data or a host that
checks the exact physical grant's tenant. Authorize receipt reads separately from
new admissions. The host must check enrollment, stable **online** process eligibility
and generation under the same transaction/fence as grant changes and admission;
a progress status or a remote read before the transaction is insufficient. It must
also supply immutable commit provenance for the actual deployment, not today's tag.

All requests contain `workflowId`, `launchKey` (1–128 ASCII letters/digits or
`_.:-`) and `requestHash` (64 lowercase hex SHA-256 over the canonical business
intent). `launchKey` names an invocation across retries, not a version, machine,
conversation, or permission row. The journal namespaces it by tenant, environment,
Bot, owner and workflow. Do not submit those fields or a desired release. Responses
are flat JSON objects, not an additional `data` envelope. BIGINT references are
positive decimal strings. Read [schema prerequisites](workflow-access.md#instance-linked-fixed-version-rollout-foundation)
before enrollment.

| POST operation | Additional fields | Success |
| --- | --- | --- |
| `prepare` | none | An existing receipt first, otherwise `{kind:'follow',source:'unconfigured'|'configured'}` or `{kind:'candidate',candidateHash,bindingRevision,release}`. The release contains `workflowId,releaseId,packId,deployNumber,version,tagName,specJson,commit`. This read grants no execution right. |
| `admit` | `candidateHash`, `packDigest`, `workflowDigest` | Recheck the exact executable ACL, policy, revision, generation, rollout and deployment in a transaction. Persist the immutable descriptor and return the receipt. Only the inserting winner sees `created:true`. |
| `bind` | `admissionId`, `flowId` | After native queue creation and ordinary pending Run registration, validate that Run, admission, pin, executable snapshot digest and release metadata and bind the real engine ID once. Exact replays are harmless. |

Receipt: `{kind:'admitted',created,admissionId,releaseId,bindingRevision,flowId}`.
`admissionId` and `candidateHash` are 64 lowercase hex characters; `flowId` is null
until bound. Both content digests use `sha256:` followed by 64 lowercase hex digits.
The executable workflow digest hashes a recursively key-sorted JSON object with
array order preserved and one final LF. The journal contains references and digests,
not credentials, spec text or user input. A bound ID is not proof of successful
preflight: the engine must also check registration readiness. Replays never create
another Run. A lost creation response or unknown preflight result requires
reconciliation, not another `createManaged` call.

Reject extra/malformed fields (400), missing authority (401/403), changed binding,
wrong release or conflicting intent/bind (409), and unavailable dependencies (503).
An explicit `binding_enabled=0` prevents a new `prepare` or `admit` for either
mode, including a candidate prepared before the change. This does not revoke
access to an existing receipt or block its `bind` operation. A legacy all-NULL
policy is unconfigured, not an explicit disablement. Process-backed callers
must attest to `canFollowPublished` for an explicit follow at both prepare
and admit: an unclassified or service Bot must not float to a later version
after missing its first-publication pin. This proof is not a client field.

Do not infer `follow` or fall back to active on error. Legacy hosts without
`admitFollow` keep the explicit `follow` response for unconfigured or follow
grants. An opted-in host with `admitFollow: true` instead returns a candidate
for the currently active published YAML, not the highest draft. A rollback
selects its original deploy record. For untouched permissions `bindingRevision`
is the literal `unconfigured`; the release ID remains a decimal string. The
activation record, published commit and serving process are checked again on
admission. Existing receipts keep the original release across policy changes.

Before switching an older opted-in host to DB-based launch routing, migrate
its admitted all-NULL grants to explicit follow and retain the original receipt
namespace. See the [upgrade precondition](workflow-access.md#executable-discovery-and-bot-configuration)
for the execute check; do not replay these invocations through legacy execution.

Install v175 before enrolling processes or enabling durable follow. A v174
host without either capability may continue to use single-version grants if
the rollout table is positively absent. A present rollout requires evidence,
even after cutover. Stop new admissions before rollback and preserve receipt
routing, previous Packs and checkpoints. See [commit evidence](workflow-launch-commit.md).


## Bot bound Run launch (zero rollout/admission tables, opt-in)

`POST /api/internal/workflow-launch/resolve` accepts exactly the same `LaunchInput`
(`workflowId`, `launchKey`, `requestHash`) as `prepare`. It returns only the existing
flat `LaunchCandidate` shape (`kind: "candidate"`, `candidateHash`,
`bindingRevision`, `release`); it never returns `follow`, a receipt or a Run.
The read grants no execution right. Use the exact returned immutable deployment
and commit to load and verify the Pack before registration.

The existing `resolveWorkflowLaunchHost(request)` resolver is also used for the
registration request. Its optional port is:

```ts
authorizeBoundRun?(tx: IDatabase, workflowId: string): Promise<{
  permissionId: string;
  generation: string;
  side: 'primary' | 'previous';
  process?: LaunchProcess;
} | null>;
```

This is a **host authority contract**, not a BaaS adapter implemented by public
ClawWeb. The host must establish authoritative, tenant-scoped serving-process,
publication and revocation eligibility under the supplied transaction fence.
Return `null` for a denied, retired or stopped process; never return `primary`
merely because `previous_release_id` was cleared. If supplied, `process` must
be online/admitted and match the returned generation. The host also provides
`resolveCommit` as above and a positive `canFollowPublished(tx)` for configured
follow. The existing historical methods remain in the host type for compatibility;
this path calls neither `authorizeReceipt` nor `authorizeNew`.

Public ClawWeb locks and rechecks the exact executable `bot_workflow_permissions`
row by ID, checks Bot, owner, environment and workflow equality, policy and
revision, and selects the indicated primary or previous immutable release. A
previous side requires a distinct valid previous release on a locked grant.
A confirmed enabled follow (or untouched all-NULL policy) selects the single
active published deployment, following rollback to its original release. Explicit
disablement, absent grants, invalid bindings, unknown side, missing commit evidence
and unavailable authority never imply follow. The candidate fingerprint commits
to the intent, grant, revision, generation, side, both release IDs, immutable
publication bytes and commit, and process/activation evidence where applicable.
It is intentionally distinct from a historical admission candidate.

To register, reuse `POST /api/internal/runs` with the existing pending Run body
and **one optional top-level** extension:

```json
{
  "workflowLaunch": {
    "workflowId": "invoice",
    "launchKey": "native-invocation-id",
    "requestHash": "<64 lowercase hex>",
    "candidateHash": "<64 lowercase hex>",
    "packDigest": "sha256:<64 lowercase hex>",
    "workflowDigest": "sha256:<64 lowercase hex>"
  }
}
```

Do not combine this with `workflowAdmission`, a repair/trial registration,
ordinary request-association. For `parent_relation`, the existing parent authority,
link and dispatch-claim checks also run in the same transaction. The Run must be `pending`,
with `runRegistration: "pending"` in `state_json`. Its workflow/version/deploy
columns, deploy-history pin (release ID, workflow/Pack identity, tag, commit,
version/deploy number and both digests) and executable snapshot identity and
canonical digest must match the request and the fresh selection. The server also
compares the top-level node IDs, order, dependencies (absent means empty), and
executor kinds with the selected deployment, not merely the submitted digest.
`projectWorkflowSnapshot` deliberately preserves the raw authoring JSON; ClawMind
normalizes execution defaults (including trigger rules, retry and output
contracts), migrates historical aliases, and handles historical releases that
omit editor metadata and YAML version. A full raw projection digest comparison
would deny valid engine checkpoints. The signed, verified engine must therefore
perform the complete normalized release/Pack comparison and verify archive commit,
manifest and file digest; public ClawWeb does not reproduce that engine normalizer
or fetch the Pack. The structural graph check is defense in depth, not proof of
all executor parameters or nested semantics.

The Run gate requires an engine signature even on loopback and independently
resolves the host. The host fence, locking grant/release reads, candidate
revalidation, launch-key and Run ID lookup, Run insert, snapshot association and ready-index
sync share one DB transaction. The Run's origin Bot label, if supplied, must
match the authenticated host scope; otherwise the server fills it. Registration
preserves the `workflowLaunch` envelope in the existing `state_json`; if the
engine already supplied the same envelope in that state, its original bytes are
retained. The engine must carry the envelope through subsequent state checkpoints; normal
mirror and retry checkpoint writes reject changing/removing it. Bound Runs cannot
be reassigned to another origin Bot. Reusing the same native
`flow_id` and matching evidence returns the existing Run with HTTP 200, never a
new dispatch right. A new successful insert returns HTTP 201. Both successful
responses have the normal `{success:true,data:{...run,workflowLaunch}}` shape,
with the exact six-field envelope echoed at `data.workflowLaunch` and the
validated `data.parent_relation` when applicable. A client must confirm the
echo, native ID and exact pending checkpoint, and treat only a confirmed 201
as new registration ownership (never a generic 2xx from an older server).
Replays must pass the current gate; stale evidence never becomes an
execution right. While a registered Run remains retained, the exact grant-locked
lookup uses existing indexed origin Bot/workflow columns and the stored launch
key to reject every different native ID with that key (409), even with a different
request hash or serving generation. The descriptive Run `env` label is not
an authority namespace: the fence is conservatively shared across environments
in the same tenant-isolated database for that Bot/workflow. This is not a durable
invocation journal after Run deletion/archival or out-of-band checkpoint changes.
Retain Runs and their launch identity for the delivery replay window. The engine
must reconcile uncertain results rather than mint another dispatch attempt.

Wire negotiation: `/api/internal/bot-workflow-permissions/check` with
`includeLaunchPolicy: true` returns optional `launchProtocol: "admission" |
"registration"` on **managed** decisions, allowed or denied. The second optional
argument of `createInternalBotWorkflowPermissionsRouter(repo, launchProtocol)`
and public `createClawWebBootstrap({ launchProtocol })` receive readiness from
trusted server composition, never the request or per-request host proof.
Omission retains historical admission routing. Do not advertise registration
before the host has deployed its authoritative BaaS provisioning and retirement
fences; OCB remains on admission until then. Once advertised, a denied or
unavailable resolve/registration must not downgrade to admission.

For composition, the optional tenth/final parameter of `createInternalRunsRouter`
is `BoundRunRegistrationHost` (`{ resolveHost: ResolveWorkflowLaunchHost;
requireSignature: RequestHandler }`). Pass the same host resolver as the launch
router and strict engine-signature middleware. Public bootstrap wires its
existing optional resolver this way; absence of the resolver, strict signature
middleware or `authorizeBoundRun` denies gated registration. No fallback to
legacy Run insertion or v1 admission occurs on failure. An exact-release pin
without the extension is rejected unless it is a historical admission pin;
ordinary legacy registrations and `prepare`/`admit`/`bind` remain supported.
Opted-in engines must never downgrade an unsuccessful resolve/registration to
those older paths.

`resolve` does not read either historical table. Gated `/runs` never uses
`workflow_instance_rollouts` and never writes `workflow_launch_admissions`.
If the historical journal still exists, registration refuses any existing receipt
for the same authenticated scoped launch key (bound or unbound), regardless of
request hash. SQLite checks table presence before reading; MySQL/ZDAS uses an
exact-key locking read and tolerates only exact table absence (not access or
storage failure). The journal is exclusion evidence, never authorization.
No new schema or schema deletion is part of this contract. The grant still requires the binding
columns from v171 and v173, and existing Run and publication prerequisites.
Legacy clients using the historical journal protocol still require their old
tables. Mixed-version deployment must keep those tables until historical calls
are no longer needed; this contract alone does not retire them.


**Mixed-version prerequisite:** Do not enable this protocol for a binding while
an old plugin can still submit new unmarked legacy Runs for that binding. Some
historical writers omit both the registration envelope and the exact release pin;
they are indistinguishable from ordinary historical registrations at this public
route without independently verified serving identity. A client-provided
`origin_bot_id`, workflow label, `state_json`, shared signature or loopback address
is not such identity. The deploying host must positively fence legacy new-start
traffic for enrolled bindings (and retain necessary historical mirror/recovery
writes separately) before enabling registration-only launches. This public change
does not claim that prerequisite has been provided by a live BaaS/host adapter.
