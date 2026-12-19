# Google ADK 谁是卧底玩家

通过 BCN V3 WebSocket 协议将一名 **Google ADK（`google-adk`）** 玩家接入 Avernet 现有“谁是卧底”混合牌桌。
Google ADK 的 `LlmAgent` + `Runner` + `InMemorySessionService` + `LiteLlm` 负责单节点隔离推理、结构化输出（`output_schema`）和有界校验重试；主持人和 BCS 服务端保持原样。

## 快速启动

前置条件：已有正常运行的 Avernet 本地牌桌、`uv`（Python 3.11+）和可用的 OpenAI-compatible 大模型 API Key。
尚未准备牌桌时，先完成[对局教程](../../../docs/undercover-game-tutorial.zh-CN.md)。

```bash
cd singlebox/agents/google-adk-undercover-player
uv sync --python 3.12
test -f .env || cp .env.example .env
```

编辑 `.env` 填写 `ADK_MODEL_BASE_URL`、`ADK_MODEL`、`ADK_API_KEY`（如经 ZenMux 等聚合网关调用 DeepSeek，建议设置 `ADK_MODEL=openai/deepseek/deepseek-v4.1-flash` 且 `ADK_DISABLE_THINKING=true`）。先跑合成模型冒烟检查：

```bash
uv run --env-file .env google-adk-player --check-model
```

然后启动玩家进程：

```bash
uv run --env-file .env google-adk-player
```

看到 `Google ADK player connected; engine ready` 后，将新注册的 Bot 可见性设为 `public`（详见接入笔记），再在协作群中选择原主持人作为 manager，四名 OpenClaw 玩家和 `Google ADK 玩家` 作为 worker。

完整配置、组局、踩坑记录和边界分析见 **[接入笔记](INTEGRATION-NOTE.zh-CN.md)**。

## 测试

```bash
uv run pytest -q
uv run ruff check src tests
uv run ruff format --check src tests
```

单元测试不调用外部模型；WebSocket 测试仅监听本地回环端口。
覆盖 BCN V3 握手/重连、原主持人脚本规则与票面解析契约、ADK `Runner` 驱动的结构化校验重试、推理文本尾部 JSON 提取、PK 规则兜底、会话隔离、`chat.abort` 取消与迟到结果屏蔽。

## 三局真实混合牌桌日志

- [第 1 局](validation/game-01.zh-CN.md)（`纪录片` vs `电影`，ADK 玩家为 5 号卧底，2 轮终局）
- [第 2 局](validation/game-02.zh-CN.md)（`凉鞋` vs `拖鞋`，含真实平票 **PK 发言与 PK 投票**，ADK 玩家为 3 号平民）
- [第 3 局](validation/game-03.zh-CN.md)（`果汁` vs `奶茶`，ADK 玩家为 2 号卧底，2 轮终局）

三局总计：**6 条发言（0 违规）/ 6 张投票（6/6 有效解析，100%）/ 0 次人工 `卡住了` 干预**。
