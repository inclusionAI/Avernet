# 复盘 1：2 人类 + 3 Bot

- 时间：2026-12-20 17:30 ~ 17:50（本地 singlebox，分支 `impl-2609`，提交 `804df6e27f`）
- 群组：`bcs_grp_2ebb934449324bf1997245881002e85c`；会话：`bcs_grp_2ebb934449324bf1997245881002e85c:ba020c48`
- 人员：主持人 Bot 谁是卧底主持人；玩家 Bot 稳健老陈、话痨小满、逻辑控林工；人类 Turing（`human_001`，浏览器副屏）、PlayerB（`human_102`，由 Claude Code 以 `X-Mock-User-Id` 代打）
- 配置：5 人 1 卧底，词库难度中等。模型 ZenMux `deepseek/deepseek-v4.1-flash`
- 词对：平民「西装」／卧底「校服」
- 结果：第 1 轮投票，1 号 逻辑控林工（卧底）以 4 票出局，平民胜

## 名单与发牌

| 座位 | 玩家 | 类型 | 词 | 身份 |
| --- | --- | --- | --- | --- |
| 1 | 逻辑控林工 | Bot | 校服 | 卧底 |
| 2 | 稳健老陈 | Bot | 西装 | 平民 |
| 3 | Turing | 人类 `human_001` | 西装 | 平民 |
| 4 | PlayerB | 人类 `human_102` | 西装 | 平民 |
| 5 | 话痨小满 | Bot | 西装 | 平民 |

- 主持人 `begin --players 5` 探测到两名人类 `["human_001", "human_102"]`，`init` 发牌后 `multi_human=true`。
- 两个人类各自的词在 Group Context 私有条目 `word_736bbf375fe7e788_seat3` / `..._seat4`（session 级，`visible_to` = 主持人 + 本人）。
- 主持人开场稿与群聊没有念任何人的词；两位人类的词只在各自副屏显示。

## 时间线

| 时间 | 事件 | 观察 |
| --- | --- | --- |
| 17:30:06 | 建群建会话 | 参与者：主持人 + 3 玩家 Bot + 2 人类 |
| 17:30:16 | 主持人 `begin` / `init` | 输出无词；两名人类各一条私有词条目 |
| 17:30:46 | 1 号 逻辑控林工 `speak_1` 完成 | 「新发下来时，多半都偏大一号。」 |
| 17:30:53 | 2 号 稳健老陈 `speak_2` 完成 | 「料子厚实，熨过一遍才拿得出手。」 |
| 17:42:40 | 3 号 Turing（浏览器）`speak_3` 完成 | 「一般在正式场合会用到」 |
| 17:43:20 | 4 号 PlayerB（代打）`speak_4` 完成 | 「正式场合才穿的，挂起来不能压皱」 |
| 17:43:26 | 5 号 话痨小满 `speak_5` 完成 | 「肩膀撑得笔直，一穿上整个人都精神了」 |
| 17:43:36 | `collect` 汇总 | 主持人逐条念公开发言 |
| 17:43:45 | `vote_start`（1 号 Bot 开投） | 投票图开始 |
| 17:43:48 ~ 17:43:51 | 5 号、2 号、1 号 Bot 投票 | 并行等待人类 |
| 17:45:07 | 4 号 PlayerB `vote_4` 完成 | 结构化票 → 1 号 |
| 17:50:03 | 3 号 Turing `vote_3` 完成 | 结构化票 → 1 号 |
| 17:50:19 | `tally` 计票 | 1 号 4 票、4 号 1 票；1 号出局；平民胜 |

## 隔离检查（本局实际执行）

- **pending 按身份过滤**：`GET /state-machine-runs/{run}/pending-human-nodes`
  - `human_001` 只拿到 `speak_3`（自己的节点），`human_102` 返回 `[]`；
  - 投票阶段 `human_102` 只拿到 `vote_4`，`human_001` 只拿到 `vote_3`。
- **Group Context 私有词**：以 `human_001` 读 `word_736bbf375fe7e788_seat4` 返回 `permission_denied`；以 `human_102` 读 `seat3` 同样 `permission_denied`。各自读自己的条目返回「你的词语是：西装」。
- **人类节点 instruction**：内容为「【你的词语】见副屏（只有你自己看得到）」，不含词，`UNDERCOVER_UI_CONTEXT_V1` 中无 `word` 字段。
- **副屏参数**：群聊里的面板参数不含 `currentViewerActorId` / `currentAction`，只有 `privateWord: {contextKey, scopeLevel: "session"}`；副屏按认证身份逐个探测人类座位的条目，只认本人那一条。
- **Bot instruction**：3 个玩家 Bot 的发言/投票节点各自只含自己的词（单元测试 `test_each_bot_instruction_carries_only_its_own_word` 覆盖）。

## 本局暴露的问题（已知、非隔离）

1. 副屏结构化投票的 `raw` 是完整 JSON（`{"kind":"vote","target_actor_id":"..."}`），`check_text` 的 `VOTE_MAX_CHARS=10` 长度检查会把它标成 `violation: "超过 10 字"`，票仍然正确计入。该行为在单人类基线（2026-10 的旧局状态文件）里就存在，不是多人类改动引入的；计票稿与主持人发言未提及该 violation，不影响结果。后续可作为小修复：结构化票面不做字数检查。
2. 主持人的开场稿在 `init` 前有一段「先介绍一下规则」，属原有行为。
