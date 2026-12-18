# 多人「谁是卧底」：上下文隔离 RFC

Issue: [#2609](https://github.com/inclusionAI/Avernet/issues/2609)
Target: `oss-camp2026`（2026-12-18，基线 `e8e22009`）
配套威胁模型：[`threat-model.md`](threat-model.md)
AI 使用说明：[`ai-use.md`](ai-use.md)

本 RFC 按维护者 2026-10-27 在 #2609 的评审意见修订：HumanInput 复用
`runtime_actor` 绑定，绑定不同人类的节点并行；本阶段不引入服务端
`sealed_output`，投票只做参与者视角的前端隐藏；保留默认 `Full` 视图。

## 1. 问题

现有 profile 只支持 1 位人类。发词依赖两个前提：玩家 Bot 收不到群广播，以及
群里只有一位人类。多于一位人类时：

1. 主持人在群里发词，其他人类都能看到；
2. 前端 HumanInput 不能绑定人类，`pending-human-nodes` 会把含词的节点返回给所有
   在场人类，任何人都能替别人提交；
3. 节点详情和 run 视图按 run 级授权，计票前可以读到其他人类已完成的票面；默认
   `Full` 历史也会包含这些产物。

## 2. 目标与非目标

目标：

1. 每位人类的词走各自私有通道，其他人类和 Bot 都拿不到；
2. 访问者身份来自服务端认证，不来自公开副屏参数；
3. 支持 2～4 位人类加若干 Bot、总人数 4～8、卧底数可配置；
4. 人类节点「发言串行、投票并行」；
5. 单人类原流程不回归（`tests/fixtures/flow_baseline.json` 为准）；
6. 自动化偷看者测试覆盖可见性矩阵，并能抓住人为注入的泄露。

非目标：观战模式、断线重连、超过 8 人、服务端节点产出加密/封存。

## 3. 本阶段的隔离边界

不同信息的保证强度不同，不能把前端隐藏描述成服务端隔离。

| 信息 | 保证方式 | 强度 |
| --- | --- | --- |
| 某位人类的词 | Group Context session 级条目，`visible_to` 由服务端校验 | 服务端 |
| 发给人类的待办 | HumanInput 绑定 `runtime_actor`；pending 与提交按认证身份过滤/校验 | 服务端 |
| 人类 HumanInput 提示词 | 绑定后提示词受众收窄为本人；多人局提示词本身不含词 | 服务端（参与者视角） |
| Bot 的词 | 只在该 Bot 自己的节点 instruction | 服务端派发边界 |
| 计票前的票面 | 副屏在 `tally` 完成前不请求、不展示；不写服务端封存 | **仅参与者界面** |
| 终局前的词对和身份 | 只保存在主持人状态文件；终局 `reveal` 才公布 | 服务端/流程约定 |

已知限制（本阶段接受）：

- `GET /state-machine-runs/{run}`、`GET .../nodes/{node}` 等接口继续沿用 run 级
  授权；在场人类直接调用接口，仍可读到其他人类已完成的投票产物。
- 默认 `Full` 视图会显示全部已落盘消息；票面隐藏只在参与者视角和副屏中生效。
- 主持人的普通激活（工具调用/thinking 事件）与遗言 `mask` 的原始入参仍走平台
  事件流；本次没有改变平台层的事件受众语义。

## 4. 发词：Group Context 私有条目

### 4.1 条目设计

多人局 `init` 在脚本进程内通过 `bcs-cli group-context add` 为每位人类创建一条
entry：

| 字段 | 值 |
| --- | --- |
| `name` | `undercover-word-<随机 32 位十六进制>`，每局、每人不同 |
| `scope_level` | `session`（会话 ID 为本局会话） |
| `content` | 该人类自己的词（纯文本） |
| `visible_to` | `{userIds: [主持人 actor, 该座位人类 actor]}`，非空 |
| `collect_from` | 不设置；只有 owner（主持人）可更新 |
| `owners` | 缺省由创建者（主持人）持有 |

约束：

1. `visible_to` 必须同时包含主持人和本人，不能为空；空名单在 Group Context
   中表示所有人可见。
2. 脚本不把条目名以外的内容写到群聊、主持稿或副屏公开参数；条目名随机，
   防抢注；同名冲突时 `init` 失败，不跳过。
3. 词只作为 `undercover.py` 内部子进程的参数，不进入主持人的工具调用参数或
   工具输出；`init` 在多人局不返回 `human_word`，`my-word` 只返回看副屏提示。
4. Bot 不使用 Group Context，继续只从自己被派发的节点 instruction 取词。

### 4.2 取词流程

1. 副屏从同源认证身份接口取得当前 actor：BCS 根 `/me`（singlebox 的
   `/bcnproxy/me`）、协作命名空间 `/groupcontext/me`，或
   `/openapi/v1/collaboration/me`。
2. 从公开参数 `privateWordEntries` 中按**认证后的 actor** 取自己的条目名。
3. 调用 `/groupcontext/session-entry`（若部署提供）或同源
   `/groupcontext/get`（根路由或协作命名空间）。
4. 只接受 `content` 非空且（若有）`actor_id` 与认证身份一致的响应；失败时显示
   错误，不使用公开 `currentViewerActorId` 回退。

条目名可以公开，因为内容由服务端的 `visible_to` 保护；这避免用公开的座位号
或固定名字做权限判断。

### 4.3 平台缺口与后续

默认 singlebox 的旧版前端把 `/bcnproxy` 代理到 BCS 根路由，人类可以用自己的
登录态访问 `/groupcontext/get`。nextgen 宿主会把副屏取数基址替换为
`/api/v1/collaboration`，而当前 BCS 只在根路由挂载 `/groupcontext/*`。

本 PR 没有在 BCS 新增人类 Group Context 路由，因为 #2609 要求先经维护者确认；
RFC 建议的后续最小改动是：在协作命名空间下暴露只读 `get`（或
`session-entry`），复用 Group Context 的 `visible_to` 校验，不开放 add/update。
在确认前，多人局默认在 singlebox 旧版前端验收；nextgen 部署会显示取词失败，
不会退回到公开参数或群聊。

## 5. HumanInput 绑定与并行（BCS）

只改 `bcs-collaboration-runtime` 的定义校验：

1. 前端 HumanInput（无 `notification`）允许 `assignee.type: runtime_actor`；
   `bot_binding`、空 actor 仍拒绝。
2. 两个前端 HumanInput 绑定**不同** `runtime_actor` 时允许并行等待；同一 actor、
   任一未绑定、或 notification 节点仍要求显式先后依赖。

运行时代码不增加请求参数：

- `pending-human-nodes` 根据服务端认证得到的当前人类身份过滤；已绑定节点只返回
  给绑定者，未绑定节点沿用旧规则。
- `respond` 校验当前人类是否等于绑定 actor，否则返回 Forbidden。
- HumanInput 提示词的受众（`MessageAudience::Directed`）随绑定收窄为本人。

前端的投票图因此可以是 `vote_start → vote_{座位}… → tally` 的全并行结构，
发言图仍是按座位顺序的链式结构。绑定不会隐藏已完成节点的产出；这是 §3 的
已知限制。

## 6. 编排图

```
init（脚本子进程）
  └─ 为每位人类写 Group Context 条目；输出不含词

第 N 轮发言（串行）：
  speak_{座位1}（若为人类：绑定本人）→ speak_{座位2} → … → collect

第 N 轮投票（并行）：
  vote_start（存活玩家 Bot；无存活 Bot 时由任一玩家 Bot 担任）
    ├─ vote_{人类 A}（绑定 A）
    ├─ vote_{人类 B}（绑定 B）
    └─ vote_{Bot …}
         └─ tally（主持人计票）
```

人数与卧底约束（多人局）：2～4 位人类；至少 1 个 Bot；总人数 4～8；卧底数
至少 1 且小于总人数的一半。单人类局保持原有约束。

`vote_start` 需要一个 Bot 作为入口；若本轮所有 Bot 都已出局，使用已出局的
玩家 Bot（仍属于会话参与者）担任入口，不改用人类或主持人。

## 7. 副屏：认证身份与票面隐藏

### 7.1 认证身份

多人局的公开参数不含 `currentViewerActorId` 和 `currentAction`；副屏从认证
接口得到当前 actor 后，才派生本人动作、可投候选和座位高亮。公开参数中的
`currentViewerActorId` 即使被伪造，也会被认证结果覆盖；认证失败时直接报错，
不回退到公开值。单人类局保留旧参数路径以维持基线。

### 7.2 票面隐藏

多人投票参数增加 `voteTallyNodeId: "tally"`。副屏在 `tally` 完成前：

- 不请求玩家投票节点的详情（只由 graph 状态显示「已投票」）；
- 不展示当前轮的 `voteHistory`；
- 玩家详情中的技术详情也不读取未公布节点。

`tally` 完成后恢复原有的已公布票面展示。发言阶段不设置该字段，发言详情的
正常展示不受影响。该规则只影响参与者界面；服务端节点接口仍是 run 级授权。

## 8. 兼容性与风险

- 单人类定义（无 assignee）行为不变；多人局只在 `--human` 多于一个且生成
  `private_word_entries` 时启用新路径。`flow_baseline.json` 的快照保持不变。
- 新 BCS 能力是纯增量：作者显式给前端 HumanInput 指定 assignee 才生效。
- 词条目在 `init` 失败时可能留下部分已创建的 Group Context 条目；本局状态不会
  落盘，重试会使用新的随机名。维护者可通过 Group Context 管理接口清理。
- 主持人的 `HumanInput` 提示词不再含词；Bot 提示词仍是其唯一取词点，不能把
  Bot 提示词转发给人类。
- 回退方式：revert 本提交；单人类局不依赖多人路径。

## 9. 验证与验收状态

- 单人类基线：`tests/fixtures/flow_baseline.json` 逐字比较通过；referee 现有
  51 项单测通过（Windows 上仅有一个既有环境性路径分隔符失败，非本次回归）。
- 新增多人测试：`tests/test_multi_human.py` 9 项，覆盖名单、私有发词、GC
  `visible_to`、HumanInput 绑定、Bot instruction、公开投影、死 Bot 开投和
  注入泄露检测。
- 副屏：`npm run verify` 覆盖类型检查、构建、UMD 契约、隐私和新增多人隔离
  用例；新增 `test/undercover-game/multi-human.mjs`。
- BCS：`cargo test -p bcs-collaboration-runtime` 的 `definition_validation`
  36 项通过（含新增的前端绑定、并发规则测试），新增运行时绑定测试通过；
  在本机 Windows 检出上整 crate 运行的 `fixed_loop_compiler` 有 2 项既有
  CRLF/`include_str!` 环境失败，与本次改动无关。
- **尚未完成**：真实 BCS + 模型的 2H+3B / 3H+3B 对局录像、3 局实机复盘、
  ≤2 分钟双副屏演示视频。当前提交只提供事实层和界面层自动化验证；相关待补
  项在 PR 描述中明确标注，不伪造为真实对局。

## 10. 与维护者 10/27 意见的对照

| 意见 | 落实 |
| --- | --- |
| 前端 HumanInput 复用 `runtime_actor`，不同人类可并行；pending/提交按认证身份 | §5；BCS 定义校验与运行时测试 |
| 本阶段不引入 `sealed_output` | 未修改节点产出可见性；只在副屏做票面隐藏 |
| 明确汇总节点 | `voteTallyNodeId: "tally"`；发言阶段不设置 |
| 节点接口保持 run 级授权 | 未改 runtime 授权；§3 记录已知限制 |
| 保留默认 `Full` 视图 | 未改 `message_view_scope` 默认值 |
| 发词优先用 Group Context，缺口在 issue 提出 | §4；nextgen 只读 `get` 路由作为后续提案 |

## 11. 待确认

1. 是否在协作命名空间补一个只读 Group Context `get`/`session-entry`，以支持
   nextgen 宿主的副屏取词？
2. 7～8 人（多人类 + 多 Bot）的公共副屏座位布局是否需要单独做几何回归？
3. 本 RFC 的多人验收是否要求真实模型对局录像；当前 PR 尚未包含。
