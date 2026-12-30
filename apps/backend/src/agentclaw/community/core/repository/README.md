# `agentclaw.community.core.repository`

B5: App Grant's physical owner columns use the existing stable entity locator.
`get_live_bot_owners_by_entity` batch-projects current Owners for exact stable
resource addresses; `page_live_bots_by_pks` pages relation targets by existing PK.
The original
`filter_live_bots` keeps its strict current-Owner semantics for existing callers.
Neither method grants user access. No schema change or history rewrite occurs.

Every repository contract and every repository implementation in the backend,
grouped by domain. Persistence is the one role this package serves; it holds no
services, no routers, and no domain policy.

```text
core/repository/
├── protocols/        the contracts — @abstractmethod throughout, TYPE_CHECKING-only domain imports
└── implementations/  the ORM bodies — each declaring its Protocol(s) as a base
```

Recycle activation claims take an explicit validator from the dormant domain.
The repository invokes that policy against the locked Bot row in the same
transaction as the `RECYCLED` → `REACTIVATING` claim; it does not select engine
policy or decide personal/Teclaw eligibility. Rollback applies the same domain
validation under its existing transaction.

Repositories are not plugins. Each has exactly one implementation, and database selection remains the `DatabasePlugin` injected into the constructor.
`BotRepository.list_catalog_bots_by_owner_bot_pairs` is a bounded (100-pair)
read without COUNT, equivalent to the existing exact-pair first page including
newest-first duplicate handling and stage metadata. It does not grant access;
tenant, environment and deletion predicates remain identical to the paged read.
`BotCollabLockRepositoryProtocol.acquire` rejects an existing `(lock_key, env)`
row. Its `steal` operation atomically inserts or replaces that row's holder and
acquisition timestamps in one transaction. Both Bot and Session force-acquire
paths use `steal`; they must not release a lock before inserting its replacement.
Space writers additionally share the narrow transaction extension described below. See `plugins/README.md` for the test that
puts them here rather than there.

## Domains

Fifteen domains, mirrored on both sides. A domain is the consumer seam, not
the table: single-repository domains merge into the sibling that shares their
consumer, so `protocols/<domain>.py` and `implementations/<domain>/` always name
the same thing.

| Domain | Serves |
| --- | --- |
| `bot` | bot_management, bot_public, bot_collaborator, mcp |
| `chat` | bot_chat, expert_chat, channel |
| `skill_center` | skill_center, including local skill cleanup |
| `skills_pool` | skills_pool layout, rollout, quarantine |
| `governance` | economy governance tickets and notify log |
| `harness` | harness diagnostics, runs, patches |
| `platform` | task_queue, quality, resources, session_resources |
| `identity` | access, caller_identity, user_list |
| `devices` | device bindings |
| `publishing` | service_bot |
| `config` | system_config, common_config |
| `task` | task persistence, BBS Topic/Post content, and task-domain feedback |
| `spaces` | spaces and space membership |
| `market_favorites` | space-scoped market favorites |
| `work_orders` | approval work orders and recipient notifications |

`protocols/bot/` is a package rather than a module only because the single file
would exceed the Rule 9 size cap; its `__init__.py` re-exports every contract, so
importers see one module either way.

`protocols/task/` is likewise a package. `core.py` holds the original task
persistence contracts, while `forum.py` and `feedback.py` hold the BBS content
and task feedback contracts. `implementations/task/` mirrors that package
layout.

## Compatibility locators and immutable resource keys

Bot-owned resource reads/writes in chat, quality tasks, whitelist and ORM task
discovery resolve a legacy `(bot_id, owner_id)` locator to the live Bot's immutable
entity before using the existing resource column. The column name remains
`owner_id`; it is not a current-person foreign key. Tenant/environment filtering
remains in persistence. Ambiguous live matches raise an error. Detached historical
records preserve their explicit locator; database errors never trigger fallback.
Owner-only administrative lists can match a current Owner through a set-based Bot
subquery, while a complete Bot address uses the resolved exact entity.

Collaborator queries use the existing `bot_pk`, including bulk lists. Their
`owner_id` remains a historical snapshot. Device binding lookup accepts the same
owner/entity locator and detects ambiguity even when one Bot has no binding.
Neither repository operation grants caller permissions.

### Metadata locator batching

`BotRepository.list_metadata_locator_candidates` supplies at most two candidates
per exact request pair in a single ORM SELECT, for at most 100 distinct pairs.
An ORM-derived request table and window ranking put Owner/entity matches first;
tenant, environment and soft-deletion scope apply before ranking. `default`
candidates must match the locator. A private `_metadata_locator_match` boolean
preserves database comparison semantics; it is not a public response field.
Only `bot_management.bcn_metadata` consumes this additive repository contract.
It rejects ambiguous matches and accepts bare-ID fallback only when the stored
BCN reference exactly matches, as before. Other addressing consumers keep their
existing queries. Larger internal metadata batches are split into groups of 100.

The paged metadata read still owns COUNT, ordering, pagination and batched
publication projection. With service Bots present, a batch of up to 100 pairs
uses four SELECTs rather than one address query per pair plus the final reads.
No cache, new index, schema or frontend change is required. The unified ORM
implementation serves both SQLite and MySQL/OceanBase; deploy it with the
additive repository contract and consumer. Tests compare the old addressing
algorithm and count actual SQL in
`tests/community/repository/bot/test_metadata_locators.py`; production latency
and the target database execution plan still require environment validation.

### Bot search query paths

`BotSearchQueries` (`implementations/bot/search.py`, mixed into
`BotRepository.search_bots`) and `TemplateBotRepository.query` push filtering and
pagination into narrow-key SQL without changing responses. General, service and
personal searches keep the `ac_bot_publish` 1:N join and
`(ac_bots.gmt_create DESC, ac_bot_publish.gmt_create DESC)` order; only desktop
searches without `service_status_list` skip publish and return `publish: null`.
Provider filtering uses correlated `EXISTS`; collaborator-only and
service-status filters use inner joins. Page keys are selected first and
hydrated second, with `LIMIT page_size + 1` deriving `total` on boundary pages
and a flat `COUNT(*)` otherwise. Template search applies `search`,
`outdated_before` and `stage` filters before stage expansion in the single
windowed statement; an unknown stage issues no query.

The composite index `idx_bots_search_gc` on
`ac_bots (avernet_tenant, env, bot_type, is_delete, gmt_create)` is mirrored in
the ORM and applied only by the operator SQL
`core/bot_management/sql/2026_12_29_search_bots_gmt_create_index.sql` (never at
application startup; an equivalent leading-column index is skipped and a
differing existing `idx_bots_search_gc` stops for review). Queries do not depend
on it.

## The contract is enforceable

Every Protocol member carries `@abstractmethod` and every implementation declares
its Protocol as a base. An implementation that omits a member therefore fails at
construction, naming what is missing:

```
TypeError: Can't instantiate abstract class BotChatDbRepository without an
implementation for abstract method 'list_sessions'
```

That failure is the point of the package. Before it existed, the link between a
contract and its implementation lived only in a DI `binder.bind()` call, so a
Protocol could declare members nothing implemented and nothing in CI noticed.

`tests/community/architecture/test_repository_contracts.py` holds the line: every
member abstract, every implementation based, no runtime domain import in
`protocols/`, and contracts and bodies never sharing a path.

## Why `protocols/` imports nothing at runtime

Domain services import these Protocols at **runtime** — `injector` resolves
constructor annotations through `typing.get_type_hints()`, so a
`TYPE_CHECKING`-only import on that side would break DI. The reverse direction
must therefore stay type-only: ten domain `__init__.py` files eagerly import their
services, so a runtime import from `protocols/` back into a domain closes an
import cycle through package initialization.

Hence the rule, enforced by the guard: `from __future__ import annotations` plus
`if TYPE_CHECKING:` for every domain type. A signature default that must be
evaluated at runtime uses the typeshed `= ...` idiom with the real default named
in a comment, rather than an exception to the rule.

## Space persistence effects (internal transaction contract)

`SpacePersistenceEffects` is not a public Service API, remote Plugin API, event
bus or generic unit of work. Space, maintenance, work-order approval and the
Skill Space creator receive the same singleton policy from the composition root.
It only locks the source, records membership, or reserves a new Space identity
using the **caller-owned Session**. It never commits independently or performs
network/queue I/O. Permission checks and Skill publication/grant policy stay with
their existing owners.

`NoKnowledgeSpacePersistenceEffects` is the default: source locking only, no
knowledge imports, outbox queries, capture UPDATE or identity effects.
`KnowledgeSpacePersistenceEffects` reuses the original source write guard,
snapshot admission and retained-ID protection. The lifecycle wrapper validates
configuration/history after DB bootstrap or before the first library writer;
constructors perform no I/O. Its producer guard uses the same policy instance,
so calling synchronization without HTTP lifespan cannot bypass validation.

All members of this internal protocol are abstract, implementations explicitly
inherit it, and domain imports in the protocol are type-only like other
repository contracts. Behavioral tests cover missing-table business operations,
no-op effects without a DB, and real same-transaction capture rollback.
`test_space_persistence_boundary.py` rejects direct knowledge implementation
imports in the finite set of legacy writers. There is no new CI exemption.

## Context Boundary

```yaml
purpose: "Every repository contract (protocols/) and implementation (implementations/) in the backend, grouped by domain. Persistence only — no services, no routers, no domain policy."
provides:
  - EvolutionBindingRepositoryProtocol
  - EvolutionBindingRepository
  - EvolutionReleaseRepositoryProtocol
  - EvolutionReleaseRepository
  - SqlEvolutionTaskIndexRepository
  - SqlEvolutionBaselineRepository
  - DefaultSkillAllowlistOpsRepository
  - DefaultSkillAllowlistOpsRepositoryProtocol
  - BotKnowledgePersistenceEffects
  - KnowledgeAutomationRepository
  - SqlKnowledgeAutomationRepository
  - TemplateBotRepositoryProtocol
  - TemplateBotRepository
  - RecycleRepository
  - BotRecycleRepositoryProtocol
  - OwnershipSyncReadRepository
  - SqlOwnershipSyncReadRepository
  - CollaborationRepairReadRepository
  - SqlCollaborationRepairReadRepository
  - SpacePersistenceEffects
  - SpaceKnowledgeSyncRepository
  - SpaceKnowledgeSyncRepositoryProtocol
  - OwnerHandoffRepository
  - BuildIgnoreRepository
  - BuildIgnoreRepositoryProtocol
  - BotCommonConfigRepository
  - BotCommonConfigRepositoryProtocol
  - DigitalEmployeeRepository
  # bot_message_feedback
  - BotMessageFeedbackRepository
  - BotMessageFeedbackRepositoryProtocol
  # Contracts — protocols/<domain>.py. This is the surface domain services
  # import at runtime for DI; a change here is a change to their constructors.
  # bot
  - BotAppGrantRepositoryProtocol
  - UserAppGrantRepositoryProtocol
  - BotCollabLockRepositoryProtocol
  - ManagerSyncReadRepository
  - SourceCredentialRepositoryProtocol
  - BotCollabLogRepositoryProtocol
  - BotConfigManifestRepositoryProtocol
  - BotConfigManifestRepository
  - BotConfigManifestApplyRepositoryProtocol
  - BotConfigManifestApplyRepository
  - BotConfigManifestApplyLockRepositoryProtocol
  - BotConfigManifestApplyLockRepository
  - BotFriendRepositoryProtocol
  - BotRepository
  - BotRestartLockRepositoryProtocol
  - BotCliToolRepositoryProtocol
  - BotStartupScriptRepositoryProtocol
  - CollaboratorRepositoryProtocol
  - ContentStoreRepositoryProtocol
  - ContentStoreRepository
  - GenomeRevisionRepositoryProtocol
  - GenomeRevisionRepository
  - GenomeRefRepositoryProtocol
  - GenomeRefRepository
  - GenomePatchRepositoryProtocol
  - GenomePatchRepository
  - GenomePromotionRepositoryProtocol
  - GenomePromotionRepository
  - RenderScreenRepository
  - TemplateRepository
  - UserMCPConfigRepository
  - BotMCPConfigRepositoryProtocol
  - BotMCPConfigRepository
  - ScopedMCPConfigRepositoryProtocol
  - ScopedMCPConfigRepository
  - SourceCredentialRepository
  - CapabilityDesiredStateRepositoryProtocol
  - CapabilityDesiredStateRepository
  - MCPDefaultExclusionReaderProtocol
  - SkillEditorRequestRepositoryProtocol
  # task / forum
  - ForumRepositoryProtocol
  - ForumInteractionRepositoryProtocol
  - ForumAuthorStatsRepositoryProtocol
  - ForumPersonalCenterActivityRepositoryProtocol
  - ForumTopicTagRepositoryProtocol
  - ForumTopicTagRepository
  - ForumDigestReportRepositoryProtocol
  # task / feedback
  - FeedbackRepositoryProtocol
  # spaces / market_favorites
  - SpaceRepositoryProtocol
  - SpaceManagementRepositoryProtocol
  - MarketFavoriteRepositoryProtocol
  - WorkOrderRepositoryProtocol
  # chat
  - BotChatDbRepositoryProtocol
  - ChannelRepository
  - ExpertChatInstanceRepository
  - ExpertChatRepository
  - OpenBotChatRepositoryProtocol
  # config
  - CommonConfigRepositoryProtocol
  - ConfigRepositoryProtocol
  # devices
  - DeviceBindingRepository
  - OssToNasRecordRepository
  # governance
  - AuditRepositoryProtocol
  - NotifyLogRepositoryProtocol
  - TaskRecordRepositoryProtocol
  - WhitelistRepositoryProtocol
  # harness
  - HarnessPatchRecordRepository
  - HarnessPatchRepository
  - HarnessScanRecordRepository
  - HarnessTemplateRepository
  # identity
  - CallerIdentityRepositoryProtocol
  - ExecutionIdentityRepositoryProtocol
  - PolicyRepository
  - UserListRepositoryProtocol
  # platform
  - QualityTaskRepository
  - ResourceRepositoryProtocol
  - SessionResourceRepositoryProtocol
  - TaskQueueRepositoryProtocol
  # task
  - TaskInfoRepositoryProtocol
  - TaskGraphRepositoryProtocol
  - TaskActionLogRepositoryProtocol
  - TaskNodeRepositoryProtocol
  - TaskNodeRunInfoRepositoryProtocol
  - TaskNodeRelationRepositoryProtocol
  - TaskCallbackRepositoryProtocol
  - TaskCallbackCorrelationRepositoryProtocol
  - TaskTrajectoryRepositoryProtocol
  - TaskDiscoveryLockRepositoryProtocol
  - TaskArtifactRepositoryProtocol
  - TodoRepositoryProtocol
  - TodoFollowerRepositoryProtocol
  - TodoAutoImportRepositoryProtocol
  - TodoBotTeamReviewNotificationRepositoryProtocol
  - TodoTemplateRepositoryProtocol
  - TodoArtifactRepositoryProtocol
  - TodoProductInteractionRepositoryProtocol
  - TodoUserActionEventRepositoryProtocol
  - TodoProgressProjectionRepositoryProtocol
  - TodoArtifactRepository
  # publishing
  - BotPublishRepositoryProtocol
  - PublishOperationRepository    # an ABC, not a Protocol — same role, same surface
  # skill_center
  - CenterSkillAccessRepositoryProtocol
  - SkillCategoryRepository
  - SkillCenterSyncLogRepository
  - SkillMemberRepository
  - SkillPropagationLogRepository
  - SkillRepository
  - SpaceSkillRepository
  - SpaceSkillDraftRepository
  - SpaceSkillReadRepository
  - SpaceSkillVersionReadRepository
  - SpaceSkillOfflineRepositoryProtocol
  - SpaceSkillOfflineRepository
  - SkillEditorRequestRepository
  - DraftEditLeaseRepository
  - SkillVersionRepositoryProtocol
  - SkillVersionMaterializationRepositoryProtocol
  - SpaceSkillPublicationRepositoryProtocol
  - SkillSetRepository
  - SkillCenterReferenceRepositoryProtocol
  - LocalSkillSecurityObservationRepositoryProtocol
  - TrackLatestRepositoryProtocol
  # skills_pool
  - QuarantineRepositoryProtocol
  - SkillsPoolLayoutRepositoryProtocol
  - SkillsPoolRolloutRepositoryProtocol
  - SkillsPoolSkillRepositoryProtocol
  # Implementations — implementations/<domain>/. Bound by DI, never constructed
  # directly outside di/modules/. Names repeat above where impl and contract share one.
  # bot
  - BotAppGrantRepository
  - UserAppGrantRepository
  - BotCollabLockRepository
  - BotCollabLogRepository
  - BotFriendRepository
  - BotRestartLockRepository
  - BotCliToolRepository
  - BotStartupScriptRepository
  - CollaboratorRepository
  - SqlManagerSyncReadRepository
  # task / forum
  - ForumRepository
  - ForumInteractionRepository
  - ForumAuthorStatsRepository
  - ForumPersonalCenterActivityRepository
  - ForumDigestReportRepository
  # task / feedback
  - FeedbackRepository
  # spaces / market_favorites
  - SpaceRepository
  - SpaceManagementRepository
  - MarketFavoriteRepository
  - WorkOrderRepository
  # chat
  - BotChatDbRepository
  - OpenBotChatRepository
  # config
  - CommonConfigRepository
  - ConfigRepository
  # devices
  - DeviceRepository
  # governance
  - GovernanceAuditRepository
  - GovernanceWhitelistRepository
  - NotifyLogRepository
  - TaskRecordRepository
  # identity
  - CallerIdentityRepository
  - ExecutionIdentityRepository
  - UserListRepository
  # platform
  - ResourceRepository
  - SessionResourceRepository
  - TaskQueueRepository
  # publishing
  - BotPublishRepository
  - OrmPublishOperationRepository
  # skill_center
  - SpaceSkillRepository
  - SkillVersionRepository
  - SpaceSkillPublicationRepository
  - SkillCenterReferenceRepository
  - LocalSkillSecurityObservationRepository
  - TrackLatestRepository
  # skills_pool
  - SkillsPoolLayoutRepository
  - SkillsPoolRolloutRepository
  # task
  - TaskInfoRepository
  - TaskGraphRepository
  - TaskActionLogRepository
  - TaskNodeRepository
  - TaskNodeRunInfoRepository
  - TaskNodeRelationRepository
  - TaskCallbackRepository
  - TaskCallbackCorrelationRepository
  - TaskTrajectoryRepository
  - TaskDiscoveryLockRepository
  - TaskArtifactRepository
  - TodoRepository
  - TodoFollowerRepository
  - TodoAutoImportRepository
  - TodoBotTeamReviewNotificationRepository
  - TodoTemplateRepository
  - TodoProductInteractionRepository
  - TodoUserActionEventRepository
  - TodoProgressProjectionRepository
consumes:
  - DatabasePlugin                # the per-profile session seam, injected into every implementation
  - get_current_env               # environment scoping (utils.env_utils)
  - get_server_host               # ditto
  - get_current_avernet_tenant    # tenant scoping (utils.avernet_tenant)
internal_dependencies:
  - agentclaw.community.core.acli_clis.errors  # Reject CLI capability writes when the runtime probe was unavailable
  - agentclaw.community.core.acli_clis.operations  # Operation kind recorded with the durable CLI delivery
  - agentclaw.community.core.acli_clis.repository.models  # Allocate the CLI operation ID in the capability transaction
  - agentclaw.community.core.mcp.services.cli_defaults
  - agentclaw.community.core.evolution_bindings
  - agentclaw.community.core.evolution_runs
  - agentclaw.community.core.evolution_catalog
  - agentclaw.community.core.knowledge_management.automation.types
  - agentclaw.community.core.ports
  - agentclaw.community.kernel.knowledge_management
  - agentclaw.community.core.base  # Declarative ORM base for Todo persistence models
  - agentclaw.community.utils.avernet_tenant_guard  # Tenant column guard for Todo ORM models
  - agentclaw.community.core.bot_dormant
  - agentclaw.community.kernel.service_bot_release_audit
  - agentclaw.community.plugin_api.service_bot_release_audit
  - agentclaw.community.core.mcp.errors  # scoped ownership can change after preflight
  - agentclaw.community.core.mcp.scoped_config_contract  # sparse Bot Header and URL updates
  - agentclaw.community.core.mcp.config_comparison  # pure HTTP Header/value equivalence for idempotent Apply claims
  - agentclaw.community.core.ports.activation_port  # committed Direct Skill removal facts
  - agentclaw.community.core.ports.mcp_config  # preserve / clear / replace on an atomic Direct MCP claim
  - agentclaw.community.kernel.bot_ownership_sync
  - agentclaw.community.kernel.skill_mapping_identity  # shared runtime mapping identity for admission
  - agentclaw.community.core.engine_runtime.stage  # stage vocabulary; SQL/runtime selection parity is covered by conformance tests
  - agentclaw.community.core.engine_runtime.errors
  - agentclaw.community.core.space_knowledge.capture_guard
  - agentclaw.community.core.space_knowledge.repository
  - agentclaw.community.plugin_api.space_knowledge
  - agentclaw.community.plugin_api.space_membership
  - agentclaw.community.core.bot_management.owner_handoff
  - agentclaw.community.kernel.build_ignore
  - agentclaw.community.kernel.collaboration_repair   # RepairFacts/RepairFactsError typed in the collaboration repair fact reader
  - agentclaw.community.kernel.bot_manager_sync   # SyncKey / SyncFacts / SpaceChange typed in ManagerSyncReadRepositoryProtocol
  - agentclaw.community.core.digital_employee.contracts
  - agentclaw.community.plugin_api.database    # DatabasePlugin — the injected session seam
  - agentclaw.community.plugin_api.models
  - agentclaw.community.core.models
  - agentclaw.community.core.access
  - agentclaw.community.core.bot_app_grant
  - agentclaw.community.core.bot_chat
  - agentclaw.community.core.bot_collaborator
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.bot_message_feedback  # BotMessageFeedback ORM model + record DTO used by the repository
  - agentclaw.community.core.bot_public
  - agentclaw.community.core.apply_engine  # the apply row and the CLI-tool record it persists
  - agentclaw.community.core.bot_config_manifest
  - agentclaw.community.core.bot_genome.repository.models  # the five ac_genome_* ORM models and row records
  - agentclaw.community.core.content_store.models  # the ac_manifest_content ORM model and record behind the content store repository
  - agentclaw.community.core.bot_startup_script
  - agentclaw.community.core.caller_identity
  - agentclaw.community.core.channel
  - agentclaw.community.core.common_config
  - agentclaw.community.core.devices
  - agentclaw.community.core.economy
  - agentclaw.community.core.execution_identity
  - agentclaw.community.core.expert_chat
  - agentclaw.community.core.errors
  - agentclaw.community.core.task.feedback
  - agentclaw.community.core.task.forum
  - agentclaw.community.core.harness
  - agentclaw.community.core.quality
  - agentclaw.community.core.service_bot
  - agentclaw.community.core.session_resources
  - agentclaw.community.core.spaces
  - agentclaw.community.core.market_favorites
  - agentclaw.community.core.work_orders
  - agentclaw.community.core.skill_center
  - agentclaw.community.core.skills_pool
  - agentclaw.community.core.system_config
  - agentclaw.community.core.task
  - agentclaw.community.core.task_queue
  - agentclaw.community.core.user_list
  - agentclaw.community.core.workspace
  - agentclaw.community.log
  - agentclaw.community.utils.app_utils
  - agentclaw.community.utils.avernet_tenant
  - agentclaw.community.utils.env_utils
  - agentclaw.community.utils.runtime_list_timing
```

### Change impact

Adding a member to a Protocol obliges its implementation in the same commit —
otherwise every profile's injector refuses to construct the class. That is the
intended cost.

Moving a repository between domains changes a module path that `corp/ocb` imports.
`specs/2026-08-05-core-repository-consolidation/path-map.md` is the artifact those
rewrites are driven from.

Changing the Space persistence constructor affects direct library callers and
corporate composition roots: pass an explicit policy, never an optional fallback.
See `core/space_knowledge/README.md` for capture/delivery rollout and rollback.

`ManagerSyncReadRepositoryProtocol` is read-only: the bot collaborator manager
sync projector sources its facts and key pages from it, and the sync path
persists nothing — no queue table, no retry log, and no task record.

### Bot MCP configuration addresses

The override read API's legacy `owner_id` argument is an explicit stable Bot
entity coordinate. Scoped account APIs retain human-owner semantics and resolve
owned Bot records before accessing their canonical rows. Canonical values win
in full (including `{}`); missing canonical values may read only a uniquely
attributable current-owner alias, without changing storage. Commands consume
that alias atomically on replacement/removal, including deletion after the Bot
has been soft-deleted. Unknown past-owner rows are not guessed from a Bot ID.
Owner-handoff finish performs this normalization before switching owner in its
existing transaction; ordinary reads have no handoff-table dependency.

## Ownership facts v1

`OwnershipSyncReadRepository` and `SqlOwnershipSyncReadRepository` independently
serve `BotOwnershipSyncService` and `OwnershipSyncRepairService`.
`read_facts(key: SyncKey) -> OwnershipFacts` reads the live Bot in the exact
explicit tenant/env/PK scope; `page_keys(*, avernet_tenant: str, env: str,
after_pk: int, limit: int) -> tuple[SyncKey, ...]` walks ascending PKs with an
exclusive cursor and at most 100 keys. No collaborator presence, roster bound,
or Space eligibility read is required. These are read-only v1 contracts, with
no schema, sync-state, or persistence-write change. Missing/deleted rows and
SQL failures fail closed rather than supplying a replacement Owner.

## Caller installation transaction

`ExpertChatInstanceRepository.caller_token_refresh` locks the exact scoped
instance before signing and yields its latest snapshot. Callers recheck due time
and target identity under that lock, install the credential, then set the state's
`expires_at`. Unset expiry and exceptional exits leave the ledger unchanged;
submitted expiry must be aware, future and strictly advance the installed value.
`caller_token_update` uses the same scope for IAM's existing longer-token check.
Production transactions use SELECT FOR UPDATE; SQLite tests verify serialized
transaction behavior and rollback, not production row-lock implementation.

`correct_caller_token_expiry` is the separate administrative ledger correction
operation. It locks the same exact instance as IAM/ASC, checks current binding and
serving state and performs compare-and-set against an explicit nullable old UTC
expiry. It permits earlier/past aware expiry only for authorized correction
consumers; it never relaxes `caller_token_update` or `caller_token_refresh`.

### Caller initialization recovery

The Caller expiry update/refresh contexts accept an internal
`force_runtime_refresh=False` option. Initialization recovery may set it to True
to install a valid, future credential regardless of the old expiry and record
its actual expiry after successful context exit. The same exact-instance row lock,
status/binding checks and rollback semantics still apply; ordinary IAM and ASC
consumers leave the option unset and preserve monotonic installation.

## Bot knowledge source capture

Bot repository writes receive BotKnowledgePersistenceEffects; disabled effects
preserve the original session path. Enabled effects append one immutable source
task in the same explicit transaction. The policy repository stores only each
KB's switch in common_config; it does not persist execution lanes or progress.

### Metadata for explicit Bot pages

`BotRepository.list_for_bot_pagination` is additive; existing page APIs keep
historical caps, ordering and enrichment. See its protocol for complete
owner/collaborator scope, exact single-Bot filters and deterministic ordering.
It returns metadata only and propagates query failures; consumers own static
eligibility and page slicing before runtime work. Cron and Notify do not share
eligibility or redefine old task totals.
