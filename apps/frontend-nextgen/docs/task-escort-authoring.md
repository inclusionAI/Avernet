# Task escort authoring

Scope: the shared TaskEscort workspace at `/evolution-factory/task-escort`.
This guide describes source behavior, not evidence of a deployed service.

## Same-origin API

The authoring controller uses **`/openapi/v1/harnessflow/api`**, relative to the
frontend origin. The host gateway owns upstream routing; do not replace it with
a private origin or assume the separate `/api/workflows` menu proxy is this API.
Paths below are relative to that prefix; workflow and job IDs are URL-encoded.

| Operation | Contract |
| --- | --- |
| Read spec / permissions | `GET /workflows/:id`, `GET /workflows/:id/access` |
| Validate YAML or spec | `POST /workflows/validate` |
| Clone an existing workflow | `GET /workflows/clone-candidates`, `POST /workflows/clone/preview`, then explicit `POST /workflows/clone` |
| Generate a new candidate | Select an editable source workflow, then use its receipt-bound AI-draft protocol; review the generated document under the new target ID before creating it |
| Create blank / reviewed AI workflow | Explicit `POST /auto-heal/save` with `createOnly: true`; not an overwrite of an existing workflow |
| Grant the selected Bot after creation | `PUT /workflows/:id/bot-permissions`, then `GET` the same route to verify the exact grant configuration |
| Modify a draft with AI | `GET /workflows/:id/ai-drafts/capabilities`; `POST` to `/prepare`, the draft collection, `/:draftId/poll` and `/:draftId/cancel` beneath `/workflows/:id/ai-drafts` |
| Save without publishing | Read `/workflows/:id/editor-draft` and `/pack-version`; explicitly `POST /workflows/:id/unified-save` with the observed draft token and Git baseline, then verify both stored snapshots |
| Publish | Read `/auto-heal/editor-deploy/snapshot-v2/state`; review the complete saved-tree diff, then explicitly `POST /auto-heal/editor-deploy/snapshot-v2` with the reviewed candidate commit, draft token, active commit, and `autoRun: false` |

The wire adapter is
[workflowAuthoringController](../src/services/backendApi/harnessFlow/workflowAuthoringController.ts).
[workflowAuthoringService](../src/services/taskEscortParity/workflowAuthoringService.ts)
owns validation, request-bound jobs and save/publish outcome checks.
Authoring binds an explicit nonempty `user_id`, sends `X-User-Id`, and disables
implicit store-identity injection and transient retries. AI-draft routes take
no query string; their receipt belongs in the request body. Client checks do
not grant permissions: the server must authorize the bound identity.

## Create, review, apply, save, publish

- An empty workflow list does not block creation when identity/space readiness
  is established. Validate the target ID and title; blank creation and cloning
  are explicit persistence actions, not previews. Clone from server-provided
  candidates and preview, not from a local node-only copy.
- AI generation/modification produces a **candidate**, not a saved workflow.
  Review the preview and validation errors/warnings, then explicitly apply.
  Invalid or stale candidates cannot be applied. Existing-workflow candidates
  must retain the workflow ID and version; preserve extension fields and layout.
- Applying an editor candidate updates the local canvas/YAML only. Applying a
  new-workflow candidate only enables the separate create action. Neither
  implicitly saves, publishes or executes a workflow.
- Save validates the submitted snapshot and requires both database and Git
  success. A partial save is an error, not success or permission to publish.
  Publication is a separate confirmation; if save succeeds but publication
  fails, report the saved state and publication failure separately.
- Edit permission gates canvas and node-property editing, YAML/AI/save/publish.
  Applying node properties updates only the local canvas/YAML draft; saving and
  publishing remain separate explicit actions. Script files remain read-only
  Pack snapshots. Warn before discarding dirty work.

## New-workflow Bot authorization

Blank, clone and AI creation share a required employee ID and current-space Bot
selector at the bottom of the form. The employee ID defaults to the signed-in
user and is editable; the Bot must be explicitly selected from the complete
space-scoped inventory. Missing space, loading/failed inventory, an empty list
or a selection no longer in that list blocks a new create. The explicit space
ID comes from workspace context, never from parsing its scope key.

After the create response confirms the requested workflow ID, the
[permission controller](../src/services/backendApi/harnessFlow/workflowCreationPermissionController.ts)
sends the entered employee ID as `botOwnerId`, the selected `botId`, and numeric
`canView`, `canExecute`, `canEdit` flags of `1`. The original signed-in user
remains the request's query `user_id` and explicit `X-User-Id` header on both
PUT and GET; the PUT also includes `X-Workflow-Management-CSRF: 1`. Editing the
employee ID does not impersonate that user, change workflow ownership or bypass
server-side edit authorization.
The dialog closes and navigates only after `{ ok: true }` and a readback matching
the exact employee/Bot pair with all three flags set. The existing GET can read
across environments: this confirms returned grant configuration, not a specific
physical database row or effective permission for every later action.

Creation and granting are separate writes, not an atomic transaction. If
creation is confirmed but granting or its readback fails, keep the original
workflow and grant target, freeze the form, and offer **重试授权**. Retry only the
same idempotent grant and readback, never creation or cloning. Unknown creation
outcomes retain the existing replay lock. Identity/space changes and unmount
abort local requests and reject late callbacks; they do not roll back writes
already accepted by the server. No step deploys or executes the workflow.

Source requirements and validation history:
[workflow-creation permissions spec](../../../docs/specs/2026-12-08-workflow-creation-permissions/spec.md).

## Generate a repair draft from diagnosis

In **问题与优化**, select one or more available pending suggestions from the
confirmed active deployment. The button that opens the selector does not
submit. The explicit confirmation calls `POST /workflow-repairs/reviewed-generation`
with the reviewed item IDs, their exact `selectionDigest` values, the current
target snapshot key, its exact configuration digest and a unique `requestId`. The browser never falls back to
legacy unreviewed generation. The server must advertise `reviewedGeneration`
and recheck edit permission, selected content and item state before freezing
the task against its server-owned baseline. A valid receipt opens the task
detail; it is not evidence that draft generation has finished. Historical-version details are read-only, and this
flow never applies suggestions, publishes, or starts a trial run.

If the create result is unknown, `GET /workflow-repairs/requests/lookup` checks
that exact `workflowId` and `requestId`. Only after a successful lookup returns
no revision may the user explicitly retry, and only if the original deployment
is still active. Retry keeps the original payload and request ID unchanged.
Neither an empty lookup nor a rejected retry settles the original submission.
A found task opens its detail. If the saved draft has not been dispatched or
the provider definitively rejected dispatch, an editor can explicitly retry
that existing revision. Uncertain dispatches cannot be retried from that page.
Pending requests survive workspace navigation in the same browser tab and are
isolated by identity, space and workflow. If the deployment changes, keep the
old request available for exact lookup and review new suggestions for the new
deployment separately. Known initial rejections retain the selection and
instructions for correction or refresh.

## Isolation and cancellation

Identity, space, workflow and request/snapshot changes must not reuse old
results. Abort outstanding reads/writes and ignore late responses; do not refresh
or navigate the new identity using an old completion. Prevent duplicate submits
while a request is active. Errors such as 403/409 retain user input for retry.

AI generation and modification use receipt-bound cancellation. Cancelling stops
local acceptance immediately; a cancellation acknowledgement does not prove an
upstream provider stopped. An aborted write is not proof of rollback. Unknown
write outcomes block blind replay and require reconciliation instead of a new
request that could overwrite or publish a different snapshot.

## Shared source and verification

Avernet owns shared pages, hooks, services and public tests. OCB consumes them
from its **`submodules/avernet`** frontend at its recorded public baseline, plus
OCB's enterprise shell/overlay. A separate older Avernet checkout is not a
replacement for that complete baseline. The integration owner transfers only
reviewed task deltas, preserving unrelated public and enterprise changes; never
replace whole source/test directories to make versions match.

Run from the public frontend with its own dependencies:

```bash
npm run typecheck
npm test -- --runInBand test/taskEscortParity
npm run check:open-core
```

OCB separately checks its public-test manifest and runs the relevant tests and
typecheck in the assembled tree. Add only existing, public-owned literal test
paths after comparing same-path internal assertions; retain retired entries
for stale-copy deletion. Assembly checks are not functional or live-API tests.

Delivery order: **merge the public changes into Avernet dev; merge the OCB
integration into OCB dev with the matching public input; verify the merged
pair; only then use `pr-internal.sh` to propose a TeamClaw PR and have that PR
reviewed/merged**. Do not publish directly from an old dirty development tree.
Historical deployment approval does not authorize a new delivery or runtime write.
This documentation/manifest work performed no online/PROD writes. Local fixtures,
unit tests and assembly checks do not establish live connectivity, production
permissions, deployment or successful production writes.
