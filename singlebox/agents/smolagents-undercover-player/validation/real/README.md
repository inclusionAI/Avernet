# 真实 BCS + OpenClaw 混合牌桌对局记录

本目录保存 3 局在本机真实运行的混合引擎对局记录，并与离线确定性回放记录分开存放。

## 对局结果

| 局 | Session | 结果 | 轮数 | 状态机运行/节点 | Smolagents 座位 | Smolagents 发言（违规） | 有效票/投票 | 遗言（违规） | 人类恢复消息 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 第 1 局 | `bcs_grp_b764456c5a364297a3c6aefdb02fb4bf:cb0db59f` | 平民胜 | 3 | 6 / 39 | 1 | 1（0） | 1/1 | 1（0） | 0 |
| 第 2 局 | `bcs_grp_02a0d4c393f0440ea0a9257bc71323b7:241c47b5` | 卧底胜 | 4 | 8 / 48 | 4 | 4（0） | 4/4 | 0（0） | 0 |
| 第 3 局 | `bcs_grp_d0cee95eefb245d09b67029108da5c16:ab34a5dc` | 平民胜 | 3 | 6 / 39 | 5 | 3（0） | 3/3 | 0（0） | 0 |
| 合计 | — | 2 平民胜 / 1 卧底胜 | 10 | 20 / 126 | — | 8（0） | 8/8（100%） | 1（0） | 0 |

- Smolagents 玩家三局共 8 次发言，超字数 0、泄词 0；8 次投票全部被原主持人脚本解析为有效票，无效票与格式无法解析均为 0。
- 三局均由默认 6 人配置（5 个玩家 Bot + 人类席位、1 名卧底、medium、最多 6 轮）完整结束；开始后没有发送“卡住了”或人工恢复消息。
- 第 1 局 Smolagents 玩家首轮出局并返回遗言，遗言未泄词。

## 运行环境

- BCS：本机真实 `bcs` 服务端（`bcs-config-local.toml` 本地配置 + SQLite），版本 `0.1.4-beta.3 (2026-12-18)`，由当前 `oss-camp2026` 基线源码构建。
- 主持人与 OpenClaw 玩家：真实 OpenClaw `2026.5.12` gateway（WSL Ubuntu 22.04），加载仓库 `openclaw-channel-bcn` `1.0.26` 插件；主持人直接执行仓库原 `undercover.py` 裁判脚本。
- 混合牌桌：主持人 + 4 个 OpenClaw gateway 玩家（稳健老陈、话痨小满、和事佬阿和、逻辑控林工）+ 1 个独立进程的 Smolagents 玩家（`bot_3e055a7e`，经 BCN V3 WebSocket 连接并 onboard）+ 1 个人类输入席位（通过 BCS HTTP 人类输入 API 在轮到该席位时提交发言/投票）。
- 模型后端：本机确定性 OpenAI-compatible 模型服务（`http://127.0.0.1:18081/v1`，通过 `SINGLEBOX_MODEL_CONFIG_MODE=manual` 与本地 key 配置）。它负责让真实 OpenClaw 网关和裁判技能执行完整流程；本组证据**未调用外部 LLM API**。
- 未修改主持人脚本和 BCS 服务端；只运行仓库现有版本。

## 记录来源

- 节点时序、状态、执行者与 attempt 来自 BCS SQLite 的 `bcs_state_machine_runs`、`bcs_state_machine_node_runs`；
- 发言/票面公开产物、计票、出局、遗言与违规统计来自原主持人 `undercover.py` 的状态文件与会话消息；
- 每局 Markdown 末尾记录状态文件 SHA-256 与会话消息 SHA-256；
- `raw/game-0N.json` 为脱敏原始记录：私有词牌、认证信息和终局揭晓词对已隐去，仅保留公开过程、节点/运行记录与统计。

## 文件

- [第 1 局](game-01.zh-CN.md) / [第 2 局](game-02.zh-CN.md) / [第 3 局](game-03.zh-CN.md)
- [汇总统计](summary.json)
- [raw/](raw/) 脱敏节点、运行与消息摘要
- [chat.abort 与迟到任务运行证据](abort-late-task-evidence.md)（由 `tools/abort_evidence.py` 生成，原始帧记录见 [raw/abort-late-task.json](raw/abort-late-task.json)）

## 与离线确定性回放的区别

`validation/game-0N.zh-CN.md` 是 `tools/local_validation.py` 生成的离线协议回放（mock BCN、脚本席位、smolagents Model 测试替身），用于在没有 BCS/OpenClaw 环境时快速回归规则与协议；本目录 `validation/real/` 是在真实 BCS + 真实 OpenClaw 网关 + 真实 BCN 插件 + 独立 Smolagents 玩家进程上完成的 3 局混合牌桌记录。
