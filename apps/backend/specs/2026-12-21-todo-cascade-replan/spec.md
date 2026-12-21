# Todo 干预级联重规划：DO_NOTHING 承接、纯调整指令派发与后端级联兜底

| | |
| --- | --- |
| 状态 | **本地实现与隔离验证通过，未部署**；planner skill 契约已同步增强，见下方验证结论与已知边界 |
| 范围 | 产品运行时（非代理模式）interactive 干预链路与 successor 持久化读端路由审计；不涉及 collaboration 代理模式、HTTP API 形状、信封 schema |
| 关联 | [2026-12-13-context-collab-scoped-interaction](../2026-12-13-context-collab-scoped-interaction/spec.md)、planner skill `context-collab-replan`（skills 仓库） |

## 背景与意图

当前 ProductProfileService.interinteractive（非代理模式）的干预链路存在两个行为缺陷与一个输出规范缺口：

1. **整链重跑**：`append_successor` 对后继 rollout 的所有 stage 一律建全新 `CREATE` 行，规划契约里"不调整的下游节点也可能重执行"描述的就是这个行为——一次局部调整会重跑完整工作流，浪费 Bot 执行资源并制造与规划意图不符的副作用。
2. **反馈原文直发执行者**：`ReplanningContext.render` 把用户反馈原文（"当前用户反馈："段）直接拼进发给 Stage 执行 Bot 的消息，执行者同时收到反馈原文与阶段调整，指令噪声大且 planner 的 per-stage 调整结果没有被独立授权使用。
3. **级联力度无约束**：planner 的 `todo-replan@1` 输出对"下游动作力度不得小于上游"没有任何约束（`validate_stage_adjustments` 只校验覆盖与汇总一致性），会产出例如"上游 RE_DO、下游 DO_NOTHING"这种数据流上不可能兑现的决策。

本变更让一次调整为：**DO_NOTHING 的 stage 承接上一轮产物不重跑；执行者只收到本 stage 的调整指令；级联违规由后端兜底修复并记录日志**，planner skill 作为主要防线在源头减少违规输出。

## 决策

### D1 干预力度级联规则（权威定义）

按 stage DAG 依赖边（`snapshot.specs` 的 `depends_on`）约束动作力度：

```
力度：DO_NOTHING(0) < OPTIMIZE(1) < RE_DO(2)
规则：对每条依赖边 (upstream → downstream)：rank(downstream.action) ≥ rank(upstream.action)
```

- 上游 `RE_DO` → 下游必须 `RE_DO`（用户确认：中间重做了，后续肯定要重做）。
- 上游 `OPTIMIZE` → 下游可为 `OPTIMIZE` 或 `RE_DO`，即下游可继续优化但不允许"上游已改、下游照抄旧产物"（用户确认：s2 OPTIMIZE + s3 OPTIMIZE 允许，力度不能小于前面）。
- 上游全部 `DO_NOTHING` → 下游任意（DO_NOTHING 承接即发生在这个前缀上）。
- `SHUTDOWN` 语义不变：SHUTDOWN 支配整个工作流，不产生 successor，与级联规则无交集。

### D2 后端级联兜底（修复而非拒绝）

用户明确要求：级联违规**不拒绝**，后端主动修复。实现为拓扑序力度传播：

- **挂载点（builder review 修正）**：修复器置于 `AdaptiveStageImprovementStrategy.propose_adjustment` 内部——在 planner 原始决策解析后、`parse_replanning_result` 派生 `patches`/`rerun`/面向用户结论**之前**执行。这是唯一能同时覆盖三条路径的位置：单模式 interactive、multi 模式 interactive（`multi_rollout_controller` 直接调 `propose_adjustment`，不经 `AdaptiveProductFeedbackInteraction`）、以及自治 `adapt` 反馈路径。修复位置必须在派生之前，否则修复后的 stage 决策与已派生的 `patches`/`rerun`/结论互相矛盾，会被 `validate_proposal` 的精确一致性校验拒绝。
- **总体动作为 `DO_NOTHING` 时不开修复器（含级联腿与 D3 承接兜底腿）**：防止"全 DO_NOTHING 提案因某 stage 前驱失败被提升为 RE_DO"把一次咨询性无操作变成重跑，与 D3 的前提一致。`SHUTDOWN` 在更早分支返回，天然不经过修复器。
- `required(stage) = max(自身 action, max(required(所有上游)))`；`required > 自身` 时提升该 stage 至 `required` 级别，并将 `adjustment` 替换为按**修复目标级别**取的固定文案（维护者拍板，用户给的两例正好覆盖两档）：
  - 修到 `OPTIMIZE` → "根据前序依赖的变化调整当前执行和结果"
  - 修到 `RE_DO` → "重做"
- 传播天然多级：如 4 stage 全 DO_NOTHING 而 s2 被用户要求重做时，s3、s4 逐级传播为 RE_DO（修复自身也会作为下一轮传播的上游）。
- 总体 `action` 在修复后重算（按现有 `ACTION_PRIORITY` 汇总），避免触发"overall and per-stage replanning actions disagree"校验误报；若重算改变了总体动作，`parse_replanning_result` 的面向用户"结论"行按重算后动作重新生成，方案与原因两行保留 planner 原文（维护者拍板——消息属于持久化回执契约，仅结论行允许重生成）。
- **日志**：每修复一个 stage 打一条 `CONTEXT_COLLAB` INFO 日志（沿用 runtime 前缀与 payload-free 规范），含 stage 名、from/to 动作，例：`product.interactive.cascade_repaired stage=<name> from=DO_NOTHING to=OPTIMIZE`。日志挂在策略层，multi/自治路径的修复同样可见。
- planner skill 是主要防线（见 D5），后端修复仅是残余违规的兜底；正常路径不应出现修复日志。

### D3 DO_NOTHING 的 stage 承接上一轮产物（前提：总体非 DO_NOTHING）

- **前提（用户确认）**：仅在总体动作为 `OPTIMIZE`/`RE_DO`、即创建 successor 时生效；总体 `DO_NOTHING` 与现状完全一致——不创建 successor、不撤销在跑 stage、仅按现有规则推进 advance 意图。
- **可承接状态限定为 `ACCEPTANCE_SUCCEED`（builder review 修正）**：派发门槛是"依赖全部 `ACCEPTANCE_SUCCEED`"（`rollout_engine` 就绪判定），承接一个 `RUN_FINISHED` 的 stage 会让下游永久卡死且无驱动其验收的路径；multi 模式的既有承接实现（`rollout_lifecycle.append_rollout`）同样只复用 `ACCEPTANCE_SUCCEED`，本设计与其对齐。因此：前驱同名 stage 为 `ACCEPTANCE_SUCCEED` → 承接；为 `RUN_FINISHED`/`REVIEWING`/失败/未完成/首轮不存在 → D2 修复器提升为 `RE_DO`（文案"重做"），与级联修复同一机制、同一日志。
- `append_successor` 中，决策为 `DO_NOTHING` 且可承接的 stage 不再建全新 `CREATE` 行，而是 copy 前一 rollout 同名 stage 的 `input`、`artifacts`、`acceptances`、`error_msg`、`session_id`，状态置 `ACCEPTANCE_SUCCEED`，使下游依赖视为已满足、DAG 立即可推进。
- `successor_created` 事件新增 `carried_stages` 清单（承接 stage 名单），与现有 `affected_stages` 并列，保留审计。
- **multi 模式边界（维护者拍板）**：级联修复器为共享逻辑，multi 的 stage 决策同样受 D1 约束；但 multi 自身的承接机制（`append_rollout` + `reused_from`/`dispatch_state=reused` 记录）与就绪语义已经存在且与新规则一致，本变更不改 multi 的承接实现。

### D4 派发消息只含调整，不含反馈原文

- `ReplanningContext.render` 删除"当前用户反馈："段及其 `feedback` 展开行。
- `OPTIMIZE`（续会话）分支：保持"继续在当前会话中优化本阶段任务。/ Stage X：本阶段调整优化要求：<decision.adjustment>"。
- `RE_DO`（新会话）分支：改为"执行本阶段任务。/ 原始任务内容（Collet.content）：…/ 本阶段重做要求：<decision.adjustment> / 不沿用历史会话。"——不再引用用户反馈。
- 信封 `todo-iteration@1` **不 bump schema、不改字段**：`feedback` 与 `instruction` 继续落库仅作审计与读端展示；仅渲染端不再使用 feedback。旧 rollout 行为读取兼容。
- `readable_task_text` 的中文标签展示不动（读端契约）。

### D5 planner skill 作为主要防线（skills 仓库）

- `context-collab-replan` 的 `SKILL.md` 与 `references/output-contract.md` 增加 D1 的级联力度要求与正反例（含"只想改 s3 时 s1/s2 应 DO_NOTHING、s4 应 OPTIMIZE/RE_DO"的形状指引），要求 planner 输出前自查。
- 同步修正契约中因本变更过时的两句话：
  - ~~"当前五表存储重跑完整工作流，不调整的下游节点也可能重执行"~~ → DO_NOTHING 阶段承接上一轮产物不重执行。
  - ~~"OPTIMIZE 的执行者仅收到本次反馈和对应阶段的调整 / RE_DO 向新会话发送原始 Collet 内容及本次反馈"~~ → 执行者只收到原始任务内容与本阶段调整/重做要求，不再收到用户反馈原文。

## 非目标

- 不改 collaboration 代理模式的任何行为。
- 不改 `<collet>/interactive` HTTP API 形状、请求/响应字段。
- 不对级联违规做拒绝式校验（明确用户决策）。
- 不 bump `todo-iteration@1` 信封 schema。
- 不改 MultiRollout@1.0（平行 best-of-N）的并行分支力度语义——级联规则作用于 stage DAG 依赖边；平行分支间的力度关系由该机制自身的 generation 隔离保证。

## 验证计划

- 单测：修复器（合规提案原样通过；DO_NOTHING→OPTIMIZE；OPTIMIZE→RE_DO；多级传播；总体重算；D3 承接不可用兜底）；`render` 两分支形状（无反馈原文段）；`append_successor` 承接行字段逐一相等、事件含 carried_stages、总体 DO_NOTHING 路径不建 successor 不携带。
- 集成：interactive 全链路（planner 返回违规决策 → 修复 → 日志 → successor 承接 → 派发消息形状）；老 `todo-iteration@1` 行渲染兼容。
- 回归：context_collab + todos 全量套件。
- skill 仓库：SKILL.md/output-contract.md 措辞自查（无结构化测试可挂）。

## 实施落点

| 变更 | 文件 |
| --- | --- |
| 级联修复器（新函数） | `core/task/context_collab/l5_methods/stage_replanning.py` |
| 修复调用点 + 修复日志 | `core/task/context_collab/l5_methods/hosted_rollout_capabilities.py`（`AdaptiveStageImprovementStrategy.propose_adjustment`，派生之前） |
| 承接 stage 行 + 事件 | `core/task/context_collab/l6_products/persistence/product_successor_writer.py` |
| 派发消息渲染 | `core/task/context_collab/l5_methods/replanning_context.py` |
| planner 契约与要求 | skills 仓库 `task-context-collab/context-collab-replan/SKILL.md`、`references/output-contract.md` |

## 验证结论与已知边界

以下均为**本地隔离验证**结论：未部署、未做线上切换，不声称任何环境可用性。

- **回归结果（2026-12-21，分支 feat/todo-cascade-replan@5bafbef2da）**：`uv run pytest tests/community/core/task/context_collab tests/community/core/task/todos tests/community/repository/task/context_collab -q` 全绿 — 3563 passed（core 2361、todos 517、repository 685），0 failed。单一职责新增断言随各变更提交（级联修复器、render 形状、承接行字段/审计）。
- **已知边界：planner 读端不含依赖边**。planner 侧的 replanning 读工具（replan_context）当前不向 planner 暴露 stage 的 `depends_on` 依赖边，planner 无法在输出前完整自查 D1 级联力度。因此 planner skill 的契约级联要求只是软约束，**级联合规实际以后端修复器（D2）为准**——这符合"后端兜底为权威防线"的设计意图，残余违规会被修复并记录 `CONTEXT_COLLAB` 日志。
- **新增读端审计 `product_runtime.stage.carried`**：承接行不产生 dispatch 审计，改以私有 `product_runtime.stage.carried` 审计把前驱已验证路由绑定到新行，路由读取端按该审计还原承接 stage 的 SessionRoute；`successor_created` 事件同时带 `carried_stages` 名单（审计面变更见 `l6_products/persistence/RELATIONAL-STORAGE.md`）。
- **已知边界：回滚窗口为单向读兼容**。承接行靠 `product_runtime.stage.carried` 审计绑定 SessionRoute；若本变更上线后创建了承接后继、再回滚到旧版本二进制，旧读端不认识该审计，`get_collet` 对该 Collet 会因"bound stage has no dispatch audit"整体 fail-closed（读失败，静默降级不存在）。部署必须按灰度→可回滚窗口规划，回滚前需确认窗口内不存在含承接行的 Collet（或接受这些 Collet 在回滚期间不可读）。
