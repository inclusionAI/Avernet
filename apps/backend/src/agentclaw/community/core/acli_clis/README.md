# `agentclaw.community.core.acli_clis`

Manage the acli market CLIs a bot runtime runs, through `/openapi/v1/bots/{bot_id}/clis`,
`/openapi/v1/bots/{bot_id}/cli-operations` and `/openapi/v1/bots/market/clis`, and
the same operations on the internal `/api/bots/...` routes for authenticated users.
Spec: `apps/backend/specs/2026-10-21-acli-cli-operations/spec.md` (builds on
`apps/backend/specs/2026-10-15-openapi-v1-acli-clis/`).

- **Personal Bots and service drafts use managed desired state.** A Direct
  write commits CLI ownership, then creates or joins a delivery intent. An
  active SkillSet publishes its CLI intents after synchronous Skill/MCP
  projection succeeds. Deliveries and their keyed task wake commit together.
- **One package runs per Bot and stage.** The managed worker drains persisted
  intents, using the existing runtime operation and cancel tasks. Individual
  failures preserve desired state and the operation history. When CLI supply
  changes, the same transaction retires its unfinished intents so they cannot
  resume when a later Skill/MCP projection is still pending. The
  worker and retry route also check committed supply before submitting or
  retrying an action. A successful projection can queue a fresh attempt after
  supersession.
- **Operation IDs can be polled as soon as a package is queued.**
  `ac_acli_operation` links the public operation ID to the queue task once it
  is dispatched. A Direct request waits up to 30 s for the operation. An
  unfinished operation returns `202`. Verify and online retain their
  low-level operation semantics.
- **Draft reads separate desired state, delivery and installation.** An
  installed package without a managed or Default source is
  `legacy_runtime`. OpenClaw exposes tools in the former NAS ledger for
  observation. Its market installs and removals use the local runtime.
  SkillSet and background reconciliation process recorded delivery intents.
- **Passport grants are retained.** Committed installs batch grants through
  the independent CLI scope. The worker verifies the grant before submitting
  an install. Capability removal and runtime uninstall retain the grant.
  Cancelling changes the operation and delivery status.
- Database schema for managed delivery and ownership is in
  [the incremental DDL](../skill_center/sql/2026_12_06_managed_cli.sql).
- **Managed CLI snapshots use Bot-scoped object keys.** `CliBundlePacker`
  archives the stage runtime's `/opt/agentclaw` under the CLI install lock and
  uploads bundles up to 500 MiB via a short-lived, write-once signed PUT.
  The backend confirms the object exists before writing the current pointer
  under tenant, environment, Bot, stage and platform. Apply the
  [bundle DDL](../skill_center/sql/2026_12_07_managed_cli_bundle.sql) on existing
  databases. The repository normalizes stage names to uppercase and stores
  sorted, unique CLI codes.
- **Callers supply a resolved stage runtime.** `pack_and_record_for_bot`
  maintains the personal Bot or draft pointer and clears it for an empty CLI
  set. `pack_for_publish` returns verified metadata for the publish workflow.
  The managed delivery worker seals once its draft queue drains and every
  desired market CLI has a successful install. It clears the pointer for an
  empty market set. Transfer failures are retried by the worker without
  changing successful delivery rows. The default
  command adapter uses the stage's BaaS Bot UUID and the same device affinity
  as CLI delivery. BaaS can select a different device if the active device
  set changes during packing. Its command provider must forward the PUT
  credential through the command environment. Deployments can bind
  `CliBundleCommandPort` for a fixed device or other runtimes and
  `CliBundleUrlSignerProtocol` for a container-reachable object endpoint.
  A store without signed PUT support skips packing.
- **Service replica startup uses the release attached to the device.** The
  BaaS device query projects a validated release locator and source Bot ID in
  `extra_config.metadata.market_cli_release`. Bootstrap checks both against
  its Bot and publish records before resolving the frozen bundle. The device
  query continues to mask deployment configuration and provider properties.
- **The market is independent of Bot runtimes.** The OpenAPI list and detail
  use `CliMarketService` and `CLICenterPlugin`. The default catalog is empty.
  Community deployments can set `user_config.cli_center.registry_config_path`
  to a JSON array of catalog entries, or use the existing
  `user_config.acli_market.search_url` search when no file is configured.
  `AcliMarketSearch` also serves the internal ACLI list and install metadata.

## Context Boundary

```yaml
purpose: Add, remove, cancel and list a bot runtime's acli market CLIs as task-queue operations against the runtime's container, keeping Passport granted ahead of installs, and search the acli market.
provides:
  - AcliCliService
  - AcliCliServiceProtocol
  - ManagedCliDelivery
  - CliBundlePacker
  - CliBundleState
  - CliBundlePackResult
  - CliBundleCommandPort
  - build_cli_bundle_oss_key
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
  - "DatabasePlugin (plugin_api) — the ac_acli_operation rows"
  - "CliBundleRepositoryProtocol (core.repository) — the current Bot bundle pointer"
  - "CliBundleUrlSignerProtocol (plugin_api) — signed transfer and object confirmation"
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
