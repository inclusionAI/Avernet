# `agentclaw.community.core.channel`

Channel domain — channel objects, channel-scoped bot service wiring, channel-side file ops.

## Context Boundary

```yaml
purpose: "Channel domain — channel objects, channel-scoped bot service wiring, channel-side file ops."
provides:
  - "ChannelService"
  - "Channel repositories"
consumes:
  - "BotService"
  - "DeviceFileSystem"
  - "DeviceSyncDispatcher"
  - "HttpClient (BCN-qualified, current user authentication)"
internal_dependencies:
  - agentclaw.community.core.repository.protocols.chat    # repository contracts consumed by this module
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.devices
  - agentclaw.community.di.modules
  - agentclaw.community.log
  - agentclaw.community.core.devices.services.device_filesystem
  - agentclaw.community.plugin_api.device_sync_dispatcher
  - agentclaw.community.plugin_api.http_client
```

### Change impact

Channel changes affect group_chat and bot_chat consumers; signature changes propagate via di/modules/skill_center_module.

Service Bot channel rows retain their immutable entity in `identity_id` after
Owner handoff. Legacy list/create parameters may name the current Owner; the
service normalizes these to the entity for transferable service Bots. Shared
defaults and personal/default Bot channel identities retain their legacy rules.
Stage generation and existing-channel synchronization resolve the Bot before
calling Owner-scoped workspace APIs. Those calls use its current Owner, while
channel collection uses the same identity as storage: stable entity for
non-default service Bots, legacy user identity for personal/default Bots.
The Owner-only HTTP config endpoint
checks current ownership independently; an entity locator grants no authority.

Bot-scoped BCN binding management uses the BCN-qualified HTTP client with the
current request's allowlisted authentication headers, like friendship admission.
It reads exact composite (`BotID:entity`, falling back to Owner) and bare Bot
targets (bare IDs require a scoped Backend binding link), deduplicates by binding
ID and never migrates message-routing targets.
Creation keeps the legacy composite target and Robot Code account key. Deletion
first checks binding membership in those targets; linked Backend channel rows
are removed after successful remote deletion. Reads project only safe form
fields. Plugin CRUD and unattended BCS synchronization remain unchanged.
