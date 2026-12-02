# Skill Center：模块架构与维护约束

核验基线：2026-09-07，`github/dev@62307f0aa`。本文件是 Skill 模块的统一维护说明，覆盖 OpenAPI、Legacy BFF、后台任务及 Runtime 消费边界。修改这些链路时先读本文件，再按下表打开对应实现。行为变更须同步修改本文件及相应合同测试。

公开 HTTP 合同以 Router、DTO、Authorization/Admission 声明为准；领域合同以 Protocol、状态枚举和测试为准。本文件记录已实现语义及职责约束。发现冲突时以代码和测试定位差异并显式修订，不能把旧 Spec 的规划当成已经实现的功能。

下文 `community/` 指 `apps/backend/src/agentclaw/community/`；简称 `services/` 指本目录的 `services/`。仓库根 `AGENTS.md` 和 `docs/arch/` 仍规定通用架构约束。本目录 `README.md` 的 Context Boundary 继续承担机器可检验的依赖声明。

## SC Reference 物化错误

SC Public Reference 的 exact package 校验失败使用固定的公开错误码：
`SKILL_PACKAGE_MANIFEST_MISSING`、`SKILL_PACKAGE_MANIFEST_AMBIGUOUS`、
`SKILL_PACKAGE_TOO_LARGE` 和 `SKILL_PACKAGE_INVALID`。仅在 `package_validate`
阶段按已知异常分类；未知异常及其他阶段仍为 `MATERIALIZATION_FAILED`，不得将异常文本
或下载地址写入公开错误信息。历史通用错误码仍有效。

## Skill 运行名称准入

Default 的 Apply、Installation 与 Runtime 使用有效供给成员：缺失历史资产、已下线资产及无可供应发布版本的 Center 引用跳过；依赖、服务和权限失败仍报错。exclusion 仍覆盖完整 raw 成员，Apply 不删除共享关系；UUID 别名按稳定身份选取最新已发布版本。

向 SkillSet 添加成员（包括未激活的 Set）或激活 Set 时，先比较候选名称与当前安装及目标 Set 成员。名称相同但运行映射来源不同则拒绝；来源身份相同可共存，无法解析的同名来源按冲突处理。历史冲突不会被自动清理。Skill 成员与激活、Direct Skill、Default Skill 排除、Apply Skill claim 及安装回填写事务在支持行锁的数据库上先锁定同一租户、环境和稳定 entity 下的 Bot 行；SQLite 使用数据库写事务。此锁不覆盖所有 Set 或 MCP 命令、全局 Default 模板修改或提交后的 Runtime 投影。

## B4 Bot 资源寻址兼容（2026-10-22）

Bot-bound Local Skill 查询、内容、参数、安全观察、上传和删除先通过
`BotAddressResolver` 解析请求的兼容 locator。权限使用解析结果的当前 Owner 和真实
actor；资源使用不可变 entity。上传/删除在编辑 guard 内复核原始 locator 的权限。
`ac_skill.user_id` 对 Bot-local 资产表示稳定 entity；共享 Repo/Center/Space 资产的
人员、空间和授权语义保持不变。旧 API 按 skill_id 查询时，从持久资产反查 Bot 后
仍执行相同权限检查，不能用资源 locator 判定当前调用者是 Owner。

B6 继续保持转交入口关闭。Legacy BFF Router 已按职责拆分，原 skills.py /
skillsets.py 保留 Router 和历史导入接口；共享请求解析先解析 Bot，将稳定 entity
用于资源路径，当前 Owner 仅用于元数据和权限。上传与基于持久 Skill 的删除也使用
同一身份边界。SkillSetService 按职责拆分为行为模块，Default 模板查询使用 entity。
Factory 的显式 entity 优先于历史 user_id 路由别名；无状态 MCP 集合读取按方法参数 entity 定位默认模板，不能使用服务实例的旧 entity。Pool 路径不再使用当前 Owner。
真实 actor 仍由每个命令显式传入，不能由上述路径参数获得人员授权。
共享/离线/无 Bot 的历史目录流保留显式地址，不因此授予活跃 Bot 的访问权限。
DB 失败或歧义不能当作 Bot 不存在后猜测资源地址。路由顺序及响应合同由 Legacy
route snapshot 和 endpoint 测试固定。此变更不宣称真实转交事务、凭证及所有消费者
已完成验收；后续 B7 单独实现和联合验证。

交接后的 Legacy `my-skills` 经 `SkillQueryService.list_uploaded_skills` 先解析
Bot、校验当前 Owner/协作者权限，再按 entity 读取原资产，不触发 Installation
flush。无 Bot 的历史目录仅允许本人读取。仅传 Set ID 时从持久 Set 反查 Bot；
历史 user/owner locator 必须解析到同一 Bot，显式 entity 优先于 user 路由别名。
Default MCP/Set、排除项、能力快照及 AgentPass 范围使用稳定 entity；设备解析
使用 Factory 已解析的当前 Owner (`_device_owner_id`)。人员 actor、执行身份和
协作审计不因资源地址规范化而替换。MCP 投影仍遵循先提交 DB、尽力同步 Runtime
的合同，真实设备文件是否收敛需要部署验收。

## 1. 从 OpenAPI 进入

`community/adapters/http/openapi_v1/__init__.py` 是 Router 装配入口。所有下列路径均位于 `/openapi/v1/bots`；Space-owned 资源只是使用这个命名空间，不因此归属于某个 Bot。

| 产品链路 | Router（位于 `community/adapters/http/openapi_v1/`） | 主要服务及后续入口 |
| --- | --- | --- |
| Bot Skill 列表、详情、内容、参数 | `skills/router.py`：`/{bot_id}/skills`，`/{skill_id}`、`/content`、`/parameters` | `SkillQueryService`；有效态经 `BotCapabilityStateReader`，内容按来源解析 |
| Local Skill 安全观察查询 | `skills/router.py`：`/{bot_id}/skills/{skill_id}/security-observations` | 先按当前 Bot/Owner/MEMBER 权限确认 `local://` 资产，再按相同租户、环境、Bot、Owner、Skill ID 读取当前上传记录及数据库分页历史；不以裸扫描 ID 授权 |
| Bot-local 上传、删除 | 同文件：`/upload`、`/upload-folder`、DELETE `/{skill_id}` | `LocalSkillUploadService`、`LocalSkillDeleteService`；设备文件操作和资产维护 |
| 单 Skill 激活/停用 | 同文件：`/{skill_id}/activate`、`/deactivate` | `DirectActivationService` → Desired-State UoW → Runtime Projector |
| 共享资产 README、兼容发布状态 | 同文件独立 Router：`/skills/{skill_id}/readme`、发布状态资源 | README 不要求目标 Bot；不要和 Bot 参数值、Space Publication Attempt 混用 |
| SkillSet 管理与 Skill/MCP 成员 | `skill_sets/router.py`：`/{bot_id}/skill-sets` | `SkillSetManagementService` → Desired-State UoW → Runtime Projector |
| SC Public 懒引用 | `skill_sets/skill_center_references.py`：`/{bot_id}/skill-sets/{set_id}/skill-center-references` | `SkillCenterReferenceService` → 持久任务 → `SkillCenterReferenceProcessor` |
| TeamClaw 市场、SC Public 市场、手动巡检 | `market/router.py`：POST `/market/skills`、`/market/skill-center/skills`、`/market/skill-center/sync`；SC Public 搜索省略 `sortBy` 时默认 `hottest` | `SkillMarketService`、`SkillCenterGatewayService`、`SkillCenterSyncService` |
| Space Skill 创建、列表、详情、Version、下线、复制 | `spaces/skill_routes.py` | `SpaceSkillApplicationService`、`SpaceSkillQueryService`、`SpaceSkillVersionQueryService`、`SpaceSkillOfflineService` |
| Draft 文件、升级、Git 刷新、删除 | `spaces/router.py`：`/spaces/{space_id}/skills/{skill_id}/draft/...` | `SpaceSkillApplicationService` → Draft Repository + `DraftContentStore` |
| Owner/Manager、编辑租约、编辑权限申请 | `spaces/router.py`：Skill grants/managers/owner、`draft/lease`、`editor-requests`、`editor-approval-policy` | `SpaceSkillGrantService`、`DraftEditLeaseService`、`SpaceSkillEditorRequestService` |
| 发布影响面、发布、查询 Attempt、重试 | `spaces/publication_routes.py` | `SpaceSkillPublicationService` → Publication Repository → TaskQueue → Publication Worker |

精确 HTTP method、分页、状态码和请求字段直接检查以上 Router 与同目录 `schemas.py`。例如已有资产加入 Set 使用 PUT `/{set_id}/skills/{skill_id}`；SC Public 引用使用专门的异步 POST，不能混用两种身份。

OpenAPI 的 SkillSet `set_id`（含 SC Reference 地址）与共享 Repo Skill `skill_id` 保持十进制字符串合同：HTTP Path 校验非数字及超出持久层范围的输入并返回 422；格式和范围正确但资源不存在返回 404。不要让非法字符串进入 Repository 的 `int()` 转换，也不要全局将 `ValueError` 当作资源不存在。

Router 使用 `PublicAPIRoute`、`ActingCaller`/scope dependencies、`Injected(Protocol)` 与 `envelope_errors`。修改接口需同时检查 `authorization.py`、`admission.py`、`errors_skill_center.py`、`errors_space_skill.py`，以及上层 Router 的注册和功能开关。`AdmissionMode.REFUSED` 的含义需按调用者模式理解，不能解释成产品接口整体不可用。

`apps/gateway/configs/schemas/bots.openapi.json` 是生成产物。改公开 Router/DTO 后使用 `apps/gateway/scripts/dump_and_publish.sh` 及其门禁生成，保持 Backend Router 为合同来源。

## 2. 两条主链路及事实所有权

```text
Bot 使用能力：Router → Query / DirectActivation / SkillSetManagement
                            ↓
              CapabilityDesiredStateRepository（DB 事务）
                            ↓
              Installation → Reader → VersionResolver
                            ↓
              RuntimeProjectionResolver → BotRuntimeProjector → Engine

Space 管理资产：Router → Draft / Grant / Lease / Publication / Offline
                            ↓
                  Draft OSS + 领域 Repository
                            ↓ Publication Task
                  SC 精确版本 → Materializer → Canonical Store
                            ↓
                  PUBLISHED Version → Track Latest Task → Bot Projector
```

| 事实 | 持久化及边界 |
| --- | --- |
| Skill 资产身份、来源、当前 Draft、Offline | `community/core/models/skill.py` 的 `ac_skill` |
| Space 归属、Owner/Manager | `community/core/models/space_skill.py` 的 `ac_skill_space_binding`、`ac_skill_grant`；旧 `ac_skill_member` 不是新 Space Grant |
| Draft 租约 | 同文件 `ac_skill_draft_edit_lease`；holder 与递增 fencing token |
| 不可变已发布版本、发布过程 | 同文件 `ac_skill_version`、`ac_skill_publication_attempt`；Version 与 Attempt 是不同对象 |
| Local Skill 安全观察身份与上传历史 | 单表 `ac_local_skill_security_observation` 保存 `tc:<uuid>`、上传顺序、快照、扫描和同步状态；Local 上传不读写 `ac_skill.skill_uuid`，扫描表中的删除墓碑区分后续新身份，协作日志不承担上传审计 |
| 异步市场引用 | `community/core/models/skill_center_reference.py` 的 batch/item 两张表 |
| Bot 生效身份 | `ac_bot_skill_installation`、`ac_bot_mcp_installation`；行存在表示 active，不能当作“安装过但停用”的历史记录 |
| Bot MCP 显式覆盖 | `ac_bot_mcp_config`；按 Bot/MCP 独立保存显式连接配置，缺失字段继续继承 user config / Center default；配置存在不表示有效供应 |
| Set、成员和 Default exclusion | 组织/规则事实，由 UoW 物化到 Installation；不是第二套有效态读取算法 |
| Runtime 文件、软链、MCP 配置 | 设备投影结果，不是 DB Desired State；存储内容存在也不等于 Skill 已激活 |

Bot 入口继续兼容 `owner_id + bot_id`，并保持 Repository 的 tenant/env 过滤；旧 `owner_id` 可匹配 Bot 的稳定 entity 或当前 Owner。Bot 解析完成后，Installation、Set、MCP config 及 Skills Pool 等纯 Bot 资源统一用 `entity_id + bot_id` 读写，即使物理列仍命名为 `owner_id`。授权和协作审计仍使用当前 Owner 与 actor。`bot_id=default` 在不同 Owner 下可重复，不能退化为裸 id 查询；actor/user_id 是调用者，不能替代资源地址。旧表仍使用 `bolt_id` 字段时按现有映射处理。

## 3. Bot 有效态：统一 Reader / Writer

修改激活、成员、默认项时，先读 `services/skill_set_management_service.py`、`services/_skill_set_membership_commands.py`（成员批量变更与 Default 排除/恢复路由）、`services/direct_activation_service.py`、`community/core/repository/implementations/skill_center/capability_desired_state.py` 和其 `tables/` 子包。

- `CapabilityDesiredStateRepository` 是 Set state、membership、Default exclusion 与 Skill/MCP Installation 的事务写入入口；表级 SQL owner 使用同一个事务 Session。
- 普通 Set 新建默认 `is_active=True`。active Set 增删成员同步维护 Installation；inactive Set 编辑不要求 Runtime 投影。
- Bot MCP 配置按稳定 entity 寻址；旧 scoped owner-key 只在当前 Bot 可唯一归属时兼容读取，canonical 整值（含空对象）优先，读不迁移。replace/clear/卸载/父级清理/删除同事务消费安全别名，防止复活；未来 owner handoff 在切换前归并，未知过去 owner 孤立行不猜恢复。
- Bot MCP override 独立于 SkillSet 生命周期：普通集增删 MCP、启停、删除、Default exclusion、Installation 对账及能力 restore 均保留当前配置；暂时无有效供应不是孤儿清理依据。Direct MCP 显式卸载、明确配置操作与 Bot 删除仍可清配置。重新供应读取当前值；能力补偿只恢复能力事实，不回写配置快照。
- Manifest bulk Set 替换把提交前后受影响的 MCP 同时作为 claim/release 候选，Runtime Projector 按提交后有效供应保护仍有来源的配置，并删除已退出的设备配置；它不删除 Bot override。Manifest 后续 MCP Replace 清除仅剩 override 时，updated code 同样作为 release 候选；仍由 Skill 依赖供应的 code 只刷新继承配置。
- 普通 Default 恢复仅在实际成员或当前 policy 重新供应时检查 Direct/普通集占用；冲突保留 exclusion，过期 exclusion 清理不抢占现有供应。MCP 恢复命令必须显式接收调用方解析的当前 platform policy。
- Manifest Apply 的 Default、普通 Set 和 Direct MCP 安装检查目录、配置与投递资格，不以个人调用权限阻断；确认下发后才可按可信用户身份提示明确缺权。Dry-run 与平台托管 TeClaw 首次创建不查询个人权限。非 Manifest 入口保留各自的权限检查，实际调用仍由网关或服务端鉴权。
- `services/bot_capability_state_reader.py` 在读有效态前同步 Installation，然后只从 Installation 读取有效身份。Center 资产在返回前由 `SkillVersionResolver` 解析到精确 PUBLISHED Version。
- Reader 的 `InstallationReadConfig` 从 `ac_common_config` 按规范化环境读取 `business_code=skill_installation`、`param_code=default_sync_only`。每个环境有独立记录，缺失、禁用、读取失败或非布尔值均 fail-safe 为 `false`（完整同步）；该值在每次 Effective Read 动态读取，因此验收某环境完整 backfill 后可将其单独设为 `true`，也可仅通过 DB 立即回退。旧 YAML 和 `SC_INSTALLATION_DEFAULT_SYNC_ONLY` 环境变量均不生效。该模式仍同步 Default/exclusion，不等于完全取消 DB 补齐。运维 backfill 和新 Bot 的 `initialize_installations` 始终完整执行，不受此读侧配置影响。
- 普通 Asset、Draft、Version 查询不应为方便而触发 Bot flush。需要回答“Bot 当前应有哪些有效能力”时才使用 Reader。
- `policies/capability_ownership.py` 统一判定：普通 Set 成员（含 inactive Set）与未排除的适用 Default 成员由 Set 控制；Direct-active 能力加入 Set 前先停用；同一 Bot 下只能属于一个有效 Set 来源。已排除的 Default Skill/MCP 可按原有权限和资产归属显式 Direct 控制或加入同一 Bot 的普通 Set。`RESOURCE_DIRECT_ACTIVE` 优先于另一个 Set 冲突。
- Default 原始成员引用在 exclusion 后保留；恢复 Default 走 un-exclude，并检查当前 Direct/普通集占用。显式 Direct 安装保留 exclusion，Reader/flush 必须保留 Direct；移除 Direct Installation 也不恢复历史 Default 来源。
- Apply 写前的 Set 供应守卫在 UUID 解析前按 Default 原始成员 ID 过滤 exclusion；不能从解析后的实际资产 ID 集合中减去历史 raw ID，否则会误拒绝已排除成员的 Direct 重试。
- Apply 普通集加入及 Default 恢复的占用守卫也按成员稳定身份核对：先过滤 Default 的原始排除键，Center 引用比较 UUID，仅无 UUID 的成员比较 raw ID；不得把其他 Center 成员的历史 raw 别名算作目标资产占用。
- Apply 普通集替换的无变化判断也按稳定成员身份比较：Center 使用 UUID，非 Center 使用 raw ID；历史 raw ID 碰撞不得阻止真实替换，相同 UUID 的历史 raw 别名不得触发重复重写。
- 普通 Direct Skill 激活/停用同样先匹配真实成员身份，再逐个锁定其原始 exclusion 键；同一 Default 中任一匹配引用未排除时仍受 Set 控制，其他资产的 raw ID 排除不得释放目标资产。资产或稳定身份缺失时保留原有保守 raw-ID 守卫。
- Apply 的 Direct claim 命令（`claim_apply_skill` / `remove_apply_skill` / `claim_apply_mcp` / `remove_apply_mcp`，实现于 `repository/implementations/skill_center/apply_claim_commands.py`）属于 apply 引擎，服务所有编译器产出的期望态（Bot Config Manifest 与 Genome 修订），不再以 Manifest 命名；审计 action 字符串（`skill_manifest_direct_claim` 等）为保持历史可查而不改。`claim_apply_skill` 的目标可以是本 Bot 的 `local://` 包，也可以是共享的 `center://` 或 `git://` 资产（Genome 修订按名称引用 Center Skill、按路径引用 Repo Skill）；共享资产的使用权限由调用方 `DirectActivationService._resolve_skill` 先行校验，资产本身被直接认领，绝不复制为 Bot 自有内容。按名称/路径查找可用资产由 `SkillQueryService` 实现的 `core/ports/shared_skill_port.py::SharedSkillPort` 回答（沿用 `resolve_skill` 的可见性规则；无匹配或同名多个 Center 资产时拒绝，不猜测，也不触发市场导入）。Direct claim/remove 只管理 Direct 供应，不拆除 Set 成员关系或写 Default 排除项，并在事务内拒绝 Set 供给的条目（`SkillSetControlPlaneConflictError`，`APPLY_SET_SUPPLIED`）。共用 Apply 由单个 capabilities Materialiser 统一解析、规划及按序写入 Direct、普通集/Default 和 MCP；来源冲突只中止能力组，其他类别仍执行，不再由 Orchestrator 做全 Apply Set 冲突拒绝。
- Engine/template 的代码型 Default MCP 是显式例外：`policies/platform_default_mcp.py` 管理政策事实，不能将它误认为都存在于 `ac_skill_set_mcp`。有效 MCP 还需合并政策默认项（应用 exclusion）及 active Skill dependencies；沿用 `collect_bot_active_mcps` 的统一入口。Direct 命令接收完整 policy codes，在事务内按实际适用 Default exclusion 判断占用；已排除的 policy MCP 可显式安装和管理。
- `SkillSetManagementService.list_resources()` 对 Default Set 只以当前 AgentPassport 的同一次快照补全已有 MCP 投影的 `name`/`description`，并同时读取 CLI；它不得以 Passport 增删成员、绕过 exclusion，或覆盖普通 Set 写入时固化的 MCP Center 展示快照。Passport 查询失败时保留 MCP 投影并返回空 CLI。
- 普通技能集添加 MCP 时，Service 严格解析 Engine/template 默认 codes；UoW 在事务内核对同一 owner、Bot、Default Set、MCP code 的排除记录。代码型默认项或 Default 显式成员已被排除时允许加入普通 Set，并保留排除；未排除的代码型默认项仍返回 `RESOURCE_MANAGED_BY_PLATFORM_POLICY`，未排除的显式成员仍按 Set 占用拒绝。Direct 安装/停用同样按实际适用 Default exclusions 判断占用。取消排除时若普通 Set 已持有该 MCP，返回 `RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET`；重复排除不得清除 active 普通 Set 的 Installation 或 Bot MCP 配置。添加与取消排除按精确排除记录先锁后核对，避免并发恢复两种来源。
- 普通技能集添加远程 MCP 时，Service 在 UoW 写入前以用户有效 `endpoint_env`、transport 偏好和目标 engine 的同一端点选择规则验证 MCP Center detail；普通增添、Default 恢复和 Apply 批量命令均按重新授权的 Bot 当前 Owner 读取用户默认，按稳定 entity 读取并合并已有 Bot override，且不修改配置；没有安全可投递端点时返回 `MCP_NO_COMPATIBLE_SECURE_ENDPOINT`，不得先写 Installation 再依赖 Runtime 投影报错。Runtime compose 仍使用同一选择规则，负责处理元数据在添加后变化或其他写入路径。

Apply 的批量集合命令由 `services/skill_set_apply_service.py` 经正式管理服务暴露，
`repository/implementations/skill_center/apply_skill_set_commands.py` 在单个事务内按名称
替换普通集、成员、计划的 Default exclusion 键及 Installation，并保留 Bot override。
删除仅覆盖计划名称，执行时重新解析当前同 scope 的集合；事务内守卫先检查当前来源，
不借删除遗漏集合转移归属。`default` 为保留名，普通管理 create/rename 拒绝使用。
`read_apply_snapshot` 只读原始成员、适用 exclusions/policy、Installation 与资产依赖，
不执行 flush；缺失或不可解析的资产元数据保留可诊断状态。Local 清理使用所有持久
成员引用（含 inactive、非当前 engine 和 excluded Default），实际删除仍由原守卫复核。
本批量事务在同一事务内先获取稳定 entity 对应的 Bot 能力栅栏，与普通 Skill 成员、激活及 Direct Skill 写入共享该行锁；保留 Apply 互斥。该栅栏不覆盖全部 MCP 命令、全局 Default 模板修改或提交后的 Runtime 投影，不增加 CAS 或唯一索引。
批量 Set 事务的旧供应使用解析后的真实资产 ID，不能将历史 raw 成员别名并入供应。
不可用成员的遗留安装清理仅使用已记录且属于本次适用 active Set 的来源；Direct、
其他 Set 与来源未知的安装不得因 raw 别名被撤销。显式 active 普通集及 Default
重复 Apply 仍进入既有投影流程，业务事实未变时保留 `unchanged`，并返回实际投影警告。
Apply Direct claim 的正常结果通过既有 mutation details 返回事务内计算的 outcome；
聚合 writer 使用此确认值，不复制计划 action。仅归并等价 MCP 配置别名可产生
changed=true、outcome=unchanged；Local 内容上传使用真实 operation 合并 created/updated。

`services/_mutation_flow.py::MutationProjectionFlow` 先提交 DB，再尽力投影；Runtime 不可达、PENDING、DEGRADED 不补偿回滚已提交的 Installation。DB/权限/领域校验失败仍返回失败。响应中的 `runtime_projection` 由 `runtime_projection_contract.py` 定义，不能把接口成功解释成全部设备文件已收敛。

命令通过 `ProjectionScope` 表达变化范围；Skill claim/release 携带 MCP dependency candidates，由投影端结合完整有效集合过滤。不要把每次操作都扩大为 `everything()`。启动恢复等确实需要完整重投影的入口可使用它。

普通 SkillSet 启停从事务内已解析的直接 MCP 成员和 Skill dependencies 构造保守候选集；状态确实变化且候选集为空时仅投影 Skill。启用时依赖 MCP 也作为 `claimed_mcp` 先交付配置；停用只撤销可调用范围，不物理删除设备配置。依赖未知时启用失败、停用保守投影 MCP；重复启停仍完整重投影以便重试收敛。详见 `src/backend/specs/2026-09-28-skillset-mcp-projection-scope/spec.md`。

一次 MCP 投影通过 Reader `active_capabilities` 同步一次 Installation，返回精确 Skill 与 installed MCP 的 `BotCapabilitySnapshot`，供 Skill Plan 和唯一 Effective MCP collector 共用。快照不包括 Policy MCP、不保证跨表事务快照隔离，不能跨变更、重试或请求缓存；Skill-only 仍使用独立 Skill 读取。Default/exclusion 与完整回刷模式均保留。MCP 配置、移除和完整白名单下发在同一次 `project_mcps` 内复用一个解析后的 `DeviceSync`；不改变下发顺序、失败处理、POST-conflict-update 或 Passport 语义。

Manifest MCP 条目省略 `config` 与空对象均清除 Bot override，非空对象完整替换。
Genome 无 override 的完整快照同样清除。单独 Set/Default 事务保留 override；
同次 Apply 的后续 Direct MCP Replace 按更新后的供应清理非 Set 暂存配置，
保护仍有效的 Set/Default。派生依赖保留 MCP 能力时，受管 override 仍可清除。
配置表读取用 stable entity，权限和用户默认配置仍用真实 Owner。

Apply snapshot 包括 Bot Local 资产的全部持久 Set ID 引用映射；计划可区分本次
普通集 Replace 释放的引用与 Default、inactive 保留目标及其它 engine/scope 的引用。
实际清理在所有控制面步骤成功后再次只读检查原始引用、安装及归属，并沿原删除守卫。
批量事务的 `default_changed` / `default_removed` 是实际 SQL 操作及 Default 安装修复
的私有确认摘要，不能用计划或事务外前后读取差值代替；异常仍沿原保守失败合同。
批量 Set 命令与 Direct 命令一样捕获 Repository 提交回执：实际发生变更后，
审计或 Runtime 恢复记录等后置步骤失败时抛出 `ApplyDesiredStateCommittedError`，
使 Apply 报告已确认的部分写入；无变更或提交前失败不得使用该标记。

## 4. Local、Repo、Center 的内容身份

- `local://...`：Bot-owned 可变内容，由 Local upload/delete 服务及文件适配器管理；上传协议保留 raw ZIP，同时提供 multipart `files + file_paths` 文件夹上传。GET Bot Skills 的 `source=LOCAL` 仅列出该 Bot 上传资产，`active` 再筛选 Desired State；省略 source 保留完整可达资产列表。
- Local、Draft 和 Center 完整包只以唯一包根 `SKILL.md`（或单层 transport wrapper 内的直属 manifest）确定身份；根 manifest 明确时，嵌套的 `capability/.../SKILL.md` 等文档按普通内容逐字保留，不独立安装，也不改写引用。无唯一包根、并列 Skill 或根 manifest 大小写冲突继续拒绝。Local 保留历史大小写和 YAML 兼容，Draft/Center 根 manifest 仍须使用 `SKILL.md` 和 YAML frontmatter。Engine package apply 已按唯一根 manifest 校验，仍需验证真实文件保留。
- Git 来源 Draft 的选定根目录是完整包边界，快照包含其所有嵌套目录（含嵌套 `SKILL.md`），不包含根目录之外的并列 Skill；发布前应检查选定目录中的所有内容。
- Local 包地址由 `factories.py` 统一解析：Pool 先使用既有状态与路径，Legacy 通过 `LocalSkillStorageResolver` 选择上传根。共享仓库同步源仍归 `SkillRepoSyncPlugin`；公共上传业务消费解析结果，部署适配由 DI 选择。创建、重开和清理保持同一 locator 语义；AICoding Legacy 可将同 Bot、同 Skill 的历史 Claude Code Host/NAS 或 Engine-view locator 解析到当前 Runtime Package Location；OpenClaw Legacy 也接受固定的 `/home/admin/.openclaw/workspace/skills/skills-local/<skill_name>` 历史 Engine-view locator，并将其映射到已授权 Bot 的当前 canonical Local 包地址。两者均只兼容读取记录中的旧 locator，`git_path` 不改写；设备操作仍绑定当前 Bot。Pool、Teclaw、其他 Engine、跨 Bot/Skill 及任意目录前缀继续在写入前拒绝。包根是目录，存在性判定必须使用 `list_dir`，不得用 `read_file` 读取目录进行探测。合同测试见 `tests/community/contracts/test_local_skill_storage.py`（相对 `apps/backend/`）。
- 已有设备 Bot 的 Manifest Apply 启用 `manifest_apply.defer_capability_projection` 时，Local 包先完成全部校验并按资产去重。在一个 Bot 编辑租约内发布不同目标，首个失败后停止派发、收齐在途结果并跳过后续能力写入。手工上传和删除沿用同一编辑守卫。Legacy Bot 使用进程内互斥，参与 Pool 布局的 Bot 沿用既有分布式编辑锁。布局前滚使用既有迁移 claim。设备须明确声明 `skills.local_package.parallel_targets.v1` 才可使用配置 `manifest_apply.local_skill_parallelism`（1 到 4，默认 1）。旧逐文件、未声明能力和 TeClaw 设备串行。OpenClaw 包替换成功提交后加入本次技能域投递。TeClaw 包内容随上传生效。
- Local 上传或替换的四条成功路径统一在 `LocalSkillUploadService` 持有 edit guard 时，把本次校验的 canonical ZIP 交给 `LocalSkillSecurityUploadHook`。公共部署默认 Noop；仅显式启用的企业装配使用真实观察服务，先保存不可变快照，再绑定 `tc:<uuid>` 身份、冻结本次名称与描述、登记独立观察记录，并为扫描和资产同步分别入队。该后置链路故障需记录可定位证据和可补报状态，不能把已成功的同步上传改判为失败；后台任务不得从可变 Runtime 目录重建旧包。当前观察结果不拦截 Skill 使用。
- 观察交接有期限；超时后释放 edit guard、记录上传 ID/摘要/精确快照 locator 和 handoff-failure 事实。晚返线程受取消栅栏约束，不能把旧包选为当前。补报必须先读回原快照并核对摘要；数据库不可用时至少输出含阶段与归属的结构化日志。完整原包不可得时不能冒称可补扫。
- `HANDOFF_TIMEOUT` 中已有完整冻结元数据和持久上传顺序的记录也可恢复：慢写入的快照暂未出现时继续等待，出现后才读回核对摘要并补建观察；若观察记录已写入、只是超时清除了当前与同步目标指针，补报要在同一上传顺序栅栏下恢复这些指针和 handoff 阶段。旧上传仍不能覆盖更新包，不能仅凭超时后的短暂 `NOT_FOUND` 把它判为永久缺包。
- 后台恢复从持久安全记录枚举环境内所有租户，再逐租户执行观察/同步分页恢复，不依赖请求外默认租户；发现查询使用环境和状态前缀索引。预约交接时即冻结名称、描述、创建人、摘要和精确快照定位；超过交接期限的 `PENDING`、写入/读回结果不确定的 `SNAPSHOT_UNCERTAIN` 与已验证的 `IDENTITY_FAILED` 均须重新读回原快照并核对摘要后才能补建观察。未验证的 `PENDING` 或 `SNAPSHOT_UNCERTAIN` 即使 OSS 暂时返回 `NOT_FOUND` 也继续恢复轮询，因为超时的 put 线程可能晚返；曾验证存在的包再缺失、或读回内容摘要不匹配才标记终态。旧包不能覆盖较新的当前观察。不可恢复的制品失败要终止元数据同步重排。四条正式上传成功分支的持久审计日志自增 ID 是安全交接顺序，未预约故障也携带这个顺序，不能用晚插入的安全表 ID 覆盖较新上传。内部顺序不进入公开上传响应。
- Local 内容替换、删除与 Skills Pool 文件迁移通过其 edit guard 协调。声明 `skills.local_package.apply.v1` 的标准 Engine 以及全量切流的 Teclaw 接收 canonical ZIP 并在运行时完成 staging、exact replace、rollback 和 cleanup；Backend 只传 `skill_name + LEGACY|POOL`，校验返回 digest 后写 DB。旧标准 Engine 在写前 capability 明确缺失时继续走 Legacy Adapter；新请求发出后任何不确定结果都禁止回落旧协议。Replace 逐字保留既有 `git_path`，Engine `target_path` 只作诊断。运行时成功后的 DB 失败不反向删除文件，重试同一完整包收敛。删除则在权限、引用和就绪检查后，先委托运行时以一次包级操作删除完整内容根，再删除 Backend 元数据，不再由 Backend 执行文件枚举、quarantine、逐文件删除或恢复。运行时删除只有成功才允许进入元数据删除；两者不属于同一事务。该 guard 的用途与普通 Set/Direct 命令不同；不能把 `_mutation_flow.py` 的无 Runtime 补偿规则推广到其他文件写入。
- `git://...`：Repo 内容定位；`services/git_sync.py::GitSyncService` 管理 bootstrap、周期同步、DB/缓存、OSS 散目录及下载包。Backend 启动只注册周期任务，不以远程 Git/OSS 对账作为就绪条件；首次自动对账等待完整同步周期并叠加既有 jitter。同步周期必须为正数、jitter 不能为负，无效环境配置在构造期 fail-fast。`sync_bootstrap()` 继续供显式手动同步及周期同步发现本地 bare repo 缺失时自愈；bootstrap clone 不设置进程级全局超时，Git 明确失败后仍进入既有 OSS fallback。发布的 Singlebox 默认配置不提供远程 Repo URL，是启动期本地 seed 的明确例外：只从已有的 host-side `~/aiworkbench/skills-repo` 初始化 SQLite 和 MarketCache，本地目录不存在时记录缺失并继续启动。显式运行时 overlay 配置 URL 时同样按周期对账，不在启动期 clone。改 Git 供给时同时核对 `repository_catalog_service.py` 和实际消费端，避免只验证 DB。
- `center://<skill_code>`：SC 外部定位。`skill_code` 可为普通字符串，不要求 UUID，也不等于运行时名称。
- `ac_skill.skill_uuid`：TeamClaw 内部稳定身份。Space 自建 Skill 发布时使用该 UUID 作为 SC code；Public 导入由 `public_center_identity.py` 基于 tenant/env/code 确定性派生内部 UUID。复用资产按来源身份，不能按名称复用 Local/Repo。
- `ac_skill.name`：运行时名称，允许与 SC code 不同。Canonical 内容按内部 UUID + 精确 `sc_version_number` 寻址，不使用 name、latest/current 目录。
- `SkillAssetKind.CENTER` 是 Center 消费分类；Space 管理权限仍需真实 Space Binding/Grant，不能从该分类推出“属于团队空间”。

## 5. Space Draft、授权与发布

修改创建/编辑时，读 `services/space_skill_application_service.py`、`draft_content.py`、`services/draft_content_store.py`、`community/core/repository/implementations/skill_center/space_skill_draft.py`。

- POST Space Skill 文件夹创建成功即持久化 V1 Draft，不是临时上传预览。Git 创建记录 branch/commit/subdir，刷新使用正式 source plugin。
- Draft 内容是不可变 revision ZIP；`ac_skill.zip_url` 保存 `draft://<uuid>/v<target_version>/<revision_id>` locator，`expected_revision_id` 做 CAS。每次编辑先写新 OSS revision，再事务切换 DB 指针；失败或被并发抢先后清理未采用 revision，旧 revision 清理是 best-effort。
- Draft 默认存储前缀来自 `DraftContentStoreConfig`，位于 `skills-upload/space-drafts`；具体 bucket/provider 由 DI 配置。活动 Draft 不靠临时 URL 的 TTL 保存。
- `ac_skill.package_url` 用于发布 staged package；Attempt 的 `frozen_draft_locator` 固定本次内容，不能用可变 Draft 替换进行中的发布输入。
- Grant 的 Owner/Manager 与 Space Membership 分别校验。编辑租约无 TTL/renew；Team 写入校验 holder/fencing token，修订冲突由 revision CAS 处理。发布入口由 Repository 在事务中协调租约和冻结，不能凭旧讨论给 Router 增加未实现的 token 参数。
- 发布成功后清除当前 Draft；升级从精确 Published Version 创建后继 Draft。`published_version_draft.py` 优先读取 Canonical Store，缺失时按 SC 精确版本恢复。
- 删除 Draft 使用现有 Repository 分支及 `deleted_scope`：Version、Publication Attempt（含 FAILED）、成员/Installation 或编辑工单存在时只清除 Draft。没有这些事实时删除 Skill 及其自身关联。放弃首发 Draft 后，普通空间列表排除没有 Draft、已发布 Version、活跃 Attempt 或下线记录的 Skill，保留直接查询和发布历史。FROZEN Draft 不能删除。不要绕开检查直接删 `ac_skill`。
- Editor Request 创建 `SKILL_COLLABORATOR` Work Order；`skill_collaborator_approval_handler.py` 在人工审批时重新验证并写 Manager Grant。直接添加 Manager 不创建工单。按 Skill 的 `editor-approval-policy` 允许有效 Team Space 成员读取，仅当前 Skill Owner 可修改，默认关闭；非成员、个人空间和已下线 Skill 拒绝。申请入口先由 Skill Repository 校验申请人与绑定，关闭时沿用人工待办，开启时在内部调用 WorkOrder AUTO（`approver_user_ids=[]`、`recipient_user_ids=[applicant_user_id]`；无人工审批人、仅申请人收结果）。AUTO 创建事务先调用 Skill-owned `admit_auto_skill_editor_request(session, ...)`：锁定绑定并复核资格、开关、已有 Grant 及 `PENDING/PROCESSING` 工单，成功后才插入工单；前置 `inspect_editor_request` 不跨事务持锁。完成事务再调用 `apply_auto_skill_editor_request(session, work_order_id, env)`：复核未下线 Skill、团队成员及绑定开关，仅写 Manager Grant；工单终态与申请人通知由 WorkOrder 在同一事务内完成。公开通用 events 路由允许 AUTO，但仍拒绝 Skill APPROVAL（MANUAL/AUTO）；Skill 申请必须走专用入口。

发布链路读 `services/space_skill_publication_service.py`、`services/space_skill_publication_task.py`、`publication_contract.py` 及 Publication Repository：

```text
创建/重放 Attempt → PREPARING → SC_SUBMITTING → WAITING_SC
                                            → MATERIALIZING → SUCCEEDED
                     已知失败 → FAILED；外部结果不确定 → RESULT_UNKNOWN
```

`recovery.state/kind` 决定是否自动重试或允许恢复；使用同一 Attempt 的 retry API，不把不确定的 SC 提交当成安全重发。Center 受理之后继续轮询发布结果。安全检查失败映射为 `SC_SECURITY_CHECK_FAILED`，公开响应使用固定提示；普通列表为当前可编辑 Draft revision 提供 `draft_publication_error_code`。Canonical 精确版本可读并持久化 PUBLISHED 后才完成发布。Track Latest 的异步投影不阻塞这一步成功。

DB 冻结/Attempt 创建与 `TaskQueueService.enqueue()` 当前不是一个跨模块事务。保留现有幂等重放和 ensure-task 恢复语义，不声称已具有 transactional outbox 或全局串行锁。

## 6. Center 物化、异步引用、巡检

`services/skill_version_materializer.py` 是 Public/Team SC 精确下载的统一物化入口。它核对 exact code/version、下载 SHA-256、包结构，调用 `validate_skill_center_exact_zip`，写并验证 Canonical Store，然后发布 Version。

Manifest Direct 与 Set 来源共用 `skill_reference_contract.py` 的窄 Service API；
UUID 只解析当前 scope 的已准备资产，公开 code 优先使用实际存储 UUID 和最新
PUBLISHED Version。首次公开引用通过 Materializer 的 `preview_exact` 只读校验
exact 包；实际下载字节数留在私有内容值，供整次 Apply 预算计费。真实 write
使用同一已验证内容，经 `prepare_public_reference` 发布并确保 Track Latest。
首次准备的 Ready 复用/名称依赖复核/其他准备中版本拒绝，与版本分配处于同一个
已有 Skill 锁事务；该守卫只覆盖 Apply，不重定义异步 Reference/Sync 的合同。

SC 下载物化不调用本地 Scanner。MCP 信息来自精确下载响应的 `mcp_services`，持久化在 `ac_skill_version.metadata_json.mcp_dependencies`；不要只更新主 Skill 字段。Local/Repo 自有扫描链路仍按各自合同执行。外部 MCP 字段的 null/缺失兼容由 Gateway adapter 归一化；修改时检查 adapter 和 conformance tests。

已发布版本详情与列表输出 MCP server code 字符串列表；读取历史字符串或含 `code` / `server_code` 的对象依赖时复用 `mcp_dependency_codes`，保持顺序及重复，不能静默丢弃不认识的依赖。

`canonical_center_store.py` 定义精确版本 Store contract，`services/canonical_center_store.py` 提供实现；文件型 Runtime 和 Teclaw 消费同一版本内容，物理交付不同。

SC Public 引用已是持久异步批量 Operation：

1. POST 接收 `skill_codes` + Idempotency-Key，保存 batch/items，确保后台任务，返回 Accepted。
2. Worker 冻结每项外部 exact version，幂等创建/复用资产与 Version，物化 Store。
3. Ready 后调用正式 `SkillSetManagementService.add_skills`，重新验证当前权限、Set 状态和 Offline；物化成功不代表加入 Set 一定成功。
4. GET collection/detail 查询进度和逐项错误；允许部分成功。Membership 失败保留已物化的共享资产。

状态以 `reference_contract.py` 为准：QUEUED、RESOLVING_VERSION、MATERIALIZING、ADDING_TO_SKILL_SET、PROJECTING_RUNTIME、COMPLETED、FAILED。不要恢复旧的同步批量设计，也不要把 COMPLETED 自动解释为 Runtime 完全收敛。

成员写入成功且 Runtime 要求重启时，引用项以 `COMPLETED` 结束，独立保存
`runtime_notice_code=CENTER_RUNTIME_RESTART_REQUIRED`，失败字段保持为 `null`。GET collection/detail
通过 `runtime_projection` 返回该 `PENDING` 通知。Worker 重试遇到已处于 `PROJECTING_RUNTIME` 的项时，
通过 `add_skills(reconcile_existing=True)` 重新投影，即使成员已提交也按本次结果保存终态和通知。

`SkillCenterSyncService` 只巡检已物化的 Public 资产，排除 Space-bound 等不适用项；周期和手动同步复用服务。Lifecycle 启动只注册 periodic loop，首次自动巡检等待完整周期，不执行启动扫描。旧的 `SkillScanService` Center daily scheduler 已删除；它只保留独立的 Git archive 安全扫描。手动 OpenAPI `/openapi/v1/bots/market/skill-center/sync` 与 Legacy `/api/v1/skill-center/bootstrap` 仍是立即对账入口。配置/周期读取 `di/modules/skill_center_group4_module.py` 和服务构造参数，文档不固定部署值。新版本走同一 Materializer 与 Track Latest，不全量导入 SC 市场。

## 7. Runtime、Track Latest 与 Service Artifact

修改投影时依次读 `services/bot_runtime_projector.py`、`runtime_resolver.py`、`services/runtime_projections/{per_domain,whole_artifact,registry}.py`。Reader 负责 DB 有效态，Resolver 负责计算，Projector/策略负责设备副作用；flush 本身没有设备 I/O。

`services/runtime_projections/skill_runtime_delivery.py` 是文件型 Engine 的日常 Skill 交付边界：它接收已解析的 `ResolvedSkillPlan + retired_mappings`，内部统一维护 Legacy DeviceSync 与 Pool/Repo/Center Mapping 的布局分流、协议编排和 Skill 结果解释。`PerDomainRuntimeProjection` 只保留 Skill/MCP scope、异常隔离和结果组合；Pool cutover/rollback/recovery 仍直接消费 `SkillsPoolRuntimeProtocol`，Teclaw 仍走 Whole Artifact。

日常逻辑映射回退时，只有当前或待移除映射含 Center 且探针未声明 v3，才评估
`CENTER_RUNTIME_RESTART_REQUIRED`。探针明确返回 `center_mount.restart_required=true` 时返回 `PENDING`。
若缺少 `center_mount`，旧实例兼容分支还要求 OpenClaw 映射端点返回标准路由 404、布局为
`READY` 且为 v2，并在同一设备绑定上确认版本 `0.1.153`。该分支要求 personal Bot 使用 ARCA 或带
设备亲和性的 BaaS，绑定须已通过产品重启验证且列入 `CENTER_SKILL_VERIFIED_RESTART_BINDINGS`，
默认名单为空。`restart_required=false`、证据不足及 Local/Repo-only 继续按原有投影合同处理。

`services/track_latest.py` 把 Version 发布转成 fanout 和逐 Bot reconcile 任务。候选 Bot 查询兼容尚未物化的历史 Set；最终有效态仍经 Reader。MCP 变化使用 claimed/released delta；投影 PENDING 可重试，DEGRADED 依当前任务语义记录后继续。Published Service Bot 的历史 Artifact 不跟随 latest。

`services/skill_symlink_listener.py` 处理设备激活和重投影事件；通过正式 Projector 恢复当前 Desired State。既有兼容 fallback 不是新增业务写入入口。

Desktop Skill Recovery 使用 Bot 级持久任务，但明确设备离线不是当前任务可修复的故障：`ACTIVE/PENDING` 可运行，`OFFLINE` 等待重连事件，`FAILED/RELEASING/RELEASED` 与未知状态停止。BaaS 仅按可信非 2xx JSON 的精确 `detail.error=NO_ACTIVE_DEVICES` 产生结构化离线错误；Runtime 返回 `DESKTOP_DEVICE_OFFLINE / PENDING / retryable=true`，其中 `retryable` 表示未来再次投影可能恢复，不授权当前任务高频重试。当前任务结束并释放 live key，健康扫描实际提交 `OFFLINE -> ACTIVE` 后发布 `RuntimeProjectionRequestedEvent` 立即唤醒。恢复只由 Runtime Ready 事件与 Desired State 变化触发，不运行周期性全量 Sweeper。timeout/5xx 继续故障退避，Center 正常下载仍按五秒进度跟进；单 Task 总 deadline 为十分钟。

Service Bot 的边界在 `community/core/service_bot/services/`：

- `publish_flow/build_stage.py` 与 `deploy/artifact_build_request.py`：文件型 Producer 使用本次 Runtime layout observation。
- `deploy/service_skills_manifest.py`、`deploy/arca_snapshot_producer.py`、`bot_build_service.py`：按产物实际交付记录精确 Center 引用，排除共享仓库内容并验证 Artifact。同名且自包含的普通技能目录随文件型产物交付；历史重启、扩缩容和回滚消费冻结的 Artifact。
- `deploy/managed_composer.py`：`shared_corpora` 是 Snapshot 排除/历史声明，物理 Repo/Center mount 由镜像/启动脚本负责。
- Teclaw 走 Whole Artifact/StoreRef；核对 `runtime_projections/whole_artifact.py` 及对应 composer，不能把文件型路径 probe 强加给它。

Engine 拥有物理布局。Backend 通过 `community/core/skills_pool/` 的版本化合同、layout participation 和 Runtime probe 交付逻辑映射；既有路径兼容由 `path_factory.py`、factories/dispatcher 管理。新增引擎路径不得散落进 Router。Legacy/Pool 与 Center 来源正交；Center 不是切 Pool 的理由。

Runtime probe 的 `READY` 通常必须携带迁移 `preparation_id`。OpenClaw 统一稳态 marker 可以省略或保留历史 migration identity：响应必须同时证明 `activation_state=active`，且 checks 中 `active_marker_valid`、`active_root_valid`、`pool_local_valid`、`legacy_storage_entries_absent` 全为 true；省略时 `preparation_id=None`，保留时透传历史 `preparation_id`。`finalizing` 仍走严格迁移 probe，DB phase/generation 决定未完成迁移的 reconcile；只带 preparation/generation 之一的 partial identity 必须 fail closed，不能降级为 steady 或 `NOT_CAPABLE`。合同测试见 `tests/community/core/skill_center/test_runtime_layout_probe.py` 及 Engine OpenClaw layout-probe tests。

排查 OpenClaw 或 AICoding Legacy 服务 Bot 的 Center Skill 产物构建时，参见 [服务构建探测](../skills_pool/README.md#服务构建探测)。

完整内容库与 active 发现入口分离。逐 Skill 入口可以指向 Repo/Local/Center，不能新增指向整库的 active 桥。受管链接、用户实体目录、悬空链接的降级处理以 Runtime mapping/apply contract 为准；操作结果应保留具体问题项。

### 7.1 Engine 目录与 Legacy/Pool 对照

排查软链、Local 文件操作、Pool 迁移、Service Artifact 排除目录时，必须核对本表与实际 Runtime probe。表格是上述基线的默认路径速查，不是另一套路径配置；权威实现为 `src/engine/src/engine/community/core/skills/layout_planner.py` 的 descriptor/resolver。Backend 现有兼容镜像位于 `community/core/workspace/skill_layout.py`，修改布局时两端及合同测试必须一致。

下表路径均相对 Runtime home（默认 `/home/admin`）；例如 `.hermes/skills` 的完整默认路径为 `/home/admin/.hermes/skills`。Local/Repo/Center 列是内容库根目录，不是激活入口。

| 实际文件型 Engine | layout | active root | Local root | Repo root | Center root |
| --- | --- | --- | --- | --- | --- |
| OpenClaw | Legacy | `.openclaw/workspace/skills` | `.openclaw/workspace/skills/skills-local` | `.openclaw/workspace/skills/skills-repo` | `.openclaw/workspace/skills-pool/skill-center` |
| OpenClaw | Pool | `.openclaw/workspace/skills` | `.openclaw/workspace/skills-pool/skills-local` | `.openclaw/workspace/skills-pool/skills-repo` | `.openclaw/workspace/skills-pool/skill-center` |
| Claude Code | Legacy | `.claude/skills` | `.claude_code/workspace/skills/skills-local` | `.claude_code/skills-repo` | `.claude_code/workspace/skills-pool/skill-center` |
| Claude Code | Pool | `.claude/skills` | `.claude_code/workspace/skills-pool/skills-local` | `.claude_code/workspace/skills-pool/skills-repo` | `.claude_code/workspace/skills-pool/skill-center` |
| AICoding | Legacy | `.claude/skills` | `.aicoding/workspace/skills/skills-local` | `.aicoding/skills-repo` | `.aicoding/workspace/skills-pool/skill-center` |
| AICoding | Pool | `.claude/skills` | `.aicoding/workspace/skills-pool/skills-local` | `.aicoding/workspace/skills-pool/skills-repo` | `.aicoding/workspace/skills-pool/skill-center` |
| Hermes | Legacy | `.hermes/skills` | `.hermes/workspace/skills/skills-local` | `.hermes/skills-repo` | `.hermes/workspace/skills-pool/skill-center` |
| Hermes | Pool | `.hermes/skills` | `.hermes/workspace/skills-pool/skills-local` | `.hermes/workspace/skills-pool/skills-repo` | `.hermes/workspace/skills-pool/skill-center` |
| DeepSeek Harness | Legacy | `.dsh/skills` | `.dsh/workspace/skills/skills-local` | `.dsh/workspace/skills/skills-repo` | 不支持 |

目录语义与排查规则：

- Legacy → Pool 改变 Local/Repo 内容根，不改变该 Engine 的 active root。Center 在两种 layout 下都使用同一个 `skills-pool/skill-center` 根；存在该目录或 Center mount 不证明 Local/Repo 已完成 Pool 切换。
- 正常逻辑映射为 `active_root/<link_name>` → Local/Repo 根下的 `<relative_path>`，或 Center 根下的 `<skill_uuid>/<sc_version_number>`。`link_name` 是运行时名称；Center 外部 `skill_code` 不用于拼接这里的内容路径。链接目标可以是绝对路径或等价的相对路径，按 Engine apply 实现核验。
- Center 容器目录名是单数 `skill-center`，Canonical OSS 前缀使用 `skills-center`；两者不能混淆。Repo/Center 为外部共享内容，镜像/启动脚本负责 mount；上表仅定义地址，不保证当前容器已经挂载成功。
- 迁移中的实际来源选择按 `community/core/skills_pool/types.py::runtime_uses_pool_paths` 和 Engine evidence 判断，不能只看配置、目录是否存在或 DB `active_layout`。数据面 cutover 已完成而 DB 尚未最终提交时，也可能必须读取 Pool。
- 产品 `active_engine=claude_code` 可能实际运行 AICoding 模板；先用 `runtime_layout_engine_for_bot` 解析实际文件型身份，再选择路径，不能仅凭产品 Engine 字符串套 Claude Code 行。
- Teclaw 是 Artifact capability：使用 Whole Artifact/StoreRef，不使用这张文件型 active-root 表，也不需要伪造 Legacy/Pool 文件目录。
- DeepSeek Harness 当前只参与 Legacy Local/Repo 软链投影；Engine 在 `.dsh/skills` 下维护指向 `workspace/skills` 内容库的结构桥。它尚未参与 Skills Pool、Center 或 Service Artifact，不能从基础同步能力推导这些范围已支持。
- Hermes 的 `.hermes/skills-repo` 是准备期 Legacy Repo 地址，不是 Pool 稳态
  内容根。Pool 激活后逐 Skill 映射直接指向 canonical Pool Repo，Engine/启动
  路径只退休仍指向该 canonical Repo 的平台软链；用户实体或意外链接保留并
  诊断，probe 保持只读。显式 layout rollback 会按需恢复 Legacy view。
- 本表列出代码支持的布局，不表示所有引擎已完成迁移或现场验收。后续全量 Pool 推进范围是 OpenClaw/Hermes；Claude Code/AICoding 的 Engine 适配由 Aix 维护，不因表中存在 Pool descriptor 就扩大迁移范围。

例如 OpenClaw 的 Center 链接在 Legacy/Pool 下均解析为 `/home/admin/.openclaw/workspace/skills/<name>` → `/home/admin/.openclaw/workspace/skills-pool/skill-center/<uuid>/<exact-version>`；Local 链接目标才随 layout 在 `skills/skills-local` 与 `skills-pool/skills-local` 之间变化。历史整库桥和用户实体目录按兼容/降级规则处理，不作为新映射的模板。

## 8. Offline 与 Copy

读 `services/space_skill_offline_service.py`、`offline_policy.py`、Offline Repository，以及 `community/core/service_bot/` 的 Artifact lineage reader。

- Offline 前检查 Draft、活动 Publication、Membership、Installation 和已确认的 Service Artifact 引用，实际命令再次校验。
- 无法读取的历史 Artifact 是 warning，不作为已确认引用阻断；保留可诊断的信息，不能把 unknown 伪装成确定无引用。
- Offline 只记录离线状态并保留历史 Version，不自动生成 Vn+1 Draft，不调用 SC 删除。
- Offline 原身份不能直接升级/发布；Copy 读取选定已发布版本，创建新的 Skill UUID 和独立 V1 Draft。新副本发布使用新 UUID 作为 SC code。

### Asset Deletion

- Asset Deletion 只能删除零引用 Skill；Installation、任意 active/inactive SkillSet Membership、Space Binding/Grant、Draft、Publication Attempt 和 Version 都是 blocker。
- Manifest `skills` 全量替换是显式的组合命令：它先通过 Manifest 专用 UoW 移除目标 Bot 的 Installation/Membership 或建立 Default exclusion，再调用同一 Local package delete seam；不放宽普通 Asset Deletion 的零引用前置条件。
- 所有硬删除 primitive 必须先锁 exact Skill，再在同一事务内重检 blocker；不能依赖 Router 或 Service 的一次性预检查，也不能顺手删除 Membership/Installation。
- Bot 删除是独立生命周期：按 exact `owner_id + bot_id + env` 先清 Skill/MCP Installation，再删 SkillSet，最后删 Bot-owned Skill。`bot_id=default` 不能单独作为删除范围。
- Git 源消失且存在 blocker 时保留 Skill 和 Desired State，记录 `SOURCE_MISSING_IN_USE` 并继续发布其他包。若共享仓库仍有该包，散目录和下载归档沿用可用文件。共享仓库的 `.retained-skills` 保存原包快照。本轮 Git 扫描识别的 Skill 拥有整个包目录。恢复旧父包时跳过当前子 Skill 的目录。旧包路径落在当前 Git Skill 内，或与当前 Git Skill 使用的软链接冲突时，旧包留在快照中。快照不进入下载归档，Git 扫描目录保持原样，引用解除后清理快照。Runtime 在包仍缺失时继续使用 `MANAGED_SOURCE_MISSING` / `PENDING`。仓库同步接口在共享目录发布后才确认成功，保留项随结果返回，数据库扫描或发布失败返回同步未完成。
- Service Artifact 当前只引用 exact Center Version；硬删除由 `SkillVersion` 作为 dominant blocker，Offline 影响展示才扫描 Artifact。新增无 Version 的 Artifact Skill 引用前，必须先补可事务校验的 lineage fact。

## 9. DI 与 Legacy 兼容入口

装配从 `community/di/container.py` 核对：

| 模块 | 责任 |
| --- | --- |
| `di/modules/skill_center_module.py`、`skill_center_protocols.py` | Reader、UoW、Query、Direct/Set、Projector、旧 Factory/设备 dispatcher |
| `di/modules/local_skill_upload_module.py` | Local 上传依赖 |
| `di/modules/spaces_module.py`、`space_skill_repository_bindings.py` | Space Draft、Grant、Lease、Publication、Offline 服务及 Repository |
| `di/modules/skill_version_module.py` | 精确 Version 解析及 Materializer |
| `di/modules/skill_center_group4_module.py` | Reference、Sync、Track Latest 与任务注册 |
| `di/modules/skills_pool_module.py` | layout/migration/runtime 适配 |

`community/api/` 下部分 Protocol 是 core contract 的兼容 re-export。新增 `Injected` 必须验证实际 Protocol identity 在完整 composition root 中可解析，不能只测试手动构造 service。OSS、SC、Source 等外部依赖有 Community/Test/Corp provider 差异；Avernet 单测通过不证明 OCB Corp DI 已装配。

设备 I/O 的实际分流位于 `community/core/devices/services/device_filesystem_dispatcher.py`、`community/plugins/community/device_sync_dispatcher.py` 及其 DI。BaaS 可承载云端 personal/service，不能沿用旧文档“BaaS 只支持 desktop”的矩阵；业务服务使用 dispatcher contract，插件选择按实际 provider/部署形态处理。

Legacy `/api/skills`、`/api/skillsets` 位于 `community/adapters/http/skill_center/`，继续复用 Query、DirectActivation、SkillSetManagement。Legacy scope/reference resolution 与 Factory 负责旧参数、Default/exclusion、设备路径适配；保留其 wire compatibility，不恢复第二条 Installation 写路径。

Local OpenAPI 的 ZIP 与目录上传在包校验失败时保持 HTTP 400 / `400101`、
超限时保持 HTTP 413 / `413101`，并在 `data.reason` 返回安全的细分原因。
兼容旧服务端缺少该字段及未知值；原因枚举以 `apps/backend/docs/openapi-v1/README.md` 为准。

旧版 `POST /api/skills/upload` 的失败业务响应继续使用 HTTP 200 和
`success=false`，并额外返回 `error_code`（成功时为 `null`）。错误码定义在
`core/skill_center/upload_error_codes.py`，Legacy HTTP adapter 负责将既有异常
归类为该枚举。前端应按错误码而不是匹配 `message` 判断分支；完整枚举与兼容说明见
`apps/backend/specs/2026-09-14-legacy-skill-upload-error-contract.md`。
该入口明确的输入校验失败记录 WARNING；运行环境、文件读取和未知异常仍记录 ERROR。
日志级别不改变失败响应或校验规则。

## 10. 当前边界：不得扩大成未交付能力

- `SkillQueryService` 已支持 Bot-facing Center 详情、内容、参数前置解析与 Direct 操作，并支持无 Bot 的共享 README。Center 内容只读最新 PUBLISHED 数据库 Version 对应的 Canonical 精确版本；读取不调用 Engine、不下载，也不证明 Runtime 已应用该版本。
- Center 的 PUBLIC/Space/offline 事实由 `CenterSkillAccessRepositoryProtocol` 提供；Bot owner/member 与 Space member 分别校验。返回值可投影为当前 Bot 的只读视图，但不得修改共享 `ac_skill.user_id/bolt_id`。PRIVATE 且没有唯一 Space binding、PUBLIC 同时绑定 Space 等矛盾状态必须 fail closed。
- 参数仍保存在 Bot Engine 的历史 name-keyed `skill_parameters.json`；它不是新数据库、原生注入或 observed-runtime 接口。只有明确缺失才能初始化为空，读取拒绝、损坏或异常必须零写；替换一个 Skill 时保留其它 Skill 与根元信息。
- Local shared README 从 Skill 行的 `owner_id + bot_id` 精确定位，不使用全局唯一 bot_id 假设。Legacy Factory/fallback、配置迁移 gate、TaskQueue 提交窗口仍存在；上述实现不表示历史数据全量迁移、运行时全引擎验收或发布消费端都已经验证。

## 默认来源撤销与共享软链收敛

`ac_bot_skill_installation` 仍是生效安装事实。`ac_bot_skill_installation_source`
在同一 UoW 记录 DIRECT、DEFAULT、SKILL_SET 来源；缺行表示历史 UNKNOWN，
不根据当前成员关系回填。Default 同步只撤销已记录 DEFAULT 且无有效 Set 供给的安装，
保留 DIRECT 与 UNKNOWN；合法 Direct 重复安装也会保存 DIRECT 意图。
上线前先执行 `sql/2026_10_18_skill_installation_source.sql`，回滚应用时保留该表。

默认集管理接口不逐 Bot 推送。下次有效读取及完整 Skill 投影才收敛：Engine 清理
未被完整声明选中的 Repo／Center 生效软链，涵盖 Legacy、Pool 与描述器桥接。
Local 保留现有显式 `retired_mappings` 卸载；真实目录、外部链接和结构目录保留。
内容准备失败的 Center 声明仍保护其链接；只有成功解析的完整快照（包括合法空列表）
允许自动清理。删除失败必须报告未收敛。发布 Service Bot 继续消费冻结 Artifact。

普通文件系统投影直接将已解析计划下发 Engine，不再获取 Backend 缓存租约或二次重读快照。
Engine 保留运行目录级进程内串行化；并发请求不保证按期望状态版本排序。设备失败仍返回
实际 PENDING/DEGRADED，既有 Desktop 恢复语义继续适用。

## 11. 修改后的验证与文档维护

按变化范围选择现有测试，而非每次跑 Backend 全量：

- OpenAPI：`apps/backend/tests/community/adapters/http/openapi_v1/` 与 `tests/community/endpoints/test_openapi_skill*.py`。
- Desired State：`tests/community/architecture/test_installation_table_write_ownership.py`、Repository Installation 测试、Direct/Set/Reader 测试。
- Draft/Publication/Offline：`tests/community/repository/skill_center/`、`tests/community/core/skill_center/`、`tests/community/core/skill_center/services/`。
- Reference 跨模块：`tests/community/integration/skill_center/`。
- DI：`tests/community/di/test_space_skill_publication_wiring.py` 与相关 composition-root/endpoint 测试；外部 Corp provider 还需 OCB 验证。
- Runtime/Artifact：Projector 合同测试、Skills Pool 测试及 Service Bot Artifact 测试；实际 mount/软链/精确内容需设备验证。

以上测试路径除第一项外均相对 `apps/backend/`。检查接口时从 Router 回溯到注入 Protocol、服务、Repository/Plugin 和错误映射；检查后台链路时再追到生命周期注册和 TaskQueue handler。列出尚未验证的外部消费者，避免以返回 200 或 Task enqueue 成功作为最终验收。

历史 Spec 和前端联调文档位于 `apps/backend/specs/2026-08-20-skill-capability-upgrade/`，Installation 设计位于 `apps/backend/specs/2026-08-24-installation-single-source-of-truth/`。它们用于追溯决定；旧术语、废弃状态和未实现接口须与本文件及当前代码逐项核对后再使用。

## Local Skill 安全观察任务

企业部署显式启用后，正式 Local Skill 上传成功可保存每次上传的不可变快照与安全观察记录；公共部署默认不观察。`local_skill_security_scan` 从该快照校验摘要，并由企业适配提供同一快照的下载地址，提交检查后按 `checkId` 轮询；`local_skill_security_sync` 独立同步当前正式资产元数据，删除成功后还要同步 `OFFLINE`/已删除墓碑。身份、每次上传顺序、扫描和同步状态都存在单张观察表，不依赖协作日志；检测 `REJECT` 是已完成报告，不改变上传成功结果。扫描提交先持久化 `SUBMITTING` 栅栏，响应无法确认时转 `SUBMIT_UNKNOWN`，不得依赖 TaskQueue 的存活任务去重重新提交。后台 reconciler 会按观察记录重排漏入队或超时的可恢复任务；同一安全身份的元数据同步使用同一任务 key，并始终读取最新目标。若观察表预留失败，则无精确包自动补报事实，当前读取按安装包摘要不一致显示 `UNKNOWN`，需重传或人工补扫。观察历史按持久上传顺序倒序列出。灵智枢传输和现有 Bot OSS 下载地址签发由企业适配实现，公共 Core 只依赖 `LocalSkillSecurityProviderProtocol`。

本期上传与替换观察仅接设备上传入口；Manifest 管理的 Local Skill 创建/替换属于后续统一写入口改造。扫描提交的最后一次数据库抢占必须验证对应正式资产仍存在，且观察记录仍是扫描表中的当前上传；已提交的检查在资产删除后仍可继续轮询历史报告。

删除观察沿用非阻塞故障边界：正式 Local Skill 删除成功后，墓碑写入失败仍返回删除成功，但必须记录 Bot、Owner、Skill、操作者用于人工补录；人工补录前核对正式资产已不存在，并以最后一条扫描记录恢复 `DELETED` 墓碑，随后由 reconciler 重试 OFFLINE 同步。普通业务数据写入失败仍按仓库通用规则返回错误。

观察配置关闭时，scan/sync handler 仍注册以安全结束此前遗留的队列投递，且无需对象存储提供不可变快照能力；设备与 Manifest 删除都不写观察事实，handler 不读取快照或调用外部提供方，reconciler 停止补投递。重新启用并重启后，reconciler 根据仍待处理的持久观察事实补建任务。关闭配置不是将未完成检查判定为通过或失败。

观察配置关闭时，安全观察查询接口在校验 Local Skill 访问权限后返回 `UNKNOWN` 和空历史，不读取扫描表。启用时，正式上传成功后在 Bot 编辑锁内为首次扫描生成 `tc:<uuid>`；身份随预留记录一起写入扫描表，替换复用当前表身份，删除写墓碑，后续新建使用新身份。扫描表写入失败则该次观察缺失并显式记错；不更改正式资产的 `skill_uuid`。历史数据和故障边界详见安全观察设计文档。

本地前置校验不能证明外部 A/B 元数据写入最终顺序。启用企业适配前须验证 Plugin API V1 的外部修订比较或等效串行能力，以及 DETECTING/REJECT 资产同步语义；未验证时不宣称该链路完成。

CommunityDatabase 使用 PostgreSQL 且 `create_schema=false` 时，启用观察前执行 `sql/2026_10_13_local_skill_security_observation_postgresql.sql` 创建单张观察表；启动校验该表的全部 ORM 映射列，缺失时拒绝服务。`create_schema=true` 由 schema bootstrap 建表。旧三表草稿若已有数据，须单独审查迁移，不能用 `CREATE TABLE IF NOT EXISTS` 视为已升级。

CommunityDatabase 的 operator-managed SQLite（`create_schema=false`）在启动前须具备 `ac_skill` 和单张观察表；启动缺表或缺关键列即失败。`create_schema=true` 的 SQLite 由 bootstrap 建表，不修改现有 `ac_skill`。旧草稿观察表仍需单独迁移。

## 数字员工共享凭证保护

已绑定数字员工的服务 Bot 在完整能力投影更新 AgentPass 前，通过数字员工服务申请非公开 MCP 权限，并保留历史 MCP 授权与草稿期望范围的并集。草稿的 Passport 读取、合并和覆盖写入与审批发布的范围收敛共用源 Bot 数据库行锁，避免旧快照覆盖并发写入；锁仅围绕共享凭证更新。删除仅影响草稿 Runtime 配置；审批通过的发布流程在最终上线时收敛凭证范围。未绑定 Bot 的投影语义保持不变。

## Existing-Bot Manifest capability delivery

The deferred Manifest path collects the domains changed by successful commits
and sends one projection to the current Runtime. Concurrent projections may
reach the Runtime out of commit order. If synchronization fails, the Apply
report preserves its result and any unresolved retirement candidates. An
explicit Apply can send the current desired state again with no configuration
diff. Retirement requires the same physical device, no current supply for the
target, and an exact identity check by the Runtime.

Keep superseded mapping identities in retry evidence until Skill delivery
converges. Only send retirement identities for names without current supply.
With combined capability delivery enabled, an incomplete standalone delivery
leaves unresolved Local identities and MCP release codes in the current
binding's private metadata for the next projection of the affected domain.
Record known standalone releases before dispatch. If post-commit plan
resolution fails, retain the Local candidates from the pre-mutation snapshot
and check current supply before retiring them.
A receipt can clear only the evidence read by its own delivery.
Existing Desktop Skill recovery uses the same binding checks and evidence.

The edit lease protects package operations while a request is active. An
unconfirmed package receipt remains `UNKNOWN`, and a later request can compete
for the lease. A timed-out device request can still complete after lease release.

Deploy Backend with the two retired tables present or absent. In environments
where they already exist, keep `ac_bot_capability_projection` and
`ac_local_skill_package_dispatch` until older Workers are stopped, their recovery
tasks are drained or cancelled, and the rollback window closes. Operations
removes the tables separately after those conditions hold.
