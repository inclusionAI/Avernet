# Context Collab Relay 分布式接力模式技术方案

- 日期：2026-12-03
- 状态：**协议层与产品配置契约已实现；Relay 执行适配器（ProductProfile → RelayRunner 持久化/调度）为下一增量**。
- 拥有模块：Backend `core/task/context_collab`（L5 Relay Method、L6 Goal-only Relay Product、Profile 配置持久化）。
- 架构约束：[架构宪法](../../../../docs/arch/arch.rules.md)、[CI](../../../../docs/arch/ci.enforce.md)、[边界格式](../../../../docs/arch/context-boundary-format.md)、[协议测试](../../../../docs/arch/protocol-contract-tests.md)。
- 协议规范：ACCS-306 Relay Method Profile（本增量随附 L5/L6 实现）。

## 1. 需求与结论

### 1.1 需求

在 `context_collab` 的协议层支持“分布式接力协作”：

1. 不预先规划 Stage 图；每一棒 Agent 完成自己的工作后，自主判断剩余缺口并决定下一棒。
2. 没有中心化规划节点；下一棒通过 L2 搜推接口发现候选，再由当前持棒 Agent 显式选择。
3. 上下文/结果/状态通过 Baton（接力棒）在 Agent 之间传递。
4. 代办产品可配置 Relay 类型任务：只需配置目标（以及少量边界参数），不配置 Workflow。

### 1.2 关键术语与编号修正

需求文档将 Relay 称为 “ACCS-305 Relay Method Profile”。仓库现状中
ACCS-305 已经是 **Method Extension Profile（方法扩展规则）**，不是某个具体方法。Relay 作为一个
新方法必须遵守 ACCS-305 的扩展准入和一致性要求，但编号应为 **ACCS-306**。
本实现采用 ACCS-306，并在 ACCS-105 的 L5 方法清单中把它登记为本地扩展。

### 1.3 推荐方案

```text
L4 原语      Task / Activity / Query / Message / Artifact / Decision
L5 Relay     RelayMethodProfile@0.1
             ├── Baton / RelayRunner / HandoffRecord / RelayLeg 值对象
             ├── 状态机（Baton/Runner/Handoff）
             └── RelayRunnerService（Initiate/Accept/Complete/Query/Handoff/Decline/
                 DeclareComplete/DeclareFailed/Expire/Terminate）
L6 Product   Goal-only Relay Profile
             ├── RelayConfig（max_legs/deadline/leg_timeout/idle/initial_agent_query）
             ├── 仅 Relay Method 的 MethodCompositionTemplate
             └── Profile YAML：mode=relay + 可选 goal + relay 配置（无 stages）
```

**不做的事**：不把 Relay 表达成“单 Stage Workflow”，不预先展开接力链，
不把 L2 Query 结果自动变成授权或绑定，不在 Profile 中固化一个 Todo 的目标。

## 2. 与现有实现的关系

| 现有能力 | 位置 | Relay 的复用方式 |
| --- | --- | --- |
| L5 方法注册表与组合矩阵 | `l5_methods/method_profile.py`、`method_composition.py` | 新增 `Relay@0.1`；Relay 可被 Single/Group/Swarm 嵌套，也可把一棒委托给 Single/Group/Swarm |
| Method policy 编码 | `l5_methods/method_policies.py`、`value_codec.py` | 新增 `RelayMethodPolicy(config: RelayConfig)` |
| Profile 持久化 | `ac_context_collab_product_profile` | 复用同一张表；新 schema `context-collab/relay@1`，不新增表 |
| Profile Service API | `ProductProfileServiceProtocol` | 新增 `create_relay_product_profile(name, goal?, relay_config)` |
| 代办产品配置入口 | `adapters/http/task/product_profiles.py` | 新增 `POST .../product_profiles/relay` |
| L2 搜推 | 由宿主注入的 `RelayNextAgentQueryPort` | Query 无副作用；只返回候选与打分 |
| 事件审计 | 宿主注入的 `RelayEventSink` | 发出 RelayInitiated/BatonAccepted/LegCompleted/... |

### 2.1 为什么不用现有 Swarm/Workflow 冒充

- `SwarmStagesPolicy` 要求固定 YAML stage 图；Relay 没有图，只有动态链。
- `MultiRollout` 是“固定工作流的多候选/多轮”，不是“每棒自行决定下一棒”。
- 若把 Relay 编码成单 Stage，会把“下一棒是谁”重新交给中心化调度，违背需求。

## 3. L5 数据模型

### 3.1 RelayConfig

```python
RelayConfig(
    max_legs=10,                      # 1..100
    deadline_secs=7200,
    leg_timeout_secs=1800,            # <= deadline_secs
    auto_terminate_on_idle_secs=3600, # <= deadline_secs
    initial_agent_query=RelayAgentQuery(
        required_capabilities=("code_generation",),
        preferred_agent_tags=("backend",),
        allow_fallback=True,
        max_candidates=10,
    ),
    completion_criteria=RelayCompletionCriteria(
        description="tests pass",
        artifact_patterns=("*.java", "test_report.md"),
    ),
)
```

`initial_agent_query` 只用于第一棒发现；后续每棒可以基于 gap_analysis 复用或
覆盖查询条件。`completion_criteria` 是参考条件，不替代每棒自主判断。

### 3.2 Baton

| 字段 | 语义 |
| --- | --- |
| `baton_id` / `relay_binding_ref` / `task_ref` | 稳定身份与 L4 Work 引用 |
| `sequence` / `max_legs` | 当前棒次与硬上限 |
| `carried_context` | summary、gap_analysis、suggestion、key_artifacts、handoff_history |
| `current_holder` | 当前持棒 AgentRef；AWAITING_NEXT/终态可为空 |
| `accepted_at` / `lease_until` | 当前棒的租约 |
| `handoff_log` | 只追加的 HandoffRecord 链 |
| `deadline` | 总体截止时间 |
| `state` | 见 §3.4 |

### 3.3 HandoffRecord / RelayLeg

`HandoffRecord` 记录 from/to Agent、from/to sequence、reason、context_snapshot_ref、
时间与状态（PROPOSED/ACCEPTED/DECLINED/TIMED_OUT）。`RelayLeg` 记录一棒的实际
执行摘要、gap_analysis、产物引用、开始/完成时间与终态。

### 3.4 状态机

```text
Baton:
  READY -> RUNNING -> HANDING_OFF -> READY（交棒成功）
                                  -> AWAITING_NEXT（无候选/全部拒绝）
  AWAITING_NEXT -> HANDING_OFF（重新查询）
  READY -> HANDING_OFF（下一棒 Declined）
  RUNNING -> COMPLETED | FAILED | CANCELLED
  HANDING_OFF / AWAITING_NEXT -> FAILED | CANCELLED
  终态不再迁移

RelayRunner:
  INITIATING -> RUNNING -> COMPLETED | FAILED | CANCELLED
  INITIATING -> FAILED | CANCELLED

Handoff:
  PROPOSED -> ACCEPTED | DECLINED | TIMED_OUT
```

非法迁移统一抛 `ContextCollabValidationError`，不会静默修正或覆盖已提交状态。

## 4. L5 操作语义

| 操作 | 前置 | 副作用 | 后置 |
| --- | --- | --- | --- |
| `Initiate` | 合法 RelayConfig、目标、绑定引用 | 创建 Runner+Baton，查询/指定第一棒 | Runner=INITIATING，Baton=READY |
| `AcceptBaton` | Baton=READY 且 agent 是 holder | 建租约，Handoff→ACCEPTED | Runner=RUNNING，Baton=RUNNING |
| `CompleteLeg` | Runner/Baton=RUNNING，holder+租约有效 | 追加 Leg，写 carried_context | Baton=HANDING_OFF |
| `QueryNext` | Baton=HANDING_OFF/AWAITING_NEXT | 仅查询，无选择副作用 | 记录 query_id + 候选 |
| `Handoff` | 最新 query_id、next_agent 在候选中、from 是 holder | 追加 PROPOSED HandoffRecord | Baton=READY（下一棒），sequence+1 |
| `Decline` | Baton=READY，agent 是 holder | Handoff→DECLINED | Baton=HANDING_OFF，可重查 |
| `DeclareComplete` | RUNNING，holder+租约有效 | 追加最终 Leg | Runner/Baton=COMPLETED |
| `DeclareFailed` | 非终态 | 写终止原因 | Runner/Baton=FAILED |
| `ExpireLeg` | RUNNING 且租约已过期 | 追加 TIMED_OUT Leg | Baton=HANDING_OFF，等待恢复查询 |
| `Terminate` | 非终态 | 写终止原因 | Runner/Baton=CANCELLED |

**幂等**：每个操作携带 `operation_id`；已应用的 operation 重放返回当前聚合且不重复发事件。
幂等账本按 `(runner_id, operation_id)` 绑定操作种类与请求摘要；同一个 ID 复用于不同操作会拒绝。
QueryNext 的幂等记录同时保存返回的 query_id 与候选快照，后续 Handoff 清空当前查询后，
重放仍返回原查询结果；超时失败也用同一 kind/digest 记账，重试返回同一个 FAILED 聚合。
**CAS**：`RelayBatonRepository.save(runner, expected_revision)` 必须做乐观并发校验。
**无授权副作用**：Query 只返回候选；只有 Handoff/AcceptBaton 产生选择/执行效果。
**G1**：`RelayAuthorizationPort` 是构造期必填接缝；未安装时默认拒绝所有状态变更
（`DenyAllRelayAuthorization`）。Host 必须校验真实调用者与被操作 Agent 的身份。
**租约/超时**：`AcceptBaton` 建租约；`ExpireLeg` 回收过期租约；`check_deadlines`
由宿主 tick 调用，对总体 deadline 与 `auto_terminate_on_idle_secs` 做 fail-closed。
**查询过滤**：服务端再次过滤 Query 返回值中的已访问 Agent、重复项和超出
`max_candidates` 的候选，不信任查询适配器单方面输出。

### 4.1 事件

`RelayInitiated`、`BatonAccepted`、`LegCompleted`、`NextAgentQueried`、
`BatonHandedOff`、`BatonDeclined`、`RelayCompleted`、`RelayFailed`、
`RelayCancelled`、`RelayLegTimedOut`。事件 payload 只含关联 ID、棒次、
Agent 引用、计数和长度，不复制完整上下文正文。

## 5. L6 产品配置

### 5.1 Goal-only Relay Profile

Profile 的 `stages` 槽位保存 relay YAML；没有 `stages:` 键：

```yaml
mode: relay
# goal 可选：可复用的 BotTeam/代办模板省略，由每条 Todo 的 content 提供
goal: Implement the user module
relay:
  max_legs: 10
  deadline_secs: 7200
  leg_timeout_secs: 1800
  auto_terminate_on_idle_secs: 3600
  initial_agent_query:
    required_capabilities: [code_generation]
    preferred_agent_tags: [backend]
    allow_fallback: true
    max_candidates: 10
  completion_criteria:
    description: tests pass
    artifact_patterns: ["*.java", "test_report.md"]
```

规范实现：

- `RelayProductDefinition(goal: str | None, config: RelayConfig)`；
- `default_relay_composition(config)` 只包含一个 `Relay@0.1` Method 和
  `RelayMethodPolicy`，不生成任何 Swarm/Stage 声明；
- `compile_configuration(...)` 对 relay YAML 返回空 stage 元组和 Relay policy，
  并拒绝 workflow composition 与 relay YAML 混用；
- Profile 持久化 schema 为 `context-collab/relay@1`，由 `encode_config` /
  `decode_config` 往返，不新增 SQL 列或表。

### 5.2 产品 API

`POST /api/v1/collaboration/task/products/profiles/relay`
（内部别名 `POST /api/v1/collaboration/task/context_collab/product_profiles/relay`）：

```json
{
  "name": "relay-coding-team:v1",
  "goal": "Implement the user module",
  "relay_config": {
    "max_legs": 6,
    "deadline_secs": 3600,
    "leg_timeout_secs": 900,
    "auto_terminate_on_idle_secs": 1200,
    "initial_agent_query": {
      "required_capabilities": ["code_generation"],
      "preferred_agent_tags": ["backend"],
      "allow_fallback": true,
      "max_candidates": 10
    }
  }
}
```

`name` 在 tenant/env 内幂等；相同 name 返回既有 Profile，不覆盖配置。
`goal` 可省略，用于“模板级 Relay 小队”；实际 Todo 的 content 在运行期作为目标。
Relay Profile 与现有 Profile 一样在创建后即为 ONLINE，配置不可原地修改；调整 relay
选项需要以新的 name/版本重新创建，这与现有不可变 Profile 生命周期一致。

### 5.3 执行边界（本增量明确未接线）

现有 ProductProfile 运行时的 `RolloutEngine` 固定按预编译 Stage 列表执行，
而 Relay 的 Leg 是运行期动态产生的。因此本增量：

- **允许**创建/读取/持久化 Relay Profile（产品可配置）；
- **拒绝**对 Relay Profile 调用 `create_product_collet`，返回明确错误
  `relay ProductProfiles require the relay execution adapter`；
- `RelayRunnerService` 的领域运行时已经完整实现并通过单测，宿主必须在下一增量
  安装：持久化 `RelayBatonRepository`、L2 `RelayNextAgentQueryPort`、
  `RelayEventSink`，并把 Collet content 作为 `initiate(goal=...)` 的输入。

这避免把 Relay 伪装成“零 Stage 的 Workflow”而生成不可执行的 Collet。

## 6. 验收对照

| 需求 AC | 本增量状态 | 证据 |
| --- | --- | --- |
| AC-P1 Relay Profile 数据模型/操作语义 | PASS（实现） | `relay_profile.py`、`relay_runner.py`、`test_relay_profile.py` |
| AC-P2 Task 配置扩展 `collaboration_mode + relay_config` | PASS（Profile 层） | `relay_product.py`、`test_relay_product.py` |
| AC-P3 Baton 状态机/非法迁移 | PASS | `test_relay_profile.py`、`test_relay_runner.py` |
| AC-P4 RelayRunner 生命周期 | PASS（领域服务） | `test_relay_runner.py` |
| AC-P5 Handoff 完整记录 | PASS | `test_relay_runner.py` |
| AC-P6 L2 Query 无副作用/候选发现 | PASS（端口契约） | 查询桩与 `NextAgentQueried` 测试 |
| AC-P7 向后兼容 | PASS | 既有 1780 个 context_collab 用例通过 |
| AC-R1..R10 运行时全部 | PARTIAL/UNVERIFIED | 领域 Runner 已覆盖；ProductProfile 持久化/调度适配器未接线 |
| AC-U1..U4 产品 UI | UNVERIFIED | 本增量为后端契约；Todo UI 下一增量 |

## 7. 验证

```bash
cd apps/backend
uv run pytest tests/community/core/task/context_collab/test_relay_profile.py \
  tests/community/core/task/context_collab/test_relay_runner.py \
  tests/community/core/task/context_collab/test_relay_product.py \
  tests/community/core/task/context_collab/product_profile_service/test_relay_profile_service.py -q
uv run pytest tests/community/core/task/context_collab -q
```

实际结果见交付说明；未执行真实 L2 搜推服务、MySQL/OceanBase 迁移、远程 Bot 调度和浏览器 UI。

## 8. 风险与后续

| 风险 | 处理 |
| --- | --- |
| Relay 链路过长/上下文膨胀 | `max_legs` + `deadline_secs` 硬上限；后续可做 Baton 上下文压缩 |
| 无合适下一棒 | Query 为空 → AWAITING_NEXT；`auto_terminate_on_idle_secs` 超时或人工终止 |
| A→B→A 循环 | 查询排除已出现 Agent；Handoff 只接受本次 query 候选 |
| 候选匹配被误当授权 | 明确端口契约：Query 无副作用，AcceptBaton/Handoff 才产生效果 |
| Relay Profile 被误当 Workflow 执行 | `create_product_collet` fail-closed 并提示安装 Relay 执行适配器 |
