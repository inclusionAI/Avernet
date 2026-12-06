# Chat workflow-run references

## Provided and consumed boundaries

`ChatMessageList` projects **assistant text blocks only** into read-only cards.
It does not write SDK messages. `domain/workflowRunCard.ts` exports the frontend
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
around the SDK AixUI plugin also renders any leftover reserved workflow-run tag
as literal text, never as a remote business component; other legacy components
continue using the SDK plugin unchanged.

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
This component owns no URL, editor, panel mutex or workflow mutation.

## Identity, progress and lifecycle

`authenticatedUserId` is the host's authenticated Human, not an active Bot/owner
or message field. Missing/placeholder/Bot identity makes no request. The hook
normalizes the existing Human encoding before using the formal
`overviewService.runDetail(workflowId, runId, { user_id }, signal)` boundary.
That service verifies workflow/run identity and reads all node attempts with
`full=true`. Both card and formal RunSummaryHeader consume the same pure
`domain/taskEscortParity/runProgress.ts` projection. Counts select the highest attempt per node, keeping the first on
an equal attempt, exactly like the formal RunSummaryHeader. Run aggregates are
fallback evidence only when no node executions were returned. Missing total,
version or duration stays unavailable; no guessed timer or count is supplied.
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

Only known active states poll. Terminal/unknown states and **all read failures**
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
- Existing ChatPanel, ConversationInteractiveStage and TaskEscort run-detail
  suites cover the assembly and formal consumer.

Tests isolate the real service boundary with recorded reads; they do not prove
live backend permission or production/browser deployment. Independent review
and browser fixture validation remain separate owner-run passes.
