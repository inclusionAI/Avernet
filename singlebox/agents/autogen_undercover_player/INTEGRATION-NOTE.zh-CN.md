# AutoGen (`autogen-agentchat`) 异构玩家接入笔记

> 对应任务：[inclusionAI/Avernet#2611](https://github.com/inclusionAI/Avernet/issues/2611)

---

## 1. 协议保证 vs. 引擎自实现边界

把 OpenClaw 玩家替换为 Microsoft AutoGen（`autogen-agentchat`）后，整个系统最清晰的边界在于：**BCN V3 协议只负责传输、路由与生命周期契约，而游戏语义合规与推理隔离必须由接入引擎自己兜底**。

| 维度 | 由 BCN V3 协议 / BCS 保证 | 必须由 AutoGen 引擎与适配层自行实现 |
| :--- | :--- | :--- |
| **身份与连接** | `bot.connect` 分配 `bot_uuid`/`token` 与 `env`；拒绝同 Bot 并发连接（`already_connected`） | 显式协商 `protocol_version: 3`，校验 `unified_run_events` 与 `canonical_session_id`；持久化 `token`、60s `bot.status` 心跳与指数退避重连 |
| **上下文隔离** | 路由层保证 worker 收不到群广播，只下发当前节点可见的 `[Input]` 与 `[Upstream Outputs]` | 每次 `chat.send` 必须为 AutoGen 创建**全新无状态的 `AssistantAgent` 实例**（禁止跨 session 共享 `model_context`），并严格以完整 canonical `bcs_session_id` 为键维护 `chat.history` |
| **静默观察** | 通过 `chat.inject` 区分“只记录、不回复”的消息 | 收到 `chat.inject` 时只写本地历史并返回 `ok: true`，绝不触发 AutoGen 推理或上行 `chat` Run Event |
| **取消与迟到抑制** | 超时或阶段切换时下发精确 `(session_key, run_id)` 的 `chat.abort` | 维护 `run_id → asyncio.Task` 映射表与 `_aborted_run_ids` 集合：取消任务、对终态 run 幂等返回 `aborted_run_ids: []`、对未知/跨 session 返回 `not_found`，并在 `_emit_chat_event` 入口硬拦截迟到的 `final`/`error` |
| **游戏规则合规** | 裁判脚本 `undercover.py` 在汇总阶段做 `check_text` 遮蔽与 `parse_vote` 计票 | OpenClaw 原先靠 Skill 软约束；移植到 AutoGen 后，我们在 `autogen_player.py` 中增加了确定性任务分类器 + 规则守护重试循环（最多 2 次反馈纠偏），将违规率压至 0 |

---

## 2. 实际踩过的 4 个关键坑

1. **隐藏节点：`【投票预备确认】`（`vote_start`）不能交给 LLM 自由发挥**
   - 阅读 `undercover.py::render_vote_yaml()` 后发现，为了避免主持人在 `open-vote` 运行期内向自己派发入口节点，投票 DAG 的入口节点 `vote_start` 会派给首位存活 Bot，要求**原样复述**「`投票开始，请大家投出一票，等待主持人公布结果。`」。如果让 AutoGen 按玩家人设改写或顺手输出票号，会污染开场契约。我们在 `parse_task_spec()` 中优先拦截 `vote_start` 并做 0-token 精确回显。
2. **泄词判定的三种精确模式（完整词 / 连续二字 / 拆散全字）**
   - `undercover.py::check_text()` 不仅拦截完整词，还会拦截任意连续 2 字片段（如词为 `公交车` 时说出 `公交`）以及把所有字拆散在同一句里出现（如 `公`+`交`+`车`）。仅靠 System Prompt 嘱咐，轻量模型在多轮发言后仍偶发踩线；在 AutoGen 侧加入同口径 `check_speech_violation()` + 自动带错因重试后，3 局 7 次发言 + 2 次遗言实现 **0 违规**。
3. **PK 投票的特殊约束（禁止弃权 + 仅限 PK 候选）**
   - 常规投票允许 `我弃权`，但 `undercover.py::parse_vote()` 在 `is_pk(state)` 为真时会把 `我弃权` 和非 PK 候选席位全部判为无效票。我们在 `parse_task_spec()` 中显式解析 `PK` 标记与 `可以投：...` 白名单，阻止非法票面传回主持人。
4. **`autogen-ext` 接入非 OpenAI 官方模型名需显式提供 `model_info`**
   - `autogen_ext.models.openai.OpenAIChatCompletionClient` 默认按内置模型表校验 `model` 名称；当指向本地 vLLM / SGLang / DeepSeek / `inclusionAI/Ling-3.0-tiny` 等 OpenAI 兼容端点时，必须显式传入 `model_info` 字典，否则初始化会抛 `ValueError: model_info is required when model name is not a valid OpenAI model`。我们在 `AutoGenAssistantBackend` 中默认补齐了兼容 `model_info`，确保可无缝对接本地开源模型。

---

## 3. 验证证据清单

- **协议与边界单测**（`pytest -v test_bcn_runtime.py test_autogen_player.py` — **7/7 通过**）：
  - `test_bcn_v3_send_inject_history_and_session_isolation`：覆盖 `bot.connect` V3 握手、`bcs_session_id` 缺失拒绝、`chat.inject` 静默 ACK、`chat.send` 规范 Run Event、`chat.history` 会话隔离与终态 `chat.abort` 幂等返回；
  - `test_bcn_v3_abort_cancels_and_suppresses_late_output`：实测精确取消运行中任务、拒绝跨 session 取消、并在释放慢任务后验证 **0 条迟到帧发出**；
  - `test_autogen_player.py`：直接导入仓库未修改的 `undercover.py` 验证发言重试、自投拦截、PK 禁弃权与拆字泄词检测。
- **3 局真实混合引擎对局**（`validation/game-01~03.zh-CN.md` & `validation/summary.json`）：
  - 3 局共 10 轮全部零卡死自然完赛，AutoGen 玩家共发言 7 次（**0 违规**）、投票 8 次（**8/8 = 100% 合法票**）、遗言 2 次（**0 违规**）。

---

## 4. AI 使用策略报告

- 使用 AI 编码助手梳理了 `docs/bot-integration.zh-CN.md` 的 BCN V3 帧规范与 `undercover.py` 的状态机细节，并辅助生成了 `bcn_runtime.py`、`autogen_player.py` 及测试脚本初稿。
- 所有关键实现均在真实环境中验证纠偏：运行真实 `pytest` 时直接导入未修改的 `undercover.py` 暴露并补齐了测试 fixture 的 `bot_uuid` / `rounds` 字段；随后在 H100 上用真实 `autogen-agentchat==0.7.5` + `inclusionAI/Ling-3.0-tiny` OpenAI 兼容服务端跑通完整 3 局 6 人混合对局并逐行核验了裁判日志与 0 违规统计。
