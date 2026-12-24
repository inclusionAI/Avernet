# 复盘 3：4 人类 + 3 Bot，2 卧底

- 时间：2026-12-20 18:56 ~ 19:15（本地 singlebox，分支 `impl-2609`，提交 `804df6e27f`）
- 群组：`bcs_grp_8ee9ac1ba88243a0a5fee2c0e419fd02`；会话：`bcs_grp_8ee9ac1ba88243a0a5fee2c0e419fd02:244848b8`
- 人员：主持人 Bot 谁是卧底主持人；玩家 Bot 话痨小满、逻辑控林工、稳健老陈；人类 Turing（`human_001`，浏览器副屏）、PlayerB（`human_102`）、PlayerC（`human_103`）、PlayerD（`human_104`），后三位由 Claude Code 以 `X-Mock-User-Id` 代打
- 配置：7 人、**2 卧底**，词库难度中等。模型 ZenMux `deepseek/deepseek-v4.1-flash`
- 词对：平民「日记」／卧底「相册」
- 结果：第 1 轮 2 号 话痨小满（卧底）4 票出局；第 2 轮 5 号 PlayerC（卧底）5 票出局，平民胜

## 名单与发牌

| 座位 | 玩家 | 类型 | 词 | 身份 |
| --- | --- | --- | --- | --- |
| 1 | PlayerD | 人类 `human_104` | 日记 | 平民 |
| 2 | 话痨小满 | Bot | 相册 | 卧底 |
| 3 | 逻辑控林工 | Bot | 日记 | 平民 |
| 4 | 稳健老陈 | Bot | 日记 | 平民 |
| 5 | PlayerC | 人类 `human_103` | 相册 | 卧底 |
| 6 | PlayerB | 人类 `human_102` | 日记 | 平民 |
| 7 | Turing | 人类 `human_001` | 日记 | 平民 |

- 主持人在开局消息中按人类指定配置 `begin --players 7 --undercover 2`，`config = {players: 7, undercover: 2}`。
- 4 条 session 级私有词条目 `word_26c5d4b0a55c630e_seat1/5/6/7`，`visible_to` = 主持人 + 本人。

## 时间线

| 时间 | 事件 | 观察 |
| --- | --- | --- |
| 18:56:14 | 建群建会话 | 8 名成员：主持人 + 3 Bot + 4 人类 |
| 18:57 | `begin` / `init` | `players=7, undercover=2`；输出无词 |
| 18:58 ~ 18:59:15 | 第 1 轮发言：1 号人类 → 2、3、4 号 Bot | `speak_2/3/4` 完成 |
| 19:03:51 | `collect` | — |
| 19:04:01 ~ 19:04:08 | `vote_start` → 3 个 Bot 投票 | 4 个人类投票节点并行 |
| ~19:05 ~ 19:06 | 1、5、6、7 号人类投票 | Turing 先投 6 号；其余代打 |
| 19:07:07 | `tally` | 2 号 4 票出局（6 号 2 票、3 号 1 票），剩 1 名卧底 |
| 19:08 ~ 19:11:24 | 第 2 轮发言 + `collect` | 4 号 Bot 本轮产出为空字符串（见下） |
| 19:11:33 ~ 19:11:39 | 第 2 轮 `vote_start` → Bot 投票 | — |
| ~19:12 ~ 19:14 | 人类投票 | — |
| 19:15:05 | `tally` | 5 号 5 票出局（3 号 1 票），卧底全出局，平民胜 |

## 隔离检查（本局实际执行）

- **pending 按身份过滤**：`speak_1` 只给 `human_104`，`speak_5` 只给 `human_103`，`speak_6` 只给 `human_102`，`speak_7` 只给 `human_001`；`vote_*` 同理。
- **Group Context 私有词**：4 个座位 × 4 个身份共 16 组交叉读取，只有本人读自己的条目成功（seat1→human_104「日记」、seat5→human_103「相册」、seat6→human_102「日记」、seat7→human_001「日记」），其余 12 组 `permission_denied`。
- **人类节点 instruction**：不含词（「【你的词语】见副屏（只有你自己看得到）」）。
- **Bot instruction**：只含自己的词（单元测试覆盖）。

## 本局暴露的问题（已知、非隔离）

1. 第 2 轮 4 号 Bot 稳健老陈的发言节点产出为空字符串（`{"raw": "", "display": ""}`），主持人汇总时该座位为空。属 Bot 模型输出的偶发空回复，非隔离问题，流程继续。
2. 副屏结构化投票的 `violation: "超过 10 字"` 与复盘 1、2 相同（既有行为，票正确计入）。
