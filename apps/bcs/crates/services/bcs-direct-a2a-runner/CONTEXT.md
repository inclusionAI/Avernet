# Distributed Direct A2A Runner

The Worker installs `DirectA2aRunner` for `DirectA2a` version 1. Its
[typed SPI](../../service-api/bcs-service-api/src/core/dist_runner.rs) consumes
one authorized Agent and the immutable mode configuration `{"agent":"<id>"}`.
Each task starts one dispatch. In `DownstreamAssigned` mode it omits the
downstream context until the Agent assigns one. Subsequent tasks use the
assignment for that Agent from the [Worker checkpoint](../bcs-dist-worker/src/processor/README.md#downstream-context).
In `CallerProvided` mode it sends the exact external context from the frozen
SessionSpec on every task. The Worker owns deadlines, cancellation fencing,
checkpoint persistence and delivery of committed events.

The Runner projects text chunks, authoritative replacements, tool records and
snapshots from [A2A client events](../../application/bcs-app-a2a-delivery/src/dist_agent/events.rs).
The [Inbox contract](../../contracts/bcs-dist-model/src/input.rs) identifies
`ArtifactDelta` for ordered delivery and leading-chunk wake coalescing.
Each `artifactUpdate` requires boolean `append` and `lastChunk` fields after
Connector decoding. The Runner maps the second flag to `InProgress` or `Completed`
independently of the edit operation. A completed ID cannot receive further edits.
Tool start and result retain the downstream tool call ID.
When a Task carries both tool data and changed task metadata, the Worker
publishes the new metadata with the existing progress in the snapshot. No
extra progress event is emitted, even when a tool phase is a duplicate.
The Runner checkpoints the tool name and each observed phase as canonical
digests keyed by the task's tool call ID. Equal records are no-ops across
subscriptions and holder changes. A changed name or conflicting phase fails
the task. A result can arrive without a start. A previously unseen start cannot reopen that result.
Each matching user reply continues the original remote task with the next
input sequence number. Waiting for input or authorization preserves open units.

The checkpoint records each output slot’s origin.
A working Snapshot can establish a baseline or refresh an open slot. It cannot
reopen a completed slot or clear the obligation to finish an explicit Delta.
The Worker skips an unchanged in-progress snapshot after a wait or handoff.
A new snapshot baseline carries an internal `snapshot` flag so streaming
adapters can distinguish it from an explicit chunk. It stays outside the
artifact and its metadata.
When the Connector [reattaches](../bcs-dist-connector/src/send.rs), it has no
remote replay cursor. A new holder epoch or a subsequent working Snapshot lets
each previously completed slot receive one complete replacement for comparison.
The Runner rejects appends, reopening and a second completion on the same stream.
The Worker checks the full replacement against the committed display before
suppressing the duplicate. An unequal replacement fails the task.
At successful Final, the Runner requests `CompleteArtifact` for slots supplied
only by snapshots and absent from the final result. The Worker already has
their content. A status-only Final with an unfinished Delta fails the task.

A whole-task Snapshot whose task.status.state is TASK_STATE_WORKING closes an
open authorization/input question, clears the waiting state and publishes Working with
the new status message. This also covers authorization completed outside Gateway
when the next snapshot reports a tool in the same Working status.
Missing/unspecified status is not evidence that a question is closed; repeated
Working snapshots without an open question emit no redundant status change.

## Protocol projection

The [delivery mapper](../../application/bcs-app-a2a-delivery/src/dist_agent/events.rs)
preserves the original frame key. A root `message` supplies the `answer`
artifact. A nested `status.message` keeps its role on Task and StatusUpdate.
The Runner recognizes Thinking and Tools by `message.extensions`. A single
Task can deliver a Tool observation and advance the lifecycle in the same
reduction, including recovery from a wait or completion with artifacts. Progress, waiting and all four terminal states preserve the original
status message, timestamp and event metadata. An empty update clears the
previous description. Task metadata follows the lifetime of the task.

`Observe` carries Thinking and tool messages through the committed stream.
Neither consumes an artifact slot or enters the snapshot or history. A
`Document` artifact update keeps the downstream ID, description, extensions,
ordered parts and metadata. Adjacent bare singleton text fragments concatenate.
Multipart boundaries, file references and structured values survive projection.
The existing limits allow 128 display units and 32 actions per decision. The
terminal detail belongs to FinishTask, so a final frame can supply 31 artifacts.

## Waiting and continuation

The [waiting contract](../../contracts/bcs-dist-model/src/task.rs) uses the
admitted Inbox key. The original message holds all interaction IDs and
options. Structured replies must match the pending IDs and kinds in full,
independent of order. The protocol server validates the actual answers and
expiry. Worker rechecks the key and deadline while committing one reply,
Working transition and continuation in a single checkpoint. A confirmed
refusal can re-open the identical batch. A new batch cannot reuse an ID.
After an uncertain structured send, recovery can advance to a plain question
with a different Agent message ID. A plain rendering of the original message
does not confirm delivery.
Authorization and approval decisions remain with the existing owners.

See the [runner contract tests](tests/conformance_direct_a2a.rs) and
[distributed tests](../bcs-dist-worker/tests/direct_a2a_chain/output.rs).
