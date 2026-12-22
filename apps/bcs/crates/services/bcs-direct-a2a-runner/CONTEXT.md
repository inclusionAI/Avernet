# Distributed Direct A2A Runner

The Worker installs `DirectA2aRunner` for `DirectA2a` version 1. Its
[typed SPI](../../service-api/bcs-service-api/src/core/dist_runner.rs) consumes
one authorized Agent and the immutable mode configuration `{"agent":"<id>"}`.
Each task starts one dispatch. In `DownstreamAssigned` mode it omits the
downstream context until the Agent assigns one. Subsequent tasks use the
assignment for that Agent from the [Worker checkpoint](../bcs-dist-worker/src/processor/README.md#downstream-context).
In `CallerProvided` mode it sends the exact external context from the frozen
SessionSpec on every task. The Worker owns deadlines, cancellation fencing,
checkpoint persistence and ephemeral thinking events.

The Runner projects text chunks, authoritative replacements, tool records and
snapshots from [A2A client events](../../application/bcs-app-a2a-delivery/src/dist_agent/events.rs).
Each Delta requires boolean `append` and `last_chunk` fields after Connector
decoding. The Runner maps the second flag to `InProgress` or `Completed`
independently of the edit operation. A completed ID cannot receive further edits.
Tool start and result share one ID and respectively open and close the unit.
The Runner checkpoints the tool name and each observed phase as canonical
digests keyed by the task's tool call ID. Equal records are no-ops across
subscriptions and holder changes. A changed name or conflicting phase fails
the task. A result can arrive on its own and closes the unit without a synthetic
start. A previously unseen start cannot reopen that result.
Each matching user reply continues the original remote task with the next
input sequence number. Waiting for input or authorization preserves open units.

The checkpoint records each output slot's origin alongside its parts format.
A working Snapshot can establish a baseline or refresh an open slot. It cannot
reopen a completed slot or clear the obligation to finish an explicit Delta.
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
open authorization/input question, clears awaiting and publishes Working with
empty interactions. This also covers authorization completed outside Gateway.
Missing/unspecified status is not evidence that a question is closed; repeated
Working snapshots without an open question emit no redundant status change.

Final status messages only supply an answer when no artifact has been produced;
they never replace an existing streamed answer. Explicit Final artifacts may
replace open slots. The [Worker](../bcs-dist-worker/README.md#direct-a2a-terminal-output)
does not republish an unchanged terminal confirmation as a full artifact. Plain text retains the string/AppendText path;
multiple text parts, file, data and text with metadata use explicit parts operations. The shared
projection accumulates parts (including promotion of existing plain text), and
the output adapter preserves their fields. Contents never enter Runner state.

For each output identity, parts_slots mirrors the committed projection's
content_format. A parts append promotes plain text and remains in parts mode;
an authoritative text replacement clears that slot's parts marker. Runner state
and display are committed together in one checkpoint, including after restore.
The format-switch regression covers Delta appends and Snapshot replacements.

The existing phase-one output profile applies: at most 128 display units,
including tool-call units, and 32 actions per decision. A Final with artifacts
uses one additional FinishTask action, so 31 artifacts fit and 32 exceed the
profile. With one answer unit, 127 distinct tools fit and the 128th exceeds it.
Exceeding a limit fails the task with OutputQuotaExceeded, preserves previously
committed output and does not silently truncate or roll over display slots.
