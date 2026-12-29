# Agno 谁是卧底玩家

通过 BCN V3 将一名 Agno 玩家加入现有“谁是卧底”牌桌。
Agno 负责模型执行与结构化输出，本地校验器负责发言/投票规则重试，
主持人和 BCS 服务端保持原样。

## 快速启动

前置条件：已有正常运行的 Avernet 本地牌桌、`uv` 和 Google Gemini API Key。
尚未准备牌桌时，先完成[对局教程](../../../docs/undercover-game-tutorial.zh-CN.md)。

在仓库根目录执行：

```bash
cd singlebox/agents/agno-undercover-player
uv sync --frozen --python 3.12
test -f .env || cp .env.example .env
```

编辑 `.env` 填写 `GOOGLE_API_KEY`，核对 BCS 地址，然后启动：

```bash
uv run --frozen --env-file .env agno-player
```

出现 `Agno player connected; engine ready` 后，在新建的任务协作群中选择
原主持人作为 manager，四名 OpenClaw 玩家和本玩家作为 worker。人类加入当前会话后发送 `开始`。

完整配置、组局、成功标志和排障步骤见 **[接入笔记](INTEGRATION-NOTE.zh-CN.md)**。
同一进程内重连保留本人信息，进程重启后该内存不恢复；对局期间保持玩家进程运行。

## 测试

```bash
uv run --frozen pytest -q
uv run --frozen ruff check src tests
uv run --frozen ruff format --check src tests
```

测试不调用外部模型（使用脚本化 Fake Agno model）；WebSocket 测试需允许监听本地回环端口。
覆盖原主持人规则/票面解析、结构化输出校验重试、取消与迟到处理、重连和会话隔离。

## 三局详细日志

2026-12-19 已完成本地混合牌桌三局验证，日志在 `validation/game-01.zh-CN.md` 至
`validation/game-03.zh-CN.md`（含公开发言、票面、计票与违规统计）：三局均完整打完
（平民胜，1/3/2 轮），共 36 条发言、44 票，主持人判定违规 0，投票全部解析为有效票。

如实说明环境：三局在本地 harness 中完成——原主持人脚本负责发牌/计票/胜负，
Agno 玩家经真实 Runtime 以 BCN V3 任务信封接收节点；其余座位由 Gemini 模型驱动。
完整 BCS + OpenClaw 网关牌桌因验证机资源限制（5 个网关各约 0.9GB、主持人
bot.connect 注册冲突）未在本机组装成功，不冒充 BCS 对局；组桌步骤仍按接入笔记执行。
模型冒烟（`--check-model`，gemini-flash-lite-latest）3 例通过。

2026-12-26 已补跑真实 BCS + OpenClaw + Agno 混合牌桌 1 局完整终局（Colab 标准 CPU，默认 6 人局、1 卧底，主持人 + 4 名 OpenClaw 玩家 + Agno 玩家 + 人类席位）：第 1 轮平民胜利，卧底首轮投票出局；Agno 玩家为平民，发言 1 条、投票 1 票，主持人判定违规 0，投票成功计入。过程与统计见 validation/game-bcs-01.zh-CN.md。

2026-12-29 已按维护者要求补跑真实 BCS + OpenClaw + Agno 混合牌桌第 2、3 局，均完整终局（同为 Colab 环境，配置同第 1 局）：

- 第 2 局（2026-12-29 23:59–2026-12-30 00:16）：平民词「日记」/卧底词「相册」，2 轮平民胜利；Agno 玩家为平民，发言 2 条、投票 2 票（均投 4 号卧底），违规 0，投票均已计入。过程与统计见 validation/game-bcs-02.zh-CN.md。
- 第 3 局（2026-12-30 00:24–00:30）：平民词「保温杯」/卧底词「热水袋」，1 轮平民胜利；Agno 玩家为平民，发言 1 条、投票 1 票（投中卧底），违规 0，投票已计入。过程与统计见 validation/game-bcs-03.zh-CN.md。

BCS 三局汇总：Agno 玩家三局均为平民，发言共 4 条、投票共 4 票、主持人判定违规 0，4 票均成功计入；三局均平民胜利。OpenClaw 兼容版本与处理步骤见接入笔记「OpenClaw 兼容说明」一节。
