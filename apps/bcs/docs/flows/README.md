# Flow navigation

Start with [Session Deletion](session-deletion.md). Use these existing contracts and guides to trace the relevant flow. Verify the target version, implementation and tests before applying a document to a running system.

- [Session deletion and compatibility](../session-delete-protocol.md)
- [Switch a Bot binding to an existing chat](../channel-group-sessions.md#switching-a-bot-binding-to-an-existing-chat)
- [Channel chat session membership and creation](../channel-group-sessions.md)
- [Public authentication contract](../../api-contracts/v1/authentication/contract.md)
- [Gateway principal contract](../../api-contracts/v1/gateway-principal/contract.md)
- [Distributed Inbox writes and replay](../../crates/services/bcs-dist-store/src/inbox/README.md#explicit-inbox-ids)
- [Direct A2A stream and snapshot handling](../../crates/services/bcs-direct-a2a-runner/CONTEXT.md) and [Worker artifact completion](../../crates/services/bcs-dist-worker/README.md#direct-a2a-terminal-output)

For cross-app flows start at the [repository flow index](../../../../docs/flows/README.md). Add app-local flow pages here only when existing documents do not cover the needed boundary.

## Record and exclude

Record trigger, participants, state ownership, failure branches and evidence. Keep app-local implementation here and link cross-app flows; do not copy incident transcripts or credentials.

For the wider inventory of existing app documentation and domain context, see the [existing knowledge catalog](../agents/existing-knowledge.md). Check each entry's status and target version.

- [Request-scoped caller execution](../caller-execution.md): credential delivery and deployment-owned request header policy.
- [Coordination task assignment identity](../native-task-caller.md#coordination-tool-result-assignment): ordinary Owner Worker versus protected Caller Worker delivery.
