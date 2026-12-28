# AutoGen (`autogen-agentchat`) Undercover Player for Avernet BCN V3

> 关联 Issue：[inclusionAI/Avernet#2611](https://github.com/inclusionAI/Avernet/issues/2611)（2026 蚂蚁开源轻训营 · 高校行）  
> 引擎：**Microsoft AutoGen (`autogen-agentchat==0.7.5`)** + BCN V3 WebSocket 协议适配层  
> 范围边界：严格**不修改** BCS 服务端与主持人脚本（`referee/skills/undercover-game-referee/scripts/undercover.py`）。

---

## 1. 目录结构

```text
singlebox/agents/autogen_undercover_player/
├── README.md                     # 30 分钟本地接入与验证指南
├── INTEGRATION-NOTE.zh-CN.md     # 协议 vs 引擎边界分析、踩坑记录与 AI 使用报告
├── requirements.txt              # AutoGen + WebSockets + Pytest 依赖
├── bcn_runtime.py                # 完整 BCN V3 WebSocket 客户端（握手/心跳/abort/session隔离）
├── autogen_player.py             # AutoGen AssistantAgent 玩家引擎 + 规则守护层
├── main.py                       # 连接本地/远端 BCN 服务的 CLI 启动入口
├── test_bcn_runtime.py           # BCN V3 协议、/bots/onboard、chat.abort 与迟到输出屏蔽单测
├── test_autogen_player.py        # 玩家规则、遗言私有记忆与真实裁判 undercover.py 契约交叉单测
├── harness_e2e_games.py          # 离线本地回归测试脚本（LocalBcnV3Hub + 全 AutoGen 角色 + 真实 undercover.py，非 OpenClaw 联调）
└── validation/
    ├── summary.json              # 真实 BCS + OpenClaw + AutoGen 3 局混合对局实测汇总指标
    ├── game-01.zh-CN.md          # 第 1 局真实混合对局详细记录
    ├── game-02.zh-CN.md          # 第 2 局真实混合对局详细记录
    └── game-03.zh-CN.md          # 第 3 局真实混合对局详细记录
```

---

## 2. 30 分钟内接入本地「谁是卧底」牌桌

### Step 1：确认本地 BCS 与原有 OpenClaw 牌桌已就绪

先按 [`docs/undercover-game-tutorial.zh-CN.md`](../../../docs/undercover-game-tutorial.zh-CN.md) 启动本地 BCS 服务（默认端口 **`21000`**）和 `singlebox/agents/6bots_undercover_game_profile` 下的 OpenClaw 主持人与玩家 Bot，并确认 BCS 健康检查通过：

```bash
curl --noproxy '*' --fail http://127.0.0.1:21000/health
```

### Step 2：安装 AutoGen 玩家依赖并跑通本地单测（Python 3.10+）

```bash
cd singlebox/agents/autogen_undercover_player
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest -v test_bcn_runtime.py test_autogen_player.py
```

预期输出：`11 passed`（覆盖 V3 握手、`/bots/onboard` + `visibility=public`、`0600` 凭据权限、`run_id == request_id` 关联、`chat.abort` 精确取消与迟到屏蔽、遗言每会话缓存，并直接导入仓库未修改的 `undercover.py` 校验 `check_text` 与 `parse_vote`）。

### Step 3：启动 AutoGen 玩家并完成自动注册（`POST /bots/onboard`）

如终端配置了全局代理，请确保本地 BCS 走直连（`NO_PROXY=127.0.0.1,localhost`）：

```bash
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
export OPENAI_API_KEY="<your-api-key>"
export OPENAI_BASE_URL="https://api.openai.com/v1"   # 也可指向本地 vLLM/SGLang/DeepSeek/Qwen 兼容端点
export OPENAI_MODEL="gpt-4o-mini"                    # 或本地模型名

python3 main.py \
  --bcn-url "ws://127.0.0.1:${BCS_PORT:-21000}/ws/bot" \
  --bcs-api-url "http://127.0.0.1:${BCS_PORT:-21000}" \
  --bot-name "AutoGen 玩家" \
  --token-file .autogen_bcn_token
```

首次连接会自动完成：
1. BCN V3 WebSocket 握手（`bot.connect`，校验 `unified_run_events` 与 `canonical_session_id`），并将 `token` 以 `0600` 权限持久化到 `.autogen_bcn_token`（已纳入 `.gitignore`）；
2. 调用 `POST http://127.0.0.1:21000/bots/onboard` 注册玩家元数据，并调用 `PUT /bots/{bot_uuid}/visibility` 将可见性设为 `public`（确保非好友主持人建群与派发节点不会触发 403）。

在另一终端执行以下命令，确认 `AutoGen 玩家` 已与原有 OpenClaw Bot 一同出现在本地网络中：

```bash
./apps/bcs/target/debug/bcs-cli --url http://127.0.0.1:21000 list
```

### Step 4：创建混合牌桌并开局

在 Avernet 前端切换到**人类视角**，创建一个任务协作型群（`manager-worker`）：
- **Manager**：原有 `谁是卧底主持人`（OpenClaw）
- **Workers**：4 名原有 OpenClaw 玩家 + 刚注册上线的 `AutoGen 玩家`（共 5 名 Bot 玩家）
- **人类席位**：你（进入会话后点击「加入当前会话」使状态变为 `Present`）

等待主持人发出开场白后发送 `开始`，随后按提示在副屏发言与投票即可完成混合引擎对局。同一身份仅运行一个玩家进程；开新一局直接新建 session 并重新加入即可，无需重启玩家进程。

### Step 5：（可选）离线本地快速回归脚本（不含真实 BCS / OpenClaw）

`harness_e2e_games.py` 使用内置 `LocalBcnV3Hub` + 全 AutoGen 角色驱动未修改的 `undercover.py`，仅用于无 BCS / 无 OpenClaw 环境的快速离线规则回归（真实联调验收结果见第 3 节与 `validation/`）：

```bash
python3 harness_e2e_games.py \
  --model "$OPENAI_MODEL" \
  --base-url "$OPENAI_BASE_URL" \
  --api-key "$OPENAI_API_KEY"
```

---

## 3. 实测验证结果汇总（真实 BCS + OpenClaw + AutoGen 3 局混合对局）

在本地真实 Rust `bcs`（`:21000`，`oss-camp2026` / `8edea025`，源码未修改）+ 真实 OpenClaw `2026.5.12`（仓库 `openclaw-channel-bcn@1.0.26` 源码，1 名主持人 + 4 名 OpenClaw 玩家，原版 `undercover.py` 未修改）+ `autogen-agentchat==0.7.5`（1 名 AutoGen 玩家）+ 1 名人类输入席位（独立模型测试驱动通过真实 `/pending-human-nodes` 与 `/nodes/{id}/respond` 填写，未发任何恢复消息）上，使用 H100 本地 vLLM 部署的 `Qwen3.8-27B`（thinking 关闭）完成 3 局完整混合对局（详见 [`validation/summary.json`](validation/summary.json)）：

| 局次 | BCS Session | AutoGen 座位 | 轮数 / 阶段亮点 | 协作运行 | 终局 | AutoGen 发言 / 违规 | AutoGen `vote_start` | AutoGen 投票 / 合法解析 | 人类恢复消息 |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| [game-01](validation/game-01.zh-CN.md) | `9066cb39` | 1 号 | 2 轮（含第 1 轮遗言） | 4/4 `completed` | 平民胜 | 2 / **0** | 2 / 2 精确回显 | 2 / **2 (100%)** | **0** |
| [game-02](validation/game-02.zh-CN.md) | `fdd42cc9` | 3 号 | 2 轮（含第 1 轮遗言） | 4/4 `completed` | 平民胜 | 2 / **0** | — | 2 / **2 (100%)** | **0** |
| [game-03](validation/game-03.zh-CN.md) | `7f647b4e` | 1 号 | 1 轮（含**平票 PK 发言 + PK 投票**） | 4/4 `completed` | 平民胜 | 1 / **0** | 2 / 2 精确回显 | 2 / **2 (100%)** | **0** |
| **合计** | **3 局全 `completed`** | — | **5 轮（覆盖遗言与 PK）** | **12/12（82 节点）** | **3/3 `FINISHED`** | **5 / 0 违规** | **4 / 4** | **6 / 6（100.0%）** | **0 次卡死** |

### 真实 BCS 协议与 `chat.abort` 关联实测

- **状态机节点 `run_id` 关联**：向真实 BCS `:21000` 提交状态机运行 `sm-43c41ce6-3e13-4f11-aaca-c6533eae74df`，`chat.send` 帧 `id`、ACK `payload.run_id` 与 V3 `chat` 终态事件 `runId` 均为 `smnode-sm-43c41ce6-3e13-4f11-aaca-c6533eae74df-speak_1-0`，节点 181ms 内 `completed`。
- **真实 Workbench `/ws` `chat.abort` → `/ws/bot` `chat.abort`**：经真实 BCS `/ws` 下发 `chat.abort` 后，BCS 向 `BcnV3Runtime` 推送精确 `params.run_id == chat.send.id`（`d68471d0-bafb-4b41-955c-0fae5057f31c`），协程立即取消、响应 `{"aborted": true, "aborted_run_ids": ["d68471d0-bafb-4b41-955c-0fae5057f31c"]}` 且 **0 条迟到事件**。
