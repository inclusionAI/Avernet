# Worker runtime Singlebox companion

`bcs-worker-e2e` is available only with the `worker-runtime-e2e` feature. It
assembles the public Worker runtime/processor, Inbox, TaskFeed, Dispatch Supervisor
and administrative application facade. `bcs-test-support::store_model::Model`
is the explicit in-memory Store mock; Result/Blob use the existing SQLite provider
and migration chain. No test fixture is added to production startup.

The external [process story](../../../../../scripts/e2e-test/worker_runtime_story.py)
drives JSON-lines commands over stdin/stdout and captures structured terminal
checkpoint diagnostics separately on stderr. It checks that each tested task logs
one confirmed terminal event with the expected IDs, status, reason and step count,
without logging arbitrary Runner result codes or messages. The story also checks
document CAS/projection, normal and large-AppendText archive/restore, duplicate
admission with a frozen deadline, late Cancel, independent cancellation,
task-local invalid Runner failure, unsupported Runner state without Inbox
consumption, takeover by a second Worker incarnation
sharing the same memory Store, and graceful handoff with a pending task.
An isolated Inbox scenario forces an explicit ID collision and drops the reply
to the replacement append. It checks the returned positions against the two
physical rows in order.

The [Gateway story](../../../../../scripts/e2e-test/gateway_worker_story.py)
starts two HTTP listeners with
independent blocking readers sharing one Follow permit. It verifies a Store
stream read and an idle timeout before advancing the Worker. While one reader
holds the permit, the other returns a retryable capacity error and still serves
`GetTask`. Disconnecting frees the permit. The second listener then resumes
from the original SSE cursor, delivers the artifact and terminal status, and
releases the permit. The memory Store exercises the read contract only.

The Store mock traces the Processor's checkpoint and Inbox operations for one
Session. On takeover the new Worker reads the durable checkpoint before consuming
the queued Cancel. For a fresh Start on that Worker and on the Direct Worker,
the story verifies that dispatch or output publication and cursor confirmation
finish without rereading the checkpoint between its CAS and the next Inbox poll.
The handoff driver keeps the source processor running during drain so recovery
and committed effects can reach a quiescent transfer point; new source rounds
remain fenced by the runtime. Stopping that processor can leave drain unfinished
even after the target becomes shard owner. The companion Dispatch story exercises
HumanReply through a real held dispatch, ambiguous Sending/Cancel supervision,
late definitive evidence, live follow and snapshot coverage. After snapshot
publication, the original cursor replays Working, the initial text and both
Deltas in order. Each intermediate cursor also resumes at its next Delta.
The retained-obligation probe crosses a durable scan boundary before concluding
absence; the supervisor may have already consumed the current round prefix.
It is a bounded functional suite, not a load or capacity benchmark. Test-only
Group-scenario runner workloads from [bcs-dist-test-runner](../../../../test-support/bcs-dist-test-runner/README.md)
provide decisions; all admission, checkpoint, projection,
archival, diagnostic and ownership behavior comes from production services.

The same story starts a second companion with `--direct` and a loopback HTTP
A2A agent. It sends external JSON-RPC requests through the Direct Gateway,
checks resolution of the fixture target, streams replacement text and a
delta, answers a remote question, and starts a new turn after confirmed
cancellation. The agent records the downstream context and remote task ID. The deadline cases
advance only the send-permit Store clock, leaving Worker and Connector timers
alone. They verify zero outbound starts on an expired first permit and exactly
one observed start when the agent received it but its reply was lost and the
retry permit expired. The latter stays in `Sending`, without terminal evidence,
even when the agent advertises message deduplication.

The [reconnection story](../../../../../scripts/e2e-test/direct_worker_story.py)
closes the downstream HTTP stream after two text fragments and a tool result,
before the final task status. The Connector reads the working task and subscribes
again. The HTTP stream carries the progress message, the original append and
completion flags and a completed snapshot-only receipt. The application
subscription sees exactly one tool start/result and one Thinking delta/end.
The HTTP caller requests no extensions. Only the two answer artifacts survive
in GetTask. Two more calls deliver a tool result in the completed status update
and in a downstream `GetTask` after EOF. Both produce committed observations
without creating tool artifacts.

The companion submits a two-item HITL batch through the same application
port used by protocol hosts. The process checks incomplete and plain replies,
then consumes a complete reply with reversed item order. A separate Agent
refuses one resolution and loses the response to the next one. Polling the
original task recovers a new plain question without a third delivery. The
companion does not evaluate any user approval policy.

This process uses the production Direct directory, Gateway, Worker runner, and
Connector with an explicit test-only authorization stub, test registry, memory
coordination store, and SQLite archive. Target validation and configuration
resolution run in the real directory. Concrete authorization policy integration
is deferred and is not verified by the test stub.

Both Connectors resolve `analyst-yaml` through `YamlAgentResolver::from_yaml`
with a fixture credential lookup. The story rejects a private endpoint before
startup, then serves the configured and registered agents on the same loopback
URL. The peer checks the configured agent's Bearer and negotiated extensions
before and after handoff. The registered agent remains anonymous.

The Store mock disappears on process exit. In-process Worker takeover must not
be reported as persistence across a process or storage-node restart. Actual
persistent-provider verification remains separate; SQLite archives do not make
the Store mock durable.

Run from the repository root:

```bash
cargo build --locked --manifest-path apps/bcs/Cargo.toml -p bcs \
  --features worker-runtime-e2e --bin bcs-worker-e2e
python3 apps/bcs/scripts/e2e-test/worker_runtime_story.py \
  --binary apps/bcs/target/debug/bcs-worker-e2e \
  --report apps/bcs/target/worker-e2e.json
```

[worker_e2e_coverage.sh](../../../../../scripts/worker_e2e_coverage.sh) builds an
instrumented companion (or accepts `--run-only` after
`build_e2e_companions.sh worker`), removes only its own profiles, and invalidates
stale success evidence before starting. BCS runs it in its coverage story phase,
before profile aggregation. The wrapper requires a report containing all mandatory
scenarios and the explicit in-memory Store and SQLite archive declarations.
The validated report is printed into the existing Singlebox `bcs/e2e.log`; on
failure the same log records diagnostics, and the BCS story phase fails.
Existing coverage thresholds and source exclusions are unchanged.
