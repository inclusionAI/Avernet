# 多协作模式：现状与设计依据

- 调查日期：2026-12-07。
- 基线：`68e0124da9b3cec41790e5522b9e72a7d0f2c93f`。
- 方法：本地契约、源码及测试用例静态阅读；**没有执行测试、数据库迁移或真实 Bot 验证**。
- 对应方案：[spec.md](spec.md)。本记录中的现状不等于新方案已经实现。

## 1. 当前 ProductProfile 并不是可任意输入 DSL 的入口

证据：

- [ProductProfile](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile.py)：定义态为 `id/name/composition/stages`。
- [ProductProfileServiceProtocol](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/contracts.py)：`create_product_profile(name, stages)` 不接受调用者 composition。
- [默认 composition](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/configuration.py)：固定创建交互式 `MultiRollout NEST Swarm`。
- [Profile config codec](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/profile_config_yaml.py)：封闭的 `product-profile/config@2`；兼容读取 `@1`，不接受任意新键。
- [当前行为契约](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md#multirollout-nest-swarm-default-creation)：静态 YAML DAG、每个 Stage 选一名 Bot；失败等待人类反馈；默认创建策略包含最多 500 个总 rollout 等预算，并非本需求的新默认值 5。

初稿设计影响（API 选择已由第 10 节修订）：不能修改旧 default_composition、让旧 codec 接受 DSL，或把新并行根 rollout 语义塞进旧策略。初稿选择新增 config schema、独立 Service API 和执行路径；当前方案改为既有创建方法增加可选参数，仅内部定义/执行隔离，旧 Profile 不自动升级。

## 2. 现行关系存储以单 current rollout 为读写中心

证据：

- [关系模型](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/product_relational_models.py)与[DDL](../../src/agentclaw/community/core/task/context_collab/sql/2026_11_27_product_relational_storage.sql)：存在 Profile、Collet、ColletRollout、StageRollout、Event；rollout 已有 `predecessor_id`；StageRollout 暂无独立 Task/dispatch 关系。
- [successor writer](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/product_successor_writer.py)：基于最大 ordinal 取前驱并更新 `current_rollout_id`，不支持本需求的多条独立根链。
- [query 实现](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/service.py)：`all_rollout=true` 返回历史，`false` 返回持久化 current 指针，不是每条根链各自最新结果。
- [storage contract](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md)：业务 CAS 使用 `context_version`；普通关联用索引和应用完整性校验，不建物理外键。
- [业务历史测试](../../tests/community/repository/task/context_collab/product_relational/test_business_history.py)：首轮一个 rollout；Collet 的 `collab_context_id` 与物理整数主键不同；只读查询不写库。

设计影响：新查询不能用 `MAX(id)`/最大 ordinal/单个 current 指针代替根链遍历；新旧读写仓库必须隔离。

## 3. `ac_context_collab_task` 已经存在

证据：

- [Task DDL](../../src/agentclaw/community/core/task/context_collab/sql/2026_11_13_context_collab_task.sql)。
- [ContextCollabTaskModel](../../src/agentclaw/community/core/task/context_collab/l4_context_primitives/persistence/models.py)：已有数值物理主键，以及字符串 `task_id/collab_context_id/parent_task_ref`、`task_version/task_data`。
- [L4 Task](../../src/agentclaw/community/core/task/context_collab/l4_context_primitives/task.py)：独立工作目标与 revision，不是 A2A attempt；有既有状态、Event provenance 和严格反序列化契约。
- [L4 Task loader](../../src/agentclaw/community/core/task/context_collab/l4_context_primitives/persistence/task_storage.py)：验证根 Task 指针、父链及 Work Event 证据。
- [storage contract](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md)：当前 Product 根不会被普通 L4 Work loader 当作独立 L4 工作上下文继续写入。

设计影响：不能重新 CREATE 同名表、重命名/清空旧表，或把新结构写给旧 Task decoder。新任务契约须显式区分 schema/执行引擎；使用兼容增量列与隔离的 codec/repository；保留旧 Task 生命周期。

## 4. 当前可读派发文本不是 TaskHandoffPayload

证据：

- [Stage 输入契约](../../src/agentclaw/community/core/task/context_collab/l5_methods/README.md#stage-dispatch-input)与[renderer](../../src/agentclaw/community/core/task/context_collab/l5_methods/stage_task_input.py)：包含任务、直接前驱产物、验收标准以及 `context-collab-report` 提示。
- [runtime contracts](../../src/agentclaw/community/core/task/context_collab/l5_methods/rollout_contracts.py)：`StageRecord.attempt` 与 `SessionRoute.run_id/session_id` 是不同身份；底层执行端口接收文本。
- 当前 `context_collab` 未定义 `TaskHandoffPayload`（按 Python 类名/引用搜索）。
- [文件 handoff 测试](../../tests/community/repository/task/context_collab/product_relational/test_file_artifact_handoff.py)、[Stage 输入测试](../../tests/community/core/task/context_collab/product_profile_service/test_stage_input.py)：约束文件产物真实 `artifact_id` 与文本输入。

设计影响：新增 L4 结构化交接对象，交接对象是身份、能力说明和上下文快照的权威来源；渲染出的文本才送到 Bot。旧 renderer/旧报告协议不改；新 skill 能力需要新协议落地，不能宣称已有 skill 自动支持 attempt/report-next。

## 5. 外部发送、恢复与 G2 不能直接复用为新模式控制器

证据：

- [L1 send 语义](../../src/agentclaw/community/core/task/context_collab/l1_interoperate_deliver/README.md#send-retries-and-message-identity)：每次发送调用生成新消息 UUID；一次调用内部重试复用该 UUID；独立调用不能假定幂等。
- [Event intent ledger](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/runtime_intent_ledger.py)及[现行恢复契约](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md#implemented-recovery-boundary-and-explicit-gaps)：lease/fence、真实 route、unknown delivery 都需持久化事实。
- [G2 harness 契约](../../src/agentclaw/community/core/task/context_collab/g2_keep_reliable_live/harness/README.md)：当前依赖单 current rollout 与原 Product interaction；不能自然监督多根链。

设计影响：新 dispatch 是持久化执行尝试，而非一次 HTTP 网络请求；UNKNOWN 不得被普通失败预算触发重发；引擎需要显式宿主调度。现行 G2 扫描/worker 对新 Collet 必须先按引擎排除，不能两个控制器同时修复。

## 6. 适用架构与 ADR

- [架构宪法](../../../../docs/arch/arch.rules.md)：L4 不依赖 L5/L6，L5 不依赖 L6；Service API / Plugin API 分离、DI 装配、显式契约、隔离测试。
- [CI 约束](../../../../docs/arch/ci.enforce.md)、[Context Boundary](../../../../docs/arch/context-boundary-format.md)、[Protocol tests](../../../../docs/arch/protocol-contract-tests.md)。
- 已检查[仓库 ADR 索引](../../../../docs/adr/README.md)及[Backend ADR 索引](../../docs/adr/README.md)，未找到直接规定协作 DSL 的已接受 ADR。不把 Skill 生命周期 ADR 推广为 Task/rollout 的正式契约。
- 本方案仅为模块内 proposed spec，不修改任何已接受 ADR，也不把未来存储/运行态写进当前权威 README。

## 7. 未验证范围

以上测试均为阅读证据，非本次执行结果。未验证目标 MySQL/OceanBase 的实际表结构、增量 DDL/锁行为、公开招募与群聊 provider、规划 Agent、skill 安装/激活、宿主 worker、企业集成或线上状态。实施前按 [plan.md](plan.md) 完成对应契约及验证。

## 8. 追加需求的方案修订（2026-12-07，表名/存储范围已由第 9 节修订）

- 用户要求派发指令中的几个 skill 名称可配置：修订为稳定操作槽位 → 平台 skill 名称/精确版本绑定；实际绑定在新 Collet 准入时解析、冻结到 execution snapshot，派发时进入 TaskHandoffPayload；不修改旧 renderer 或实际 skill 管理行为。
- 用户要求新增 `ac_context_collab_product_profile_template`：推翻初稿中“首版可仅使用内置 catalog、不要求模板表”的范围选择，将系统模板持久化、精确版本读取及四模板幂等显式安装列为首版必需；公共定义包不再作为数据库缺行时的运行 fallback。
- 补充阅读 [Skill Center 规则](../../src/agentclaw/community/core/skill_center/AGENTS.md)：名称冲突、来源解析及真实安装/激活不能由配置字符串证明；本补充不改变其既有生命周期。
- 在当前源码/SQL/测试的静态文本引用搜索中未发现该模板表名；这不是对实际部署数据库的 schema 验证。本次只修订 spec/plan/导航，未创建表、修改配置或安装 skill。

## 9. 模板表改名与来源/产品归属（2026-12-07）

- 用户要求将第 8 节的历史表名统一改为 `ac_context_collab_collaboration_template`，并增加字段区分系统定义与产品自定义；第 8 节的旧名称/仅系统模板范围不再作为当前方案，原始追加需求与搜索证据保留。
- 当前方案采用必填 `origin: system | product_custom`，共表保存两类定义；配套非 NULL `owner_product_key`（system 为空字符串，product_custom 为有效产品键），以完整命名空间联合唯一键保障系统记录唯一性及同名产品模板隔离。
- ProductProfile 当前源码仅有 id/name/composition/stages，不能假定已有可用的独立产品归属字段；因此当时方案由新 API 显式引入经 G1 验证的 product_key 上下文并冻结到 config@3（API 入口现已由第 10 节改为现有方法的 collaboration.product_key），旧模型不变。不新建产品注册表，不把可变展示名/单个 Profile ID 当产品键；宿主缺少可核验授权绑定时拒绝产品自定义模板操作。
- 同步修订模板值对象、Profile 选择/快照、权限/版本/初始化、索引、传播和验收；同名系统/产品模板必须显式选择来源，不互相覆盖或 fallback。inline DSL 不自动登记模板；skill 名称可配置与冻结规则不变。
- 本次仍为文档提案，不代表已新增 origin/产品授权接口、数据库字段或完成源代码/目标数据库验证。

## 10. 复用 ProductProfileService，不新增产品 API（2026-12-07）

本次源码复核 checkout：`bc2009f2a12f48300aadb566b4a2c78d3cd31356`；保留文首首轮基线，不以本次阅读重写原始证据。

- 用户明确要求在现有 create_product_profile 与 create_product_collet 各新增一个支持协作模板/DSL 的参数，而不是独立 Service API/DTO/路由。该要求替代初稿的独立入口选择，不撤销新执行实现、codec/存储隔离和旧调用兼容要求。
- 本次复读 [现有 Protocol](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/contracts.py)、[实现](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/service.py)、[HTTP 请求/路由](../../src/agentclaw/community/adapters/http/task/product_profiles.py)和[当前创建/查询契约](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md#creation-queries-and-revision-metadata)：两个方法当前分别仅收 name/stages 与 profile_id/content；请求模型 extra=forbid，stages 非空；query_collet_rollout 默认 all_rollout=True，False 使用单 current 指针。Profile 当前是 scope/name 幂等；创建 Collet 没有调用者幂等键，日志中的服务端 operation_id 不能用于跨调用去重。
- 当前 ProductProfile/Collet/ColletRollout 是严格的旧领域类型，不能把任意 DSL、新聚合状态或多根 current 投影直接塞给旧 decoder/asdict。当前方案在同一方法和 response codec 明确增加 DSL 判别分支，旧类型/旧响应不变；不把参数/结果类型演进误称为无需更新契约。
- 新参数拟名 collaboration，keyword-only、默认 None；Profile 保存默认协作配置，Collet 可覆盖本实例而不回写 Profile。旧 Profile 的显式 DSL 覆盖也生成新引擎 Collet，所有后续操作必须依据实例持久化 engine 分流，不能仅用父 Profile 判定。
- 创建幂等修订为可选 collaboration.request_id，仅 DSL Collet 使用；不为旧调用增加强制键。查询复用原方法：DSL False 为各根 heads、True 为历史，默认值及旧实例语义不变。不新增查询 API 或公开分页参数；内部有界完整读取。
- 仅修改本专题 spec/plan/research 和 specs 索引；未改变上述 Protocol、HTTP、源码、SQL、配置或实际部署。本次静态阅读不构成新方法参数或结果分支已经实现的证据。


## 11. 开发测试接续（2026-12-08）

用户授权实施后，从 `6872617c01cd4836745021ff3ed2c7a84a214845` 工作区开发；本节不重写此前“设计未实施”的日期化证据。新定义、执行、SQL、同 API 分流与技能绑定已写入源码，实际测试、失败修复、宿主/目标数据库缺口和 durable knowledge 链接集中见 [implementation.md](implementation.md)。未创建合入/部署证据，也未访问任何线上数据库或私有宿主服务。
