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

### OpenAPI workspace operations

The nine routes in
[`openapi_v1/resources/router.py`](../../adapters/http/openapi_v1/resources/router.py)
address the workspace filesystem directly: list, `/search`, `/stat`, `/upload`,
`/download`, `/download-dir`, `/preview`, `/mkdir` and DELETE. `FileEntry.path`
is the required workspace-relative operation address; nullable
`absolute_path` is the engine-view display/copy value and never an operation
address. `modified_at` and `readonly` are deliberately absent from `FileEntry`.
Listings are non-recursive, with `Page` applied over the whole directory; an
empty path lists the workspace root, and a path confirmed to be a file returns
400 `"path must refer to a directory"`. Download and `/download-dir` return raw
bytes (not an envelope); preview is capped at 1 MB (413).

`GET /search` takes `keyword` (1–200 characters, case-insensitive file-name
substring) and optional `path` subtree. `ResourceFileService.search_files`
returns `ResourceSearchResult{items, truncated}` for regular files only,
sorting each directory by name and skipping entries whose name starts with a
dot. Recursion uses [`search_policy.py`](search_policy.py): it never enters
dot-prefixed segments and skips protected system root directories except the
`skills/skills-local` and `skills-pool/skills-local` subtrees. The default
limit and scan budget are 500 entries; reaching either returns `truncated=true`.
Incidental directories the engine refuses to list
(`DevicePathForbiddenError`, the engine's HTTP 403 listing verdict) are skipped
with a WARNING — one denied directory must not abort the whole search as a 502 —
while the caller-supplied (addressed) search root keeps its verdict and
re-raises fail-closed; any other child-listing error still propagates.
The legacy `/files/search` route uses the same traversal policy and a 500-result
cap.

`GET /download-dir` accepts optional `path` (omitted downloads the whole
workspace) and returns an `application/zip` attachment named after the selected
root directory (`workspace.zip` for the root). The archive is built on disk
under a temporary file before the response starts; failures remove the partial
archive and successful responses delete it after streaming, with the root folder
prefixed to each archive member. OpenAPI limits are 5000 files, 100 MB per file
and 500 MB total, enforced from listing sizes before reads and again over
streamed bytes; exceeding them returns 413 `"Directory too large to download"`.
The walk also has a soft 45-second wall-clock budget
(`directory_download_guards.DIRECTORY_DOWNLOAD_TIME_BUDGET_SECONDS`, checked
before each device round-trip; `time_budget=None` opts out) and stops when the
caller disconnects. A spent budget answers HTTP 503 with the public envelope
`Service Unavailable` (the internal detail is `"Directory download exceeded the
time budget"`), and a disconnected caller gets a bare 499 response; abort-probe
failures are fail-open. A provider 404 for a missing directory becomes HTTP 404
`"Resource not found"`, while other provider failures map to 502.

`ResourceFileService.iter_directory_files` walks the device filesystem
level-by-level and applies the directory-download filter: dotfiles are skipped
at every level, hidden system names only when archiving the workspace root, and
`__pycache__` directories at any depth (because the device refuses to serve
`*.pyc` bytes). A plain file named `__pycache__` is not pruned; system-named
directories still descend; interactive listings are unaffected. Vanished
entries mid-walk are skipped, while an entry error aborts the download. The
per-file read does not repeat the size pre-check: the listing cap and the
streamed-bytes recount still enforce it with one fewer device round-trip. The
legacy zip route has its own older size caps and consumes the same shared
search policy rather than these OpenAPI caps.
