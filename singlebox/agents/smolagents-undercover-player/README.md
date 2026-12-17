# Smolagents 谁是卧底玩家

通过 BCN V3 WebSocket 把一名 Smolagents 玩家加入现有“谁是卧底”牌桌。
Smolagents 的 `ToolCallingAgent` 负责工具调用循环、`final_answer_checks` 校验与有限次重试；
主持人和 BCS 服务端保持原样。

## 快速启动

前置条件：已有正常运行的 Avernet 本地牌桌、Python 3.11+ 和一个 OpenAI-compatible 模型 API Key。
尚未准备牌桌时，先完成[对局教程](../../../docs/undercover-game-tutorial.zh-CN.md)。

在仓库根目录执行：

```bash
cd singlebox/agents/smolagents-undercover-player
python3 -m venv .venv
.venv/bin/pip install -e .
test -f .env || cp .env.example .env
```

编辑 `.env` 填写 API Key 与模型地址，然后加载环境变量并启动：

```bash
set -a
. ./.env
set +a
.venv/bin/python -m smolagents_player
```

看到 `Smolagents player connected; engine ready` 后，在新建的任务协作群中选择
原主持人作为 manager，四名 OpenClaw 玩家和本玩家作为 worker。人类加入当前会话后发送 `开始`。

完整配置、组局、成功标志、常见问题和 30 分钟接入步骤见 **[接入笔记](INTEGRATION-NOTE.zh-CN.md)**。
同一进程内重连保留本人信息，进程重启后该内存不恢复；对局期间保持玩家进程运行。

## 测试

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests tools
.venv/bin/python -m ruff format --check src tests tools
```

测试不调用外部模型；WebSocket 测试会监听本地回环端口。覆盖范围包括：

- 原主持人规则/票面解析契约，以及与 `undercover.py` 的 `check_text` / `parse_vote` 对齐；
- Smolagents 真实 `ToolCallingAgent` 循环中的校验重试、预算耗尽、会话隔离和可取消性；
- `chat.abort` 精确取消、迟到结果丢弃、重复派发、超时、`chat.inject` / `chat.history`；
- 断线重连保留同 session 本人座位与词牌、`already_connected` 重试、V3 能力检查。

## 真实 BCS + OpenClaw 混合对局记录（3 局）

本机已在真实 BCS 服务端、4 名真实 OpenClaw gateway 玩家 + 1 名主持人和独立 Smolagents 玩家进程
（BCN V3 WebSocket）上完成 3 局默认 6 人混合牌桌；人类席位通过 BCS HTTP 人类输入 API 驱动。
模型后端使用本机确定性 OpenAI-compatible 模型端点（manual 模式配置，无外部 LLM 调用），
OpenClaw 运行时、BCN 插件、BCS 状态机与原主持人脚本均为真实执行。

- 三局结果：平民胜、卧底胜、平民胜；共 10 轮、20 个状态机运行、126 个节点。
- Smolagents 玩家：8 次发言（超字数 0、泄词 0）；8 次投票全部解析为有效票（无效/无法解析 0）；
  1 次遗言 0 违规；三局人类恢复消息 0（未发送“卡住了”）。
- 记录与明细：[validation/real/README.md](validation/real/README.md)，
  [第 1 局](validation/real/game-01.zh-CN.md) / [第 2 局](validation/real/game-02.zh-CN.md) / [第 3 局](validation/real/game-03.zh-CN.md)，
  [汇总统计](validation/real/summary.json)，[脱敏原始记录](validation/real/raw/)。
- `chat.abort` 与迟到任务运行证据：[abort-late-task-evidence.md](validation/real/abort-late-task-evidence.md)
  （由 `PYTHONPATH=src python tools/abort_evidence.py` 生成，含真实 WebSocket 协议帧与慢模型释放后的检查）。

## 本地确定性回放（离线协议补充）

没有 BCS/OpenClaw 环境时，仍可用离线回放器快速回归协议、规则与票面解析：

```bash
PYTHONPATH=src python tools/local_validation.py --write
```

回放器使用**原始主持人脚本**渲染任务与判定结果，并通过真实的 BCN V3 WebSocket 客户端运行 Smolagents 玩家；
模型侧使用确定性 `Model` 测试替身，其余座位由确定性脚本驱动（不启动 OpenClaw 或 BCS 服务端）。
生成的记录位于：

- [summary.json](validation/summary.json)
- [第 1 局](validation/game-01.zh-CN.md) / [第 2 局](validation/game-02.zh-CN.md) / [第 3 局](validation/game-03.zh-CN.md)
- [原始节点与协议帧](validation/raw/)（不含私有词牌与完整任务提示）

三局离线回放覆盖：常规发言/投票、PK 发言/投票、遗言、卧底胜与平民胜，以及发布前框架校验重试。
