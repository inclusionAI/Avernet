# ClawInsight session recovery

### Agent investigation input

The recovery bootstrap is a model-input projection, not the persisted Task or public detail view.
It omits the upstream `diagnosis` narrative, including copies in the created event. The original
request and creation audit remain unchanged in storage and user-facing APIs. Every stage,
Owner continuation, closeout and effect recheck consumes the same projection.
Session/trace/runtime identities and supplied fault/diagnosis timestamps remain available.
`error_location`, `tc_fault_label` and preselected handbook chapters are upstream hints, not
verified fault facts. Missing or ambiguous locators must not be replaced by a later failure or
Task creation time. The Agent reads the original task and receipts before choosing intervention;
unresolvable scope follows the existing insufficient-evidence contract. Recovery runtime/log
contexts do not use the diagnosis narrative as a concrete error-text query.

Self-healing is a ClawInsight business workflow. Every task starts an independent Agent to assess the diagnosis and current evidence, choose a targeted message, observe ongoing progress, or form an environment repair plan. If advice does not resolve the original problem, the Agent submits one complete environment repair plan. Owner cooperation belongs to that plan. The service controls authorization, stores the execution record and reports effect-wait expiry and terminal results to monitoring.

## Existing architecture

- `SessionRecoveryTaskService` owns assess/observe/plan/apply/verify, Owner decisions and separate Owner/effect deadlines. Initial message attempts use the existing audited tool ledger.
- `SessionRecoveryAgentService` uses existing `BotRuntime`, target resolution, AIS dispatch, workload tickets and `RepairRepository` tool audit. No independent MIST client, Bot connection stack or database is added.
- `AgentExecutionService` and the execution monitor serve both Repair and self-healing. Business services keep their own state transitions. Base callbacks use a trusted, injected handler; a fixed execution Step retains its own attachment contract after business stages advance.
- OCB composes internal dependencies and the existing `DingTalkSender`; business notification content is injected into its shared sender. Public services do not select BaaS versus legacy Arca.

AIS stop requests use `jobId` and the original submission user as `userNumber`, with the configured token. The Step dispatch receipt records `submittedBy`; existing tasks without that receipt retain their original task-level submission identity (recovery target owner, full Repair or analysis creator). The current administrator is not a substitute submission user. Stop failures retain bounded, redacted platform error codes/messages. A successful stop request is not proof of remote termination: lease reconciliation and the existing retry fence still require the old job to be terminal before replacing a recovery execution.

## State and evidence

Tasks use existing `ce_tasks` and `ce_steps`. Task extension JSON retains current execution identity and bounded state. Business phases use `ce_steps`; phase reports, complete plans, judgments and Owner decisions use the existing object store with immutable digest references. The timeline combines phase reports, tool audit and result-delivery acknowledgments. Full bounded source reads and operation receipts live in the existing tool audit; the timeline and judgments refer to their IDs. The Owner page loads full evidence on demand. Evidence redaction retains diagnostic message text while removing credentials and PII.

Agent bootstrap retains every evidence entry and its original IDs. Repeated successful `trajectory_read` index pages (`read_scope=traces`) with truncated JSON excerpts may replace only that excerpt with a plain-text `same_content_as` reference to the first equivalent evidence entry and the current `recorded_at_ms`. The reference includes its own `tool_call_get` lookup and fits the existing AIS closeout 400-character text budget. Complete short JSON excerpts remain unchanged so the existing closeout fact filter can still compact them without expanding context. Each eligible entry also exposes its own `recorded_at_ms`, including the first. Equality uses the complete audited request and result, excluding only request `clientRequestId`, its derived `requestDigest`, and result `recorded_at_ms`; it also requires the same execution, authorization scope and preceding write. Pagination, coverage, sources, event timestamps and fields beyond the displayed excerpt remain significant. Content/observation reads, writes, failed or incomplete receipts and unaudited legacy evidence are not deduplicated. Full receipts remain available through the existing task-scoped `tool_call_get`; task detail, persistence, result callbacks and evidence validation keep the original evidence. Only the verified bootstrap read opts into retaining already-loaded audit references and comparing bodies, adding no database or remote reads. Ordinary task reads, maintenance batches, heartbeat and mutation hydration do not retain these references or deep-copy them. It does not impose a new total evidence limit or change the existing per-excerpt display limit.

After a message attempt has been accepted or remains uncertain, a recovered observation with unconfirmed delivery stays running until delivery is confirmed or the existing observation deadline is reached. Recovery remains `recovered` while waiting. The service enforces this for initial and approved-plan messages using existing send audits; runner polling does not resend advice or reset deadlines. Observation expiry preserves confirmed recovery, while unknown effects keep the existing `waiting_effect` behavior. AIS execution limits, cancellation and user-continuation/Owner exit rules remain effective. TE AIVision traces can arrive late; absent traces do not prove non-delivery or independent recovery.

Task status and recovery effect are separate. A channel accepting a message is not delivery evidence. Only a marked user message in the original session proves delivery. Agent response and recovery require semantic judgment with stored evidence; environmental write success does not prove recovery.

Original-session matching accepts Engine-added metadata and timestamp prefixes. Bounded reads retain all matching record IDs, including repeated records, so delivery evidence does not conceal lower-layer duplication. The fixed read-only program is compressed for the existing BaaS command limit after runtime-user wrapping.

Live OC/CC and NAS pages continue at the first unreturned record when the byte budget is reached. Successful session-read audits also produce transient `sessionReadCoverage` in bootstrap and `session_read_coverage` in read receipts. These merge the actual provided line intervals per physical session and show gaps only between provided intervals. Display lists are bounded and mark truncation. They do not assert EOF, complete history, model comprehension or absence of user continuation. The projection reuses already-loaded audit calls, is not persisted in task configuration and adds no remote reads or intervention/report gates.

CC session-read receipts may include bounded `url_argument_comparisons` for literal HTTP(S) arguments with credential-bearing query parameters. A match or mismatch compares credential values only when a unique source in the same contiguous turn and a literal tool argument identify the same origin, path and non-credential query parameters. Each finding identifies the tool-call position and, when paired, the source line. An unavailable or absent finding leaves the comparison unknown. The reader derives these facts before redaction without issuing a request. Receipts contain no raw values or fingerprints in the comparison. A comparison does not establish that a request ran, succeeded or that the source URL is valid.

The internal trajectory provider can attach bounded event counts and the latest ingested event metadata to live trace-list summaries. These are optional reading hints, not business results or evidence of complete upload. A failed optional metadata query is explicit and does not discard the trace list. Frozen historical reads omit the live index. Compact worker receipts retain their actual read scope, session ranges, event metadata and content cursors; full redacted page contents stay in the existing local receipt artifact.

Debug performs no actual message or environment mutation. Approval binds one complete plan, rather than individual commands; automatic mode still waits for necessary Owner cooperation. Environment writes pass the existing audit ledger and enforce the current execution and approved plan. Agent-selected conversation messages do not require environmental approval, but remain audited writes with one initial delivery attempt, target validation and no blind replay of unknown outcomes.

A plan identifies the intended adjustment, scope, primary actions, risks, verification and Owner cooperation. Concrete Shell commands and Engine requests are optional implementation references. During execution, the Agent supplies actual commands or requests under an approved action ID, can complete several steps and adjust execution details from current evidence without changing the plan's direction or adding actions outside its scope. The service validates the current approval, execution, frozen target and declared engine capabilities, and audits every actual request and receipt; it does not require equality with reference commands or API payloads. A new request ID identifies a new step or adjusted attempt; the same ID still cannot identify different requests, and unknown write outcomes cannot be blindly replayed. The Owner page shows the readable plan and primary actions first, with technical references, basis and verification details collapsed by default.

Bootstrap publishes `planProtocol.allowedOperations` from the same definition used to validate action scopes. Cron enable/disable uses the `cron.update` business scope and the exact Cron ID; its actual request must still use the target's declared adapter endpoint. Missing or malformed scope fields and unknown operation names return 422 with correction guidance, allowing the existing bounded result-correction loop to resubmit the plan before approval without executing operations. Protected MCP/Skill changes and execution requests outside the approved action or target remain forbidden with 403.

Owner waiting and effect waiting have separate deadlines. The AIS execution deadline can release the execution while preserving the Owner-waiting business task. A later decision creates a new execution for that task; an in-window decision continues the current execution. Effect waiting resumes the paused phase after reading new records, without resending initial advice. Old execution reports cannot overwrite new execution state.

The Owner-wait writer records `ownerDeadlineAt` once, 24 hours after the current permission request or pending plan is persisted. Heartbeats and notification updates never extend it. Its independent release retains the old wake-up calculation; enforcement and `owner_expiry` projection are enabled by the separate consumer release after operators backfill existing waits.

Migration 169 adds only `maintenance_kind` and the `(control_plane_env, maintenance_kind, next_check_at_ms, task_id)` index to the recovery schedule table. The classification describes the earliest outstanding obligation (`normal`, `owner_expiry`, or terminal `cleanup`), not a business command. Execution capacity, effect-resume slots and card updates remain independent facts. No public Task/Step column is added.

The expiry consumer uses the existing scheduler route (`all` or the exact Owner/Bot/target-environment whitelist). Only routed waits can newly expire. Both periodic maintenance and Owner feedback recheck the latest wait identity, fixed deadline, current time and route under the Task lock. The route is revalidated at commit, after artifact preparation. An expired callback commits the cancellation before returning HTTP 409; it cannot roll back cancellation or revive the Task. Already confirmed receipts retain their existing idempotency.

Expiry uses `canceled` and `completionReason=owner_timeout`, retaining the existing recovery judgment. Pending permission requests become `expired`. Their existing DingTalk card receives only disabled-button fields and the label `自愈已过期`; the webpage disables permission/plan actions with the same label. A previously confirmed permission receipt remains processed when a later plan expires. No new plan-approval card is introduced.

Terminal-card work is persisted in Task config and reuses schedule cleanup. Updates are idempotent, use at most two concurrent requests, and back off from 30 seconds up to 30 minutes without the ordinary card-send three-attempt ceiling. Failures retain the work across restarts; cleanup never creates a new card. A slow older create re-arms the terminal update, preventing it from leaving an expired card actionable. AIS/card RPCs run outside database transactions. Already committed terminal cleanup continues after removing the Bot from the route. The schedule row is deleted only when actual execution exits, effect slots and required card updates are all settled.

The new-table maintenance segment uses three separate indexed keyset ranges, a fixed cutoff, at most 100 raw candidates and a 60-second round budget. Initial row shares are 60 normal / 20 Owner expiry / 20 cleanup, with unused shares borrowable. Initial processing-time shares are 30/15/15 seconds, checked between operations; an in-flight bounded external request can finish beyond that boundary. Per-class raw cursors and an in-round Task set prevent filtered pages or reclassification from repeating work. Historical Owner expiry therefore cannot consume the other classes' row shares. Gray rollout still retains the legacy Task scan for other Bots; only full migration removes that scan.

Historical permission deadlines use the current request's `createdAtMs + 24h`. Current-format unapproved apply plans may use the first apply Step's persisted creation time only where the once-only submission/Step-creation invariant is verified. Missing or conflicting provenance must be resolved before cutover; Task modification time is never a wait start. Operator SQL covers both missing schedule rows and existing rows needing deadlines/classification. Live newer versions are not overwritten. Rollback never revives Tasks that have already expired or erases newer schedule work.

### Maintenance coordination

The host schedules recovery maintenance every 120 seconds. The public assembly
uses the [Shared database lease service](../../../shared/README.md) and independent
`clawweb_distributed_locks` table. Only the holder for the control-plane environment,
scene `session_recovery_maintenance`, tenant `__global__`, resource `scan`, enters
the original scan. Unclaimed contenders never query `ce_tasks`. The lease lasts
120 seconds and renews every 20 seconds. Database time governs ownership and the
minimum 120-second acquisition interval measured from the scan start; quick release
does not let a staggered replica immediately repeat the scan.

A lost lease stops subsequent pages and maintenance actions. Renewal and release
both check the acquisition token and current version in SQL. The lease wraps
the status-based candidate scan and maintenance actions described below. No
Workflow repository, journal, new index on task tables, or separate maintenance
queue is used. Provision schema v158 before rollout; absent or incompatible lock schema
fails closed without request-path DDL or unlocked fallback.

Repair's existing fixed logger, field whitelist and output paths are unchanged.
Each acquired scan emits `scan_started` / `scan_completed` using `stateVersion`
for its acquisition revision, `environment`, and `elapsedMs` on completion.
Instance/PID/timestamp remain supplied by the existing logger. Completion is
recorded before lease release; skipped contenders remain silent. Failures retain
the existing bounded redaction and error fields.
Task-level row locks, versions and execution leases remain necessary for callbacks,
user operations and takeover overlap. Result delivery starts immediately after commit; execution monitoring keeps
its existing schedule. Newly created tasks and Owner confirmations still dispatch
directly; persisted retry deadlines and other maintenance work wait for a later scan.

### Automatic effect resumption

The existing recovery maintenance scan resumes the same task and observation phase.
The first wait starts the total window; the latest wait starts the next interval.
A round is available only if the next possible start is strictly before the end
of the window and the round budget has not been used. If no round can fit, an
unresolved wait closes with effect `unknown` once in-flight work has settled.
Execution failures within a round keep the existing execution retry policy.

Enable this per control plane with `ce_app_config.session_recovery_effect_resume_pre`
or `session_recovery_effect_resume_prod`. The enabled record holds integer
`concurrency` (1–10), and may set `intervalSeconds`, `windowSeconds` and
`maxResumes`. Older enabled records default the new fields to 3600, 86400 and 3.
An absent or disabled record leaves automatic resumption off. A busy environment
or an interval that has not elapsed does not make a task eligible for offline
recheck. A reserved or active round occupies its slot until its AIS steps settle.

Maintenance selects active task statuses plus `settling`, with no card-sync or
resume-slot JSON search. A short page is processed completely and then ends the
scan. Owner cards are sent/updated by normal state changes and callbacks; periodic
maintenance does not compensate failed or interrupted card synchronization.

`settling` is only the `ce_tasks.status` scheduler value for a terminal business
task that still owns an automatic-resume slot. Its JSON/API status remains
`completed`, `failed` or `canceled`, and result publication keeps its original
timing. Once AIS termination is confirmed, the same transaction clears the slot,
restores the column's business status and increments the state version, fencing
stale result-delivery snapshots. Disabling resumption still permits slot cleanup.

Upgraded workers use the same maintenance path for all tasks, regardless of
creation time. Existing active tasks remain discoverable. Pre-upgrade terminal
rows with a resume slot are excluded from the status-only scan; their AIS work
can finish through the shared execution monitor and callbacks, while historical
slot markers may remain. These executions can overlap newly scheduled rounds,
so actual AIS concurrency may exceed the configured resume limit during rollout.
This transition does not require draining legacy slots and adds no compatibility
scan, rollout configuration or automatic historical-data migration.

### Historical effect recheck

The local operator scans the requested creation dates and schedules individual
read-only executions. It uses the same live resume policy as online maintenance.
The backend rechecks policy, task ownership, current execution and the latest
diagnosis result before accepting and before saving a conclusion. The original
task state, phase, completion reason and creation time are preserved. The AIS
run can collect evidence but cannot send messages, change the target, trigger
notifications or enter the normal repair workflow. Only a verified result is
appended at a higher version through the existing diagnosis outbox.

## Handbook and Agent assessment

Handbook content has one source: OCB `clawevolve-recovery-handbook/SKILL.md` and its topic directories, including `common/mcp/handbook.md`, `common/file-download/handbook.md` and scoped `custom/<team_key>/` content. It is packaged into the AIS Agent workspace only, not installed in the target Bot. The public catalog retains references without internal professional content. Each diagnostic category can select several candidate chapters, and several categories can share the same chapter. The Agent reads the applicable content based on the diagnosis and actual failure; a category match is not evidence of a particular cause.

Creation freezes the catalog's `handbookVersion`, `teamKey`, category and `chapters` list in the existing task history. Bootstrap reuses this snapshot on resume, without rerouting through the current catalog. Legacy v1 snapshots with a single `chapter` are exposed as a one-element list, or an empty list for null; their saved version and references are preserved, and missing snapshots are not backfilled. An empty candidate list has no generic-retry fallback; the Agent assesses the actual evidence independently. No diagnosis request fields or database schema change. Team mappings and custom routes use the existing `ce_app_config` key `session_recovery_handbooks`; see [team handbook specification](session-recovery-team-handbooks-spec.md) for matching, configuration validation, runtime file scope and rollout compatibility.

There is no direct-intervention mode or category allowlist. Initial assessment cannot modify the environment. The Agent composes the advice; the original Bot receives that text, without being instructed to install or read the handbook. Initial messages use the upstream delivery key; stable tool retries return the saved receipt. Maintenance does not generate advice.

## Investigation and intervention

The shared `BotRuntime` connection uses existing service credentials and provider composition. Engine operations do not use the product OpenAPI or acquire user delegation. Controlled Engine reads and approved writes use a declared method/path contract. TE rejects Shell before contacting the provider.

OC/CC original-session reads prefer the existing read-only Base NAS mount. Frozen identity determines the Bot namespace; the original session must have an exact file mapping. Unavailable or ambiguous NAS reads fall back to controlled Shell file reads, not session APIs. CC requires an actual SDK session mapping. Both retain bounded original records and source references.

The optional request `session_id` preserves the upstream physical transcript identity through creation, storage and Agent bootstrap. OpenClaw readers also accept the ID in a complete `agent:<agent>:cron:<cron>:run:<id>` key for legacy tasks. An existing exact index entry must agree with that identity. If the full key is not indexed, readers may open only `<id>.jsonl` in the frozen Bot's exact Agent session directory and require its first record to be a matching session header. They reject conflicting IDs, escaped paths, ambiguous NAS copies and changed mappings. They never substitute the current base Cron entry, which may already point at a later run. Message dispatch still requires the exact original key to be indexed to the same ID; reading a historical transcript does not authorize creating a new message session. This requires a backend deployment and a rebuilt self-healing runtime package, with no Base or database migration.

TE uses only the injected AIVision/TCLog trace and observation reader for original-session investigation, delivery confirmation and effect verification, with pagination and original uploaded inputs, outputs and tool records. Bootstrap disables `session_read` for TE, the Agent tool catalog omits it, and stale session-read calls are rejected before contacting the runtime. Message dispatch retains its frozen target and original session key without an additional session API query, including tasks with historical session-read receipts. Missing, delayed or truncated uploaded data is not evidence of failure. Read receipts are stored in the existing tool audit and the Agent workspace for subsequent inspection.

Engine writes include declared file/configuration, MCP, Skill package and Cron operations, with differences published by the frozen engine capability contract. OC/CC may use approved Shell when an interface is unavailable; TE has no Shell fallback. Runtime file changes do not claim to change product Desired State, asset permissions or activation records. Owner cooperation needed for those operations belongs in the complete plan.

## Runtime packages

Repair and self-healing use separate Skills and business adapters. Shared container code has one source under OCB `clawweb-skills/clawevolve-skills/clawevolve-repair/scripts/repair_runtime`; the existing packager includes it in each independent package. Professional references have one Repair source and are included in the self-healing package during packaging. Session reads and engine boundaries follow the shared investigation contract above.

Base owns package startup, the outer hard timeout and its three archives. Business wrappers keep their heartbeat, waiting and reporting protocol. Heartbeat and decision polling use 20 seconds. Credentials are removed from Base's archived task input and passed via a private file outside archive roots; business packages must not echo them into outputs.

### Task-level LLM parameters

The generic Base dispatch envelope accepts optional `runtime.llm: { model?: string, max_tokens?: number }`. When present, `max_tokens` must be an integer from 8,192 through 131,072. Omitted fields inherit the Base configuration; the override applies only to that task execution and does not change global configuration.

Session recovery sends `runtime.llm: { max_tokens: 16384 }` for every dispatch, including resumed executions and simulations, regardless of diagnostic category. It leaves `model` unset so the configured Base model remains in use. This reserves a bounded output-token budget while retaining the existing package, workload ticket, callback and business-state contracts.

Before deploying this ClawWeb caller, update the AIS Base snapshot to support `runtime.llm` and upload the rebuilt recovery Skill package containing the consumer validation. Repair/recovery overrides require the Base's complete `llm` configuration (`model`, `base_url`, and inline `api_key`); the package rejects Snapshot-only or environment-key-only defaults instead of silently ignoring task parameters. Credentials remain deployment-owned and are never supplied in `runtime.llm`. Updating the recovery Skill package alone does not provide Base support. No database migration or global model-default change is required.

## Persistence and delivery contracts

Observation `response` describes the Bot's response to this recovery message, not independent work or a reply to the user. `acted` and `replied` require `delivery=confirmed`, backed by the existing controlled read for the current delivery key; contradictory reports return 422 without changing task state. No message means `response=none`; insufficient attribution evidence means `unknown`. Recovery effect remains independent: an undelivered intervention does not prevent evidence-backed `effect=recovered`. A real user confirmation after the original fault follows the existing `user_continued` handoff even when it is part of the expected business workflow. Merely waiting for that input remains subject to the ordinary fault-recovery criteria.

Creation stores the exact event/delivery identity and request fingerprint in the existing task. Same-key changed requests return 409. Initial and subsequent sends use the existing tool audit claims; an unknown outcome cannot authorize blind replay. Bot message idempotency remains in the tool ledger. Task result snapshots are archived with existing Step reports before immediate asynchronous delivery.

During assessment, the initial recovery message can proceed after a release version change if the diagnosis did not pin a version and the resolved runtime matches the frozen target in every other fingerprint field.

Only transitions into `waiting_effect`, `completed`, `failed` or `canceled` create an immutable result snapshot. Owner waiting (including expiry), approvals, notifications, annotations and other phase changes do not generate callbacks. Repeated annotations after task completion do not create another final result.

New result snapshots include `intervention_status: none | performed | unknown`, independently of task status and recovery effect. The control plane derives it from the complete task-wide tool ledger, including previous executions and active calls. Controlled session/trajectory receipts must confirm the exact sent message; channel acceptance alone remains unknown. Successful environment execution receipts or existing validated environment-write reconciliation can confirm an intervention. Generic message reconciliation does not replace exact message-presence proof. Uncertain or partially failed writes remain unknown; verified non-execution and investigation alone do not count. Any confirmed intervention survives later failures. The computed projection is transient. Only newly created tasks record complete audit coverage in the existing context artifact; historical artifacts without this marker stay unknown when no intervention is confirmed, including tasks converted before this upgrade. The internal coverage marker is excluded from task configuration, Agent context and task detail. No Agent output, model call or table is introduced; Debug is none. The monitoring receiver accepts this field optionally and retains it in the existing result-history JSON, preserving old payloads and immutable snapshots without changing diagnosis decisions.

Each immutable result snapshot is stored in the existing object store and referenced from the phase Step report in the same transaction as the business state. The service starts asynchronous HTTP delivery immediately after that transaction commits, including completed read-only effect rechecks and explicit republication of an existing conclusion. A failed commit sends nothing. Task configuration contains no result-delivery queue, attempt counters or retry timestamps. There is no reporting scan, cursor, periodic reporting job or reporting lock.

Each result gets one initial attempt and at most three process-local retries, waiting 1, 5 and 15 minutes after failures. Retries use the same frozen snapshot. Independent newer results can be delivered while an older callback is slow or backing off. Monitoring retains its existing task-ID/result-version idempotence and selects the greatest result version; late delivery cannot replace a newer conclusion. Callback failure never repeats a Bot message or plan action.

HTTP acceptance requires a matching monitoring acknowledgment (`accepted: true`, event ID, task ID and result version). Duplicate acknowledgments are successful. Logs in the existing recovery log identify the event, task, result version, attempt, elapsed time and next retry time. Fixed diagnostics distinguish HTTP rejection (status and safe monitoring error code), timeout, network failure (safe transport code) and invalid acknowledgment. Raw response bodies, headers, URLs and exception internals are excluded. Accepted callbacks and failed audit writes are logged separately; an audit failure does not resend an already accepted callback.

Success appends `result-{version}` to the existing Step timeline. Exhaustion appends `result-stopped-{version}` with attempts and `delivery_status=exhausted`; business state and immutable artifacts remain intact. Shutdown cancels delayed retries and drains in-flight HTTP and outcome writes before closing the database. Retries are intentionally process-local: restart does not scan or replay historical results. Old pending references are ignored for sending; existing result artifacts and failure audit remain readable. A normal update archives legacy inline result snapshots and materializes historical failure events before removing old delivery metadata, without a migration scan or new callback.

Database definitions use the existing shared migration registry. Version 141 remains reserved; no new table, column, configuration or DDL is added for result delivery. The API contract is `session-recovery-api.md` in this directory.

## Manual termination

Owners and administrators can stop a running, Owner-waiting or effect-waiting recovery task through the existing task page. The service first persists `canceled`, the actor and reason, clears waiting/retry deadlines and rejects further Agent operations. The existing execution service invalidates the workload ticket; the AIS executor stops the current job. Task and execution records remain available through the same Task/Step storage.

The termination response and task detail distinguish `remote_stopped`, `remote_stop_failed` and `stop_pending`. Repeating termination retries only the remote stop and its audit, without repeating business actions or final result delivery. An AIS job ID received after cancellation is stopped and recorded against that exact execution. Late reports cannot revive the task. Already dispatched operations are not rolled back; interrupted write receipts remain unknown until independently verified.

Cancellation generates one terminal result with `status: canceled`, the existing effect/evidence and the stop reason. It does not fabricate a recovery claim or a repair failure. The monitoring receiver accepts this status using the same deduplication and delivery contract. The manual stop follows the task's existing control-plane ownership guard.

## Optional group notifications

Group delivery is a backend after-hook for saved recovery-message receipts, complete plans, execution summaries and terminal task results. It does not add Agent tools, output fields, model calls or waiting stages. Group notification events are omitted from the Agent bootstrap context.

Terminal group notices are skipped when the existing task-wide tool audit reports `interventionStatus: none`, including investigation-only completion, failure, cancellation and user handoff before intervention. This decision is independent of the recovery effect: a Bot recovering on its own does not require a group completion notice. Confirmed interventions, uncertain interventions and legacy tasks without a conclusive audit retain terminal notices. Message receipts, plans (including Owner-only cooperation) and execution summaries retain their existing notifications. Skipping a group notice does not change task state, evidence, Owner notifications or upstream result reporting, and does not claim or record a notification delivery.

Group notification enablement and route references live in each Bot's
`ce_bot_diagnosis_recovery_config.config_json.notifications.group`. Shared
webhook addresses remain in `ce_app_config.session_recovery_notification_routes`.
There is no default-group fallback. Missing/invalid settings or a failed lookup
skip the attempt without affecting task execution. Existing claims, content,
and delivery audit are unchanged. See [configuration and migration](bot-diagnosis-recovery-config.md).

The notification formatter uses existing plan, action and judgment fields and retains the task link. Message notices show the saved operation purpose and delivery-call state; the complete diagnosis and recovery message remain on the task page. Terminal notices show recorded message purposes and business summaries of audited plan actions, map `judgment.delivery` and `judgment.response` into verification lines, and display `judgment.effect` separately as the recovery conclusion. Ordinary terminal notices do not copy the long `judgment.summary`, list unexecuted plan actions as interventions, or infer recovery from task completion. Failed or canceled tasks additionally retain their ending reason. Only `recovered` receives a fixed green font tag; actual rendering must be checked in the DingTalk client.

Owner-handoff result notices explicitly identify the handoff and include the bounded saved handoff explanation so its reason and Owner follow-up remain visible. They retain the independently reported effect and clearly state that self-healing has ended. The source is the matching Owner-handoff termination event, rather than a later notification receipt or execution-release event. Other notification kinds and the existing no-intervention, routing and deduplication guards are unchanged.

The backend owns the Markdown title and bold `【】` section labels. Complete field values are redacted before being parsed with the existing Markdown parser into plain text, excluding fenced commands, HTML and images, and escaped for display. Presentation limits preserve complete Unicode characters and sentences; an oversized single sentence is replaced by a task-page reference, never a partial command or `[TRUNCATED]`. Each value and list is bounded individually so no final byte slice can swallow the recovery conclusion or task link. Agent output contracts, original Markdown and the Owner page remain unchanged.

The Webhook transport posts a Markdown message directly and checks both HTTP status and the robot result. Actual Webhooks stay in application configuration and are never passed to the Agent or saved in task evidence. Existing Owner approval notifications remain unchanged.

Notification claims and outcomes append to the existing phase timeline under the Task repository lock. The source event ID and notification kind identify a single notification attempt across repeated callbacks and workers. These facts do not increment the business-state version or enqueue an upstream task result. The after-hook performs no automatic resend of an uncertain delivery and never repeats a Bot message or repair action. A process interrupted during notification may leave an unconfirmed attempt; this optional channel does not introduce a durable message queue.

## Validation boundary

Local tests use real temporary SQLite, real session JSONL and the actual relay parsing program. Bot, AIS, model and DingTalk services are controlled fixtures. Independently packaged imports, MCP catalogs, business continuation, timeout recovery, callbacks and UI decisions are tested locally. Real Bot behavior, deployed AIS and notification delivery require the subsequent acceptance run.

## 模块与执行代码

完整 Repair 与会话自愈同属 ClawInsight 的 Repair 模块：

```text
server/services/repair/
├── common/
│   ├── agent-execution.ts、agent-execution-monitor.ts  # 执行票据、租约、心跳和外层状态核对
│   └── agent-tools/                                 # 共用受控运行操作、日志与证据合同
├── full-repair/                                     # 完整 Repair 的业务状态与方案
└── session-recovery/                                # 自愈业务状态、效果判断与方案通知
server/repositories/repair/
├── agent-tool-call-repository.ts                    # 共用幂等审计和执行租约，沿用 ce_repair_tool_calls
├── repair-repository.ts                             # 完整 Repair 的 Task / Step 转换
└── session-recovery-task-repository.ts               # 自愈任务与时间线，使用现有 Task 扩展 JSON
server/services/notifications/dingtalk-sender.ts      # 治理与修复共用的钉钉投递能力
```

公共工具不决定修复流程或批准方案；具体业务校验阶段、冻结目标和已批准操作后，调用同一工具实现。业务记录在各自任务内，操作回执进入共用审计账本。通知的鉴权、Token 缓存和投递只有一份实现；治理与自愈分别生成业务内容。内部 Host 只装配具体 Provider、轨迹读取器和运行配置。

容器端公共执行代码由 OCB 的 `clawweb-skills/clawevolve-skills/clawevolve-repair/scripts/repair_runtime/` 维护，打包时放入两种 Skill 包；Repair 与自愈分别保留自己的 Skill 和业务主流程。专业 references 在 Repair 源目录维护，打包时交付给自愈包。没有安装到目标 Bot 的自愈手册，也没有后端直接发送的默认重试分支。

Execution-scoped updates validate the execution identity inside each retried atomic change. Audit requests retain redacted business text and a canonical request digest, so a stable request ID cannot hide different advice or uploaded content. Debug follows assessment too: it records proposed advice and the decision, or a proposed environment plan, without sending messages or changing the environment.

## Execution boundaries

Agent actions bind the approved business operation and resource, derived from a reference adapter request or structured `operationScope: { operation, target? }`. For example, `cron.delete` with a cron ID cannot change to `file.delete` or another cron. Every Agent action needs this structured scope or reference request before approval; request content and auxiliary parameters may change within it. Repair and recovery share the same Agent-facing interface allowlist: MCP and user Skill reads remain available, while their mutations require Owner action through the product workflow. Cron management uses declared adapter operations, never a Shell fallback, native engine CLI/RPC or scheduling-file edits. Ordinary-file and other authorized environment actions remain available. Shared guards reject explicit managed paths and known command/interface bypasses; they do not claim to infer the complete semantics of arbitrary Shell programs.

Pre-dispatch failures are `failed` with `dispatched: false`, and do not block a later attempt. After a possible dispatch, an uncertain outcome stays `unknown`. `reconcile_write` requires the original call ID, an `applied` or `not_applied` conclusion, and successful subsequent read calls from the current execution. It appends an audit record, preserves the original unknown record, permits continuation after verification, and never automatically replays an operation. Contradictory reconciliation is rejected.


## Owner notification switch and linked task visibility

Owner DingTalk notification enablement lives in each Bot's
`ce_bot_diagnosis_recovery_config.config_json.notifications.owner.enabled`.
Only explicit `true` enables it. Shared templates/callback routes now come from
`ce_app_config.session_recovery_cards`, selected by CW control-plane environment.
Only absence of that entire entry permits the configuration boundary to read
legacy `.card`; disabled/invalid/new-row read failures never fall back. Old Owner
defaults/overrides apply only to Bots without a new-table record. Permission cards
require a template and callback route; ordinary handoff cards require a template,
and Markdown plan notices require neither. All legacy reads/format adaptation
stay in the read-only adapter behind `bot-configuration.ts`. Each attempt reads current policy;
missing/invalid settings and read failures skip sending. No skipped notice is
replayed when enabled later. Ordinary Owner handoff messages are enabled only for an explicit
`handoff.reason=owner_material_needed`, advertised in `ownerHandoffReasons`.
Other and legacy handoffs remain silent. This business reason does not add a
state or a feedback wait; the terminal transition is saved before notification
and execution fencing rejects duplicate reports. The host may inject an
original-session URL resolver; the notifier appends that link to existing
instructions without changing template parameters. Oversized combined text
points to the full checklist rather than truncating an action or URL. See [configuration and migration](bot-diagnosis-recovery-config.md).

Administrators can list all tasks linked to a diagnosis event, including private
tasks. Other users still see only their own tasks or tasks explicitly shared by
the Owner. Task detail and operation authorization remain unchanged.


## Normal completion after user continuation

When a real user continues the original conversation after the fault, the worker reports `kind=blocked`, `reason=user_continued`, the current `phase`, a `summary` and successful controlled-read `evidence_ids`. This explicit reason completes the self-healing task normally with `status=completed` and `completionReason=user_continued`, ending the current execution and clearing wait/retry deadlines. It does not run recovery actions or imply business recovery. Existing effect evidence and task-wide intervention auditing are preserved.

Bootstrap advertises `blockedReasons: ["insufficient_evidence"]` for evidence-limited closeout. Live non-Debug workers may report this reason only in pre-delivery `assess` or `plan`, with a description of the gap and saved `evidence_ids` (possibly empty). It ends the investigation with `status=completed` and `completion_reason=insufficient_evidence`, preserves any prior business effect (otherwise `unknown`), and records a termination event. It does not increment execution failures or claim no recovery was needed. Result notifications remain suppressed, including replayed hooks and historical `failure_code=INSUFFICIENT_EVIDENCE` events. Historical failed tasks are not rewritten. It does not replace observation or `waiting_effect`, authorize an Owner request, or add a task status. The completion reason is an additive value in the existing result field. Deploy the server capability before the worker package.

Both permission requests and ordinary Owner handoffs require a saved controlled scene-read reference backed by a successful operation in the task audit. Failed reads cannot independently justify either path. This checks evidence provenance, not permission semantics: the worker must establish the applicable handbook conditions from the actual inputs, identity, results and current task progress.

List and callback projections include optional `completion_reason=user_continued`. The monitoring receiver accepts it only for completed tasks, preserves it in existing history JSON and remains compatible with old payloads. UI, notifications and statistics distinguish this normal handoff from failure and from `effect=recovered`. Ordinary blocked reports describe inability to continue the recovery workflow, not an unrecovered business task. For live non-Debug tasks, an accepted or unknown initial delivery in `assess` requires an `assessment` result before observation; `observe` and `verify` require an `observation` result with the actual effect. An ordinary blocked report at these boundaries is rejected with HTTP 422 for correction, without changing state, resending guidance, or synthesizing an effect. Known failed delivery, pre-delivery blockers and an unrepairable outcome after plan analysis retain failure semantics. Explicit user continuation, proven target loss and handbook-directed Owner handoff remain available. Unknown reasons and unsupported read evidence are rejected. Deploy result validation before the updated worker package. No task-status enum or database schema change is required.

### Assessment concludes that recovery is unnecessary

During `assess`, successful controlled reads can establish that the original
task is in a normal business wait or is subject to an explicit business
exclusion. Report `kind=assessment`, `decision=no_recovery_needed`, the
decision summary and its evidence IDs. The service requires a complete audit
confirming no intervention and no accepted or unknown message delivery. It
completes the assessment with `status=completed` and
`completion_reason=no_recovery_needed` and releases the execution. The result
reports `intervention_status=none` and preserves the available business effect.
An accepted or unknown delivery continues through observation.

### No-intervention reason classification

Eligible live, non-Debug bootstrap responses advertise `noRecoveryReasons`, a
code-to-label map of five main reasons, and `selfRecoveryTimings`, a separate
map of four recovery periods. Workers add optional
`no_recovery_reason` to an `assessment/decision=no_recovery_needed` report or
inside a recovered `observation.judgment` when there has been no intervention.
The reason is explanatory metadata: it does not select a business transition,
change `completionReason` or synthesize an effect. Old reports may omit it. A recovered observation without this Task's intervention may also omit both classification fields when recovery is verified but none of the five reasons has sufficient evidence (for example, an earlier Task intervened or the recovery source is unknown). It preserves the recovered effect and explains the gap in existing summary/evidence; it does not permit an assessment/no-recovery-needed report to omit a negotiated reason. Explicit null is not omission. An unclassified observation clears any stale classification in Task JSON.
Only `self_recovered` carries `self_recovery_timing` in the same report object;
other reasons omit timing or use null. A new worker requires a negotiated timing
for self-recovery and preserves that capability in audit/retry context.

The Task service validates the enum, a successful controlled scene-read reference,
complete no-intervention audit and absence of pending delivery under the existing
version/execution checks. From the tool ledger already loaded by hydration, it
also checks factual contradictions without another database or remote read:

- Self-recovery must cite actual execution output, even if its timing is unknown.
  Cron self-recovery must cite output from the frozen original trace or
  physical transcript; indexes and later-run health cannot substitute for it.
- Known recovery-time categories require diagnosis completion and original output
  event timestamps. A read timestamp is not a recovery timestamp. All cited
  outputs preceding diagnosis cannot support an after-diagnosis category.
- Task-wide nonempty original reads provide a lower bound, not proof of effective
  fault coverage. Outputs predating every such read cannot support during-check
  recovery; retries do not reset the bound. This does not infer business success.
- A structured failure at the exact frozen fault locator in the original scene
  contradicts an unfounded-fault claim even when that read was not cited. Native
  record/observation identity disambiguates events; native event and transcript
  envelope clocks are retained separately. Nearby timestamps, ambiguous events
  and explicit foreign sessions are not associated with the fault. Unrelated
  errors and free-text summaries do not establish that a fault occurred or a
  policy applies.
- Original physical identity reuses the binding already used by session reads.
  Optional request session/trace IDs remain optional for ordinary reads; explicit
  identity conflicts cannot prove recovery. TE Cron requires the original trace:
  a shared session ID cannot identify the original run.
- Repeated and partial reads of the same event merge established failure facts.
  An unparsed text/JSON slice is unknown, not proof of success or a contradictory
  receipt. A known failed event cannot become recovery proof through a slice.
  Nonempty assistant text may itself be a real business deliverable; it is not
  automatically a successful tool execution. Session receipts are evaluated
  independently within each read: input/metadata records cannot make a known
  failed output usable or contribute its timestamp to a separate output's proof.

Missing or conflicting time evidence requires `self_recovery_timing=unknown` only
when self-recovery itself is verified. Unknown recovery still follows the normal
stage protocol. Policy applicability and same-fault recovery remain Agent judgments
supported by the existing summary and evidence references. The transient bounds
are neither persisted nor exposed in Task detail/bootstrap. Rejected reports do
not commit a classification or change the workflow phase.

The service stores `noRecoveryReason` and `selfRecoveryTiming` in existing Task JSON in
the same atomic transition. Stage reports retain the original reason in their
existing artifacts. Callback contracts and database columns are unchanged.

| Reason | Meaning |
| --- | --- |
| `policy_excluded` | The task remains blocked, but an explicit applicable policy excludes intervention. |
| `policy_allowed_degradation` | Full delivery is unmet, but the delivered result satisfies an explicitly accepted degraded standard. |
| `policy_allowed_nonblocking` | The original business proceeds or is complete without lowering its requirements; a real peripheral or execution-quality issue is explicitly allowed to remain. |
| `diagnosis_unfounded` | Evidence disproves the alleged fault, including normal completion/wait incorrectly diagnosed as failure. |
| `self_recovered` | A required original business step actually failed or was blocked, then the original Bot autonomously corrected/retried it or used an effective alternative that removed the same blocker. |

| Timing | Meaning |
| --- | --- |
| `before_diagnosis` | Recovery occurred at or before diagnosis completion. |
| `after_diagnosis_before_check` | Recovery occurred after diagnosis completion and at or before the first effective check. |
| `during_check` | The first effective check still found the blocker; recovery occurred afterwards. |
| `unknown` | Recovery and its autonomous source are verified, but its timing cannot be established. |

Policy reasons require an explicit applicable policy and supporting evidence in
the existing summary. A failed optional investigation with no business blocker
is not self-recovery and must not be called unfounded merely because the business
continued. The general nonblocking policy permits retaining optional probe
failures, redundant reads or polling only when all currently required business
steps have valid results, no business blocker remains, and correctness, data
state and required human confirmation, approval and submission were preserved.
Completion, inability to undo a write, or lack of repair capability alone is not
a waiver. Missing materials or required approvals do not meet this policy.
A real required-step failure followed by recovery is not an unfounded diagnosis.
A successful later Cron run does not prove that the original run
recovered. Missing evidence of recovery is not an unknown recovery timestamp.
Automatic recovery preserves `request.diagnosed_at_ms` from the diagnosis event's
`diagnosedAt`; `fault_at_ms` remains the original fault timestamp. Missing legacy
completion times are not inferred from fault, admission or read times. Replays
may omit the optional hint, but conflicting supplied values remain a conflict.
Bootstrap evidence exposes each successful scene read's `recorded_at_ms` from the
complete existing Task audit, before the displayed timeline is bounded. These
are check times, not recovery-event times. The worker identifies the first read
that actually covers the diagnosed fault; empty or unrelated reads are not an
effective check. AIS retries and stage resumes do not reset that boundary.
For rolling upgrades the backend accepts the old four `self_recovered_*` reasons
and atomically stores `self_recovered` with their corresponding timing. An older
worker selecting the new main reason without sending timing is recorded as
`unknown`; an explicitly supplied invalid or conflicting timing is rejected.
A new worker talking to an old backend uses its advertised old reason enum and
omits the unadvertised timing field. Detail reads normalize historical labels
without rewriting Task JSON or archived reports. Historical omissions stay
unclassified. Offline analysis reads both Task JSON fields and applies the same
legacy mapping. Deploy the compatible backend before the worker package; offline
DDL, dataset/view updates and report publication are separate delivery steps.

### Cron delivery identity

A direct OpenClaw Cron execution key can differ from its persisted conversation key.
Before an OC Cron message, the controlled sender reads the declared
`GET /api/cron/running` endpoint. A matching running job rejects delivery with
`cron_run_running` and `dispatched=false`; unavailable or malformed status rejects
with `cron_state_unavailable`, without claiming the job has ended. Ordinary
conversations do not incur this read.
Before delivery, resolve the indexed job-level key only when it still points to the
frozen physical Session ID. A separately indexed run key remains usable when its
identity matches. Missing/replaced entries fail closed; historical transcripts do
not authorize creating a new conversation. Preserve the original diagnosis key
and Session ID, and audit the resolved delivery key with the receipt.

Pre-intervention assessment accepts `decision=wait_cron` only for a live non-Debug
OpenClaw Cron with no existing initial delivery. It keeps `phase=assess` and
`status=running`, with `cronWait: { startedAt, deadlineAt }` in the existing Task
JSON. The backend sets a five-minute absolute window once; repeated assessments,
new evidence and replacement executions cannot extend it. No table, status,
phase, scheduler or Base configuration is added. The runner reuses its existing
60-second polling and Agent session, bounds waiting turns, and never infers a
business conclusion from elapsed time. A new `wait_cron` report after expiry is
rejected for correction. Before accepting a wait, the service reuses the latest
successful audited Cron status read. A matching job whose `running_at_ms` is later
than the frozen `fault_at_ms` belongs to a subsequent run and returns HTTP 422
`cron_run_mismatch`; it must not start or extend the original-run window. The
existing delivery concurrency and original-session identity checks remain in force.

Assessment reports missing an initial delivery return HTTP 422
`recovery_action_required`; a claimed self-recovery lacking the original output
returns `recovery_evidence_required`. These codes let a compatible worker resume
one bounded assessment correction to obtain missing evidence or perform a missing
authorized action. Accepted/unknown writes must not be replayed, and user
continuation must be checked again before acting. Other result/format errors keep
the existing tool-free correction path. Old workers still treat these as rejected
422 reports; deploy the service before the compatible worker package. No result
fields, database schema, permissions or recovery claims are added.

The Agent refreshes original-run evidence and the declared Cron status on each
turn. A current running job does not identify a historical run by itself; an empty
running list or a transcript EOF does not prove completion. Completion within the
window returns to the existing assessment choices, clearing `cronWait`; actual
message delivery retains its normal effect-observation budget. On expiry, the
Agent refreshes once more and uses the existing `owner_handoff` if the original run
is still executing or its final result remains unconfirmed. The handoff includes
the specific job, progress, elapsed observation and Owner follow-up, then ends the
task. It does not equate the observation limit with Cron failure or force
`effect=not_recovered`. User continuation and other independently proven handoff
conditions retain their existing priority. Simulation, Debug, and effect recovery
after accepted/unknown delivery do not enter this wait.

## Task-level final summary

Worker stage reports accept optional top-level `final_summary`, an Agent-authored Markdown account of the entire task: original goal/blocker, key evidence and reasoning, final solution or actual actions, outcome and outstanding cooperation. It is bounded to 2,000 UTF-16 code units. The Task service accepts it only when the business transition completes/fails the task or pauses observation (`waiting_effect`); intermediate summaries are ignored. It is committed with that transition in existing Task JSON, exposed by task detail, and cleared when paused observation resumes. Simulation message decisions close after the full proposed message; simulation environment decisions close after the complete plan. Neither executes an intervention or sends online notifications/results.

The recovery runner normally receives this field with the last result. Missing/invalid optional prose gets at most one tools-disabled correction in the same Agent session before reporting; the original business result cannot be replaced by the correction. Failure leaves the summary absent and retains all primary artifacts. Existing security rejection of credential-bearing primary output remains unchanged. The service ignores malformed, overlong or credential-bearing optional summary metadata without rejecting a valid business result. Legacy tasks, external cancellation and infrastructure exits may have no summary; consumers show an explicit unavailable state and link to full records, never derive it from `judgment.summary`. The upstream callback schema and statistics are unchanged.

Details expand the persisted summary beneath the overview. Result group notices reuse it (with existing safe formatting), retain independently verified delivery/response/effect and a detail link, and preserve all routing and simulation/no-intervention guards. Pending plans use neutral pending-verification presentation; active observation uses blue; a terminal unrecovered business outcome uses amber. `failed + verify + not_recovered` is presented as processing ended with the original task still blocked; actual execution failures retain a separate red alert. Raw status/effect values do not change. See the [design spec](../../../../../docs/clawweb/specs/clawinsight-session-recovery-final-summary.md).


## Recovery before Owner handoff

An evidence-backed, authorized correction, bounded retry or continuation must be pursued while the original task remains blocked. A finished or failed Cron run does not make its session unable to receive recovery guidance. Existing user-continuation, authorization, idempotency and running-OpenClaw-Cron waiting boundaries still apply.

Owner handoff requires a remaining blocker that the available recovery methods cannot safely resolve. Verified recovery completes through ordinary observation; optional optimization advice belongs in the completion summary and existing result notice. Explicit or saved `recovered` effects cannot be terminated as `owner_handoff`, nor silently downgraded to enable it: invalid reports return 422 without state changes or notifications. Older task records remain readable. An accepted/uncertain initial message in assessment must transition into observation before a terminal Owner handoff.

A terminal planning failure keeps the task status `failed`. When a `not_recovered` observation led to the current planning phase, the stored judgment and result callback retain that effect. Direct planning from an assessment leaves the effect `unknown`, including after Owner feedback. A new observation after feedback can establish non-recovery again. After application starts, the earlier negative observation can be stale and no longer establishes the current effect.

Recovery discovered during planning uses the existing observation report with `phase=plan` and `effect=recovered`; it rejoins `observe`. Pending delivery preserves the last message's original observation deadline. No new task state, report field, configuration or Base change is introduced.


### Assessment review protocol

The bootstrap capability `assessmentReviewProtocol: session-recovery-assessment/v1` enables the runner's bounded independent review before an initial candidate `no_recovery_needed` report; an initial self-assessment cannot replace that attempt. A valid record produced by that independent attempt can be reused during its bounded completion. This is a public findings record, not a reasoning trace or an independent semantic judge.

`record_conclusion` can include `assessmentReview`: an original message ID (OC/CC) or trace ID and optional observation ID (TE), checks containing requirements, observations, supported/contradicted/unknown findings and successful read-call references, and a completion or non-intervention basis. Non-intervention requires an evidenced policy/normal-wait condition. Completion cannot rely on contradicted/unknown checks. Existing observation events hold the record and server-derived execution/read watermark; no business phase or table is added. New original reads and Owner feedback invalidate it. The source is verified against actual returned records; deciding which business claim matters remains the Agent's responsibility.

When bootstrap advertises `assessmentReviewProgress: true`, an independent review can save supported completion checks with `assessmentReview.partial: true`. Each batch preserves the original requirement names. Within the independent worker session, the limit across batches is 12 distinct requirements and 4000 UTF-16 units of requirement text. Initial findings do not use this capacity. The final record may reference up to 20 distinct source and evidence calls in total, and its summary may contain up to 2000 UTF-16 units. Registration rejects batches or additional disputes that would exceed the final check or correction limits. The server measures distinct trajectory content ranges across all pages, so an index read or a repeated page cannot add coverage. It is retained in the existing observation ledger and omitted from eligible reviews. One partial and one full record can share the same read and watermark. Neither can overwrite a different record of its own kind. At the same watermark, only the latest finding for an object in that worker session can qualify, even when earlier findings used different sources. A full record can carry an explicit `resolution` containing `decision: no_recovery_needed`, `no_recovery_reason`, `self_recovery_timing` for self-recovery and `final_summary`. This does not close a task. The worker must match the independent attempt, cover previous requirements and disputes, then submit the regular assessment with the same classification and current evidence. Registration uses the same classification and evidence checks as reporting. Retaining a contradiction or unknown under a non-intervention policy requires a policy reason. If a decision is rejected, the worker can obtain new evidence and register a new decision within the original scope and remaining time. All normal report checks still apply. Older workers can omit these fields.

The optional capability `assessmentReviewCorrections: session-recovery-assessment-corrections/v1` adds `assessmentReview.corrections` without changing the v1 protocol. Each entry has `reviewId`, zero-based `checkIndex`, `disposition` (`rechecked`, `not_required`, or `unresolved`), optional `newCheckIndex`, `reason`, and `evidenceToolCallIds`. A reference must name an Agent's contradicted/unknown completion check in the same execution, Owner-feedback scope and original object. `rechecked` points to a supported check in the new record which itself cites a successful remote read after that old finding; `not_required` explains why the original task did not require the old condition; `unresolved` retains the issue and cannot establish completion. An evidenced non-intervention policy may retain it, but cannot claim self-recovery. Each entry must cite its own successful remote read after the old finding, using audit order even when timestamps coincide. Its read IDs also appear in the top-level evidence list; they do not replace the latest-read requirement on checks or policy.

The runner retains only disputes produced by the current independent read-only review and freezes the first registered object when no object was prelocated. A new watermark does not erase those dispute identities: a later acceptable record explicitly handles each one. If the bounded timeline no longer covers the invocation continuously, the runner retains an unknown outcome instead of assuming no omitted disputes. Old packages ignore the additive capability. Deploy the backend before updating packages; a new package that needs corrections on an older backend reports the dependency instead of dropping correction links. Existing record idempotence and immutable audits are unchanged.

New runners attach `assessment_review_id` themselves and cannot silently skip review on an old backend. Old packages may omit it during rollout. Both normal and simulation assessment validate supplied references. Registration must associate the latest successful remote read with a public check or policy reference; merely re-registering old evidence cannot refresh its watermark. This binds the current read generation, not a claim that every historical item was semantically checked, and does not require citing every page. Existing self-recovery classification still applies; a non-intervention record cannot establish `self_recovered`. Missing valid review evidence or an exhausted bounded report-correction budget uses the existing insufficient/blocked outcome, never an automatic Owner handoff or a new investigation. Authentication, configuration and execution failures retain the existing Base error and retry semantics; a review timeout may close with insufficient evidence. Tools-disabled protocol corrections remain bounded and preserve the review constraints until submission or explicit return to ordinary repair. Simulation remains read-only; real actions return to the ordinary workflow after a fresh controlled read.

Session evidence exposed to the Agent preserves original message/line/block positions but removes assistant reasoning content and signatures. Tool payload fields with the same names are business data and remain intact. Original native records and persisted audits are not rewritten.
