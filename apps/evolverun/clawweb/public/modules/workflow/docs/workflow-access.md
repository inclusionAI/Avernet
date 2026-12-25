# Workflow access through collaborative Bots

Browser workflow access is the union of the authenticated user's direct workflow
grants and the exact Bot grants of Bots returned by the host's `BotDirectory`.
The host may inject `Pick<BotDirectory, "listBots">` into
`BotWorkflowPermissionRepository`; deployments without it retain direct grants.

- Match both the Bot ID and its real Owner ID. A specific-Bot grant with wildcard
  Owner also applies to an accessible Bot.
- Never inherit another Owner's personal (`NULL`/empty Bot ID) or all-Bot (`*`)
  grants through a collaborative Bot.
- Merge grants additively. A zero does not override a grant from another source.
  As in existing browser authorization, edit permission also permits reading the
  workflow. A view-only Bot grant does not permit editing.
- Inherited run visibility is restricted to the matching Bot IDs. A user's own
  direct all-Bot grant still permits viewing all runs. ClawEvolve's run-derived
  knowledge reads keep the run list's parity: unattributed runs (NULL/empty
  `origin_bot_id`: web-triggered, historical or un-logged runs) cannot be
  attributed to any other Bot, so they stay readable to every scope that allows
  at least one Bot. The raw run-execution-record ACL keeps its separate,
  stricter fail-closed predicate for unattributed runs.
- Workflow-level issue aggregation follows the same run scope: a caller whose
  view scope for the workflow is Bot-restricted only receives groups rebuilt
  from runs of those Bots, without the frozen full-workflow model summaries
  (their inputs no longer match the snapshot). Callers with an `all` run scope
  keep the existing unscoped read.
- Directory-sourced grants authorize browser view, edit, execute and workflow
  list checks only for the exact Bot/Owner identities the directory returned;
  collation aliases of those identities adopt nothing.
- Explicit bot-runtime checks (`checkPermission`, or checks with a concrete Bot
  ID) retain their existing Bot/Owner authorization and execution-bit semantics.

The workflow detail API needs only the workflow ID and the existing authenticated
identity. No new frontend parameters are required. For authenticated browser list
requests, `botOwnerId`/`botId` select the asset scope; they never identify or
authenticate the caller. The result is intersected with the caller's effective
access. The existing non-browser list compatibility path is unchanged. Lists cache
workflow summaries, not authorization results, and use `Cache-Control: no-store`
so membership revocation is checked on every request.

Workflow lists retain view semantics by default. Task-launch lists explicitly send
`permission=execute` to `/api/workflows` and `/api/workflows/list`. Non-admin
callers require an authenticated principal; administrators retain the established
administrator bypass and can list all workflows. An attacker cannot bypass
filtering by supplying another user's `botOwnerId`: it only selects the asset
scope. The server resolves the direct and exact-Bot-inherited execute grants for
the authenticated caller and intersects them with that asset scope.

Execute lists are deny-by-default. An empty permission table yields no
executable workflows, and a non-admin request also fails closed when no
permission repository is configured. View lists retain their unrestricted
compatibility path for empty/missing permission storage. View, edit, and deploy
capabilities do not imply execute visibility.

Browser deployments must set identity headers and cookies through their trusted
ingress or public host. In that trust boundary, `resolveWorkflowActorId` uses the
injected principal and the route treats it as the caller; externally supplied
identity headers must be stripped or overwritten before they reach ClawWeb.

Membership is resolved on each check. An unavailable Bot directory contributes no
inherited grants and emits a warning; direct grants continue working. Permission
database errors are not treated as grants. The host adapter must also log lookup
failures if it degrades to an empty list internally. Logs must not include query
credentials or raw database errors.

Only workflow creation writes the initial permission grant. Editing through an
inherited grant does not create a permanent user grant. Removing a collaborator
therefore removes inherited access while preserving separately assigned grants.

## Run overview statistics

For a live run overview, `forRunScope` binds the exact workflow ID and the
host-verified grant. A workflow-wide `"all"` grant omits only the Bot/Owner
filter. After authorization, `forAuthorizedOverview` preserves a bound reader;
use an unscoped repository there only for a verified workflow-wide grant.
With either grant, health, daily trends, node statistics and error samples
select visible production runs by
`flow_runs.started_at` (at or after the rolling window cutoff, in Unix seconds).
All four live HTTP endpoints default to the last seven days if `days` is omitted;
pass one positive whole number to select another window (invalid values return
400). Nodes count only if they match one of those runs, regardless of their own
start time. Scoped statistics and error samples distinguish case-sensitive node
IDs. Error timestamps still reflect node completion. Unscoped analytics and
snapshot jobs retain their existing windows.

If the scoped reader can see runs but no node measurements, `health` reports
the success percentage among terminal runs (`null` if there are none). The overall score,
node failure rate, P95 and retry rate are `null` rather than a measured zero.
No new client parameters are required.

Both trend tabs consume `success-trend`: one charts `successRate`, the other
`totalRuns` (terminal runs only). Running, waiting, blocked and queued counts
come from the scoped run list's `statusCounts`, not that trend or a page of
run samples. Historical health snapshots and version comparisons remain
workflow-wide reads; a Bot-scoped repository cannot make them scoped.

## Facade write throttling

`POST /api/facades`, `PUT /api/facades/:command`, and
`DELETE /api/facades/:command` share a budget of 30 attempts per 60 seconds
per verified actor, local to each router instance. Attempts that reach the
limiter count even if the handler rejects them. The host should supply the
already-verified actor ID through the `resolveVerifiedActorId` callback to
`createFacadesRouter`. In the absence of a verified actor, the limiter groups
requests by the socket peer IP (IPv6 subnet), not forwarded IP headers or
claimed user IDs. Unverified callers behind the same proxy share a budget.

Write responses include `RateLimit` and `RateLimit-Policy`. Once the budget is
exhausted, the router responds before its workflow ACL checks or database work:
`429 Too Many Requests` with `Retry-After` in seconds and a JSON object with
`error: "Too Many Requests"` and a `message`. This does not change authorization
or response bodies for other statuses, and GET does not consume the budget. The
router limit does not cover authentication, authorization, or body parsing already
performed upstream by the host; use ingress limits for that work.

## Cloning exact Bot grants

The backend-facing Clone route preserves its HTTP contract and merges exact Bot
permissions without duplicate rows. See [Clone persistence and OceanBase index
preflight](bot-workflow-permission-clone.md) for its unique-key invariant,
concurrency limits and the deploy-before-code index DDL.

## Browser editor capabilities

`GET /api/workflows/:workflowId/access` retains its existing workflow identity,
`canView`, and `canEdit` fields and additively reports `canExecute` plus
`canDeploy`. Execution is the execution grant; Editor snapshot deployment publishes a
complete Pack and requires an actual edit grant. Execute-only permission remains
valid only for the separate legacy AutoHeal deployment path, not the Editor
snapshot protocol. `canDeploy` therefore reflects the Editor-specific policy. Clients must not infer execution from
editing or infer any write grant from a successful document/Pack read.

The editor treats a loaded workflow as read-only while its write capabilities
are unknown, unavailable, or denied. Readers may inspect the canvas, authored
YAML, history, and authorized Pack files without enabling graph/form/file edits,
AI modification, save shortcuts, or unauthorized deployment. A new local,
unsaved workflow retains the existing explicit creation path. Every server write
still independently authenticates and rechecks its actual authorization and CAS
preconditions; capability responses are advisory, not write credentials.

A host may provide a broader authenticated workflow-view policy without changing
these default public ACLs. The Pack routers expose the explicit GET-only
`authorizeRead` callback documented in `pack-scripts-read.md` and
`pack-version-write.md`; it cannot authorize PUT, operation reconciliation, or
runtime execution. Host-specific read-only compositions must authenticate before
reading and confine any permissive policy to documented read endpoints. Secret
configuration, permission administration, and runtime scopes are not implicitly
part of workflow viewing.

## Platform administrator management access

An authenticated platform administrator (`isAdmin === true`) may manage any
workflow's settings without a separate workflow edit grant. The effective-access endpoint
`GET /api/workflows/:workflowId/access` must include this administrator bypass
when reporting `canView` and `canEdit`; it must not require an ACL row for the
administrator or create one as a side effect.

The workflow management page shows Permissions, Commands, Automation,
Notifications, and Callbacks when the current user's `isAdmin` flag is exactly
`true` **or** the workflow access response grants `canEdit`. A workflow-level
negative, loading, or failed access response must not hide these settings from
an administrator. Non-administrators still need workflow edit permission;
module-specific administrator roles alone do not bypass that requirement.
`isSuperAdmin` alone is not a substitute for the workflow administrator flag.

This browser check controls presentation only. Every settings API request must
still pass server-side authorization, including the administrator bypass. Do not
replace request authentication with client-supplied role flags. Lifecycle operations
retain their existing authorization and safety policies. This rule does not change
the space-membership boundary described below.

## Discarding an unpublished database draft

Creating or cloning a workflow can save `wf/<workflowId>` before there is any
release. In the native management page, **Delete workflow** confirms a database
operation, not removal of Git content or retirement of a running workflow.

- The guarded `DELETE /api/workflows/:workflowId` without a query keeps its
  original database-only contract: a Pack binding or any history returns
  `409 WORKFLOW_RETIREMENT_REQUIRED`. Existing TeamClaw clients do not opt in.
- The native page explicitly sends `?retainPack=true` with `X-Pack-Version-CSRF: 1`.
  Other values or repeated parameters are invalid. The host still authenticates
  the actor and checks the origin. The public runner accepts only its fixed local
  developer identity with an exact edit grant. On hosts with verified platform
  administrators, that role can replace the exact edit grant, not the safety checks.
- In one transaction, the server checks the exact draft, legacy Pack operations,
  and all history (including inactive or edit records). Explicit discard accepts
  a same-ID or unbound draft only, with no recorded release version (NULL or 0),
  no other draft or release using its Pack ID, and no run, schedule or webhook
  trigger referencing the workflow. A conflict returns `409 WORKFLOW_RETIREMENT_REQUIRED`;
  unresolved legacy operations return `409 LEGACY_PACK_OPERATION_UNRESOLVED`.
  Failed checks are not evidence of missing records.
- Success removes the draft, grants, command bindings, notification and callback
  configurations, [automation policy and repair recipients](workflow-automation.md)
  together. The server verifies the exact configuration keys and embedded workflow
  identity under lock. The client requires `{ok: true, workflowId}` for the
  requested ID and never automatically retries an unconfirmed delete.

Git files, branches and tags are **not** read, modified or removed. The retained
branch can prevent recreation with the same ID. This operation does not reconcile
an uncertain Git push or prove the absence of tags; resolve uncertain saves and
publishes before discarding a draft. It does not stop any runtime service.

## Space-bound workflow discovery

`GET /api/workflows/space-accessible?spaceId=...` is a separate, stricter list
contract for the Task Escort workspace picker. The host verifies the current
user and live space membership, supplies readable Bots in that space, and the
workflow reader selects readable grants to those exact Bots before pagination.
Personal/all-Bot grants alone do not establish a space association; platform
administrators do not bypass the space boundary. This endpoint neither expands
execution/edit permissions nor changes the legacy list behavior above. Each page
returns a full live collection revision; callers repeat it on subsequent pages,
and a changed collection returns `409 COLLECTION_CHANGED` rather than serving
a stale authorization snapshot.

## Executable discovery and Bot configuration

`GET /api/workflows/executable?botRef=<botId>:<ownerId>` keeps the
`chat-executable-workflows/v1` response and the verified user/target execute
intersection. For chat, an explicitly disabled exact Bot/owner grant in the
server environment excludes that workflow before pagination, including when
another matching grant is a wildcard. Other Bots and environments are unaffected.
Legacy rows without a binding flag retain their previous behavior.

Bot configuration uses the same endpoint with `purpose=configuration` to
return only workflows for which **both the verified user and the target Bot**
have effective execute and edit permissions. The target must also have one exact
Bot/Owner execute grant in the server environment, as required by scoped binding
management. Effective grants remain additive; an owner or wildcard grant can
contribute permissions but cannot replace that physical binding row. A disabled
exact binding is still included so it can be re-enabled. All eligibility checks
run before metadata, search and pagination. The target directory must positively
attest to current configuration membership (`configurationVerified`) for both
the target and its inherited grant sources. This discovery filter does not add
grants or confer permission to edit a binding or start a run. Chat discovery
without `purpose` retains its existing execute-only scope. No other purpose is valid.
Deploy the reader before the editor; an old reader rejects the new parameter.
The editor must not fall back to the unrestricted list on failure. Neither
purpose is execution authorization: check the current grant at launch.

`POST /api/internal/bot-workflow-permissions/check` with `permission: "execute"`
reads grants and policy existence together. An exact current disablement takes
precedence over owner and wildcard grants (`allowed: false, hasRecords: true`).
Only a confirmed empty policy permits the caller's legacy YAML fallback.
For legacy clients that fall back on HTTP errors, an indeterminate execute
decision from this handler returns a denial with `hasRecords: true` and
`code: "EXECUTE_PERMISSION_UNAVAILABLE"`. This cannot protect clients that
fall back on a transport outage before a reply reaches them. View and edit
checks are separate; a disabled binding does not revoke those permissions.

ClawMind can opt in to read the launch-routing policy in the same ACL snapshot
by adding the literal Boolean `includeLaunchPolicy: true` to an execute check.
A successful decision also contains `launchPolicy: "legacy" | "managed"`:

- `legacy`: no exact grant for the Bot, owner, workflow and server environment,
  a pre-v171 grant, or a grant with all four binding columns NULL.
- `managed`: a valid configured follow/lock grant (enabled or disabled), or
  an explicitly inactive grant created by binding management. An inactive or
  disabled grant still vetoes new execution (`allowed: false`). Other ACL grants
  and environment rows cannot change this classification.

Duplicate exact rows, incomplete or contradictory binding configurations,
partial schemas on an exact grant, and storage failures return the existing
`{allowed: false, hasRecords: true, code: "EXECUTE_PERMISSION_UNAVAILABLE"}`
without a launch policy. No binding details or release IDs are returned.
Requests without the opt-in and view/edit checks retain their existing shapes
and behavior. Deploy this reader before relying on the field; absence of the
field from an older server is not an affirmative `legacy` decision.

**Upgrade precondition:** An older opted-in launch host (`admitFollow: true`)
may already have admitted invocations for an all-NULL grant. Before enabling
DB-based routing or removing that host's old routing scope, stop new admissions
in the affected scopes, identify every such exact grant and migrate it through
authorized binding management to explicit follow (enabled, positive binding
revision, no primary release). Preserve the existing admission journal,
authenticated scope and original launch keys; check receipt replay before cutover
and never create a duplicate admission or legacy Run for the same invocation.
If migration or receipt routing cannot be verified, retain the old routing scope
and defer cutover. The DB policy classifies any remaining all-NULL grant as
`legacy`, regardless of its history; the policy check does not search historical
admissions or automatically migrate grants.

The hint is read-only: it does not authorize a launch, select a release, or
replace the trusted launch service's checks. Managed callers must use the
[launch contract](internal-version-contract.md#bot-workflow-launch-v1-opt-in),
including its independent receipt authorization for retry/recovery of an
already admitted invocation after disablement. The optional `launchProtocol`
on managed responses is trusted server wire readiness (`admission` or
`registration`), including denied decisions; no client flag selects it. Omission
retains historical admission. An ACL denial does not permit a new admission or
a fallback to the legacy execution path.

## Per-Bot workflow version configuration (phase 1)

### Compatibility boundary

The binding-management router is mounted **alongside**, not inside, the existing
`createWorkflowsRouter`. Its verified login resolver is never passed to the
legacy router. Legacy `/bot-permissions` (GET/PUT/DELETE), `/versions`, and
`POST /api/workflows/save` (including workflow ID changes) retain their existing
identity, input/output, storage lookup and environment semantics. None requires
binding columns. Keep the existing ingress protections on these routes.

In ClawWeb, the existing Permissions view uses the legacy API. Opening the new
permissions-and-versions view explicitly switches to the separate API. This
UI can fall back to the legacy ACL API. The Bot editor never uses this fallback.

### Binding-management contract

Let `B = /api/workflows/:workflowId/binding-management`. Unscoped ACL reads
and ACL administration require a verified workflow editor or platform
administrator. The router fails closed on an unverified identity (`401`) or
insufficient authority (`403`). Client-supplied identity or role fields do not grant
access. Direct grants and live inherited Bot memberships use exact identifiers;
without an exact membership directory, inherited grants are not accepted by
these routes. Enterprise collaborator grants must reference the active Bot's
physical primary key in the current tenant and match its environment exactly;
the same Bot ID and owner in another tenant or environment do not count.
Responses are not cacheable. The public runner supplies no
principal for binding management.

On hosts with a `WorkflowBindingTargets` directory the Bot editor sends
`botRef=<botId>:<ownerId>` on `GET B/permissions`, `GET B/releases` and
`PUT B/permissions/:permissionId/version-config`. A scoped read requires live
membership and an exact executable physical grant in the host environment.
It cannot enumerate other grants. The one permission row carries the verified
`botType` (`personal` or `service`) and `canManageBinding` boolean. Only the Bot
owner or an administrator collaborator may save; a workflow editor or platform
administrator cannot bypass this by omitting `botRef`. The host rechecks the
grant, role and type under the write transaction. Without a directory, a
scoped request returns 503 and unscoped calls retain the old editor contract.
Deploy matching host and public packages before the new frontend. A missing
capability or malformed response must not enable editing.

For the enterprise browser route, both frontends send the management-only
`X-ClawWeb-Binding-Management: 1` header. Credentialed browser writes require
an exact trusted `Origin`; the proxy must preserve it and the header. The
binding route handles its own preflights and never uses the enterprise-wide
CORS wildcard policy. Configure `bindingManagement.trustedOrigins` with the
actual workbench and ClawWeb origins if they are not both in the host's exact
editor-origin list. This override only applies to bindings. It does not enable
origins on other APIs. Do not grant a shared demo hosting domain access to real
workflow permissions.

| Request | Behavior |
| --- | --- |
| `GET B/permissions` | Lists each physical grant row with its `env`, including distinct rows for the same Bot and owner, with nullable `bindingEnabled`, `versionMode`, `primaryReleaseId`, and `bindingRevision`. Reading does not initialize a binding. |
| `POST B/permissions` | Creates a grant with the three access flags. An existing grant is a conflict (`409`), never an implicit edit. |
| `DELETE B/permissions/:permissionId` | Removes the specified grant for this workflow. |
| `GET B/releases?limit=100` | Lists published `deploy` candidates with immutable decimal-string IDs, and an independent `active` default (which can be outside the page). |
| `PUT B/permissions/:permissionId/access` | Writes only `canView`, `canExecute`, `canEdit` (0 or 1) on the selected row. Other grants still apply. |
| `PUT B/permissions/:permissionId/version-config` | Writes version configuration on an exact Bot + Owner row, not its access flags. Requires `expectedRevision` (null or the string read from the row); stale writes return `409 BINDING_CHANGED`. |

A legacy save in another environment can create a second grant for the same
Bot and owner. The management list shows both; scoped access only selects the
current environment. A newly created exact grant via `POST B/permissions` on
a host with Bot-side activation starts disabled. Existing all-NULL rows and
legacy ACL writes are not migrated.

Personal Bots can follow or lock. For service Bots, an enabled follow is only
valid before first publication. The standard editor activation transaction
locks eligible explicitly enabled draft followers of confirmed service Bots
to the first deployment ID and advances their revisions. Subsequent releases
never replace an existing lock. An explicit service follow skipped during
activation (for example, another environment or a revoked grant) is not a
license to execute a later default: a Bot manager must first lock a release.
For an existing fixed service Bot, a fixed-to-fixed edit stages a target in
`ac_bots.ext.workflowBindingTargets`. Before target enrollment and cutover,
the trusted deployment coordinator must ask the ClawWeb host to freeze the exact
validated selection against the publication record in `ac_bot_publish.ext`.
The publication snapshot must be immutable and must not be inferred from a later
draft at admission time. The ordinary Backend build and publication flow is
unchanged. Editing or preparing does not mutate the live primary release or
binding revision. Only confirmed online cutover changes the live binding.
Existing approval and version-management UI show live versus pending selections
on scoped reads. This does not by itself publish a Bot, advance its runtime
stage, or turn on the optional launch protocol. OCB must advertise historical
admission until coordinated preparation, authoritative BaaS process provisioning
and retirement are attached and publication writers are verified to preserve the
host-managed metadata.

**Default rule:** An executable workflow without a version policy follows the
latest effective workflow YAML, exactly like `follow`. Read the active release
on each new launch; do not backfill an old ACL or rebind an existing Run.
A missing permission or failed lookup is not proof of an unconfigured policy.

`follow` uses the current default, not the highest version, and requires
`primaryReleaseId: null`. `lock` takes the immutable release ID of a published
deployment of this workflow, not an edit or rollback history row. A legacy ID
rename is **not blocked** by a lock. If the grant moves but its lock no longer
belongs to the workflow, the management read marks it `lockUnavailable: true`
without rewriting it or silently selecting another release. Choose `follow` or
an eligible published deployment to repair the configuration. A valid release
outside the latest page is not a broken lock.

### Rollout and rollback

- On MySQL/ZDAS (including new databases), verify the columns and apply [v171](../../../../scripts/sql/workflow-bindings-v171.mysql.sql)
  in a DBA-approved window before using the new API. Even a DDL-capable
  application account will not apply binding v171 on startup. SQLite applies it through
  the normal migration runner. The migration adds four nullable columns to the existing ACL
  table, without rewriting permissions or backfilling a version for old Bots.
- A version save changes stored configuration and gates new launches, not a
  workflow definition, deployment default, running instance or ACL grant.
  Creating, deleting, or explicitly editing a permission **is** an ACL change;
  those access flags intentionally remain shared with existing clients.
- Legacy binaries can continue using the old API and schema columns. On rollback,
  keep the nullable columns and return to the legacy UI/API; do not roll back or
  republish running workflows. Old binaries may ignore explicit disablement;
  prevent new traffic to them for scopes that rely on the activation gate.

## Instance-linked fixed-version rollout (foundation)

This is separate from phase 1. The same Bot may serve requests through two Bot
publication versions during a BaaS online rollout. The release selected for a
**new** workflow run depends on the process that actually serves it, not on when
the request arrived. Existing runs keep their admitted release and snapshot.

For opted-in hosts with an authoritative BaaS serving/revocation fence, the
[zero-table bound Run contract](internal-version-contract.md#bot-bound-run-launch-zero-rolloutadmission-tables-opt-in)
uses current grants and immutable publication history at resolve and Run
registration. It needs the v171/v173 grant columns, not the v174/v175 tables.
The historical journal protocol below and its schema remain available for
legacy callers; public ClawWeb does not itself implement BaaS authority.

- SQLite migration v173 adds nullable `bot_workflow_permissions.previous_release_id`.
  For MySQL/ZDAS, [v173](../../../../scripts/sql/workflow-bindings-v173.mysql.sql)
  is operator-managed after v171. Session maintenance owns v172. There is no
  backfill or change to view/execute/edit permissions or to the `follow` and
  `lock` requests or responses. The rollout-only
  reader requires v173, reads the exact physical grant and scope, and preserves
  permission IDs, release IDs and revisions as decimal strings. Keep the column
  on binary rollback. Launch v1 requires it; legacy permission reads do not.
- SQLite migration v174 creates `workflow_launch_admissions` without backfilling
  existing runs. On MySQL/ZDAS, operators apply [v174](../../../../scripts/sql/workflow-bindings-v174.mysql.sql)
  after v173 and verify the column definitions, binary collations, checks and
  full unique keys. Startup neither applies nor records these managed migrations.
  Retain the table and its rows on binary rollback.
- `launch_hash` is the primary key for a scoped launch. `request_hash` is the
  request fingerprint, and `admission_id` is unique. All three are required
  64-character lowercase hex strings. `descriptor_json` contains only frozen
  permission, revision, release, commit and evidence references, never raw
  business input or secrets. A null `flow_id` means the admission awaits engine
  binding; a bound flow ID is unique and case-sensitive (up to 128 ASCII
  characters). `gmt_create` and `gmt_modified` use the normal database timestamps.
- Apply [v175](../../../../scripts/sql/workflow-bindings-v175.mysql.sql) after v174
  on managed databases. `workflow_instance_rollouts` keeps one current plan
  per permission, including terminal process fences. It does not backfill grants.
- `WorkflowRolloutLifecycle` validates host-confirmed transitions and updates
  the ACL and plan in one transaction. `selectWorkflowInstanceRelease` only
  selects a candidate for a new run, not an execution right.
- The coordinator supplies the exact physical ACL row, binding revision,
  and a frozen mapping from the previous and target Bot publications and their
  BaaS online attempts to the two immutable workflow release IDs. The mapping
  must be looked up uniquely from the binding, including Bot, Owner, workflow,
  and environment; it must not be reconstructed from “latest publication”.
- The host process-eligibility authority must verify the current serving
  generation for the exact scope, online attempt, and binding revision. A
  deployment status (including `success` or `upgraded`), device UUID, startup
  version, historical success, or verification instance alone is not proof.
  Do not bind client request fields directly to the selector input.

| Coordinator phase | Actual eligible serving process | Candidate for a new run |
| --- | --- | --- |
| `rolling` | Frozen previous online attempt | `previous_release_id`, even for a brand-new request |
| `rolling` | Frozen target online attempt | `primary_release_id` |
| `draining` | Frozen target online attempt | `primary_release_id` |
| `draining` | Previous attempt still reached by stale routing | Reject and re-route or retry; do not start the old or new release on it |
| `closed` | Target attempt only | Current permission policy; former processes stay retired |
| `rolling_back` | Neither | Stop new admissions until a verified recovery |
| `restored` | Previous publication on a distinct restoration attempt only | Restored or subsequently edited policy |

`draining` closes the old new-run gate before final cleanup. A verified stop
can withdraw a closed target. Only the same verified target succeeding again
may return to draining without a restoration attempt. A later explicit policy
edit is not undone by withdrawal. Renaming a shared workflow detaches linked
plans and requires explicit binding repair; old admissions retain their original keys.

The [launch service](internal-version-contract.md#bot-workflow-launch-v1-opt-in)
revalidates the grant, plan, process and immutable release at admission. Do not
enroll a scope until its entry points use this path and recovery is verified.
