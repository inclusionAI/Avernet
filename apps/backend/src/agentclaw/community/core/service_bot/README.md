# `agentclaw.community.core.service_bot`

Publication resource lookups pass the record's `source_bot_pk` to the common
Bot address resolver. This covers build, verify/online/eval release, scale,
restart, restore, rollback, approval and deletion: a legacy publish Owner can
differ from both the current Owner and entity. Config coordinates and engine
selection use the same source-PK rule. Historical publish fields and per-record
stage bindings are not rewritten. Only orphaned default metadata retains the
legacy owner/entity lookup; service-source mismatches fail closed.

Service-bot domain — bot publication facade, BAAS service binding, sub-resource management.

## Evaluation binding selection

For `stage=eval`, the binding API accepts `eval_env_id` alongside `default_tag`.
The configured `EvalBindingResolverProtocol` validates the existing Bot/owner,
deployment and zone before returning a ready binding. No selector means the
zone's main environment; an explicit miss never probes another binding or stage.
Without a registered resolver, Community keeps the legacy tag lookup and rejects
explicit lifecycle IDs. The tag-only eligibility check is
`DeviceBindingRecord.eval_tag_for_legacy_lookup` in
`core/devices/repository/record.py`. It excludes named standard bindings, even
as fallback candidates for legacy tags.

Standard evaluation responses expose the lifecycle ID, name and capacity, not
infrastructure credentials or routing headers. Environment names stay in Backend.
TeClaw CREATE uses the existing `engine_ext.default_tag` delivery stamp. For
`eval` this is required even on artifacts that predate stage stamping. BaaS uses
its own Bot UUID as `logical_id` for every Eval-zone CREATE, including the main
slot. `default` keeps the original CREATE parameters.

## TeClaw Owner identity on delivery

TeClaw `engine_ext.owner_id` identifies the current Bot Owner for engine
configuration authorization. It is distinct from immutable `entity_id`, BCN
addresses and resource paths. New builds use the current Owner; the shared
TeClaw BaaS create/update payload boundary also overlays the Owner from the
resolved source Bot, including when delivering historical versions through
release, restart, rollback, evaluation or draft restoration. The overlay copies
only the artifact and engine extension maps; stored versions, resources,
channels, stage and audit operator retain their existing semantics. No extra
Bot lookup or history rewrite is required. Legacy payloads lacking engine type
or current Owner retain their previous shape. Other providers are unchanged.
Already-running instances need a configuration redelivery after this fix;
deploying Backend alone does not update their state.

## Administrator retirement

`BotRetirementProtocol` is an additive super-admin-only Service API, consumed by
the management HTTP adapter. Its lazy lifecycle registers versioned durable handlers;
ordinary product lifecycle calls do not perform new queries. Personal deletion
and service offline/approval/release/deletion reuse their existing domain paths.
Service Bots default to online offline only; `delete_after_offline=true` also
cleans verification/evaluation resources and logically deletes the draft. Personal
Bots still delete regardless of this service-specific flag.
Admission, queue deduplication, polling bounds, protected states and provider
acceptance versus physical destruction are specified in the
[retirement contract](../../../../../docs/openapi-v1/admin-bot-retirement.md).

## Legacy build scheduling

The synchronous build runs OpenClaw stage generation with `asyncio.run()`.
`POST /api/service-bot/build` awaits that build in a worker thread so the
request loop stays available. Check the nested build result and both
configuration flags even when the HTTP envelope reports success.

Step-2.1 build migration runs `sudo rsync -av --delete` from the source Bot's
live NFS workspace. A source entry that disappears during the copy (for example
a local `.nfs*` silly-rename) makes rsync exit 24. `_run_local_command(...,
tolerated_returncodes=frozenset())` remains fail-closed by default; only the
migration rsync whitelists `_RSYNC_VANISHED_SOURCE_EXIT_CODE = 24`, logs a
WARNING and continues. Other non-zero exits (23 partial transfer/I/O, protocol
errors, timeouts, missing command) still raise `BotBuildMigrationError`.

## Container-list request scheduling

`GET /openapi/v1/bots/{bot_id}/containers` awaits the synchronous publication
facade in Starlette's bounded worker pool. Authorization, database reads and
provider health checks run together off the event loop; the response still waits
for the completed snapshot and retains its existing schema and error mapping.
Slow health checks no longer block the event loop, but provider latency and
worker-pool saturation can still delay this request. No retry, cache, timeout
change or fire-and-forget task is introduced; container restart is unchanged.

An explicit `allow_unpublished=true` list query returns an empty snapshot when
there is no successful online publication. The scheduled-task page uses this
option so draft-only Bots do not produce an expected-state error. Authorization
runs first; malformed publications, missing/invalid bindings and provider errors
retain their error responses. Omitted/false preserves the original 409 behavior.
No extra publication query or provider call is added.

## Online retry and restart recovery

Online publication retry and restart share the same candidate decision and
ask the selected provider's `should_upgrade_not_live_bot(status)` policy for
FAILED/STOPPED recovery. Its default preserves the provider's existing recovery
capability, including custom providers that cannot recover either status.
Teclaw alone specializes `FAILED` to reuse UPGRADE/UPDATE and preserve the binding:
operation failure alone does not establish that its instance is gone. Teclaw
`STOPPED` still retires the candidate before creating a replacement; ARCA recovers
both statuses through UPDATE. `RELEASED`/`DESTROYING` or no candidate select creation,
while `STOPPING`, missing status and failed status reads wait through the existing
retry/error path. Explicit `BOT_NOT_FOUND`/`DEVICE_NOT_FOUND` during UPDATE retain
the existing recreation fallback. Issuing UPDATE does not declare publication
success; the existing workflow progress and callback results remain authoritative.

## Retry failed devices of an existing workflow

`POST /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/devices/retry-failed`
addresses the Backend publication ID. It uses the existing OpenAPI principal,
MEMBER, application grant and edit-lock checks, then verifies the publication's
Bot and environment ownership. The optional body accepts only
`max_manual_retries` (default 3, integer 1–10); the operator comes from the
verified actor identity and the BaaS tenant from configuration. The budget is a
per-device total ceiling, not an extra retry count.

The application service resolves the failed verify/online release or restart
workflow and calls BaaS once. It returns `publication_id`, `baas_publish_id` and
the BaaS requested/accepted/skipped summary. Accepted devices remain on the same
workflow; successful devices are retained. Build failures and unidentifiable
workflows conflict. The existing whole-flow `/retry` behavior is unchanged.

Only a nonempty accepted set restores the pre-failure publication wait state and
enqueues its existing durable poll. An attempt-scoped `device_retry` ext marker
tracks the exact workflow, accepted devices/manual retry counts and a fixed
24-hour deadline. BaaS can retain aggregate FAILED while those accepted devices
are PROCESSING; that narrow window is reported as PROCESSING to the existing
poller. Success uses the existing binding/lifecycle convergence and restores the
matching failed operation ledger outcome; failure or expiry clears the marker.

`coordination_status` is `pending`, `not_required` (zero accepted), or `failed`.
If BaaS accepted retries but Backend CAS/enqueue failed, the response retains the
accepted device summary and reports the coordination failure with HTTP 409 /
OpenAPI code 409000. A coordinated request uses HTTP 200 / code 200000. The
response does not roll back BaaS acceptance and must not trigger an automatic
repeat POST.

Boundary diagnostics use `service_publication.device_retry.request/response/
failed`, `baas.device_retry.request/success/failure`, and
`service_bot.device_retry.reconcile/wait`, with publication/workflow IDs, actor,
budget, results, outcome/status and duration; headers and arbitrary upstream
fields are excluded.

## Reset a failed publication

The OpenAPI lifecycle reset resolves an explicit entity and positive integer
publication version to the authorized service Bot's immutable source PK. It
reuses `BotPublishService.update_publish_status_with_ext` for `failed -> draft`,
with the original ext snapshot as the optimistic-lock condition, an empty
`source_status`, and all other ext fields preserved. Missing versions never
fall back to the latest publication. Non-failed versions and concurrent writes
conflict; the operation starts no build, restart or provider task. The existing
MEMBER and collaborative edit-lock requirements still apply. See the
[public lifecycle contract](../../../../../docs/openapi-v1/service-bot-openapi-contract.zh-CN.md).

## Market CLI publication

An in-flight CLI delivery can change the draft snapshot, so Build checks for
`pending` and `running` deliveries before proceeding. The ARCA snapshot producer
copies `<bot-data>/cli/draft/{engine}/` as an opaque directory into
`<bot-data>/{version}/{engine}/cli/`. Missing and empty draft directories are
skipped. Build rejects symbolic links, special files and trees whose regular
files total more than 500 MiB. It stages the full directory on the same
filesystem. An identical tree (including empty directories and file bytes)
keeps the existing version in place. Otherwise Build prefers a rename or atomic
directory exchange. On mounts without exchange support, Build moves the old
tree to a same-mount backup and installs the staged tree in a second rename.
Readers may briefly see no directory. A staging failure leaves the old tree
untouched. If installation fails, Build attempts to restore the backup and
reports failure. If restoration also fails, it retains the backup in the
version root (outside the engine directory swept by retry `rsync`) for recovery.
The Engine Adapter and Bootloader own the snapshot format and checksum
validation. Verify, Online and Caller use the same versioned migration path
for Engine-owned restoration. See the [CLI Phase 1 spec](../../../../../../../docs/specs/2026-12-06-teamclaw-cli-phase1/spec.md).

## Publication failure visibility

Build and staging/online issuance failures, and terminal BaaS instance failures,
write a bounded safe `ext.failure` snapshot in the existing status/ext CAS.
Legacy internal `error_message` remains diagnostic state; it is not a safe UI
message. `PublishFlowResult.failure` and public `ServiceDeployment.failure`
share the publication-owned schema. `/sync` describes the stored record without
provider I/O. Legacy lists retain the snapshot in `publish.ext.failure`.

The mapper returns fixed category messages, never provider stdout/stderr or raw
exception text. In-flight CLI installation/removal maps to
`SERVICE_ARTIFACT_CLI_DELIVERY_IN_PROGRESS`; unrecognized typed build errors fall
back to the contextual build/deployment category rather than failing the mapper. Per-instance `execution` distinguishes positively observed hook
execution, records never processed after an earlier batch failed, and unknown
execution. Synthetic negative exit codes are not presented as script exits.
`failed_count` counts BaaS failed records, including explicitly never-processed
records; it must not be described as the count of instances that executed.
Instance detail is limited to twenty records without changing that total.

Projection checks the failure action/stage and any workflow identifier against
the current record. Retry and normal success transitions clear the current snapshot
with their existing atomic update; stable restart-success reads do not delete
a freshly read snapshot that may belong to a newer failed workflow; draft/success/historical publication states
do not display a stale deployment failure. Historical failures without a valid
snapshot receive contextual fixed guidance rather than raw `error_message`.

Engine-owned coding restart preflight failures are a distinct existing contract:
the serving publication remains `success`/`validating`, public `deployment` stays
null, and `ext.aicoding.restart` carries its safe operation result. The legacy
restart/status response additionally exposes a safe failure for that exact
engine-owned operation, without reading the previous BaaS workflow or mutating
its lifecycle. A later running operation no longer projects the old failure.

## Binding lookup and publication errors

For a personal Bot, an absent `binding_id` or a missing binding row is the
deterministic absent-binding state: `BotPublishServiceError` is not raised;
`BotNotFoundError` is, and the router returns 404 with a WARNING log. A binding
row missing its `device_id` (BaaS/Teclaw) or `sandbox_id` (other providers)
remains a `BotPublishServiceError` 500 data-integrity failure. Stage-binding
lookup returns 404 for a missing Bot (`BotNotFoundError`, WARNING) and for a
missing publication (`PublishNotFoundError`, WARNING). A missing publication is
a deterministic caller-decidable state, not a server fault: BaaS
`get_binding(stage="all")` splits the probe into `online -> verify -> draft`
HTTP requests client-side and never sends `stage="all"`, and the service layer
does not accept it either, so a specific `online`/`verify` miss cannot be
distinguished from an implicit probe and is not logged at ERROR.
For an eval stage (`eval` or `eval-{task_uuid}`), when both the Quality Task path
and the `default_tag` (`default`, falling back to `eval`) binding lookup miss —
an eval environment never built or already auto-destroyed after its TTL — the
service raises `EvalEnvBindingNotFoundError(BotPublishServiceError)` with the
message `未找到 bot_id=… 的评测环境绑定信息（task_uuid=…, 两条路径均无结果）`.
The router maps this dedicated type to `error_code=404` with WARNING, alongside
the other deterministic not-found states; every other `BotPublishServiceError`
keeps 500/ERROR. See [router publish
tests](../../../../../tests/community/adapters/http/service_bot/test_router_publish_coverage.py)
and [service
tests](../../../../../tests/community/core/service_bot/services/test_bot_publish_service.py).
`process_publish` logs ERROR and returns 404 for a missing order; other service
errors remain 500.

## Rollback eligibility and result

`can_rollback` requires the current publication to be `SUCCESS` or `FAILED`, have
`last_pub_id > 0`, carry no `rollback_restored_from` marker, have no newer record
on the same owner and environment (`get_by_last_pub_id`), reference an existing
target with `migration_path` or `config_artifact`, and pair statuses correctly:
`SUCCESS` requires target `UPGRADED`; `FAILED` requires target `SUCCESS` or
`UPGRADED` and source status `ONLINE_PUB` (online-gray failure; verify-stage
failures use retry/reset instead).

Rollback requires employee approval for the target record. It atomically flips
the current publication to `DRAFT`, records `ext.rollback` (`rolled_back_at`,
`rolled_back_by`, `rollback_reason`, `target_publish_id`), and clears online
release references in `publish`, `restart` and `binding` while preserving the
verify slot. A displaced `UPGRADED` target becomes `SUCCESS` with
`rollback_restored_from=publish_id`; an undisplaced `SUCCESS` target from an
online-gray failure rollback stays `SUCCESS` without that marker.
`PublishFlowService.execute_rollback` then deploys the target. The response
contains `rolled_back_publish_id`, `rolled_back_status` (`DRAFT`),
`target_publish_id`, `target_version`, `target_status`, `deploy_status` and
`deploy_message`. Legacy and OpenAPI facades share this contract. See the
[rollback tests](../../../../../tests/community/endpoints/test_service_bot_rollback.py)
and [OpenAPI rollback tests](../../../../../tests/community/adapters/http/openapi_v1/test_service_publication_rollback_routes.py).

## BaaS error sanitization

`_sanitize_baas_error_text` replaces HTML gateway responses (`<!doctype` or
`<html`) with a short summary containing a preview capped at 200 characters, so
raw gateway HTML never appears in error text; long non-HTML bodies are truncated
after 500 characters. Connection lookup logs structured `404 BOT_NOT_FOUND` and
`404`/`503 NO_ACTIVE_DEVICES` at INFO and raises the typed BaaS errors; other
HTTP errors there log WARNING and use the sanitized text. Device listing also
logs structured `BOT_NOT_FOUND` at INFO and raises `BaasBotNotFoundError`; other
BaaS failures log ERROR with sanitized text. See the
[HTML sanitization tests](../../../../../tests/community/core/service_bot/services/test_baas_service_html_sanitize.py).

## Context Boundary

```yaml
purpose: "Service-bot domain — bot publication facade, BAAS service binding, sub-resource management."
provides:
  - "BotRetirementProtocol"
  - "BotRetirementService"
  - "FileCountService"
  - "BuildIgnoreService"
  - "PublishIgnoreService"
  - "BotProcess"
  - "PersonalBotProcess"
  - "ServiceBotProcess"
  - "EmptyBotProcess"
  - "BotProcessRegistry"
  - "BotPublishService"
  - "ServiceBotEvalService"
  - "BaasService"
  - "BaasServiceError"
  - "BaasNoActiveDevicesError"
  - "BaasTransientServiceError"
  - "ServiceSkillsManifestBuilder"
  - "ResolvedSharedCorpusDelivery"
  - "ArtifactBuildRequest"
  - "ServiceArtifactLayoutObservation"
  - "ServiceArtifactResolvedLayout"
  - "ServiceArtifactBuildError"
  - "ServiceArtifactBuildErrorCode"
  - "ServiceArtifactLineageReader"
  - "ServiceEditLockService"
  - "ServiceBot SQLAlchemy models"
consumes:
  - "BotManagement"
  - "DeviceService + repo"
  - "SkillsPool layout state"
  - "RuntimeLayoutProbeServiceProtocol"
  - "SystemConfig"
  - "PassportPlugin"
  - "UserListRepositoryProtocol"
internal_dependencies:
  - agentclaw.community.core.access.admin_scopes  # administrator retirement admission
  - agentclaw.community.core.repository.protocols.platform  # durable retirement status
  - agentclaw.community.plugin_api.database
  - agentclaw.community.plugin_api.service_bot_release_audit
  - agentclaw.community.core.bot_knowledge.protocols    # optional best-effort stage selection Service API
  - agentclaw.community.kernel.file_count
  - agentclaw.community.plugin_api.file_count_runtime
  - agentclaw.community.plugin_api.service_bot_eval  # service-Bot evaluation gate Protocol, context and uploaded material contract
  - agentclaw.community.core.base
  - agentclaw.community.kernel.build_ignore
  - agentclaw.community.core.repository.protocols.identity
  - agentclaw.community.core.user_list
  - agentclaw.community.core.repository.protocols.build_ignore
  - agentclaw.community.core.runtime_binding
  - agentclaw.community.core.engine_runtime.errors
  - agentclaw.community.kernel.publish_ignore
  - agentclaw.community.plugin_api.publish_ignore_runtime
  - agentclaw.community.core.digital_employee
  - agentclaw.community.core.apply_engine.cli_tools.store    # W9: a teclaw promotion copies the bot's CLI-tool objects into the new stage's prefix from the platform's own copy, rather than reading them back out of the engine
  - agentclaw.community.core.repository.protocols.bot    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.devices    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.publishing    # repository contracts consumed by this module
  - agentclaw.community.core.repository.protocols.skills_pool    # repository contracts consumed by this module
  - agentclaw.community.core.skill_center    # full Draft projection and exact Center facts frozen into a service artifact
  - agentclaw.community.core.common_config
  - agentclaw.community.core.spaces.protocols    # live Team Space scope for personal Bot locks
  - agentclaw.community.core.bot_collaborator    # collaborator permission and edit-lock enforcement for public lifecycle operations
  - agentclaw.community.core.bot_inventory.policies    # shared engine/deploy-mode combination policy for service upgrades
  - agentclaw.community.core.bot_management
  - agentclaw.community.core.bot_startup_script.protocols  # StartupScriptReaderProtocol — the read side of the per-bot startup script, consumed while composing the container start command
  - agentclaw.community.core.channel    # per-stage engine_overrides (DingTalk channels) reader at verify/online promotion
  - agentclaw.community.core.config_compose
  - agentclaw.community.core.caller_identity.credential  # CallerToken used by BaaS outbound-rule update
  - agentclaw.community.core.devices
  - agentclaw.community.core.engine_runtime.stage    # canonical live-stage publish binding resolution for Caller identity updates
  - agentclaw.community.core.quality.services
  - agentclaw.community.core.quality.quality_service_protocol  # standard evaluation consumes the task Service API Protocol
  - agentclaw.community.core.quality.task_processor_service_protocol  # standard evaluation advances the durable task lifecycle
  - agentclaw.community.core.skills_pool
  - agentclaw.community.core.system_config
  - agentclaw.community.core.task_queue    # durable publish stage tasks (enqueue + handlers + worker)
  - agentclaw.community.core.workspace
  - agentclaw.community.di
  - agentclaw.community.kernel.bot_config
  - agentclaw.community.kernel.device_dto    # neutral OutBound / ResourceSpecification DTOs (B6)
  - agentclaw.community.kernel.deploy_runtime    # DeployRuntime — names which composer shapes the create-bot payload
  - agentclaw.community.kernel.lifecycle    # PublishTaskLifecycle registers durable task handlers
  - agentclaw.community.log
  - agentclaw.community.plugin_api.approval_workflow           # antprocess approval workflow for publish approval
  - agentclaw.community.core.devices.services.device_filesystem    # teclaw build-time file promotion (TeclawFilePromotion)
  - agentclaw.community.plugin_api.engine_ext_client
  - agentclaw.community.plugin_api.eval_env             # DYNAMIC_ENV_TAG_KEY injected into eval container extra_envs
  - agentclaw.community.plugin_api.http_client
  - agentclaw.community.plugin_api.models
  - agentclaw.community.plugin_api.object_storage           # teclaw promotion stages files to OSS
  - agentclaw.community.plugin_api.outbound_rules           # BaasService delegates egress-rule construction (B6)
  - agentclaw.community.plugin_api.passport
  - agentclaw.community.plugin_api.secret_resolver       # BaasService 透传给 outbound rule 构造,singlebox/prod 双实现
  - agentclaw.community.plugins.prod.baas_service    # Back-compat ``BaasService`` alias (PEP 562 lazy import); see arch test exception
  - agentclaw.community.api.publish_approval        # API Protocol for publish approval service
  - agentclaw.community.utils
  - agentclaw.community.utils.env_utils
  - agentclaw.community.core.channel.channel_service_protocol  # Service API Protocol consumed by this module
```

### Change impact

Publication path is the user-visible go-live for bots — bugs here block customers from publishing.
Service artifacts freeze the persisted Skills Pool policy state plus fresh
Engine-observed filesystem evidence at build time. OCB remains the sole owner
of Repo/Center mounts; ``shared_corpora`` is an artifact exclusion and audit
contract, never a BaaS mount instruction. Changes to the Skills Pool probe,
mapping contract or historical manifest reader therefore affect publication
compatibility and must be reviewed together with this module.

A file snapshot records a Center reference only when the artifact carries the
exact version link. A self-contained Skill directory with a readable root
`SKILL.md` at the same active name is delivered as local content. A missing
entry, a dependent directory, or an unexpected Center link blocks the build.
Legacy manifests include Center delivery only when at least one included Skill
references it. Only delivered Center references require the V3 mapping capability
and exact Store Version verification. Pool manifests retain their shared-corpus
declarations.

Publish history is associated with its source Bot through immutable
`ac_bot_publish.source_bot_pk`. Version duplicate checks and stage-record reads
use this key for transferable, non-`default` service Bots. Personal Bots,
`default`, and their legacy orphan lineages retain the old owner-shaped lookup.
An orphan default lineage keeps its historical PK and is never rebound to a
newly created default Bot merely because owner and bot id happen to match.
The existing `owner_id` column remains a compatibility resource locator: new
rows store the source Bot's immutable `entity_id` while the field name and
response shape stay unchanged. This stage does not change SecBaaS code.

Legacy publish requests may contain only `publish_id`. The shared permission
interceptor resolves the source Bot from the extracted resource locator for both
reads and writes, then checks permissions and edit locks against its current Owner.
Historical publish `owner_id` values do not grant Owner privileges after a
handoff. Request payloads and immutable publication resource addresses remain
unchanged; the handoff maintenance fence still applies to writes before authorization.

Publishing resolves internal Bot reads through `BotService.get_bot_by_address`:
legacy entity/current-Owner locators select the Bot, then its current Owner is
used for the enriched detail read. `get_bot` itself keeps strict ownership
semantics. Build/release/restart/retry/scale/rollback/restore retain the publish
record's stable entity for resource paths. New approval auditors and approval
Owner snapshots use the current Owner; existing approval history is not rewritten.
Deletion resolves and validates the current Bot before destroying version
resources. The Bot row is deleted under current ownership while Passport, App
Grant and capability/asset cleanup retain the stable entity. Personal/default
cleanup and earliest-Bot/employee deletion protections retain existing behavior.
BaaS binding lookup and outbound Bot-type selection accept legacy/current-Owner
locators and query service publication resources by entity. Managed read-only
rules also resolve the stable Bot before reading its policy. Passport hot-update
checks current ownership first, then locates draft/verify/online/Caller targets
by entity, including repeated A→B→C handoff.

The existing oversized central Bot/Publish services remain under the repository's
pre-existing architecture allowlist; this compatibility fix does not extend it.
Their remaining decomposition is a separate lifecycle/service refactor so this
fix can be reviewed without moving unrelated creation and restart behavior.

## Service-Bot evaluation gate

`ServiceBotEvalService` authorizes and dispatches the unified service-Bot
certification surface through the `ServiceBotEvalPlugin` Protocol. Caller-supplied
owner and version inputs are never authoritative: it resolves the tenant-scoped
Bot through `BotAddressResolver`, checks the actor's operable collaborator level,
requires `bot_type=service`, and binds the addressed publish record from the
Bot's current environment. `precheck` additionally requires a draft record;
submission status may fall back to the latest record. A missing Bot and
insufficient permission both report not found. Submit requires OWNER; detail,
history, precheck, sync and submission status require MEMBER.

The same service backs the bot-first public routes under
`/openapi/v1/bots/{bot_id}/eval/...` (authorization rules in
`adapters/http/openapi_v1/authorization_rules_service_eval.py`) and the legacy
`/api/service-bot/eval/...` routes. Public profiles bind skip implementations
that allow the release trigger; an enterprise composition supplies the real
evaluator. The Protocol carries the server-derived context and already-read
upload material, keeping transport and private provider details out of the
community domain.

Draft-to-staging publication also runs the gate's `precheck` after the draft
lock check. A result whose `allowed` is not `True` raises
`ServicePublicationGateBlockedError`; a `PENDING` gate status raises
`ServicePublicationGatePendingError`. Both errors expose only the plugin's
`gate_result` projection and map to HTTP 403/403210 and 409/409210.

### Standard-evaluation task lifecycle

A standard-run task is driven by `ServiceBotEvalService` and the quality
`TaskProcessor`, not by the release-gate precheck. The service creates or reuses
the Eval-zone environment with `default_tag=eval` and a 240-minute TTL
(`_STANDARD_EVAL_ENV_TTL_MINUTES`, matching the OCB eval-env switch default),
then starts MASA and polls `/eval/progress`. Progress polling is adaptive:
15 seconds for the first five minutes after `task_created`, then 60 seconds;
the 30-minute bound applies only to environment preparation, not to a running
evaluation. Intermediate progress is persisted only when it differs from the
stored `ext`, so long runs do not write on every poll.

Once preparation returns an `eval_env_id`, every poll uses that ID, including
after a `not_found` response with no ID. A different ID or an `active` response
without the pinned ID fails the task rather than adopting a replacement.

`standard_eval_snapshots.py` derives the five client-facing steps — create
environment, confirm sample set, execute evaluation, evaluation report, save
result — from the task status, environment build status, MASA progress, report
URL and save status. It also attaches a step-specific error and strips routing
headers, device IDs and infrastructure bindings from the environment projection.
The task status and this projection are the contract; the frontend does not
call MASA directly.

`create_standard_task` reuses the latest active standard-evaluation task
(`init`/`env_preparing`/`env_ready`/`task_created`/`task_executed`) for the same
Bot version and restarts its driver instead of creating a duplicate task and
environment. This makes execution/report retries idempotent. The processor
persists the MASA `eval_start_env` and passes the same `env` to
`/eval/progress`, so a task stuck at `task_created` can advance; terminal tasks
are never reused.

Verification:
`tests/community/core/service_bot/services/test_service_bot_eval_service.py`
and `tests/community/core/quality/test_task_processor.py`.

## Publish operation ledger (#197)

Every BaaS mutation in the publish pipeline (verify/online release, upgrade,
restart, scale, offline/destroy, rollback deploy, eval publish/teardown,
approval create) is recorded in the **`ac_publish_operation`** ledger so a crash
can resume at the first incomplete step instead of re-issuing. The intent row is
persisted **before** the BaaS call; the returned workflow id is persisted after.

`PublishOperationRunner` drives each mutation as
`open_operation → acquire_workflow → complete/fail/abandon` (see
`services/publish_flow/operation_runner.py` and
`specs/2026-07-15-publish-service-idempotency/`).

**States** (`PublishOperationState`):

| State | Meaning |
|-------|---------|
| `PENDING` | Intent persisted; the BaaS workflow id is not yet recorded. On resume the runner adopts an in-doubt workflow (existing bot → adopt-by-query) or re-issues (a creation's bounded, observable orphan). |
| `ID_RECORDED` | The BaaS workflow id (or, for approval-create, the puid) is recorded; follow-up steps (binding/ext) may still be pending. |
| `COMPLETED` | Terminal — the operation and its follow-up steps finished. Also reachable directly from `PENDING` for non-BaaS ops (e.g. `approval_create`) whose outcome lives in `result` rather than `baas_publish_id`. |
| `FAILED` | Terminal — a step failed unrecoverably (error in `last_error`). |
| `ABANDONED` | Terminal — superseded (a rebuild changed the artifact, or an upgrade fell back to a create), so the row is retired and a fresh attempt opens a new op. |

**Adopt-by-query.** For mutations on an *existing* bot, a crash after the BaaS
call but before the id is recorded is resolved on resume by listing the bot's
BaaS workflows and adopting the single one that is ours (matching publish type,
unclaimed by any ledger row, and past a monotonic workflow-id high-water mark
snapshotted at first acquire). Creations (no bot to query) instead accept a
bounded orphan that the in-flight `PENDING` op makes observable.

**All-auto approval.** Every mutation payload sets `auto_approve_publish=True`;
there is no client-side approve call in this pipeline. Approval workflows for
publish/unpublish (owner `should_approval`) are a separate concern handled by
`PublishApprovalService`, whose AGREED callback enqueues a durable trigger task.


## Runtime CLI artifact rollout

Home `.agentclaw` and `.local/bin` snapshots are disabled by default. A build
resolves the source Bot owner's `entity_id` against `ac_entity_user_list` using
`user_list_type='service_bot_runtime_artifact'` and the backend runtime `env`.
An exact owner entry enables that user; `entity_id='*'` enables all owners in
that environment. Missing owners, missing entries, and read failures disable
both snapshots. This decision is fixed for the build, independently of the
publishing actor. Engine files, historical artifact restoration, and runtime
ownership are unchanged. When disabled, `.agentclaw` returns without inspecting
or changing either source or target; any existing versioned snapshot is retained.
Disabled `.local/bin` retries still clear existing versioned bin snapshots without
reading draft CLI directories or creating missing snapshots.

The `PUT /api/v1/user-lists/correct` API requires `admin.super_admin` authorization for all
list types. Operators can add or remove this rollout type for an owner or `*`,
with `env` selecting the environment. Ordinary authenticated users receive
HTTP 403 without changing membership. Membership checks still require only login.
The database remains an alternative for operations.
The following examples are documentation only and must not run as a migration.
Replace `pre` and `OWNER_ENTITY_ID` deliberately for the intended environment/user.

```sql
-- Inspect before changing rollout state.
SELECT entity_id, user_list_type, env FROM ac_entity_user_list
WHERE user_list_type = 'service_bot_runtime_artifact' AND env = 'pre';

-- Enable one Bot owner (run instead of the global example).
INSERT INTO ac_entity_user_list (entity_id, user_list_type, env)
VALUES ('OWNER_ENTITY_ID', 'service_bot_runtime_artifact', 'pre');

-- Enable all Bot owners in one environment only when rollout is intended.
INSERT INTO ac_entity_user_list (entity_id, user_list_type, env)
VALUES ('*', 'service_bot_runtime_artifact', 'pre');

-- Disable one owner; a global row still takes precedence while present.
DELETE FROM ac_entity_user_list
WHERE entity_id = 'OWNER_ENTITY_ID'
  AND user_list_type = 'service_bot_runtime_artifact' AND env = 'pre';

-- Disable the global opt-in; individually listed owners remain enabled.
DELETE FROM ac_entity_user_list
WHERE entity_id = '*'
  AND user_list_type = 'service_bot_runtime_artifact' AND env = 'pre';

-- Fully stop new CLI snapshots for the selected environment.
DELETE FROM ac_entity_user_list
WHERE user_list_type = 'service_bot_runtime_artifact' AND env = 'pre';
```

Turning the list off affects new builds; it does not remove CLI files from
already deployed containers or rewrite historical versions.

## BaaS Bot POST responses

The public `post_bots_api` method requires an object envelope and object `data` (missing `data`
retains the existing empty-object default). JSON decoding failures and invalid
envelope/data shapes raise `BaasServiceError`, so pool-layout restart failures
use the same upstream error contract as transport and business-code failures.
Other private POST callers retain their existing success-data behavior.
Response parsing lives in `services/baas_api_response.py`; the existing oversized
`BaasService` keeps its current size-gate exemption and delegates this parsing.
The broader service split remains a separate refactor, as recorded by the
existing architecture allowlist; this fix reduces the service file size.
## Fastdisk artifact transfer

`BotBuildService` receives the neutral `ArtifactTransferRegistry` and resolves
an `ArtifactTransferStrategy` using each build plan's engine, at both `publish`
and `restore` hooks. DI registers `AicodingArtifactTransferStrategy` only for
`aicoding` and `claude_code`. Every other engine resolves to
`DefaultArtifactTransferStrategy`, which returns False / None without runtime
access, preserving the caller's existing NAS build/restore flow. A no-op never
means transfer success. Coding errors propagate without NAS fallback.

The interface, default implementation and registry live in the neutral
`core/bot_management/engines/artifact_transfer.py`; that module imports no
coding implementation or configuration. Detection, draft-device/version checks,
runtime path resolution, restore-result assembly, command execution and the
pure configuration parser remain under `engines/aicoding/`. The caller neither
checks `supports` nor assembles a container-script request. Path resolution is
passed lazily, and the restore hook receives the existing migration-error type.

The existing `ServiceBotModule` has a separate registry provider that assembles
the coding implementation. Its `bot_build_service` provider only injects that
registry. API, version paths, configuration keys, schema 6 and timeouts are
unchanged by this selection refactor.

The AICoding strategy consumes the existing build plan and a command executor. It
embeds only read-only mount detection so legacy containers need no detector
installation. Non-fastdisk bots retain host-side NAS transfer. Detector failure
is not a non-fastdisk result. Fastdisk bots require schema-6
`/home/admin/bin/service_publish.py`; missing/incompatible scripts fail with a
logged error, without uploading a fallback implementation.

Publication passes the existing version prefix and per-bot dynamic exclusions
for direct OSS upload. Fixed file selection and extra-root mappings are owned by
the installed container policy, not expanded into Backend requests. Draft restore passes the identity/version-derived OSS prefix, logical artifact
path, Mist credential name (not keys), ownership and remaining operation budget.
The container downloads directly into mapped runtime paths, without whole-tree
staging or a second local rsync. Exclusions and CLI merge behavior are retained;
engine/Claude stale-file cleanup starts only after required downloads succeed.
Completed file replacements remain on failure; there is no transactional rollback. The startup tar merge is
not substituted for restore's delete semantics.

Command transport stages only invocation parameters and execution control in
bounded chunks, then waits for an atomic exit-status result. The container scripts
repository owns transfer implementation. Consumers retain publication-state and
error handling; no independent Backend post-upload object validation is added.


Draft device resolution is AICoding-owned: after engine eligibility is established,
the strategy queries the existing binding repository by `bot.binding_id` and
requires an ACTIVE binding with a device ID. It does not trust `bot.device_id`,
mutate the Bot context, or fall back on lookup failure. Other engines never make
this strategy-specific query; the shared draft flow retains its original context.
Optional command-timeout forwarding remains infrastructure-only: omitted timeout
arguments retain the existing provider call/default behavior.

## Optional knowledge observation

The verify-flow task captures knowledge selection at BUILDING entry through a
lazy ordinary Service API. After a real online deployment reports terminal BaaS
SUCCESS, publication progress polling may project the target version to existing
online selection fields. Rollback follows the same target-deploy completion;
its early native SUCCESS admission flip never triggers the projection. Plain
restart polling does not invoke knowledge observers: restarting the same version
must not bless a newly admitted rollback or recopy its auxiliary selection.
Each observer call is failure-isolated outside native phase calls and outside
native transactions. Provider/encoding/storage failures do not change native
Complete/Fail, status/ext/CAS, rollback or restart execution. No new task,
retry/compensation infrastructure or publish lock is introduced. These optional
DB calls can still wait on existing driver/connection timeouts; this is not a
promise of hard time isolation or DB-outage resilience.
## Service Bot release audit

Each attributed draft or accepted verify/online change inserts one row in
`ac_service_bot_release_audit`. It freezes the original creator, authenticated
operator, source Bot identity, version, system environment, prior/desired stage
and submission times. Background completion updates that same change with its
result and first completion time; retries and stages have distinct change IDs.

The publication repository injects `ServiceBotReleaseAuditPlugin` and calls its
`create(session, snapshot)` / `complete(session, ...)` operations using the
`DatabasePlugin.transactional_orm_session()` capability, in a separate audit
transaction after the native publication transaction commits. Plugins use the
supplied session without opening or committing another one. Snapshot, Plugin,
schema and audit-transaction failures roll back only auditing and log
`release_audit.skipped`; the native result is already committed. A status/ext
snapshot check skips stale observations without writing newer publication data.
New native attempts always replace audit correlation metadata, even when the
later audit INSERT fails, preventing retry completion from updating an earlier
attempt's pending audit. Native publication/artifact errors still propagate. Missing
Plugins also skip auditing. There is no automatic repair guarantee for audit
gaps; calls remain subject to existing database timeouts. A rejected native CAS
does not modify audit data. Completion only
updates a pending row for the exact change/publication/environment and expected
stage. The publication's trusted change/tenant metadata restores the original
tenant for a background update; external requests cannot select that context.

There is no event table, outbox, delivery queue, scanner, revision counter or
serialized snapshot copy. The first implementation is a database participant;
a future external SLS implementation needs its own explicitly designed
consistency contract. Apply `sql/2026_11_13_service_bot_release_audit.sql` before
deploying. The migration creates only the audit table; it does not drop existing
preview data or invent history.

Business success is `validating` for verify and `success` for online. Queue
expiry or one device result does not fabricate completion. Existing restart
workflow/change fences and artifact-last ext serialization remain intact.
Source Bot creation times retain their stored timezone semantics; new audit
times are UTC. Diagnose `release_audit.create.*` and `release_audit.complete.*`
using change/publication IDs, environment, actor, result and completion time.
Raw publication config/ext and authentication credentials are not logged.

Audit entrypoints also emit one `release_audit.record_created.finished` or
`release_audit.record_transition.finished` log per call with `publish_id`,
`outcome=success|failed|skipped` and monotonic `elapsed_ms`. This duration includes
transaction acquisition, snapshot/Plugin work, commit or rollback, and session
exit; Plugin-level durations alone exclude the caller's commit. Duplicate or
inapplicable updates are skipped. Timing log failures do not escape the caller.

Audit change/workflow checks gate audit-marker writes only. Native retry cleanup
always runs, and restarting cleanup retains its original dict guard only. This
preserves the pre-audit cleanup behavior even under concurrent retries; native
concurrency policy is outside this audit change. No ledger query or lock is added.

## Filtered source file counts

The existing read-only file-count operation defaults to raw counting. Its
`count_mode=effective` option reads one build-ignore snapshot for the authorized
Bot's engine, then sends the same paths and revision to each selected current
instance. Runtime installation ignore settings are separate. The Engine owns
physical layout and includes local Skills content and its aliases in `file_count`,
with `skills_local_file_count` identifying that subset after user rules. Both
raw and effective counts return this subset from the same scan/checkpoint,
including on budget expiry. Backend validates the nonnegative subset range and never
constructs engine-specific filesystem paths. Invalid or unreadable configuration
fails before scanning, and an old Engine cannot silently supply a raw count.

Filtered counts describe a live source tree, not the completed artifact: default
build exclusions, extra source roots, generated files and build-time copies are
not simulated. Each replica remains a separate result and failures retain null
counts. See the [file-count interface](../../../../../specs/service-bot-file-count/004-frontend-api.md#effective-counts)
for modes, revision metadata and compatibility.


Both count modes accept a finite positive `timeout_seconds` budget (default 2,
maximum 120). Every successful instance carries the matching budget and strict
`complete`/`timed_out` booleans. A stopped, reaped scan may succeed with a partial
count, including zero; consumers must label it partial. Transport and filesystem
errors retain null counts. Backend grants two additional seconds for transport
and cleanup, and rejects old Engine responses without this completion contract.

## Team Space personal Bot edit locks

The existing `ServiceEditLockServiceProtocol` and `/bots/{bot_id}/edit-lock`
paths also support ordinary personal cloud Bots assigned to a live Team Space.
Coding engines (`aicoding`, `applicationCoding`, `claude_code`, including legacy
spellings/templates) and desktop assets are outside this extension. Existing
service publication and coding session-lock workflows are retained.

Lock mutations require explicit editor standing or ownership; synthesized Space
membership allows reading, not acquiring/stealing/releasing a lock. `can_edit`
in the lock response reports standing independently of lock ownership. Space
removal is rechecked by the existing explicit permission ladder on each mutation.
No collaborators means the Owner needs no lock. No publication lifecycle or
schema migration is introduced for personal Bots.

The HTTP authorization inventory retains existing role/ownership bars. The
additional Team-personal-only lock operations are declared in
`adapters/http/openapi_v1/authorization_rules_personal_collaboration.py`; other
configuration writes already carrying `EDIT_LOCK` retain that enforcement.
Membership, approval and chat operations do not acquire or steal a lock.

## Restart trigger source

`restart_bot`, `execute_restart`, `enqueue_restart`, `build_restart_payload`
and `_recreate_restart_target` accept an optional `trigger_source` string.
`build_restart_payload` serializes the field only when it is not `None`;
`PublishRestartHandler` forwards the payload value only when truthy, so an
absent or empty source follows the existing restart path unchanged. A truthy
value is carried in `ext_info["trigger_source"]` for both the in-place/upgrade
restart and the `BOT_NOT_FOUND` recreate release, and `BotConfig.to_dict`
includes top-level `trigger_source` only when not `None`, so it reaches the
real BaaS deployment config without adding the key to legacy requests. The
value is opaque metadata (for example `bot_self_heal`); Backend does not
branch its restart workflow on it. See
[`restart_mixin.py`](services/publish_flow/restart_mixin.py),
[`tasks.py`](services/publish_flow/tasks.py) and
[`baas_service.py`](services/baas_service.py).
