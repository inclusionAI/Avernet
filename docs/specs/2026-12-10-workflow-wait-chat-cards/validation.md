# Local validation evidence

Scope: [workflow wait chat card contract](spec.md). These results cover local
source behavior; they do not establish a deployed runtime or real approval vote.

## Workbench

In the enterprise assembled frontend tree:

```sh
./node_modules/.bin/jest --runInBand --runTestsByPath \
  test/domain/workflowWaitCards.test.ts \
  test/components/Workspace/workflowWaitCardMarkdown.test.tsx \
  test/components/WorkflowWaitCards/WorkflowWaitCard.test.tsx \
  test/services/workspace/workflowHumanCardBridge.test.ts \
  test/services/backendApi/workflowWaitCards/workflowApprovalClient.test.ts \
  test/services/backendApi/workflowWaitCards/workflowApprovalContract.test.ts \
  test/services/backendApi/workflowWaitCards/workflowApprovalTransport.test.ts \
  test/sidePanel/libraryCdnInjector.test.ts \
  test/services/backendApi/harnessFlowController.test.ts \
  test/services/backendApi/httpClient.test.ts \
  test/services/backendApi/httpClient.errorNotify.test.ts \
  test/components/Workspace/ChatMessageList.userCollapse.test.tsx \
  test/services/tasks/panel/registerTaskPanel.test.ts
```

**13 suites, 241 tests passed.** This includes real SDK Bubble/Markdown parsing
and inline mounting, dynamic command retention in both content and history text
blocks, identity mismatches, safe human preparation, real HTTP-client transport,
authoritative pending votes, reserved local CDN namespace behavior, reject-action
required-field validation and section caption/value preservation. The host uses
`min(48rem, 100%)` for SDK Bubble width: SDK treats an assistant maxWidth as a
fixed width, so an unbounded 48rem value overflowed narrow chat viewports.

The enterprise public-test assembly regression script passed and the final
assembled files were refreshed from shared source. No dependency or lockfile
change was required. Validation used the available local SDK version
`0.0.90011838971-dev.6`; it does not certify a different installed SDK version.

Strict TypeScript root-file checks reported **0 diagnostics across 29 scoped
files**. There were 56 out-of-scope transitive diagnostics. The normal full-project
`tsc --noEmit` remains blocked by missing generated `src/.umi/tsconfig.json` and
existing dependency/project diagnostics. No CI gate was weakened, no generated
configuration was committed, and full frontend CI/build is not claimed.

## ClawMind

```sh
node --import tsx --test \
  tests/workflow-wait-card.test.ts \
  tests/controller-workflow-wait-card.test.ts
./node_modules/.bin/tsc --noEmit -p tsconfig.json
```

The 19 new runtime regressions pass, including post-CAS binding, failed CAS
non-delivery, per-flow ordering, custom command facades, text/TC/native fallbacks,
size limits, disabled cards, parallel and secondary human waits, and distinct
idempotency keys for repeated approval rounds using the persisted approval ID. The author also
ran an expanded relevant regression set: **313 passed, no skips**. Normal
ClawMind typechecking passed.

Known unrelated baseline limits: the existing inject-queue test assumes capacity
8 while the implementation defaults to 20; default Node discovery also includes
generated dist tests using a different test runner. Neither test nor queue
configuration was changed to mask these conditions.

## Browser verification

An isolated fixture built the real React card components, SDK Bubble/Markdown,
and semantic styles, with only transport/identity/input/clipboard mocked. The
host Bubble width setting came from the actual message-presentation source.
Desktop (1440px), narrow (390px), dark mode, preparation/copy fallbacks, formal
approval results, pending countersign, read failures, binding mismatches and
invalid-card fallback were exercised: **20/20 passed**. Source hashes were stable;
there were no browser exceptions or external request attempts.

The SDK's standard 400px vertical inline-card viewport remains scrollable; tests
verified that action buttons are reachable and unobscured. Original dynamic
hints remain outside that viewport, once and after each card. Screenshots and
traces are local fixture evidence, not screenshots of a deployed environment.

## Review and release boundary

Protocol/API and runtime/UI implementation completed separate read-only review.
The three identified correctness findings (approval-round delivery keys, reject
validation defaults and section values hidden by labels) were fixed and
independently re-reviewed with no outstanding scoped findings.
No live workflow approval, production mutation, PR, merge or deployment is part
of this local validation. Existing large dirty working trees were preserved;
only task-owned additions and narrow connection edits belong to this feature.
The existing oversized ClawMind controller was not expanded with card-rendering
logic: new behavior lives in the small helper, with narrow caller rewiring. Its
pre-existing file-size violation remains a separate cleanup boundary.


## Fresh-dev publication validation and Bot Workshop parity

The task-only frontend patch was reapplied to authoritative public `dev` at
`3d3e346b9de56900e714807ab0989593faeb562c`, without importing the original
workspace's unrelated changes. The current workflow-run projection and Markdown
wrapper remain in place. The reserved namespace regression now uses that wrapper
and the current owner-aware CDN registration contract.

The fresh branch's frontend guardrails required the documented
Component → Hook → Service → API Controller boundary. Approval response types
are now domain projections; a workspace service binds formal reads and votes to
approval ID, flow ID and node ID before the hook exposes data or submits a vote.
Six service conformance tests cover the valid record, all three binding
mismatches, propagated read/write failures and authoritative pending responses.
No CI rule or allowlist was weakened.

`npm run setup` succeeded in this isolated branch and generated ignored Umi
configuration. Consequently the earlier missing-configuration and scoped-only
TypeScript limitations above **do not apply to this publication tree**:

- `npm run check:open-core`: passed.
- `npm run ci:guardrails`: passed.
- Full-project `npm run typecheck`: passed.
- Full-project `npm run lint`: passed after restructuring test fixtures and
  conditional assertions, without rule suppressions.
- Focused feature and surrounding integration selection: **22 suites / 335
  tests passed**, including all **23 Bot Workshop real-SDK regression cases**.
- The complete `npm run ci` finished successfully: guardrails, full-project
  TypeScript, full-project lint, **1064/1064 test suites and 10573/10573 tests**,
  and the Umi/Webpack production build all passed. The separate Open Core
  boundary check also passed. Generated Umi configuration and build outputs
  remain ignored and are not part of the commit.
- These are local results using the available installed SDK and dependencies;
  they do not certify a clean public dependency installation or deployed host.

Bot Workshop coverage renders the production `DebugAssistantMessage`, SDK
Bubble/AixUI parser, global production registration and the same `WorkflowWaitCard`
used by workspace chat. Cases cover approval/human content, live blocks, mapped
persisted history, incomplete streamed JSON, subsequent hint chunks, malformed
payload fallback and every dynamic hint line appearing once after the card.
Action cases cover explicit approval votes, human validation and safe
prepare/copy/manual-copy paths. The online debug panel retains its disabled
composer; cards do not automatically send messages or hijack its input reference.
No second Bot Workshop card implementation was necessary.

Independent publication review found no scoped blockers in frontend/runtime
adaptation. The runtime was separately applied to its current `master`; an
independent 11-file regression selection passed **270/270**, and normal
TypeScript checking passed. A broader selection passed 283/284, with the sole
failure in the unchanged queue-capacity assumption described above; both its
source and test were compared to the base revision.

The enterprise ownership change registers ten public test/helper paths and
leaves the existing public gitlink untouched. It is not host integration or a
deployed release. Source merge, public-mirror availability, the subsequent host
gitlink update and the approved deployment-assembly PR remain separate steps.
The local SDK version caveat above still applies. Authenticated live gateway
voting, non-approver rejection, pending countersign and both deployed conversation
surfaces require release acceptance; local fixture tests do not certify them.
