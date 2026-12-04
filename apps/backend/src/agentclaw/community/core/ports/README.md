# `core/ports` — outbound ports

## What lives here

A **port** in this package is an *outbound* boundary: the narrow contract a
piece of core states for something it calls **out** to, named by what the
caller needs rather than by what any implementation happens to offer. It is
the consumer's vocabulary, published where both sides can reach it.

That is the distinction against the two neighbouring things it is easy to
confuse it with:

| | Owned by | Shaped by | Example |
|---|---|---|---|
| **Service API Protocol** (`community/api`, `core/<domain>/*_protocol.py`) | the provider | everything the service offers | `DirectActivationServiceProtocol` — ordinary and Manifest-specific capability commands **with** `project` |
| **Outbound port** (here) | the consumer | only what the consumer calls | `ActivationPort` — the apply-relevant surface, **no** `project` |
| **Repository protocol** (`core/repository`) | the persistence layer | one aggregate's storage | `SkillRepository` |

A port is narrower than the service Protocol on purpose. `ActivationPort`
omits `project` because choosing whether a write projects to a running
container belongs to the manifest delivery strategy, not to the materialisers
that call through the port — so the type they hold must not be able to express
the choice. Narrowing is the design, not an oversight.

## Why a package of its own

A port names a relationship between two modules and belongs to neither. Kept
inside the consumer, it is unreachable by the provider — `core.skill_center`
must not import `core.bot_config_manifest`, so a port living under the latter
can never be declared by a class in the former. Kept inside the provider, it
stops being consumer-owned and starts drifting toward the service's full
surface, which is the thing it exists not to be.

Here, both sides can import it and neither owns it.

## Rules

- **Implementers declare the port in their bases.** `apps/backend` runs no
  static type checker, so a structurally-satisfied Protocol is verified by
  nothing — not at import, not at construction, not in CI, and the pairing is
  then discoverable only by walking the DI graph. State it in the class.
  `tests/community/architecture/test_narrow_ports_are_declared.py` enforces it.
- **Members are `@abstractmethod`.** This is what makes the declaration
  load-bearing: a plain `...` stub is inherited in place of a dropped method,
  so the name still resolves and the call silently returns `None`.
- **A port imports nothing from a domain package.** It is reachable from both
  sides only while it stays free of them.

## Contents

- `manifest_delivery.py` — `ManifestDeliveryReceipt`: the confirmed MCP codes
  sent in a whole artifact, distinct from unbound, failed, or unknown delivery.
- `activation_port.py` — `ActivationPort`: per-bot skill and MCP activation
  writes, without the projection choice.
- `mcp_config.py` — `McpConfigWriteIntent`: the shared
  configuration actions a Direct MCP claim can preserve, clear or replace.
- `skill_package_upload_port.py` — `SkillPackageUploadPort`: installing one
  local skill package, without the directory-upload route's method.
- `identity_file_port.py` — `IdentityFilePort`: listing, reading and writing a
  bot's identity files. Its device extension, `IdentityFileSnapshotPort`, reads
  the file bodies together for one plan.
- `resource_rows_port.py` — `ResourceRowsPort`: replacing a bot's resource rows
  under the resources root — one of `ResourceService`'s many.
- `resource_file_port.py` — `ResourceFilePort`: uploading, deleting and probing
  a bot's workspace files, and listing or clearing the resources root
  (`data/`) — five of `ResourceFileService`'s methods.

The `cli_tools` ports (`arca_port`, `delivery_port`) stay where they are. That
category already splits by family one level down — `CliToolDeliveryPort` with
`ArcaCliToolPort` and `TeclawCliToolPort` — so the structure is present; only
the vocabulary differs, naming the engine family where these name the write's
destination. For that category the two coincide: ARCA installs into a live
container, teclaw does nothing.

## Implementations are named for where the write lands

Each port has exactly two, and they split on the one axis every delivery family
splits on — whether the write reaches the bot's **device** or stays in
**platform** state that the composed artifact delivers:

| Port | device (ARCA) | platform (platform-managed teclaw) |
|---|---|---|
| `ActivationPort` | `DeviceActivation` | `PlatformActivation` |
| `SkillPackageUploadPort` | `DeviceSkillPackageUpload` | `PlatformSkillPackageUpload` |
| `IdentityFilePort` | `DeviceIdentity` | `PlatformIdentity` |
| `ResourceFilePort` | `DeviceResource` | `PlatformResource` |

The pairs are not the same shape underneath, and that is expected. The
activation two are wrappers over one `DirectActivationService`, differing only
in the `project` they forward. The upload and identity two share no body at
all: one writes files onto a container, the other objects into the
managed-files store. Same axis, different depth — name for the axis, because
that is what a reader needs to predict which one a family gets.

How much each device wrapper narrows, since that is what justifies it existing
rather than binding the service raw:

| Port | service surface | port surface |
|---|---|---|
| `IdentityFileSnapshotPort` | `IdentityService` | 3 base operations and one bulk content read |
| `ResourceFilePort` | `ResourceFileService`, 7 public methods | 3 |
| `SkillPackageUploadPort` | `LocalSkillUploadServiceProtocol`, 3 | 2 |
| `ActivationPort` | `DirectActivationServiceProtocol`, 6 + `project` | 6, no `project` |
| `SharedSkillPort` | `SkillQueryServiceProtocol`, the skill reads | 2: a Center skill by name, a repo skill by path |

## Context Boundary

`McpConfigWriteIntent[T]` is the single in-process write-intent contract, not a
persisted domain entity. `T` is a typed `McpOverride` in Desired State and a
validated mapping at the persistence port; the configuration value never owns
command behavior. A claim clears the Bot override with `None` or replaces it
with a value. Manifest and Genome both compile absent configuration to clear.
These in-process actions add no YAML or Genome fields.

```yaml
purpose: Outbound ports — the narrow contracts core states for what it calls out to, owned by the caller and published where both caller and implementer can reach them.
provides:
  - ManifestDeliveryReceipt
  - ManifestDeliveryStatus
  - ActivationPort
  - McpConfigWriteIntent
  - SkillPackageUploadPort
  - RuntimeBindingTarget
  - IdentityFilePort
  - IdentityFileSnapshotPort
  - ResourceFilePort
  - SharedSkillPort  # and SharedSkillNotFound, SharedSkillAmbiguous; implemented by core.skill_center SkillQueryService
  - BotFileSyncPort  # and BotFileSyncTarget, BotFileSyncResult; the BOT_FILE_SYNC materialiser hands a copy's source bot, literal path and excludes here — never the content store
consumes: []
consumed_by:
  - "core/bot_config_manifest (apply) — the `mcp` and `skills` materialisers write through these ports; the four implementations are apply/activation_delegates.py, apply/skill_package_upload.py and managed_files/ports.py"
  - "core/apply_engine (skills materialiser) — SharedSkillPort turns a desired Center or repository skill into the skill id it claims Direct"
  - "core/apply_engine (BOT_FILE_SYNC materialiser) — lifts the destination bot's coords into a BotFileSyncTarget and calls BotFileSyncPort.sync; the noop stand-in is apply/materialisers/bot_file_sync_noop.py"
internal_dependencies: []
```

## Bot knowledge transition execution

`bot_knowledge_authorization.py` declares a narrow outbound execution port for
immutable source tasks. It is not a new Plugin API or runtime access check.
Existing Worker retries restart execution; no per-Bot FIFO, manual-priority or
persisted command/progress guarantee is promised. Lifecycle capture defaults OFF;
when enabled, the configured provider uses the current library Owner as actor.
