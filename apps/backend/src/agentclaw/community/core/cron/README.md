# `agentclaw.community.core.cron`

Cron / scheduled-job relay — relays scheduled actions to bots via device service.

## Context Boundary

```yaml
purpose: "Cron / scheduled-job relay — relays scheduled actions to bots via device service."
provides:
  - "CronRelay service"
  - "CronAdminServiceProtocol (privileged list and disable only)"
consumes:
  - "BotService"
  - "BotRepository (explicit Bot pages only)"
  - "DeviceService"
  - "RuntimeBindingResolutionService"
  - "CollaboratorService"
internal_dependencies:
  - agentclaw.community.core.engine_runtime.errors    # translate unavailable runtime states into actionable Cron errors
  - agentclaw.community.core.runtime_binding
  - agentclaw.community.core.bot_collaborator
  - agentclaw.community.core.access
  - agentclaw.community.core.repository.protocols.bot    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.publishing    # repository contracts consumed by this module
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.aicoding.protocols    # hosted workspace ensure contract used by the 7x24 auto-setup service
  - agentclaw.community.core.devices
  - agentclaw.community.core.events.bus
  - agentclaw.community.core.events.types
  - agentclaw.community.core.service_bot
  - agentclaw.community.di
  - agentclaw.community.kernel
  - agentclaw.community.log
  - agentclaw.community.plugin_api.device_adapter_transport
  - agentclaw.community.utils.env_utils
  - agentclaw.community.utils.io_executor
```

### Change impact

Misfires here cause silent data updates at the wrong cadence. Schedule-key changes require careful migration.

### Single-container targeting

POST /api/cron accepts runtime_stage (draft/verify/online), device_uuid (runtime
instance UUID), and operator_id (creator and
Caller identity). The authenticated operator (internal authenticated_user_id) remains separate from
the requested operator_id/Caller identity;
delegation requires existing Bot ADMIN/OWNER permission. Independent Caller targets
only support online and must reference an existing Caller binding. Teclaw service
Bots use their service stage bindings, including for explicit instance selection. Device
membership is validated before forwarding once. No provisioning or fallback
occurs. Omitted creation target fields preserve the legacy draft behavior.

Detail, update, delete, run, runs and running accept the same target fields.
Draft history with a device UUID does not require an explicit operator ID:
it uses the authenticated actor and validates the instance against the resolved
runtime binding, matching immediate execution. Published UUID-only history
keeps its existing aggregation behavior. Refreshing history never executes a task.
Clients consume `runs` independently of the optional `input` display hint.
The adapter caches the last observed job message per service. It can be stale
after an external edit or null after a restart or eviction. A history timeout
returns HTTP 504 at the adapter and must not be interpreted as an empty run list.
Explicitly selected published instances permit complete edits and deletion.
Legacy untargeted published management retains its existing broadcast restrictions.
Creation/detail results expose runtime_stage, device_uuid and operator_id
for subsequent management. Targets are container-local and are not migrated when
a container is replaced. CronTargetedOperationsMixin records request, resolved
binding, transport result/failure and response events without connection credentials.

### Update no-op and timeout classification

An adapter HTTP 400 containing `no fields to update` (case-insensitive) is an
idempotent no-op only when the update body is empty/None or contains only
recognized update keys (`name`, `enabled`, `schedule`, `timezone`, `command`,
`timeout_secs`, `model`, `runtime`, `engine_properties`, `notify`). Unknown or
misspelled keys keep the adapter 400. A recognized no-op returns success with
`message: "No fields to update"`, `data` from a read-back of the current task,
or `data: null` when read-back confirms 404. Other read-back failures warn and
re-raise rather than being reported as a no-op or missing task. For the legacy
`update_cron` route, adapter 4xx responses log WARNING with their status while
5xx responses log ERROR and map to `error_code` 500; this boundary does not
generalize to other cron routes.

Cron transport reads use a 10-second timeout and writes 30 seconds. The service
wraps each adapter call in `asyncio.wait_for` and maps a timeout to
`CronApiTimeoutError`; `DeviceAdapterTimeoutError` is a `TimeoutError` subclass,
so an adapter HTTP 504 also becomes `CronApiTimeoutError` with the adapter error
as its cause. Non-504 adapter HTTP statuses and 404 stay
`DeviceAdapterHTTPStatusError` and `DeviceAdapterEndpointNotFoundError`.
OpenAPI maps both `CronApiTimeoutError` and `DeviceAdapterTimeoutError` to HTTP
504; adapter endpoint-missing maps to 404 and other adapter HTTP errors to 502.
See the [timeout tests](../../../../../tests/community/core/cron/services/test_cron_runtime_targets_timeout.py)
and [no-op boundary tests](../../../../../tests/community/endpoints/test_cron_router_update_noop_boundary.py).

### Default list and Caller identity

GET /api/cron with no operator_id/device_uuid supports bot_id=all and a specific
Bot. Teclaw service Bots use draft/verify/online service bindings even when
call_type=caller; no independent Caller instance is required. With no runtime_stage,
or with runtime_stage=online, non-Teclaw Caller service Bots
contribute only the authenticated user's existing Caller instances; their parent
service draft/verify/online targets are not added. The Bot owner's identity stays
separate from the authenticated Caller. Every returned Caller row includes
runtime_stage=online, device_uuid where applicable, and operator_id. Missing or
unavailable Caller instances produce failed_targets while other Bots remain
queryable; adapter read timeouts there are classified as cron_api_timeout with a
warning log, matching the batch runtime-target classification. No Caller
provisioning or parent fallback occurs.

Explicit draft/verify filters preserve their existing parent-stage query behavior,
including OpenAPI draft-only queries. Explicit operator_id/device_uuid still use
the existing targeted-list contract requiring a specific Bot and runtime_stage.
Auto-selected Caller reads reuse its transport and request/response/failure
diagnostics after binding resolution and instance enumeration establish
authorization and device membership.

Instance expansion and query preparation offload synchronous repository and
provider reads to the dedicated bounded ``cron`` I/O executor pool under
per-stage concurrency limits, releasing the query-preparation permit before
awaiting remote HTTP transport (which runs on the separate ``transport`` pool).
``list_all_crons`` batches publish-record and device-binding reads per request
in ``CronListRequestContext``, resolves non-Teclaw Caller bindings with bounded
concurrency, and pipelines per-target instance expansion directly into Cron
fetches without waiting for unrelated Bots to finish expanding. Preparation
diagnostics (``cron.prepare.*``) and request summaries (``cron.list.summary``)
record identifiers, outcome, queue time, and elapsed time without logging
connection credentials. Cancelling an await does not stop synchronous provider
work that is already running.

### Owner handoff and resource addressing

Resolve the Bot before selecting a runtime. Published verify/online bindings
(including a retained verify instance from a successful publication) are looked
up by `source_bot_pk = bot.id`, status and environment. Publication `owner_id`
is a historical resource locator and must not be compared with the current
Owner. Targets and response ownership still carry the resolved Bot's current
Owner; authorization and authenticated Caller identity remain unchanged.
Both legacy `/api/cron` and OpenAPI `routines` consume this same resolver.
The existing indexed source-Bot repository query is reused, without adding
per-task queries or provisioning runtime instances.

### Explicit Bot-page listing

`list_crons_by_bot_page` is an opt-in page API, separate from `list_all_crons`.
It reads complete authorized owner/collaborator metadata through
`BotRepository.list_for_bot_pagination`, filters unsupported engines, then slices
before Caller resolution, runtime target construction, connection preparation,
instance expansion or transport. `total` counts eligible Bots, including empty
and failed Bots; it is not a task count. Ambiguous owner+Bot locators fail the new
query rather than merging identities. Engine-ineligible Bots are filtered before
that locator guard, and business type (`personal`/`desktop` vs `service`) is part
of the existing addressing dimension, so same-owner namesakes with different
types are counted and paged separately. Identical owner+Bot+type triples still
fail closed. Metadata failures fail the whole request.

The shared runtime aggregation retains existing stages, actors, failure fields
and task deduplication. The legacy list keeps its original enumeration and
**task-count** total. OpenAPI routines and other old callers continue using it.
Only explicit `/api/cron?bot_page=…&bot_page_size=…` responses add Bot `total`;
old HTTP responses never add that field (including null). Page size is 1..20,
page starts at 1; targeted runtime parameters cannot be combined with Bot pages.
Out-of-range pages succeed empty with an accurate total and no runtime calls.
No retries, backfill or provisioning are introduced.
