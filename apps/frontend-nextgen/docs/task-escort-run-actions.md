# Task escort run actions

Scope: the real run list and run summary in the shared TaskEscort workspace.
This document describes source behavior, not a deployment or an authorization
for operating on live runs. Node execution controls remain a separate contract.

## Responsibility and caller chain

The overview page owns a single action coordinator shared by rows and run
summaries. Opening an action dialog only reads permissions, eligible targets,
results or cards. Explicit confirmation dispatches a mutation:

`OverviewPage → useRunActions → runActionsService → runActionsController → backendRequest`

The controller uses same-origin `/openapi/v1/harnessflow/api`, explicit viewer
identity, URL-encoded resource IDs and no transient mutation retry. The host
verifies the actual principal; a browser identity header is not authentication.
The service checks the response against the selected workflow/run and validates
operation-specific receipts. Capability metadata controls availability, but the
server must reauthorize every mutation against the exact persisted run.

## Service API consumed by the browser

All paths below are relative to the same-origin prefix. Permissions and receipts
are not interchangeable between operations.

| Action | Calls and success semantics |
| --- | --- |
| Capability read | `GET /runs/:flowId/action-capabilities`; absence or an error fails closed. Never infer admin or write access from a successful run read. |
| Analysis | Explicit `POST /evolve/runs/:flowId/analyze`, then `GET /analysis-result` and `/analysis-progress` beneath the same run. Acknowledgement is not a completed analysis. Polling or refresh never submits another analysis. |
| Full rerun | Explicit `POST /runs/:flowId/rerun` with `{}` and `X-Run-Recovery-CSRF: 1`. Server uses persisted launch provenance and original Bot. A message/session receipt means accepted delivery, not a new Run ID or completed execution. |
| Auto-heal diagnosis | Explicit `POST /auto-heal/diagnose` with the source `flowId` and optional prompt, then `GET /auto-heal/diagnoses/:diagnosisId`. This is the actual diagnosis protocol, not an alias for analysis or execution. |
| Approval | `GET /approval/search` with both `workflowId` and `flowId`, then the existing `/approval/workbench/:id` read/resolve protocol. Only an assigned approver with current `canAct: true` can decide; admin standing alone grants no vote. |
| Delete | Explicit `DELETE /runs/:flowId`. Require the deletion receipt before reporting success. The host restricts this to verified administrators. This deletes the run's selected database records; it is not engine cancellation or a promise to erase all archived history. |

Analysis, diagnosis and deletion use the host's strict browser action guard:
trusted Origin, JSON content type and `X-Run-Action-CSRF: 1` for mutations.
The DELETE carries no body. Signed internal/plugin protocols are not substituted
for these browser routes. Hosts without the required capability must report it
unavailable rather than fall back to a legacy write or a different identity.

## Diagnose, review, edit, save, publish

A diagnosis can produce an error chain, suggestions, diff and complete candidate
YAML. These remain untrusted suggestions rendered as text, not executable HTML.
The run dialog explicitly reviews the candidate before handing off only the
source Run and diagnosis receipt IDs to the editor. No YAML goes into the URL.

The editor re-reads the scoped diagnosis under its current identity. It requires
edit permission, validates the complete YAML through the existing authoring
service and rejects a different workflow ID or version. The user compares the
current draft and complete candidate, acknowledges replacing the unsaved draft,
and explicitly applies it. A changed draft invalidates earlier validation.
Applying changes only the local canvas/YAML; saving and publishing retain the
[existing baseline-bound authoring protocol](task-escort-authoring.md).
No automatic save, deployment or workflow execution follows a diagnosis.
An expired or unauthorized receipt cannot be reconstructed from a local sample.
Changing workflows clears the repair handoff IDs.

## Concurrency and failure behavior

- A synchronous shared-memory latch survives coordinator unmount/remount and
  prevents same-tick double submission and overlapping mutations for the same
  Run. Attempts are isolated by viewer, space, workflow, Run and action; another
  identity or scope must not inherit an attempt's messages or lock.
- Immediately before the actual mutation call, the service checks the
  coordinator's captured scope/selection generation. A capability preflight
  returning after scope invalidation or unmount dispatches no mutation, including
  an A → B → A transition. This guard does not retract a command already sent.
  Dialog/result reads are aborted and late results ignored when their scope
  changes; old completions must not toast, refresh or navigate a new scope.
- At the write boundary, the browser stores only an `unknown` outcome marker in
  `sessionStorage`, replacing it with `accepted` after a verified receipt. A
  pending read-only preflight does not create a persisted uncertain-write lock.
  No receipts, errors, diagnosis results or YAML are stored there. Reload
  restores the scoped marker as a lock requiring explicit reconciliation, never
  as a command to replay. Neither a read refresh nor a timeout clears that lock.
- If session storage is unavailable or a write to it fails, the shared-memory
  latch still survives coordinator remounts in the current page, but cannot
  guarantee recovery after a full page reload. The action message exposes this
  limitation and asks the user to check server records before repeating an
  operation. These are browser UI guards, not backend idempotency guarantees.
- A failed capability preflight is definitely not dispatched: it makes zero
  mutation calls, including on network/503 failures. It remains failed closed
  until the user explicitly retries; there is no automatic retry. A definite
  mutation rejection also permits explicit retry. In contrast, post-dispatch
  network/timeout/5xx failures or invalid write receipts are uncertain outcomes,
  not permission to retry. Their lock survives coordinator remounts and, when
  session storage is available, reloads; the user must reconcile the outcome.
  Closing a dialog stops its reads, not a command already accepted upstream.
- A successful write followed by failed refresh remains a submitted operation;
  it must not be presented as a failed write or blindly replayed. Acceptance is
  not completed analysis, repair, execution or proof of a new persisted Run.
- After deletion, refresh affected reads and leave the deleted run detail.
  Approval resolution reuses existing conflict handling and refreshes the cards
  and run data, rather than implementing a second voting chain.

## Ownership and verification

Avernet owns the shared domain, transport adapter, service, hooks, pages and
public regression tests. Enterprise principal verification and gateway assembly
belong to the host. Review changed permission/receipt contracts in both source
repositories; do not copy internal evidence into this public document.

Run the relevant `test/taskEscortParity` and approval suites, typecheck,
guardrails, Open Core checks and build. OCB separately declares new public tests
in its explicit assembly manifest and validates the assembled frontend.
Unit/contract tests with isolated dependencies do not prove that the live UI has
been deployed or authorize running destructive canaries against production.
