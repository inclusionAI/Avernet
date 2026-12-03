# Todo progress projection coverage and incremental summary

> Date: 2026-12-03
> Status: implemented locally; environment acceptance pending

## Problem

The periodic Todo child-step projection had three coverage gaps:

1. It scanned `in_progress`, `pending_action` and `interrupted` Todos even
   though only `in_progress` has a continuously running Bot session.
2. Every tick fetched the same oldest `batch_size` Product-bound Todos, so
   later eligible Todos could starve indefinitely.
3. The persisted stage cursor stored the last message id and digest, but the
   summarizer received the provider's entire bounded message window. New
   summaries therefore depended on a whole-window digest instead of the
   messages after the cursor.

Stage selection also used the first live node in the current rollout. A
rollout contains all configured nodes, so a placeholder or an earlier live
node could win over the actually running node.

## Solution

### Eligible Todos and full coverage

- `TodoProgressProjectionService.execute_once` scans only
  `TodoStatus.IN_PROGRESS`.
- `TodoRepository.list_product_todos_by_statuses` accepts a non-negative
  `offset` and keeps the existing deterministic order
  (`gmt_create`, row id).
- The scheduler persists the next scan offset in the distributed cache under
  `todo:progress-projection:scan-cursor:<env>:<tenant>`. A full page advances
  the offset; a short page resets it to zero. The distributed projection lease
  serializes the read/process/write sequence.
- This is a repeated-fair pagination pass, not a fixed prefix: every eligible
  Todo is inspected within `ceil(total / batch_size)` ticks, then the pass
  restarts.

### Current stage and rollout isolation

- Stage selection prefers `RUNNING`, then `REVIEWING`, then `CREATE`, and
  within one status prefers the later node in workflow order. It falls back to
  the latest finalizable stage only when no live stage has a session.
- Progress steps and scan cursors remain keyed by `(todo_id, stage_rollout_id)`.
  A rerun creates a new `stage_rollout_id`, a new cursor and a new step id, so
  old rollout steps stay historical and the new rollout starts from its own
  session beginning.

### Incremental and idempotent summary

- The provider returns a bounded latest window (`message_limit`, max 200). The
  service locates `cursor.last_message_id` inside that window and passes only
  the messages after it to the LLM.
- If the cursor message is no longer inside the window, the bounded window is
  treated as new because the provider contract cannot prove earlier coverage;
  the digest still prevents an unchanged window from being summarized twice.
- No new messages means no LLM call: the cursor's `last_seen_at` is touched and
  the run reports the Todo as not updated.
- The stored digest covers only the processed delta. Same-phase updates reuse
  the phase step id, while a phase change appends one new step and completes
  the previous one.
- `occurred_at` comes from the newest message in the processed delta, not from
  the stage start time.

### Display contract

The workbench keeps rendering only persisted `TodoProgressProjectionStepRecord`
rows. Raw session messages are never promoted to child steps; they remain
available through the stage session entry.

## Acceptance mapping

| Criterion | Evidence |
| --- | --- |
| Only `in_progress` is scanned | `test_projection_ignores_non_running_todo_statuses` |
| All eligible Todos are covered | offset pagination test and scheduler cursor test |
| Current stage rather than the first stage | running-stage preference test and selection priority |
| Reruns are isolated by rollout | `test_rerun_stage_uses_a_new_rollout_cursor_and_keeps_old_steps` |
| Only incremental messages are summarized | `message_counts == [1, 1]` and cursor tests |
| Repeated scans are idempotent | unchanged-window test and phase upsert test |
| Child steps are layered under stages | existing `test_progress_uses_only_persisted_summary_steps` |
| Summary time follows the message | `occurred_at` assertion in the incremental test |
| No raw-message fallback | existing persisted-only projection tests |

## Compatibility and risk

- No schema change. The scan offset is operational cache state and safely
  restarts from zero after cache loss or process restart.
- The one-minute default interval and 20-row page keep each tick bounded while
  the offset pass still guarantees eventual coverage.
- When more than `message_limit` messages arrive between ticks, the fallback
  summarizes the latest bounded window; full historical replay remains a
  provider capability gap, not a silent raw-message display path.

## Validation

- Focused unit tests for the projection service, scheduler and repository page.
- Backend SAST/lint and the affected Todo test suites.
