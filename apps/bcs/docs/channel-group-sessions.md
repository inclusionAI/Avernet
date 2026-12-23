# Channel group-chat sessions

## Chat session membership

When a channel binding targets a Group, a new chat session inherits all of that
Group's Bot and Human participants, as Web-created sessions do. Inherited roles,
participation modes and message-view scopes are preserved. The accepted inbound
sender is added as a present Human consultant only if not already a session
member; repeated messages do not replace an inherited member's settings.

This applies to both direct and group-chat conversations. Human group members
can therefore find the new session in their participant-filtered Web session
list even if they have not sent a channel message. Membership remains a snapshot:
reusing an existing session does not backfill other group members. State-machine
session creation and HumanInput admission keep their separate rules.

The `inbound_chat_sessions_inherit_group_humans_and_preserve_membership` test in
`bcs-channel` covers Chat and ManagerWorker groups, direct and group chats,
existing and new senders, inherited Human settings and session reuse.

## New session per group-chat message

Set `config.group_chat_new_session_per_message` to `true` on a channel binding
to create an independent session for every accepted group-chat message. The
field is an optional boolean, defaulting to `false`; other types, including
`null`, are rejected on binding creation and config update.

```json
{
  "group_chat_new_session_per_message": true
}
```

Add this field to the existing provider configuration when creating a binding
with `POST /openapi/v1/collaboration/channels/bindings`, or updating it with
`PATCH /openapi/v1/collaboration/channels/bindings/{id}` using the `config`
property. Config updates replace the config, so retain all required provider
settings and credentials. Set the field to `false` or remove it to resume
reuse of the current session.

### Behavior

- Applies only to channel group chats (`conversation_type = "2"`), such as
  DingTalk groups. The existing requirement to mention the bot still applies.
- Supports both Bot and Group binding targets and both `per_sender` and
  `conversation_shared` scopes. Scope still controls sender attribution and
  conversation mapping; it no longer causes separate messages to share a session.
- Direct chats (`conversation_type = "1"`) continue to reuse their sessions.
- Each distinct accepted message creates a fresh chat session or starts a new
  state-machine session. Concurrent messages receive different session IDs.
- Commands such as `/new` retain their command behavior. Replies consumed by
  a pending HumanInput request continue that request instead of starting a run.
- Existing inbound deduplication still suppresses repeated message IDs.
- Starting another session does not cancel or archive the previous run. Its
  replies retain their original channel route through session metadata.
  New per-message Sessions record the originating message ID at creation.
  Disabling the option while a reply is pending preserves that reply.
  After a switch, a late reply can still reach its original destination
  when its source message ID matches the recorded ID.
  Older Sessions without this field retain the binding-based fallback.

### Contract and compatibility

This is an additive Channel Service API configuration extension implemented by
`bcs-channel`, exposed through existing binding create/update APIs. Provider
configuration remains opaque JSON; no Plugin API signatures or database schema
change. Existing bindings require no migration and retain session reuse.
Deployments opt in per binding; disabling the setting restores reuse of the
latest mapped session. Provider plugins must preserve this service-owned field
when persisting or redacting configuration.

The `group_new_session_per_message_*` tests in `bcs-channel` exercise the public
application service for configuration validation, both target/scope combinations,
DM compatibility, duplicate and concurrent delivery, old-session outbound routing,
and independent workflow starts.

## Switching a Bot binding to an existing chat

Apply the [route migration](../migrations/README.md#channel-session-routes)
before deploying the server. The service checks the existing Binding, Group
and Session relationships directly. No route configuration is required.

Mention the Bot in the group and send one of these commands as plain text.

| Command | Effect |
| --- | --- |
| `/session` | Show the current selection or the default Session if one exists. |
| `/switch <session_id>` | Select an eligible running Chat. |
| `/switch default` | Drop the override. The original Session is reused if still running. |

The provider must supply verified Channel ingress in the same environment.
A Bot binding defaults to per-sender scope. A verified sender can switch or
restore their own route. For a shared binding, only the Binding creator
(`created_by` matching the verified IM user ID) can switch or restore the
whole group's route. Shared changes are denied if the Binding has no creator.

The operator must be a present Human participant of the target Session.
For a collaboration, the operator must also be both the creator and the
original calling principal. The bound Bot must belong to the Group and Session.
For a historical channel Session, use its managed Group ID and the same
binding, conversation, scope and sender. Channel metadata alone cannot grant
access. Direct, state-machine, legacy Caller and new-per-message routes are
ineligible. Collaboration Sessions with a Caller-enabled Bot are also
ineligible because group ingress lacks the required identity and speaking
lease. The service checks all Session Bots before switching and again on
subsequent sends. A target cannot be borrowed by two destinations.

All subsequent senders must already be present in the selected Session.
Responses visible under the binding's outbound policy can reach **everyone in
the IM group**, including responses to activity from other clients. Per-sender
selection does not make group replies private. Select only Sessions suitable for the group.
The service rechecks resource relationships on inbound and outbound routing.
Invalid overrides block delivery until restored. While switched, restore default before issuing
`/new`, `/abort` or queue cancellation commands.

The [channel service](../crates/services/bcs-channel/src/switching.rs) uses a
separate compare-and-set override. The default mapping retains lifecycle
ownership. Removing a binding does not close the borrowed Session. The
reverse lookup API can still report a Session's historical source. The
in-process reset tracker rejects switches for known active runs and pending
resets. It cannot detect all work on other instances or recall messages
already handed to a provider.

Run `cargo test -p bcs-channel switching` from the BCS workspace for
[command and routing coverage](../crates/services/bcs-channel/src/tests/switching.rs).
