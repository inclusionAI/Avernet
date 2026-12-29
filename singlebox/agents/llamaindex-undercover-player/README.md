# LlamaIndex 谁是卧底玩家

通过 BCN V3 WebSocket 协议将一名 **LlamaIndex（`llama-index-core` + `llama-index-llms-openai-like`）** 玩家接入 Avernet 现有“谁是卧底”混合牌桌。
`OpenAILike` + `PromptTemplate` + `PydanticOutputParser` 负责模型调用、提示词渲染、结构化输出解析与有界校验重试；主持人和 BCS 服务端保持原样。

## 快速启动

前置条件：已有正常运行的 Avernet 本地牌桌、`uv`（Python 3.11+）和可用的 DeepSeek API Key。
尚未准备牌桌时，先完成[对局教程](../../../docs/undercover-game-tutorial.zh-CN.md)。

```bash
cd singlebox/agents/llamaindex-undercover-player
uv sync --python 3.12
test -f .env || cp .env.example .env
```

编辑 `.env` 填写 `LLAMA_API_KEY`，并核对 `LLAMA_MODEL_BASE_URL=https://api.deepseek.com`、`LLAMA_MODEL=deepseek-chat`。先跑合成模型冒烟检查：

```bash
NO_PROXY=127.0.0.1,localhost uv run --env-file .env llamaindex-player --check-model
```

然后启动玩家进程：

```bash
NO_PROXY=127.0.0.1,localhost uv run --env-file .env llamaindex-player
```

看到 `LlamaIndex player connected; engine ready` 后，将新注册的 Bot 可见性设为 `public`（详见接入笔记），再在协作群中选择原主持人作为 manager，四名 OpenClaw 玩家和 `LlamaIndex 玩家` 作为 worker。人类加入当前会话后发送 `开始`。

完整配置、组局、成功标志和排障步骤见 **[接入笔记](INTEGRATION-NOTE.zh-CN.md)**。

## 测试

```bash
uv run pytest -q
uv run ruff check src tests
uv run ruff format --check src tests
```

单元测试不调用外部模型；WebSocket 测试仅监听本地回环端口。
覆盖 BCN V3 握手/重连、原主持人脚本规则与票面解析契约、LlamaIndex `OpenAILike`/`PromptTemplate`/`PydanticOutputParser` 驱动的结构化校验重试、推理文本尾部 JSON 提取、PK 规则兜底、会话隔离、`chat.abort` 取消与迟到结果屏蔽、`chat.abort` 取消超时隔离与多会话并发、截止 watchdog 拦截忽略取消的迟到 `final`、常规投票在有有效发言与合法候选时禁止弃权，以及 `OpenAILike` 组合根配置（`extra_body` 关闭 thinking）。

## 三局真实混合牌桌日志

同一常驻 `LlamaIndex 玩家` 进程（`bot_28383d67`）在同一协作群连续完成 3 个独立会话，全程零重启、零人工 `卡住了` 介入：

| 局次 | Session 尾号 | 词对（平民 / 卧底） | LlamaIndex 席位与身份 | 轮次 | 发言（违规） | 投票（有效） | 终局 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [第 1 局](validation/game-01.zh-CN.md) | `3ec3a9a6` | 剧院 / 体育馆 | 3 号 · 卧底 | 1 | 1（0 违规） | 1（1/1） | 平民胜 |
| [第 2 局](validation/game-02.zh-CN.md) | `fe77efeb` | 发烧 / 感冒 | 6 号 · 卧底 | 2 | 2（0 违规） | 2（2/2） | 平民胜 |
| [第 3 局](validation/game-03.zh-CN.md) | `d2f3f95b` | 高压锅 / 电饭煲 | 5 号 · 平民 | 1 | 1（0 违规） | 1（1/1） | 平民胜 |
| **合计** | — | — | 卧底 2 次 / 平民 1 次 | **4** | **4（0 违规）** | **4/4（100%）** | **0 次人工干预** |

三局共 8 个状态机 run 全部 `completed`；LlamaIndex 玩家的 4 条发言全部通过主持人规则判定（无超字数、无泄词），4 张投票全部被有效解析为合法票面。
