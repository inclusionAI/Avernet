# TC diagnosis and recovery records

The authenticated TC surface adds `GET /monitoring/records` and
`GET /monitoring/records/:recordId` under the existing monitoring prefix.
Both require `spaceId` and current space membership. The existing owner-only
task-list visibility policy is retained; space membership alone grants no access
to another Owner's records. Existing ClawWeb endpoints are unchanged.

The list accepts `botId`, `env`, `status`, `conclusion`, `effect`, `needsOwner`, `succeeded`, `start`, `end`,
`page` and `pageSize` (10/20/50). No keyword search is provided. Dates use epoch
milliseconds with inclusive start and exclusive end, applied to diagnosis time
or task creation time when a task has no matching diagnosis. Status additionally
supports `not_created` and `not_needed`. Filters execute before SQL pagination.
Conclusions are facets of the visible Bot/date scope, independent of selected
status, effect and conclusion.

`needsOwner=true` selects tasks waiting for Owner approval or feedback
(`waiting_owner`) together with tasks already completed through Owner handoff
(`completed` with `completionReason=owner_handoff`). It combines with the other
filters before counting and pagination. Task statuses remain unchanged: a handoff
is terminal, while a waiting task can resume after Owner action. `false` or omission
adds no Owner-action condition. Result notices, automatic execution and failures
alone do not qualify.

`succeeded=true` selects completed tasks with a reported `recovered` effect,
excluding tasks that yielded to user continuation (`completionReason=user_continued`).
It combines with the other filters before counting and pagination. `false` or
omission adds no success condition. The raw `effect=recovered` filter still
includes yielded tasks with that reported effect; neither their status nor
their stored result is rewritten to classify the list.

Each diagnosis without a matching recovery task remains a record. A matching
task replaces that diagnosis-only row; multiple tasks for one diagnosis remain
separate real tasks. Standalone/historical recovery tasks remain visible.
Normal requires an explicit PASS, completed task and no fault label. Missing
classification is never normal, and UNRESOLVED remains unclassified diagnosis
(`未判定`). A normal diagnosis without a task is `not_needed`; another diagnosis
without a task is `not_created`. Neither fabricates a Task ID or recovery effect.

Recovery effect reads `insight_monitoring_diagnose.latest_recovery_effect`.
It represents the diagnosis's latest accepted, non-stale result, not an independent
historical effect for each task. If a diagnosis has multiple linked task rows,
they share this effect while keeping their own statuses and task IDs. It may lag
the live task judgment until report delivery succeeds. A missing field value or
unlinked task means unknown; a diagnosis-only row still has a null effect.
The query never reads task artifacts or recovery result histories.

The `not_created` status filter selects only abnormal or unresolved diagnoses
without a task; `not_needed` selects normal diagnoses without a task. Detail queries additionally constrain the
unique diagnosis/task ID before association. The unknown-effect filter excludes
tasks explicitly closed as no-recovery-needed, matching their display label.

Diagnosis detail links remain valid after a recovery task is created. The original
diagnosis record ID resolves to the newest matching real task, if any; list rows
continue to use their exact task IDs. The current Owner and target scope apply
to both forms.

## Query execution

The scoped projection includes the stored latest effect together with record
metadata. All filters, including effect and `succeeded`, use this single query
path before counting and paging. The selected page and its bodies are read in
one SQL statement. No array expansion, version ranking or read-side parsing is
needed. Diagnosis conclusion options remain independent of status/effect filters.

The existing scope and unique indexes are retained. The field is maintained
atomically with the original history by the result receiver; notification,
recovery execution and task detail contracts are unchanged. Historical per-task
reports remain in the array for consumers that need them.

Before deploying this reader, provision the column, deploy the writer to every
instance using the shared diagnosis table, and backfill/verify historical values.
See [latest-effect rollout](session-recovery-api.md#最新恢复效果字段发布).
There is no missing-column or history fallback in the reader.
