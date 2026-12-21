# Todo 干预级联重规划 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让一次 Todo 干预成为"级联合法、DO_NOTHING 承接、执行者只收调整指令"的推进：级联违规由后端修复（不拒绝）、planner skill 契约同步增强。

**Architecture:** 一个纯函数级联修复器挂在 `parse_replanning_result` 内部（三条路径共享的唯一解析点），派生值（patches/rerun/结论）都在其后生成；承接逻辑挂在 `append_successor` 建行处；渲染只改 `ReplanningContext.render`；skill 文档在独立 skills 仓库。

**Tech Stack:** Python 3.12 / pydantic（既有 `todo-replan@1` 契约）、SQLAlchemy five-table 存储、pytest（`uv run pytest` 于 `apps/backend/`）。

**Spec:** `apps/backend/specs/2026-12-21-todo-cascade-replan/spec.md`（含 D1–D5 决策与 builder-review 修正，实现前必读）

## Global Constraints

- 修复器固定文案**逐字**：修到 OPTIMIZE → `"根据前序依赖的变化调整当前执行和结果"`；修到 RE_DO → `"重做"`。
- 力度排序：`DO_NOTHING(0) < OPTIMIZE(1) < RE_DO(2)`；修复器仅在总体 `action ∈ {OPTIMIZE, RE_DO}` 时运行（`SHUTDOWN`/总体 `DO_NOTHING` 提案完全不经修复）。
- 承接仅限前一 rollout 同名 stage 且其 DB 状态为 `ACCEPTANCE_SUCCEED`；其余一律不承接（修复器已在更早处把不可承接的 DO_NOTHING 提升为 RE_DO）。
- 日志遵守 payload-free 规范：前缀 `"CONTEXT_COLLAB， "`（全角逗号+空格）与现有 `stage_replanning` 日志一致；只打 stage 名、from/to 枚举、cause，绝不打 planner 原文。
- `todo-iteration@1` 信封 schema、HTTP API 形状均不改；`feedback`/`instruction` 字段继续落库仅审计。
- 每个 Task 结束跑该任务测试并 commit；最后统一回归 `tests/community/core/task/context_collab` + `tests/community/core/task/todos` + `tests/community/repository/task/context_collab`。

## Review Focus

实现者按此自查（每条已挂到对应任务）：

1. **总体 DO_NOTHING 且某前驱不可承接**：绝不能因兜底把咨询性无操作变成重跑 → Task 2 测试。
2. **specs 依赖成环**：修复器必须 `Invalid` fail-closed 而非死循环/静默 → Task 1 测试。
3. **承接后下游派发**：carried 行必须真实解锁下游（派发门槛要求依赖全 `ACCEPTANCE_SUCCEED`）→ Task 4 集成断言。
4. **老 `todo-iteration@1` 行渲染**：含 feedback 的旧行在新 render 下不报错、不出现反馈原文 → Task 3 测试。
5. **修复后派生一致性**：`patches`/`rerun`/总体 action 必须由修复后的 stage 决策推导，`validate_proposal` 精确一致校验通过 → Task 2 端到端断言。

---

### Task 1: 级联修复器 `repair_stage_cascade`（纯函数 + 修复日志）

**Files:**
- Modify: `src/agentclaw/community/core/task/context_collab/l5_methods/stage_replanning.py`
- Test: `tests/community/core/task/context_collab/test_stage_replanning.py`

**Interfaces:**
- Produces:

```python
class CascadeRepair(NamedTuple):
    stage: str
    source: A
    target: A
    cause: Literal["cascade", "carry_unavailable"]

def repair_stage_cascade(
    snapshot: RuntimeSnapshot, stages: tuple[StageAdjustment, ...]
) -> tuple[tuple[StageAdjustment, ...], tuple[CascadeRepair, ...]]
```

- 依赖图取 `snapshot.specs`（`CompiledStage.name` + `CompiledStage.depends_on`）；可承接集合 = `{s.name for s in snapshot.current().stages if s.status is S.ACCEPTANCE_SUCCEED}`（需在本文件补 `StatusEnum as S` 导入）。
- 拓扑序 Kahn；环 → `Invalid("stage dependencies form a cycle")`（specs 理论上已校验，此处防御）。
- 每 stage：`floor = RE_DO if (type is DO_NOTHING and 名 ∉ carryable) else type`；`required = max(floor, *[upstream required])` 按 `_RANK = {DO_NOTHING:0, OPTIMIZE:1, RE_DO:2}`；`required ≠ type` 时替换为 `StageAdjustment(name, required, 固定文案[required])` 并记 `CascadeRepair(name, type, required, "carry_unavailable" if floor≠type else "cascade")`。
- 每条修复在本函数内打一条日志：`logger.info("CONTEXT_COLLAB， product.interactive.cascade_repaired collet_id=%d rollout_id=%d stage=%s from=%s to=%s cause=%s", ...)`（本文件新增 `get_logger()` 模块 logger）。
- 无修复时返回 `(stages, ())` 原样。

- [ ] **Step 1: 写失败测试**（加入 test_stage_replanning.py；快照构造参照该文件 `replanning` fixture，用 `dataclasses.replace` 把 specs/rollouts 扩成 3 段线性链 `d1→d2→d3`，全部 stage 状态 `ACCEPTANCE_SUCCEED`）

```python
def test_cascade_repair_promotes_by_rank_and_logs(caplog): ...   # d1 RE_DO, d2/d3 DO_NOTHING → d2,d3 转 RE_DO "重做"，2 条修复记录
def test_cascade_repair_upstream_optimize_promotes_do_nothing(): ...  # d1 OPTIMIZE, d2 DO_NOTHING → d2 转 OPTIMIZE "根据前序依赖的变化调整当前执行和结果"
def test_cascade_repair_diamond_takes_strongest_upstream(): ...  # d1 OPTIMIZE, d2 RE_DO 共同上游的 d3 DO_NOTHING → RE_DO
def test_cascade_repair_compliant_proposal_unchanged(): ...      # 合规提案原样返回且 repairs == ()
def test_cascade_repair_unavailable_carry_promotes_to_redo(caplog): ...  # d2 前驱非 ACCEPTANCE_SUCCEED 且 d1 DO_NOTHING → d2 转 RE_DO 且 cause=carry_unavailable；下游 d3 级联 RE_DO
def test_cascade_repair_cycle_fails_closed(): ...                # deps 成环 → ContextCollabValidationError
```

  断言用 caplog 抓 `cascade_repaired` 行：包含 `stage=d2 from=DO_NOTHING to=RE_DO cause=cascade`。

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/community/core/task/context_collab/test_stage_replanning.py -k cascade_repair -v`，预期 ImportError/未定义。
- [ ] **Step 3: 实现** `CascadeRepair`、`_RANK`、拓扑序与 `repair_stage_cascade`，签名与字段同上，`A`/`S` 从 `product_status` 导入。
- [ ] **Step 4: 跑测试确认通过**（同 Step 2 命令），并整跑本文件确认无回归。
- [ ] **Step 5: Commit** — `feat(context-collab): add repair_stage_cascade planner-decision fallback`

### Task 2: 接入 `parse_replanning_result`（三路径共享 + DO_NOTHING 闸门）

**Files:**
- Modify: `src/agentclaw/community/core/task/context_collab/l5_methods/stage_replanning.py`（`parse_replanning_result`，现 `require_shutdown_request(...)` 与 `validate_stage_adjustments(...)` 之间）
- Test: `tests/community/core/task/context_collab/test_stage_replanning.py`

**Interfaces:**
- Consumes: Task 1 的 `repair_stage_cascade(snapshot, stages)`。
- Produces: `AdjustmentProposal` 不变，但 stage_adjustments/patches/rerun/message 可能来自修复后决策。

- [ ] **Step 1: 写失败测试**（用本文件现有 `propose(h, payload, feedback)` 端到端 helper）

```python
async def test_violating_downstream_do_nothing_is_repaired_into_rerun(caplog): ...  # 2 阶段链: design OPTIMIZE / build DO_NOTHING → proposal.rerun 含两阶段, build.adjustment=="根据前序依赖的变化调整当前执行和结果", caplog 有 cascade_repaired
async def test_repair_recomputes_overall_action_and_conclusion(): ...               # 提案 overall OPTIMIZE、build 不可承接 → 提升为 RE_DO 后 overall 重算为 RE_DO, message 含 "结论：需要调整，将重新执行。"
async def test_consultation_do_nothing_is_never_repaired(): ...                     # overall DO_NOTHING（即使某 stage 前驱失败）→ 不建修复、stage_adjustments 全空 adjustment, 无 cascade_repaired 日志
```

  三个用例都要断言 `validate_proposal` 级的派生一致性：proposals 的 `patches`/`rerun` 与修复后 `stage_adjustments` 完全一致（这是 Review Focus 第 5 条）。

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现** —— 在 `require_shutdown_request(...)` 之后插入：

```python
if action in {A.OPTIMIZE, A.RE_DO}:
    stages, _repairs = repair_stage_cascade(snapshot, stages)
    if _repairs:
        action = next(
            a for a in reversed(ACTION_PRIORITY) if any(s.type is a for s in stages)
        )
```

  其后现有 `validate_stage_adjustments`、conclusion/plan/reason、patches/rerun 派生全部不动——顺序保证它们自动消费修复后的 `action`/`stages`。
- [ ] **Step 4: 跑本文件全部测试**（现有 `test_all_stage_action_combinations…` 等不得回归；若有用例构造了"下游弱于上游"的合法面数据而被新行为改变，按新契约改断言）。
- [ ] **Step 5: Commit** — `feat(context-collab): repair cascading replanning decisions before stage derivation`

### Task 3: 渲染只含调整、不含反馈原文

**Files:**
- Modify: `src/agentclaw/community/core/task/context_collab/l5_methods/replanning_context.py`（`ReplanningContext.render`）
- Test: `tests/community/core/task/context_collab/test_stage_replanning.py`（新增直接单测）；同步修正 `tests/community/core/task/context_collab/product_profile_service/test_session_continuation.py`、`tests/community/repository/task/context_collab/product_relational/test_replanning_sessions.py`、`tests/community/core/task/context_collab/l1_interoperate_deliver/test_openapi_bot_delivery.py` 中对旧消息文本的断言

**Interfaces:**
- Produces: `render(name, *, continuing)` 输出形态变更：

```
continuing=True（OPTIMIZE 续会话）：  继续在当前会话中优化本阶段任务。／ Stage <name>：本阶段调整优化要求：／ <decision.adjustment>
continuing=False 且 optimizing：     执行本阶段任务。／ 原始任务内容（Collet.content）：… ／ Stage <name>：本阶段调整优化要求：／ <decision.adjustment>
continuing=False 且非 optimizing：    执行本阶段任务。／ 原始任务内容（Collet.content）：… ／ Stage <name>：本阶段重做要求：／ <decision.adjustment>，收尾行 "不沿用历史会话，请基于原始任务内容重新执行。"
```

  空 adjustment 的回退文案：OPTIMIZE → `"按原有要求重新执行本阶段。"`，RE_DO → `"重做"`（校验后不可达，仅防御）。删除 `"当前用户反馈："` 段。`decode_replanning_context`/`compact_previous_context`/`decision`/`reuses_session` 不动。

- [ ] **Step 1: 写失败测试**

```python
def test_render_optimize_continuing_has_only_stage_adjustment(): ...  # 无 "当前用户反馈"、无 "原始任务内容"
def test_render_optimize_fresh_includes_original_content(): ...
def test_render_redo_includes_stage_redo_requirement(): ...          # 含 "Stage d2：本阶段重做要求：" 与 decision.adjustment，不含反馈原文
def test_render_old_envelope_with_feedback_never_surfaces_it(): ...  # Review Focus 第 4 条：feedback 有值的旧信封，输出仍无 "当前用户反馈"
```

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现 render 分支**（结构按上文 Interfaces，保持 `readable_lines` 展开）。
- [ ] **Step 4: 跑三个受影响测试文件整文件**，按新形态更新既有消息断言（如 `test_openapi_bot_delivery.py` 中 `"当前用户反馈：补齐遗漏…"` 的 continuation 断言改为对应 adjustment 文本）。
- [ ] **Step 5: Commit** — `feat(context-collab): dispatch only per-stage adjustment, never raw feedback`

### Task 4: `append_successor` 承接 DO_NOTHING stage 行

**Files:**
- Modify: `src/agentclaw/community/core/task/context_collab/l6_products/persistence/product_successor_writer.py`
- Test: `tests/community/repository/task/context_collab/product_relational/test_replanning_sessions.py`（现有 runtime/plan/terminal/accept helper 直接复用）

**Interfaces:**
- Consumes: `decode_replanning_context(content)` 的 `iteration.decision(name).type`（DO_NOTHING 判定）。

- [ ] **Step 1: 写失败测试**

```python
async def test_successor_carries_accepted_do_nothing_stage_with_artifacts(runtime): ...  # 首轮全 ACCEPTANCE_SUCCEED 后，交互 plan(action="OPTIMIZE", second 由 z_design=DO_NOTHING...) 使 z_design DO_NOTHING、a_build OPTIMIZE：新 rollout 中 z_design 行 status==ACCEPTANCE_SUCCEED、input/artifacts/acceptances/error_msg/session_id 与前行逐列相等且未派发 Bot；a_build 正常派发
async def test_successor_created_event_records_carried_stages(runtime): ...               # successor_created 事件含 "carried_stages": ["z_design"]
async def test_uncarryable_do_nothing_stage_is_not_carried(runtime): ...                  # 首轮 z_design 未完成时提 DO_NOTHING（经修复器已成 RE_DO）→ 新 rollout 无 carried_stages，行为同现状
```

  注意 fixture 的 plan() 里 `"z_design"` 与 `"a_build"` 顺序及依赖（a_build depends_on z_design），DO_NOTHING 需给 adjustment 为空串。

- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现** —— `iteration is not None` 时查询前驱 stage 行：`repository._query(session, StageRolloutRow, axes).filter(StageRolloutRow.collet_rollout_id == last.id)`；决策为 DO_NOTHING 且前行 `row.status == S.ACCEPTANCE_SUCCEED.value` 时建承接行（status/`input`/`acceptances`/`artifacts`/`error_msg`/`session_id`/`assignee_type`/`assignee_uuid` 全部取前行，`name`/axes 取本 spec），记入 `carried` 列表；否则维持现有全新 CREATE 行。事件 payload 加 `"carried_stages": sorted(carried)`。文件需补 `AdjustTypeEnum as A` 导入。
- [ ] **Step 4: 跑 product_relational 目录确认通过**（`append_successor` 其他调用方 collet_harness / test_service_adapter / test_collet_harness 若断言事件字段，新增键为加法不影响）。
- [ ] **Step 5: Commit** — `feat(context-collab): carry accepted do-nothing stages into successor rollouts`

### Task 5: planner skill 契约增强（skills 仓库）

**Files:**
- Modify: `/Users/jian.jiangj/Git/skills/aiworkbench/skills/infra/task-context-collab/context-collab-replan/SKILL.md`
- Modify: `/Users/jian.jiangj/Git/skills/aiworkbench/skills/infra/task-context-collab/context-collab-replan/references/output-contract.md`

- [ ] **Step 1: SKILL.md 增补** —— 在"先判断本次意图"与"统一返回"之间加"级联力度要求"小节：沿 stage 依赖边，下游动作力度不得小于上游（DO_NOTHING < OPTIMIZE < RE_DO）；正例（只想改 s3 → s1/s2 DO_NOTHING、s3 OPTIMIZE/RE_DO、s4 ≥ s3 力度）、反例（上游 RE_DO 下游 DO_NOTHING）；说明后端会兜底修复并记录日志，但正常输出不应触发。
- [ ] **Step 2: output-contract.md 修正** —— 动作语义表加级联约束行；删除/改写两句过时描述：~~"当前五表存储重跑完整工作流，不调整的下游节点也可能重执行"~~ → DO_NOTHING 阶段承接上一轮产物不重执行；~~"OPTIMIZE 的执行者仅收到本次反馈和对应阶段的调整 / RE_DO 向新会话发送原始 Collet 内容及本次反馈"~~ → 执行者只收到原始任务内容与本阶段调整/重做要求，不再收到用户反馈原文。
- [ ] **Step 3: 自查**（无自动化测试可挂）：通读两文件，确认与后端 D1–D4 无矛盾（尤其"DO_NOTHING 必须空 adjustment"与修复文案是后端注入、planner 无需模仿）。
- [ ] **Step 4: Commit（skills 仓库）** — `feat(context-collab-replan): cascade strength rules and post-change executor message contract`

### Task 6: 全量回归与 spec 状态收尾

**Files:**
- Modify: `apps/backend/specs/2026-12-21-todo-cascade-replan/spec.md`（状态行）与 `apps/backend/specs/README.md`（索引状态）

- [ ] **Step 1: 回归** — `uv run pytest tests/community/core/task/context_collab tests/community/core/task/todos tests/community/repository/task/context_collab -q`，全绿；任何既有断言因新契约变化，只允许"按新契约更新断言"，不允许删用例。
- [ ] **Step 2: 更新 spec 状态** 为实现状态（本地验证结论），README 索引同步。
- [ ] **Step 3: Commit** — `feat(context-collab): todo cascade replanning with carried stages and adjustment-only dispatch`
