# Shared-runtime operator conversation debugging

Status: approved by the product owner in the 2026-12-24 request.

## Scope

The Conversation page keeps another user's session read-only by default. For a
managed or team cloud personal or service Bot whose effective `call_type` is `owner`, an Owner or
collaborator may explicitly enter an operator debugging mode and send messages
through the existing shared runtime operator-console path.

Caller-mode Bots remain read-only. This change does not emulate the initiating
user, mint delegated credentials, or change Backend authorization.

## Acceptance criteria

1. An eligible shared-runtime session shows an explicit `进入调试` action. The
   action requires confirmation and the UI continuously identifies the active
   operator debugging mode.
2. Operator debugging uses the authenticated Human and omits `f_user_id` by
   selecting the existing non-subject-scoped session path. Bot, Owner, stage,
   instance range, and session ID remain unchanged.
3. Only message sending is exposed. Session rename/model/clear, files, tasks,
   resources, side panes, feedback, and other session mutations stay hidden.
4. Caller, friend, desktop, and AgentCoding Bots do not expose the
   action. Missing `call_type` fails closed.
5. Changing the selected Bot, friend, session, or signed-in Human exits debug
   mode. Exiting returns to the existing read-only history without changing the
   selection.
6. Existing `mine`, friend-Bot, Caller, AgentCoding, and read-only flows retain
   their current API parameters and behavior.

## API impact

No new API is introduced. Backend remains the authorization boundary. The
interactive path reuses the documented operator-console compatibility behavior
already selected by `subjectScoped=false`.
