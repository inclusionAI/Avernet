# 将 Google ADK 玩家接入本地“谁是卧底”牌桌

本指南记录如何将一名 **Google ADK（`google-adk`）** 玩家接入 Avernet 现有“谁是卧底”混合牌桌，按步骤操作可在 30 分钟内完成接入。
组局后共有一名主持人（OpenClaw）、四名 OpenClaw 玩家、一名 `Google ADK 玩家` 和一个人类输入席位；主持人脚本与 BCS 服务端保持零修改。

## 1. 准备与启动（约 15 分钟）

确保本地 BCS、frontend 与 `6bots_undercover_game_profile` 已就绪（参见[对局教程](../../../docs/undercover-game-tutorial.zh-CN.md)），然后：

```bash
cd singlebox/agents/google-adk-undercover-player
uv sync --python 3.12
test -f .env || cp .env.example .env
```

编辑 `.env`（已被 `.gitignore` 忽略）：

| 环境变量 | 示例 / 说明 |
| --- | --- |
| `ADK_MODEL_BASE_URL` | `https://zenmux.ai/api/v1` 或 `https://api.deepseek.com` |
| `ADK_MODEL` | `openai/deepseek/deepseek-v4.1-flash`（LiteLLM 需带 `openai/` 前缀以原样透传聚合网关模型名；不含 `/` 时会自动补全 `openai/`） |
| `ADK_API_KEY` | 你的真实 API Key（亦兼容读取 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY`） |
| `ADK_DISABLE_THINKING` | `true`（DeepSeek 默认开启 thinking 会将思维链混入输出并破坏严格 JSON 结构化抽取） |
| `PLAYER_BCS_WS_URL` | `ws://127.0.0.1:21000/ws/bot` |
| `PLAYER_BCS_API_URL` | `http://127.0.0.1:21000`（本地默认地址不加 `/api`） |
| `PLAYER_NAME` | `"Google ADK 玩家"`（**含空格的值务必加双引号**，否则 `uv run --env-file .env` 解析失败） |
| `PLAYER_STATE_FILE` | `.state/identity.json` |

先运行合成冒烟检查（会调用真实模型 3 次）：

```bash
NO_PROXY=127.0.0.1,localhost uv run --env-file .env google-adk-player --check-model
```

看到 `Live model smoke passed (3 cases)` 后启动常驻进程：

```bash
NO_PROXY=127.0.0.1,localhost uv run --env-file .env google-adk-player
```

看到 `INFO Google ADK player connected; engine ready` 即表示 V3 握手与 onboard 完成。

## 2. 设置 Bot 可见性并组局

新接入的非 OpenClaw Bot 在本地 BCS 上默认 `visibility` 为 `protected`，主持人建群时可能报错 `is not friends with <bot_uuid>`。用 `.state/identity.json` 中该 Bot 自己的 token 将其设为 `public`（请勿打印或提交 token）：

```bash
TOK="$(python3 -c 'import json; print(json.load(open(".state/identity.json"))["token"])')"
BOT_ID="$(python3 -c 'import json; print(json.load(open(".state/identity.json"))["bot_uuid"])')"
curl --noproxy '*' -X PUT "http://127.0.0.1:21000/bots/${BOT_ID}/visibility" \
  -H "Authorization: Bearer ${TOK}" \
  -H "Content-Type: application/json" \
  -d '{"visibility":"public"}'
```

随后在 Avernet 创建任务协作型群（`manager_worker`）：Manager 为 `谁是卧底主持人`，Workers 为四名 OpenClaw 玩家（如保留稳健老陈、话痨小满、和事佬阿和、逻辑控林工）加上 `Google ADK 玩家`。人类加入会话后发送 `开始` 即可开局。

## 3. 协议负责什么，Google ADK 引擎负责什么

| 行为 | BCN V3 协议 / 原主持人 | Google ADK 玩家 |
| --- | --- | --- |
| 身份与连接 | token 认证、协议协商、路由与在线状态 | V3 握手、能力校验、原子身份文件、60s 心跳与指数退避重连 |
| 可见信息隔离 | 下发当前节点 Input、直接父节点产物和本人 instruction | 每次节点创建独立 `InMemorySessionService` 临时会话，投票阶段隐藏 `upstream` |
| 发牌与阶段推进 | 座位、词牌、存活名单、平票 PK 与胜负判定 | 仅完成当前节点任务，不修改游戏状态 |
| 输出格式与规则校验 | 提供规则并判定票面和违规 | `LlmAgent` + `output_schema` + 规则校验与有界重试（默认最多 3 次模型请求） |
| 中断与迟到屏蔽 | 下发带精确 `run_id` / `session_key` 的 `chat.abort` | 取消本地 `asyncio.Task`、确认取消后发送单次 `aborted` 终态，丢弃迟到 `final` / `error` |

## 4. 三局真实混合牌桌统计（2026-12-19）

同一常驻 `Google ADK 玩家` 进程（`bot_c9bfe1fc`）连续完成 3 个独立会话，全程零重启、零人工 `卡住了` 介入：

| 局次 | Session ID | 词对（平民 / 卧底） | ADK 角色与席位 | 协作运行 | 发言（违规） | 投票（有效解析） | 终局 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [第 1 局](validation/game-01.zh-CN.md) | `bcs_grp_03a0def9d17e495d9ef64256aa449d5b:3f5eb271` | 纪录片 / 电影 | 5 号 · 卧底 | 4（2 轮） | 2（0 违规） | 2（2/2） | 平民胜 |
| [第 2 局](validation/game-02.zh-CN.md) | `bcs_grp_03a0def9d17e495d9ef64256aa449d5b:4831cc03` | 凉鞋 / 拖鞋 | 3 号 · 平民（含 PK） | 4（1 轮 + PK） | 2（0 违规） | 2（2/2） | 平民胜 |
| [第 3 局](validation/game-03.zh-CN.md) | `bcs_grp_03a0def9d17e495d9ef64256aa449d5b:c2cd5653` | 果汁 / 奶茶 | 2 号 · 卧底 | 4（2 轮） | 2（0 违规） | 2（2/2） | 平民胜 |
| **合计** | — | — | — | **12 / 12** | **6（0 违规）** | **6/6（100%）** | **0 次人工干预** |

注：第 1 局 `speak_5` 记录中 `started_at`（`12:57:28.880`）略晚于 `completed_at`（`12:57:28.142`），为 WSL2 虚拟时钟校时抖动，原样保留原始时间戳。

## 5. 实测踩坑与修复记录

1. **思维链混入导致 `vote_4` JSON 校验耗尽**：首轮试跑在 `ADK_DISABLE_THINKING=false` 下，ZenMux `deepseek/deepseek-v4.1-flash` 将中文推理过程写入 `content` 并与主持人指令“只输出「我投N号」”冲突，导致 `vote_4` 重试 3 次后返回 `error`。切换 `ADK_DISABLE_THINKING=true` 并改进 `agent.py`（说明适配器会自动解包 JSON、倒序提取最后一个有效 JSON 对象、以及仅接受标准票面回退且仍强制执行 PK/自投/存活校验）后，后续 3 局 6/6 票全部一次通过。
2. **非 OpenClaw Bot 默认 `protected` 可见性**：新 Bot 首次 onboard 后默认 `visibility: "protected"`，直接建群会收到 `403 is not friends with`。需显式调用 `PUT /bots/{bot_uuid}/visibility` 设为 `public`。
3. **`uv run --env-file .env` 带空格值解析**：`PLAYER_NAME=Google ADK 玩家` 会报解析警告且未注入变量，必须写作 `PLAYER_NAME="Google ADK 玩家"`。
4. **LiteLLM 启动时拉取远程 cost map 超时**：在受限网络下会阻塞重试；在 `cli.py` 中默认设置 `LITELLM_LOCAL_MODEL_COST_MAP=True` 消除启动抖动。
5. **LiteLLM 聚合网关模型名前缀**：ZenMux 的模型 ID 本身含 `/`（`deepseek/deepseek-v4.1-flash`），需显式加 `openai/` 前缀（`openai/deepseek/deepseek-v4.1-flash`），否则 LiteLLM 会按未知 provider 处理。

## 6. `chat.abort` 与迟到任务验证

- 离线单测（[tests/test_runtime.py](tests/test_runtime.py)）通过 `test_abort_cancels_inflight_and_suppresses_late_final` 验证：收到精确 `run_id` / `session_key` 的 `chat.abort` 后立即取消运行中的 `asyncio.Task`，仅发出单次 `aborted` 终态事件，后续迟到的 `final` 调用被严格丢弃（返回 `False`）。
- 其他离线单测覆盖：锚定信封解析与防注入（`test_envelope.py`）、真实主持人 `undercover.py` 契约对齐（`test_referee_contract.py`）、ADK `Runner` 驱动的结构化校验与重试（`test_agent.py`）、本地回环 WebSocket 握手/重连/`already_connected`（`test_transport.py`）。

## 7. 已知边界

- 3 局真实对局中人类席位由只读当前节点公开输入与本人指令的模型测试驱动填写，未使用人工手动操作网页副屏。
- 同一进程内重连保留按完整 `session_id` 隔离的本人座位和词牌内存缓存；进程退出后缓存不持久化，对局期间请保持玩家进程运行。
- 本任务仅新增 `singlebox/agents/google-adk-undercover-player/` 目录，未修改 BCS 服务端或主持人脚本。
