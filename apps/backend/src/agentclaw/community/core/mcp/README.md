# `agentclaw.community.core.mcp`

MCP (Model Context Protocol) domain — config, auth, and sync for MCP servers bound to bots/devices.

## Context Boundary

```yaml
purpose: "MCP (Model Context Protocol) domain — config, auth, and sync for MCP servers bound to bots/devices."
provides:
  - "EffectiveMCPStateReaderProtocol"
  - "MCPConfigService"
  - "MCPScopedConfigService"
  - "MCPAuthService"
  - "MCPSyncService"
  - "MCPMarketService"
  # Request-agnostic config flow extracted for both API surfaces (internal
  # /api/mcp and public /openapi/v1/bots/mcp).
  - "UnifiedConfig"
  - "read_unified_config"
  - "write_unified_config"
  # Header-group Service API types live in scoped_config_contract; the flow
  # implements this interface without making API consumers import the flow.
  - "HeaderGroup"
  - "URLRule"
  - "ScopedMCPConfig"
  - "BotMCPConfigPatch"
  - "BotMCPConfigUpdate"
  - "MCPScopedConfigServiceProtocol"
  - "read_scoped_config"
  - "write_scoped_config"
  - "effective_mcp_url_override"
  - "list_marketplace_servers"
  - "list_marketplace_tenants"
  # Presentation helpers shared by both surfaces.
  - "mask_api_key"
  - "strip_ext_info"
  - "strip_ext_info_from_list"
  - "is_network_type_visible"
  - "normalize_network_types"
  - "primary_transport_protocol"
  - "ALLOWED_NETWORK_TYPES"
  # Dependency-free domain errors each surface maps.
  - "McpError"
  - "McpServerNotFoundError"
  - "McpHeadersInvalidError"
  - "McpConfigValueError"
  - "McpSyncFailedError"
  - "McpMarketUnavailableError"
consumes:
  - "BotRepository"
  - "DeviceMCPSyncPlugin"
  - "DeviceAccessor"
  - "MCPAuthPlugin"
  - "MCPCenterPlugin"
  - "SecretResolver"
  - "PassportPlugin"
  - "CallerIdentityRepositoryProtocol"
internal_dependencies:
  - agentclaw.community.core.digital_employee.contracts
  - agentclaw.community.core.bot_config_surface    # BotConfigCoords, the shared config-category address type
  - agentclaw.community.core.repository.capability_desired_state_types
  - agentclaw.community.core.repository.protocols.bot    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.identity # Caller identity overrides used for Passport scope sync
  - agentclaw.community.core.default_capabilities
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.config
  - agentclaw.community.core.devices
  - agentclaw.community.core.errors    # Domain error for inherited Passport scope violations
  - agentclaw.community.core.skill_center.capability_projection_reconcile
  - agentclaw.community.core.skill_center.runtime_projection_contract
  - agentclaw.community.core.skill_center.errors    # SkillSet control-plane error taxonomy the config flow passes through
  - agentclaw.community.core.workspace
  - agentclaw.community.di.modules
  - agentclaw.community.log
  - agentclaw.community.plugin_api.cache
  - agentclaw.community.plugin_api.device_mcp_sync
  - agentclaw.community.plugin_api.device_sync_dispatcher
  - agentclaw.community.plugin_api.devices
  - agentclaw.community.plugin_api.mcp_auth
  - agentclaw.community.plugin_api.mcp_center
  - agentclaw.community.plugin_api.passport
  - agentclaw.community.plugin_api.secret_resolver
  - agentclaw.community.di.config
  - agentclaw.community.utils.avernet_tenant
  - agentclaw.community.utils.env_utils
```

### Change impact

MCP config changes resolve per Bot: explicit `ac_bot_mcp_config` fields override
the owner's `ac_user_mcp_config`, then Center/default values fill the remainder.
For normal Center endpoints, Header maps merge by case-insensitive name: the
Bot's explicitly named values win while other user-default names remain
inherited. A Bot `headers: {}` no longer blocks user Headers. A product
config-groups save atomically replaces user/Bot Header maps without changing
installation or unrelated connection fields; projection after commit is
best-effort. See ADR 0015 for the deliberate compatibility change.
They propagate to running engines through `DeviceSync`; the same resolver is used
for restart/whole-artifact composition. Contract changes therefore affect Manifest
apply, user-config fan-out, every DeviceSync implementation, and OCB's ARCA adapter.

User-default fan-out is best-effort: the persistent `ac_user_mcp_config` row is
the desired state, and only Bots whose effective MCP state contains the changed
server are projected. Unrelated Bots receive neither a device probe nor an
outcome. A selected Bot's resolution, probe, dispatch, or delivery failure is
returned in `sync_results` and does not roll the row back; `sync_summary`
reports the affected/synced/offline/failed counts. When a selected Bot lacks the
MCP at runtime, the result is `RUNTIME_DRIFT` and the Bot is fully reconciled.

A custom user or Bot URL inherits user-explicit Headers by name, independently
of URL selection, but not Center-bound platform defaults, managed credentials,
or legacy `api_key` in the server entry. Bot URL wins over user URL, which wins
over the Center endpoint. See ADR 0016. Container-wide mcporter
`headerPolicies` remain host-matched runtime policy, however; this core module
neither emits nor disables them per server.

## Default capability rosters

Default MCP servers and CLI items are selected by engine bucket in
[services/_defaults.py](services/_defaults.py). Built-in community lists cover
openclaw, moltis, teclaw, claude_code and hermes; there is no built-in
`aicoding` roster, so an unregistered `aicoding` bucket resolves empty
(fail-closed). The bucket comes from
[default capability routing](../default_capabilities.py), which normalizes the
engine and template type and considers the server-managed
`template_config.engine_form` marker (form-marked `claude_code` Bots can route
to `aicoding`).

Deployments may replace a bucket's default roster:

- `register_default_mcp_servers(engine_type, servers)` and
  `register_default_cli_items(engine_type, items)` normalize the engine key to
  lower snake case and install a deployment-owned roster. A registered roster
  replaces the built-in list for that bucket, including an empty roster.
- `clear_registered_default_capabilities()` removes all registrations and is a
  test/bootstrap reset helper.
- Community builds register nothing. Enterprise compositions register their
  own rosters at startup and keep those lists outside public source.

The aicoding resolvers
([mcp_defaults.py](../bot_management/engines/aicoding/mcp_defaults.py),
[cli_defaults.py](../bot_management/engines/aicoding/cli_defaults.py)) merge
template presets from
`ext_info.template_config.bot_template_config.preset_capabilities` by
`server_code` or `cli_code`, respectively. Existing default entries keep their
position and are field-overridden by the preset; new entries with a nonblank
string identity are appended in template order; malformed or identity-less
entries are ignored.

## Outbound Bot context

Bot-scoped remote MCP configuration includes `X-TC-Bot-Id`, whose value is the
current platform business `bot_id`, not a device ID or engine-specific ID.
`MCPConfigService.build_mcp_sync_payload` adds it after all Header merging;
configured values with the same case-insensitive name cannot override it.
Both incremental DeviceSync and whole-artifact composition supply the target
Bot ID, independently of engine type. Custom URLs also receive this context;
it is not a Center-bound credential and does not change existing authentication.

Only user-scoped catalog preflight, which has no target Bot, omits `bot_id`.
LOCAL/stdio MCP configuration is unchanged. Downstream services decide how to
consume the Header; it provides context, not proof of authorization. Existing
runtime configurations acquire it on their next configuration sync/reprojection;
no database migration, new setting, or alternate Header name is introduced.

## Offline and transport failures

MCP detail delivery checks persisted state before provider I/O: a Bot whose
status is `OFFLINE`, or whose current binding `binding_id` resolves to persisted
status `OFFLINE` via `DeviceContextResolver.binding_status()`, raises
`DeviceOfflineError` without a provider request. A structured offline response
(`404 NO_ACTIVE_DEVICES` or a non-2xx envelope carrying a device offline marker)
also raises `DeviceOfflineError` with zero retries; `503 NO_ACTIVE_DEVICES`
remains a transient startup response and is retried.

Transport request errors and retryable HTTP statuses `500`, `502`, `503`, `504`
use delays of 1, 2 and 4 seconds (four attempts total). Exhausted delivery
records a safe reason — `TIMEOUT`, `NETWORK_ERROR`, `NO_ACTIVE_DEVICES`, or
`HTTP_nnn` — rather than raw response bodies. During fan-out, the first offline
device aborts remaining MCPs for that device: siblings log at INFO and the first
failure logs a safe WARNING digest. Skill-set projection degrades to a `PENDING`
MCP projection without ERROR logs; other delivery failures retain ERROR and
uncertain-delivery handling. Failed offline Bot sync returns the existing quiet
failure (`synced: false`, `reason: 设备离线`) instead of a raw runtime error.
`filter-servers` treats no-active-device/offline responses as expected steady
state: WARNING, successful filter (`True`), and no ERROR; other failures remain
ERROR and `False`. See the
[transport tests](../../../../../tests/community/core/devices/test_mcp_device_transport.py),
[delivery tests](../../../../../tests/community/core/mcp/services/test_detail_delivery_offline.py),
and [projection tests](../../../../../tests/community/core/skill_center/test_per_domain_mcp_offline_projection.py).

## Bot MCP configuration OpenAPI

Use `GET /openapi/v1/bots/{bot_id}/mcps/{server_code}/config` to read the
addressed Bot's explicit Header names and URL presence. Header values and a
present URL are shown as `****`. A missing URL is `null`. An empty result says
only that the Bot has no Header or URL overrides. The endpoint requires MEMBER
access.

`PUT` on the same path requires explicit ADMIN access and the Bot's edit lock
when applicable. Applications also require a live grant for the addressed Bot.
Use the shared Bot address parameters `entity_id` or its deprecated alias
`owner_id`. For an App call, `user_id` identifies the delegating user.

For example, `{"headers":{"X-Region":"cn"},"url":null}` sets one Header and
clears the Bot URL. Omitted fields and Header names retain their stored values.
Names match case-insensitively. A null Header value clears that single override
and restores inheritance. An empty string is a Header value, and an empty
`headers` map leaves all Headers unchanged. The entire `headers` field must be
an object; `headers: null` is invalid. Omit `url` to preserve its override;
`url: null` clears it. A custom HTTP(S) URL can be staged
before the server is registered. The write touches only the addressed Bot's
overrides. Manifest Apply can later replace or clear those overrides.

The response reports `desired_state.status` as `COMMITTED` or `UNCHANGED`.
`runtime_projection.status` is `CONVERGED` when delivery succeeds, `SKIPPED`
when the MCP is not effective, or `DEGRADED` when delivery fails. A failed
delivery leaves the saved override available to GET. Repeat the PUT to retry
projection for that Bot and MCP. A successful projection confirms delivery,
while MCP reachability requires a separate check. Staging overrides does not
install the MCP.

**A URL change can redirect user-explicit Headers**, including a user-supplied
`Authorization` Header. Bot and inherited user Header rules apply to the new
URL. Center-bound legacy API keys, platform default Headers and managed
credentials are excluded by the existing custom URL rules. See [ADR 0016](../../../../../../../docs/adr/0016-mcp-url-and-explicit-headers-are-independent.md).

## Legacy marketplace adapter errors

When the marketplace dependency raises `McpMarketUnavailableError`, the legacy
HTTP adapter returns HTTP 502 with the fixed detail `MCP Center unavailable`
and never copies upstream message text into the response:
`GET /api/mcp/market/list` (forwarding filter parameters to
`list_marketplace_servers`), `GET /api/mcp/tenants` (forwarding `tenant_code`
and `arch_domain_code` to `list_marketplace_tenants`) and
`POST /api/mcp/config-groups`. `GET /api/mcp/market/detail` and
`GET /api/mcp/config-groups` retain their existing exception behavior rather
than mapping this error. The adapter lives in
[`adapters/http/mcp/router.py`](../../adapters/http/mcp/router.py); the
exceptions originate in `config_flow` and the marketplace service boundary.
