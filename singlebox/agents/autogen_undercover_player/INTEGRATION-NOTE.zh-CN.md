# AutoGen (`autogen-agentchat`) 异构玩家接入笔记

> 对应任务：[inclusionAI/Avernet#2611](https://github.com/inclusionAI/Avernet/issues/2611)

---

## 1. 协议保证 vs. 引擎自实现边界

把 OpenClaw 玩家替换为 Microsoft AutoGen（`autogen-agentchat`）后，整个系统最清晰的边界在于：**BCN V3 协议只负责传输、路由与生命周期契约，而游戏语义合规与推理隔离必须由接入引擎自己兜底**。

| 维度 | 由 BCN V3 协议 / BCS 保证 | 必须由 AutoGen 引擎与适配层自行实现 |
| :--- | :--- | :--- |
| **身份与连接** | `bot.connect` 分配 `bot_uuid`/`token` 与 `env`；拒绝同 Bot 并发连接（`already_connected`） | 显式协商 `protocol_version: 3`，校验 `unified_run_events` 与 `canonical_session_id`；持久化 `token`，自动调用 `POST /bots/onboard` 并通过 `PUT /bots/{bot_uuid}/visibility` 将可见性设为 `public`（避免非好友主持人建群 403），保持 60s `bot.status` 心跳与指数退避重连 |
| **上下文隔离** | 路由层保证 worker 收不到群广播，只下发当前节点可见的 `[Input]` 与 `[Upstream Outputs]` | 每次 `chat.send` 为 AutoGen 创建**全新无状态的 `AssistantAgent` 实例**（禁止跨 session 共享 `model_context`），并严格以完整 canonical `bcs_session_id` 为键维护 `chat.history` 与本局遗言私有记忆（仅保存本人的 `(seat, word)`） |
| **静默观察** | 通过 `chat.inject` 区分“只记录、不回复”的消息 | 收到 `chat.inject` 时只写本地历史并返回 `ok: true`，绝不触发 AutoGen 推理或上行 `chat` Run Event |
| **Run ID 关联与取消** | 下发带唯一 `id`（如 `smnode-<run>-<node>-<attempt>`）的 `chat.send`；取消时下发精确 `(session_key, run_id)` 的 `chat.abort` | 直接复用 BCS 投递帧的 `id` 作为 `run_id`（不自造随机 `run-*`，确保状态机 ACK、终态 `chat` 事件 `runId` 与 `chat.abort` 三方 ID 完全一致）；同会话重复投递幂等 ACK、跨会话冲突拒收；维护 `run_id → asyncio.Task` 与 `_aborted_run_ids` 集合硬拦截迟到帧 |
| **游戏规则合规** | 裁判脚本 `undercover.py` 在汇总阶段做 `check_text` 遮蔽与 `parse_vote` 计票 | OpenClaw 原先靠 Skill 软约束；移植到 AutoGen 后，我们在 `autogen_player.py` 中增加了确定性任务分类器 + 规则守护重试循环（最多 2 次反馈纠偏），并将单测直接交叉挂载到未修改的 `undercover.py` |

---

## 2. 实际踩过的 6 个关键坑

1. **真实 BCS 端口与 `onboard` + `visibility=public` 缺一不可**
   - 本地 `singlebox` 默认 BCS 端口为 **`21000`**（而非 `30800`），且仅完成 WebSocket `bot.connect` 不会把 Bot 写入可被建群选中的清单。联调真实 BCS 时进一步发现：调用 `POST /bots/onboard` 后默认 `visibility` 为 `protected`，若未同步调用 `PUT /bots/{bot_uuid}/visibility`（`{"visibility": "public"}`），非好友的 OpenClaw 主持人建群或派发节点会收到 `403 Bot is not friends`。我们在 `default_onboard_bot()` 中补齐了这两步（并显式关闭 `trust_env` 与 WebSocket 代理，避免本机全局代理拦截 `127.0.0.1`）。
2. **`run_id` 必须直接沿用 BCS 投递帧的 `id`（`request_id`）**
   - 初版适配层在收到 `chat.send` 后自行生成了随机 `run-*` 作为 `run_id`，虽然本地测试通过，但在真实 BCS 状态机与 Workbench `/ws` `chat.abort` 链路中会引入额外的别名映射风险。重构为直接复用 `frame["id"]` 作为 `run_id` 后，我们在真实 BCS `:21000` 上实测验证了两条链路：
     - **真实状态机节点**：`sm-43c41ce6-3e13-4f11-aaca-c6533eae74df/speak_1`（`delivery_request_id == ACK run_id == final runId == smnode-sm-43c41ce6-3e13-4f11-aaca-c6533eae74df-speak_1-0`），181ms 完成并返回合规发言；
     - **真实 Workbench `/ws` `chat.abort`**：向真实 BCS 发送 `chat.abort` 后，BCS 经 `/ws/bot` 下发精确 `params.run_id == chat.send.id`（`d68471d0-bafb-4b41-955c-0fae5057f31c`），`BcnV3Runtime` 立即取消运行中协程、回复 `aborted: true` 且 **0 条迟到帧**发出。
3. **遗言任务（`bcs_assign_task`）故意不包含本人词与座位号**
   - 阅读 `undercover.py::cmd_render_ping()` 可知，遗言任务经主持人输出通道派发，为防人类看到出局者的词，任务正文刻意不包含该玩家的座位号与词牌。因此 `AutoGenUndercoverPlayer` 在内存中按 `session_key` 隔离缓存本局 `(seat, word)`，收到遗言任务时自动提醒 LLM 不要怀疑自己，并用缓存的词牌执行 `check_speech_violation()` 防泄词校验。
4. **隐藏节点：`【投票预备确认】`（`vote_start`）与真实 BCS `[Upstream Outputs]` 串扰**
   - `undercover.py::render_vote_yaml()` 会把投票 DAG 的唯一入口 `vote_start` 派给首位存活 Bot，要求**原样复述**「`投票开始，请大家投出一票，等待主持人公布结果。`」。联调真实 BCS 状态机时我们抓到一个仅在真机暴露的隐蔽坑：投票节点 `vote_N` 的提示词会在 `[Upstream Outputs]` 中带入 `vote_start` 的原话，若对整段消息做子串匹配，会把真正的 `vote_1` 误判为 `vote_start`。因此我们将 `parse_task_spec()` 严格限定在 `[Instruction]` 区块与 `node_id` 上解析，并补齐了真实 BCS 提示格式的回归单测（`test_vote_node_ignores_vote_start_echo_in_upstream_outputs`）。
5. **泄词判定的三种精确模式与 PK 投票约束**
   - `undercover.py::check_text()` 同时拦截完整词、连续 2 字片段以及拆散全字；`parse_vote()` 在 PK 阶段禁止弃权且仅允许投给 PK 候选人。我们在 `autogen_player.py` 中完整对齐这两套校验并加入自动带错因重试。
6. **`autogen-ext` 接入非 OpenAI 官方模型名需显式提供 `model_info`**
   - `OpenAIChatCompletionClient` 指向本地 vLLM / SGLang / DeepSeek / Qwen 等兼容端点时必须显式传入 `model_info`，否则会抛出 `ValueError`。我们在 `AutoGenAssistantBackend` 中默认提供兼容 `model_info`。

---

## 3. 验证证据清单

- **协议与边界单测**（`pytest -v test_bcn_runtime.py test_autogen_player.py` — **10/10 通过**）：
  - `test_bcn_v3_send_inject_history_and_session_isolation`：覆盖 `bot.connect` V3 握手、`POST /bots/onboard` 回调、`bcs_session_id` 缺失拒绝、`chat.inject` 静默 ACK、`chat.send` 复用 `request_id` 作为 `run_id`（含同会话幂等与跨会话拒收）、`chat.history` 会话隔离与终态 `chat.abort` 幂等返回；
  - `test_bcn_v3_abort_cancels_and_suppresses_late_output`：实测精确取消运行中任务、拒绝跨 session 取消，并验证 **0 条迟到帧发出**；
  - `test_default_onboard_bot_registers_and_sets_public_visibility`：验证 `POST /bots/onboard` + `PUT /bots/{bot_uuid}/visibility`（`public`）自动完成；
  - `test_autogen_player.py`：直接导入仓库未修改的 `undercover.py` 验证发言重试、自投拦截、PK 禁弃权、拆字泄词检测、遗言每会话缓存，以及真实 BCS `vote_N` 节点 `[Upstream Outputs]` 包含 `vote_start` 原话时不误判的回归用例。
- **真实 BCS `:21000` 协议与 `chat.abort` 实测**：
  - 真实 BCS 状态机运行 `sm-43c41ce6-3e13-4f11-aaca-c6533eae74df/speak_1` 验证 `delivery_request_id == ACK run_id == final runId`（181ms `completed`）；
  - 真实 Workbench `/ws` `chat.abort` → `/ws/bot` `chat.abort` 验证精确 `run_id`（`d68471d0-bafb-4b41-955c-0fae5057f31c`）即时取消且 0 条迟到事件。
- **真实 BCS + OpenClaw + AutoGen 3 局混合牌桌对局**（`validation/game-01~03.zh-CN.md` & `validation/summary.json`）：
  - 真实 Rust `bcs`（`:21000`）+ OpenClaw `2026.5.12`（1 主持人 + 4 玩家）+ `autogen-agentchat==0.7.5`（1 玩家）+ 1 人类输入席位（`Qwen3.8-27B`，未修改 BCS 与 `undercover.py`），**3 局全部自然 `FINISHED` 且 BCS Session `completed`**（12/12 状态机 Run、82 节点全 `completed`，覆盖 2 轮 + 遗言与平票 PK 发言/PK 投票），AutoGen 玩家共发言 5 次（**0 违规**）、`vote_start` 4/4 精确回显、投票 6 次（**6/6 = 100% 合法票**）、人类恢复消息 **0 次**。

---

## 4. AI 使用策略报告

- 使用 AI 编码助手梳理了 `docs/bot-integration.zh-CN.md` 的 BCN V3 帧规范、BCS `bcs-ws` 的 `run_id` / `chat.abort` 源码路径与 `undercover.py` 状态机契约，并辅助完成适配层与测试编写。
- 所有关键缺陷均通过**真实 BCS `:21000` + 真实 OpenClaw `2026.5.12` + 真实 H100 vLLM（`Qwen3.8-27B`）联调**实测暴露并闭环修复：
  1. 实测发现仅 `POST /bots/onboard` 默认 `visibility=protected` 会导致非好友主持人建群 403，随即补齐 `PUT /bots/{bot_uuid}/visibility`（`public`）及单测；
  2. 实测发现真实 BCS `vote_N` 节点的 `[Upstream Outputs]` 会带入 `vote_start` 原话导致全文本匹配误判 `vote_1`，随即收紧 `parse_task_spec()` 仅解析 `[Instruction]` 与 `node_id` 并补齐回归单测；
  3. 实测跑通真实状态机节点 `run_id` 关联、真实 `/ws` `chat.abort` 取消链路与 3 局完整混合对局，所有日志均直接导出自真实 BCS SQLite 与原主持人状态文件（附 SHA-256 校验值）。
