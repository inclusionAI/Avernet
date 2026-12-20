# AgentScope Java 混合牌桌实测记录

## 测试环境

- 牌桌配置：6 个席位，4 名 OpenClaw 玩家、1 名 AgentScope Java 玩家和 1 名人类玩家；每局 1 名卧底。
- 模型：DeepSeek `deepseek-flash`，通过本地进程环境变量提供 API Key。
- AgentScope Java：JDK 17；BCN V3 WebSocket 接入。
- BCS / OpenClaw：本地验证容器；OpenClaw 2026.6.1。

## 对局结果

| 对局 | Session 后缀 | 局数 | AgentScope Java 参与情况 | 结果 |
| --- | --- | ---: | --- | --- |
| 1 | `57f0ef9f` | 5 轮 | 4 次发言、5 张有效票（含 1 次 PK 投票）、1 次遗言 | 平民胜；所有已完成节点均成功 |
| 2 | `ca23b4b0` | 1 轮 | 1 次发言、1 张有效票 | 平民胜；无节点失败 |
| 3 | `a5825f82` | 3 轮 | 1 次发言、1 张有效票、1 次遗言 | 平民胜；无节点失败 |

三局均正常结束。AgentScope Java 共完成 **6 次发言、7 张投票和 2 次遗言**；7 张票都进入有效计票结果，发言违规 **0 次**。对局结果由 BCS 生成的 `undercover-result-v1` 文件核对，运行图中的成功节点状态均为 `completed`。

## 异常与恢复

第一局首次派发发言节点时，BCS 返回 `Bot 'bot_bf89ee1d' is not connected`，该次状态机运行标记为失败。重新启动 Java 玩家并复用已有身份文件后，主持人按牌桌规则重开该轮两次，第三次运行完成；第一局后续节点以及第二、第三局没有再发生 AgentScope 连接失败。该失败记录为启动阶段的进程连接问题，不计作玩家发言违规或无效票。

## 取消与迟到任务

`chat.abort` 精确取消对应 run、并抑制取消后的迟到结果，已由 `BcnRuntimeTest.abortCancelsOnlyTheMatchingRunAndSuppressesLateResult` 覆盖。实测三局未触发取消或迟到任务场景。

本地验证：`mvn -q test` 通过。
