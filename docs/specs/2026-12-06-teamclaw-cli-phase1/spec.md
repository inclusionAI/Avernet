# TeamClaw 市场 CLI 阶段一

关联 GitHub Issue [#4870](https://github.com/inclusionAI/Avernet/issues/4870)。

2026-12-06 确认设计，待实现和联调。阶段一让个人 Bot 和服务 Bot 草稿通过技能集或程序化 Direct 入口管理市场 CLI。控制面统一判断归属和有效性，Passport 单独管理后端权限，运行时按目标阶段收敛装机结果。

```mermaid
flowchart LR
    UI[市场与 Bot 工坊] --> SET[技能集 OpenAPI]
    API[程序化客户端] --> DIRECT[Direct OpenAPI]
    MF[Manifest Apply] --> PLAN[CapabilitiesMaterialiser]
    SET --> STATE[归属校验与控制面期望态]
    DIRECT --> STATE
    PLAN --> STATE
    CATALOG[CLI Center 插件] --> UI
    CATALOG --> STATE
    STATE --> CALLER[有效 CLI 与 Caller 聚合]
    STATE --> GRANT[Passport CLI 授权]
    STATE --> TASK[按 Bot 与阶段串行收敛]
    TASK --> RUNTIME[目标运行时]
```

## 职责与集成基线

现有 ACLI 以容器装机为可观测事实。阶段一新增平台期望态，并将企业目录、授权及设备适配接到公共协议上，以同一业务规则服务市场、工坊和 Manifest。

| 模块 | 仓库与职责 |
| --- | --- |
| 市场、Skill Center、OpenAPI | Avernet Backend 主责，提供 CLI 目录协议、归属校验、期望态、成员接口及默认来源投影。 [Skill Center](../../../apps/backend/src/agentclaw/community/core/skill_center/README.md) · [OpenAPI](../../../apps/backend/docs/openapi-v1/README.zh-CN.md) |
| ACLI、设备启动、Caller Identity | Avernet 定义操作与收敛合同、默认 CLI 供给、有效态和 Caller 聚合；OCB 实现企业 Passport RPC 和设备集成，维护 Bootloader 配置。 [ACLI](../../../apps/backend/src/agentclaw/community/core/acli_clis/README.md) · [Caller Identity](../../../apps/backend/src/agentclaw/community/core/caller_identity/README.md) |
| Bot Config Manifest、Apply Engine、Export/Copy | Avernet 负责 Schema v1、聚合规划、来源冲突校验和导出回环。 [Manifest](../../../apps/backend/src/agentclaw/community/core/bot_config_manifest/README.md) · [Apply Engine](../../../apps/backend/src/agentclaw/community/core/apply_engine/README.md) |
| 企业适配、Simulator 与 Gateway | 企业部署扩展层（deployment overlay）负责企业目录插件装配、Simulator provider／DDL、Gateway schema 集成及 ARCA 联调。 [Backend 装配](../../../apps/backend/README.md) · [Gateway](../../../apps/gateway/README.md) |
| 产品前端 | OCB Nextgen 承载企业市场 CLI Tab；Avernet Bot 工坊承载技能集成员、运行时状态和服务 Bot 调用身份。 [Nextgen](../../../apps/frontend-nextgen/README.md) · [Frontend](../../../apps/frontend/README.md) |

能力规划以 Avernet `dev` 的 ADR 0026 和 `CapabilitiesMaterialiser` 为基线。联调前将企业部署扩展层的 gitlink 指向实际集成的 Avernet 实现提交，并同步两侧 Bootloader 的 `cli-capabilities.yaml`，核对配置摘要一致后再验收受管默认 CLI 安装。

相关决策见 [ADR 0015：Default 来源排除](../../adr/0015-scope-default-mcp-exclusion-to-default-source.md)、[ADR 0018：全量替换与 Direct claim](../../adr/0018-manifest-capability-full-replace-direct-claims.md)、[ADR 0026：聚合能力规划](../../adr/0026-unify-apply-capability-planning.md)及 [ADR 0027：CLI 生效与授权](../../adr/0027-cli-capability-orthogonal-to-passport-grant.md)。

## 已确认的 Q1–Q10

| 编号 | 契约 |
| --- | --- |
| Q1 | `CLI Code` 取裸包名，如 `example-cli`。企业插件负责映射带前缀的外部目录编码与目录名称，并单独保留 `package_name` 待外部核对。`command` 仅作展示。 |
| Q2 | 先原子提交数据库期望态，经 `ac_bot_cli_delivery` 记录每包受管交付意图与状态，复用 `ac_task_queue` 和 `ac_acli_operation` 按 `(bot_pk, stage)` 单并发逐包执行，绝不误删 `legacy_runtime`。 |
| Q3 | 复用现有 CLI POST 和 DELETE 作为唯一一组 Direct OpenAPI。个人 Bot 和服务 Bot 草稿写入期望态与交付队列并执行归属守卫（入队不再因其他包在装而抛 `409`）；`verify`／`online` 保留低层运维语义；`cancel` 仅中止当次投递并标记 `cancelled`，不篡改期望态或技能集成员。 |
| Q4 | Default exclusion 只抑制 Default 来源，同时覆盖 `cli-capabilities.yaml` 与 `_defaults.py` 两条平台默认 CLI 来源。排除后可以加入普通技能集并保留 exclusion；普通 Direct 不能绕过 Default 规则，恢复 Default 或 Manifest Direct claim 走各自入口。 |
| Q5 | Manifest 采用路线 B。Schema v1 的 `capabilities.clis` 和 `skill_sets[].clis` 可选，缺省按 `[]` 清空相应声明。按名称删除缺席的普通集。同期补齐 Export/Copy，收敛只卸载受管移除项。 |
| Q6a | 控制面事务内不调远端 Passport；提交后先批量补写并回读 grant（失败不回滚期望态，由后台收敛在容器装机前再次确保并回读兜底）。停用、移除或卸载均保留 grant。业务有效性、Caller 校验和聚合统一使用按引擎收敛的 `collect_bot_active_clis`。Passport 独立 RPC 只写 `clis`，省略 `mcps`，`PATCH /call-type` 幂等自补目标 `cli_code` 与身份。 |
| Q6b | 容器既有且平台未纳管的动态 CLI 标为 `legacy_runtime`。读取不写期望态，用户可显式纳管或卸载。 |
| Q7 | 技能集和 Manifest 提交后异步投递。Direct 保留最多 30 秒等待及 `202` 轮询。单包失败单独记录，保留期望态以便重试，继续处理其他包。 |
| Q8 | 普通 Bot Owner 可以停用技能集或移除最后一个 Caller CLI。自动重算 `ac_bots.call_type` 并保留稀疏身份覆盖。超管守卫用于在 `PATCH /call-type` 显式降级生效资源时保护最后一个 Caller。 |
| Q9 | 市场和 Bot 工坊的添加操作只提供技能集流程。Direct 供 OpenAPI／Manifest 使用，UI 展示 Direct 和跨集来源冲突。 |
| Q10 | 共享词义、模块词义、持久决策和实施契约分别落在两份 CONTEXT、ADR 0027 和本文。 [共享词汇](../../../CONTEXT.md) · [Skill Center 词汇](../../../apps/backend/src/agentclaw/community/core/skill_center/CONTEXT.md) |

## 期望态与唯一归属

同一 Bot 的一个 CLI 只能由一个普通技能集、适用的 Default 或 Direct 提供。成员关系与运行时装机事实分开持久化，使停用集保留归属，同时从有效期望态移除对应资源。

| 表 | 键或范围 | 职责 |
| --- | --- | --- |
| `ac_bot_cli_installation`（新增） | `(avernet_tenant, env, owner_id, bot_id, cli_code)` | 行存在表示 Bot 逻辑生效。Direct、Manifest 和已激活的普通集共同维护；实际装机进度单独报告。 |
| `ac_skill_set_cli`（新增） | `(avernet_tenant, env, skill_set_id, cli_code)`，`env` 非空 | 普通技能集成员关系，可缓存展示元数据。停用集保留成员，继续占用 CLI。 |
| `ac_default_skillset_cli_exclusion`（新增） | `(avernet_tenant, user_id, bot_id, skill_set_id, cli_code)` | 对指定 Bot 和 Default 技能集的逐项排除，统一覆盖 `cli-capabilities.yaml` 与 `_defaults.py` 两条平台默认 CLI 来源。 |
| `ac_bot_cli_delivery`（新增） | `(env, bot_pk, stage, cli_code)` | 每包受管运行时交付意图与状态（`desired_action: install\|uninstall`、`status: pending\|running\|succeeded\|failed\|cancelled`、`last_operation_id`、`last_error`）。精确区分受管待卸载项与 `legacy_runtime`，支撑单包进度展示与手动重试。 |
| `ac_acli_operation`（复用） | `uk_operation_id`，`(env, bot_pk, stage, kind, id)` | 装卸流水和引擎操作 ID。 |
| `ac_task_queue`（复用） | 任务队列与执行状态 | 持久化收敛任务，提供状态和重试。 |
| `ac_bot_cli_call_config`（复用） | `(bot_pk, cli_code, engine_type, env)` | 服务 Bot 稀疏 Caller 覆盖，停用或移除时保留，显式切回 Owner 时删除。 |
| `ac_bot_cli_tool`（沿用） | Bot + 命令名 | 自带二进制 `cli_tools` 的独立制品。 |

Direct、普通集管理、Default exclusion 和 Manifest 共用归属校验。写入在事务内按 Bot 栅栏 → Set 锁顺序重查，限制在同一租户、环境和 Bot。原集重复添加幂等，跨集或 Direct 占用返回冲突并指出来源。停用集成员须显式移除后才能转到另一集。适用 Default 被排除后，普通集可以接管，排除继续保留。普通集持有时拒绝恢复 Default，重复排除也不能清除普通集提供的安装。`cli_bootstrap` 和 `skill_set_resource_projection` 都使用 Default exclusion。

## 目录插件与 OpenAPI

目录查询应脱离 Bot 容器，并在公共接口维持统一标识。Avernet 定义 `CLICenterPlugin`、Community/Noop 实现和 `CliMarketService`，通过 DI 选择实现。企业部署扩展层装配目录插件，对接企业目录上游并处理标识映射。T1 使用目录 mock 和 Simulator provider 验证合同，正式接口和映射以外部确认结果为准。

| OpenAPI | 阶段一合同 |
| --- | --- |
| `GET /openapi/v1/bots/market/clis` | 复用市场列表入口，保留分页、关键词与已有列表兼容性。 |
| `GET /openapi/v1/bots/market/clis/{cli_code}` | 按规范 CLI Code 查询详情，为市场详情和成员添加提供目录元数据。 |
| `GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis` | 读取目标技能集的 CLI 成员。 |
| `PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis/{cli_code}` 与同路径 `DELETE` | 添加或移除成员。活跃集的有效态变化提交后异步收敛。 |
| `GET /openapi/v1/bots/{bot_id}/clis` | 查询 CLI 状态。区分受管期望态、运行时装机结果和 `legacy_runtime`。 |
| `POST /openapi/v1/bots/{bot_id}/clis` 与 `DELETE /openapi/v1/bots/{bot_id}/clis/{cli_code}` | 复用 Direct 路由、现有权限和编辑锁。个人 Bot 与服务 Bot `draft` 写入期望态与 `ac_bot_cli_delivery` 并唤醒串行收敛（不再因队列中其他包在装而抛 `409`），等待当前 `cli_code` 最多 30 秒，未完返回 `202`；`verify`／`online` 保留低层运维语义。显式 DELETE 可卸载 `legacy_runtime`。 |
| `POST /openapi/v1/bots/{bot_id}/clis/{cli_code}/retry` | **新增**。将 `ac_bot_cli_delivery` 中处于 `failed` 或 `cancelled` 的受管条目重置为 `pending` 并唤醒串行收敛 worker，支持工坊单包重试。 |
| `/openapi/v1/bots/{bot_id}/cli-operations` | 复用操作状态及按 ID 轮询；保留既有 `install/cancel` 与 `uninstall/cancel` 入口——取消仅中止当前运行态操作并将对应 `ac_bot_cli_delivery` 置为 `cancelled`（停止自动重试），**绝不修改 `ac_skill_set_cli` 或 `ac_bot_cli_installation`**。 |
| `PATCH /openapi/v1/bots/{bot_id}/clis/{cli_code}/call-type` | 复用服务 Bot 调用身份入口，通过有效 CLI 校验、原有权限与编辑锁。 |

接口改动同步更新公开契约、路由授权与 admission 测试，按 Router 定义生成 OCB Gateway 的 `bots.openapi.json`。

## Manifest 路线 B 与 Export/Copy

市场 CLI 同时受 Direct、普通集和 Default 影响，需要在同一次能力规划中解析来源。沿 ADR 0026 扩展 `CapabilitiesMaterialiser` 的 resolve → plan → write，预览与 Apply 使用同一规则，写入时重查归属。Schema v1 字段如下：

```yaml
capabilities:
  clis:
    - cli_code: example-cli
  skill_sets:
    - name: default
      exclude_clis:
        - cli_code: my-cli
    - name: 研发工具
      clis:
        - cli_code: my-cli
```

- `capabilities.clis` 是 Direct 期望清单，每个 `skill_sets[].clis` 是对应普通集的完整 CLI 清单。两者均缺省为 `[]`。缺席的普通集继续按名删除。该缺省规则专用于 CLI 字段，ADR 0018 记录的旧版顶层 `skills`／`mcp` 缺失语义沿用各自契约。
- 按 ADR 0026 的 `capabilities` 聚合规则校验当前归属和目标声明。若 CLI 当前由普通技能集持有（含停用集），同一份 Manifest 将其声明为 Direct 时，Resolve 报 `APPLY_SET_SUPPLIED` 并中止整个能力组的写入。即使该 Manifest 同时移除成员或删除原集，也须先通过独立操作解除原有归属，再声明 Direct。对适用 Default 供给的显式 Direct 声明按 exclusion delta 规则计算排除变更。目标同时声明同一 CLI 的互斥来源时报告冲突。
- `manifest_document.py` 的 Export/Copy 同批输出 Direct 与普通集 CLI 清单，并用 Default 引用的可选 `exclude_clis` 记录逐项排除。Apply 只排除目标平台策略中匹配的 CLI，保留其余 Default 供给。Copy 在目标 Bot 重新执行归属、准入和授权检查。运行时遗留项和调用身份覆盖不进入市场 CLI 声明；自带二进制 `cli_tools` 沿用独立交付合同。实现时以目标分支实际 Export/Copy 入口为准。
- Apply 成功写入后异步投递受管差量。省略 CLI 或删组只移除对应的受管期望态，旧动态包继续作为运行时观察。阶段一保持 Genome 的既有能力范围。 [自带二进制合同](../../../apps/backend/src/agentclaw/community/core/apply_engine/cli_tools/README.md)

## 串行收敛、补偿时序与遗留 CLI

批量激活若逐项争抢运行时装卸锁，会造成已提交成员无法稳定投递；同时技能集启停和成员变更受现有 `MutationProjectionFlow`（同步 Skill／MCP 投影并在失败时补偿回滚 DB）保护。因此收敛严格遵守以下时序：

1. **防幽灵装机**：CLI 的 `ac_bot_cli_delivery` 意图写入与串行 worker 唤醒，必须挂在 `MutationProjectionFlow` **同步阶段彻底成功、确认不触发 DB 补偿回滚之后**执行，严禁在可能回滚的中间态提前入队。
2. **受管交付意图驱动**：新增或启用受管 CLI 时 upsert `ac_bot_cli_delivery(desired_action=install, status=pending)`；停用或移除受管 CLI 时 upsert `ac_bot_cli_delivery(desired_action=uninstall, status=pending)`（卸载成功后清理该行），随后幂等唤醒唯一的 per-`(bot_pk, stage)` 串行收敛任务（复用 `ac_task_queue`）。
3. **单包隔离与重试**：worker 每次消费一条 `pending` 记录，装机前确保并回读 Passport grant，调用 `AcliRunner` 并关联 `ac_acli_operation` 写回 `succeeded` 或 `failed + last_error`，随后继续消费队列剩余 `pending` 项。失败或被 `cancel` 标记为 `cancelled` 的条目保留 DB 期望态，由用户通过重试入口将状态改回 `pending` 后再次收敛。
4. **遗留包保护与响应模式**：技能集和 Manifest 持久化后异步返回；单包 Direct 保留最多 30 秒同步等待并在超时时返回 `202` 和可查询的操作 ID。`GET /bots/{bot_id}/clis` 合并展示期望态、每包交付状态和运行时结果，容器有包但既不在 `ac_bot_cli_installation` 也不在 `ac_bot_cli_delivery` 中的动态 CLI 标记为 `legacy_runtime`。后台 worker 仅消费 `ac_bot_cli_delivery` 中的受管记录，绝不盲删 `legacy_runtime`。

## Caller 与 Passport

服务 Bot 草稿和线上可以共享 CLI 授权。控制面 DB 事务内不调用远端 Passport；事务提交且同步投影成功后，先执行一次合并的批量 `ensure_cli_grants(bot, added_codes)` 与回读校验（若瞬时失败不回滚期望态，由后台串行 worker 在提交容器装机前再次确保并回读兜底）。个人 Bot 和服务 Bot 在技能集停用、成员移除、Direct 卸载时均保留 grant。OCB 用独立 RPC 更新 `clis`，请求省略 `mcps`，包括禁止传空 `mcps` 代替省略。

`collect_bot_active_clis(bot, publish_id=None)` 统一提供控制面有效 CLI，受 `bot["active_engine"]` 引擎支持范围约束（若 Bot 切换至不支持市场 CLI 的引擎，旧引擎留下的安装行不计入有效集合），合并适用的 Default 供给（统一覆盖 `cli-capabilities.yaml` 与 `_defaults.py` 并扣除 `ac_default_skillset_cli_exclusion`）和有效安装。业务判断、Caller 目标校验和聚合共用该集合。历史 grant、停用成员和 `legacy_runtime` 均不计入有效集合。`publish_id` 保留调用入口形状，发布冻结与会话执行边界留待 Phase 2 确认。

Caller 汇总按各自有效集合合并 MCP 和 CLI。`PATCH /call-type` 校验目标位于 `collect_bot_active_clis` 后落库 `ac_bot_cli_call_config`，并通过独立 `clis` RPC 幂等确保目标 `cli_code` 与目标身份模式一并写入 Passport（不强依赖后台装机任务先完成首次补授权）。普通 Owner 停用技能集或移除 CLI 后自动重算 `ac_bots.call_type`，保留 `ac_bot_cli_call_config` 稀疏行，以便重新启用时恢复。显式 `PATCH /call-type` 降级生效资源时，最后一个有效 Caller 继续受超管守卫约束。身份切换沿用现有权限、编辑锁和同步失败补偿。 [CLI 授权决策](../../adr/0027-cli-capability-orthogonal-to-passport-grant.md)

## 产品交互

市场和工坊共用技能集归属规则。OCB Nextgen 市场 `/market/cli` 提供列表、分类和详情，添加操作依次选择 Bot 和技能集。Direct 或跨集已占用时显示对应冲突。Avernet Bot 工坊展示 CLI 成员、装机状态和重试，标出只读的 `legacy_runtime`，并允许在服务 Bot 中切换有效 CLI 的 Owner／Caller。产品 UI 只提供技能集添加流程。

## T1–T6 与验收

| 任务 | 交付与验收 |
| --- | --- |
| T1 · 目录与市场 | Avernet 插件协议、Community/Noop、`CliMarketService` 与列表／详情；OCB Mock Prod 装配及 Simulator provider。用 DI、架构与接口测试验证裸包名映射、详情及分页兼容。 |
| T2 · 期望态与收敛 | Avernet 四表 ORM／DDL（含 `ac_bot_cli_delivery`）、归属守卫、Bot → Set 锁序、成员／Direct／单包重试 OpenAPI、`MutationProjectionFlow` 成功后触发收敛、Default 双来源排除投影、串行装卸；OCB Simulator DDL 与旧 PVC 迁移。覆盖同集幂等、跨集／Direct 冲突、停用占位、Default 排除转普通集、恢复 Default 冲突、Skill／MCP 投影失败回滚时不触发幽灵装机、批量串行、单包失败隔离与重试、Direct 排队 `202` 轮询、`cancel` 不篡改期望态和遗留包保护。 |
| T3 · Manifest | Schema v1、`CapabilitiesMaterialiser` 与 Export/Copy。验证缺省和 `[]` 清空、按名删组、普通集（含停用集）转 Direct 的 Resolve 冲突、Default exclusion delta、预览只读、重复 Apply、Export/Copy 回环和旧二进制合同。 |
| T4 · Caller 与 Passport | Avernet 引擎过滤的有效 CLI 收集及 MCP／CLI 聚合，OCB 独立 `clis` RPC。验证事务提交后批量补授权与装机前兜底回读、`PATCH /call-type` 幂等自补目标 grant、引擎切换后不支持引擎不计入有效 CLI、停用／移除／卸载保留 grant、历史授权不生效、RPC 省略 `mcps`、普通 Owner 可以移除最后一个 Caller CLI 且仅显式降级触发超管守卫。 |
| T5 · Gateway 与产品 UI | OCB Gateway schema 和 Nextgen 市场，Avernet Bot 工坊。验证选 Bot → 选技能集、占用提示、装机失败重试、遗留 CLI 标识及服务 Bot 身份切换。 |
| T6 · 跨仓联调 | 用实际 OCB gitlink 和一致的 Bootloader 摘要，在 ARCA OpenClaw 验证个人 Bot 与服务 Bot 草稿的市场 → 技能集 → 授权 → 装机 → Caller → 停用／重试链路。验证草稿停用保留共享 grant，并检查 `verify`／`online` 既有运维行为。运行相关单测、合同测试、架构边界、DI、类型和兼容性检查，完成 Standards／Spec 双轴 review。 |

当前证据为设计决策与仓库基线核对。实现 PR、测试结果、企业部署和 ARCA 运行验证待 T1–T6 产出。

### 测试接缝与本地 Simulator 验收

用四层最小接缝定位入口契约、进程行为、整链路装配和用户交互的问题。各层只从对外入口驱动测试，断言响应、可回读状态、进程结果或用户可见行为，避免依赖私有方法及其调用顺序。

| 接缝 | 验收行为 |
| --- | --- |
| Seam 1 · Backend OpenAPI／Apply 入口 | 通过 OpenAPI 和 Manifest 预览／Apply 验证目录映射、归属冲突、Default 排除及操作状态。普通集即使停用，或在同一份 Manifest 中被删除，Direct 声明仍须在 Resolve 报 `APPLY_SET_SUPPLIED`，回读确认能力组期望态未写入。 |
| Seam 2 · Engine Adapter／有状态 fake `acli` 进程 | Engine Adapter 通过真实进程边界调用 fake `acli`。fake 保存包状态并提供可控失败，验证装卸结果、失败隔离、重试补齐和对未纳管包的保护。 |
| Seam 3 · 本地 Simulator 集成 | 以目录 mock、有状态 Passport mock、带 checksum 校验的增量 SQL 迁移和 Simulator ARCA 中的 fake `acli` 装配整条链路，覆盖个人 Bot 和服务 Bot 草稿。 |
| Seam 4 · 前端 Controller／API 边界 | 从 Controller 驱动交互，在 API 边界提供合同响应，验证选择 Bot 和技能集、占用提示、装机失败重试及服务 Bot 调用身份切换。 |

本地 Simulator 验收以已有数据的实例为起点，通过 checksum 校验识别可迁移基线，增量更新 schema 后保留原有数据，并验证重复启动可重入。随后走市场查询 → 添加或启用 → Passport grant 回读 → 装机 → Caller 切换 → 停用的链路，通过 API 和运行时回读确认生效状态、装机结果及停用后保留的 grant。注入单包失败，确认其余包仍收敛，失败包可重试成功。企业环境与真实 ARCA 的验证见 T6。

## 周一外部确认

以下事项可与使用 Mock 和现有接口开展的 T1–T5 并行，正式企业适配及 Phase 2 合同需要对口负责人确认。

- **CLI Center／ACLI Owner**确认外部 CLI 目录开放接口的分页和详情契约、企业目录上游的数据来源，以及目录名称、`package_name` 与 `acli install <name>` 的映射。
- **ACLI Owner**确认 Phase 2 是否能按固定版本或摘要装机，以及 `v1 → v2 → v1` 的降级与回滚行为。
- **服务 Bot 发布 Owner**确认 Phase 2 用冻结有效 CLI 清单取代 `.agentclaw` 整目录 rsync 的接入点，包括 ARCA 阶段切换、原地重启和 Caller 独立实例的补装。单聊有效清单与运行时执行边界同期确认。

## T2 Avernet 实现与验证

四表和串行收敛接入了 Avernet 的个人 Bot、服务 Bot 草稿和 SkillSet OpenAPI。交付记录、排队操作 ID 与 worker 唤醒在同一事务中持久化。目标分支的 `MutationProjectionFlow` 会保留已提交的期望态并报告投影失败或待同步。CLI 投递由独立的成功回调启动，投影待同步时没有 CLI 交付记录，重新执行技能集操作可在投影恢复后触发交付。 [ACLI 运行时约定](../../../apps/backend/src/agentclaw/community/core/acli_clis/README.md) · [OpenAPI](../../../apps/backend/docs/openapi-v1/README.zh-CN.md)

Seam 1 使用 SQLite、内存 ACLI 与 Passport，验证了并发归属、双来源排除、投影失败保护、逐包收敛、重试、两种取消、草稿轮询、阶段兼容与遗留包保护。Avernet 的路由合同、DI、架构和任务队列测试已执行。OCB Simulator 的增量迁移、Gateway schema、实际 gitlink 集成和 ARCA 运行仍需在对应验收任务中验证。
