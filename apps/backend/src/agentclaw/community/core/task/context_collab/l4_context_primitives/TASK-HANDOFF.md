# Frozen DSL task handoff and skill command contract

[`TaskHandoffPayload`](task_handoff.py) is an L4 value, independent of L6
classes. It carries actual `task_id`, `attempt_id`, Task revision, scalar trace
IDs, the objective/acceptance/review/constraints document, exact predecessor
Task/accepted-attempt/artifact references, configured skill operations and
execution context. Optional `relay_grant` is present only for distributed relay.
The renderer uses the payload's bindings, never hard-coded skill names. Both the
structured payload and its deterministic Chinese instruction text are persisted
in the dispatch. Their identities/digest/rendering are checked on reads.

A skill binding has `operation`, `skill_name`, exact `skill_version`, `skill_ref`
and `protocol_ref=context-collab/task-commands@1`. Same-name bindings may share a
single exact skill source/version; conflicting versions are rejected. A
`center://` reference alone is not publication/activation evidence. The host
must perform governed installation/activation checks before admission and again
for dynamically chosen Bots. No Skill Center publication or mounting behavior
is changed by the handoff implementation.

## Trusted bridge (host responsibility)

A configured skill invokes the internal runtime's
`task_command(collet_id, request_id, task_id, attempt_id, event, payload)` under
an authenticated G1 **Bot** actor context. Caller-supplied Bot/owner/session or
product strings are never authentication. The host's `task_commands` capability
must assert that this bridge actually exists. The [production Host](../l6_products/collaboration_host/README.md) supplies a
signed Bot-only bridge; incomplete deployments still fail closed. The old
trusted owner-derived progress HTTP ingress must not be reused as Bot
impersonation. No additional product API or unauthenticated report route is added.

| Configured skill operation | Command event | Payload |
| --- | --- | --- |
| read_dependencies | read_dependencies | `{}`; returns the frozen predecessor references |
| report_final | report_final | `artifacts` containing exact artifact IDs and provenance accepted by host verification |
| report_error | report_error | bounded `error_type` identifying a confirmed execution failure |
| plan_next | propose_next | objective, nonempty acceptance, mode single/open, and a single participant or search candidates (single only) |
| plan_next | propose_finish | nonempty evidence_refs; trusted host validation must accept overall evidence |

Every command needs its immutable task/attempt and a bounded request ID. Receipts
are scoped by authenticated actor and body digest; identical replay precedes new
verification IO, changed bodies conflict. Assigned-but-stale attempts can only
append a late-report audit, not change the active Task. A non-relay task never
receives plan_next in its payload or a next grant. Group final/error reports use
the frozen coordinator; trusted verification checks the aggregate completion
policy, not just the coordinator's text. Human manual-review approval remains a
separate existing product operation.

These are local command/host contracts, not evidence that a named skill is
published or a deployed Bot has the correct activated version. Recording-host
contract tests call the real consumer and inspect actual host calls, while live
provider and authenticated transport verification remains a deployment gate.
