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
├── test_bcn_runtime.py           # BCN V3 协议、chat.abort 与迟到输出屏蔽单测
├── test_autogen_player.py        # 玩家规则与真实裁判 undercover.py 契约交叉单测
├── harness_e2e_games.py          # 真实 3 局 6 人混合引擎对局验证脚本（含 BCN V3 WS + 真实裁判脚本）
└── validation/
    ├── summary.json              # 3 局实测汇总指标
    ├── game-01.zh-CN.md          # 第 1 局完整日志（牛奶/豆浆，AutoGen 平民）
    ├── game-02.zh-CN.md          # 第 2 局完整日志（地铁/公交车，AutoGen 卧底，含 5 轮 PK + 遗言）
    └── game-03.zh-CN.md          # 第 3 局完整日志（吉他/小提琴，AutoGen 平民，含遗言）
```

---

## 2. 30 分钟内接入本地「谁是卧底」牌桌

### Step 1：安装依赖（Python 3.10+）

```bash
cd singlebox/agents/autogen_undercover_player
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### Step 2：运行本地单元测试（含 `chat.abort`、迟到屏蔽与真实裁判契约校验）

```bash
pytest -v test_bcn_runtime.py test_autogen_player.py
```

预期输出：`7 passed`（所有单测均直接加载仓库内未修改的 `referee/skills/undercover-game-referee/scripts/undercover.py` 校验 `check_text` 与 `parse_vote`）。

### Step 3：连接到本地 Avernet BCN V3 服务端替换一名 OpenClaw 玩家

先按 [`docs/undercover-game-tutorial.zh-CN.md`](../../../docs/undercover-game-tutorial.zh-CN.md) 启动本地 BCS 服务，将要替换席位（例如 `player-xiaoman`）对应的 OpenClaw 实例停掉或切为空席，然后启动 AutoGen 玩家进程：

```bash
export OPENAI_API_KEY="your-api-key"
export OPENAI_BASE_URL="https://api.openai.com/v1"   # 也可指向本地 vLLM/SGLang/DeepSeek/Qwen 兼容端点
export OPENAI_MODEL="gpt-4o-mini"                    # 或本地模型名如 inclusionAI/Ling-3.0-tiny

python3 main.py \
  --bcn-url "ws://127.0.0.1:${BCS_PORT:-30800}/ws/bot" \
  --token-file .autogen_bcn_token
```

首次连接成功后会自动打印 `bot_uuid` 并持久化 `token` 至 `.autogen_bcn_token`（断线重连时自动复用并做指数退避）。随后在前端协作群中将新注册的 `bot_uuid` 绑定至对应玩家席位即可直接开局。

### Step 4：（可选）一键重跑 3 局本地混合对局验证

任意 OpenAI 兼容模型端点均可直接运行 `harness_e2e_games.py` 复现 3 局完整混合对局：

```bash
python3 harness_e2e_games.py \
  --model "$OPENAI_MODEL" \
  --base-url "$OPENAI_BASE_URL" \
  --api-key "$OPENAI_API_KEY"
```

---

## 3. 实测验证结果汇总（3 局真实 LLM 混合对局）

使用 `autogen-agentchat==0.7.5` + 本地 H100 部署的 `inclusionAI/Ling-3.0-tiny` OpenAI 兼容服务端 + 真实 BCN V3 WebSocket 服务端 + 仓库原版 `undercover.py` 裁判模块完成 3 局完整对局（详见 [`validation/summary.json`](validation/summary.json)）：

| 局次 | 词对（平民 / 卧底） | AutoGen 身份 | 轮数 | 胜方 | 发言次数 / 违规 | 投票次数 / 裁判合法解析率 | 遗言 / 违规 | 人工介入 |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| [game-01](validation/game-01.zh-CN.md) | 牛奶 / 豆浆 | 平民（3号） | 1 | 平民 | 1 / **0** | 1 / **100%** | 0 / 0 | **0** |
| [game-02](validation/game-02.zh-CN.md) | 地铁 / 公交车 | **卧底（3号）** | 5（含 PK） | 平民 | 5 / **0** | 6 / **100%** | 1 / **0** | **0** |
| [game-03](validation/game-03.zh-CN.md) | 吉他 / 小提琴 | 平民（3号） | 4 | 卧底 | 1 / **0** | 1 / **100%** | 1 / **0** | **0** |
| **合计** | — | — | **10 轮** | — | **7 / 0 违规** | **8 / 8（100.0%）** | **2 / 0 违规** | **0 次卡死** |
