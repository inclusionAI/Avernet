# Chat workflow-run references

## Provided and consumed boundaries

The standard conversation (`ChatMessageList`) and the Bot Workshop debug
conversation (`DebugChatPanel`) project **assistant text blocks only** into
read-only cards. Neither writes SDK messages. `domain/workflowRunCard.ts` exports the frontend
`WorkflowRunReference { workflowId, runId }` and normalizes this exact v1 wire:

```text
<AixUI component="workflow.WorkflowRunCard">{"schemaVersion":1,"kind":"workflow-run","workflowId":"workflow-id","flowId":"flow-id"}</AixUI>
```

Only complete tags with the exact component/attribute and supported JSON schema
are references. IDs come from JSON parsing, not HTML entity decoding. Producers
must JSON-escape `<` (for example `\u003c`) in identifiers to avoid tag injection.
Additional JSON fields have no authority: they never choose the caller, status,
URL, or navigation. Markdown fences, indented code, inline code and escaped tags
are literal examples. Backtick spans are bounded by their Markdown inline block,
not paired across paragraphs, headings or list items. User references and unsupported/incomplete reserved tags
remain literal text, not SDK business components. Prose, thinking, tool input,
tool output and legacy cards are not parsed for run references. A local wrapper
around the SDK AixUI plugin renders leftover reserved workflow-run tags as
literal text and blocks the reserved component at the SDK mount boundary after
HTML attribute normalization. Other legacy components continue using the SDK
plugin unchanged.

The SDK boundary assumes only `Block { type: string }`, without an index
signature or SDK-specific `TextBlock` fields. Local text/card extensions and
runtime guards narrow content/reference from `unknown`; malformed text blocks
remain untouched. Rewritten text is first assigned to the local text type, then
returned as `Block`, preserving additional SDK fields without unsafe casts.

References deduplicate across loaded messages by workflow/run. Other text and
blocks retain the existing SDK rendering path, and copy/edit use original
messages. The view-only card block carries a private non-serializable marker;
serialized payloads cannot manufacture one. Repeated references remove only
the recognized wire fragment, not the surrounding body. A duplicate-only receipt, including whitespace-only SDK text blocks, has no chat row. The SDK’s leading thinking section and unfinished thinking streams are excluded before deduplication.

`onOpenWorkflowRun(reference)` flows through ChatMessageList → ChatPanel →
ConversationInteractiveStage. The stage's owner supplies formal drawer navigation.
DebugChatPanel uses the same TaskEscortPanel and opens the exact run in its own
memory history, scoped to the current Human, space, Bot, runtime and session.
The Bot editor keeps the debug session mounted at narrow widths, but its
history cards subscribe only while the pane is visible (`lg` or fullscreen).
Opening the workflow binding panel alone does not require run history.
Cards wait for the current chat history before reading runs, and for space
resolution before enabling the details action. On a
wide pane the drawer reserves space alongside the chat. WorkflowRunCard owns no
URL, editor, panel mutex or workflow mutation.

## Identity, progress and lifecycle

`authenticatedUserId` is the host's authenticated Human, not an active Bot/owner
or message field. Missing/placeholder/Bot identity makes no request. The hook
normalizes the existing Human encoding before using the formal
`overviewService.runDetail(workflowId, runId, { user_id }, signal)` boundary.
That service verifies workflow/run identity. The run detail identifies the
current persisted execution for each node; `full=true` supplies historical
attempts and full I/O (at most 500 rows). A historical attempt numbered 12
must not hide the current attempt numbered 1 after a retry reset. The card,
formal summary, DAG and node table use the same selection; missing latest-row
evidence on older hosts falls back to the largest observed attempt. Run aggregates
are fallback evidence only when no executions were returned. The card shows a
horizontal, scrollable timeline, current node, completed/total and percentage
(successful + failed latest attempts). Duration and token use come from the run,
not from a timer or a sample. Unknown counts do not become 0% or 100%.

Only after the caller-bound run read succeeds can the card request its immutable
`/runs/:flowId/workflow-snapshot` topology. This optional session-authorized read
uses no query identity and is not repeated on every progress poll. It supplies the
order and names of nodes without a recorded attempt; it does not establish a
node status. If the snapshot is denied or unavailable, show only actual node
records and reported counts. Never substitute the current workflow definition.
A command acknowledgment or an execution-permission denial is not evidence of
a run: neither should manufacture a card, a progress percentage or a detail link.
The formal progressbar omits its numeric current value when counts or total are
unknown, rather than exposing fabricated zero/completion percentages.

The lightweight progress reader lives under `hooks/useWorkflowRunCard/` and is
shared with `useTaskEscortRunDetail`. Its key is normalized caller/workflow/run;
it reuses in-flight reads and immutable snapshots, not a persistent cache.
Cards opt into one 5-second, completion-scheduled timer per reader. Formal
details subscribe without starting a second poll; their manual refresh updates
cards and details together. Attaching a second subscriber never issues an extra
read. Last unsubscribe aborts and evicts; removing the last polling subscriber
stops the timer even if detail stays mounted. Stable SDK renderer identity means
callback changes do not remount cards or reset readers.

The card and formal detail show run and node read errors with an inline retry,
not a page-wide notification. A missing historical run (404) stops the read
before nodes or topology are requested. An unverifiable snapshot (409) does
not invalidate an otherwise successful run read. Login gates still apply.

Only known active states poll. Terminal/unknown states and **progress read failures**
stop automatic work until explicit retry. Fatal 4xx/auth errors clear previously
read evidence; other failures label retained evidence as stale. Requests are
serial, abortable and disposed-response guarded. View tokens mask old state on
conversation, caller, workflow, run or readiness changes before subscription
cleanup. Card and detail never race independent caches.

## Verification

- `test/domain/workflowRunCard.test.ts`: wire, Markdown exclusions, immutable
  projection, minimal-Block compatibility/guards, field preservation,
  deduplication and latest-attempt summaries.
- `test/hooks/useWorkflowRunCard.test.ts`: caller binding, serialization,
  terminal/failure cleanup, late replies, shared formal-detail updates/refresh.
- `test/components/Workspace/WorkflowRunCard/ChatMessageList.workflowRun.test.tsx`:
  real SDK Bubble/MessageRenderer/MarkdownRenderer, body/tool/file preservation,
  references and callback.
- `test/components/BotWorkshop/DebugChatPanel.workflowRun.test.tsx`: debug-chat
  visibility, rendering, reserved-tag handling, and exact-run drawer navigation.
- `test/components/Workspace/WorkflowRunCard/errorNotifications.test.tsx`:
  real HTTP client and notification queue with simulated run, node and snapshot responses.
- Existing ChatPanel, ConversationInteractiveStage and TaskEscort run-detail
  suites cover the assembly and formal consumer.

Tests use simulated responses; they do not prove
live backend permission or production/browser deployment. Independent review
and browser fixture validation remain separate owner-run passes.
