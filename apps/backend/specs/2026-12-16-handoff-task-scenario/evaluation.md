# 任务场景实现验证｜2026-12-16

**结论：核心功能已在两个工作树实现，本地测试通过；暂不放量。** 没有用线上事件取证、部署配置或真实模型效果替代测试。任务 4、11、12 仍缺部署侧证据。参见 [任务清单](tasks.md) 和 [技术计划](plan.md)。

## 交付与基线

- aiworkbench `REL20261209_qz_dev@ddef3c1ce4`：`skills/infra/task-context-collab/` 新增四个独立包；`roles/alisd-entry.md` 是受信任务角色专用指令。隔离输入装配位于 `skills/infra/tests/task_scenario/alisd_roles.py`，不冒充生产 Runtime。旧 `task-intake`、`task-loop` 未修改。
- Avernet 交付基线为 `REL20261029_task_3@19800e7177`。早期验证工作树的相关 DSL、Product HTTP 和旧 Relay 文件与该基线一致。配套 aiworkbench 提交 `decc539ad`。未修改线上配置或真实授权名单。
- Task 创建复用原 HandOff 受信入口，不增加环境变量、独立签名或白名单；部署和回退见[受信入口说明](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/TASK-HANDOFF.md)。原普通调用没有场景和目标字段。由于现有互动入口无法区分人工和自动，任务场景共用一次阶段修订额度，整轮重做禁用，停止和幂等重放单独处理。

## 复现与结果

在 `aiworkbench/skills/infra` 运行：

```bash
python3 -B -m unittest discover -s tests/task_scenario
python3 -B -m unittest discover -s task-context-collab/context-collab-mode-handsoff/tests
```

25 + 34 项通过。含模型响应缺分值、补充改变导致推荐失效、禁用无显式脱敏查询的召回、同请求与验收回执一致性。正式校验在客户端受控工作目录内重算，防错配而非远端签名；必须由可信运行时提供独立输入和保护目录。当前 U05 只有明确的预发来源，未配置环境和生产均拒绝，绝不自动把生产原题发往预发。

在 `Avernet/apps/backend` 运行：

```bash
.venv/bin/python -m pytest -q tests/community/core/task/context_collab tests/community/core/task/task_center/test_task_service_relay.py tests/community/architecture --disable-warnings
.venv/bin/python -m pytest -q tests/community/core/task/context_collab/collaboration_dsl tests/community/architecture/test_module_boundaries.py --disable-warnings
```

首次大范围检查发现新目录模块依赖未声明，补充精确依赖后复跑 2824 项通过。随后将目标身份前置传给 Host 校验，新增发送者不可成为目标且不落回执的用例；最终 DSL 与模块边界复跑 427 项通过。两组有重叠，不做累加。后端有 19 条警告，主要为既有 Pydantic 兼容提示。两个工作树 `git diff --check` 通过。

**历史跨仓库演练（变更前，非当前鉴权契约）**：在同一 Python 测试进程中，将 `test_delivery.uct_request()` 产生的 U06 dry-run 请求体传给 `test_signed_request_through_real_facade_storage_and_worker`，验证真实 DTO、测试签名验证、Product、SQLite、候选解析、重复创建及灰度关闭后在途 Worker。实际到达记录型 Host 的目标为预发目录中的 UCT2.0 值班助手，派发总体背景与正文相同。Jev 回包、Policy 超时、Space 目录、网关签名环境和外部发送均为测试替身；此演练不等于生产查询、真实签名链路或核身根因确认。

**当前入口回归**：改用原 HandOff 受信创建入口后，DSL、Product 服务和模块边界测试合计 886 项通过。另将同一 `uct_request()` 注入 `test_handoff_request_through_real_facade_storage_and_worker`，不提供专属配置和二次签名，通过创建、同键重放、候选解析及首棒投递验证。仅验证进程内受信路由，未验证预发网络访问控制或真实业务结果。旧版签名调用方与当前固定入口的请求指纹不同，已有执行应使用原 Collet ID 查询，遇到请求冲突不换 ID 重建。

## 按需求验收

| 条目 | 本地证据 | 仍需验证 |
| --- | --- | --- |
| AC01 | 七类、降级、原会话关联、缺引用和多候选输入 | 模型实际选择与旧入口不双触发 |
| AC02 | 五要素样例、原话与补充、政策回执、禁增量及篡改拒绝 | 生产召回来源、治理性质、真实材料合规 |
| AC03 | 独立角色目录和受派操作绑定，入口不装配业务工具 | 实际 Alisd 权限、隔离、真实模型输入 |
| AC04 | 原 HandOff 入口、同一 actor、Profile 和别名拒绝、普通分支 | 实际部署能否限制 Product 路由并保证调用方与发起身份一致 |
| AC05 | 自身、部分覆盖、唯一外域、歧义、初始精确匹配、发送者排除 | 真实推荐质量与可用性 |
| AC06 | 分环境目录、Space 交集、撤权、后继 single/open、拒绝越界 | 旧搜索语义和历史执行者排除非等价，需用真实样本比较重复承接 |
| AC07 | 目标与约束传递，F1–F3 不同证据输入彼此隔离 | 模型实际判断、跨棒增量验收及文件、链接、报告、代码、导航、群/BBS 均未实测 |
| AC08 | 同键回执、并发、错误改派拒绝、重试与单次修订上限 | 长任务自动回原会话、人工补参、真实停止与未知影响处理 |
| AC09 | 基线快照、相同任务输入及拒绝矩阵 | 真实 A/B 样本数未提供；命中率、成功率、成本、P50/P95、回环和安全事故率无实测数据，不能报零或达标 |

## 下一步准入条件

1. 提供真实实验角色的配置入口及获批预发网关路径，验证只给值班角色注入指令和权限；确认原受信入口仅允许获准调用方访问，发起身份由受控运行时提供。若现有 Runtime 不支持原线程恢复，登记为明确能力缺口。
2. 明确生产 Policy 合规来源或治理调整，保留尚未解除的强制回执。客户端专用包装不能替代平台对调用侧的隔离。
3. 在同一批准的脱敏样本集、模型、授权和可比预算下对比旧 A 与完整 B，包含未发起、失败及交付缺失样本。按原题核验，不向模型注入预期答案。确认门槛并复核安全与功能后再单独审批灰度。
