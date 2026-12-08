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
  direct all-Bot grant still permits viewing all runs.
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
