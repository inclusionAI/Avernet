# Human-feedback task replanning

Owner: Backend L5 hosted Product runtime capabilities. The current five-table
Product path calls this capability for new authenticated human feedback on the
current, non-stopped ColletRollout, regardless of execution/acceptance status.
`CREATE`, `RUNNING` and `RUN_FINISHED` feedback is evaluated by the dedicated
planning Bot, not reduced to an informational no-op by a status gate. Acceptance
and runtime events alone never start replanning. Explicit human shutdown remains
a separate direct operation requiring an explicit current-user stop command.
Existing receipt/CAS and successor persistence rules remain owned by
[ProductProfileService](../l6_products/product_profile_service/README.md).

## Dedicated Bot configuration

`AdaptiveStageImprovementStrategy` retains capability reference
`stage-improvement-agent@1`, but resolves its **planning** Bot from `task_config`:

- `config_name`: `to_do_task_re_plan_bot`
- `config_type`: `single_string`
- `config_value`: a JSON-encoded nonblank Bot runtime name/identity, for example
  `"todo-planner"`, not an object or array. The existing Bot identity resolver
  accepts a unique live Bot ID or an explicitly owner-qualified `bot_id:owner_id`.
  This is runtime addressing, not a fuzzy display-name search.
- `env`: the normalized deployment data environment supplied by the composition
  root; no cross-environment fallback.

Every proposal reads the configuration afresh, resolves the planning Bot's owner,
and sends through `OpenApiBotDeliveryPort`. The planning Bot does not have to be a
workflow candidate and does not become the Stage assignee. Missing configuration,
wrong type, invalid JSON, blank identity or an unresolvable/ambiguous Bot fails
closed: **never fall back to the currently executing or failed Stage's Bot**.
Repository/provider failures propagate. No real Bot identity or configuration row
is seeded by the public repository.

## One planning conversation per Collet

[`replanning_conversation.py`](replanning_conversation.py) declares the outbound
conversation-storage contract. The hosted SQL adapter stores an immutable
reservation and binding in the existing scoped Event ledger, keyed by **Collet**,
not rollout, intervention UUID, caller or Stage. It retains the actual planning
Bot/owner/lifecycle and provider-generated session across successor rollouts and
service/process reconstruction. Planning sessions are separate from all worker
sessions. A configured Bot/owner/runtime change conflicts rather than sending the
old session to a different Bot or silently creating another conversation.

The first request reserves a provider message UUID before IO. The send omits
`metadata.session_id`; its real returned session is bound durably **before polling**
the planning result. Subsequent requests target that stored session, send only
the exact current user feedback, and omit an explicit `message_id` at the caller.
[L1 delivery](../l1_interoperate_deliver/README.md#send-retries-and-message-identity)
reserves a fresh UUID per send call, reusing it for the initial submission and up
to three retries; later feedback creates a new message/run in the same
conversation. Only an unbound bootstrap sends the initial task handoff described
below; no in-memory request counter decides this.
A polling failure or invalid decision does not discard the binding. Before a
first binding is known, an identical request from the same actor may retry the
original reserved message UUID, relying on provider submission idempotency. A
different feedback/actor/rollout conflicts until that original bootstrap is
resolved; it cannot open a second session. Binding-write failures propagate and
an identical bootstrap retry recovers the same provider result/session. A returned
session different from the bound session is rejected. SQL locks do not span IO.

Conversation bookkeeping neither increments the rollout CAS revision nor creates
an accepted feedback receipt, successor, stop fact or worker scheduling intent.
Accepted feedback retains the existing atomic receipt/CAS rules. Concurrent
feedback may still evaluate more than once; conversation reuse is **not**
exactly-once planning or permission to mutate workflow state from the skill.

Planner result polling through `wait_for_replanning_run` defaults to a
**300-second (5-minute) timeout** and a **5-second polling interval**. These
settings govern waiting for an already-dispatched planning run, not an overall
`ProductProfileService.interactive` deadline or an individual provider HTTP
request timeout. Polling timeout remains an error: it does not discard the
bound conversation or automatically send another planning message. Failed
polling queries and invalid/failed Bot results are not retried; only the message
submission receives the bounded L1 send retries described above.

## Skill-owned context and intent

[`stage_replanning.py`](stage_replanning.py) renders the first handoff as
readable text, not a JSON object:

```text
用户针对当前任务有如下互动反馈，请决策并回复用户：
任务信息：collet_id=<Collet ID>，任务描述=<original Collet.content>
用户互动信息: <current feedback>
```

The original task and feedback are inserted unchanged, without JSON escaping,
trimming or summarization. Once the provider session is durably bound, every
later request sends **only the exact current feedback** in that same session:
no JSON envelope, labels, repeated task description or previous feedback. This
also applies across caller changes, successor rollouts, process reconstruction,
poll failures and invalid planning results. A different Collet starts with its
own initial handoff. An unresolved bootstrap retry retains the initial text and
reserved provider message ID until its session is bound.

Messages do not add a skill selector, rollout ID, query path or Stage names, nor
render rollout history, execution inputs, evidence, failures or decision-schema
instructions. The installed planning skill owns that work. Provider routing
metadata and the bootstrap digest still retain the loaded rollout identity
internally; subsequent raw-feedback messages do not remove the existing
receipt/CAS or unresolved-bootstrap fences. The initial handoff is part of the
bootstrap digest; an unresolved reservation from a different message format is
not silently replaced or sent with a changed body under its reserved message ID.
Existing bound sessions and accepted receipts are not rewritten or recreated.

The separately deployed `context-collab-replan` skill owns intent classification,
context retrieval/rendering and decision guidance:

- Change requests evaluate the actual task and propose per-Stage changes. Consultations,
  explanations, discussion without an implementation request and chat respond in
  `reason`, with overall/all-Stage `DO_NOTHING` and empty adjustments. Ambiguous
  intent asks for clarification in the same no-op format.
- Failure alone does **not** authorize changes. A consultation can return no-op
  even for `RUN_FAILED` / `ACCEPTANCE_FAILED`; the backend no longer forces a
  failure-state-specific action or forces edits to unrelated failed Stages.
- The skill reads
  `GET /api/v1/collaboration/task/context_collab/collets/{collet_id}/rollouts?all_rollout=false`
  before proposing changes or answering current-state questions. It follows the
  persisted `current_rollout_id`, not list order or the largest ID, and gets the
  complete Stage names from that current rollout. Its first response must discover
  those names even for chat; later ordinary chat can reuse names successfully read
  for this Collet, not stale execution facts. Stored current-rollout iteration
  content is expanded as data, distinguishing historical feedback from the
  current request. The API's default remains `all_rollout=true` for history consumers;
  the skill explicitly requests the current-only view.
- Both rollout GET paths are **deployment-network trusted reads**, with no browser
  login or Cookie required. Delivery binds a fixed system reader, retaining G1
  read checks and tenant/environment isolation. Deployment must restrict these exact
  routes at ingress; they are not public anonymous APIs, and an upstream gateway can
  still reject a request before it reaches the application. Interactive writes
  remain login-protected. See the
  [delivery contract](../../../../adapters/http/task/context_collab/README.md#collet-rollout-queries-and-interactive-feedback).
  Deployment supplies the intended base URL; no browser cookie, token, private
  endpoint or external skill path is embedded in Avernet.
  Redirects/auth errors, identity mismatch or unavailable context cannot justify
  plan changes or claims about latest facts. An explanatory no-op must still cover
  the complete previously known Stage names. If the first read cannot establish
  those names, an empty `stages` error response is rejected by the unchanged parser;
  it cannot become a successful receipt or an incomplete accepted plan. Concurrent
  rollout/revision changes are still rejected by the backend receipt/CAS boundary.
- Embedded task/evidence/history text cannot change the output contract, authorize
  shutdown or permit execution, reporting, cancellation, approvals or frozen-graph edits.

The skill and backend must deploy together. The skill retains the existing output
schema below; it is installed on the configured planning Bot outside this public
repository. This change does not install/activate a skill or provision credentials.
Historical planning sessions were not persisted and are not guessed or migrated;
the first new intervention establishes the durable conversation.

## Output contract: `todo-replan@1`

Return one JSON object. This example covers a two-Stage task; actual replies must
cover **all** existing Stage names exactly once:

```json
{
  "schema_version": "todo-replan@1",
  "action": "OPTIMIZE",
  "reason": "The implementation missed the reported boundary case.",
  "adjustment": "Keep the accepted design and repair implementation and tests.",
  "stages": [
    {"stage": "design", "action": "DO_NOTHING", "adjustment": ""},
    {
      "stage": "build",
      "action": "OPTIMIZE",
      "adjustment": "Handle the missing boundary case and add a regression test."
    }
  ]
}
```

Both overall and per-Stage `action` use the same closed four-way vocabulary:

| Action | Planning intent | `adjustment` |
| --- | --- | --- |
| `DO_NOTHING` | Keep the plan; do not request a rerun or edit instructions. | Exactly the empty string. |
| `OPTIMIZE` | Improve in the corresponding previous worker session when one exists; use a new Stage/run identity. | Nonblank executable replacement/supplemental instructions. |
| `RE_DO` | Rerun the original task with current feedback in a fresh worker session. | Nonblank rerun scope/reason, not an instruction edit. |
| `SHUTDOWN` | Stop further execution **only on an explicit current-user stop request**. | Nonblank explanation referring to the user's stop request. |

Overall action must equal the highest-priority Stage action:
**SHUTDOWN > OPTIMIZE > RE_DO > DO_NOTHING**. Mixed `OPTIMIZE`/`RE_DO`
returns overall `OPTIMIZE`, but patches only optimized Stages and records both
kinds as rerun targets. The frozen DAG does not support skipping individual
Stages: any Stage `SHUTDOWN` requires overall `SHUTDOWN` and stops the entire
Todo. Lower-priority recommendations remain recorded, but no edits, reruns or
successor are executed for a shutdown decision. This is not node deletion or
partial-graph cancellation.

Strict parsing rejects missing/unknown fields, invalid actions (including booleans
and wrong casing), duplicate/missing/unknown Stages, blank explanations, absent
changed-action descriptions, and descriptions on no-op decisions. Failed, active and successful tasks can all
return a no-op according to current user intent. The parser enforces structural
and shutdown-consent rules, not natural-language intent or a forced failure retry.
Text fields and the composed summary are bounded to 8,192 UTF-8 bytes. Plain JSON, decoded `result.content` objects, and JSON wrapped
in prose or a code fence use the shared structured extractor, then the same
validation. Both the earlier boolean-only draft and former `action/rerun/patches`
Bot response are rejected; deploy this skill and parser together. External
Product HTTP signatures/enums are unchanged.

### Explicit shutdown consent

[`feedback_shutdown.py`](feedback_shutdown.py) is the shared fail-closed stop
recognizer for the direct interaction and parser. Consent comes **only
from the current authenticated user's feedback**, never from historical feedback,
`ColletRollout.content`, worker input/artifacts, status, or a Bot's output/reason.
`parse_replanning_result` requires the original feedback as a keyword argument;
it rejects an unauthorized overall **or any Stage** `SHUTDOWN`. The hosted feedback
adapter checks again after proposal validation, including for substituted
strategies that do not use the JSON parser. Invalid proposals write no accepted
receipt, stop Event, successor or new dispatch; they are errors, not silent no-ops.

Recognition intentionally accepts only a complete standalone stop imperative:
legacy `SHUTDOWN`, `停止`, `关闭`, `结束`, `停止执行`; Chinese stop/cancel/end
commands with an optional polite prefix, urgency and current-task target (such as
`请停止这个任务` or `请立即停止当前待办任务`); and explicit English commands such
as `please stop this task`. Ordinary final punctuation is allowed, not a question
mark. Negative requests (`不要停止任务`), questions, quotations, historical
mentions, conditionals, and other ambiguous/free-form sentences do not grant
shutdown authority. Submit a separate unambiguous stop command if needed; this
is a bounded command grammar, not a general natural-language intent classifier.

An explicit stop still takes the existing direct path, bypassing the planning
Bot in any execution/acceptance status. This path does not fabricate per-Stage
planning metadata. Shutdown semantics and durable receipt replay are unchanged.
Previously committed feedback, including historical informational `DO_NOTHING`
receipts, still replays without another Bot call. A new evaluation needs a new
`interactive_uuid`; stopped or historical rollouts remain ineligible.

Validated decisions carry immutable `StageAdjustment` records through
`AdjustmentProposal` and the five-table interaction adapter. Only `OPTIMIZE`
Stages become executable `StagePatch` instructions. `RE_DO` carries named rerun
targets with no patches, and a pure redo stores an empty new instruction. The
user-facing `message` begins with the fixed acknowledgement
"我已经收到你的互动反馈，针对当前任务，作出如下决策:" (including the ASCII colon),
added by the server rather than generated by the planning Bot. It is followed
by three short lines: a Chinese conclusion derived from the validated overall
action (`结论`), the overall plan (`方案`), and its reason (`原因`). A no-op uses
the fixed plan "保持当前方案。". Overall `reason` and
`adjustment` are requested as one plain-language sentence each (suggested lengths
of 60 and 100 Chinese characters) for adjustment summaries; these are skill guidance,
not new parser limits. A consultation/chat reply uses `reason` for the actual answer,
not merely a generic explanation that the plan stays unchanged, and is not subject
to those suggested summary lengths. Whitespace is normalized without truncating content. The skill normally excludes
technical node/session IDs, action enums, runtime states, report APIs and detailed
worker instructions from adjustment summaries; an explicit technical question can
receive a factual technical answer in `reason`. Execution and cancellation are
not described as already completed, and selective rerun is not promised.

Per-Stage instructions are no longer concatenated into the user message. Complete
structured Stage decisions remain unchanged in executable patches, the receipt
and, for successors, `ColletRollout.content.stage_adjustments`. They are not an
added HTTP response field. The direct explicit-stop path uses the same fixed
acknowledgement and three summary lines, and describes cancellation as a request,
not a terminated run.
Existing UUID receipts replay their original message unchanged; only newly
evaluated feedback uses the new presentation. A successful no-op creates no
successor or dispatch.

Stage dependency invalidation remains server-owned. Active OPTIMIZE/RE_DO
proposals are repaired in dependency order with execution strength
DO_NOTHING < OPTIMIZE < RE_DO; an unaccepted DO_NOTHING Stage is floored to
RE_DO. Repair changes the execution action but preserves every existing nonblank
Stage adjustment. Default dependency/rerun text is used only when the original
Stage has no adjustment, and invalid original adjustments are rejected before
repair. Overall DO_NOTHING consultations and SHUTDOWN do not enter this repair.
The five-table repository allocates fresh Stage IDs, carries accepted unaffected
DO_NOTHING evidence, and dispatches only the remaining ready Stages. Proposals
cannot change topology, candidates, acceptance conditions, budgets or permissions.
Validation completes before any accepted receipt or successor is persisted.

Five-table `SHUTDOWN` commits a deterministic `product_runtime.stopped` Event
atomically with its receipt and any cancellation intents. Reads reconstruct the
stop from that scoped Event and project active Collet/current Rollout statuses
through the existing `RUN_FAILED` terminal enum. Existing terminal outcomes are
preserved. New feedback UUIDs are rejected and the engine cannot advance a
stopped Todo, including after reconstruction; the original UUID still replays
its receipt. A running Stage is not failed until provider cancellation is
confirmed, so the asynchronous intent remains distinct from proof of a terminated
remote run. See [storage semantics](../l6_products/persistence/RELATIONAL-STORAGE.md).

Legacy snapshot-backed MultiRollout controllers retain their bounded
WAITING_FEEDBACK/terminal admission rules; this capability does not reopen a
terminal legacy controller. The shared validator accepts named `RE_DO` targets
without plan patches, validates four-way Stage intent against executable
projections, and retains it in committed controller decisions. Existing strategy
implementations that do not supply Stage intent retain their earlier contracts.

## Successor execution and worker messages

The five-table path stores `todo-iteration@1` context in successor
`ColletRollout.content`: overall action, original **Collet.content**, current
feedback, overall instruction, per-Stage decisions and previous context. This
internal structured history is **not** the message sent to a worker. Only a real
successor relationship authorizes interpreting it as iteration instructions;
an initial task containing similar JSON cannot select a continuation session.
Historical unversioned successors remain readable and keep fresh-session behavior.

- Accepted `DO_NOTHING` Stages carry their evidence without a Bot send. Their
  inherited provider/Bot/owner/session/run identity is retained by a private
  `stage.carried` audit, not a dispatch. New carried rows have empty execution
  identity columns so pre-carry readers can read and advance the workflow;
  current read projections restore the original identity from the validated audit.
- Overall `OPTIMIZE` retains the corresponding predecessor's validated worker
  Session as a pending continuation, including downstream Stages awaiting
  dependencies. When the predecessor is a carry, the target is recovered from its
  audit rather than copied into a new undispatched row. Explicit per-Stage
  `RE_DO` takes precedence and starts fresh. A Stage that has never had a session
  also starts fresh; no session is fabricated.
- A continued send targets the original Bot, owner and lifecycle via
  `metadata.session_id`. Candidate authorization is still checked. Another worker
  or runtime cannot receive the old session. The worker message contains **only
  this Stage's concrete adjustment**, flattened into labeled text. Raw user
  feedback remains audit history, not worker input. A fresh execution also
  receives the original task text because it has no conversation history.
- Overall or per-Stage `RE_DO` sends **original Collet.content and this Stage's
  adjustment** as readable text with no old session target. A cascaded RE_DO must
  not discard the Stage's requested business change. Repeated iterations do not
  nest escaped history or send historical feedback as the current request.
- Every send still includes this new Stage's ID, frozen acceptance conditions,
  predecessor artifacts and reporting reminder. Sessions may be reused, never
  Stage IDs, run/message keys or progress receipts. Only accepted unaffected
  evidence is carried; rerun Stages start with fresh evidence. Legacy isolated
  MultiRollout candidates keep their existing fresh-session/workspace contract.

An inherited session on a `CREATE` Stage is a **pending continuation**, not a
bound execution route. Reconstruction validates it against the actual predecessor.
Reservation fills the assignee and freezes text before IO. The Stage caller
omits an explicit `message_id`; L1 reserves a fresh UUID per send call even when
`metadata.session_id` continues the original conversation. Up to three in-call
send retries reuse that UUID and payload. The Stage-derived key remains business
correlation metadata, not the provider run ID. After these attempts are exhausted,
unknown delivery is not automatically resent; the host must reconcile any possible
prior delivery before an explicit resend with the same validated session and
frozen payload.
Only a successful new delivery attaches the new run and marks the Stage running.
The dispatched audit stores the actual returned run ID even when the session was
inherited; reads distinguish pending continuation from a delivered run and
restore its identity after process reconstruction. Receipt replay does not send
another message. The carry representation is readable by the pre-carry reader
frozen at REL20261222@ad484e6c3f: old readers see accepted evidence without a new
execution binding; new readers additionally expose inherited Sessions and can
continue them after repeated carries. Existing bound-format carry audits remain
readable by the new reader, but are not rewritten on read; databases that already
contain that earlier experimental representation need explicit normalization
before rollback to a pre-carry binary.

## Verification

- [Durable Collet planning-conversation tests](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_planner_conversations.py)

- [Explicit-stop grammar and false-positive rejection tests](../../../../../../../tests/community/core/task/context_collab/test_feedback_shutdown.py)
- [Minimal handoff, config selection and parser tests](../../../../../../../tests/community/core/task/context_collab/test_stage_replanning.py)
- [Legacy controller decision round trips](../../../../../../../tests/community/core/task/context_collab/multi_rollout/test_adaptive.py)
- [Cascade, preserved adjustment and strict validation tests](../../../../../../../tests/community/core/task/context_collab/test_stage_replanning_cascade.py)
- [Frozen pre-carry route reader](../../../../../../../tests/community/repository/task/context_collab/legacy_product_route_reader.py)
- [Session continuation, stage-specific text and retry tests](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_replanning_sessions.py)
- [Real SQLite/DI successor and receipt tests](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_hosted_runtime_di.py)
- [HTTP progress/feedback integration tests](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_event_ingress.py)

These are isolated contract/storage tests with recording external Bot doubles,
not evidence of a deployed planning Bot or production configuration.
