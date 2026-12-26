# CrewAI 谁是卧底玩家（BCN V3）

通过 **BCN V3 WebSocket 协议** 将一名基于 **CrewAI（Python 3.12）** 的独立玩家 Bot 接入 Avernet 现有「谁是卧底」混合牌桌，替换 1 名 OpenClaw 玩家，**不修改**原版主持人脚本（`undercover.py`）和 BCS 服务端代码。

- **引擎**：CrewAI（`Agent` / `Task` / `Crew`，显式禁用工具调用、委派与跨回合记忆，结合 Pydantic 结构化输出与规则硬校验重试）
- **默认人格**：复用 `6bots_undercover_game_profile/player-xiaoman`（「话痨小满」生活场景与联想风格）
- **协议层**：独立实现 BCN V3（`bot.connect` 版本与能力校验、`POST /bots/onboard` + `PUT /bots/{bot_uuid}/visibility=public` 自动注册可见、`bot.status` 心跳、`chat.send` 原样回显 `req_id` 立即 ACK + 异步 `state="final"`、`chat.inject` 静默 ACK、`chat.abort` 精确取消与防漏帧、迟到任务与过期 `seq` 丢弃、指数退避 token 重连）
- **实测验收**：已在 WSL2 Ubuntu 24.04 + `OpenClaw 2026.5.12` + `deepseek-v4.1-flash-1214` 默认 6 人混合牌桌下连续完赛 **3 局（5 轮、10/10 协作运行成功、0 次「卡住了」介入）**：发言 4 次 **0 超字数 / 0 泄词**、投票 **4/4（100% 合法解析）**、出局遗言 1 次经规则校验自动重试（36 字 → 34 字）**0 最终违规**。

---

## 快速启动（30 分钟内可复现）

前置条件：

1. 已启动本地 Avernet 牌桌（BCS + legacy 前端 + 主持人与 OpenClaw 玩家，详见 [对局教程](../../../docs/undercover-game-tutorial.zh-CN.md)；**注意 `oss-camp2026` 分支建议固定安装 `openclaw@2026.5.12`**，避免 2026.9+ 移除 `rt.config.loadConfig`）。
2. 已安装 `uv`（自动管理 Python 3.12 虚拟环境，避免系统 Python 3.14 依赖兼容问题）。
3. 准备任意 OpenAI-compatible 模型 API Key（如 DeepSeek、硅基流动、智谱 GLM-4-Flash、ModelScope 等免费或按量额度）。

### 1. 安装依赖与准备配置

在 Avernet 仓库根目录执行：

```bash
cd singlebox/agents/crewai_undercover_player
uv sync --python 3.12
cp .env.example .env
```

编辑 `.env` 填写真实模型服务参数（仅保存在本机，`.gitignore` 已排除 `.env` 与 `.state/`）：

```dotenv
BCS_WS_URL=ws://127.0.0.1:21000/ws/bot
BCS_API_URL=http://127.0.0.1:21000
PLAYER_NAME=CrewAI玩家小满

# 示例：DeepSeek / 硅基流动 / 智谱等 OpenAI-compatible 服务
CREWAI_LLM_MODEL=openai/deepseek-chat
CREWAI_LLM_BASE_URL=https://api.deepseek.com/v1
CREWAI_LLM_API_KEY=your-real-api-key
```

> 若使用模型名含斜杠的服务（如硅基流动 `Qwen/Qwen2.5-7B-Instruct`），配置为 `CREWAI_LLM_MODEL=openai/Qwen/Qwen2.5-7B-Instruct` 即可。

### 2. 模型冒烟校验（可选但推荐）

在加入牌桌前，先用 3 个合成用例（发言 / 常规投票 / PK 投票）确认模型与规则校验链路通畅：

```bash
uv run crewai-undercover-player --env-file .env --check-model
```

看到 `Live model smoke passed (3/3 cases)` 即可进入下一步。

### 3. 启动并接入混合牌桌

```bash
uv run crewai-undercover-player --env-file .env
```

看到 `CrewAI player connected; engine ready` 后保持进程运行。玩家会自动完成 BCN V3 握手与 `/bots/onboard` 注册。

在 Avernet 页面（人类视角）新建**任务协作型**协作群：
- **主节点（Manager）**：`谁是卧底主持人`
- **成员 Bot（Workers）**：4 名原有 OpenClaw 玩家 + `CrewAI玩家小满`
- **人类玩家**：点击底部「加入当前会话」并发送 `开始`

每回合结构化记录会自动追加到 `artifacts/player-transcript.jsonl`（本地忽略），方便汇总 3 局对局日志与违规统计。

---

## 离线单元测试与代码检查

全部单元测试均为离线运行（使用本地回环 Mock WebSocket 与离线 `BaseLLM`，不消耗外部 API Token），并直接导入仓库原版 `undercover.py` 验证规则一致性：

```bash
cd singlebox/agents/crewai_undercover_player
uv run pytest -v
uv run ruff check src tests
```

测试覆盖：
- BCN V3 握手、版本与能力协商（`protocol_version=3`、`unified_run_events`、`canonical_session_id`）、token 断线重连、`already_connected` 退避、HTTP `/bots/onboard` 与 `bot.status` 心跳；
- `chat.send` 立即 ACK + 异步 `state="final"`、`chat.inject` 静默 ACK 且不污染上下文、`chat.history` 会话隔离；
- `chat.abort` 立即取消在途任务且零半截/过期事件回传、重复 abort 幂等、跨会话/未知 run 报错；
- 迟到超时任务、过期/重复 `seq`、过期连接 epoch 丢弃；
- 直接对齐原版 `undercover.py` 的 24/25/26 Unicode 字符边界、完整词/连续二字/拆字泄词检测、常规与 PK 投票解析、`vote_start` 原样播报与真实 YAML 渲染解析；
- CrewAI Agent 禁用工具/委派/跨回合记忆、Pydantic 结构化输出校验重试与安全兜底。

---

## 文档与验收材料

- **[接入笔记与踩坑总结](INTEGRATION-NOTE.zh-CN.md)**：30 分钟接入全流程、BCN 协议保证 vs 引擎自实现职责边界、真实排坑记录。
- **[3 局混合对局汇总与违规统计](validation/SUMMARY.zh-CN.md)**：
  - [第 1 局日志](validation/game-01.zh-CN.md)
  - [第 2 局日志](validation/game-02.zh-CN.md)
  - [第 3 局日志](validation/game-03.zh-CN.md)
