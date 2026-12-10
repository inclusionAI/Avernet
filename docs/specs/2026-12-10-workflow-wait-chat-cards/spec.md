# Workflow human and approval waits in chat

## Ownership and scope

ClawMind owns workflow wait state and message generation. The workbench frontend
owns the inline presentation and user interactions. The workflow service owns
formal approval records, session authentication, voting policy and resolution.
No database schema or approval-policy change is part of this feature.

This contract follows `docs/arch/arch.rules.md` (explicit, versioned contracts;
transport-independent domain data; configuration at composition roots). No
system-wide ADR is superseded. Runtime behavior is documented in ClawMind's
`docs/implementation/workflow-cards-chat-ux.md` and
`docs/card-web-approval-runtime.md`.

## Message preservation invariant

The runtime emits **one** ordered chat message:

```text
<AixUI component="workflowWait.WaitCard">JSON</AixUI>

[the complete original dynamically generated chatInject hint]
```

The hint is not parsed, reconstructed, filtered, truncated or replaced. In
particular, “可执行命令” and all workflow-defined command facades remain below the
card, as do any extra explanations. Neither the frontend nor runtime derives a
command prefix from a workflow name. Failure to render a card leaves the original
hint as the fallback. Explicitly configured existing human templates remain
supported, with the same full-text fallback.

The marker is a block-level SDK AixUI extension, with no `type="panel"` or CDN
attribute. The dedicated `workflowWait` namespace is reserved for the local
platform card in the CDN injector, because SDK CDN lookup precedes its registry;
existing user libraries named `workflow` are not changed. Its JSON encodes `<` as `\u003c` so user content cannot close the tag.
The message stays a text block: there is no card-only `blocks` projection that
would cause `buildMessageBlocks` to ignore the original `content`. Live text and
history text blocks use the same Markdown extension. Workspace chat's workflow-run
Markdown wrapper preserves this component key; Bot Workshop's detail/debug
conversation uses the same SDK AixUI plugin and globally registered local renderer.
Neither route owns a second workflow-wait rendering implementation. Existing
online-editor read-only restrictions are not changed by card presentation.

## Payload v1

All payloads have `version: 1`, `kind`, nonempty `flowId`, `nodeId`, and `title`.
The implementation authority for the browser boundary is
`apps/frontend-nextgen/src/domain/workflowWaitCards.ts`.

- `kind: "approval"`: positive safe-integer `approvalCardId`, taken from persisted
  `nodeStates[nodeId].approvalCardId` for a `card-web` wait. The valid persisted
  approval ID also distinguishes delivery keys across repeated approval rounds. It is not inferred
  from titles, command text or a workflow id.
- `kind: "human"`: nonempty `waitId` and originating `sessionKey`, `markdown`,
  `fields` and `actions`. Fields support `string`, finite `number`, and `boolean`,
  optional typed scalar choices, required flags, descriptions and placeholders.
  Actions are `confirm` and/or `reject`, with optional `inputKeys` and
  `validateInputs`. Optional `copy.notePlaceholder`, `attempt` and `startedAt`
  carry presentation metadata. Unsupported forms fall back to text rather than
  inventing form semantics.

The parser accepts either raw JSON or SDK-parsed data, rejects unsupported
versions, malformed identities, duplicate or prototype-sensitive field names,
invalid option types and unknown action input names. Limits include 32,000 serialized
characters, 32 fields, 100 options per field and two distinct actions. No string
is interpreted as JavaScript or an executable command.

## Formal approval interaction

Presentation consumes the approval hook, which calls a workspace service that
binds reads and votes to the message reference; only the API controller owns
transport and response parsing. Shared approval projections live in the domain
layer, not in component-to-controller imports.

The client reads `/openapi/v1/harnessflow/api/approval/:id`, validates the formal
response and checks **id + flowId + nodeId** against the message. It displays the
real fields, sections, approvers, policy and current status. A mismatch or failed
read must not leave an earlier record actionable.

Votes use `POST .../:id/resolve/session` with only action, optional comment and
optional detail. The existing server validates the logged-in session and real
approver authorization. A query `empId`, message author, payload identity or
`isApprover` display hint is not authorization; no identity is injected by this
client. Frontend login information is only a display/action-availability hint.

The card prevents overlapping submissions, polls pending status, exposes retry
on errors and stops polling after a terminal response or unmount. `ok: true`
means the server recorded a vote, **not** that an `all`/`majority` approval is
complete. The status returned by the server remains authoritative.

Section-based approvals with action/custom-value semantics are shown read-only
with a prompt to use the full approval page from the original notification; this
card does not submit an incomplete structured result. Simple field-based
approvals expose the normal approve/reject controls.

## Human interaction

The card preserves scalar input types, validates the selected action's declared
inputs and builds the existing `/workflow respond <base64url-json>` protocol
with version, flowId, nodeId, waitId, action and optional input/note. Validation
defaults to enabled for either action; only an explicit `validateInputs: false`
permits skipping it. This is a
separate runtime protocol, never a substitute for formal approval voting.

The current ChatBridge does not expose trustworthy active-session identity or
a workflow completion receipt. Consequently the card **prepares, but does not
automatically send**, the response. It fills only a known-empty input; otherwise
it copies without overwriting a draft, with a manual-copy fallback. The user is
shown the original target session and must review/send the command. Labels say
“待发送”, never “已确认” or “已完成”. The runtime still validates the session,
current wait token, allowed action and atomic wait consumption on receipt.

## Compatibility and validation

- Existing text-only consumers retain the original command fallback.
- Existing human template configuration and explicit card opt-outs remain valid.
- No new dependency, external host, token, database migration or deployment is
  required by the frontend source change.
- Focused parser, transport, interaction and real SDK Markdown/Bubble integration
  tests accompany the change. Integration tests cover both kinds, live content,
  stored text blocks, dynamic command preservation and invalid-card fallback.
- Enterprise frontend tests run in the assembled source tree. SDK compatibility
  was exercised against the locally installed SDK, not presumed from the public
  dependency version. Full deployment, authenticated browser session and a live
  workflow round-trip are separate release validation, not claimed by local tests.

Implementation status: source implementation and local regression coverage.
Source publication, merge, host gitlink integration, deployment and authenticated
live acceptance are separate release steps; this contract does not establish
that any running host has received the change.
