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

## Readable request

[`stage_replanning.py`](stage_replanning.py) sends a human-readable instruction,
not a serialized request object. It includes:

1. Current Collet/rollout identity, status and full `ColletRollout.content`.
   Stored JSON iteration context is expanded into labeled history rather than
   nested escaped JSON.
2. Every Stage's stable name and rollout ID, status, assignee/session, dependencies,
   execution input, frozen acceptance conditions, actual acceptance results,
   artifacts and execution error.
3. Current human feedback, distinct from historical feedback.
4. For `ACCEPTANCE_FAILED` or `RUN_FAILED`, the failed Stage statuses, errors and
   failed acceptance reasons, and an explicit **mandatory non-DO_NOTHING action** rule.
5. For `CREATE`, `RUNNING`, `RUN_FINISHED` and `ACCEPTANCE_SUCCEED`, permission
   for the planning Bot to decide whether adjustment is worthwhile, including
   `DO_NOTHING`; no forced changes. Active-task prompts preserve the actual
   execution state and do not claim success or fabricate failure/acceptance.
6. Whether the current user has explicitly requested stopping this task. Without
   that request, **neither overall nor any Stage may choose `SHUTDOWN`**, even
   when the task failed or the planning Bot considers completion impossible.

The planning instruction prohibits executing work/reporting progress and treats
embedded inputs as data, not authority to change the output contract or frozen
graph. A failed Stage also triggers the mandatory rule when the aggregate has
not yet been projected to failure.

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
changed-action descriptions, and descriptions on no-op decisions. Failed tasks
cannot return overall `DO_NOTHING`; every actually failed Stage must select
`OPTIMIZE` or `RE_DO`, with `SHUTDOWN` allowed only when the current user
explicitly requests stopping. A failed aggregate with no projected failed Stage
still requires a non-no-op overall action. Active and successful tasks may keep
the plan, optimize or redo; they cannot be shut down at the planning Bot's discretion.
Text fields and the composed summary are bounded to 8,192 UTF-8 bytes. Plain JSON, decoded `result.content` objects, and JSON wrapped
in prose or a code fence use the shared structured extractor, then the same
validation. Both the earlier boolean-only draft and former `action/rerun/patches`
Bot response are rejected; install this prompt and parser together. External
Product HTTP signatures/enums are unchanged.

### Explicit shutdown consent

[`feedback_shutdown.py`](feedback_shutdown.py) is the shared fail-closed stop
recognizer for the direct interaction, prompt and parser. Consent comes **only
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
of 60 and 100 Chinese characters); these are prompt guidance, not new parser
limits. Whitespace is normalized without truncating content. The prompt excludes
technical node/session IDs, action enums, runtime states, report APIs and detailed
worker instructions from those summary fields. Execution and cancellation are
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

Stage dependency invalidation remains server-owned: a no-op downstream instruction
can still require execution. The current five-table repository starts every
successor with fresh Stage rows and reruns the workflow; per-Stage actions describe
intent and instruction edits, **not** selective evidence reuse. Proposals cannot
change topology, candidates, acceptance conditions, budgets or permissions.
Validation completes before any accepted receipt or successor is persisted.

Five-table `SHUTDOWN` commits a deterministic `product_runtime.stopped` Event
atomically with its receipt and any cancellation intents. Reads reconstruct the
stop from that scoped Event, preserving lifecycle statuses rather than inventing
a stopped status. New feedback UUIDs are rejected and the engine cannot advance a
stopped Todo, including after reconstruction; the original UUID still replays its
receipt. Provider cancellation remains an asynchronous intent, not proof of a
terminated remote run. See [storage semantics](../l6_products/persistence/RELATIONAL-STORAGE.md).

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

- Overall `OPTIMIZE` copies each corresponding predecessor Stage's `session_id`
  into its new Stage row, including downstream Stages awaiting dependencies.
  Explicit per-Stage `RE_DO` takes precedence and starts a fresh session. A Stage
  that has never had a session also starts fresh; no session is fabricated.
- A continued send targets the original Bot, owner and lifecycle via
  `metadata.session_id`. Candidate authorization is still checked. Another worker
  or runtime cannot receive the old session. The worker message contains **current
  user feedback and only this Stage's `adjustment`**, flattened into labeled text.
  A workflow-rerun `DO_NOTHING` Stage keeps its existing instructions rather than
  receiving a different Stage's optimization. A never-executed Stage also receives
  the original task text because it has no conversation history.
- Overall or per-Stage `RE_DO` sends **original Collet.content and current user
  feedback** as readable text with no old session target. Repeated iterations do
  not nest escaped history or send historical feedback as the current request.
- Every send still includes this new Stage's ID, frozen acceptance conditions,
  predecessor artifacts and reporting reminder. Sessions may be reused, never
  Stage IDs, run/message keys, progress receipts or old evidence. Legacy isolated
  MultiRollout candidates keep their existing fresh-session/workspace contract.

An inherited session on a `CREATE` Stage is a **pending continuation**, not a
bound execution route. Reconstruction validates it against the actual predecessor.
Reservation fills the assignee and freezes text before IO. Every actual send
omits `message_id`, so the provider generates a fresh UUID even when
`metadata.session_id` continues the original conversation. The Stage-derived key
remains business correlation metadata, not the provider run ID. Unknown delivery
is not automatically resent; the host must reconcile any possible prior delivery
before an explicit resend with the same validated session and frozen payload.
Only a successful new delivery attaches the new run and marks the Stage running.
The dispatched audit stores the actual returned run ID even when the session was
inherited; reads distinguish pending continuation from a delivered run and
restore its identity after process reconstruction. Receipt replay does not send
another message.

## Verification

- [Explicit-stop grammar and false-positive rejection tests](../../../../../../../tests/community/core/task/context_collab/test_feedback_shutdown.py)
- [Prompt, config selection and parser tests](../../../../../../../tests/community/core/task/context_collab/test_stage_replanning.py)
- [Legacy controller decision round trips](../../../../../../../tests/community/core/task/context_collab/multi_rollout/test_adaptive.py)
- [Session continuation, stage-specific text and retry tests](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_replanning_sessions.py)
- [Real SQLite/DI successor and receipt tests](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_hosted_runtime_di.py)
- [HTTP progress/feedback integration tests](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_event_ingress.py)

These are isolated contract/storage tests with recording external Bot doubles,
not evidence of a deployed planning Bot or production configuration.
