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

Recovery effect uses the highest reported result version for the exact task
from the existing diagnosis result history; it may lag the task detail until
report delivery succeeds. No result means unknown for an existing task, and
null for a diagnosis-only record. The query never reads all task artifacts.
The result receiver also maintains `latest_recovery_effect`, but these reads
continue using history until backfill is complete and a separate reader PR is
merged and deployed. No read-side field/history fallback is introduced. SQL narrows both source tables to current visible targets and
Owner before association and JSON result expansion.

The `not_created` status filter selects only abnormal or unresolved diagnoses
without a task; `not_needed` selects normal diagnoses without a task. Detail queries additionally constrain the
unique diagnosis/task ID before association. The unknown-effect filter excludes
tasks explicitly closed as no-recovery-needed, matching their display label.

The deployed OceanBase access parser rejects JSON_TABLE. The MySQL/ZDAS path
therefore expands the already-scoped JSON history with a recursive CTE; SQLite
uses json_each. A database recursion limit fails the read rather than silently
truncating history or fabricating an outcome. No recursion configuration changes
are introduced.

Diagnosis detail links remain valid after a recovery task is created. The original
diagnosis record ID resolves to the newest matching real task, if any; list rows
continue to use their exact task IDs. The current Owner and target scope apply
to both forms.

## Query execution

Counting and paging use scoped record metadata, without diagnosis bodies or
recovery histories. The selected page and its bodies are read in one SQL
statement. Ordinary list and detail requests resolve the latest reported effect
from only those returned histories; task IDs match case-sensitively and the
highest result version wins, independent of array order.

Effect filters (including `succeeded`) first apply the other record filters,
then expand only candidate task histories and rank matching results once before
counting and paging. MySQL-compatible connections use the supported recursive
CTE, carrying each history through its expansion; SQLite uses `json_each`.
Diagnosis conclusion options remain independent of status/effect filters and do
not read bodies or result histories. Storage, callback writes and indexes are
unchanged.
