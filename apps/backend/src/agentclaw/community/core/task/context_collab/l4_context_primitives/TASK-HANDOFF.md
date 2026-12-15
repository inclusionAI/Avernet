# Frozen DSL task handoff and skill command contract

[`TaskHandoffPayload`](task_handoff.py) is an L4 value, independent of L6
classes. It carries actual `task_id`, `attempt_id`, Task revision, scalar trace
IDs, the objective/acceptance/review/constraints document, exact predecessor
Task/accepted-attempt/artifact references, configured skill operations and
execution context. Optional `relay_grant` is present only for distributed relay.
Current relay grants carry `allowed_selection` plus integer
`relay_stage`/`max_relay_stages` progress; historical frozen grants may contain
only `allowed_selection`, and existing snapshots are never rewritten. The renderer
uses the payload's bindings, never hard-coded skill names. The renderer
presents the task objective, acceptance criteria, constraints and manual-review
flag as concise Chinese task text, while frozen predecessor and execution
metadata remain in the structured payload rather than duplicated JSON prompt
blocks. The production Host appends the overall Collet
background and directs the Worker to bootstrap complete context through the frozen
`read_dependencies` capability. The dispatch message contains no base64 handoff and no
transport envelope. Both the structured payload and its deterministic instruction text are
persisted in the dispatch; identities, digest and rendering are checked on reads.

The trusted task bridge resolves scope from the exact `task_id` and `attempt_id`,
validates the assigned frozen Bot, and returns the frozen handoff plus the current
Stage Rollout, predecessor Stage Rollouts, current Collet Rollout and root Collet
Rollout to the task-context skill. Report and relay skills consume that server-fetched
frozen handoff; they never reconstruct it from Worker text. `payload_digest` remains an
integrity checksum, not authentication or authorization.

New skill bindings contain `operation`, `skill_name` and the fixed
`protocol_ref=context-collab/task-commands@1`. Platform configuration supplies
only the name. The Host resolves that name against the recipient Bot's active
capabilities and verifies actual runtime mappings; a name in configuration alone
is not activation evidence. The same skill may serve several operations.

Historical frozen bindings may additionally carry an exact `skill_version` and
`skill_ref`. Both must be present and valid; their same-name identity, serialized
shape, digest and rendered instruction remain unchanged. Historical recipients
still have to match that exact identity. New tasks omit both fields and follow
the Bot's current active installation of the frozen name. Existing snapshots are
not rewritten. Skill CLI consumers must accept the name-only shape as well as
the historical exact shape. No Skill Center publication or mounting behavior is
changed by this contract.

## Trusted bridge (host responsibility)

A configured skill invokes the internal runtime under an authenticated G1 **Bot** actor context.
The Host bridge resolves the server-owned `collet_id` for identity-only `read_dependencies`
bootstrapping; the internal runtime API remains
`task_command(collet_id, request_id, task_id, attempt_id, event, payload)`. Caller-supplied Bot/owner/session or
product strings are never authentication. The host's `task_commands` capability
must assert that this bridge actually exists. The concrete tool, adapter and its
transport are deployment-provided and are never encoded in the Worker handoff
text. The old trusted owner-derived progress HTTP ingress must not be reused as
Bot impersonation. No additional public product API is added.

| Configured skill operation | Command event | Payload |
| --- | --- | --- |
| read_dependencies | read_dependencies | `{}`; returns the frozen predecessor references and task-context bundle |
| report_final | report_final | `artifacts` containing exact artifact IDs recorded by the Host |
| report_error | report_error | bounded `error_type` identifying a confirmed execution failure |
| report_error | report_blocked | exact nonempty `reason`; worker cannot proceed without Human or other external action |
| plan_next | propose_next | objective, nonempty acceptance, mode single/open, and a single participant or search candidates (single only) |
| plan_next | propose_finish | nonempty evidence_refs; the Host must record the referenced evidence |

Every command needs its immutable task/attempt and a bounded request ID. Receipts
are scoped by authenticated actor and body digest; identical replay precedes new
evidence IO, changed bodies conflict. Assigned-but-stale attempts can only
append a late-report audit, not change the active Task. A non-relay task never
receives plan_next in its payload or a next grant. Group final/error/blocked reports use
the frozen coordinator; deterministic evidence checks enforce the aggregate completion
policy, not just the coordinator's text. Human manual-review approval remains a
separate existing product operation.

These are local command/host contracts, not evidence that a named skill is
available or a deployed Bot has the corresponding active runtime skill. Recording-host
contract tests call the real consumer and inspect actual host calls, while live
provider and authenticated transport verification remains a deployment gate.
