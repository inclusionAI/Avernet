# 实施与验证记录（2026-12-08）

## 交付状态与范围

本记录接续 2026-12-07 的设计记录，不把原来的文档检查改写成实施证据。
用户本次授权开发与测试。起始源码为 `6872617c01cd4836745021ff3ed2c7a84a214845`，
开发测试阶段交付在工作区；随后用户另行授权 commit/push，实际提交以 Git 历史为准。
未创建 PR，未执行生产或预发数据库操作，未部署。

**已实现公共可选引擎及本地契约**。真实宿主能力、技能发行/激活、目标数据库验证
仍是上线前置条件，不能将 recording-host/SQLite 结果写成已完成线上切换。
完整设计的所有外部验收项并未因此全部关闭。

**后续变更（2026-12-09）**：产品 ACL / 安装者白名单已移除，新 Skill 绑定只配置名称；
历史交付表保留原貌，当前行为及验证见文末“配置简化”章节及其契约链接。

## 实现入口

| 层/边界 | 交付内容 |
| --- | --- |
| 既有产品 API/HTTP | 两个创建方法追加 keyword-only `collaboration=None`；原 URL、必填 stages 字符串、旧结果和默认值保留；支持 config@3 默认/完整覆盖，按真实 Collet engine 分流查询、交互、审核和 Stage 消息 |
| L6 定义 | 非 eval parser、参数/引用/类型/拓扑/展开预算检查、canonical IR/digest、独立 config@3 codec、四个精确系统模板与产品自定义模板 |
| L6 模板管理 | 新表 origin/非 NULL 产品归属/联合唯一键；两类管理授权，显式原子系统安装、DRAFT revision CAS 编辑/校验发布、下线、同版本不可变和精确选择；无启动 seed/代码 fallback/新 CRUD API |
| L5 执行 | 独立持久化 interpreter、显式 MethodExecutorRegistry，sequence/parallel/map/nested multi_rollout、static DAG stage_body、Agent/current-worker 两类动态规划 |
| L4 交接 | TaskHandoffPayload：真实 Task/attempt、目标/验收、依赖产物引用、冻结技能名称/精确版本/来源、执行上下文、仅分布式的 relay grant，以及确定性中文指令 |
| 运行态 | Stage active Task；同目标失败只增 dispatch；目标变化增 Task；逐成员投递、真实 route/shared group session 检查、UNKNOWN 不自动重发、原 operation 显式 reconcile、取消回执/租约/fence、预算和 deadline |
| 干预/读取 | 每根 successor 链、精确 Task 干预与静态依赖失效/延迟重建、动态后续计划废弃/重新提案；False 按根 ordinal 返回各根最新 head，True 默认返回全部历史，DSL 单 current 指针为 null |
| SQL/隔离 | 仅增量修改已有 Task/产品树；新增 template/dispatch 表；新 journal/receipt 命名空间、锁/CAS、完整链/身份/摘要检查、一致性有界完整读取；旧 reader/G2 扫描排除新实例，旧 config 维护 writer 拒绝降级 DSL Profile |
| DI/宿主 | 懒加载 TaskConfig 及可信产品/模板授权、可配置技能绑定；显式 `CollaborationWorker.run_once` DI 出口；无能力的公共默认拒绝 DSL Collet 准入 |

可复用契约入口：

- [定义与编译](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_dsl/README.md)
- [持久化、配置、部署顺序](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md)
- [执行/恢复/宿主调度](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/EXECUTION.md)
- [TaskHandoff 与 skill 命令](../../src/agentclaw/community/core/task/context_collab/l4_context_primitives/TASK-HANDOFF.md)
- [增量迁移](../../src/agentclaw/community/core/task/context_collab/sql/2026_12_08_collaboration_dsl.sql)

## 实际验证

所有持久化行为测试使用隔离的真实 SQLite；出站能力使用记录调用的宿主，
不访问私有服务。contract suite 通过 `world` 绑定真实 consumer 并核对宿主实际调用。

| 验证 | 结果 |
| --- | --- |
| 初次相关旧/新产品回归 | 981 通过，2 个旧 API/schema 集合断言失败；按新可选参数/可空字段更新契约断言后重跑 |
| 相关产品、multi_rollout、关系仓库、初版 DSL 与宿主契约回归 | 999 通过；后续增强另见下行 |
| 最终 DSL/宿主契约 suite | **71 通过**，19 warnings；含 parser/预算/参数、四模式、嵌套 stage_body/open-parallel/map、SQL 重启、幂等、并发/回滚、UNKNOWN/reconcile/cancel、冻结配置/下线、依赖失效、HTTP/DI 配置、既有认证/参数顺序与 SQLite 增量升级 |
| 上述新增执行/定义/存储及 L4 handoff 范围覆盖率 | **86.69%**（2051 statements，1778 覆盖、273 未覆盖；终端四舍五入为 87%）；不是线上覆盖或全故障点穷举证明 |
| 架构 + DSL/宿主契约 + L4 schema 早期组合回归 | **583 通过**；当时 DSL 为 65 项，后续补充项包含在最终 71 项中 |
| 存储/产品关系仓库与 DSL/宿主契约回归 | **737 通过**，19 warnings；随后维护 writer 保护另有专项和最终组合回归 |
| 最终维护 writer/既有 actor-scope 专项 | **68 通过**，19 warnings；包含旧跨 scope/lifecycle config 写入不变，以及拒绝对 DSL engine 行写旧 config |
| 第一轮完整 Backend CI | 34711 通过、13 skipped 后因旧 L4 Collet 字段集合断言失败而停止；已同步新增可空字段及 Task 列断言，不隐藏失败 |
| 完整 Backend CI 重跑 | **38185 通过、43 skipped、13 subtests passed**，786 warnings，869.42 秒；case gate 100%，整体行覆盖 **90.79%**，CI gate 通过；之后的收尾变更以最终组合回归复核，不混称同一次运行 |
| 收尾相关域 + 完整 architecture 组合 | **3044 通过**，120 warnings，123.31 秒；对最终源码运行 context_collab core/repository、宿主契约及完整 architecture |
| 收尾期间的测试失败 | 新增 Stage limit 用例初稿误把整个 Stage 字典传作 ID，专项为 69 通过/1 失败，已运行的组合为 3041 通过/1 失败；修正为 Stage 标量 ID 后，新增边界覆盖的专项 71 项与下一轮组合 3043 项均通过。最终组合另见上一行 |
| 代码质量 | **55 个**修改/新增 Python 文件 ruff check 通过；其中 54 个 format check 通过（既有 architecture registry 保留原布局，不做无关整体格式化）；新增/修改源码最多 915 行；git diff --check 通过；新增/变更的 Markdown 链接目标 24 个检查通过。旧文档既有失效链接未扩大到本次修改 |

复现（`apps/backend`）：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q \
  tests/community/core/task/context_collab/collaboration_dsl \
  tests/community/contracts/test_collaboration.py

DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -n 4 --dist loadfile \
  tests/community/core/task/context_collab \
  tests/community/repository/task/context_collab \
  tests/community/contracts/test_collaboration.py \
  tests/community/architecture

DEPLOY_PROFILE=test COVERAGE_FILE=/tmp/avernet-collab-delivery-coverage \
  .venv/bin/python -m pytest -q \
  tests/community/core/task/context_collab/collaboration_dsl \
  tests/community/contracts/test_collaboration.py \
  --cov=agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl \
  --cov=agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime \
  --cov=agentclaw.community.core.task.context_collab.l5_methods.collaboration_runtime \
  --cov=agentclaw.community.core.task.context_collab.l4_context_primitives.task_handoff \
  --cov-report=term --cov-report=xml:/tmp/avernet-collab-delivery-coverage.xml

PATH="$PWD/.venv/bin:$PATH" BACKEND_CI_SKIP_INSTALL=1 \
  BACKEND_CI_PYTEST_WORKERS=4 bash scripts/ci_test.sh --base HEAD --head HEAD
```

使用已安装的锁定 venv，不关闭测试/覆盖阈值。上述完整 CI 执行时工作区尚未提交，
`HEAD..HEAD` **没有提交差异**，因此该次 changed-line gate 不能证明当时工作区差异覆盖；
新增实现的 86.69% 范围覆盖另用独立 coverage 文件测得。完整 CI 的整体覆盖/用例终态
单独记录，不能混称“提交差异 gate 已验证”。

## 验收边界与未验证项

- **A1/A2/A3/A6/A7/A9/A10/A12/A15/A17**：主路径及关键拒绝/隔离行为有本地测试。
  A1 不代表任意自定义模板能通过；必须满足有界参数/类型规则。动态 swarm 的扩展
  走 typed stage modes，`stage_body` 首版限定 static_dag；新增 operator 必须同时实现
  compiler 规则和 executor，不支持 DSL 动态导入代码。
- **A4/A5/A11/A14**：recording-host 契约证明消费侧真实经过招募、规划、共享会话、
  逐成员投递、可信验收/原 operation 恢复等协议；不证明任何线上 provider 实现与其一致。
  尚未做所有网络/进程/数据库故障点的穷举或长时间负载测试。
- **A8**：stage=3、持久全局预算、命令重放/并发恢复已覆盖关键边界；不把这些用例
  宣称为所有嵌套预算组合的形式化证明。
- **A13/A16**：实际 SQLite 创建/升级、原行保留、可空兼容与模板授权/发布/下线/
  命名空间已验证；MySQL/OceanBase 只做 DDL/ORM 形状检查。当前环境无 mysql/docker
  可执行工具，也没有获配目标数据库，未执行目标 DDL、并发锁或真实 schema 核对。
- **真实宿主接入未执行**：需实现并绑定 CollaborationHost、为各可信 tenant/env
  调度 run_once，以及提供经过 Bot 认证的 task_commands skill bridge。旧 owner-derived
  progress ingress 不会被复用为 Bot 身份。系统/产品模板显式安装授权、实际 skill
  发布/分发/激活、真实 Agent/搜推/招募/群聊/文件产物验收须在宿主单独验收。
- 未新增自动接管 DSL 的旧 G2 harness；旧扫描明确隔离。宿主监督通过既有 engine-aware
  门面处理各 head，不能让不识别新引擎的 worker 连接数据库后接管。
- 默认宿主拒绝新 DSL Collet 准入。缺配置/能力时不降级旧执行器、不产生伪成功或假会话。
  SQL 文件存在不等于已经执行；示例 center:// 名称不等于已发行或激活。

这些部署/集成限制保留在 owning README 中，不仅放在本次报告。没有合入、宿主集成
或部署证据时，本方案不能标注为“生产完整验收完成”。

## 后续调整：任务派发表命名（2026-12-08）

按用户要求，派发表最终命名为 `ac_context_collab_task_dispatch`。本次同步更新
ORM 映射、首次增量迁移的 CREATE TABLE/四个索引目标、设计中的表清单与
[持久化说明](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md)。
字段、索引名称、Task/attempt 身份及执行逻辑不变；新增表总数仍为两张。
持久化说明保留已按旧表名建表环境的显式 RENAME 步骤，禁止启动时自动改名、
重复执行基线迁移或另建空表替代原有派发历史。

实际验证：新增 SQLite 建表名回归在改名前失败，改名后与 DSL、宿主契约及
context_collab 关系仓库组合测试 **741 通过**、19 warnings（94.70 秒）；MySQL
迁移形状检查包含在上述测试中。两处修改的 Python 文件 Ruff check/format check、
README 相对链接与 SQL 表名/四个索引目标检查、`git diff --check` 均通过。
未重跑完整 Backend CI；未执行目标 MySQL/OceanBase DDL、未操作线上数据库，
开发验证阶段尚未 commit/push；随后用户授权提交与推送，实际提交以 Git 历史为准。

## 后续调整：DSL 参数简化（2026-12-08）

按用户要求收敛两个定义态参数：

- 静态 `swarm` 的参数由 `workflow` 改为 `stages`。只改调用参数名；
  `bindings.workflow`、`{"stages": [...]}` DAG 数据结构及既有必填 stages YAML
  到绑定的转换不变，避免引入第二项无关输入迁移。
- 新 `multi_rollout` 仅保留 `max_rollout_num`，根候选与嵌套候选都直接按该数量
  创建；模板、DSL 入参和新 IR 不再接受/生成 `initial_rollout_num`。
  workflow/central 默认 5，distributed 默认 1，Stage/全局预算继续约束展开。
- 三个受影响系统模板升级为 workflow@2、relay_central@2、relay_distributed@2；
  open_discuss@1 不变。安装器沿用精确版本不可变与幂等规则，不覆盖 @1 数据行。
- 新编译结果选择 swarm@2/multi_rollout@2 方法；内部只读兼容历史已冻结的 v1
  IR，保留其静态 workflow 字段与原初始候选数。旧 Profile/Collet 的完整定义、
  摘要与执行快照不做自动重写；旧定义重编译须迁移到新参数/模板版本。
  legacy config@1/@2、HTTP 方法/路径和数据库 schema 不变。

可复用契约已同步到 [定义与参数](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_dsl/README.md#static-stages-and-candidate-count)、
[解释器版本语义](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/EXECUTION.md#execution-and-recovery)
及 [显式模板安装边界](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md#configuration-and-deployment-boundary)。
本方案 spec 的示例与 §5.1 同步为新定义；此前实施记录仍保留为各次验证的历史证据。

### 实际验证

- 修改前的新编译约束测试：7 失败、24 通过；旧实现上的 DSL/宿主组合为
  7 失败、73 通过，失败均对应本次要改变的参数/版本行为。
- 实现后 DSL/宿主组合先为 80 通过；补充历史冻结定义兼容用例后，最终为
  **84 通过、19 warnings**（10.97 秒）。覆盖新 stages 参数、旧参数拒绝、
  多根/嵌套候选数、历史 v1 Profile 继承/worker 恢复，以及新旧模板共存且不覆盖。
- 协作域、关系仓库、宿主契约及完整 architecture 组合：
  **3057 通过、120 warnings**（182.26 秒）。warnings 为现有依赖弃用、
  字段遮蔽和既有字符串转义告警，不当作真实网关或宿主验收。
- 10 个新增/修改 Python 文件 Ruff check 与 format check 通过；全部不超过
  1000 行；修改文档相对链接/锚点及 `git diff --check` 通过。

复现（`apps/backend`，使用已有锁定 venv）：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q \
  tests/community/core/task/context_collab/collaboration_dsl \
  tests/community/contracts/test_collaboration.py

DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -n 4 --dist loadfile \
  tests/community/core/task/context_collab \
  tests/community/repository/task/context_collab \
  tests/community/contracts/test_collaboration.py \
  tests/community/architecture
```

### 未执行边界

本轮未运行完整 Backend CI/覆盖率 gate，未操作目标数据库或安装线上模板，
未执行真实宿主/Bot/技能链路。上述验证阶段尚未提交或推送；随后用户授权提交与
推送，实际提交以 Git 历史为准。以上通过结果不代表线上已升级；使用新模板仍须
由授权安装者显式安装对应 @2 版本。

## 后续调整：平台代理待办的空间候选约束（2026-12-09）

> **已被下文“候选范围 Hook”方案替代**：本节保留先前未提交的 `space_id`
> 直连尝试及当时的测试证据，不代表当前接口/领域依赖，也不代表该尝试已发布。

起始 public HEAD 为 `e7b631160a`；本次只交付工作区实现与测试，未执行
commit/push、PR、目标环境数据库操作或部署。此前的实施/发布记录仍描述各自时点。

### 实现与传播范围

- Todo facade 从持久化 `Todo.space_id` 传入既有
  `create_product_collet(..., mode="platform_auto", space_id=...)`，不从任务正文、
  浏览器执行者选择或助手建议推断空间。该参数对代理模式必需，对 manual 禁用；
  ProductProfileService Protocol、实现和签名契约测试同步演进，HTTP 路由未增加。
- pending JSON 与激活后的 DSL snapshot 冻结同一空间；相同创建收据更换空间会冲突。
  创建、后台决策恢复和准入复用当前 `SpaceAccessServiceProtocol` 的创作者成员校验，
  不复制角色/权限算法。没有新增 SQL 列或自动迁移。
- G1 的 scoped Host wrapper 统一传递范围并验证选人，不把空间隔离仅写成提示词。
  `CollaborationHost.require` 追加 keyword-only `space_id=None`，execute payload 和
  TaskHandoff execution context 携带冻结空间；DI 复用 BotRepository/SpaceAccess
  Protocol，缺绑定不能扩大范围。真正的 Host 必须在搜推/招募/规划中应用该过滤。
- G1 通过现有 tenant/env 隔离的 `BotRepository.list_live_by_bot_id` 要求 Bot 唯一、
  存活、且其自身归属空间匹配。公开可见、同一 Human 拥有、Human 可访问其他空间和
  NULL-Space 兼容回退均不能放宽候选。规划的明确成员/候选、选人和招募响应、下一棒
  提案与 reconcile 的原操作结果都检查；最终派发再查当前归属，包括整个群 roster。
- 进程重启、五分钟 harness 恢复、重试和 successor 沿用同一 snapshot。历史代理
  snapshot 缺失空间时 fail closed，需核对实际 Todo 绑定后显式修复或重建，不自动
  解释为全局。Bot 移出空间后，已记录路由的取消、验收和证据读取仍可继续，但不授权
  新派发。普通非代理调用保留原行为；模式决策服务池 `context_collab_assistants`
  及 skill `context_collab_mode_predict` 不变，此限制针对任务执行候选。

可复用行为已推广到 [Todo 模式](../../src/agentclaw/community/core/task/todos/README.md#platform-auto-todo-mode)、
[空间执行约束（现由候选范围 Hook 替代）](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md#candidate-scope-hooks)、
[L5 恢复/执行](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/EXECUTION.md)、
[交接契约](../../src/agentclaw/community/core/task/context_collab/l4_context_primitives/TASK-HANDOFF.md)
及 [Host Protocol](../../src/agentclaw/community/core/task/context_collab/collaboration.py)。

### 实际验证与仍未验证的边界

- 协作域、Todo core/SQL/HTTP、协作关系仓库和 Host consumer 契约最终组合：
  **3146 通过、95 warnings**，230.82 秒。使用实际 SQLite Bot/Todo/Collet 仓库，
  验证同空间成功、跨空间/NULL/删除/歧义/tenant/env 拒绝、规划/搜推/招募绕过拒绝、
  最终投递时移出空间（包括群成员）、分布式下一棒/重试、恢复不丢范围、lookup
  不可用不扩大候选，以及既有路由的取消和验收。Space admission 使用声明 Protocol
  的替身；这些证据不等于真实远端链路。
- 最终完整 architecture gate：**509 通过、116 warnings**，70.12 秒；未关闭或放宽
  任何架构/协议门禁。warnings 为既有依赖弃用、字段遮蔽与字符串转义提示。
- 专项覆盖测量：新增 G1 `collaboration_scope.py` **97%**（65 statements，2 未覆盖）；
  这是该模块范围覆盖，不是完整 Backend coverage 或提交差异 coverage gate。
- 开发期间有一项新 select 测试使用了原契约不允许的空候选数组，已改为合法的
  同空间候选后验证 Host 返回越界成员；广域回归还暴露两项旧方法签名预期，已按新增
  参数同步并继续约束 keyword-only/default。修正后最终组合全部通过，不把初次失败
  写成已通过。
- 17 个新增/修改 Python 文件 Ruff check/format check 通过；修改源码最大 863 行；
  变更 Markdown 相对链接/锚点与 `git diff --check` 检查通过。
- 未执行完整 Backend CI、真实 Host/技能桥/线上 Bot E2E、目标数据库并发锁验证，
  也未改变“公共默认 Host 不可用”的现有边界。宿主适配器必须同步支持新的空间参数
  和过滤语义，未适配时应拒绝代理准入，不能静默全局搜索。

复现（`apps/backend`，现有锁定 venv）：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -n 4 --dist loadfile \
  tests/community/core/task/context_collab \
  tests/community/core/task/todos \
  tests/community/repository/task/todos \
  tests/community/repository/task/context_collab \
  tests/community/adapters/http/openapi_v1/task/todos \
  tests/community/contracts/test_collaboration.py

DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -n 4 --dist loadfile \
  tests/community/architecture
```


## 后续调整：业务无关的候选范围 Hook（2026-12-09）

根据用户的边界调整，替换上述尚未提交的 Space 直连实现。候选执行者的业务来源
属于 Todo，不能进入通用协作引擎。本次没有提交、推送、迁移或部署。

- 当时在 `plugin_api/task/collaboration.py` 中声明出站（此路径已由下文“契约归属纠正”迁移）：
  `CollaborationCandidateScopeHook.resolve(reference, *, initiator_type, initiator_id)`、
  `CandidateScopeBinding(hook, reference)` 与 `CandidateScope`。只有 public 和
  allowlist 两种范围；空列表是禁止派发，不是全局回退。
- 现有 ProductProfileService 的 Collet 方法增量接收 keyword-only
  `candidate_scope_binding=None`；普通 DSL 默认公开池，代理模式要求显式绑定。
  HTTP/DSL/助手预测都不能提交此业务 Hook。pending 先落库后异步查询 Hook/助手；
  只冻结 Hook 名称与不透明引用，不冻结候选名单，不保存/传递业务 `space_id`。
- G1 注册表只调用已安装的命名 Hook，使用持久化的原发起者 principal，不把
  scheduler/Bot 报告者误当业务授权人。L5/L6 在 SQL 锁外查询，向 Host 的
  require 与新工作 payload 传递通用候选范围。明确候选、搜推/招募/规划/群组
  结果、分布式下一棒、reconcile 原操作结果及最终派发全部复核；群派发复核整组。
  非法/缺失 Hook、查询失败、空范围均关闭新工作，不回退全局。
- Todo 自己实现并由业务 DI 注册 `todo_available_bots`，引用持久化 Todo ID；
  校验代理委托、原 Human 创作者与当前空间成员权限后，读取该空间全部当前
  tenant/env 下的 ACTIVE、未删除、Bot ID 无歧义且 owner 可用的 Bot，包括有权
  使用的私有 Bot/团队其他成员 Bot。旧 NULL 空间不会扩充候选。
  Bot 运行可达性、准确技能激活仍由 Host 校验，不把 ACTIVE 等同于运行保证。
- 恢复/重试/后继沿用绑定，并重新查询可用候选。既有路由的取消、核验和读取不因
  Bot 退出候选范围而失效。旧非代理 snapshot 缺绑定保留 public 语义；历史代理
  snapshot 缺绑定 fail closed，需显式核对修复或重建，无自动数据迁移。
- 已删除此前空间策略/包装器与通用 API 中的 `space_id`，没有修改外部 skills。
  `context_collab_assistants` 与模式决策技能不变，助手服务池不受执行候选 Hook 限制。

当前可复用契约见 [候选范围 Hook](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md#candidate-scope-hooks)、
[Todo 业务实现](../../src/agentclaw/community/core/task/todos/README.md#platform-auto-todo-mode)、
[Host/Hook Protocol](../../src/agentclaw/community/core/task/context_collab/collaboration.py) 和
[ProductProfileService](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md)。

### Hook 初轮验证（范围纠正前）

- 协作域、Todo core/SQL/HTTP、协作关系仓库和 Hook/Host consumer 契约组合：
  **3173 通过、95 warnings**，225.88 秒。
- 纠正前补充组合（与上一组合有重叠，不累计为独立用例数）：Todo Hook、全部 Bot
  repository 测试、DSL 与 consumer 契约，**613 通过、19 warnings**，114.15 秒。
  这次覆盖最后的服务入口校验与 Bot 分页排序修改；使用真实 SQLite 仓库验证 205 个
  Bot 的全分页、相同创建时间的 row-ID 排序、Personal/Team 规则、空/失败范围、
  权限撤销与不可用/歧义 Bot。SpaceAccess 使用声明 Protocol 的替身。
- 最终完整 architecture：**510 通过、44 warnings**，272.76 秒；包含新的业务
  候选范围边界检查，未关闭或放宽既有门禁。warnings 为现有依赖弃用、字段遮蔽和
  字符串转义告警。
- 初次广域运行曾因 Todo Hook provider 过早要求 TodoRepository 等依赖而出现
  **59 failed、145 errors**。已修正为：只有依赖显式安装完整时注册 Todo Hook，
  未安装时普通 Product/Public 不受影响，Todo binding 仍关闭；已安装 provider
  自身出错则继续传播。新增缺失/部分安装和 provider 故障的 DI 回归后重新通过上述
  最终组合，不将首轮失败写为成功。
- 曾为候选分页修改 `BotRepository.list_by_conditions` 的排序及其仓储契约/README。
  **该修改超出本次需求边界，已按用户反馈全部撤回**，对应排序测试亦删除。
  当前 Todo Hook 只使用既有仓储接口，不改变 Bot 仓储行为；本节 613 项记录保留为
  纠正前的测试证据，不代替下文纠正后的验证。
- 22 个新增/修改 Python 文件 Ruff check 通过；20 个完整 format check 和两个既有
  仓储大文件的修改区间 format check 通过，最大源码文件 995 行。`git diff --check`
  通过。9 个新增/更新的文档相对链接与锚点有效；整份文档链接扫描另发现根协作
  README 有 10 条 HEAD 已存在的过时测试链接，本次未改动或声称修复。
- 未执行完整 Backend CI/coverage gate、真实 Host/技能桥/线上 Bot E2E，未验证目标
  数据库的并发/分页/锁行为；未改变公共默认 Host 不可用的边界。Host 适配器必须
  同步实现 `candidate_scope` 过滤后才能启用，不能忽略该参数或退回全局搜推。
  本次仍为工作区实现，未提交、推送或部署；没有数据库迁移或自动修复历史代理数据。

纠正前补充组合的命令（`apps/backend`，现有锁定 venv；排序测试已撤回）：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -x \
  tests/community/core/task/todos/test_candidate_scope.py \
  tests/community/repository/bot \
  tests/community/core/task/context_collab/collaboration_dsl \
  tests/community/contracts/test_collaboration.py

DEPLOY_PROFILE=test .venv/bin/python -m pytest -q tests/community/architecture
```

### 范围纠正：不修改 Bot 仓储（2026-12-09）

用户明确指出通用 Bot 仓储不属于本次 Todo/协作 Hook 改造范围。已撤回
`core/repository/implementations/bot/bot.py`、`core/repository/protocols/bot/bot.py`
和仓储 README 的全部本轮修改，并删除相应排序测试、修正 Todo 文档。
`git diff --exit-code -- apps/backend/src/agentclaw/community/core/repository` 为零差异。
Todo Hook 仅调用现有仓储接口；context_collab 仅消费通用 Hook，不更改 Bot 公共行为。

纠正后重新执行 Todo Hook、全部 collaboration_dsl 及 collaboration consumer 契约：
**185 passed、19 warnings**，51.55 秒。当前 20 个新增/修改 Python 文件完整 Ruff
check/format check 通过，最大源码 874 行，`git diff --check` 通过。
本次纠正后未重跑完整 Backend CI 或真实 Bot 链路；仍未 commit/push。


### 契约归属纠正：移入 Context Collab 域（2026-12-09）

按用户要求，Host、候选范围 Hook 及其值对象整体迁移至
[`core/task/context_collab/collaboration.py`](../../src/agentclaw/community/core/task/context_collab/collaboration.py)，
删除原 `plugin_api/task/collaboration.py`，不保留兼容转发，亦不修改其他 Plugin API。
引擎、Todo 业务 Hook、ProductProfileService、DI 和测试统一导入 Context Collab 域契约。
消费者契约测试门禁同步覆盖新位置；新增路径归属检查，禁止放到 `core/task/`
直属文件或重新放回 Plugin API。
Host 适配器的导入路径需要同步更新；Hook 调用签名、DI 绑定语义、DSL/持久化载荷、
权限与 fail-closed 行为不变，无数据库迁移。当前可复用边界见
[Context Collab 入口](../../src/agentclaw/community/core/task/context_collab/README.md#opt-in-collaboration-dsl-2026-12-08)
和 [DSL Host/Hook 边界](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md#candidate-scope-hooks)。

以下为本次迁移提交前、最终位置的本地验证结果，不代表部署或真实宿主接入完成：

- Todo 候选 Hook、全部 collaboration_dsl、Host/Hook consumer 契约、候选范围边界
  和 Protocol 契约门禁组合：**191 passed、19 warnings**，77.15 秒。
- 全量架构：**527 passed、1 failed、116 warnings**，101.79 秒。唯一失败为
  `test_no_oversized_modules.py::test_no_new_oversized_files`：现有
  `adapters/http/openapi_v1/task/todos/router.py` 为 1006 行，超过 1000 行上限。
  已核对本次修改前的 HEAD 同样是 1006 行，本次未改该文件、未加豁免或放宽门禁。
- 18 个新增/修改 Python 文件 Ruff check/format check 通过，均未超过 1000 行；
  变更的 8 个 Markdown 相对链接/锚点有效，`git diff --check` 通过。
  新旧契约除模块 docstring 外 AST 一致；Plugin API 全目录内容与 `origin/dev`
  完全一致，Bot 仓储和 Todo 路由在本次工作区变更中均为零差异。
- 未执行完整 Backend CI/coverage、真实 Host/技能桥/Bot E2E；外部 Host 适配器仍须
  同步更新导入路径。本次不改变“公共默认 Host 不可用”的既有边界。


### DSL 词法扫描告警处理（2026-12-09）

针对 CodeQL 的 “Bad HTML filtering regexp” 告警，将 `-->` 从词法正则移除，
改由 lexer 在跳过空白后单独识别为 DSL 顺序运算符，而不是扩展 HTML 注释过滤。
`--!>` 仍不是有效运算符，HTML 注释在表达式前、中、后均被拒绝；JSON 字符串
内部的箭头、注释文本和转义仍按字面值保留。空白处理保留 Unicode whitespace，
非法 token 的错误位置仍取跳过前导空白前的 offset；DSL/IR 版本、AST 和模板定义均不变。
当前规则见 [DSL 说明](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_dsl/README.md)。

新增独立 parser 回归测试（38 个参数化场景），覆盖紧邻/带空白的多步链、嵌套表达式、
字符串字面量、非法运算符、两种结尾的 HTML 注释拒绝、负数/科学计数和错误位置。
仅修改 DSL parser、其测试及说明，没有改动 Plugin API、Bot 仓储或 Todo 路由。

本次最终验证（`apps/backend`，现有锁定 venv）：

- Parser 与 compiler 聚焦组合：**69 passed、18 warnings**，0.25 秒。
- 全部 collaboration_dsl 与 Host/Hook consumer 契约：**201 passed、19 warnings**，
  46.12 秒。两组用例重叠，不累加；warnings 为现有依赖弃用和字段遮蔽告警。
- 两个 Python 文件 Ruff check/format check 通过，分别为 139、129 行；
  `git diff --check` 通过，新增文档链接指向存在的 DSL README。
- 首次聚焦运行曾为 **68 passed、1 failed**：新增测试把跳过换行前的错误 offset
  13 误写为 14，已纠正断言后重新通过上述验证，未因此改变解析语义。
- 本地未安装 CodeQL CLI，未执行 CodeQL 扫描，告警是否关闭须由后续 CI 复核；
  没有添加扫描豁免、关闭规则或把 `--!>` 纳入语法。
  未执行完整 Backend CI/coverage 或真实 Bot E2E；以上为提交前本地验证结果。

复现命令：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q \
  tests/community/core/task/context_collab/collaboration_dsl/test_parser.py \
  tests/community/core/task/context_collab/collaboration_dsl/test_compiler.py

DEPLOY_PROFILE=test .venv/bin/python -m pytest -q \
  tests/community/core/task/context_collab/collaboration_dsl \
  tests/community/contracts/test_collaboration.py
```


## 生产 DSL Host 与受认证执行闭环（2026-12-09）

> 历史交付记录：本节独立 Host/产物表及 L5 DSL 路径已由下节
> [共享存储与 DSL L6 归属纠正](#共享存储与-dsl-l6-归属纠正2026-12-09)替代。
> 保留原验证和待办以便追溯；不要执行本节原两张新表的上线步骤，当前部署以 Host README 为准。

本节接续用户要求补齐真实执行能力，不改写上文 recording-host 阶段的历史证据。
起始 public HEAD 为 `134548eeae4d76fa6efd88aee4fcaa3fa5b900ec`。本轮交付为工作区代码、
增量 SQL、测试和运维说明；没有 commit/push、PR、目标环境数据库操作或部署。
**已补生产适配器，不等于已通过线上全链路验收**。

### 实现与边界

- 新增 L6 `collaboration_host` 包实现 `ProductionCollaborationHost`，通过现有地址解析、
  发现、Skill Center/Engine 能力、L1 OpenAPI 投递和 BCS 契约接入实际算子。
  DI 在真实依赖安装完整时绑定生产 Host；未配置投递或轻量 profile 缺依赖时仍明确拒绝，
  已安装 provider 自身构造异常不会静默降级。
- 搜推/招募始终限定于通用 `CandidateScope`。allowlist 不访问公开目录，公开范围显式
  要求公开且 online；空/撤销/失败范围不扩大。准入和投递核对精确 skill 名称、来源、
  版本及实际 CONVERGED 映射，不能将 desired state 或 `center://` 前缀当作激活证据。
  Todo 仍通过业务拥有的 Hook 决定候选范围，Host/引擎不引入 `space_id`。
- 中心规划 Bot 使用真实 keyed L1 请求及有界 JSON 协议；独立非执行者 reviewer 逐条核对
  验收标准与真实产物，中心 finish 和分布式 finish 另核对总体目标。模型输出不是授权，
  也不会因执行者自称成功就接受任务。
- single 派发保存真实 provider session/run/address；group 创建并读回实际 BCS 群和
  共享会话，以冻结第一位 worker 为协调者，为每位成员发送一次定向 SEND。
  独立平台发送 Bot 只作 observer，不参与搜推/招募/规划或报告。群成员集合必须精确
  匹配；正文中的非受信 @mention 不得改变路由。完整原始 handoff 以 base64 交给技能，
  避免群 mention 转义破坏协议字符串和 payload digest，并补充总体目标。
- 增加内部 Service API `CollaborationTaskBridge`，HTTP 只解释已签名 Bot principal，
  再由核心独立校验实际 Bot/当前 owner/分配成员及 task/attempt。新增 `/dsl/commands`
  和 `/dsl/artifacts` 两条内部路径，没有人类 SSO、Cookie、body 身份或旧免认证回退。
  不在 HTTP 回包中同步派发下一棒。现有外部 skill CLI 无需修改；Host 提供真实受认证
  HTTP 传输说明、完整交接和依赖返回解包说明，而不是假设 CLI 已自带网络能力。
- 新增租户/env 隔离的 Host operation journal 和不可变 UTF-8 产物表，记录原操作、
  provider 进度、收据、作者、task/attempt 和 hash。依赖读取返回真实前序正文；
  群协调者可读取同 task/attempt 成员产物。all/quorum 依赖独立认证贡献者及同一
  共享会话投递证据，不允许一个人冒充全组完成。当前产物桥为有界 inline 文本，
  不接受任意 URL/旧 stage-file ID 充当 provenance。
- Worker 在新工作前恢复 UNKNOWN 原操作。仅能证明尚未尝试 provider 写入的
  `CollaborationHostNotReady` 允许释放 claim；发送/建群/取消后的不确定性保留 UNKNOWN，
  只能查询原 run/session/delivery，不能自动补发。已持久化的真实 route 可恢复；
  数据库写入失败继续传播。受管 BCS 取消使用原 delivery ID 并读取终态证明；
  旧 unmanaged 的停止通知不等于取消成功。
- 复用已有 PlatformAuto pump 和生命周期 harness，显式提供 scheduler 运行 readiness，
  不增加第二套后台循环。已选定模式但此前准入失败的 pending Collet 原地激活，
  保留原 ID/selection，不重新预测。扫描仍只覆盖其可信 tenant/env 启动作用域，
  不声称单个进程会自动监督全部租户。
- 没有修改 `plugin_api/`、通用 Bot 仓储或外部 skills 仓库；契约留在 Context Collab 域。
  补充模块 Context Boundary、架构登记和生成依赖导航，未添加门禁豁免。

可复用入口：

- [生产 Host、配置、部署顺序与诊断](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_host/README.md)
- [内部签名 HTTP 桥](../../src/agentclaw/community/adapters/http/task/context_collab/README.md#signed-dsl-task-bridge)
- [L5 执行与恢复](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/EXECUTION.md)
- [TaskHandoff/skill 命令契约](../../src/agentclaw/community/core/task/context_collab/l4_context_primitives/TASK-HANDOFF.md)
- 原 Host 独立建表草案已由下节的共享存储方案撤回，尚未部署，不再提供该增量迁移。

### 本地验证结果

Native Host 测试使用实际本地 SQLite、原生 DSL/身份/产物服务和实际 L1/BCS HTTP adapter，
外部 Bot/BCS 响应通过 `httpx.MockTransport` 模拟；Skill/Engine 等外部 Protocol 能力被隔离。
签名 HTTP 测试调用真实 bridge 并验证实际 SQL 状态，不以 recording Host 代替生产实现。
这些测试仍不构成部署或真实网络/运行时证据。

| 最终验证 | 结果 |
| --- | --- |
| Context Collab、相关仓储、Todo core/SQL/HTTP、Skill Center、Skills Pool、DI、Host consumer 契约和 BCS client 组合 | **5854 passed、10 skipped、123 warnings**，285.06 秒 |
| 完整 architecture、HTTP fast gate、框架覆盖及 no-handler-only/no-mock 门禁组合 | **599 passed、121 warnings**，114.72 秒 |
| 全应用实际 endpoint framework 中新增两条路径的成功/拒绝场景 | **4 passed、2457 deselected、19 warnings**，4.63 秒 |
| 已选模式 pending Collet 在 Host 恢复后沿用同一 ID 完成、不重复预测 | **1 passed、21 deselected、18 warnings**，1.22 秒；也包含于上述广域组合 |

三个系统模式均有 native Host 完成证据；另覆盖群 all/quorum/单成员、协调者权限、
假冒身份/过期/跨租户拒绝、产物/hash/来源、独立验收拒绝、原路由恢复、scope 撤销、
skill 暂不可用、受管取消和数据库恢复写入失败。组合间重叠，不累加为独立用例总数。
warnings 主要为现有 Pydantic/HTTPX/时间 API 弃用、字段遮蔽及既有字符串转义提示。

开发过程中先后发现并修正：新 HTTP 路径缺少 framework 登记（首次 575 passed、1 failed），
补齐实际 endpoint 场景而非修改覆盖基线；新的 native pending 恢复测试曾误从未配置
PlatformAuto 的 facade 查询，纠正为调用实际 Auto service 后通过。最终广域组合包含修正。

完整 `scripts/ci_test.sh` 曾实际执行，未调低覆盖率、关闭 hooks 或绕过测试：
**1 failed、8725 passed、10 skipped、263 warnings**，583.53 秒。失败为未改动的
`repository/chat/test_caller_token_expiry.py::test_correction_waits_for_iam_and_rejects_stale_null`
在 `second.result(timeout=5)` 超时；之后主动中断该轮，以整合末轮回归用例。
该用例随后再次单独运行 **1 passed、18 warnings**（0.25 秒），此前独立聚焦组合也通过，
但这不能替代完整 CI；**本次不声称完整 Backend CI 或覆盖率 gate 已通过**，合并前仍需干净重跑。

30 个新增/修改 Python 文件 Ruff check 通过，26 个本次完整格式检查通过；4 个既有文件
保留原有格式，未进行无关整文件重排。源码均不超过 1000 行，最大 779 行。
`git diff --check` 通过，新 SQL 的生成尾随空格也已清理。变更/新增文档未引入失效本地链接；
根 Context Collab README 仍有 10 条 HEAD 已存在的过时测试链接，未将其写成已修复。
Plugin API 全目录与通用 Bot 仓储相对本轮 HEAD 均为零差异。

### 上线前仍需落实

1. 显式应用既有 DSL SQL 和本次两张 Host/产物表迁移；本地未验证目标 MySQL/OceanBase
   DDL、并发锁及实际 schema。启动/请求不会自动建表或安装模板。
2. 授权安装 ONLINE 系统模板，保留现有 snapshot；配置产品权限和精确 handoff skills，
   在所有候选 worker 实际发布/激活并验证。没有修改技能发行与激活治理。
3. 在既有 `context_collab_dsl_runtime` 的 JSON 中配置 `host`，含真实 command URL、
   planner/reviewer Bot 池及独立群发送 Bot。`context_collab_assistants` 仍仅作模式预测。
   真实 L1 grant、BCS 权限/参与者凭证、Bot Gateway 凭证和 Backend principal verifier
   必须到位，秘密不能放入 DSL、TaskConfig 或仓库。
4. 部署 Host/HTTP/DI 和已启动的 harness，核对目标租户/env 有扫描覆盖；以 canary
   platform_auto 待办逐项核对真实 provider 会话、认证产物/报告、阶段/总体证据和 Todo
   终态投影。没有执行本机/远端 simulator 或线上 Bot/Gateway/BCS 全链路验收。
5. 丢失建群/建会话或成员投递确认且没有持久化 provider IDs 时，仍保留 UNKNOWN，
   不猜测、不重新创建；旧 unmanaged BCS 取消也仍需外部终态证明。这些边界不以
   假成功消除，运维需按原 operation/provider 事实处置。

### 复现命令

从 `apps/backend` 使用现有锁定 venv：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -n 4 --dist loadfile \
  tests/community/core/task/context_collab \
  tests/community/repository/task/context_collab \
  tests/community/core/task/todos tests/community/repository/task/todos \
  tests/community/adapters/http/openapi_v1/task/todos \
  tests/community/core/skill_center tests/community/core/skills_pool \
  tests/community/di tests/community/contracts/test_collaboration.py \
  tests/community/core/task/task_runner/integration/test_bcs_http_adapter.py

DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -n 4 --dist loadfile \
  tests/community/architecture \
  tests/community/framework/test_coverage_gate.py \
  tests/community/adapters/http/openapi_v1/test_explicit_user_id.py \
  tests/community/adapters/http/openapi_v1/test_user_scoped_operation_count.py \
  tests/community/adapters/http/openapi_v1/test_schema_docs.py \
  tests/community/core/bot_config_surface/test_no_handler_only_checks.py \
  tests/community/framework/test_no_mock_in_endpoint_tests.py \
  tests/community/framework/test_no_mock_on_world_get.py

DEPLOY_PROFILE=test .venv/bin/python -m pytest -q \
  tests/community/endpoints/test_endpoint_runner.py -k 'collaboration/task/dsl'
```


## 共享存储与 DSL L6 归属纠正（2026-12-09）

接续用户 Review，上节 Host 交付仍未提交/部署，原两张独立表方案已撤回。
其历史测试结果保留，但不能当作本节共享存储实现的验证。

- 出站 reservation、provider progress 和 completed receipt 改为真实 Collet context 下的
  `collaboration_dsl.host_operation.reserved/observed` 追加事件，复用
  `ac_context_collab_event`。按 operation ID 重建，Collet 锁串行追加，既有 Event 唯一键
  保护 reservation；不 UPDATE Event，不持锁等待 provider。
- 正文和标准 TextContent/hash 改存既有 `task_artifact`，不改变表结构或旧产物语义。
  认证归属写为同一 Collet 下的 `collaboration_dsl.artifact_registered` Event；manifest
  与 provenance 同事务提交，验证 Task/当前 attempt/真实成员后才写入。
  读取必须先有本租户/env/Collet provenance，再匹配 task、stage、attempt、session、
  creator、名称和内容 hash。共享表自身无租户列，不能将 get-by-ID 当作授权。
  保持 32 位产物 ID 及现有领域序列化，现有 repository 可直接读取正文。
- 删除上轮尚未提交的 Host ORM 表及 `2026_12_09_collaboration_host.sql`；本轮不新增表，
  不自动迁移/删除可能由外部独立应用的旧草案数据。
- DSL 专属 interpreter、worker、commands、IR、registry、proposals、state 和 views 从
  L5 移到已有 `l6_products/collaboration_runtime`，与 L6 定义/compiler/Host 一致。
  不保留旧路径转发；DI、消费者、测试及导航一起更新。L4 handoff 与通用 L5 方法不搬迁。

当前契约见 [共享存储与 Host](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_host/README.md)、
[L6 执行](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/EXECUTION.md)。

### 本轮验证与交付状态

| 验证范围 | 实际结果 |
| --- | --- |
| Context Collab、Todo core/HTTP、共享 TaskArtifact、Task 仓储、DI、Host consumer 契约及 BCS client 组合 | **4541 passed、99 warnings**，267.60 秒 |
| 完整 architecture、HTTP fast gate、framework/no-mock 门禁组合 | **600 passed、121 warnings**，125.70 秒 |
| 全应用 endpoint framework 中 DSL 两条路径的成功/拒绝用例 | **4 passed、2387 deselected、19 warnings**，3.43 秒 |
| 最后源码冻结后的 shared storage/native Host/bridge/consumer 契约/Host DI/candidate architecture | **43 passed、19 warnings**，19.63 秒 |

组合有交叠，不累加为独立用例数。新增
[共享存储测试](../../tests/community/core/task/context_collab/collaboration_dsl/test_shared_host_storage.py)
验证并发 reservation 只记一次、Event 无 UPDATE/DELETE、重启重建、指纹/进度不可改、
共享 repository 可读取规范产物、同请求并发只写一份 manifest/provenance、提交失败两者
一起回滚，以及跨 Collet/租户/env、未登记产物与篡改正文拒绝。

开发过程首次聚焦组合 **172 passed、1 failed**：两处直接 native Host 调用遗漏新增的
可信 Collet ID，已修正调用并通过后续回归，没有放宽校验。首次广域命令误写不存在的
TaskArtifact 测试路径，退出码 5、未执行测试；更正路径后才得到上述 4541 passed。

53 个新增/修改 Python 文件 Ruff check 通过，49 个本轮完整 format 检查通过；4 个既有
文件保留原格式，不做无关重排。新增/修改源码均不超过 1000 行，最大 885 行。
`git diff --check` 通过。Plugin API、通用 repository 和共享 Task ORM 相对 HEAD 为零
代码差异。导航未引入失效本地链接；Context Collab 根 README 的 10 条与 L5 README 的
8 条已有失效测试链接仍保留，不能声称全仓文档链接已通过。

本轮没有新增 Host-specific 表/迁移，没有执行目标 MySQL/OceanBase DDL、真实
Bot/Gateway/BCS 网络、simulator 或线上验收。本地 SQLite 与模拟外部 transport 的
测试仅证明本地实现。完整 Backend CI/coverage 没有在本轮重跑；上节完整 CI 的失败
历史仍有效，不能据局部全绿宣称完整 CI 通过。未 commit/push、PR 或部署。

### 本轮广域回归复现

从 `apps/backend` 使用现有 venv：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -n 4 --dist loadfile \
  tests/community/core/task/context_collab \
  tests/community/core/task/todos \
  tests/community/adapters/http/openapi_v1/task/todos \
  tests/community/core/task/task_artifact \
  tests/community/repository/task \
  tests/community/di \
  tests/community/contracts/test_collaboration.py \
  tests/community/core/task/task_runner/integration/test_bcs_http_adapter.py
```

### 提交前非代理模式兼容性复核（2026-12-09）

复核原有单 Bot/执行小队创建与持久化 engine 分流、旧 harness 与 DSL pump 扫描隔离，
未发现本轮改变存量 legacy 任务的执行路径或自动迁移数据。原有共享 TaskArtifact
仓储与 ORM 未修改；`manual` 显式绑定 DSL Profile 的任务仍属于 DSL，不能仅凭 mode
将其视为旧引擎任务。

另行执行旧 ProductProfileService、MultiRollout、Todo 创建/运行绑定/状态同步/执行、
harness policy、Host DI 与 BCS HTTP adapter 组合：**723 passed、94 warnings**，
81.53 秒。该结果与上节广域回归交叠，不累加。没有线上镜像、私有宿主集成或生产流量
验证，不能据此承诺线上零风险；完整 Backend CI/coverage 的未通过状态仍如上节所述。

提交前再次执行模块边界、DSL L6 归属与源码行数门禁：**8 passed、18 warnings**，
6.28 秒。首次 push 被现有密钥扫描 hook 拒绝，原因是 native Host 测试中 API key
占位值未使用规范的 `dummy`，并非真实凭据。已改为 `dummy`，未修改扫描规则或跳过
hook；随后原生 Host、认证桥与共享存储组合 **29 passed、19 warnings**，13.90 秒。

## 配置简化：移除产品 ACL、安装者白名单，按 Skill 名称绑定（2026-12-09）

本节接续用户明确要求，替代前述历史实现中的 `products` / `system_installers`
配置及“所有新任务必须固定 Skill 来源/版本”的要求，不改写原有交付历史。
当前契约以 [运行配置](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md#configuration-and-deployment-boundary)、
[TaskHandoff](../../src/agentclaw/community/core/task/context_collab/l4_context_primitives/TASK-HANDOFF.md)
和 [生产 Host](../../src/agentclaw/community/core/task/context_collab/l6_products/collaboration_host/README.md)
为准。

### 已实现与兼容边界

- 删除 `CollaborationGrantPolicy` 和 DI 配置中的产品成员/管理员、系统安装者解析与校验；
  Profile/Collet 创建、模板内部操作和异步恢复不再依赖这两份名单。
  `product_key` 仅保留定义/模板命名空间及实例覆盖一致性语义，不作为授权证明。
- 原有 `ProductRuntimeAuthorization`、可信 actor、tenant/env 隔离、Todo Space
  候选 Hook、签名 Bot 与当前 task/attempt、人工审核和真实产物验收继续生效。
  模板仍显式安装、精确版本不可变，未新增模板管理 HTTP API 或自动 seed。
- `handoff_skills` 每个槽位只接受 `{"skill_name":"..."}`。新 Collet 冻结名称和
  固定命令协议，派发指令不再拼接版本；Host 按该 Bot 的实际 active capability
  名称唯一匹配，并继续验证真实 runtime mapping 为 CONVERGED。不从配置猜测
  Skill 版本，不自动安装、不因缺失/歧义/运行时不可用而放宽候选范围。
- 历史冻结 Skill 来源/版本继续按原身份读取、校验和渲染，不改已有快照/digest；
  新任务不输出这两个字段。未新增 SQL 列/迁移，没有修改 `plugin_api` 或通用 Bot 仓储。
- 同步更新用户指定的独立 `aiworkbench` 工作区中三个任务 Skill 的协议脚本、测试和
  协议说明，使它们接受新 name-only 和历史 exact 两种 handoff；报告 Skill 文案
  同步改为两操作绑定同一名称。这是本地源码修改，不代表已发布、安装或激活。

### 实际验证

| 范围 | 结果 |
| --- | --- |
| 最终 Context Collab、Todo core/HTTP、DI、Host consumer 契约、全应用认证 DSL endpoint、CapabilityStateReader | **3306 passed、95 warnings**，165.03 秒 |
| 完整 Backend architecture | **529 passed、80 warnings**，165.28 秒 |
| 三个 Skill 自包含 unittest | **55 passed**（17 + 18 + 20），各包 quick_validate 通过 |
| Backend 实际生成 handoff → 三个 Skill CLI prepare/check-result | **10 checks passed**，覆盖新/历史两种形态下依赖、最终/异常报告、next/finish |
| 代码质量 | Backend 19 个新增/修改 Python 文件 Ruff check/format 通过；所有新增/修改源码低于 1000 行，Backend 最大 814 行、Skill Python 最大 515 行；两仓 `git diff --check` 通过 |

测试组合有交叠，不累加为独立用例总数。开发中的第一轮 DSL 专项为 **221 passed、2 failed**：
两项历史测试仍断言新增的产品 ACL；已改为验证不需要该名单、保留普通 runtime hook，
随后专项组合 **244 passed**，最终新增边界用例包含在上表 3306 项中。
跨仓 CLI 联调初稿漏写报告回执的 `accepted=true`，被现有校验拒绝；更正测试输入后
10 项通过，没有放宽报告回执校验。

### 部署与未验证项

新配置严格拒绝旧的 `products`、`system_installers`、槽位中的 `skill_version` /
`skill_ref`。切换时需协调 Backend 版本与配置，先部署兼容的新 Skill 包，再启用
name-only 新任务；旧 Backend 不应消费新任务快照。不要把这次 reader 兼容理解为
旧执行器可反向读取新 shape。现有任务不做自动迁移，也未修改 legacy 引擎运行路径。

本轮没有重跑完整 Backend CI/coverage，没有发布 Skill、操作线上 TaskConfig、生产
数据库或真实 Bot/Gateway/BCS，也未运行 simulator/私有宿主集成。测试环境缺少 Gateway
签名密钥的既有提示不代表真实入口可用；认证 endpoint 用例使用隔离测试签名。
两仓改动均留在工作区，未 commit/push、未部署。
