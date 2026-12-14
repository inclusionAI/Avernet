# Task Escort chat entry and standalone demo

## Production chat entry

The chat header has a **任务护航** action immediately after **资源管理** and before
**副屏**. It opens a right-side, non-modal drawer: the conversation stays on
screen and its URL is not replaced. The drawer retains close and expand/restore
controls and participates in the existing header-panel/resource/SDK-side-pane
exclusion rules.

The drawer renders the same [TaskEscortPage](../src/pages/TaskEscort/index.tsx)
as the standalone `/evolution-factory/task-escort` route. It does not render the
fixture-based `TaskEscortDemoPanel`, copy the product page, or mount a second
global AppShell.
Only the task-escort content area is shared; the outer product navigation stays
with the host page.

The global sidebar and the chat header action both open the bare
`/evolution-factory/task-escort` route in their respective histories. Both hosts
use the same identity-bound workflow reader and default entry rules:

- If the accessible workflow list loads successfully and is nonempty, **工作区**
  opens on **运行概览**. Without an explicit workflow selection, the page uses
  the first accessible workflow.
- If the list loads successfully and is empty, **产品导航** shows the product
  introduction and offers the real workflow-creation dialog, not synthetic
  metrics or an example workflow.
- Pending identity/list reads, denied or malformed responses, and invalid explicit
  workflow selections retain their loading/error states. They are not treated as
  evidence that the user has no workflows.
- A chat Bot name is contextual presentation only. It does not authorize workflow
  access or select a workflow on behalf of the current user.

## Bot Workshop debug chat entry

Bot management's debug-chat toolbar uses the same **任务护航** shield action and
`TaskEscortPanel` as the conversation header. The existing historical-session
selector remains available. The shared drawer keeps its expand/restore, close,
Escape, focus-return and unsaved-editor leave-guard behavior; it does not replace
the Bot editor URL or copy the standalone page.

The header shield and workflow-run cards share one drawer, memory history, open
state and editor leave guard. The shield reflects that drawer's state: it closes
an open run drawer through the guard, and opens the default dashboard entry when
closed. Cards navigate to their exact run through the same guard, including when
the drawer is already open. On wide debug panes the shared drawer reserves chat
space. Closing returns focus to the committed card entry, or to the shield after
opening from the header.

Changing the authenticated viewer, Bot, owner, runtime stage or selected debug
session closes the drawer and resets its isolated navigation. Leaving an
established space also resets it, even when returning to that same space; the
first successful space resolution after an initialization failure retains an
already requested exact-run route. The Bot name is
presentation context only; workflow access still uses the shared authorized
reader and is not inferred from Bot management permission.

## Open a specific run from a message

A supported assistant [workflow-run reference](../src/components/Workspace/WorkflowRunCard/README.md)
opens the same drawer at that exact workflow and run. The card shows the run's
current status, completed-node count and horizontal node timeline. The optional
run-bound snapshot supplies names for nodes without an execution record; absent
metrics stay unknown. A command echo or rejected launch is not a run receipt.
The detail view and the card read through the same authorized run reader. A
second click on **查看详情** keeps the drawer open; closing returns to the chat
without changing the browser location. Older text receipts and node-result
cards do not identify a formal run and are not upgraded by guessing an ID.

## Product introduction and current page shell

An explicit `productNavigation=1` opens the introduction even when the authorized
workflow list is nonempty. Neither the global sidebar nor the chat header action
adds this marker by default. Other marker values do not force the introduction.
The override applies only after successful identity and workflow-list reads; it
never suppresses loading, authorization, malformed-list or explicit-selection
errors, and it never creates a synthetic empty state.

Both hosts retain the current [WorkspaceHeader](../src/pages/TaskEscort/WorkspaceHeader.tsx)
and its **产品导航 / 工作区** switch, rather than restoring an older shell. The
introduction keeps the page title and description but does not mount the workflow
picker/context metadata, workspace tabs, dashboard or leaf readers. The workspace
retains its real-workflow context bar and horizontal tabs, with no second sidebar.
See the [shell alignment contract](task-escort-ui-alignment-20261126.md).

Opening product navigation preserves the underlying workspace target. Returning
to **工作区** removes the marker and retains the selected view, workflow, remaining
query parameters and hash; without an existing workspace target it enters runs.
The **工作区** option is unavailable when no workflow exists. A successfully
loaded empty list instead offers the real workflow-creation dialog; confirmed creation opens
the actual new workflow in the editor, not a sample workflow or an automatic
publish/deploy action.

## Navigation boundary

The standalone page uses the application history. The drawer provides an isolated
in-memory history initialized at `/evolution-factory/task-escort`; both histories
are consumed through the same
[task-escort navigation context](../src/contexts/TaskEscortNavigationContext.tsx).
Page switches, workflow selection, creation navigation, filters, and editor leave guards must
use the selected history. Drawer navigation must not copy or mutate the chat's
Bot/session query parameters or hash.

Closing the drawer or switching to another header panel goes through the embedded
editor's leave guard. Cancelling preserves the current draft; confirming discard
permits the drawer content to unmount. Bot/session changes intentionally reset
the drawer and its isolated navigation state. Switching from a dirty editor to
product navigation also uses the selected history's existing leave guard.

The shared context and drawer use `history` directly for its types and in-memory
history factory. Declare the exact direct dependency `history: "5.3.0"` in both
`package.json` and the lockfile root; the existing locked package version and
resolution remain unchanged.

## Isolated presentation demo

The existing `/demo/task-escort` route remains an authentication-free sandbox for
reviewing fixture interactions. Its `TaskEscortDemoPanel` is **not** the production
chat drawer and is not a source of real workflow evidence.

In that sandbox:

- All Bots, messages, workflow metrics, runs, and nodes are fixtures.
- Workflow selection, run filters, risk navigation, and editor changes affect
  local demo state only.
- Saving an **演示草稿** does not persist to a server or deploy a workflow.
- The simulated `canView` filter is not production authorization.
- The read-only composer does not send messages.

Do not remove the demo labels or use its content as a fallback for failed live
requests. Enterprise branding and deployment configuration belong to their host;
no private endpoints are required by the shared production UI.

## Validation scope

After dependency installation and app setup, run from this app directory:

```bash
npm run check:open-core
npm run ci:guardrails
npm test -- --runInBand \
  test/pages/Workspace/Chat/TaskEscortEntry.test.tsx \
  test/components/BotWorkshop/DebugChatPanel.taskEscort.test.tsx \
  test/components/BotWorkshop/DebugChatPanel.workflowRun.test.tsx \
  test/components/BotWorkshop/DebugChatPanel.header.test.tsx \
  test/components/Workspace/TaskEscortPanel.test.tsx \
  test/taskEscortParity/workspaceContext.test.tsx \
  test/taskEscortWorkspace/page.test.tsx \
  test/taskEscortWorkspace/introduction.test.tsx \
  test/taskEscortWorkspace/embeddedNavigation.test.tsx \
  test/taskEscortWorkspace/editorNavigation.test.tsx
```

Keep fixture-only demo regressions separate:

```bash
npm test -- --runInBand \
  test/components/Workspace/TaskEscortDemo.test.tsx \
  test/components/Workspace/TaskEscortWorkflowSwitch.test.tsx
```

The production entry/panel suites cover drawer wiring, keyboard close, expansion,
focus restoration, and independence from the chat URL. The shared workspace/context
and embedded-navigation suites cover empty/nonempty entry behavior, authorized
selection, isolated routing, and editor leave guards. Keep the isolated demo
component suites as separate regressions; passing those suites is not evidence of
backend integration or production authorization.

These are validation commands and coverage boundaries, not a claim that a run
passed. Unit/component results do not establish full-app typecheck/build success,
browser visual parity, host-overlay assembly, deployment or live-backend behavior.
