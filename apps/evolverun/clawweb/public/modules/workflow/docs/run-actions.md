# Verified browser Run actions

Owner: ClawWeb workflow/analysis maintainers. This is the browser **Service API**;
signed plugin/internal callback contracts are unchanged. Hosts must opt into the
public guard and exact analysis-read adapter at their composition root. Public
standalone library availability is not evidence of enterprise integration or deployment.

## Principal, scope and transport

The host supplies a verified cookie or signed gateway **user** principal and an
exact configured browser-origin allowlist. Display identity headers, unsigned JWT
payloads, `Host`, query parameters and the client capabilities cache are not authority.
An invalid supplied gateway principal must not fall back to a cookie.

All actions first resolve the exact persisted `flow_id`, then the current Run-view
scope: a workflow-wide grant or an exact `origin_bot_id` Bot/owner pair (including
explicit owner wildcards). Permission/storage failures fail closed. Browser writes
require a single trusted `Origin`, `Content-Type: application/json` and
`X-Run-Action-CSRF: 1`. Origin checking precedes permissive CORS; authentication
precedes bounded JSON parsing and any task mutation or dispatch. Responses are
`Cache-Control: no-store`. HEAD follows the GET guard. Internal/plugin routes are
not matched by this middleware.

The native shared `fetchJson` delegates only these exact writes to
`web/api/run-action-write-headers.ts`: analyze, reset-analysis, auto-heal diagnose/run,
and single-run DELETE. It does not manufacture an Origin or principal, retry a
write, annotate callbacks, or change save/deploy/recovery authentication. Native
`useAutoHealSourceRun` also uses this same client. Empty reset requests and bodyless
JSON DELETE are supported; DELETE does not need a `{}` payload.

## Capabilities (metadata only)

`GET /api/runs/:flowId/action-capabilities` has no body/query. Success:

```json
{
  "flowId": "selected", "workflowId": "workflow", "canView": true,
  "canAnalyze": true, "canAutoHeal": true, "canAutoHealRun": false,
  "canRetry": true, "canRerun": true, "canDelete": false,
  "approvalPolicy": "assigned-only", "retryProtocol": "new-session-message",
  "reasons": { "delete": "ADMIN_REQUIRED", "autoHealRun": "USE_VERIFIED_RERUN" }
}
```

`retryProtocol` is `run-id | new-session-message | legacy-chat | null`.
False actions have reason keys `analyze`, `autoHeal`, `autoHealRun`, `retry`,
`rerun`, `delete` as applicable. `canAutoHeal` means diagnosis/candidate generation
only: the real enterprise adapter must be mounted, the actor must be an editor or
verified administrator, and status must be `failed`, `blocked` or `waiting`.
`canAnalyze` requires a currently eligible supported Bot. Recovery readiness reads
persisted provenance/commands only; it never prepares a request, resolves a sender
or contacts a provider. Readiness is not a reservation or delivery guarantee.
`canDelete` is verified administrator-only. Approval authority remains the existing
per-card `canAct`; neither administrator nor this metadata grants approval standing.

## Analysis

- `GET /api/evolve/runs/eligible-bots?workflowId=...` → `{bots:[{botId,botName,env,accessType,ownerId}]}`;
  the host guard verifies the actor/workflow before the existing directory handler.
- `POST /api/evolve/runs/:flowId/analyze`, body `{botId?,botEnv?,force?}` →
  `{ok:true,flowId,analysisId?,taskId?,stepId?,status,duplicate?,diagnosisCount?,suggestionCount?}`.
  The configured starter includes `flowId` on duplicate and newly created receipts.
  Eligible Bot authorization precedes duplicate disclosure/stale-task mutation.
- `POST /api/evolve/runs/:flowId/reset-analysis`, empty body or `{}` → `{ok:true,flowId,canceled}`.
- `GET /api/evolve/runs/:flowId/analysis-result[?analysisId=...]` → `{analysis:null}`
  or `{analysis:{analysisId,flowId,workflowId,status,evidenceStatus,requestedAtMs,completedAtMs,
  errorCode,facts,inferences,unknowns,diagnoses}}`. A missing explicit ID is 404.
- `GET /api/evolve/runs/:flowId/analysis-progress` → `{analysisId,status,taskId?,stepId?,progress}`;
  with no exact analysis it returns `{analysisId:null,status:null,progress:null}`.

The browser read adapter requires exact persisted analysis/run/workflow IDs, a
`single_run` scope containing **only** the selected Run, exact diagnosis scope and
exact cited evidence Run/workflow IDs. Collation aliases and `scope.flowIds.includes`
are not sufficient. Progress also requires exact task/step/config binding and the
original task owner/creator or a verified administrator. Shared-task metadata alone
is not Run access. Multi-run/internal analysis semantics are unchanged; those
results are deliberately not presented through a single-run browser endpoint.

## Recovery, approvals and delete

`POST /api/runs/:flowId/rerun` with `{}` retains the separate
`X-Run-Recovery-CSRF: 1` contract and verified administrator/original Bot owner plus
execute permission. Receipt: `{ok:true,flowId,requestId,messageId,sessionId,
newFlowId:null|string,outcome?:"sent"}`. Acceptance is not a new persisted Run.
See [run recovery](run-recovery.md) for retry and lifecycle semantics.

`GET /api/approval/search?workflowId=...&flowId=...&role=approver&limit=20[&cursor=...]`
retains the [approval contract](approval-consumption-contract.md) and assigned-only
card actions. This change neither broadens assignments nor supplies an admin bypass.

`DELETE /api/runs/:flowId`, **no body**, returns
`{deleted:true,details:{nodes,events,metrics,alerts}}`. It requires exact current Run
scope and verified admin status. Existing transactional audited-retry fences and
write-failure propagation remain in force; a managed Run can return 409.

Enterprise `/api/auto-heal/diagnose` and receipt polling use the existing diagnosis
service, not a public placeholder implementation; their host contract is documented
in the enterprise ClawWeb Run-actions page. No diagnosis automatically saves,
deploys or executes a candidate. Prefer the verified rerun endpoint for execution.

## Errors and integration

Guard errors are `{code}`: 400 invalid request/ID, 401 unauthenticated, 403
origin/CSRF/permission rejection, 404 unknown or inaccessible Run/receipt, 409
state conflict, 413 body too large, or 503 unavailable guard/storage/permission.
Provider submit failures are not safe retry signals. Preserve HTTP/abort metadata,
require explicit user confirmation for every mutation, and do not auto-retry an
ambiguous receipt. Every action rechecks authorization server-side.

## Focused verification

From `apps/evolverun/clawweb` (use the Node ABI matching installed SQLite):

```sh
node node_modules/typescript/bin/tsc -p public/shared/tsconfig.json --noEmit
node node_modules/typescript/bin/tsc -p public/modules/clawevolve/tsconfig.json --noEmit
node node_modules/typescript/bin/tsc -p public/modules/workflow/tsconfig.json --noEmit
(cd public/shared && node ../../node_modules/vitest/vitest.mjs run web/api/__tests__/run-action-write-headers.test.ts)
(cd public/modules/workflow && node ../../../node_modules/vitest/vitest.mjs run server/routes/__tests__/run-action-guard.test.ts server/routes/__tests__/admin-run-delete-fence.test.ts server/routes/__tests__/rerun-lifecycle-stage.test.ts server/routes/__tests__/auto-heal-run.test.ts web/api/__tests__/useAutoHealSourceRun.test.tsx)
(cd public/modules/clawevolve && node ../../../node_modules/vitest/vitest.mjs run server/routes/__tests__/exact-run-analysis-reads.test.ts server/repositories/__tests__/exact-run-analysis-repository.test.ts server/services/evolve/__tests__/run-analysis-dispatch-guard.test.ts server/routes/__tests__/evolve-analysis-progress.test.ts server/services/evolve/__tests__/run-analysis-timeout.test.ts)
```

## Bounded existing-file size exception (pending independent review)

`public/shared/web/api/client.ts` was already oversized (3,058 lines at this
baseline). This patch keeps **only an import and a delegation** there; all new
CSRF route-selection logic/tests live in the narrow helper/test above. An unrelated
whole-client refactor would expand the security patch's risk. Owner: **ClawWeb
shared-client maintainers**. Follow-up: split the client by API responsibility;
review due **2026-12-21**. This is a bounded review risk, not self-approved policy
relaxation. No size allowlist or CI threshold is added or widened by this patch.
