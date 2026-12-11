# `agentclaw.community.core.acli_clis`

Manage the acli market CLIs a bot runtime runs, through `/openapi/v1/bots/{bot_id}/clis`,
`/openapi/v1/bots/{bot_id}/cli-operations` and `/openapi/v1/bots/market/clis`, and
the same operations on the internal `/api/bots/...` routes for authenticated users.
Spec: `apps/backend/specs/2026-10-21-acli-cli-operations/spec.md` (builds on
`apps/backend/specs/2026-10-15-openapi-v1-acli-clis/`).

- **CLI writes require a reachable runtime.** Personal Bots and service drafts
  commit SkillSet ownership and delivery intents with the keyed worker wake
  in the mutation transaction. The CLI batch can proceed independently of
  Skill and MCP projection.
- **One package runs per Bot and stage.** The worker drains persisted intents
  using the existing runtime operation and cancel tasks. One failure leaves
  successful packages in place and records the failed package for retry.
  A later action for the same package supersedes the older intent.
- **Operation IDs can be polled as soon as a package is queued.**
  `ac_acli_operation` links the public operation ID to the queue task once it
  is dispatched. A Direct request waits up to 30 s for the operation. An
  unfinished operation returns `202`. Verify and online retain their
  low-level operation semantics.
- **Draft reads separate desired state, delivery and installation.** Installation comes from
  the Engine listing, including OpenClaw's active Default CLIs. An installed
  Market package without a managed delivery or desired source is `legacy_runtime`.
  OpenClaw exposes tools in the former NAS Market ledger for observation.
  Its Market installs and removals use the local runtime.
  SkillSet and background reconciliation process recorded delivery intents.
- **Passport grants are retained.** Committed installs batch grants through
  the independent CLI scope. The worker verifies the grant before submitting
  an install. Capability removal and runtime uninstall retain the grant.
  Cancelling changes the operation and delivery status.
- **Identity-inheriting Bots use the source Passport.** Direct and SkillSet CLI
  additions require an existing source grant. Missing grants return 403 before
  membership or delivery is recorded. Bootstrap reads that scope and installs
  only applicable Default CLIs already granted on the source.
  The stable entity locates the source Bot. Passport reads use that Bot's current Owner.
- Database schema for managed delivery and SkillSet membership is in
  [the incremental DDL](../skill_center/sql/2026_12_06_managed_cli.sql).
- **The Engine persists CLI snapshots.** Managed install and uninstall update
  the Engine's draft under `<bot-data>/cli/draft/{engine}/`. Service Build
  copies the Engine's pointer and the archive it references into the versioned
  artifact. See the [publication boundary](../service_bot/README.md#market-cli-publication).
- **Managed uninstall matches the installed market package name.** The worker
  checks the Adapter's tool list before submitting standard `POST /uninstall`.
  The precheck uses Market entries and accepts older listings without a source
  field. If the Market package is absent, including when only the Default CLI
  is active, the worker completes without submitting an uninstall or triggering
  snapshot publication.
- **The market is independent of Bot runtimes.** The OpenAPI list and detail
  use `CliMarketService` and `CLICenterPlugin`. The default catalog is empty.
  Community deployments can set `user_config.cli_center.registry_config_path`
  to a JSON array of catalog entries, or use the existing
  `user_config.acli_market.search_url` search when no file is configured.
  `AcliMarketSearch` also serves the internal ACLI list and install metadata.
- **Deployment visibility.** `user_config.managed_cli.enabled` (default true)
  gates the OpenAPI Bot CLI, market CLI and SkillSet CLI routes: when false
  they return `403` through `managed_cli_visibility`. The market
  `.../clis/availability` endpoint reports the flag as `visible` without
  raising. The flag does not change delivery, Passport scopes or the internal
  authenticated `/api/bots/...` routes.

## Context Boundary

```yaml
purpose: Add, remove, cancel and list a bot runtime's acli market CLIs as task-queue operations against the runtime's container, keeping Passport granted ahead of installs, and search the acli market.
provides:
  - AcliCliService
  - AcliCliServiceProtocol
  - ManagedCliDelivery
  - AcliMarketSearch
  - CliMarketService
  - CliMarketServiceProtocol
  - AcliPort
  - ArcaAcliPort
  - BotCli
  - AcliTool
  - AcliMarketPage
consumes:
  - "CliPassportScopeReconciler (core.mcp) — the only writer of a bot's whole Passport CLI scope"
  - "CliCapabilityManifestResolver (core.mcp) — which CLIs are a bot's defaults"
  - "core.caller_identity guard — bot lookup and the edit-lock check shared with the identity switch"
  - "BotRepository, BotCollabLockRepositoryProtocol, CallerIdentityRepositoryProtocol (core.repository)"
  - "CollaboratorServiceProtocol (core.bot_collaborator) — who may read a bot's CLIs"
  - "DeviceAdapterTransport (plugin_api) — the hop to the engine's /api/cli/acli/* endpoints (teclaw: /api/v1/cli/acli/*)"
  - "TaskQueueService, HandlerRegistry, TaskQueueRepositoryProtocol (core.task_queue, core.repository) — the operations run as tasks"
  - "DatabasePlugin (plugin_api) — ac_acli_operation and ac_bot_cli_delivery"
  - "CLICenterPlugin (plugin_api) — public and published CLI catalog list and detail"
  - "HttpClient (plugin_api) — the general client, for the market's search API"
consumed_by:
  - "adapters/http/openapi_v1/bots/acli_clis.py — list, add and remove a bot's CLIs"
  - "adapters/http/openapi_v1/market/acli_clis.py — catalog list and detail"
  - "adapters/http/acli_clis/router.py — the internal /api/bots routes for the same operations"
internal_dependencies:
  - agentclaw.community.core.acli_clis
  - agentclaw.community.core.base
  - agentclaw.community.core.bot_collaborator
  - agentclaw.community.core.bot_management.addressing # stable entity locator for the shared edit lock
  - agentclaw.community.core.caller_identity
  - agentclaw.community.core.errors
  - agentclaw.community.core.mcp
  - agentclaw.community.core.repository
  - agentclaw.community.core.service_bot
  - agentclaw.community.core.task_queue
  - agentclaw.community.kernel
  - agentclaw.community.log
  - agentclaw.community.plugin_api
  - agentclaw.community.utils
```

CLI writes resolve the Bot before checking its current Owner and stable
`bot_id:entity_id` edit lock. Owner handoff changes the authorized person, not
the lock address; an existing lock held by somebody else must still block writes.
