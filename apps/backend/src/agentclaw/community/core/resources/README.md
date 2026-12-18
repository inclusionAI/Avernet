# `agentclaw.community.core.resources`

Resource domain — file upload, listing, deletion against the device filesystem (with NAS path resolution).

## Context Boundary

```yaml
purpose: "Resource domain — file upload, listing, deletion against the device filesystem (with NAS path resolution)."
provides:
  - "ResourceService"
  - "FileService"
  - "Resource repository"
consumes:
  - "BotRepository"
  - "BotService"
  - "DeviceService"
  - "DeviceFileSystem (transitional: FileService P0 else-branch injection)"
  - "PassportPlugin (yuque permission sync, injected via the plugin Protocol)"
internal_dependencies:
  - agentclaw.community.core.errors
  - agentclaw.community.core.repository.protocols.bot    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.platform    # repository contracts consumed by this module
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.devices
  - agentclaw.community.core.ports.resource_rows_port  # ResourceRowsPort — the one write the apply engine's resources materialiser makes to these rows
  - agentclaw.community.core.workspace
  - agentclaw.community.log
  - agentclaw.community.core.devices.services.device_filesystem
  - agentclaw.community.plugin_api.passport
```

### Change impact

Upload signatures here flow up to api/resources routes — the kw-only (data, filename) shape is the R7-correct contract; reverts to UploadFile pull FastAPI back into core.

### Legacy resource IDs

A numeric ID is global. Detail, preview and download therefore check the same
Bot permission as list, without an edit lock. The legacy service additionally
matches the row's `bolt_id` and workspace entity before returning it.
Upload metadata takes precedence. Without it, a non-default Bot's `entity_id`
or `owner_id` identifies the workspace because `user_id` may identify the
collaborator who created the row.
Default Bots and rows without a Bot record fall back to the row's `user_id`.
Missing rows, workspace mismatches and deleted files return 404. Deleted links
remain readable with status `deleted`. Legacy deletion uses the same lookup
and requires a bound device for every resource type, including URLs, nodes and
links. Device resolution uses the Bot's workspace entity even when a collaborator
deletes the resource. An unbound default Bot returns 500 and retains the metadata.

Legacy download, preview and physical deletion use the workspace device filesystem
for BaaS and for Arca with a sandbox ID. BaaS uses a binding without a sandbox ID.
Provider discovery uses the current Bot owner. After a handoff, paths and
binding resolution still use the workspace entity. If the device ID lookup
misses, an existing BaaS binding can still supply the provider.
A missing remote file returns 404 without falling back to local disk. Deletion
schedules the remote operation and does not wait for physical removal.

### Desktop link management

LinkWorkflowProtocol exposes owner-scoped list/create/update/delete to the new
OpenAPI adapter. Mutations reuse ResourceService and Yuque resolution. A resource
must match both bot_id and owner_id before mutation. New calls request strict
Passport synchronization: failures propagate, including persistence failures.
Legacy sync_yuque_permissions callers retain the default best-effort behavior.
A failed external synchronization may follow a persisted resource write; callers
should reload the resource before retrying. Batch operations are not atomic.
