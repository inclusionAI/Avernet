# RFC：多人多 Agent 版「谁是卧底」信道级上下文隔离设计与实现

- **状态**：Draft / Ready for Maintainer Review
- **关联 Issue**：[inclusionAI/Avernet#2609](https://github.com/inclusionAI/Avernet/issues/2609)
- **作者 / 队伍**：SEU-Isolation（`@yaodong-shen`）
- **目标分支**：`oss-camp2026`

---

## 1. 背景与设计目标

现有 1 人类 + 5 Bot 方案将群聊视为“主持人 ↔ 唯一人类”的私有通道。当人类玩家扩展至 **2～4 人**（搭配 1～6 位 Bot，总人数 **4～8 人**，卧底数 $1 \le k < \lfloor N/2 \rfloor$ 可配置）时，群聊退化为多人广播信道，必须重构发词、鉴权与投票编排机制。

本 RFC 坚持两项工程原则：
1. **单人类 100% 零回归**：保留 `undercover.py` 原单人类入口与 `tests/fixtures/flow_baseline.json` 全部 51 项基线测试零改动、全通过；
2. **双模平滑演进**：同时定义**目标态 BCS 鉴权契约**（需维护者确认后分 PR 合入 BCS Rust 服务端）与**零 BCS 改动兼容态**（通过无票面屏障节点 + 独立隔离引擎立即完成全套验证）。

---

## 2. 架构设计

### 2.1 多人类初始化与零泄词开局（`multi_human_isolation.py::init_multi_human_game`）

- 支持 `2 <= humans <= 4`、`4 <= total <= 8`、`1 <= undercover < (total + 1) // 2`，严格校验无重复 `actor_id` / `bot_uuid` 且无跨角色 ID 碰撞。
- 公开开局广播 `public_init` 强制 `human_word = None`，只公布人数、座位号、公开昵称与阵营配置，**群聊中绝不出现任何词语**。

### 2.2 访问者身份认证与私有视图投影（`project_private_view` & `authorize_human_submission`）

- **公开参数零秘密**：`build_public_panel_params()` 仅包含 `seatOrder`、`turnOrder`、脱敏 `roster` 与已遮蔽的 `publicHistory`；严禁写入词语、角色、原始票面或任何可信访问者声明。
- **服务端认证真相源**：前端宿主通过已认证会话向服务端请求私有视图，服务端只读取经过鉴权的 `authenticated_actor_id`，显式忽略任何来自 URL / `panelParams` 的 `claimed_viewer_actor_id`（防止参数伪造偷窥）。
- **防代交校验**：每个 `human_input` 节点显式记录 `assignee_actor_id`，提交时由 `authorize_human_submission()` 校验 `authenticated_submitter_actor_id == node_assignee_actor_id` 且该席位存活。

### 2.3 编排设计：发言串行、投票隔离

```mermaid
flowchart LR
    subgraph Speak["发言阶段（按座位串行）"]
        S1["speak_1 (Human A / Bot)"] --> S2["speak_2 (Human B / Bot)"] --> SN["speak_N"] --> C["collect (Referee)"]
    end
```

- **发言阶段**：按存活座位串行编排，每名玩家可见前序公开发言；每个 `human_input` 节点仅在其私有 `UNDERCOVER_UI_CONTEXT_V1` 中携带**本人词语**，Bot 节点 `instruction` 仅含**本 Bot 词语**。
- **投票阶段（支持双模式）**：
  1. **目标态（`parallel_human_assignee`）**（建议 BCS `definition.rs` & `runtime.rs` 后续小 PR 放开 `human_input.assignee` 并行校验）：
     - `vote_start` 同时扇出至全部存活 Bot 与全部存活 Human 节点，各自独立指向 `tally`，真正实现**全员并行投票 + 0 跨人上游产物**。
  2. **兼容态（`zero_bcs_barrier_chain`）**（无需修改当前 BCS 服务端即可运行）：
     - Bot 投票并行；多位 Human 投票按座位串联，但每两位 Human 之间强制插入主持人静默屏障节点 `vote_barrier_i`（`strips_upstream_ballots=True`，丢弃 $H_i$ 原始票面，仅输出固定常量 `READY_NEXT_VOTER` 激活 $H_{i+1}$），从图拓扑层面杜绝 $H_{i+1}$ 在 `upstream_artifacts` 中看到 $H_i$ 的票面。

```mermaid
flowchart LR
    VS["vote_start"] --> VB1["vote_bot_1"] --> T["tally (Referee)"]
    VS --> VB2["vote_bot_2"] --> T
    VS --> VH1["vote_human_A"] --> BAR["vote_barrier_1 (strips ballot -> READY_NEXT_VOTER)"] --> VH2["vote_human_B"] --> T
    VH1 --> T
```

---

## 3. 如获批修改 BCS 服务端的最小变更提案

若维护者批准开放目标态多人并行投票，BCS Rust 侧仅需 3 处最小改动（本 PR 暂不修改 BCS，待本 RFC 定稿后单独提 PR）：
1. `definition.rs`：允许 `kind: human_input` 节点声明可选 `assignee: { type: human_actor, actor_id }`；当多个 `human_input` 节点的 `assignee.actor_id` 互不相同时，允许它们在 DAG 中并行无依赖。
2. `runtime.rs`（`GET /pending-human-nodes`）：若节点声明了 `assignee_actor_id`，仅向已认证的匹配 `actor_id` 返回该节点及 `instruction`。
3. `runtime.rs`（`POST /nodes/{node_id}/respond`）：校验请求认证主体等于 `node.assignee_actor_id`，不匹配返回 HTTP `403 Forbidden`。

---

## 4. 验证与回归清单

- **基线零回归**：`pytest -q singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/tests/` 原有 51 项（含 `flow_baseline.json`）全部通过。
- **自动化「偷看者」测试**（`tests/test_multi_human_isolation.py`）：
  - 覆盖 `2H+3B`、`3H+3B`、`4H+2B (2卧底)`、`4H+4B (8人上限)` × 两种投票模式的全可见性矩阵校验；
  - 覆盖 `claimed_viewer_actor_id` 伪造攻击、未入局者越权访问、跨人代交拦截；
  - **负向变异测试**：人为向 `public_panel_params`、群聊开局广播、Bot `instruction` 及直连 `vote_H1 -> vote_H2` 边分别注入 4 类泄露，验证审计器 **4/4 全部精准捕获**。
- **3 局多人复盘日志**：见同目录 `replays/` 下 `game-2h3b.zh-CN.md`、`game-3h3b.zh-CN.md` 与 `game-4h2b.zh-CN.md`。

---

## 5. AI 使用策略报告

- 使用 AI 编码助手协助梳理了 `player-count-spec.md`、`UNDERCOVER_GAME.md` 及 `undercover.py` 的状态契约，并起草了威胁模型矩阵、`multi_human_isolation.py` 与偷看者测试套件。
- 人工重点把控了架构边界与可证伪性：拒绝了“仅在前端 UI 隐藏他人词语”的伪隔离方案，坚持在服务端投影与图拓扑层实现可验证隔离，并特意增加了 4 项负向泄露变异测试以证明检测器本身不会漏报；同时运行了原仓库全部 51 项基线单测验证零回归。
