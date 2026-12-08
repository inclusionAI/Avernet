# 实施与验证记录（2026-12-08）

## 交付状态与范围

本记录接续 2026-12-07 的设计记录，不把原来的文档检查改写成实施证据。
用户本次授权开发与测试。起始源码为 `6872617c01cd4836745021ff3ed2c7a84a214845`，
开发测试阶段交付在工作区；随后用户另行授权 commit/push，实际提交以 Git 历史为准。
未创建 PR，未执行生产或预发数据库操作，未部署。

**已实现公共可选引擎及本地契约**。真实宿主能力、技能发行/激活、目标数据库验证
仍是上线前置条件，不能将 recording-host/SQLite 结果写成已完成线上切换。
完整设计的所有外部验收项并未因此全部关闭。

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
- [执行/恢复/宿主调度](../../src/agentclaw/community/core/task/context_collab/l5_methods/collaboration_runtime/README.md)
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
