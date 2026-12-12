# Bot binding drafts

An authorized Bot editor selects two independently published `id@version` refs. Resolve both before writing: an absent release or an invalid draft leaves the previous revision intact. Store the refs and both image digests together; never accept a client-selected image. Only refs and editable settings are returned to the caller, not image coordinates. Saving a draft neither dispatches a sandbox nor loads author code.

## Context Boundary

```yaml
purpose: "Own the complete editable binding list for a Bot, not execution admission."
provides:
  - EvolutionBindingServiceProtocol
  - EvolutionBindingService
  - EvolutionBindingModel
consumes:
  - "EvolutionCatalogServiceProtocol — resolve exact strategy and evaluator versions"
  - "EvolutionBindingRepositoryProtocol — conditional writes in shared storage"
consumed_by:
  - "Backend Bot HTTP binding GET/PUT"
internal_dependencies:
  - agentclaw.community.core.base
  - agentclaw.community.core.evolution_catalog
  - agentclaw.community.core.repository
  - agentclaw.community.utils.env_utils
```

### Change impact

The key includes environment, tenant, stable entity and Bot, not mutable owner. GET returns a quoted empty ETag before creation. PUT replaces the entire list with the last observed ETag: one writer wins; stale writes never merge. Keep the [HTTP flow](../../../../../docs/flows/bot-evolution-control.md), shared ORM/DDL and Gateway contract aligned. Do not use a saved draft as an approved Run; admission, immutable Run snapshot and job ownership are separate.
