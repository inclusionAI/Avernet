# TeamClaw 市场 CLI 规格说明（阶段一 + 阶段二修订）

关联 GitHub Issue [#4870](https://github.com/inclusionAI/Avernet/issues/4870)，后续 Default CLI 统一迁移跟踪 [#4892](https://github.com/inclusionAI/Avernet/issues/4892)。

- **2026-12-06（阶段一）**：确认控制面 4 表、目录插件、Manifest 路线 B、串行交付与独立 `clis` Passport 通道设计，已落地 PR `#4874`（待与阶段二合并验收）。
- **2026-12-07（阶段二修订）**：补齐市场 CLI 全阶段容器本地高速盘（`/opt/agentclaw`）、按 `bot_pk` 隔离的 OSS `.tar.gz` 归档与秒级恢复、个人 Bot 冷启动自愈、服务 Bot 非阻塞发布/冻结/回滚/Caller 独立实例交付，以及「预发开放、线上关闭」的统一可见性控制；**阶段一与阶段二合并进入同一批 PR 交付**。

阶段一让个人 Bot 和服务 Bot 草稿通过技能集或程序化 Direct 入口管理市场 CLI。控制面统一判断归属和有效性，Passport 单独管理后端权限，运行时按目标阶段收敛装机结果。阶段二将所有受管市场 CLI 统一迁至容器本地高速盘并通过 OSS 归档与 Bootloader 恢复闭环全生命周期，同时保持镜像预装 CLI 与系统内置 Default CLI 既有链路 100% 不变。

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

市场和工坊共用技能集归属规则。OCB Nextgen 市场 `/market/cli` 提供列表、分类和详情，添加操作依次选择 Bot 和技能集。Direct 或跨集已占用时显示对应冲突。Avernet Bot 工坊展示 CLI 成员、装机状态和重试，过滤 `legacy_runtime`，并允许在服务 Bot 中切换有效 CLI 的 Owner／Caller。产品 UI 只提供技能集添加流程。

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

---

## 阶段二修订（2026-12-07）：市场 CLI 全阶段本地盘、OSS 归档与灰度可见性

阶段一已完成控制面、目录插件（含企业 HTTP OpenAPI 适配）、Manifest、Caller/Passport 与工坊/市场 UI 的基础实现（PR `#4874`）。阶段二合并进同一批 PR 交付，补齐以下能力：

1. **三层 CLI 严格隔离（选项 A 边界）**：
   - **L1 · 市场 CLI（本次唯一覆盖范围）**：经 CLI 市场/技能集或程序化 Direct 添加的市场 CLI，统一安装至容器本地高速盘 **`/opt/agentclaw`**（`bin/` 排 `PATH` 第 1 顺位，`lib/node_modules/` 与 `acli-home/.acli/tools` 均在其下），运行态 `$HOME` 保持 `/home/admin`（NAS）不变。
   - **L2 · 系统内置 Default CLI（100% 不变）**：`cli-capabilities.yaml`、`install_managed_clis.py`、`/home/admin/.agentclaw/bin`（`PATH` 第 2 顺位只读兜底，不做自动迁移或删除）及既有 `agentclaw_artifact.py` NAS `.agentclaw` 同步逻辑保持原封不动。后续统一迁入 `/opt/agentclaw` + 平台共享 Default OSS 基座包由独立 Issue [#4892](https://github.com/inclusionAI/Avernet/issues/4892) 跟踪。
   - **L3 · 镜像预装与用户手工工具（100% 不变）**：`/home/admin/.local/bin`、`/usr/local/bin` 等维持既有 `PATH` 后置顺位。
   - **零影响保证**：未安装市场 CLI 的 Bot 不写 `ac_bot_cli_bundle`、不上传 OSS、`bootstrap-auth` 下发 `market_cli_runtime = null`，Bootloader 直接跳过市场 CLI 恢复步骤。

```mermaid
flowchart LR
    M_DEL["managed_delivery 串行装卸<br/>/opt/agentclaw (本地盘 + flock)"] --> M_PACK["队列清空后异步 CliBundlePacker<br/>tar.gz (<=500MB) -> 预签名 PUT(Content-MD5)"]
    M_PACK --> OSS[("OSS Bucket<br/>cli-bundles/{env}/{bot_pk}/{sha256}.tar.gz")]
    M_PACK --> PTR["ac_bot_cli_bundle<br/>(个人 / draft 最新指针)"]
    PTR -.->|"draft->verify build 0 耗时复用<br/>(未命中不阻塞, verify VALIDATING 回填)"| PUB["ac_bot_publish.ext.managed_cli<br/>(frozen_cli_codes + oss_key + sha256)"]
    PTR --> BOOT["bootstrap-auth<br/>透传 stage & publish_id<br/>下发 market_cli_runtime"]
    PUB --> BOOT
    BOOT --> STEP["Bootloader Step 4.6<br/>验 sha256 + 防穿越 + staging 原子替换<br/>-> 差集增量 / 方案 A 兜底"]
    OSS -->|"容器可达预签名 GET"| STEP
    STEP -->|"verify / online 失败"| FAIL["写 FAILED marker & exit 1<br/>阻断切流, 保留旧 online"]
    STEP -->|"成功 (个人/draft 失败仅告警)"| RUN["PATH 置顶 /opt/agentclaw/bin<br/>拉起引擎服务"]
```

### 已确认的阶段二关键决策（Q11–Q19）

| 编号 | 契约 |
| --- | --- |
| Q11 · 归档颗粒度与压缩格式 | 按 Bot 当前 `/opt/agentclaw` 整目录打 1 个 **`.tar.gz`** 单包（零基础镜像改动，不强依赖容器预装 `zstd`）；元数据保留 `compression: "gzip"` 字段供后续升级。 |
| Q12 · 存储与安全上传编排 | 复用 `ObjectStoragePlugin` 底层 Bucket 与 `sha256` 内容寻址思路，但不走 `ContentStoreService` 内存读写和 `content-store/blobs/`。在 `ObjectStoragePlugin` 新增可选 `ObjectPresignPutCapability`；企业部署扩展层基于容器可达的 OSS endpoint 签发短效（300s）预签名 `PUT`/`GET`。OSS 路径按不可变 `bot_pk`（`ac_bots.id`）隔离为 **`cli-bundles/{env}/{bot_pk}/{sha256}.tar.gz`**（仅同 Bot 内去重，个人 Bot 与服务 Bot `draft`/`verify`/`online`/Caller 共享源 `bot_pk` 且不受 Owner 交接影响；本期不做 OSS 回收）。上传全程由 Backend 经现有 `execute-command` 编排，预签名 `PUT` 强绑定 `Content-MD5` + `x-oss-forbid-overwrite: true`，容器不持有 OSS AK/SK，不新增容器写库 HTTP 接口，上传后 Backend 校验对象存在再写表。 |
| Q13 · 归档指针表与发布冻结 | 新增独立轻量表 **`ac_bot_cli_bundle`**（唯一键 `(avernet_tenant, env, bot_pk, stage, platform_key)`）存个人 Bot 与服务 Bot `draft` 的当前指针，**不写入 `ac_bots.ext`**（避免暴露在 `PATCH /api/bots/{bot_id}/ext` 用户可写面及多方无锁覆写风险）。服务 Bot 已发布版本冻结信息直接复用纯后端字段 **`ac_bot_publish.ext.managed_cli`**。 |
| Q14 · 防抖封板与失败语义 | 个人 Bot / `draft` 仅在该 `(bot_pk, stage)` 于 `ac_bot_cli_delivery` 中无 `pending`/`running` 且期望市场 CLI 均 `succeeded` 后后台异步封板 1 次；上传失败仅告警重试，**不把已可用的 CLI 标为 `failed`**。空市场 CLI 集合不打空包，清空 `ac_bot_cli_bundle` 指针。 |
| Q15 · 发布不阻塞与 `verify` 回填 | 合批防抖**不作为发布门禁、不阻塞 `draft → verify` 发布**（草稿离线沿用现有构建设备检查，不自动唤醒）。build 冻结 DB 当前期望市场 `frozen_cli_codes` 写入 `ac_bot_publish.ext.managed_cli`：若 `ac_bot_cli_bundle` 恰好匹配则 0 耗时复用；否则直接放行到 `verify` 按 `frozen_cli_codes` 增量/方案 A 装齐（fail-closed），进入 `VALIDATING` 后由 Backend 复用 `CliBundlePacker` 回填 `ac_bot_publish.ext.managed_cli` 供 `online`/扩容/Caller 复用。 |
| Q16 · 冷启动恢复与安全护栏 | `bootstrap-auth` 补齐 `stage` + `publish_id` 透传，下发 `market_cli_runtime`（Day 1 采用 `desired_clis: [{code, acli_pkg}]` 结构，保证后续 [#4892](https://github.com/inclusionAI/Avernet/issues/4892) 迁入 Default CLI 零返工）。Bootloader 先秒级解压 OSS 包（校验 `sha256` + 拒绝 `..`/绝对路径/越界 symlink + 同盘 `/opt/agentclaw.staging.<pid>` 原子替换），再对差集增量 `acli install/uninstall`；包缺失或损坏清空退回全量方案 A。服务 Bot `verify`/`online`/Caller 为 **fail-closed**，个人/`draft` 保持告警降级。 |
| Q17 · 并发锁、体积上限与权限 | 容器 `acli` 装卸与打包共用 `flock /tmp/agentclaw-cli.lock`；压缩包上限 **500 MB**（超限跳过上传并告警，启动退回方案 A）；AgentPass `clis` 沿用只增不减语义，`verify`/`online` 启动兜底确认冻结 `cli_codes` 均已授权。 |
| Q18 · 回滚与既有 Caller 边界 | 回滚承诺 `cli_code` 集合级回滚（命中历史不可变 OSS 包自动逐字节还原）；Owner/Caller 认证配置保持 Bot 级实时态不冻结。既有 Caller 独立实例 `version <= instance_version` 复用边界不在本期改动。 |
| Q19 · 极简预发/线上可见性控制 | 仅保留 1 套 `managed_cli` 配置（`enabled`: `dev`/`prepub` 为 `true`、`prod` 为 `false`），新增 `GET /openapi/v1/bots/market/clis/availability` 统一控制市场 CLI Tab、Bot 技能集 CLI 区块与市场 CLI API 放行；`enabled=false` 时 Default CLI 完全不受影响。 |

### 新增数据表与扩展接口

| 变更项 | 契约摘要 |
| --- | --- |
| `ac_bot_cli_bundle`（新增） | 唯一键 `(avernet_tenant, env, bot_pk, stage, platform_key)`，记录 `bundle_sha256`、`oss_key`、`compression`、`size_bytes`、`cli_codes_json`、`gmt_create`、`gmt_modified`。 |
| `ac_bot_publish.ext.managed_cli`（复用扩展） | 记录 `schema_version`、`platform_key`、`frozen_cli_codes`、`bundle_sha256`、`oss_key`、`compression`、`size_bytes`、`bundle_cli_codes`、`bundled_from_stage`、`bundled_at`。 |
| `ObjectPresignPutCapability`（新增可选插件协议） | `sign_put_url(key, expires, content_md5, content_type, forbid_overwrite)` + `object_exists(key)`；企业扩展层使用容器可达 OSS endpoint 签名。 |
| `GET /openapi/v1/bots/market/clis/availability`（新增） | 返回 `{ visible: bool }`（`managed_cli.enabled`），驱动前后端统一显隐与门禁（注册于 `/{cli_code}` 之前）。 |
| `POST /api/v1/devices/callback/bootstrap-auth`（向后兼容扩展） | 保留既有 `cli_manifest_version`/`cli_manifest_digest`/`cli_codes` 服务 Default CLI；新增 `market_cli_runtime`（含 `install_root`、`strict`、`stage`、`publish_id`、`desired_clis: [{code, acli_pkg}]`、`bundle`），无市场 CLI 时为 `null`。 |

### 阶段二任务切片（T7–T11）

| 任务 | 交付与验收 |
| --- | --- |
| T7 · 可见性开关与入口门禁 | Avernet `managed_cli` 配置模型、`GET /openapi/v1/bots/market/clis/availability`、市场/技能集/交付 CLI 路由门禁、`CapabilitySetManager` 按 `visible` 显隐；企业扩展层 `prepub=true`/`prod=false` 配置与市场 CLI Tab/路由显隐。 |
| T8 · 存储扩展、指针表与 `CliBundlePacker` | `ObjectPresignPutCapability`、企业容器可达 OSS 预签名 `PUT`/`GET` 签名器、`ac_bot_cli_bundle` ORM/DDL/Simulator 迁移、`CliBundlePacker`（`execute-command` + `flock` + 500MB 上限 + 同 `bot_pk` 去重 + `Content-MD5` + 校验落库）。 |
| T9 · 本地盘装卸、发布冻结与 `verify` 回填 | `managed_delivery.py` 切 `/opt/agentclaw` 与队列清空异步封板（空集合清指针、失败告警重试）；`bot_build_service` 非阻塞冻结 `frozen_cli_codes`（快路径拷贝 `ac_bot_cli_bundle`）；`progress_sync_mixin` 在 `verify VALIDATING` 缺包时异步回填 `ac_bot_publish.ext.managed_cli`。 |
| T10 · `bootstrap-auth` 与 Bootloader Step 4.6 | `device_service_router` + `cli_bootstrap` 透传 `stage` & `publish_id` 下发 `market_cli_runtime` 并兜底冻结集 Passport 授权；Bootloader `configure_managed_cli_path.py` 置顶 `/opt/agentclaw/bin`、`start_service.sh` Step 4.6 安全解包 + staging 原子替换 + 差集增量 / 方案 A 兜底 + `verify`/`online` fail-closed。 |
| T11 · 跨仓回归与预发联调验收 | 覆盖线上关闭验证（市场隐藏 + API 403 + Default CLI 不受影响）、零市场 CLI 零影响、个人 Bot 批量合批封板与冷启动/差集恢复、服务 Bot 快路径与未封板自愈发布、回滚与 fail-closed 阻断、双仓单测/契约/架构门禁与独立 Review。 |

**T7 Avernet 实现。** 市场和工坊共用可见性探测，关闭时隐藏工坊 CLI，并用
标准 OpenAPI 权限码 `403000` 拒绝受管入口。Avernet 端点测试覆盖默认开放、
关闭、白名单放行及按认证身份判定。企业配置、市场 Tab、Gateway schema 和实际发布
需随企业扩展层集成验收。 [OpenAPI 契约](../../../apps/backend/docs/openapi-v1/README.zh-CN.md#cli-目录技能集成员与交付)

### 待外部核实项（不阻塞编码）

- 确认 ARCA Pod 的本地临时盘 `ephemeral-storage` 上限满足 `/opt/agentclaw` + 临时解压缓冲（建议 ≥ 2 GiB）。
- 确认 BaaS 发布编排在 `start_service.sh` 写 `FAILED` marker 并 `exit 1` 时能立即失败并透出可读错误原因。

---

## 阶段二架构收口修订（2026-12-07 v2）：引擎自治 `<bot-data>` OSS 持久化、三端边界与 AICoding 接入标准

> 本节取代上文阶段二初版中「Backend 编排 `CliBundlePacker` / `execute-command` 打包 / `ac_bot_cli_bundle` 物理表 / 预签名 `PUT`/`GET` / `bootstrap-auth` 下发 `market_cli_runtime`」及阶段一中的 `ac_bot_cli_installation` 期望态表方案。T7 可见性开关（`GET /openapi/v1/bots/market/clis/availability` 与 `managed_cli` 配置）保持不变。

### 1. 核心架构原则与三端边界

1. **控制面与数据面彻底解耦**：
   - **Backend（控制面）**：仅负责市场目录、技能集归属（`ac_skill_set_cli` / `ac_default_skillset_cli_exclusion`）、Passport `clis` 授权与 Owner/Caller 身份、异步交付队列（`ac_bot_cli_delivery`）、以及起容器/发布时的逻辑标识透传。**不再维护 `ac_bot_cli_installation` 和 `ac_bot_cli_bundle`，不感知底层存储（NAS/OSS），不进容器 `execute-command` 打包，不签发预签名 URL，不挂载 OSSFS。**
   - **Engine / Runtime（数据面）**：自治管理 CLI 在本地快盘（`/opt/agentclaw`）的运行、向平台挂载的读写 OSS 目录 `<bot-data>` 持久化单文件快照、发布版本快照冻结及冷启动恢复。
2. **三引擎范围与语义**：
   - **OpenClaw（ARCA）**：本轮完整落地引擎自治 `<bot-data>` OSS 持久化、发布版本冻结与冷启动恢复。服务 Bot 发布语义变更为：**发布时将 Draft 的市场 CLI 一并冻结带到 Verify 与 Online（含多实例灰度、Caller 独立实例与回滚）**。
   - **TeClaw**：**本轮零改造**。复用既有 `/api/v1/cli/acli/*` 与平台控制面；已确认 TeClaw 现有行为为首次创建生产态时随发布带入 `acli` 工具，后续发布保留生产态原有目录。
   - **AICoding**：**本轮由平台定义接入标准（见 §5），由 AICoding 引擎侧按契约独立适配**；OCB 中遗留的 `engine/aicoding` 代码不再维护。
   - **老 `cli_tools` 链路**：标记为 **Deprecated**，本轮保持既有代码只读不动、不再向新引擎扩展，待存量下线后另行清理。
   - **Default CLI**：保持现状不变，统一迁入 `/opt/agentclaw` 仍归后续 Issue [#4892](https://github.com/inclusionAI/Avernet/issues/4892)。

```mermaid
flowchart LR
    BE["Backend 控制面 (不碰 OSS)<br/>skill_set_cli / exclusion / delivery<br/>Passport grant & call-type<br/>POST /api/cli/acli/{install,uninstall}"] -->|"仅传 cli_code"| ADP["Engine Adapter (容器内)<br/>flock /tmp/agentclaw-cli.lock<br/>合并旧 NAS -> /opt/agentclaw<br/>打包 <=500MiB -> 写 OSS -> 清旧 NAS"]
    ADP -->|"顺序写单文件 + 原子更新指针"| DRAFT["&lt;bot-data&gt;/cli/draft/{engine}/<br/>cli-bundle.&lt;sha256&gt;.tar.gz<br/>cli-bundle.json"]
    DRAFT -->|"Build 发布冻结 (复制, 阻塞进行中交付)"| REL["&lt;bot-data&gt;/{version}/{engine}/cli/<br/>cli-bundle.&lt;sha256&gt;.tar.gz<br/>cli-bundle.json (不可变只读)"]
    DRAFT -->|"个人 / Draft 重启"| BOOT["Bootloader (start_service.sh)<br/>按 STAGE / MIGRATION_PATH 读 cli-bundle.json<br/>验 sha256 -> staging 原子解压 /opt/agentclaw"]
    REL -->|"Verify / Online 多实例灰度 / Caller / 回滚"| BOOT
    BOOT -->|"Verify / Online 损坏则 exit 1"| FAIL["阻断启动 (Fail-closed)"]
    BOOT -->|"成功 (个人/Draft 失败告警降级)"| RUN["PATH 置顶 /opt/agentclaw/bin<br/>拉起引擎服务"]
```

### 2. 已锁定的核心设计决策（v2 · Q1–Q9）

| 编号 | 决策契约 |
| --- | --- |
| **Q1 · 归档命名与原子写** | 采用不可变内容寻址归档 **`cli-bundle.<sha256>.tar.gz`** + 同目录极小指针文件 **`cli-bundle.json`**（字段：`schema_version: 1`、`archive`、`sha256`、`size_bytes`、`cli_codes`、`updated_at`）。完整写入新归档后再原子替换 `cli-bundle.json` 并清理旧归档；Bootloader 启动时直接依据 `cli-bundle.json` 校验 `sha256`，不回查 Backend。 |
| **Q2 · 路径布局与空状态区分** | 复用平台已按 `{entity_type}_{entity_id}/{bot_id}` 隔离挂载的读写 OSS 目录 `<bot-data>`（默认 `/home/admin/nfs/bot-data`，启用 home NAS 时 `/opt/nfs/bot-data`，淘汰 `bot_pk`）。Draft 路径为 **`<bot-data>/cli/draft/{engine}/`**；发布版本路径为 **`<bot-data>/{version}/{engine}/cli/`**（与现有 `MIGRATION_PATH` 同目录，天然支持多实例按各自版本灰度共存与回滚）。卸载最后一个 CLI 时保留空 `cli-bundle.json`（`archive: null`, `cli_codes: []`），以区分「已迁移且清空」与「从未迁移的老 Bot（无文件 → 走旧 NAS fallback）」。 |
| **Q3 · 移除 `ac_bot_cli_installation` 与离线写入策略** | Backend 移除 `ac_bot_cli_installation` 与 `ac_bot_cli_bundle`，装机事实由 Engine 实时保证。容器离线/未运行时，市场装卸、技能集 CLI 变更及含 CLI 技能集启停**直接报错拒绝**；停用技能集时同步下发 `uninstall` 并重打 Draft 快照，重新启用时再 `install`。 |
| **Q4 · 发布互斥与恢复失败策略** | 服务 Bot 发布 Build 前检查目标 Bot 无进行中的 CLI 交付任务（有则拒绝并提示稍后重试），随后由 `arca_snapshot_producer` 将 `cli/draft/{engine}/` 作为不透明目录原样复制到 `<bot-data>/{version}/{engine}/cli/`。源目录缺失或为空则跳过。Backend 拒绝符号链接、特殊文件及总大小超过 500 MiB 的目录，完整复制到同级临时目录后一次切换，失败保留已有版本目录。快照内部格式及 `sha256` 校验由 Engine（Adapter + Bootloader）负责。容器冷启动遇到已有快照但校验或恢复失败时：**Verify / Online / Caller 阻断启动（Fail-closed）**，**个人 Bot / Draft 允许降级告警启动**。 |
| **Q5 · 旧直连 ARCA 兼容** | 在直连 ARCA 的 `_do_allocate_nas()` 顺手补挂 `/opt/nfs/bot-data`；容器内若未检测到 `<bot-data>` 挂载点则退回旧 NAS 并告警不阻断。本 PR 交付运行时增量迁移。离线迁移作为独立工作项，验收后再下线旧 NAS fallback。 |
| **Q6 · 老 `cli_tools` 处置** | 本轮保持既有 `cli_tools` 代码只读不动、标明 Deprecated，不再扩展新引擎，后续另起 PR 清理。 |
| **Q7 · 打包安全边界与增量清理顺序** | 打包沿用 **500 MiB** 单包上限、禁止目录外符号链接逃逸校验、以及与 `acli install/uninstall` 共用的文件锁 `/tmp/agentclaw-cli.lock`。增量 API 遇到旧 NAS 市场 CLI 时，严格按 **「合并旧 NAS 市场 CLI 到 `/opt/agentclaw` → 执行本次 install/uninstall → 写新 `cli-bundle.<sha256>.tar.gz` → 原子更新 `cli-bundle.json` → 最后清理旧 NAS 市场 CLI 路径（不动 Default CLI）」** 顺序执行。 |
| **Q8 · 批量操作部分失败策略** | 技能集或 Manifest 触发多个 CLI 串行装卸时，若中途某一项失败，**保留已成功项（不回滚）、立即落盘当前快照、在 `ac_bot_cli_delivery` 标明失败项并提示重试**。 |
| **Q9 · AICoding 独立适配规范** | 本 Spec 单列 §5 引擎接入标准，由 AICoding 引擎侧按契约独立适配。 |

### 3. 控制面表与代码收口清单

| 侧别 | 保留 | 移除 / 瘦身 | 新增 / 改造 |
| --- | --- | --- | --- |
| **Avernet Backend** | `ac_skill_set_cli`、`ac_default_skillset_cli_exclusion`、`ac_bot_cli_delivery`、T7 可见性开关、Passport `clis` grant 与 `call-type`、`ArcaAcliPort` | 移除 `ac_bot_cli_installation`（期望态表）、`ac_bot_cli_bundle`（物理指针表）、`bundle_packer.py`（`execute-command` 打包）、`ObjectPresignPutCapability`、`AGENTCLAW_MARKET_CLI_RELEASE` 及 `bootstrap-auth` 中的 `market_cli_runtime` | 离线写入拒绝守卫；停用技能集同步发 `uninstall`；Build 前进行中交付检查；`arca_snapshot_producer` 将不透明目录 `cli/draft/{engine}/` 原样复制到 `{version}/{engine}/cli/`；直连 ARCA `_do_allocate_nas` 补挂 `/opt/nfs/bot-data` |
| **OCB Engine Adapter & Bootloader（OpenClaw）** | `/opt/agentclaw` 目录与 `PATH` 置顶配置、`flock /tmp/agentclaw-cli.lock`、500 MiB 与符号链接安全校验 | 移除 `restore_market_clis.py` 中回查 Backend 拿预签名 URL 的逻辑 | Adapter 在 `install`/`uninstall` 时合并旧 NAS → 快盘 → 写 `<bot-data>/cli/draft/{engine}/cli-bundle.<sha256>.tar.gz` + `cli-bundle.json` → 清旧 NAS；Bootloader Step 4.6 按 `STAGE` / `MIGRATION_PATH` 直接读 `<bot-data>` 下 `cli-bundle.json` 验 `sha256` 解压恢复 |
| **独立工作项 · Backfill** | — | Backfill 完成并验收后下线旧 NAS fallback | 离线脚本批量扫描存量 NAS 市场 CLI → 打包写入 OSS `{entity_type}_{entity_id}/{bot_id}/cli/draft/{engine}/`（含 `cli-bundle.json`） |

### 4. 修订后的任务切片（T8'–T11'）

| 任务 | 交付与验收 |
| --- | --- |
| **T8' · Backend 控制面瘦身与发布快照复制** | 移除 `ac_bot_cli_installation`、`ac_bot_cli_bundle`、`bundle_packer.py`、`market_cli_runtime` 等旧 Phase 2 耦合代码；补齐容器离线拒写、停用技能集发 `uninstall`、部分失败幂等重试、Build 前进行中交付拦截、`arca_snapshot_producer` 复制 CLI 快照目录及直连 ARCA 补挂 `/opt/nfs/bot-data`。目录复制的约束见 [Service Bot 发布边界](../../../apps/backend/src/agentclaw/community/core/service_bot/README.md#market-cli-publication)。 |
| **T9' · OpenClaw Adapter 增量合并与 `<bot-data>` 持久化** | Engine Adapter 统一装盘 `/opt/agentclaw`，持 `/tmp/agentclaw-cli.lock` 执行「合并旧 NAS → install/uninstall → 写 `cli-bundle.<sha256>.tar.gz` → 原子更新 `cli-bundle.json` → 清理旧归档与旧 NAS 市场目录」（含空集合写空 `cli-bundle.json` 与无 `<bot-data>` 降级保护）。 |
| **T10' · OpenClaw Bootloader 自治恢复** | `start_service.sh` Step 4.6 按 `STAGE` / `MIGRATION_PATH` 自动定位 `<bot-data>/cli/draft/openclaw/` 或 `<MIGRATION_PATH>/cli/`，读 `cli-bundle.json` 校验 `sha256` 并原子解压至 `/opt/agentclaw`（Verify/Online/Caller fail-closed，个人/Draft 降级告警，无 `cli-bundle.json` 兼容旧 NAS fallback）。 |
| **T11' · 预发全链路验收** | 在预发实机验证个人 Bot 增量迁移与重启、服务 Bot Draft → Verify 首发/升级 → Online 多实例灰度（v3/v4 共存）→ Caller 独立实例 → 回滚、以及 TeClaw 零回归。 |

---

### 5. Engine 侧托管 CLI 接入标准（面向 AICoding 等独立演进引擎）

> 本节严格区分**平台必达契约（WHAT）**与**参考实现（HOW）**。Backend 仅验收以下 4 条外部契约目标，**不关心也不约束引擎内部的安装路径、存储介质、打包格式或恢复机制**。

#### 5.1 必达契约（Contract · 所有接入引擎必须满足）

1. **控制面 HTTP 接口契约**：
   - 暴露标准 ACLI 异步操作端点（路径前缀可按引擎注册，如 `/api/cli/acli/*` 或 `/api/v1/cli/acli/*`）：
     - `POST .../install`（入参仅裸包名 `{"name": "<cli_code>", "async": true}`）
     - `POST .../uninstall`（及幂等精确卸载）
     - `POST .../{install,uninstall}/cancel`
     - `GET .../operations/{id}`（返回标准异步操作状态信封）
     - `GET .../tools`（返回当前容器**实际已装**的市场 CLI 清单——作为 Backend 查询装机事实的唯一数据源）
   - 引擎能力表中声明 `CLI_ACLI_*`；镜像未预装 `acli` 时允许按需下载就绪。
2. **运行时可执行性与隔离目标**：
   - `install` 成功后，Agent 及其拉起的执行子进程（如 Relay）能直接按命令名从 `PATH` 调用，且出站请求可正常走通容器代理的 `AgentPass` / `x-caller-token` 凭证注入；
   - `uninstall` 成功后该命令不可再调用，且**不得破坏系统 Default CLI**。
3. **单容器持久化目标（个人 Bot / 服务 Bot Draft）**：
   - 已安装的 CLI 在容器重启、迁移或重建后**必须保留**；已卸载的 CLI 在重启后**不得复活**。
4. **服务 Bot 发布、多实例与回滚目标**：
   - **发布冻结**：服务 Bot 从 Draft 发布版本 `V{N}` 至 Verify / Online（含多实例扩容、Caller 独立实例）时，目标容器必须带入发布时刻的 CLI 集合，且此后 Draft 继续增删 CLI **不得污染已发布的 `V{N}`**；
   - **多版本灰度共存与回滚**：`V2` 与 `V3` 多实例共存时，各实例按各自发布版本独立运行互不干扰；回滚至 `V2` 时能还原 `V2` 对应的 CLI 集合；
   - **发布态失败保护**：Verify / Online / Caller 启动恢复 CLI 失败时须阻断启动（不带病上线）。

#### 5.2 参考实现（Optional Reference · OpenClaw 做法，不强制）

若引擎同样挂载了平台读写 OSS 目录 `<bot-data>`（`/opt/nfs/bot-data` 或 `/home/admin/nfs/bot-data`），可直接参考 OpenClaw 的实现以降低接入成本；若引擎有独立存储/Fastdisk 方案，自行实现满足 §5.1 即可：

- **本地快盘运行**：安装于 `/opt/agentclaw`（`bin/` 排 `PATH` 第 1 顺位、`/home/admin/.agentclaw/bin` 排第 2 顺位，`lib/` 与 `acli-home/.acli/tools` 均在其下），单机操作回执放 `/tmp/agentclaw-cli-operations` 避免混入归档。
- **单文件快照持久化**：通过 `ismount` 确认 `<bot-data>` 为真实挂载点后，持 `/tmp/agentclaw-cli.lock` 打包 `cli-bundle.<sha256>.tar.gz`（≤ 500 MiB、拒绝越界 symlink）并原子更新 6 字段 `cli-bundle.json`（`schema_version: 1`、`archive`、`sha256`、`size_bytes`、`cli_codes`、`updated_at`）；Draft 落 `<bot-data>/cli/draft/{engine}/`，发布版本由 Build 复制至 `<bot-data>/{version}/{engine}/cli/`；卸光最后一个 CLI 时保留空 `cli-bundle.json`（`archive: null`）。
- **冷启动恢复与旧 NAS 迁移**：启动按 `MIGRATION_PATH` 或 Draft 路径校验 `sha256` 原子解压至 `/opt/agentclaw`；增量装卸时若尚无合法 `cli-bundle.json` 则先合并旧 NAS 市场 CLI、确认新指针落盘后再清理旧 NAS 市场目录（保留 Default CLI）。
