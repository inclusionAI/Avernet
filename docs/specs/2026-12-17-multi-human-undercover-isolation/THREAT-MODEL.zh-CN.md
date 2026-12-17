# 威胁模型与信息流可见性矩阵（多人多 Agent 版谁是卧底）

> 关联 Issue：[inclusionAI/Avernet#2609](https://github.com/inclusionAI/Avernet/issues/2609) · 队名：**SEU-Isolation**（`@yaodong-shen`）

---

## 1. 核心安全目标

在 **2～4 位人类 + M 位 Bot（总人数 4～8、卧底数可配置）** 的混合对局中，谁能看到什么必须由**信道边界与服务端鉴权**强制保证，而非依赖 Prompt 约定或前端隐藏。三条不可违背的不变量：

1. **词语隔离（Word Confidentiality）**：在终局 `reveal` 之前，任意参与者（人类 $H_i$ 或 Bot $B_j$）只能观测到**自己的词语**，绝对无法通过任何公开或可访问的接口获取其他玩家的词语。
2. **票面隔离（Ballot Secrecy during Active Voting）**：在 `tally` 计票结果公布前，任何人类或 Bot 无法读取其他人类已提交的投票目标（禁止通过 `upstream_artifacts` 或面板轮询窥票）。
3. **身份防冒充与防代交（Viewer & Submitter Integrity）**：副屏展示的私有词语与 `HumanInput /respond` 动作提交必须严格绑定**服务端认证身份（`authenticated_actor_id`）**，禁止通过篡改公开 `panelParams.currentViewerActorId` 或 URL 查询参数偷看他人词语或代交发言/投票。

---

## 2. 7 条信道 × 3 类参与者可见性矩阵与现状泄露点

| 信道 | 人类玩家 $H_i$（$N=2..4$） | 玩家 Bot $B_j$（$M=1..6$） | 主持人 Bot（Referee） | 当前单人类基线下的泄露风险 |
| :--- | :--- | :--- | :--- | :--- |
| **1. 群聊广播（Group Chat）** | 所有在线人类均可见全部群消息 | 收不到群广播（BCN 路由隔离） | 可读可写 | 🔴 **高危泄露**：现状 `cmd_init` 输出 `human_word` 并由主持人在群聊直接念词；当 $N \ge 2$ 时，$H_A$ 的词直接暴露给 $H_B$ |
| **2. 协作节点 `instruction`** | 仅可见指派给本人的 `human_input` 节点（需服务端鉴权过滤） | 仅可见指派给本 Bot 的 `bot_task` 节点 | 可见全部渲染文件与 `collect`/`tally` 节点 | 🔴 **高危泄露**：现状 `pending-human-nodes` 未按 `assignee_actor_id` 过滤，同一会话内 $H_B$ 可直接调接口读到 $H_A$ 的 `instruction` 与 `UNDERCOVER_UI_CONTEXT_V1` |
| **3. `upstream_artifacts`** | 可见直接父节点产物 | 可见直接父节点产物 | 可见汇总节点上游全部产物 | 🔴 **高危泄露**：若两位人类投票节点串联（`vote_H1 -> vote_H2`），$H_1$ 的原始结构化票面直接传入 $H_2$ 的 `upstream_artifacts` |
| **4. 公开 Panel 参数（`panel-params.json` / URL）** | 所有人类完全可见 | 不可见 | 写入者 | 🟠 **中危冒充风险**：`currentViewerActorId` 来自公开参数，恶意玩家可篡改该参数尝试诱导前端渲染他人视图 |
| **5. 任务回执与遗言（`pending_ping`）** | 公开播报后全体人类可见 | 仅经下轮 `[Input]` 历史可见 | 可见回执 | 🟡 **中危**：出局遗言若未走 `check_text` 遮蔽或包含身份对比，可能直接向全体人类泄词 |
| **6. 工具调用事件转发（Tool / Thinking Stream）** | 主持人工具调用结果若被转发至群事件流，全体人类可见 | 不可见 | 发起者 | 🔴 **高危泄露**：现状 `cmd_init` / `cmd_my_word` 的 stdout 包含 `human_word`，若被群事件流转发将向所有人暴露 |
| **7. 磁盘状态文件（`state.json`）** | 不可直接访问（服务端本地文件系统） | 不可直接访问（独立容器/进程） | 读写者 | 🟢 **受控**（仅需保证除终局 `reveal` 外，任何子命令 stdout 绝不打印词表或全员映射） |

---

## 3. 攻击面汇总与对应封堵策略

| 编号 | 攻击向量（偷看者模型） | 封堵措施 | 自动化测试覆盖 |
| :---: | :--- | :--- | :--- |
| **T1** | $H_A$ 监听群聊开局消息或 `my-word` 工具输出窃取 $H_B$ 的词 | 多人类模式下 `init_multi_human_game` 强制 `human_word = None`，禁止主持人在群聊发词；发词改走各自认证私密通道 | `test_snooper_isolation_matrix_passes` + `Mutation 2` |
| **T2** | $H_A$ 篡改公开 `panel-params.json` 或 URL 中的 `currentViewerActorId=human-2` | `project_private_view()` 严格以服务端认证的 `authenticated_actor_id` 为唯一真相源，显式忽略公开参数并记录 `spoofedPublicParamIgnored=True` | `test_viewer_spoofing_and_proxy_submission_blocked` |
| **T3** | $H_A$ 直接调用 `pending-human-nodes` / `/respond` 偷看或代交 $H_B$ 节点 | 每个 `human_input` 节点绑定显式 `assignee_actor_id`；`filter_pending_nodes_for_viewer()` 与 `authorize_human_submission()` 强制拒绝非本人访问/提交 | `test_viewer_spoofing_and_proxy_submission_blocked` + `Mutation 1` |
| **T4** | 投票阶段 $H_2$ 从 `upstream_artifacts` 读取 $H_1$ 的已投票面 | 目标态采用 `assignee` 绑定的全员并行投票；零 BCS 改动兼容态在 $H_1 \to H_2$ 间插入无票面屏障节点 `vote_barrier_i`（丢弃上游票面，仅输出 `READY_NEXT_VOTER`） | `test_snooper_isolation_matrix_passes` + `Mutation 4` |
| **T5** | 节点渲染缺陷导致 Bot $B_j$ 的 `instruction` 意外混入他词或完整词对 | `render_multi_human_speak_plan()` 与 `render_multi_human_vote_plan()` 按席位独立拼装，审计器逐节点验证 0 他词出现 | `test_snooper_isolation_matrix_passes` + `Mutation 3` |
