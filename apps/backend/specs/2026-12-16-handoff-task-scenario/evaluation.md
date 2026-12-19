# 任务场景实现验证｜2026-12-16 基线与 12-17 修订

**历史回归仅覆盖对应版本，并非新版 Entry 的上线证据。** 12-17 将原 `roles/alisd-entry.md` 迁移为按需 `context-collab-task-entry`，撤销统一接管原始消息、固定角色装配和自身优先假设。任务 4、11、12 的环境验证仍未完成，见[任务清单](tasks.md)和[技术计划](plan.md)。

## 12-17 分环境首棒修订（本地，未部署）

- 当前只接受用户点名、可选路由推荐或不指定。U05 可选，未提供回执时可省略最终验收，显式改写仍拒绝。两处包解析均测试损坏链接拒绝。Skill 测试 93 项及 82 个子用例通过。
- 以隔离分类结果逐项核对 U04 与实际 Backend 解析器：预发四项、生产六项均使用本环境名称和 ID；预发两项缺失不推荐。UCT 整题及部分委托两次 dry-run 请求经真实进程内 HTTP、SQLite 和记录型 Host 验证，未调用真实业务服务。
- DSL、旧 Relay 和模块边界定向回归 463 通过。扩展门禁 464 通过、1 失败：既有 `collaboration_runtime/service.py` 1004 行、`openapi_v1/bots/router.py` 1001 行超过上限，未修改或豁免。
- 正式切换前同步部署 Backend 与 Skill。保留在途 Collet 和原幂等身份；旧本地规格不得换键重建。环境与 BCS 旁路限制仍需宿主权限及真实模型轨迹验证。通用 422 不说明具体拒绝原因。

## 12-17 本地验证（以下为先前版本）

- aiworkbench `243c5a4eb` 与 Avernet `11603ad3d8` 上的本地修订：任务用例 37、HandOff 41、React 27、上下文 11、接力 27、上报 23，共 166 项通过。React 仅为普通模式兼容回归，不加入 Entry 工具目录。
- 将 `test_delivery.uct_request(partial=False/True)` 分别注入 `test_handoff_request_through_real_facade_storage_and_worker`：整题委托、已有成果仅委托缺口两例通过。验证真实 HTTP 路由、SQLite、目标选择、同键重放和 Worker 派发正文；目录、业务发送、分类及 Policy 为隔离替身。
- 角色夹具验证输入分层而非模型实际选择。未手改值班 Agent 或路由配置，尚需验证真实触发、未指定目标时的实际首棒、原群通知与升级、恢复及用户交付。

### AC10–12 复审

- U02 仅交接剩余项；U04 区分单项含换行与多项，只有完成项时不分类；U05/Entry `task-experience/2` 校验无推荐、明确目标、改选后重算推荐及独立评估回执。历史回执不能新建，旧实例查询不受此限。
- [派发验证](../../tests/community/core/task/context_collab/collaboration_dsl/test_task_worker_paths.py)：生产 Host 类、SQLite 和模拟发送，首棒、后继均未激活标准包仍收到对应路径；混合激活、普通与历史隔离，撤权、冲突、自定义和无效映射失败。上层六包三路径、下层三包双路径共 24 条路径与接入、上层及派发清单一致。仅适用于新建、标准绑定的 OpenClaw 任务接力，不改变其它模式。
- 联合回归（context_collab、旧接力、架构）2824 通过，1 项失败是未改动的非任务 Bots 路由模块 1001 行超过 1000 行上限。最终 DSL 与模块边界复跑 429 通过，非额外累加。未把远端文件可读性视为派发前已确认：活跃列表不能区分所有未激活原因，真实环境仍需验证宿主显式拒绝、可读性和版本。一律不以路径替代授权。

## 交付与基线

- 12-16 基线：aiworkbench `REL20261209_qz_dev@ddef3c1ce4`，四个辅助包与原角色文件由 `skills/infra/tests/task_scenario/alisd_roles.py` 离线模拟，非真实 Runtime。保留旧 `task-intake`、`task-loop` 作为历史对照。
- Avernet 交付基线为 `REL20261029_task_3@19800e7177`。早期验证工作树的相关 DSL、Product HTTP 和旧 Relay 文件与该基线一致。配套 aiworkbench 提交 `decc539ad`。未修改线上配置或真实授权名单。
- Task 创建复用原 HandOff 受信入口，不增加环境变量、独立签名或白名单；部署和回退见[受信入口说明](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/TASK-HANDOFF.md)。原普通调用没有场景和目标字段。由于现有互动入口无法区分人工和自动，任务场景共用一次阶段修订额度，整轮重做禁用，停止和幂等重放单独处理。

## 历史复现与结果（不计为本次新入口回归）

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
| AC03 | 旧版隔离装配曾隐藏业务工具，已不是验收要求 | 原 Bot 自主取证仍可用；三类协作出口加载 Entry；Worker 不重开根任务 |
| AC04 | 原 HandOff 入口、同一 actor、Profile 和别名拒绝、普通分支 | 实际部署能否限制 Product 路由并保证调用方与发起身份一致 |
| AC05 | 旧版自身优先、外域与首棒精确校验 | 已完成工作不参与推荐；按剩余缺口选人，核实未指定时是否再次招到自身 |
| AC06 | 分环境目录、Space 交集、撤权、后继 single/open、拒绝越界 | 旧搜索语义和历史执行者排除非等价，需用真实样本比较重复承接 |
| AC07 | 目标与约束传递，F1–F3 不同证据输入彼此隔离 | 模型实际判断、跨棒增量验收及文件、链接、报告、代码、导航、群/BBS 均未实测 |
| AC08 | 同键回执、并发、错误改派拒绝、重试与单次修订上限 | 长任务自动回原会话、人工补参、真实停止与未知影响处理 |
| AC09 | 基线快照、相同任务输入及拒绝矩阵 | 真实 A/B 样本数未提供；命中率、成功率、成本、P50/P95、回环和安全事故率无实测数据，不能报零或达标 |

## 下一步准入条件

1. 新会话核对实际指令、工具调用与 U06 受理回执。允许先使用业务 Skill；验收点在决定跨 Bot 协作后，而非首个工具。已有任务只查原实例。单独验证真实授权、通知、用户邀请、人工升级及回原线程交付。
2. U05 为可选增强；仅启用增强时核对 Policy 合规来源及本轮回执。本地正文校验不能替代平台对调用侧的隔离。
3. 同一批授权脱敏输入、模型与可比预算对照旧 A 和完整 B。单 Bot 看误介入与业务退化，不建单不算漏召；协作样本含漏转、直接建群、误用普通模式、失败及交付缺失；跟进样本查重复建单。记录整体成功、协作增量、时间与成本。不得注入参考答案，未核验不放量。
