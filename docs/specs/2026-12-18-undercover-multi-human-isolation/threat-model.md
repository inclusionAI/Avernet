# 多人「谁是卧底」：威胁模型与信息流

Issue: [#2609](https://github.com/inclusionAI/Avernet/issues/2609)
Target: `oss-camp2026`（2026-12-18，基线 `e8e22009`）
配套 RFC：[`rfc.md`](rfc.md)

> 本文区分“服务端保证”“流程约定”和“仅界面隐藏”。没有实测证据的条目会标明，
> 不把前端过滤写成服务端隔离。

## 1. 范围与参与者

| 记号 | 参与者 | 说明 |
| --- | --- | --- |
| H_A | 人类 A | 被保护的查看者；可以正常登录、打开自己副屏、调用前端可访问的 BCS 接口 |
| H_B | 其他人类 | 同一会话中的第二位（或第 N 位）人类，和 A 同等权限 |
| W | 玩家 Bot（worker） | 每人独立 OpenClaw 会话与节点 instruction |
| R | 主持人 Bot（referee，manager） | 掌握状态文件、词对、身份，负责发牌/计票/公布 |
| X | 会话外的人 | 不在本局会话或未登录；本局不把它作为主要攻击者 |

**受保护信息**

| 记号 | 资产 | 应可见于 |
| --- | --- | --- |
| S1 | 某位人类的词 | 本人 + 主持人；终局后公开 |
| S2 | 某人的身份（平民/卧底） | 主持人；终局后公开 |
| S3 | 计票前的票面 | 投票者本人 + 主持人；开票后公开 |
| S4 | 词对/全部座位词与身份 | 主持人；终局 reveal 后公开 |

**攻击者模型**：诚实的本局玩家 H_A 用正常账号登录，能打开浏览器开发者工具，
能以自己的认证身份调用前端可访问的接口，能读取群里和副屏收到的全部数据；
不能伪造另一个人的登录态。默认 `Full` 消息视图是产品行为，攻击者可以查看它。

## 2. 信道清单

| # | 信道 | 写入方 | 读取方 | 多人局状态 |
| --- | --- | --- | --- | --- |
| C1 | 群聊消息 | 主持人、人类、Bot | 人类、主持人 | 单人局仍用群聊发词；多人局不发词 |
| C2 | 副屏公开参数（`AixUI` params） | 主持人脚本 | 所有能打开面板的人 | 多人局只含座位、规则、公开历史、条目名；不含词 |
| C3 | `pending-human-nodes` | BCS runtime | 当前人类 | 绑定后的节点只对绑定 actor 返回；多人局默认按人绑定 |
| C4 | 节点详情 `GET .../nodes/{node}` | BCS runtime | 本 run 可访问的人类 | run 级授权；计票前他人票面是**已知限制** |
| C4b | run 视图 `GET .../state-machine-runs/{run}` | BCS runtime | 本 run 可访问的人类 | 含全部节点产物；run 级授权，已知限制 |
| C5 | run 图与 `run.input` | BCS runtime / R | 副屏 | 不含词/身份；公开历史只含遮蔽后发言 |
| C6 | 人类提交 `respond` | 人类 | BCS runtime | 绑定节点校验 actor；未绑定节点沿用旧规则 |
| C7 | 会话共享文件 | 主持人 | 会话参与者 | 结果文件只在 `FINISHED` 后上传 |
| C8 | Bot 节点 instruction / Bot 会话 | 主持人脚本 → Bot | 该 Bot | 只含该 Bot 自己的词；Bot 收不到群聊广播 |
| C9 | 主持人私有状态文件 | 主持人 | 主持人 | 含词对、身份；不通过副屏接口提供 |
| C10 | 群内任务状态消息、遗言回执 | BCS / 玩家 Bot | 人类、主持人 | 遗言的原始任务参数/回执仍可能经过工具事件；见 L6 |
| C11 | 主持人工具调用参数与结果事件 | 主持人 Bot | 群事件流 | 多发词操作在脚本子进程内完成；`init`/`my-word` 多人类不输出词 |
| C12 | 人类 HumanInput 提示词（`instruction`） | 主持人脚本 | 绑定人类 | 多人局不含词；提示词受众随绑定收窄 |
| C13 | Group Context | 主持人 | 主持人和 `visible_to` 中的人类 | 多人局每人一条；内容由服务端 ACL 保护 |
| C14 | 会话历史（含 Full 视图） | BCS runtime | 当前人类 | 提示词和票面仍可能进入历史；Full 视图能看到，已知限制 |
| C15 | 阶段渲染文件 / `run.input` / 结果文件 | 主持人脚本 | 主持人；结果文件终局后所有人 | 脚本文件含 Bot 词、不含人类词；多人局 `init` 输出不含词 |
| C16 | 主持人 `init`/`my-word`/`mask` 工具输出 | 主持人 | 群事件流 | 多人局 `init` 和 `my-word` 不含词；`mask` 是遗言遮蔽工具，仍需主持人按流程先调用 |

## 3. 可见性矩阵

图例：✓ = 可见/可由该身份取得；— = 按设计不可见；△ = 仅服务端/流程约定，或
仅界面隐藏；？ = 尚未实测。

| 信息 / 信道 | H_A | H_B | W（每个 Bot） | R |
| --- | --- | --- | --- | --- |
| C1 群聊中的词 | —（多人局） | —（多人局） | —（worker 收不到群广播） | ✓（主持稿） |
| C2 副屏公开参数 | 无词；含条目名 | 无词；含条目名 | 不适用 | 生成方 |
| C3 待办节点 | 仅本人绑定的节点 | 仅本人绑定的节点 | 不适用（Bot 任务是派发，不是 pending） | 可查 run 状态 |
| C4/C4b 节点产物 | △ 可读 run 内节点 | △ 可读 run 内节点 | 不适用 | ✓ |
| C5 图/input | ✓ 公开 | ✓ 公开 | ✓ 公开 | ✓ |
| C6 提交 | 仅本人绑定节点 | 仅本人绑定节点 | 不适用 | 不提交 |
| C7 结果文件 | 终局前不可得 | 终局前不可得 | 终局后公开 | 发布方 |
| C8 Bot instruction | — | — | 仅自己的词 | ✓ |
| C9 状态文件 | — | — | — | ✓ |
| C10/C11 主持人工具事件 | △ 事件流 | △ 事件流 | —（Bot 收不到） | ✓ |
| C12 人类提示词 | 仅自己的提示词 | 仅自己的提示词 | — | ✓（生成方） |
| C13 自己的 GC 条目 | ✓ | — | — | ✓（owner） |
| C13 别人的 GC 条目 | — | — | — | ✓（owner） |
| C14 Full 历史 | △ 可能含各类产物 | △ 可能含各类产物 | —（非群成员） | ✓ |
| C15 渲染文件 | —（Bot 词只在文件里） | — | 不适用 | ✓（主持人不读 YAML） |
| C16 init/my-word 输出 | 无词（多人局） | 无词（多人局） | — | 无词（多人局） |

**单人局的历史路径**：单人类局仍由主持人在群聊给该玩家发词，HumanInput
instruction 中保留词（`flow_baseline.json` 的兼容边界）。它不构成本次多人局
的泄露面，因为此时只有一位人类，且 worker 收不到群广播。

## 4. 泄露点与处理

| 编号 | 泄露点 | 现状/依据 | 处理 |
| --- | --- | --- | --- |
| L1 | 群聊发词给多人可见 | 多人局会破坏“唯一人类”假设 | 多人局 `init` 输出不含词，主持稿不念词；词写 Group Context |
| L2 | `pending-human-nodes` 把含词 instruction 返回给所有人类 | 旧 profile 的人类节点无 assignee；BCS 按 assignee 过滤 | 前端 HumanInput 绑定 `runtime_actor`；多人局 instruction 不含词 |
| L3 | 计票前从节点详情/run 视图读票 | 节点接口 run 级授权；本阶段不引入 `sealed_output` | 副屏在 `voteTallyNodeId` 完成前不请求、不展示；直接调用接口列为已知限制 |
| L4 | 副屏公开参数 `currentViewerActorId` 不是认证证据 | 多人类时不能按一个人定制动作 | 多人参数不含该字段；副屏以认证身份派生 viewer，失败不回退 |
| L5 | 前端 HumanInput 无绑定，任何人都能替别人提交 | 旧 BCS 定义禁止前端 assignee | BCS 允许前端绑定；运行时代码按认证身份过滤 pending、校验 respond |
| L6 | 遗言/工具事件原文可能进入 Full 历史 | 平台事件受众语义；不在本 PR 修改 | 继续保持“先 `mask` 再念”；列为已知平台限制，后续单独处理 |
| L7 | 渲染文件/`run.input` 含人类词 | 多人局 instruction 和参数不含人类词；YAML 只含 Bot 词 | 主持人不读 YAML；`init` 输出压缩为公开字段 |
| L8 | 固定/可猜的 GC 条目名被抢注或探测 | 条目名公开会暴露分组；随机名防止抢注 | 每局每人随机名；服务端 `visible_to` 校验；重复 add conflict 时中止 |
| L9 | 默认 `Full` 视图和节点历史 | 产品默认行为，不能把前端过滤当服务端隔离 | RFC 明确边界；游戏建议参与者视角；不在本阶段改默认值 |
| L10 | nextgen 取不到人类 GC | 当前 `apiBaseUrl` 在协作命名空间，GC 只在根路由 | 列为平台缺口；建议后续只读路由；面板失败时不回退公开参数 |

## 5. 偷看者测试映射

当前自动化（详见 `singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/tests/test_multi_human.py`
与 `apps/bcs/assets/panel/test/undercover-game/multi-human.mjs`）：

| 测试 | 断言 | 覆盖 |
| --- | --- | --- |
| R1 | `begin` 返回所有人类；`init_command` 重复 `--human` | 名单/入口 |
| R2 | 多人 `init` 输出无 `human_word`、无任何词；`my-word` 无词 | L1/L7/L8 |
| R3 | 每位人类生成独立 GC 条目；`visible_to` 恰为主持人 + 本人 | L1/L8/C13 |
| R4 | 人类 HumanInput 绑定自己的 `runtime_actor`；instruction/UI context 不含词 | L2/L5 |
| R5 | Bot instruction 只含自己的词，不含其他玩家的词（同词角色除外） | C8 |
| R6 | 公开面板投影不含词、不含 `currentViewerActorId`；多人类条目名公开 | L4/C2 |
| R7 | 全 Bot 出局时仍能以玩家 Bot 开投 | 编排边界 |
| R8 | 向公开参数/调试字段注入其他人类或 Bot 的词，审计断言失败 | 负向注入 |
| P1 | 两个认证身份分别打开同一公开参数的副屏，只看到自己的词；公开 `currentViewerActorId` 被覆盖 | L4/L5 |
| P2 | 认证失败显示错误，不退回公开 viewer | L4 |
| P3 | 多人类投票在 `tally` 完成前不请求投票详情、不显示当前轮票面；完成后恢复 | L3 |
| P4 | 向公开历史注入其他人类词，审计断言失败 | 负向注入 |
| B1 | 前端 HumanInput 可绑定 `runtime_actor`；bot_binding/空 actor 拒绝 | L5/BCS |
| B2 | 不同 assignee 的前端 HumanInput 可并行；同 actor/未绑/notification 仍拒绝 | L2/BCS |
| B3 | 绑定的前端节点对非绑定人类 pending 为空、respond Forbidden；绑定者正常 | L2/L5/BCS |

未覆盖/待补：

- 真实 BCS + 模型对局的网络抓包（包括 WebSocket 帧）；
- 直接调用 run/节点详情接口的自动化偷看（只记录了已知限制，不声称通过）；
- 真实多人类在 `Full` 视图下的渲染表现；
- 7～8 人副屏布局的视觉回归；
- 演示视频。

## 6. 结论

- 词：多人局通过 Group Context 的 `visible_to` 做**服务端**隔离；Bot 词仍在
  各自节点 instruction；公开参数和群聊不再承载人类词。
- 待办/提交：依赖 BCS 的认证身份过滤和前端 HumanInput 绑定，属于**服务端**
  隔离。
- 票面：本阶段只在副屏做**参与者的界面**隔离；直接调用节点/run 接口或看
  `Full` 视图仍是已知限制。这一边界与维护者 10/27 的评审意见一致。
- 身份：多人副屏以认证响应为准，公开 `currentViewerActorId` 只保留在单人兼容
  路径，不能作为多人局的访问凭据。
