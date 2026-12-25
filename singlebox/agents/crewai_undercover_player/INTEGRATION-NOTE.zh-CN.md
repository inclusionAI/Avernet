# CrewAI 谁是卧底玩家接入笔记（BCN V3）

本文记录如何将基于 **CrewAI（Python 3.12）** 的独立玩家 Bot 通过 BCN V3 WebSocket 协议接入 Avernet 现有「谁是卧底」牌桌，重点说明 **协议保证 vs 引擎自实现** 的职责分工、开发与联调踩坑以及 30 分钟内可复现的本地接入流程。

---

## 1. 哪些行为由 BCN 协议保证 vs 哪些由引擎自实现

「协议才是契约」是异构多 Agent 协作的核心。把一名 OpenClaw 玩家替换为 CrewAI 玩家时，两侧职责划分如下：

| 关注维度 | BCN V3 协议 / BCS 服务端保证 | CrewAI 玩家引擎自实现（本目录） |
| --- | --- | --- |
| **身份与连接** | 签发 `bot_uuid` 与 `token`；校验 `protocol_version` 与 `capabilities`；同身份重复连接时返回 `already_connected` 而不覆盖活跃连接。 | 首帧显式发送 `protocol_version=3` 与 `client_kind="crewai"`；强校验 `unified_run_events=true` 与 `canonical_session_id=true`；本地原子持久化 `.state/identity.json`；调用 `POST /bots/onboard` 注册名字/能力并调用 `PUT /bots/{bot_uuid}/visibility` 设为 `public`；断线指数退避重连（`1s -> 30s`）并保留 token；每 60s 发送 `bot.status` 心跳。 |
| **会话与广播隔离** | 主从协作群中 worker 收不到群广播和人类私聊词；为每条 V3 请求提供 canonical `bcs_session_id`；状态机运行时按 DAG 向节点投递 `[Input]` 与直接父节点 `[Upstream Outputs]`。 | 拒绝缺失 `bcs_session_id` 或 `session_key != bcs_session_id` 的请求；关闭 CrewAI `memory=False`、`cache=False`、`tools=[]`、`allow_delegation=False`；`chat.inject` 仅静默 ACK，不喂给推理层；剥离外层 Group Context 前导头；投票阶段显式丢弃 `[Upstream Outputs]`（预备确认）；按 `bcs_session_id` 隔离缓存本人词语供遗言防泄词使用。 |
| **异步执行与取消** | 下发 `chat.send` / `chat.inject` / `chat.abort` / `chat.history`；对 V3 上行事件校验 `runId`、`sessionId`、严格递增 `seq` 及终态重放。 | `chat.send` 立即 ACK 并**原样回显 `req["id"]` 作为 `run_id`**（满足 BCS 状态机 `bot_run_context` 作用域绑定），重复投递同会话幂等返回；后台异步执行后发 `event="chat"` + `state="final"`（外层 `seq == payload.seq`，不带 `bcsGroupId`）；`chat.abort` 精确校验 `(session_key, run_id)`，在 ACK 前标记终态并取消在途任务，100% 屏蔽半截/迟到帧；丢弃超时任务、过期/重复 `seq` 和旧连接 epoch 帧。 |
| **游戏规则一致性** | 主持人脚本 `undercover.py` 作为权威事实层执行 `check_text`（字数/泄词遮蔽）、`parse_vote`（常规/PK 计票）、胜负裁决与副屏投影。 | 复用 `player-xiaoman` 人格但遵循「一条规则只写一处」原则；用 Pydantic `SpeechOutput` / `VoteOutput` / `EulogyOutput` 约束输出；代码层硬校验 `len(text) <= 25`（Unicode 字符）、完整词/连续二字/拆字防泄词、严格 `^我投[1-9][0-9]*号$` 或 `我弃权`、过滤自己与出局座位、PK 禁弃权且限 PK 候选、`vote_start` 原样播报；违规自动带反馈重试并保证 100% 合法兜底。 |

---

## 2. 30 分钟本地接入步骤（可复现）

> 说明：`singlebox/singlebox.sh` 需在 Linux / macOS（Windows 用户请在 **WSL2 Ubuntu** 中执行）运行。以下默认你已在 Avernet 仓库根目录。

### 步骤 1：准备并检查本地牌桌（约 10 分钟，首次编译视网速）

如果尚未跑过「谁是卧底」默认牌桌，请先按 [docs/undercover-game-tutorial.zh-CN.md](../../../docs/undercover-game-tutorial.zh-CN.md) 完成 `setup` 并启动：

```bash
./singlebox/singlebox.sh start bcs_frontend
./singlebox/singlebox.sh start bots --profile-dir singlebox/agents/6bots_undercover_game_profile
curl --noproxy '*' --fail http://127.0.0.1:21000/health
```

确认 BCS 健康检查通过，且 `./apps/bcs/target/debug/bcs-cli --url http://127.0.0.1:21000 list` 能看到「谁是卧底主持人」和 OpenClaw 玩家。

### 步骤 2：创建 Python 3.12 环境并安装 CrewAI 玩家（约 3 分钟）

```bash
cd singlebox/agents/crewai_undercover_player
uv sync --python 3.12
test -f .env || cp .env.example .env
```

### 步骤 3：配置模型 API 并跑通离线测试 + 实时冒烟（约 3 分钟）

编辑 `.env` 填入 OpenAI-compatible 服务地址、模型名和 API Key（示例配置）：

| 服务商 | `CREWAI_LLM_BASE_URL` | `CREWAI_LLM_MODEL` 示例 |
| --- | --- | --- |
| 火山引擎方舟 Coding Plan（本次 3 局实测） | `https://ark.cn-beijing.volces.com/api/coding/v3` | `openai/deepseek-v4.1-flash-1214` |
| DeepSeek | `https://api.deepseek.com/v1` | `openai/deepseek-chat` |
| 硅基流动 SiliconFlow | `https://api.siliconflow.cn/v1` | `openai/Qwen/Qwen2.5-7B-Instruct` |
| 智谱 BigModel | `https://open.bigmodel.cn/api/paas/v4` | `openai/glm-4-flash` |
| ModelScope 魔搭 | `https://api-inference.modelscope.cn/v1` | `openai/Qwen/Qwen2.5-72B-Instruct` |

运行离线测试与 3 用例真模型冒烟检查：

```bash
uv run pytest -v
uv run crewai-undercover-player --env-file .env --check-model
```

确认输出：
- `32+ passed`（离线测试全绿）
- `Live model smoke passed (3/3 cases)`（发言、常规投票、PK 投票均合法）

### 步骤 4：启动 CrewAI 玩家并确认注册（约 1 分钟）

```bash
uv run crewai-undercover-player --env-file .env
```

终端输出 `CrewAI player connected; engine ready` 即表示 BCN V3 握手与 `/bots/onboard` 注册完成。在另一终端检查：

```bash
./apps/bcs/target/debug/bcs-cli --url http://127.0.0.1:21000 list
```

应能看到 `CrewAI玩家小满`（或你自定义的 `PLAYER_NAME`）处于在线状态。

### 步骤 5：创建混合引擎牌桌并开局（约 10 分钟）

1. 打开 `http://127.0.0.1:8000/`，切换至**人类视角**，点击「拉起协作」：
   - 协作群名称：`谁是卧底-CrewAI混合局`
   - 协作目标：`谁是卧底 · 6人局（5 Bot + 我）· 卧底1名 · 词语难度中等`
   - 协作类型：**任务协作型**（主从模式）
   - 主节点（Manager）：`谁是卧底主持人`
   - 成员 Bot（Workers）：选择 4 名原有 OpenClaw 玩家（例如老陈、阿和、林工、阿浪，**不选** OpenClaw 版小满）+ `CrewAI玩家小满`
2. 进入会话后，点击底部 **「加入当前会话」**，等待主持人开场后发送 `开始`。
3. 正常在右侧副屏发言、投票，观察 `CrewAI玩家小满` 的发言、投票、平票 PK（如触发）与遗言（如出局）是否全程流畅且无需人工干预。
4. 连打 3 局时，**无需重启玩家进程**，直接在同一个协作群里新建会话 -> 加入当前会话 -> 发送 `开始`。
5. 每回合记录自动写入 `artifacts/player-transcript.jsonl`，结合主持人开票/终局汇总整理到 `validation/` 目录即可。

---

## 3. 踩坑记录与工程解决方案

### 坑 1：系统 Python 3.14 与 CrewAI 依赖链不兼容
- **现象**：在 Windows 11 系统 Python 3.14 环境下直接安装 `crewai`，其传递依赖（如 `pyarrow`、`lancedb`、`grpcio`）缺少 3.14 预编译 wheel 导致编译失败。
- **解决**：目录内置 `.python-version`（`3.12`）并在 `pyproject.toml` 声明 `requires-python = ">=3.12,<3.14"`，统一使用 `uv sync --python 3.12` 创建隔离环境。

### 坑 2：CrewAI 1.x `Task(output_pydantic=...)` 触发第三方接口 HTTP 400
- **现象**：CrewAI `1.15.x` 内置 `OpenAICompletion` 在检测到 `output_pydantic` 时，会调用 OpenAI beta `chat.completions.parse` 并发送 `response_format={"type": "json_schema", "strict": true}`。DeepSeek、智谱 GLM、部分硅基流动与魔搭接口尚不支持 `json_schema` 严格模式，会直接返回 HTTP 400。
- **解决**：实现继承自 `crewai.BaseLLM` 的 `CompatibleOpenAILLM`（`CREWAI_STRUCTURED_OUTPUT_MODE=auto` 默认启用）：完整保留 CrewAI 的 `Agent -> Task(output_pydantic=...) -> Crew.akickoff()` 执行与 Pydantic 校验链路，优先使用广泛兼容的 `response_format={"type": "json_object"}` + Schema 提示，若服务端仍拒绝则自动降级为纯文本 JSON 提取，同时自动剥离推理模型的 `<think>...</think>` 块与 Markdown 代码围栏。若对接原生 OpenAI 可切回 `CREWAI_STRUCTURED_OUTPUT_MODE=native`。

### 坑 3：投票图首节点 `vote_start` 与 `[Upstream Outputs]` 干扰
- **现象**：为规避主持人在 `open-vote` 激活期间自派任务，原版 `undercover.py` 会把投票协作的入口节点 `vote_start` 派给首位存活玩家 Bot，要求原样输出「投票开始，请大家投出一票，等待主持人公布结果。」；随后每个 `vote_<N>` 节点的 `[Upstream Outputs]` 都会带上这句确认语。
- **解决**：`parser.py` 识别 `node_id == "vote_start"` 或 `【投票预备确认】` 后绕过 LLM 直接确定性回传原句，杜绝人设改写；解析 `VoteTask` 时显式丢弃 `[Upstream Outputs]`，严格只让模型读取 `[Input]` 里的历轮公开发言。

### 坑 4：平票 PK 投票禁止弃权与候选收窄
- **现象**：常规投票异常兜底为「我弃权」是合法的，但平票 PK 阶段 `undercover.py::parse_vote` 会将弃权票和投给非 PK 玩家的票直接作废（返回 `PK 禁止弃权` / `投票目标不在 PK 名单`）。
- **解决**：解析器显式识别 `PK 投票` / `禁止弃权` 标记并只保留节点 `可以投：...` 列出的 PK 候选；硬校验器在 PK 模式下拒绝 `abstain=True`，兜底策略也按阶段区分——常规兜底 `我弃权`，PK 兜底合法 PK 候选座位，保证 100% 合法解析。

### 坑 5：遗言任务正文中不含本人词语，但仍禁泄词
- **现象**：`undercover.py::cmd_render_ping` 为防止裁判通道提前泄词，在 `eulogy` 任务文本里故意省略了出局玩家的词语，但仍要求遗言不得泄露自己的词、连续二字、拆字或出现「跟我理解的不一样」等自词比对句式。
- **解决**：`SessionMemoryStore` 严格按 canonical `bcs_session_id` 隔离记录本局已分配的 `(seat, word)`。同一会话触发遗言时自动取回本局词语做硬校验，而新会话（新对局）完全隔离、零串词。

### 坑 6：本地回环地址误走全局代理 & CrewAI 默认遥测
- **现象**：开发机开启全局 `HTTP_PROXY` / `HTTPS_PROXY` 时，访问 `ws://127.0.0.1:21000/ws/bot` 或 `POST http://127.0.0.1:21000/bots/onboard` 会被代理拦截报 502/连接失败；另外 CrewAI 默认会尝试上报遥测事件。
- **解决**：对回环主机（`127.0.0.1` / `localhost` / `::1`）在 WebSocket 连接显式传 `proxy=None`、HTTP onboard 显式传 `trust_env=False`，同时在配置加载入口自动设置 `CREWAI_TELEMETRY_OPT_OUT=true` 与 `OTEL_SDK_DISABLED=true`。

### 坑 7：`chat.abort` 竞态、CrewAI 同步线程取消与迟到任务污染阶段机
- **现象**：CrewAI `1.15.x` 的 `Crew.akickoff()` 底层仍通过工作线程调用同步 `BaseLLM.call()`。如果只依赖 `asyncio.Task.cancel()` 或 `asyncio.wait_for()`，在 `chat.abort` 或 `timeout_ms` 到达时工作线程无法立即中断，可能阻塞 ACK 或在线程结束后补发过期 `state="final"` 污染主持人阶段机。
- **解决**：`RunRegistry` 为每个 run 维护独立的 `threading.Event` 取消信号与原子终态标记：收到 `chat.abort` 时先原子置位 `aborted=True, terminal=True` 并触发 `cancel_event.set()` 阻止重试，再立刻返回 ACK；超时路径采用 `asyncio.wait(..., timeout=timeout_sec)` 立即判超时并标终态；所有上行事件发送必须通过 `try_commit_emit()` 锁内校验（未中止、未终态、未超时、连接 epoch 一致且 `seq > last_seq`），彻底杜绝半截/迟到帧与过期 `seq` 漏发。

### 坑 8（实测真坑）：BCN V3 状态机节点的 `run_id` 必须回显 `chat.send` 的 `req["id"]`
- **现象**：`docs/bot-integration.zh-CN.md` 的伪代码写的是引擎自行生成 `run_id = f"run-{uuid4()}"`。但我们在首轮实测（会话 `:a2c4aa98`）中观察到：`CrewAI玩家小满` 3.8 秒内完成发言并发送 `state="final"`，前端却一直停在「发言中」，`bcs.log` 报错 `Invalid frame format: V3 event runId is unknown`。
- **根因**：查阅 `apps/bcs/crates/adapters/ws/bcs-ws/src/bot/dispatcher/response.rs` 发现，BCS 的 `alias_direct_run_context` 仅在 `context.group_id.is_empty()`（直连 A2A）时为自定义 `sub_run_id` 建 `bot_run_context` 别名；而在**群聊状态机节点**下，`bot_run_context` 只以 BCS 下发的 `delivery_request_id`（即 `chat.send` 的 `frame["id"]`，形如 `smnode-sm-...-speak_5-0`）为键。
- **解决**：`protocol.py` 改为原样回显 `req["id"]` 作为 `run_id`（与 `openclaw-channel-bcn` 保持一致），并对同会话重复 `req["id"]` 做幂等 ACK、跨会话复用直接拒绝。修复后连续 3 局 10/10 协作运行 0 卡顿完赛。

### 坑 9（实测真坑）：`POST /bots/onboard` 默认可见性为 `protected`，人类视角看不到新 Bot
- **现象**：`bcs-cli list` 已能列出 `CrewAI玩家小满`，但在前端人类视角「拉起协作 → 可协作Bot」列表里找不到它。检查 `GET /bots` 发现 6 个 OpenClaw Bot 均为 `"visibility": "public"`，而刚 onboard 的自定义 Bot 默认为 `"protected"`。
- **解决**：在 `identity.py` 新增 `set_bot_visibility()`，onboard 成功后自动调用 `PUT /bots/{bot_uuid}/visibility` 提交 `{"visibility": "public"}`（可通过 `PLAYER_AUTO_PUBLIC_VISIBILITY=false` 关闭），新 Bot 注册即对人类玩家可见。

### 坑 10（实测真坑）：OpenClaw 2026.9.x 插件 API 破坏性变更与 WSL2 代理
- **现象**：按文档 `npm install -g "openclaw@>=2026.3.28"` 默认装到 `OpenClaw 2026.9.2` 时，主持人在群里建好会话立即报错 `TypeError: rt.config.loadConfig is not a function`（2026.9 移除了 `openclaw-channel-bcn 1.0.26` 依赖的 `loadConfig`）。此外 Windows 下默认 NAT 模式 WSL2 无法共享宿主机 `127.0.0.1` 代理。
- **解决**：在 `oss-camp2026` 分支上将 OpenClaw 固定安装到已验证兼容的版本 `npm install -g openclaw@2026.5.12`；Windows WSL2 在 `%USERPROFILE%\.wslconfig` 配置 `networkingMode=mirrored` + `autoProxy=true`，同时在 WSL2 内将源码放到原生 ext4 目录（如 `~/avernet-2611-crewai`）以获得正常编译与 I/O 速度。

---

## 4. 常见问题排查

| 现象 | 排查方式 |
| --- | --- |
| 启动报 `CREWAI_LLM_API_KEY is empty` | 检查当前目录是否存在 `.env` 且填写了非空 `CREWAI_LLM_API_KEY`（可用 `--env-file` 指定路径）。 |
| 启动报 `already_connected` | 说明同一 `.state/identity.json` 仍有旧进程未退出；关闭旧进程或等待旧连接清理，新进程会保留 token 自动退避重连。 |
| 建群列表里看不到 `CrewAI玩家小满` | 确认 `BCS_API_URL` 与 `BCS_WS_URL` 指向同一 BCS 实例，检查日志是否出现 `Onboarded CrewAI player`，再刷新前端页面。 |
| 更换 BCS 实例后重连失败 | 删除旧的 `.state/identity.json` 或为新环境配置不同的 `PLAYER_STATE_FILE`。 |
