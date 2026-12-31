# `agentclaw.community.core.devices`

Device / engine domain — engine binding, health probing, readiness, sandbox provisioning, OSS↔NAS migration.

Connection authorization resolves the Bot linked to a binding first and uses
its current `owner_id`. Published bindings resolve via `device_props.bolt_id`
and eval-sandbox bindings resolve via `device_props.bot_id` alongside the
binding's `entity_id`. Historical bindings with no linked Bot retain their
standalone entity-owner rule. Lookup failures deny access; the retained entity
never grants former-Owner access to a linked private Bot. Public visibility and
existing collaborator checks remain in place across `DeviceService`,
`LocalDeviceService`, and `BaasDeviceService` before upstream connection lookup.
Instance-list queries (`get_instances` / `get_instances_by_bot`) require
`operator`, apply the same read-authorization boundary, and additionally permit
configured `admin.super_admin`.

For BaaS file writes, the device filesystem exposes `DeviceFileSystemReadOnlyError`
only when the Engine upload response contains its explicit read-only marker. Other
403 responses, older Engine 500 responses, and transport failures remain errors
without being classified as read-only. This does not promise atomic writes or
change the permissions of the underlying filesystem.

## Guarded device restart

A background caller can supply `require_active_binding_id` to `restart_bot` /
`restart_bot_async` so automatic recovery defers with `DeviceRestartDeferred`
whenever the Bot or binding is no longer `ACTIVE`, the binding changed, the
Bot restart lock is held, or an existing BaaS/coding restart is already in
flight. When preconditions pass, it executes the standard restart lifecycle.

A recovery marker is binding-private (`device_props.passport_recovery`). Write
it through the row-locked property compare-and-set with the expected device,
provider, status, and physical identity. Ordinary property updates and binding
reuse preserve the marker.

## Staff template overrides

Staff template overrides (`system/personal_bot_test_template_whitelist`) match
both the owner and the resolved BaaS engine bucket. A mapping contains
`engine`, `staff_ids` and `template_uuid`; omitting `engine` means **OpenClaw
only**, for both legacy single records and entries in `mappings`. Unmatched
engines retain normal template selection, including explicit template UIDs.
Different UUIDs for the same owner and bucket are ambiguous and fall back.
This lookup does not broaden eligibility for ARCA-to-BaaS restart migration.

## Market CLI startup

Bootstrap reconciles Passport and returns the Default CLI manifest version,
digest and CLI codes. Engine startup restores its market CLI snapshot from
`<bot-data>` using the runtime stage or versioned migration path.

Teclaw whole-artifact composition can encounter a SkillSet control-plane
conflict before device delivery. Dict-returning methods retain the reason and
safe conflict context; boolean MCP methods propagate the typed error to the
per-Bot MCP orchestration boundary so a sibling Bot can still succeed. No
connection payload or transport credentials are included in that warning.

## Context Boundary

```yaml
purpose: "Device / engine domain — engine binding, health probing, readiness, sandbox provisioning, OSS↔NAS migration."
provides:
  - "DeviceService"
  - "DeviceBindingRepository protocol"
  - "Engine health & readiness services"
  - "SandboxInstanceProbe"
  - "Device error types"
  - "Device event types"
  - "LayoutInitializationConfirmationProtocol"
consumes:
  - "BotManagement repo + service"
  - "EventBus"
  - "StoragePath"
  - "SystemConfig"
  - "BaasService"
  - "TracerPlugin"
  - "PassportPlugin"
  - "DeviceAccessor (models only)"
  - "Layout initialization confirmation implementation"
internal_dependencies:
  - agentclaw.community.core.skill_center.errors # preserve typed whole-artifact compose conflicts
  - agentclaw.community.core.mcp.services.cli_passport_scope
  - agentclaw.community.core.repository.protocols.chat
  - agentclaw.community.plugin_api.object_storage
  - agentclaw.community.core.ports.runtime_binding
  - agentclaw.community.core.ports.manifest_delivery  # confirmed whole-artifact MCP receipt
  - agentclaw.community.core.access    # configured super-admin scope for instance restart
  - agentclaw.community.core.repository.protocols.bot    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.devices    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.publishing    # repository contracts consumed by this module
  - agentclaw.community.core.base    # declarative Base for the devices-owned ORM model
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.bot_collaborator
  - agentclaw.community.core.config
  - agentclaw.community.core.common_config
  - agentclaw.community.core.config_compose    # teclaw_paths — namespaces/mappers used by the device-fs dispatcher (B6)
  - agentclaw.community.core.events
  - agentclaw.community.core.service_bot
  - agentclaw.community.core.services    # {identity,resource,config}_addressing mapper builders for dispatch_addressed (B6)
  - agentclaw.community.core.storage
  - agentclaw.community.core.system_config
  - agentclaw.community.core.task_queue
  - agentclaw.community.core.utils
  - agentclaw.community.core.workspace
  - agentclaw.community.di
  - agentclaw.corp.di    # corp-only device services (ARCA) — relocate to corp/ in B11 T3.4
  - agentclaw.community.kernel.lifecycle    # BaaS publish task lifecycle registers task_queue handlers
  - agentclaw.community.kernel.device_dto    # neutral CommandResult / ResourceSpecification / OutBound DTOs (B6)
  - agentclaw.community.kernel.bot_config    # BotConfigArtifact — the whole-artifact payload teclaw_device_sync delivers
  - agentclaw.community.log
  - agentclaw.community.core.devices.services.device_filesystem    # DeviceFileSystem — return type of the core device-fs dispatcher (B6)
  - agentclaw.community.plugin_api.http_client    # HttpClient used by BaaS transports
  - agentclaw.community.plugin_api.device_sync    # DeviceSyncPlugin — return type of the core device-sync dispatcher (B6)
  - agentclaw.community.plugin_api.devices    # DeviceAccessor — injected into DeviceFilesystemDispatcher (B6)
  - agentclaw.community.plugin_api.drm    # DRM dynamic-config reader plugin (B6)
  - agentclaw.community.plugin_api.models
  - agentclaw.community.plugin_api.outbound_rules    # OutboundRuleProvider (kernel rule) injected into ArcaDeviceService (B6)
  - agentclaw.community.plugin_api.eval_env    # DYNAMIC_ENV_TAG_KEY 常量引用（eval 设备路由）
  - agentclaw.community.plugin_api.passport
  - agentclaw.community.plugin_api.tracer  # correlation for instance diagnostics
  - agentclaw.community.plugin_api.sandbox_runtime    # SandboxRuntimeClient — ARCA SDK I/O seam (B6)
  - agentclaw.community.plugin_api.secret_resolver    # build_outbound_operation_rule 接 SecretResolver, 收口 Mist→layotto 硬依赖
  - agentclaw.community.utils
  - agentclaw.community.utils.env_utils
```

### Change impact

Owns the engine/device binding lifecycle. Schema changes (binding table, engine config dir) require migration. Health-probe contract is consumed by Prom-style monitoring outside the repo.

### Pool-native creation recovery

An ACTIVE BaaS binding can outlive a failed Bot-link write. After the guarded
repository recovery links it to its Bot, an unconfirmed `pool_initializing`
startup re-dispatches only the existing instance-bound watchdog callback. Both
`create_bot` and `provision_bot` retries also delegate pending confirmation to
the binding's provider before returning an already bound Bot, so a transport
failure after committing the recovered link remains retryable. This does not
allocate another device or repeat container initialization. It
uses the retained callback token and current startup identity; it does not repeat
bootstrap, container initialization, publish polling, or migration. Dispatch
errors propagate so the same creation can be retried without failing the ACTIVE
runtime. A matching persisted confirmation makes recovery idempotent. Legacy
and pre-Native Pool bindings retain their old startup wire. The HTTP adapter
catches `LayoutInitializationConfirmationError` through the devices contract,
not through the concrete Skills Pool implementation.

Pool data-init dispatch passes an immutable binding/device/startup/claim token
to the worker. Its `in_progress`, `completed`, `failed` and temporary credential
writes use the same Binding→Bot guarded transaction as the dispatch lease;
an expired worker cannot overwrite its replacement's state. Current checkpoints
renew the lease without changing Bot state. A delayed LLM result must pass a
claim checkpoint before bounded downstream sync; a superseded result is dropped.
Legacy/manual calls without a claim retain the existing BotService write path.

### Single-instance restart authorization

Restart accepts the resolved Bot's current Owner, configured `admin.super_admin`, or an explicit
Bot collaborator (MEMBER or ADMIN). Resolve the Bot by the binding-owned
`device_props.bolt_id` and `entity_id`; the draft Bot binding is not the runtime
binding. Public visibility and space-derived grants do not authorize this
mutation. Missing authorization dependencies fail closed. BaaS receives the
actual caller identity. Binding provider, environment and ACTIVE checks apply
to every role before any restart request.

The binding's entity remains a resource locator after handoff. Bootstrap resolves
the Bot before querying Passport with that immutable entity, including when the
compatibility request names the current Owner. Only unlinked historical bindings
retain standalone entity ownership; a linked Bot's former Owner gains no grant
from the retained binding identity.

### Bootstrap callback rejections

`DeviceServiceRouter.bootstrap_device_auth` logs its start identifiers, then
fails closed on missing startup inputs. An unknown Bot logs ERROR
`[bootstrap_device_auth] Bot not found: bot_id=..., owner_id=...` and raises
`DeviceNotFoundError`. A `DEVICE-` prefixed BaaS device skips binding lookup;
for any other device with no binding record the callback logs
`bootstrap_device_auth_binding_missing device_id=... bot_id=... owner_id=...`
at WARNING and raises `DeviceNotFoundError`. Both surface as the adapter's
HTTP 40404 envelope. An empty resolved agent code logs ERROR and raises
`DeviceServiceError`; Passport token lookup or empty-token failures remain
errors. See
[`device_service_router.py`](services/device_service_router.py).
