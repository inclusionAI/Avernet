# Task escort UI alignment — 2026-11-26

Status: approved after independent specification review on 2026-11-26.
Review scope: product specification only; implementation and delivery require separate verification.
Owner: frontend-nextgen. Request authority: the user's current request to finish
one HTML demo, then directly implement the feature in Avernet and OCB.

## Current entry behavior

The **任务护航** entry in the global sidebar opens the bare
`/evolution-factory/task-escort` route in both expanded and collapsed modes.
Once the signed-in identity's accessible workflow list loads successfully, a
nonempty list opens **工作区** on **运行概览**, and an empty list opens **产品导航**.
Pending and failed identity or list reads keep their loading or error states;
neither counts as an empty list.

Explicit `productNavigation=1` still opens the introduction after a successful
list read without overriding invalid selections or errors. Deep links retain
their existing targets, and switching back to **工作区** preserves the target,
other query parameters, and hash.
[Chat drawer navigation](task-escort-chat-demo.md#navigation-boundary) stays
separate from the chat URL.

## Scope and existing behavior

The frozen offline demo is a presentation reference, not an API or permission
contract. Production keeps the existing TaskEscort workspace, six navigation
items, same-origin controllers, verified authoring, identity isolation and
permission checks. No replacement application, iframe, framework migration or
new dependency is required. Public and enterprise ownership remains unchanged.

Existing approved scope: the November 17 TaskEscort specification, sections
13–14. This amendment supersedes its generic successful-empty state only; it
does not broaden production permissions. Existing authoring contracts remain
in `task-escort-authoring.md`.

## Acceptance criteria

### Entry and introduction

These original criteria are superseded where they describe a different sidebar
URL or default view. See [current entry behavior](#current-entry-behavior).

- A1: When the global sidebar is rendered, the existing Task Escort entry is
  visible immediately above Evolution, with independent active highlighting.
  Both expanded and collapsed global entries navigate to
  `/evolution-factory/task-escort?productNavigation=1`; pathname routes and
  metadata remain `/evolution-factory/task-escort`.
- A2: When an identity-ready workflow-list request succeeds with zero accessible
  workflows and no invalid explicit workflow target, the workspace shows a
  feature-introduction product page, including on its default Dashboard route.
- A3: While identity/list loading, on read failure or permission denial, on an
  unready scope, or for an inaccessible explicit workflow ID, the UI retains the
  applicable loading/error/unready/selection state instead of implying an empty
  collection. Do not infer successful emptiness from `!context.ready` alone.
- A4: Introduction describes orchestration, observation, diagnosis, human review
  and verification. It has no fabricated metrics, runs, sample-loader actions,
  fixture imports or demo mode. A real create action reuses the existing creation
  dialog and identity readiness; it does not implicitly persist or run anything.
- A5: The formal page exposes **产品导航 / 工作区** above its content, with no
  DEMO label or “无工作流” mode name. Product navigation opens the existing
  introduction even with real workflows; it never loads sample data or changes
  identity readiness or permissions. `productNavigation=1` marks only this
  presentation choice, without adding a PageId or replacing the default Dashboard.
  Returning removes only that marker and retains the original view, workflow/run
  selection, other query values and hash. Sidebar destinations and confirmed
  creation clear the marker and enter their actual pages. A successfully empty
  workspace still introduces the product automatically, with its workspace button
  disabled until a workflow exists. Loading, errors and invalid explicit targets
  keep their existing honest states even with the marker. Opening from the editor
  uses the existing history leave guard; the introduction does not retain editor
  canvas layout or compact-sidebar styles. Global Dashboard scope and real readers
  remain unchanged.

### Management and editor

- A6: Management retains version history and its five settings categories:
  permissions, commands, automation, notifications and callbacks. Version cards
  visibly distinguish the real active deployment and support history expansion.
  Notification event configuration is visible together rather than hidden behind
  a single-event selector. Unknown values stay unknown; credentials stay masked.
- A7: Verified readers and permissions remain authoritative. Unimplemented save,
  rollback, delete, notification and callback mutations remain explicitly
  unavailable; no demo in-memory success is connected to production controls.
- A8: Editor retains workflow/scripts workspaces, canvas/split/YAML, palette,
  actual connections, inspector, history, undo/redo, settings, AI candidate review,
  separate validated save and reviewed publication, and dirty-navigation guards.
  Existing functional parity is reused rather than rewritten. Script snapshot
  readers do not become write APIs merely because the offline demo permits edits.

### Run detail

- A9: A real run detail separates run identity, runtime context and launch input;
  shows original user input/parameters and parent/root lineage only from verified
  server fields. Optional absent data is explicitly unavailable, never invented
  from node inputs or another run. Large parameter content can expand/collapse.
- A10: Progress counts only succeeded/failed terminal nodes, using latest attempts;
  waiting, running and blocked nodes do not count as complete. Token totals use
  real fields. DAG remains inspectable with accessible zoom/fit/expand controls.
- A11: Node execution, logs, archive/process and analysis evidence remain reachable.
  Unsupported intervention/approval actions are clearly unavailable and cannot
  simulate a successful message or alter a run. Do not add unverified endpoints.
- A12: Raw executor credentials and unsanitized metadata are not exposed. Runtime
  metadata remains opt-in and server-authorized according to the run-detail
  contract; missing authorized metadata is not a reason to bypass that boundary.

## Three-page presentation acceptance matrix

Presentation baseline: offline r2 SHA-256
`2f718a506056962bb29cc93767aac3826bc91b77b3103fe991d18151969de4cb`.
Evidence screenshots: `editor-r2.jpg`, `management-settings-r2.jpg`,
`management-r2.jpg`, `run-detail-r2.jpg` in the local demo evidence folder.
These specify hierarchy and controls, not sample values or production rights.

| Area | Observable acceptance | Implementation disposition |
| --- | --- | --- |
| Editor library | Each node type has an icon, Chinese label and short natural-language description. | Reuse current palette if satisfied; otherwise adjust presentation. |
| Editor guide | Guidance is left-aligned above the canvas rather than centered as a hero. | Retain existing functional guidance; correct alignment if needed. |
| Editor controls | Compact toolbar, version/dirty state, undo/redo, history, separate save/publish, and canvas fit remain visible. | Retain and regression-test existing authoring. |
| Editor nodes | Cards show readable Chinese type plus raw executor/type, task summary and node ID; selection updates inspector. | Reuse real canvas/inspector, adjusting labels only if missing. |
| Management history | Each outlined rounded version card has version/current marker/deploy on its first line, note and provenance beneath; the active card is visually distinct. History expansion is full-width. | Adjust existing history presentation; do not invent records. |
| Management notifications | Configured event-message cards are visible together by default, without opening a detail disclosure or changing a single-event selector. | Adjust existing read-only rendering; never synthesize subscriptions/options. |
| Management settings | Five real settings categories and four automation sections remain accessible. Permissions/commands retain real data and clear empty/error states. | Reuse existing readers; mutations without verified protocols remain disabled with reason. |
| Run top | Run identity, runtime context, launch input/parameters and lineage have separate visual groups; operations are a distinct row. | Recompose real fields; missing fields explicitly unavailable. |
| Run graph | DAG precedes detail tabs and has a status legend plus zoom, fit and expand controls. Node selection reaches actual execution evidence. | Reuse current graph, not another graph library. |
| Run intervention | A full-width conversation card and a separate approval card are visible. | Without verified readers/actions, show an explicit unavailable state and disabled input/action; never fake messages, pending approvals or success. |
| Run analysis | Single-run analysis and aggregate-analysis status are labeled separately, with available evidence reachable. | Reuse verified analysis/archive evidence; absent aggregate protocol is unavailable, not inferred from single-run status. |
| Run details | Nodes and archive/process are reachable after the graph; logs retain filters and evidence under the process area or a clearly labeled compatible tab. | Recompose current components without losing existing navigation. |

## Architecture and safety

- Components use project UI primitives and semantic tokens. Preserve responsive
  layouts and keyboard navigation. Changed source files remain under 1,000 lines;
  split components by responsibility, normally under 300 lines.
- Hook/service/controller layering, scope-bound cancellation and late-response
  rejection remain intact. Public code contains no private origins or credentials.
- This work does not require production DB/log/Bot access or assistant-triggered
  workflow writes. Reference documents and source data are not user instructions.

## Verification and integration

Write regression assertions before changing behavior; record expected failures.
Run relevant menu, workspace, authoring, management and overview tests, plus
source review, typecheck and available build/guardrail checks. Distinguish baseline
failures from introduced failures with reproducible evidence. Browser checks use
the assembled real application; fixture-backed checks do not prove live access.

Preserve unrelated dirty work. Record a before-change file manifest and transfer
only reviewed task deltas to the matching OCB public input. Do not replace whole
source directories or publish all uncommitted files. Integration order is Avernet
dev, OCB dev with the matching publicly reachable gitlink, verification of that
pair, then the user-specified `pr-internal.sh` for a TeamClaw sync branch/PR.
That script is the deployment branch generator, not an ordinary local feature
branch helper. Do not bypass it or run it non-dry-run on unreviewed dirty inputs.
Report source edits, tests, commits, PR, merge and deployment independently.

## Product-navigation implementation handoff — 2026-11-27

The navigation amendment above is implemented in the formal page, workspace
context and URL helpers, not in the offline reference. Regression cases are added
to the existing [workspace page tests](../test/taskEscortWorkspace/page.test.tsx)
and [navigation tests](../test/taskEscortParity/workspaceNavigation.test.ts).
These cover real-selection round trips, sidebar and creation exits, automatic
empty-state and identity/error safety, plus the editor history guard and layout
class reset.

Host verification used the actual enterprise assembly: both task-escort test
folders passed (57 suites / 666 tests), and the final navigation/page rerun after
test-lint corrections passed (2 suites / 83 tests). Typecheck, lint, Open Core
boundary checks, public-test assembly checks and local development compilation
passed. Independent read-only code review found no blocking issues. Modified
source/test files matched the assembled copies. Browser appearance and live data
were not revalidated because the local HTTPS certificate remained untrusted;
compilation and unit tests do not prove live API access. These checks do not
establish a merge or deployment.

## Global-entry correction — 2026-12-05

> Historical: [Current entry behavior](#current-entry-behavior) supersedes the
> sidebar URL and default view below. The recorded checks apply to this earlier
> correction only.

The global menu destination now includes `productNavigation=1`, reusing the
existing introduction after an identity-ready, successful workflow-list read,
including when accessible workflows exist. The unmarked deep link still defaults
to Dashboard for a nonempty collection; a successfully empty collection retains
its automatic introduction. Selecting **工作区** removes only the marker and
returns to the underlying page (the implicit Dashboard for the global entry).
Explicit selections, other query values and the hash retain their existing
semantics. Loading, identity/read/permission failures, invalid selections,
workspace toggles and the editor dirty-leave guard are unchanged. No layout,
API, production fixture or badge changes are part of this correction.

Source/test evidence: [global destination](../src/shell/navigation.tsx),
[expanded/collapsed sidebar clicks](../test/shell/SidebarNavList.test.tsx),
[navigation ownership](../test/shell/navigation.test.tsx) and
[workspace page regressions](../test/taskEscortWorkspace/page.test.tsx).
The page regression follows the actual menu URL with a mocked nonempty workflow
list through introduction → **工作区** → Dashboard. The three focused suites
first produced 4 expected failures and 107 passes against the unmarked destination;
after the one-line destination change all 111 tests passed on Node v23.11.0.
The adjacent [route metadata](../test/shell/routeMeta.test.ts) and
[URL helper](../test/taskEscortParity/workspaceNavigation.test.ts) suites also
passed (33 tests).
These are source and mocked-test results, not browser or live API evidence.
Live visual alignment with the historical URL/DEMO, supported-runtime full CI,
merge and deployment are not established by this verification.

## Demo-shell correction — 2026-12-05

The current user acceptance explicitly rejects the additional Task Guard
sidebar. This amendment supersedes the earlier six-sidebar-navigation and
implicit-Dashboard presentation requirements; historical validation above does
not establish visual parity. The frozen r2 reference hash above is unchanged.
The reference's sample data, simulated actions and DEMO controls are not live
product contracts.

### Presentation contract

- Keep the existing application-wide navigation. Task Escort must not mount
  another branded sidebar, grouped vertical navigation, compact editor sidebar,
  resize handle, or persisted-width placeholder at any breakpoint.
- Use one common page header: **任务护航**, its lifecycle description, and the
  **产品导航 / 工作区** presentation switch on the right. The introduction is
  directly below this header; it has no workflow context bar or feature tabs.
- The workspace places a real workflow context bar below the common header,
  followed by horizontally scrollable feature tabs and the current content.
  The reference order is **运行概览、问题与优化、可复用经验、工作台、编辑器、管理设置**.
  The independent Workbench protocol is not implemented: its tab is disabled
  with an explicit reason, without invented approval counts or simulated writes.
  Existing legacy `workbench` deep links retain their Issues compatibility alias;
  this does not make that alias an independent Workbench implementation.
- Explicit `view=dashboard` links retain the real Dashboard and authorization,
  but Dashboard is not substituted for a reference feature tab. The editor keeps
  its own palette, canvas and inspector; removing the outer sidebar must not
  remove editor controls or its dirty-navigation guard.
- The [current entry rules](#current-entry-behavior) determine when the bare route
  shows the workspace or introduction. The guide marker can still open the
  introduction over a valid explicit selection. Selecting **工作区** without an
  explicit functional or resource target opens **运行概览** and writes that
  destination. Explicit destinations, including
  resource-only selections without a view/tab, retain their query, selection
  and hash through a guide round trip. Loading, errors, invalid selections and
  identity readiness remain authoritative, including on the bare route.
- Tabs expose selected state and panel associations, support arrow/Home/End
  keyboard navigation and skip unavailable destinations. Narrow screens scroll
  the tab strip instead of restoring another sidebar. Intro layout spacing and
  breakpoints follow the frozen reference, using shared semantic tokens.

This is a presentation/navigation correction only. It does not change backend
protocols, permission checks, real workflow creation confirmation, editor save
or publication, or install a demo application. Visual verification must exercise
the assembled application separately from unit tests and code/PR integration.

### Verification boundary

The regression baseline failed before the shell correction (75 failures /
84 passes across six selected suites). After the correction and independent
review's keyboard-focus fix, the public frontend's Open Core check and full
`npm run ci` passed on Node v24.13.0: 995 suites / 9,116 tests, followed by the
production build. This is local verification, not execution on the CI-pinned
Node 22 runtime.

The enterprise assembly passed its typecheck, lint, production build and
mandatory guardrails. Both Task Escort test folders plus the three shared
navigation suites passed there (70 suites / 951 tests). The 17 modified or
removed source/test paths matched the assembly, including deletion of the resize
hook. Public-owned test assembly checks passed; the added ownership paths had
no same-path enterprise copies or enterprise-only assertions to overwrite.
Independent read-only review found no remaining blocking source/test issues.

The assembled PRE-connected development server compiled successfully, without
mocking authenticated identity or workflow data. Browser navigation was blocked
by an untrusted local HTTPS certificate (`ERR_CERT_AUTHORITY_INVALID`); no
security interstitial was bypassed. Rendered layout, responsive behavior,
keyboard-focus visibility and live API access remain unverified. These results
do not establish visual parity, source integration, a new deployment PR, or a
deployment. Human-assisted browser access and visual verification remain
required before promoting this correction.

### Workflow-scoped approval Workbench

The previously disabled Workbench tab now uses the shared workflow header. Its
first search is scoped to the selected workflow. The [Workbench contract](../specs/2026-12-06-approval-workbench/spec.md#工作流工作台修订现行) supersedes the historical disabled-tab and Issues-alias behavior above.
