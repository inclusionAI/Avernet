# Todo workbench

This context owns the user-facing Todo product lifecycle, Space/Bot eligibility,
automatic dispatch, template stages, and the public event/interaction view. Todo
state is persisted by A as the six product states `not_started`, `in_progress`,
`interrupted`, `pending_action`, `completed`, or `cancelled`; it is not
recomputed during reads from B. The compatibility names `pending` and
`pending_acceptance` map to `not_started` and `pending_action` respectively;
they are not additional product states.

Every workbench list view, including unfiltered, status-filtered, executor-
filtered, owner-filtered, keyword-searched and paginated reads, is ordered by
`gmt_modified`
newest first and then by database row ID descending. The row ID tie-breaker
keeps pagination stable when several Todos share the same update timestamp.
`TodoScheduler` scans active rows in
`not_started`, `in_progress`, and `pending_action`, but its only write action is
to call `start_product_todo()` and compensate a missing Product Collet. A
not-started Todo is transitioned to `in_progress` only after that Collet is
bound. It never calls the legacy Context acceptance/reconciliation paths.

## Automatic scheduler resource admission

[`TodoResourceControl`](resource_control.py) gates only `not_started` admissions
inside the existing distributed `TodoScheduler` lease. For each nonempty
`template_id` (the BotTeam identity), it reads the current environment's
`task_config` row named `todo_max_run_nums_{template_id}`. Use `single_string` with a
non-negative decimal value (for example `config_value: "3"` through the Task
Config API; the database stores the JSON string `"3"`). A missing row defaults
to **10**; zero pauses new automatic starts. An invalid row or read failure
fails that team's admission closed for the tick and is retried on later ticks,
not treated as an absent configuration. Limits are not cached across ticks.

Occupancy is the full SQL count of that team's `in_progress` **plus**
`pending_action` Todos in the current tenant/environment, across revisions and
regardless of Collet binding. It is not limited to a scheduler batch. Before
each admission the scheduler rechecks this count; a successfully started Todo
is persisted before the next candidate is checked. Existing active runtime
compensation and direct-Bot Todos without `template_id` are not resource-gated.
The policy is an automatic-scheduler admission check, not a database constraint
on manual `/run`, resume, or other status writers, and lowering a limit does not
cancel existing tasks.

Candidates are ordered by creation time, then database row ID. Full teams are
excluded before subsequent batch limits, so their old queue cannot starve
another team. Deferred Todos keep `not_started` and no new Collet is created for
them. All tick-local exclusions are discarded on the next scan: freed capacity
or an increased limit makes the oldest waiting tasks eligible again, subject to
the normal batch size. Failed starts are not retried repeatedly within a tick.
This consumes existing `ac_todo` and `task_config` rows; no schema change or
persistent capacity counter is introduced. SQL and scheduler behavior are covered
by the [resource scheduling tests](../../../../../../tests/community/repository/task/todos/test_todo_resource_scheduling.py).

## Product creation and runtime

The Bot team product surface is a compatibility facade over the existing Todo
template model. `TodoBotTeamServiceProtocol` and `TodoBotTeamService` expose
Bot-team names, linear Bot nodes, immutable published revisions, and archive
lifecycle while mapping them to the existing Template/Version/Stage services and
storage. A node that requires approval expands to an adjacent Human stage bound
to the `todo_owner` participant. The public BotTeam facade does not rename or
remove the legacy Template API, add BotTeam-specific tables or columns, or
backfill historical rows. Product-facing `bot_team_id` and `revision_id` map to
the existing `template_id` and `template_version_id` fields; those physical names
are intentionally retained and are not exposed by the BotTeam facade.
Reads and use remain Space-member behavior; updating and archiving a BotTeam
are creator-owned. Archive is rejected while any enabled automatic
Dima import rule still selects that BotTeam; existing Todos and disabled rules are
not affected.

Each BotTeam node may carry an optional `stage_instruction` (bounded to 4,000
characters). It is distinct from `completion_gate`: the instruction is saved in the
immutable revision's template `definition_json`, participates in its canonical
definition hash, and is returned by the BotTeam facade. Old revisions without the
field decode as an empty instruction. A nonempty instruction is compiled into the
revision's ProductProfile stage YAML and is preserved by the Profile config,
compiled Stage and runtime-snapshot codecs. When the Product runtime dispatches
that Stage, a nonempty instruction is prepended to the readable task description.
Completion reporting, acceptance verification and the prerequisite-skill message
do not consume it.

An approval-required BotTeam node may additionally configure one
`review_notify_bot_id`. The Bot must be live in the same Space, is validated when the
immutable revision is created, and the ID/pair participates in the template definition.
This is notification configuration only: it is not an executor candidate, changes no
Todo permission model, and historical revisions without the field remain unchanged. The
dedicated `TodoBotTeamReviewNotifyScheduler` scans active manual Product Todos under its
own distributed lease, not the state-synchronizer lease. When a pinned revision node
requires approval and its matching Protocol Stage reaches the true manual-review wait
(`RUN_FINISHED`), the scheduler sends one `bot_team_review_required` event through
OpenApiBotPort to the configured Bot. The event carries the Todo title, description,
source binding URL, team/revision identity, current stage and artifacts, and a bounded
review deep link. The transport envelope uses the same Bot-session sender
conventions as Product Stage dispatch, including the actual review Bot owner in
`sender_options.from` and the `online` lifecycle stage, so the notification appears
as the Bot's received message and still starts its run. Delivery state is persisted in
`ac_todo_bot_team_review_notification`, keyed by the deterministic
`todo_id / stage_rollout_id / review_bot_id` target; a `sent` row blocks a new send,
while `failed` rows are claimed again by later ticks. The same identity remains the
transport `message_id` for remote-side idempotency. A missing configured Bot or
transport failure is isolated and retried without changing the Todo or Protocol
state. If OpenApiBotPort is not available, the scheduler resolves to a fail-closed
no-op instead of inventing delivery.

`TodoProductCreationServiceProtocol` and `TodoProductCreationService` provide the
shared Bot/BotTeam creation and runtime start seam. A BotTeam Todo pins the selected
published revision, expands its stages, and stores the responsible Human as the
`todo_owner` participant in the existing `participant_bindings_json`. Publishing a
BotTeam revision first creates and brings ONLINE the deterministic Profile
`todo_team:{bot_team_id}:v{revision_no}`; creating a Todo does not synchronously
create its Collet. A direct-Bot Todo likewise starts as `not_started`; runtime
preparation creates the name-idempotent one-stage Profile
`todo_single_bot:{todo_id}` and binds its Collet before the state transition.
Dima work items persist their source binding, and the runtime task instruction
appends the saved Dima URL after the title and description. The URL is read-only
source context, not a second provider input surface.
Creation or Dima import never rolls back the persisted Todo because runtime
preparation failed; the scheduler retries the missing Collet.

`TodoProductProgressServiceProtocol` and `TodoProductProgressService` project the user-facing progress view. The persisted Todo stage snapshot is the product skeleton: it owns stage identity, order, Bot, and acceptance criteria. The current Product runtime rollout adds authoritative node status and blocker facts. When that rollout records a session, Progress also returns its runtime assignee as `session_assignee_id`; conversation navigation must pair `session_id` with this assignee rather than with the stage snapshot's configured executor. When the current stage is `ACCEPTANCE_FAILED`, Progress projects each failed
runtime acceptance's `condition` and `reason` into its blocker and uses the
stable `ACCEPTANCE_FAILED` error code. If the runtime has no structured
acceptances, Progress falls back to `error_msg`. Progress reads only that current rollout, then reads the locally persisted `ac_todo_progress_step` rows and `ac_todo_progress_cursor` for the selected current-rollout stage; it does not synchronously call `query_stage_rollout_details`. Session messages are consumed only by the asynchronous projection scheduler, which is the sole producer of those persisted summaries. Progress therefore leaves `messages_complete` null because it does not query provider completeness, and `ignored_message_count` is not used by this read path. Historical rollout summaries belong to the Product interaction timeline. Platform-auto Todos use a dedicated dispatcher within the same progress-projection scheduler: it materializes one stable identity row in `ac_todo_stage_instance` for each concrete DSL Stage name, keeps `stage_key` equal to that runtime Stage name, and writes one phase-stable `ac_todo_progress_step` row per `stage_rollout_id`. Repeated Stage names across successors reuse the identity row but never collapse their progress rows; the unchanged interaction matcher can therefore attach all rollout history. Pending DSL Collets do not write rows. Legacy manual Product Todos are not handled by this DSL projector. Summaries are grouped into the stable work phases `analysis`, `planning`, `execution`, `verification`, and `delivery`. Within one phase the LLM writes only the latest user-visible conclusion, and a phase switch creates one new phase card; earlier cards are marked completed. The separate ongoing text still owns the current action. New summary rows keep `detail` empty because the result is already stored in `title`. All persisted summary rows for the current `stage_rollout_id` form the displayed history of that latest stage version, while `ac_todo_progress_cursor.previous_ongoing` describes the current activity and `last_seen_at` reports probe freshness even when no new material row is added. The legacy manual projector scans every `in_progress` Product Todo in one tick, using the configured batch size only for repository pagination. `pending_action` and `interrupted` Todos are not summarized because no runtime work is actively advancing. For each manual Todo it reads the first live runtime stage (`CREATE`, `RUNNING`, or `REVIEWING`) and falls back to a finalizable stage only when no live stage remains, so an earlier finished stage is not re-summarized after its successor starts. Raw session messages are not returned to clients, and runtime facts do not rename, reorder, or introduce user-visible stages.
For a BotTeam, the visible skeleton is only the user-configured nodes. The
compatibility approval stage is hidden from Progress and is not a top-level node.
When an owning Product runtime stage is `RUN_FINISHED` because the node requires
manual review, Progress reports that visible node as `pending_action` and returns
the hidden approval stage's `stage_instance_id` as `review_stage_instance_id`;
the hidden stage itself is never displayed. The runtime stage, retry/blocker, interaction, and notification
facts remain authoritative. A runtime stage that cannot be matched to the Todo
snapshot or read through the protocol remains explicitly unavailable/unknown
rather than being guessed from source text.

Workbench page reads bulk-load source bindings and completed-stage timestamps for
the returned Todo IDs; page size must not cause one source or stage query per Todo.

The Product interaction page includes a concise product `timeline` instead of a
raw runtime session. Its local interaction history is read once per request and
reused for pagination and blocking-state projection. Progress steps for all
visible runtime stages are loaded in one batch rather than one query per stage.
The timeline is a Backend projection from Todo-local facts
(Todo start and visible stage starts), persisted incremental progress steps, and
Product stage artifact names. Runtime `ACCEPTANCE_FAILED` stages also add one
`progress` fact titled `门禁未通过` with the failed acceptance details. It also
returns display `sessions`: an initial
`待办助手` card covers the first Product rollout, and every visible Human
interaction opens an independent display card containing that request and its
protocol response. `target_interaction_id` remains protocol metadata but does not
merge timeline display sessions. Events carry the owning `rollout_id`; grouping
uses the rollout version captured before each request as the previous card
boundary, so an artifact from an earlier rollout is never displayed in the later
Human card. Runtime events that expose `trigger_interaction_id` are assigned to
the exact Human interaction that triggered them. A `DO_NOTHING` response keeps
its card visible without claiming later rollout facts. A visible stage fact belongs to that stage in the timeline: its start uses the persisted stage start, an artifact is anchored to stage completion when available, and the configured stage order is an internal tie-breaker, so a completed stage's artifact never appears behind its successor's start. Timeline events from
a successor rollout expose the `trigger_interaction_id` of the latest preceding
`RE_DO` or `OPTIMIZE` interaction. `DO_NOTHING` and `SHUTDOWN` never replace that
execution attribution, so delayed progress and artifacts remain rendered under
the interaction that caused the rollout. An automatic gate-failure replan creates
no Human message: the Backend emits one `待办助手` automatic-adjustment intro that
combines the trusted failure feedback and planner decision, then groups the exact
successor rollout's progress and artifacts in that independent display session.
Product Bot, team, template, and runtime
route identities are never used as user-facing speaker names, and this display
session is not a runtime session identity.
Runtime-derived timeline facts are best effort; if they are unavailable, the
interaction page still returns local Historical values and local interactions
rather than becoming empty. Raw runtime session messages are not part of the
interaction contract. Progress remains the latest-state view and may continue to
link directly to a real Product runtime session; the interaction view owns
historical summaries and Human dialogs.

`ac_todo_product_interaction` is the local authoritative record for Product-Todo
Human dialogs. Each row is created under the owning Todo row lock and only one
row in `sending`, `delivery_unknown`, or `cancel_requested` may exist per Todo
(single-flight). The frontend supplies a stable `client_request_id` as its
idempotency key; retries with that key return the existing row, while the Backend
still generates the local `interaction_id` used as the Product protocol
`request_id`. The POST request persists the row as `sending`, starts a one-shot background
execution, and returns immediately. That task atomically claims the row, queries
the Collet runtime, persists `collet_rollout_id` plus `expected_revision`, calls
`interactive()` exactly once, and writes `succeeded` or `failed`. Different Todos
can execute concurrently while the Todo row lock still enforces one Human
interaction at a time per Todo. The frontend polls the interaction page to recover
the durable final result after a refresh or request timeout. The distributed
interaction scheduler is only a watchdog: it marks orphaned `sending` or legacy
`delivery_unknown` rows as `failed` after the execution deadline and never calls
or retries `interactive()`. Only a protocol `SHUTDOWN` result projects the stop
target and Todo as cancelled. Stop requests
use the deterministic ID `{interaction_id}:shutdown:v1`, so repeated cancel clicks
are idempotent.
Legacy Context Todos continue to use the original interaction event flow and never
write the Product interaction table; Product Todos never post
`user_interaction.posted`.

A BotTeam revision may configure the Product-only gate failure action as
`human_intervention` or `automated_replan`; this policy is not compiled into the
Protocol stage. The state synchronizer treats Protocol `ACCEPTANCE_FAILED` as a
runtime fact. For `automated_replan` it only creates (or reads) the deterministic
local system interaction `gate_failure:{todo_id}:{stage_rollout_id}` and returns
while that row is `sending`; it never waits for the Product call. The dedicated
`TodoGateFailureScheduler` later claims queued `gate_failure` rows and calls the
existing Product `interactive()` seam. Only a resulting successor rollout counts
as success. Missing feedback, stale runtime state, invalid planner decisions, or
other automation failures terminal-fail that deterministic row; the next state
synchronization tick then falls closed to `pending_action` plus the existing
Human notification. The interaction timeline renders the terminal system
interaction as one `待办助手` card. A successful replan combines the gate feedback,
adjusted plan, and exact successor rollout facts. A
`gate_failure_not_replanned` decision keeps the planner response and combines the
feedback with the no-replan decision, but does not attach execution facts because
no successor rollout exists. Raw gate protocol interactions are never presented
as Human comments.

`TodoProductStateSyncServiceProtocol` and `TodoProductStateSyncService` own the
single-Todo synchronous reconciliation seam behind the target-sync API. It loads
the same bounded runtime facts as the distributed scheduler, persists a state
transition when needed, and then publishes one idempotent notification event.
A running stage maps to `in_progress` but is not a notifiable Human-facing fact;
no notification is published for it on every scheduler tick. A runtime
`REVIEWING` stage projects the Todo as `pending_action` and is not reset by a
later runtime observation. It is a trigger for reconciliation, not a direct
notification-send API: inactive or unbound Todos return a no-op result.

`TodoNotificationPublisherProtocol` is the Todo-owned notification boundary. Its
adapter first maps bounded Todo events to the existing WorkOrder/Inbox infrastructure,
which is the authoritative notification record, and uses `delivery_key` (hashed as
the inbox group ID) for idempotency. One fact fans out per recipient: the Todo
owner first (creator fallback for rows that predate owner bindings), then active
followers that still pass Space membership. Duplicate recipients collapse and
out-of-Space followers are skipped and never gain access. The owner uses the
historical base key so existing Inbox records remain idempotent across the
follower rollout; each follower event adds `:<recipient>` to that base key so
inbox deduplication, external card identity and retries stay per receiver. One
recipient's publish exception is isolated and logged; the aggregate result is
FAILED if any recipient failed, else PUBLISHED if any published, else SKIPPED if
all skipped, else ALREADY_PUBLISHED. Each attempt logs INFO
`[todo][state-sync] notify todo_id=... recipient_id=... notification_type=...
status=... reason=...`. A missing recipient set is recorded as skipped. Inbox
content and the external card render the
bounded event facts: Todo title, notification type, current stage, state message,
requested action, Todo ID, Space ID, rollout revision, and stage rollout ID. After
the Inbox record succeeds, the adapter makes one best-effort external attempt for a
new `delivery_key` through the BBS-owned DingTalk sender (`QUALIFIER_BBS_DIGEST`),
not the task-discovery sender. Retrying the same delivery key, updating minor facts
inside it, reading the Inbox notice, or reopening an identical aggregate can never
trigger a second external card; only a genuinely new Todo action fact receives
another card because that fact has a new delivery key. An unavailable or
unconfigured external channel does not change the Inbox publish result. Inbox
failures do not roll back a persisted Todo fact. Product runtime state is
synchronized by the distributed `TodoProductStateSyncScheduler`: it scans active
Product Todos, persists terminal runtime facts to the six Todo states with
compare-and-set semantics, and then publishes the bounded notification facts.
The configured batch size is only a repository page size: each tick pages through
every active Product Todo with tick-local exclusions, so a larger active count
cannot strand newer Todos behind the oldest page.
Stable delivery keys make repeated Inbox notification retries idempotent. The owner
key is intentionally unchanged when follower delivery is enabled, while each follower
key adds the recipient suffix only for that receiver. A failed Inbox write does not
roll back a persisted Todo fact and the next synchronization tick retries the same
delivery key.

A template Todo is pinned to an immutable published template version. Its
ordered stage instances are the product workflow:

- A Bot stage runs in `in_progress`; the Bot reports its artifacts through
  `/report` and signals execution completion through `/complete`. The complete
  request may carry a human-readable `summary` and Skill-defined structured
  `result`.
- `/complete` advances the current stage only after its configured hard artifact
  gates pass. A next Bot stage keeps the Todo in `in_progress`; a next Human
  stage enters `pending_action` with `planned_human_stage`; the last completed
  stage enters `completed`. Stage advancement is an internal Backend projection
  from the execution binding, not a separate Bot-facing stage outcome API.
- Runtime or domain logic may project a blocked condition into `pending_action`
  with `blocked`, preserving the reason and requested action. It does not
  advance the stage.
- `failed` is an execution-attempt result, not a Todo product state. Runtime
  recovery may retry it while the Todo remains `in_progress`; after recovery is
  exhausted, the runtime/domain integration may project `interrupted`, which is
  explicitly resumable.
- A planned Human stage requires its bound Human or a Space administrator.
  The generic resume operation cannot bypass it.
- Any current member of the Todo's Space can approve a hidden BotTeam review
  stage via `/stages/{stage_instance_id}/complete` with `result.approved=true`.
  Rejection or an omitted verdict still requires the stage owner or a Space
  administrator. Backend verifies the visible Product node is `RUN_FINISHED`
  and reports `ACCEPTANCE_SUCCEED` or `ACCEPTANCE_FAILED` with the supporting
  artifacts and stable request ID. It never applies a local stage outcome for
  hidden approvals. See the [review permission tests](../../../../../../tests/community/core/task/todos/test_todo_stage_review.py).
- Explicit cancel enters `cancelled` immediately; completed and cancelled Todos
  cannot be resumed. The API never exposes an intermediate `cancelling` state. For
  a Todo bound to a Product Collet, cancel first persists one durable whole-Todo
  stop row with the stable id `todo_cancel:{todo_id}:v1`, then marks the local
  Todo `cancelled` and returns. The dedicated
  `TodoProductCancellationScheduler` later claims that row and asks
  `ProductProfileService.request_shutdown` to persist the actual Collet stop. The
  scheduler retries only while that durable stop cannot be confirmed. The optional
  runtime stop message is attempted at most once after the state commit; its result
  or delivery failure does not reopen the Todo or keep the stop row retrying.

`not_started` is only the never-dispatched initial state. Once the first stage
has started, a Bot-to-Bot transition never regresses the Todo to `not_started`.
The detailed execution policy—retry count, Bot replacement, knowledge lookup,
Skill behavior, and notification delivery—is runtime/platform behavior rather
than template configuration. The template only declares stages, purpose,
participants, responsible owner, and deterministic hard artifact gates.

The historical non-template Context Todo remains compatible for existing rows with
`collab_context_id`. Its `pending_acceptance` flow is not the lifecycle used by
newly created Todos. New direct-Bot Todos use the one-stage Product runtime; a new
product flow that needs a review models it as an explicit Human stage. Legacy
acceptance events and routes remain documented below only for reading and
compensating those historical rows.

A and B run in the same process in the production composition root, so the adapter calls `ContextCollabServiceProtocol` directly rather than making an internal HTTP self-call. The creator remains the Human principal while Bot runtime addressing uses the Bot record owner. The default ContextCollab status projection keeps its existing northbound field set; the Todo in-process adapter obtains payloads through the authorized L4 `get_events` API for its richer interaction projection, not a status-query payload flag. ContextCollab execution is a Task-core executor, not a deployment Plugin. New Todo runs reuse Task's existing `OpenApiBotPort` and owner-granted BaaS `allowed-bots` authorization without modifying `TaskExecutor` or introducing a shared Task/Todo abstraction. Optional BCS ports are retained only to resume and inspect historical group-backed Todo Contexts.

`TodoContextRuntime` owns run/resume/refresh orchestration in the Todo consumer.
It reads the independent L4 Task and L6 creation facts, then records runtime
handles through canonical L4 event append and version fences. Combined creation
uses L6 `create_collaboration`; `executor_owner_id` is persisted as optional L6
runtime-addressing metadata, not as Task accountability or a resource Grant.
The legacy `team_todo_execution` machine treats `done` as a completed execution
round that Human feedback may resume; Todo acceptance remains product-owned.

`TodoCollaborationPort` is an internal Task/Todo consumer boundary, not a globally replaceable Plugin API. `InProcessTodoCollaborationAdapter` is the production composition and delegates to the same-process `ContextCollabServiceProtocol`; it is fixed by `TaskTodoBindings` rather than selected by deployment Profile. The deterministic fake lives under Todo tests and is not shipped or registered as a local plugin.

The Todo Events endpoint stays compact and event-centric: it returns normalized event metadata and concise primary content, but not the complete event payload. Every successfully persisted product artifact appends one durable `artifact.reported` event, so this view can say what was produced in chronological order. Text uses a whitespace-normalized 20-character preview; file, link, and code events use `artifact_name` as the concise display title. File rows fall back to the sanitized file name when a legacy caller omits `artifact_name`. `task.completed` remains a separate run-completion notice and never substitutes for the artifact events.

The Interactions endpoint is actor/content-centric and richer: it includes the Human objective in `task.created`, Human messages and rejection instructions, selected rejection floors from the full payload, and `artifact.reported` payloads. The client resolves each artifact event by its stable `artifact_id`, displays complete text and complete file/link/code details at the event's exact position, and uses the reporting Bot as the actor. It also returns file artifact rows from every Product rollout so an older execution observation can be previewed or downloaded without mutating the latest Product inventory.

The Artifacts endpoint remains the runtime-owned inventory and content source. Legacy Context Todos read their separately persisted rows. Product Collet Todos flatten the focused latest rollout returned by `ProductProfileServiceProtocol.query_collet_rollout(collet_id, all_rollout=False)` by default; `include_history=true` flattens every rollout instead. Public rows carry `stage_code` so clients group latest artifacts by stage without inferring ownership from execution IDs. The content route dispatches to the runtime that owns the Todo: Context Todos read their persisted Todo artifact row, while Product Collet Todos validate stage membership against all historical rollouts before delegating to the stage-only Object-file Protocol. Product file rows use their uploaded `artifact_id` when the Protocol reports it; file bytes still go through the same content route rather than being flattened into list payloads.

The `/api/v1/collaboration/tasks/todos` list read and
`/api/v1/collaboration/tasks/todos/{todo_id}` detail read support two access
paths. The existing signed-user path remains available and continues to
require the gateway-signed `X-Avernet-Principal` header naming the same end
user as the `user_id` request field. A Bot/Agent may instead use
`viewer_author_type=BOT` and `viewer_author_id=<bot_id>` without a browser
Cookie, JWT, or Gateway signing key. This BOT path is not anonymous: the Bot
must exist uniquely and have a valid owner, and that owner must be a member of
the addressed Space. The Bot itself does not need to belong to that Space.
Todo ownership and Space checks remain enforced. Other `/api/v1` Todo routes,
including writes and execution-credential reads, keep their existing
authentication requirements; `/openapi/v1` Human reads retain their verified
principal and named-user checks.

The `/api/v1/collaboration/tasks/todos/{todo_id}/artifacts` inventory read and
its `/{artifact_id}/content` file read support the active Agent execution
credential directly. An Agent sends `todo_execution_id` as a query parameter
and `X-Todo-Execution-Token` as a header; no browser Cookie, Gateway principal,
or `user_id` is required. Both values are mandatory together, and the active
execution must belong to the Todo in the URL. The `/openapi/v1` Human reads
retain their verified-principal and named-user checks. For browser compatibility,
the `/api/v1` routes still accept the existing logged-in `user_id` path when no
execution credential is supplied.

The `/api/v1/collaboration/tasks/todos/{todo_id}/source` read uses the same
active execution credential and returns only the Todo's normalized source type,
import mode, bounded source metadata, and source URL. It requires no browser
Cookie, Gateway principal, or `user_id`, but it is not anonymous: both
`todo_execution_id` and `X-Todo-Execution-Token` are mandatory, and the
execution must belong to the Todo in the URL. A manually created Todo returns
`source_type="manual"` with no import mode or source URL. The route also
supports the BOT viewer mode used by the detail read: with
`viewer_author_type=BOT` and `viewer_author_id=<bot_id>`, it resolves the
unique live Bot's owner, requires that owner to be a member of the Todo Space,
and reads the source through the resulting actor. A request with neither an
execution credential nor a BOT viewer pair is rejected as invalid input;
the browser `user_id` path is not a source access mode.

An interaction may persist `reply_to_event_id` and structured `mentions` in the
same `user_interaction.posted` event payload. The reply ID must identify a
replyable event already visible in the same Context; the UI floor is derived
presentation metadata and is never accepted as identity. Mentions currently
support Bot actors only, and each mentioned Bot must satisfy the same live
Bot/Space eligibility policy as Todo creation. Arbitrary `@text` has no
authority without the structured Bot ID. Persisting a mention does not wake the
mentioned Bot, create another run, or change orchestration: the existing Human
interaction transition and scheduler resume continue to target the Todo's
original executor. No interaction table or schema migration is introduced.

New single-Bot Todo delivery goes through ProductProfileService. Runtime
preparation creates the one-stage Profile, brings it ONLINE, creates the Collet,
and binds `product_collet_id`; the hosted Product worker owns actual Bot dispatch,
session observation, retry, and rollout state. Bot/Space eligibility is still
checked at Todo creation. Historical Contexts that already store
`group_id + session_id` continue to use the legacy BCS resume/status path. The
public `/run` operation and `TodoScheduler` invoke the same
`start_product_todo()` compensation and state transition; neither creates a legacy
Context for a new Todo.

While a Todo is `pending_acceptance`, posting a normal Human interaction atomically claims A as `pending_acceptance -> in_progress`, then append-only records `user_interaction.posted` in B. Rejection uses the same resume mechanism after its B-first acceptance event and A-side state projection. Status refresh keeps A `in_progress` while B is still `done` and the latest Human-work event has not yet been followed by `task.started`. The scheduler then resumes B from that event and reuses the previous executor session.

Resume retries are idempotent. Once B is `in_progress` or a later `task.started` exists, no additional resume is dispatched; the ContextCollab executor uses the triggering event ID as the BCS session-chat idempotency key. A delivery failure leaves the claimed Todo `in_progress` and fails closed rather than reopening the interactive state during uncertain delivery.

## Description text

The bounded application limit is 1,000,000 characters. `ac_todo.description` is
`MEDIUMTEXT` on MySQL/OceanBase; existing installations must apply
[the column migration](sql/2026_12_14_todo_description_length.sql) before deploying
larger Dima imports. Fresh table scripts retain the historical defining migration,
and this later migration widens the column when all scripts are applied.

Todo creation and Dima import pass `description` through the shared
`normalize_todo_description` guard before persistence. The guard converts a JSON
payload, Dima/Lake HTML body, Markdown text, or fenced code block into safe,
structured Markdown. It removes raw HTML, Lake attributes, and transport wrappers
while preserving headings, paragraphs, emphasis, links, and lists, including
Dima/Lake list indentation and ordered-list start values. The frontend
renders that Markdown with raw HTML disabled and the shared HTML sanitizer. Read
projections apply the same guard to legacy rows; they do not rewrite persisted
legacy content or reconstruct structure that an older import already flattened.

## Imported source identity

Imported Todos keep product-owned source metadata in
`ac_todo_source_binding`; manually created Todos have no source binding. Dima
imports use the stable work-item identity rather than editable title or
description content. Within one `avernet_tenant`, runtime `env`, TeamClaw
`space_id`, `source_type`, and `source_item_id`, only one Todo may exist. The
Dima project ID is retained as `source_container_id` metadata but does not
change that identity, so moving a work item between Dima projects cannot create
a duplicate Todo in the same TeamClaw Space. The same source item may be
imported independently into another TeamClaw Space.

`source_metadata_json` stores a bounded, whitelisted JSON snapshot of useful
Dima fields such as `processor_id`, `processor_name`, and the optional
`participants_json` participant snapshot, plus the product-owned
manual/automatic import-mode snapshot. The internal import-mode key is removed
when the source binding is projected back into domain metadata. Source metadata
does not participate in duplicate identity and does not update automatically
after import. Manual Dima import keeps `description` constrained to the Dima
work-item content and does not prepend source, project, or status lines.
A manual Dima batch import uses the Human-selected batch owner.
An automatic Dima import requires `processor_id` and `processor_name` and binds
that source processor as the Todo owner, even when the processor is not yet a
member of the target Space; missing processor identity fails that item instead
of falling back to the rule creator.
Internal runtime compensation reads the Todo's already-pinned Bot-team revision
directly. The Product Collet and gate-failure schedulers therefore do not call the
Human-facing Space-member Bot-team view: a Dima owner outside the target Space can
start and advance the runtime while remaining the Human owner. After an automatic
import creates the Todo, Backend best-effort adds that owner as a plain Space
member through the existing Space member service, using the auto-import rule
creator as the authorized Space administrator. An already-active member is left
unchanged, and membership failure is logged without changing the successful Todo
import or its checkpoint.

Todo and source binding are inserted in one database transaction. A friendly
pre-check returns the existing Todo ID for ordinary retries, while the database
unique constraint closes concurrent-import races; an import conflict returns
`409` with `data.existing_todo_id`. This binding is an import snapshot only. It
does not introduce Dima status write-back.

Manual Dima source listing is also Space-aware. The browser request supplies the
selected TeamClaw Space with `space_id`; the service validates that membership,
then returns bounded selection facts from the authenticated Human's Dima list:
priority, source URL, creation time, status, and an `already_imported` flag for
that Space. The product UI disables already-imported rows instead of hiding
them, so users can see why an item cannot be selected. Processor/owner/executor
are intentionally not per-row fields in this picker: `queryUserWorkItemList`
returns the logged-in Human's processing items, while executor and batch owner
are selected once for the whole import dialog.

Automatic Dima import is configuration and progress persistence, not an
in-process scheduler. Backend stores rules with a recorded creator, one monotonic
`cursor_updated_at`, and an idempotent checkpoint for each
`(rule, container, item, source_updated_at)` source version. Rule listing is
Space-member scoped: everyone in a Space can view that Space's automations, while
editing and enable/disable remain creator-owned and creation validates Space
membership. Execution is tenant-scoped: any
authenticated caller, including an application-only Bot caller, may list enabled
rules, read rule detail and progress, create a Todo through a rule, and write a
checkpoint. `created_by` is audit and editing identity, not imported-Todo ownership or an execution
permission. Each rule keeps two Bot roles separate: `bot_id` is the Space-eligible
Bot assigned to imported Todos, while `scheduler_bot_id` is a Bot available in the
current Space and selected to execute the scheduled automation. The service
validates both scopes independently. `trigger_interval_seconds` is the interval
between automation triggers for `schedule_type="interval"`, not a Todo or Bot
execution timeout; `schedule_type="cron"` evaluates the five-field
`cron_expression` in the backend scheduler. `name` is a required display
name and `timeout_secs` bounds one dispatch; both are passed to the scheduler
Bot. Rule-bound Todo creation takes `space_id`, `bot_id`, and `created_by` only
from the rule; the caller cannot override them. An external Agent scans every
configured Dima container, interprets the natural-language filter, creates
matching Todos, and writes one checkpoint per processed item. It should query Dima with
`source_updated_at >= cursor_updated_at`, use persisted progress to de-duplicate
equal timestamps, and advance the rule cursor only after the full multi-container
scan window is complete. Backend does not call Dima or run a periodic import job
for these rules.

The Bot's item write is the trusted internal facade
`/api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}/items/process`.
It sequentially calls the same rule-bound Todo creation and checkpoint
services; it deliberately does not introduce one cross-domain database
transaction. A successful create followed by a failed checkpoint is recovered
by retrying the same request: source uniqueness returns the existing Todo, and
the retry records a duplicate or imported checkpoint. A creation failure
returns a failed checkpoint when that checkpoint can be persisted.

Batch completion is reported separately through
`/api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}/scan-complete`.
The request advances only the rule-level scan cursor after every configured
container has been read and every selected item has been processed. The
cursor is monotonic, so a duplicate completion with the same watermark is
idempotent. An empty scan marks completion without an item write; a failed read
or item must not call the endpoint.

Each due rule is dispatched as its own one-shot message containing only the
dynamic scan context: Backend base URL, rule ID, configured Dima containers,
natural-language filter, incremental cursor, and scan cutoff. Stable Dima
query, pagination, item processing, scan completion, idempotency, and failure
behavior belongs to the shared `bbs-todo-auto-import` Skill rather than an
inline Backend prompt. Metadata repeats routing facts for observability only;
Bot behavior must not depend on transport metadata.

Every scan explicitly loads that Skill from the selected scheduler Bot's
physical runtime engine. Current sources are:

- OpenClaw: `/home/admin/.openclaw/workspace/skills/skills-repo/infra/avernet/bbs-todo-auto-import/SKILL.md`
- Claude Code: `/home/admin/.claude_code/workspace/skills/skills-repo/infra/avernet/bbs-todo-auto-import/SKILL.md`
- AgentCoding: `/home/admin/.aicoding/workspace/skills/skills-repo/infra/avernet/bbs-todo-auto-import/SKILL.md`
- Hermes: `/home/admin/.harness/workspace/skills/skills-repo/infra/avernet/bbs-todo-auto-import/SKILL.md`

The Skill is not activated as a default Bot Skill. An unknown runtime, missing
scheduler Bot, or unreadable Skill fails the scan closed instead of falling
back to an inline workflow. The Skill derives the fixed item-processing and
scan-completion routes from `backend_url` and `rule_id`.

## Follower relations and related-user filtering

A Human follows a Todo through a row in `ac_todo_follower` (migration
[sql/2026_12_23_todo_follower.sql](sql/2026_12_23_todo_follower.sql)); the table
is unique per `(avernet_tenant, env, todo_id, user_id)`, and the owner remains
attributed by the `todo_owner` entry in `ac_todo.participant_bindings_json`, not
by a follower row. `origin` records `manual`, `dima_creator`,
`dima_participant` or `owner`; `status` is `active` or `canceled`. Relations are
soft-canceled rather than deleted: following an active relation is a no-op,
following a canceled one restores the same row with `manual` origin, refreshed
name snapshot and `created_by`, repeated unfollow is idempotent, and a concurrent
insert conflict re-reads the existing row. `user_name_snapshot` comes from the
caller display name, stripped and truncated to 256 characters, falling back to
the actor ID. Tenant and environment always scope reads and writes.

`TodoFollowerService` first loads the Todo through `TodoService.get_todo`, so
follow, unfollow, listing and state reads retain the caller's existing Space
access and never grant a non-member visibility. The detail-state projection
reports `is_following`, `is_owner` (the owner binding, not the creator fallback),
`is_related` (owner or active follower) and active `follower_count`. Public
`GET /todos/{todo_id}`, `POST /todos/{todo_id}/follow` and
`DELETE /todos/{todo_id}/follow` serve this state; unfollow only cancels the
caller's own relation. The internal direct-engine detail shares the shape for a
Human viewer but returns an all-false, zero-count state for a trusted Bot
viewer, which is not a Human relation. See [follower service
tests](../../../../../../tests/community/core/task/todos/test_todo_follower_service.py),
[repository
tests](../../../../../../tests/community/repository/task/todos/test_todo_follower_repository.py)
and [endpoint
tests](../../../../../../tests/community/endpoints/test_todo_follower_endpoints.py).

List filtering keeps `owner_user_id` owner-only. `related_user_id` matches the
owner binding (including the legacy creator fallback) OR an active follower row,
implemented with `EXISTS` so totals and pages share one de-duplicated set;
`follower_user_id` in the service/repository filters active followers only.
Public and internal list routes expose `related_user_id` with the same
owner-or-active-follower meaning.

Dima import seeds creator and participant follow relations once per imported
Todo for both manual and automatic import: creator metadata becomes
`dima_creator`; `participants_json` entries become `dima_participant`; the owner
is skipped and duplicate user IDs collapse. Existing rows, including canceled
ones, are left untouched, so a retried or duplicate import fills only missing
relations and never revives an explicit unfollow. Seeding failures are logged at
WARNING without failing the import.

## Bot execution and artifact reporting contract

Each dispatched or resumed Bot run receives only its dynamic execution context
in the message body: `todo_id`, `todo_execution_id`, the current-generation
`todo_execution_token`, the environment-specific Backend URL, and the current
objective. Runtime metadata repeats stable routing identifiers for observability but deliberately excludes the execution token. Bot behavior must not depend on metadata being propagated by a transport. Fixed
report/upload/complete paths, request formats, ordering, and failure handling
belong to the `todo-runner` Skill and are not duplicated in the runtime message.

Every dispatched or resumed run explicitly loads the `todo-runner` Skill from
the selected Bot's physical runtime engine before doing business work. Current
sources are:

- OpenClaw: `/home/admin/.openclaw/workspace/skills/skills-repo/infra/todo-runner/SKILL.md`
- Claude Code: `/home/admin/.claude_code/workspace/skills/skills-repo/infra/todo-runner/SKILL.md`
- AgentCoding: `/home/admin/.aicoding/workspace/skills/skills-repo/infra/todo-runner/SKILL.md`
- Hermes: `/home/admin/.harness/workspace/skills/skills-repo/infra/todo-runner/SKILL.md`

The Skill stays in the shared `infra` repository:
it is not installed into a Bot Default SkillSet and no link is created at the
`workspace/skills` top level. Direct loading is repeated for every
`[todo-execute]` and `[todo-resume]`, so a missing or unreadable source fails the
run instead of silently executing without the Todo protocol. The Skill derives
its fixed report/upload/complete URLs from `backend_url` and `todo_id` and owns
the stable execution and artifact-reporting procedure.

The identities form one hierarchy rather than three unrelated caller inputs:

```text
Todo / collab_context_id
└── todo_execution_id
    └── todo_execution_token
```

`collab_context_id` is the Todo's B-owned collaboration Context. A
`todo_execution_id` identifies one execution generation within that Context,
and its token authorizes artifact reporting and completion only for that
generation. The Bot therefore reports `todo_execution_id` plus the token; it
does not report or choose `collab_context_id`. The Backend resolves the Context
from the persisted execution and rejects executions that do not belong to the
Todo in the URL.

Issuing a replacement execution invalidates the previous generation. Marking
the Context complete also completes its active execution, so the token cannot
be reused after the run reaches acceptance. The public request field is
`todo_execution_id`; the old `execution_id` spelling is accepted only as a
temporary compatibility alias. A legacy `collab_context_id` request field may
be parsed during that window but is ignored and never used for authorization or
artifact persistence.

After at least one artifact is reported successfully, the Bot calls the
generation-scoped Complete endpoint with `todo_execution_id` and the same
`X-Todo-Execution-Token`. The endpoint appends one idempotent `task.completed`
event for that execution and may persist the caller's `summary` and structured
`result` as completion content. It intentionally leaves the execution credential
and Todo row unchanged; the existing scheduler observes the resulting Context
`done` state, invalidates the active credential, and projects the Todo from
`in_progress` to `pending_acceptance` for legacy Todos. For template Todos, the
Backend uses the execution's stage binding to advance the current stage after the
completion event is durable. There is no separate Bot-facing stage outcome
endpoint.

Artifact persistence and Context event storage are separate stores. The service
therefore persists the artifact first and appends `artifact.reported` only after
that succeeds. The event payload keeps `artifact_id`, `todo_id`,
`todo_execution_id`, and `run_id` as separate fields, plus artifact kind, name,
and concise summary. Retrying the same report reuses the content-deduplicated
artifact row, checks for an existing event with that `artifact_id`, and appends
only a missing event. Event append failure is returned to the caller so a retry
can heal the partial write; failed artifact persistence never creates a false
event.


## Context Boundary

```yaml
purpose: Own persisted Todo lifecycle, imported-source identity, automatic Context dispatch, runtime refresh, interactions, Product dialogs, notifications, and acceptance.
provides:
  - TodoServiceProtocol
  - TodoService
  - TodoExecutionServiceProtocol
  - TodoExecutionService
  - TodoScheduler
  - TodoResourceControl
  - TodoCandidateScopeHook
  - TodoRecord
  - TodoPage
  - TodoEventRecord
  - TodoCollaborationPort
  - TodoSourceServiceProtocol
  - TodoSourceService
  - TodoSourceInput
  - TodoAutoImportServiceProtocol
  - TodoAutoImportService
  - TodoBotTeamServiceProtocol
  - TodoBotTeamService
  - TodoProductCreationServiceProtocol
  - TodoProductCreationService
  - TodoProductProgressServiceProtocol
  - TodoProductProgressService
  - TodoArtifactQueryServiceProtocol
  - TodoArtifactQueryService
  - TodoProductStateSyncServiceProtocol
  - TodoProductStateSyncService
  - TodoProductStateSyncScheduler
  - TodoFollowerServiceProtocol
  - TodoFollowerService
  - TodoFollowerRecord
  - TodoFollowerState
  - TodoPlatformAutoProgressProjectionService
  - TodoProductInteractionServiceProtocol
  - TodoProductInteractionService
  - TodoProductInteractionScheduler
  - TodoNotificationPublisherProtocol
  - TodoNotificationPublisher
  - TodoExecutorSelection
  - TodoOwnerInput
  - BotTeamRecord
  - BotTeamRevisionRecord
  - TodoAutoImportRuleRecord
  - TodoAutoImportProgressRecord
  - InProcessTodoCollaborationAdapter
consumes:
  - TodoRepositoryProtocol
  - TodoFollowerRepositoryProtocol
  - TaskConfigRepositoryProtocol
  - TodoAutoImportRepositoryProtocol
  - TodoProductInteractionRepositoryProtocol
  - ProductProfileServiceProtocol
  - CollaborationCandidateScopeHook
  - RolloutProgressServiceProtocol
  - WorkOrderRepositoryProtocol
  - NotifySenderPlugin
  - ConfigFrontendUrlProvider
  - SpaceAccessServiceProtocol
  - BotRepository
  - CachePlugin
  - TodoCollaborationPort
  - TodoArtifactServiceProtocol
  - TodoSourceClientProtocol
  - MCPAuthPlugin
  - MCPCenterPlugin
  - HttpClient
internal_dependencies:
  - agentclaw.community.core.errors
  - agentclaw.community.core.repository.protocols
  - agentclaw.community.core.spaces
  - agentclaw.community.core.task.context_collab
  - agentclaw.community.core.task.task_discovery
  - agentclaw.community.core.task.task_config
  - agentclaw.community.core.task.todos
  - agentclaw.community.di.todo_config
  - agentclaw.community.kernel.lifecycle
  - agentclaw.community.log
  - agentclaw.community.plugin_api
```

### Change impact

Changes affect Todo create/read, imported-source identity and duplicate
prevention, automatic scheduling, the compensation Run endpoint, event and
interaction projection, follower relations and related-user filtering, Product
Human dialogs, notification delivery and fan-out, and acceptance. Repository state
transitions are compare-and-set operations so duplicate schedulers or operator
retries cannot move a Todo backwards. Context creation and Todo persistence are
not one cross-store transaction; dispatch therefore resumes from an already
bound Context when retrying. A does not own the legacy Context interaction table: those Human interaction
events and executor progress remain in B. Product Collet Todos do own the local
`ac_todo_product_interaction` dialog facts because they are Product-boundary
human actions and must remain readable when the external runtime changes; legacy
product state and generic runtime attempt states remain in B.

## Platform-auto Todo mode

Creation accepts `mode=platform_auto` with a responsible Human and **without**
`executor`/`bot_id`. Ordinary requests omit mode or use `manual` and retain the
existing executor contract. Space membership is checked for both paths; an
assistant's credentials never replace the caller's Space authority. The frontend
checkbox is off by default, disables executor selection when checked and resets
on reopening. List/detail executor labels show “平台代理”.

`ac_todo.mode` is persisted independently of status. Existing installations must
apply [the platform-auto mode migration](sql/2026_12_08_platform_auto.sql) once before
deploying these readers/writers; old rows default to `manual`. Fresh ORM schema
creation includes the column. Before deploying the materialized interaction
timeline, also apply [the Stage-name width migration](sql/2026_12_12_platform_auto_stage_materialization.sql)
once; it widens the materialized stage identity/progress columns from 64 to
256 characters, matching the runtime Stage-name contract. Old rows remain
readable and need no data rewrite. Inspect schema before applying DDL; no startup
migration or automatic history rewrite is performed.

TodoScheduler directly creates/binds a stable pending Product Collet with
`profile_id=None`; it never prepares a placeholder Profile. Mode prediction and
admission freeze the selected definition directly on that same Collet, with a
null `product_profile_id`. Existing bound and Profile-backed pending Collets remain
readable/recoverable; they are not rewritten. The scheduler may then mark the
Todo in progress; binding does not mean assistant decision or execution succeeded.
The [DSL delegation boundary](../context_collab/l6_products/collaboration_runtime/README.md#todo-platform-auto-delegation)
owns `context_collab_assistants`, the `context_collab_mode_predict` response, fallback,
precise ONLINE template requirements and five-minute harness recovery. No BotTeam
revision or legacy workflow is manufactured for a delegated task. Progress and
state synchronization consume all actual DSL root heads, not an invented legacy
current rollout. Pending decisions do not count as completed execution.
The legacy single-rollout LLM summary scheduler skips these tasks; their progress
comes from actual DSL Task facts and bounded Stage message details instead.
The DSL progress projector materializes the actual Stage-name skeleton and
per-StageRollout progress rows through the same scheduler lease used by legacy
Product Todos. It scans every bound delegated Todo across product statuses so existing
completed history is backfilled, while digest cursors keep steady-state ticks
bounded. This is the only interaction-timeline adaptation: the unchanged
timeline pipeline joins those rows through runtime Stage names. It does not add
legacy manual-stage review/cancel/resume commands or turn DSL work into a single
current-rollout workflow.


The Todo facade supplies `CandidateScopeBinding("todo_available_bots", todo_id)`
when creating a delegated Collet. `TodoCandidateScopeHook` is implemented in this
business domain and registered by Todo composition; context_collab never queries
Todo/Space/Bot repositories or interprets Space IDs for candidate selection.
The hook loads the persisted Todo, checks its platform-auto delegation and the
original Human creator, and reuses live Space membership authorization. It pages
through **all** current tenant/environment Bots assigned to that exact Space,
including private Bots and Bots owned by other team members. The hook reuses the
existing repository pagination API without changing its behavior; duplicate or
incomplete pages fail closed rather than silently truncating the pool. Eligible records
must be ACTIVE, live, unambiguous by Bot ID and have a usable owner. The existing
Personal/Team eligibility policy still applies; legacy NULL-Space records do not
expand this exact-Space candidate pool. Runtime reachability, product authority
and exact skill activation remain Host responsibilities, not inferred from ACTIVE.

The hook returns an abstract allowlist, including an intentional empty list when
no Bots qualify. Failed lookups/permissions never fall back to public discovery.
The engine re-queries this hook for later planning and final dispatch, so a Bot
moved out, deactivated or deleted after recruitment cannot receive a new task;
new eligible Bots may be discovered on the next query. Five-minute recovery,
retries and successor rollouts retain the same Todo reference. Assistant choice
from `context_collab_assistants` is independent of these execution candidates.

`todo.candidates.resolve`, `.space_access` and `.list` emit entry/return/failure
spans with the same collaboration log prefixes. `.summary` records fetched,
eligible and rejected counts; `.excluded` groups exclusions by safe reason code
(scope/owner/ambiguous-or-unavailable/live-state). Todo IDs and inherited
Collet/operation IDs correlate these with the
[Host's candidate diagnostics](../context_collab/l6_products/collaboration_host/README.md#execution-chain-logs).
Empty allowlists are logged as a summary here and rejected explicitly at G1
preflight; no logs include task content, membership details or credentials.
See the [generic hook contract](../context_collab/l6_products/collaboration_runtime/README.md#candidate-scope-hooks).
