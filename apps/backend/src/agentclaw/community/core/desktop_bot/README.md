# `agentclaw.community.core.desktop_bot`

Desktop-bot domain — variant of bot lifecycle for DeskOS-bound bots (BAAS device class).

## Context Boundary

```yaml
purpose: "Desktop-bot domain — variant of bot lifecycle for DeskOS-bound bots (BAAS device class)."
provides:
  - "DesktopBotService"
consumes:
  - "BotRepository"
  - "DeviceService"
  - "BaasService"
  - "BaaS-qualified HttpClient"
  - "SkillCenter factories"
  - "PassportPlugin"
internal_dependencies:
  - agentclaw.community.core.repository.protocols.bot    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.devices    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.skills_pool    # persisted layout selection for create/restart
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.devices
  - agentclaw.community.core.errors
  - agentclaw.community.core.events
  - agentclaw.community.core.mcp
  - agentclaw.community.core.service_bot
  - agentclaw.community.core.skill_center
  - agentclaw.community.core.skills_pool.native_creation
  - agentclaw.community.core.skills_pool.types
  - agentclaw.community.core.workspace
  - agentclaw.community.di
  - agentclaw.community.kernel.lifecycle
  - agentclaw.community.log
  - agentclaw.community.plugin_api.cache
  - agentclaw.community.plugin_api.http_client
  - agentclaw.community.plugin_api.passport
  - agentclaw.community.utils.avernet_tenant
  - agentclaw.community.utils.env_utils
```

### Change impact

DesktopBot lifecycle is a parallel track to standard bot; refactors that unify the two need to touch this domain carefully.
When the health reconciliation commits an ``OFFLINE -> ACTIVE`` transition for
the current Bot and binding, it publishes the existing
``RuntimeProjectionRequestedEvent`` as a best-effort wake-up. Event delivery
failure never rolls back the confirmed ACTIVE state; Desktop Skill Recovery's
low-frequency sweep is the missed-event fallback.

Periodic health scans use the shared BaaS HTTP pool and check up to five bots
concurrently. Workers renew the scan lease while a round is in flight, and
stop scheduling checks or writes when ownership cannot be confirmed.

The periodic walk reads batches of 50 through `search_bots_for_health_scan`, a
single-table, COUNT-free query filtered by environment, `bot_type`, soft-delete
flag and SQL status exclusions, ordered by primary-key `id` and paged with the
keyset `id > after_id` over `idx_bots_health_scan`. It avoids publish joins,
cross-table sorts and OFFSET shifting when rows flip to `RELEASED` mid-round,
which previously caused OceanBase query timeouts and skipped rows. Before the
periodic scan starts, startup runs `_recover_pending_bots` even when periodic
scanning is disabled. That best-effort read uses the user-facing `search_bots`
path because PENDING inclusion is not supported by the scan read; read failure
logs a WARNING and leaves PENDING recovery to the periodic scan or supervisor
without failing boot. Recovery writes go through the existing lifecycle logic.
See the [health scan repository tests](../../../../../tests/community/repository/bot/test_bot_repository_health_scan.py)
and [lifecycle tests](../../../../../tests/community/core/desktop_bot/test_lifecycle_periodic.py).
