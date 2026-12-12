# Recovery summaries on the diagnosis page

`GET /api/insight/v1/monitoring/targets/:botRef/diagnoses` returns **one row per diagnosis event**, not one per recovery attempt. The browser starts with `decision=ALERT&start=all&end=all&page=1&pageSize=20`. Explicit `all` bounds matter: omitting them retains the existing server defaults. `keyword` searches Session ID, Session Key and Trace ID, among the existing searchable fields. Result counts, pagination, time ordering and the legacy problem-type parameters keep their original meaning. This is not the space-scoped monitoring records API.

Each item may include `recoverySummary`:

| Value | Meaning |
| --- | --- |
| Missing | Older reader; do not infer whether recovery ran. |
| `{kind: "none"}` | No matching real task visible to this reader. Indistinguishable from a private task. |
| `{kind: "unavailable"}` | Failed to read the summary. The diagnosis remains readable. |
| `{kind: "task", taskId, status, phase, completionReason, effect, effectSource}` | The newest matching, visible, non-simulation task for this specific event and runtime target. |

The directory Bot check and recovery task permissions both apply. A monitoring administrator is not automatically a recovery administrator. Status and phase describe the **task**; only a judgment describes whether the **original session** recovered. A failed task with `effect=unknown` is not a verified failure to recover.

`effectSource=task` means the write-time display projection or an inline legacy judgment. For older split-artifact tasks, `reported` means the highest numeric result version for this task and event; it may lag task detail. `none` means no judgment was available. An explicit `unknown` in a current judgment takes precedence over an older report. No history rewrite or schema migration is required.

Summary reads occur after pagination: zero additional queries on an empty page, otherwise one task projection query and at most one batched historical result query. The list never reads recovery objects, timelines or audit logs. On expansion, the browser reads just the indicated task; an older server without a summary retains the legacy event lookup.

The collapsed row shows diagnosis conclusion, Session ID with session time and a single recovery progress badge. The badge uses the same label rules as the expanded task link, not a separate verdict about the original session. For example, `user_continued` reads **已让路** in both views. For `kind: "none"`, display **未开启自愈** only when the current Bot configuration explicitly disables recovery; otherwise display a dash. A missing legacy summary also displays a dash. A failed summary read displays **暂不可用**, and a visible historical task keeps its own progress even after recovery is turned off. A task can change between the page read and an on-demand detail read. Identifiers, fault labels and timestamps remain in the expanded body, not its heading.

On `GET .../targets/:botRef/status`, optional `hasDiagnosisHistory` distinguishes an unchecked, disabled Bot with no history from one with records outside the current filter. The flag is not an enrollment switch and is not derived from the visible count. Older responses without the flag keep the list available.
