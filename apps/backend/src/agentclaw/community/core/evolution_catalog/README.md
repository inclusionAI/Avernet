# Evolution plugin release catalog

The private CI publishes an immutable **strategy or evaluator descriptor**, not Python code.
One transaction inserts a release; the unique key contains a hash of the exact
(environment, tenant, kind, id, version) identity. An identical replay succeeds,
a changed descriptor conflicts. Reads use only the authenticated tenant's scope.
Registration is **not** execution admission. No plugin imports, image pulls,
sandbox allocation, operator background loops or old Evolution DB are needed.

The strategy publisher may register exact IDs listed in
`publisher_extra_strategy_ids` alongside its default namespace. This list defaults
to empty. Tenant, credential, image prefix, evaluator scope and run admission
remain unchanged. Wildcards are rejected.

## Context Boundary

```yaml
purpose: "Own immutable releases and the Bot-readable projections and exact version-pair lookup."
provides:
  - EvolutionCatalogServiceProtocol
  - EvolutionCatalogService
  - EvolutionReleaseModel
consumes:
  - "EvolutionReleaseRepositoryProtocol — atomic persistence"
  - "avernet_evolution — SDK 1 manifest validation and catalog wire DTOs"
consumed_by:
  - "HTTP — CI publisher and authorized Bot catalogs"
  - "Binding drafts — resolve both exact refs to digest-pinned images"
internal_dependencies:
  - agentclaw.community.core.base
  - agentclaw.community.core.repository
  - agentclaw.community.utils.env_utils
```

### Change impact

Keep the CI descriptor generator, public projection, database schema and
[flow](../../../../../docs/flows/bot-evolution-control.md) consistent. Changing
catalog ownership must not implicitly switch run execution or enable releases.
