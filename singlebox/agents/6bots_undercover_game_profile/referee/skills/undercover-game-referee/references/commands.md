# 脚本命令参考

`scripts/undercover.py` 是本局事实层的 CLI 入口，规则、运行渲染、命令处理及恢复由同目录模块实现。所有命令都输出 JSON，第一个字段是 `ok`。

```bash
SKILL_DIR="skills/undercover-game-referee"
uc() { python3 "$SKILL_DIR/scripts/undercover.py" "$@"; }
```

失败时 `ok: false`，带 `error` 和 `message`，退出码 2。认证、身份与环境故障按 SKILL.md「BCS 身份与运行环境」停止；BAD_ARGS 只按本参考纠正一次，其余只执行脚本明确给出的恢复动作。

## `--session` 什么时候必须给

**一个协作群可以连着开好几个会话，每个会话是独立的一局**，而状态文件是按会话落盘的、
上一局的不会消失。所以会话 ID 是"这一局是哪一局"的唯一凭据，只能从把我叫醒的
GroupContext 里抄。

| 命令 | `--session` |
| --- | --- |
| `status` `begin` `init` `reveal` `publish-result` `finish` `my-word` | **必须给。** 它们是一局的入口和出口，也是新会话里第一条会被调用的命令 |
| 其余（`open-*`、`*-set`、`render-*`、`mask`、`parse-vote`） | 主持人同样必须显式给。CLI 仅为维护者保留单局省略兼容；有多局时报 `AMBIGUOUS_SESSION`，不能用于主持人猜测会话 |

`--group` 一律可以省：取会话 ID 冒号前面那一段（`bcs_grp_xxxx:yyyy` → `bcs_grp_xxxx`）。
只有 `begin` 和 `init` 有这个参数。

参数写错时返回的是脚本自己的 JSON（`error: BAD_ARGS`），里面带 `usage`。
**不要为了查参数去跑 `--help`**，照这份文档抄就行。

### CLI 兼容与主持人的会话约束

CLI 为维护者保留部分命令的单局省略兼容；主持人不使用该兼容，所有命令均从本次
GroupContext 获取并显式传入会话 ID。新会话没有状态文件时，也不能选择上一局的状态。

**命令的输出也是公开的。** 我的每一次工具调用和它的输出都会被转发成群里的事件，
所以默认输出都压成了一行、只留必要字段。要详细的再加 `--full`。同理，能一条命令
做完的就别拆成三条——每多一个来回，人类就多看到一堆跟游戏无关的东西。

## 四条复合命令

| 命令 | 顶掉了什么 | 用在哪 |
| --- | --- | --- |
| `begin` | 查询当前 session 成员并校验投递接收者身份 | S0 |
| `open-round` | `collaborate permission` + `render-speak-run` + `collaborate run` | S1 / S5 / SX |
| `finish` | `session complete`，统一运行环境并支持关闭重试 | S4 |
| `open-vote` | `collaborate permission` + `render-vote-run` + `collaborate run` | S3 / SX |

它们会自己调 `bcs-cli`（认证仍由 CLI 负责，脚本不碰 token）。下面的 `render-*` 是维护者测试用的底层命令，主持人运行时不调用。

## 脱敏约定

| 命令 | 输出里有词吗 |
| --- | --- |
| `status` `speeches-set` `votes-set` `parse-vote` `render-ping` `mask` `publish-result` `finish` | **没有**，可以放心引用 |
| `init`（`human_word` 字段）`my-word` | 只有**人类玩家自己那个词**，只能说给他一个人听 |
| `render-speak-run` `render-vote-run` | 只有文件路径，词在文件里，我不读也不贴 |
| `reveal` | 有，且只有终局才能调 |

## 命令

### `begin`

```bash
uc begin --session S --referee-uuid R [--group G] [--difficulty medium] [--undercover 1] [--max-rounds 6]
```

`R` 必须来自本次 BCS 投递的 `GroupContext.recipient`，文本上下文取「你的身份」中的 ID。
脚本查询当前 session，校验该 ID 是唯一 manager，玩家只选 `actor_kind=bot, role=worker`。
返回 `human_present`、`human_actor_id`、`bots[]`、`referee_uuid` 和可原样执行的 `init_command`；
生成命令已带主持人 ID。名称只用于展示，不读取本机身份文件。

- `human_present: false` → 提示人类加入，结束激活。mode 缺省按 absent 处理。
- `human_present: true` → 说开场白，等待人类“开始”；此时尚未发牌，也未证明认证可用。
- 身份未匹配或成员数据不完整 → 停止，不自行 connect 或猜测 ID。

### `init`

```bash
uc init --session S --referee-uuid R --human human_123 \
  --bot "玩家稳健老陈=uuid1" --bot "玩家话痨小满=uuid2" \
  [--group G] [--difficulty easy|medium|hard] [--undercover 1] [--max-rounds 6] [--force]
```

重新查询当前 session，校验主持人与完整 worker 名单、人类 Present 状态，再检查协作权限；通过后才抽词对、随机座位、随机身份。返回 `seating`（座位号 + 名字 + 是不是人类）、`human_seat`、
`human_word`、`referee_uuid`。同一局重复调会被拒，除非 `--force`。

**`human_word` 是人类玩家自己那个词**，也是全场唯一一个我可以说出口的词：群聊是我和他
的私密双人频道，Bot 收不到。发牌时念给他一次（S1 第 2 步），别的座位的词脚本不会给我。

`--referee-uuid` 是 begin/init 的必填参数，仅使用本次投递 ID；不要传给 open-round/open-vote。

### `status`

`uc status --session S --failed-run RUN_ID` 核验服务端异常终态并返回安全的
`run_result_action`；`recovery` 显示当前提交、已处理 run 和每阶段重试次数。
普通 `uc status --session S` 也会对已记录的当前 run 查询一次服务端事实；没有提交或已终局时
不额外查询。查询保持游戏状态文件不变；结果中的 `command` 和 `next_action` 优先于普通
阶段提示。查询失败不能沿用本地 RUNNING 推断仍在等待，提交不确定时不能盲目重交。
`open-round` / `open-vote` 可加 `--failed-run RUN_ID` 关联通知；重开必须同时加
`--retry`。脚本持久化每阶段最多两次的限制，重复结果不再次提交。用户取消或提交结果
不确定时停止，不通过重新渲染或底层命令绕过验证。

有投票运行记录的对局进入 `FINISHED` 后，未揭晓时 `status --full` 返回 `result: null`。
普通查询不访问服务端，即使已有暂存文件也不能据此重试。恢复前用本局终局投票的
`run_id` 显式执行 `uc status --session S --failed-run RUN_ID`。若返回 `stopped`，
停止补发、揭晓和关闭。查询本身不写停止记录，后续执行命令会重新核验。
执行命令确认已停止后会保存标记，之后的查询直接返回 `stopped`，不再给出重试命令。

默认返回压成一行的字段：`phase`、`round`（"1/6"）、`alive`、`pending_ping`、`next_action`、`referee_uuid`（已开局时）。
**每次被唤醒的第一件事。**

还没开局时它不报错，返回 `phase: NO_GAME` 和一条现成的 `begin` 命令模板（填入本次 recipient，不能执行占位符）——所以"被唤醒先
`status`"这条纪律在 session 刚启动时也成立，不用为它开特例。

**新会话看到 `FINISHED` 一定是会话 ID 传错了**（新会话没有自己的状态文件，只可能是
`NO_GAME`）。这种情况下返回里会多一句 `note` 提醒，看到就停下来核对 `--session`，
不要念稿、不要 `reveal`、不要结束会话。

`--full` 额外给 `eliminated`、`human_seat`、`renders`、`result`。`renders` 是本轮各运行渲染
过几次，例如 `{"speak": 1, "vote": 2}` 表示投票重开过一次——供 SX 核对当前运行尝试使用。

### `open-round`

```bash
uc open-round --session S [--retry]
```

开一轮发言：查协作槽位 → 渲染 → 提交，一条命令做完。返回 `round`、`attempt`、
`submitted`、`run_id`。

运行直接从首位存活玩家开始，没有主持人入口节点。成功返回还包含公开 announcement，
原样播报后结束激活。发牌告知在调用前发出，submitted=true 不代表玩家已完成。

槽位被占时返回 `RUN_SLOT_BUSY`，**这时状态没有任何改动**，可以安全重试。

例外是 phase 还停在 `AWAIT_NEXT_ROUND` 的那次：那说明投票运行没收尾，绝大多数时候是因为
我把 S4 和 S5 挤进了同一次激活——我此刻就是那个运行的末节点。这时返回的是 **`IN_TALLY_NODE`**，
**立刻结束激活，一次都不要重试**。

### `open-vote`

```bash
uc open-vote --session S [--retry]
```

同上。

槽位被占时脚本会自己退避重试三次（自动开投那一刻发言运行可能刚收尾），不用我在外面
"等几秒再试一次"——每试一次都是一个来回。三次仍被占才报错，而错误码分两种：

- `RUN_SLOT_BUSY`（`--retry` 那条路上）：上一个运行还活着，什么都没改，回一句还在等谁。
- **`IN_COLLECT_NODE`**（phase 还是 `AWAIT_VOTE_START`）：发言运行没收尾，绝大多数时候
  是因为我把 S2 和 S3 挤进了同一次激活——我此刻就是那个运行的末节点，它等我结束、我等
  槽位。**立刻结束激活，一次都不要重试**，照返回的 `message` 办。

**提交成功后立刻结束激活。** 开投及重开公告写入 Input.opening 与副屏参数
openingAnnouncement；副屏确认预备节点完成后显示。主持人本次不再播报或调用工具。
投票运行的唯一入口 vote_start 由首位存活玩家 Bot 原样播报「投票开始，请大家投出一票，等待主持人公布结果。」，完成后所有 vote_N
并行开始；预备确认不算投票、不承载词语、不决定流程。收齐后仍由主持人 tally 计票。

### `render-speak-run`

```bash
uc render-speak-run --session S [--retry]
```

常规在 `AWAIT_START` 或 `AWAIT_NEXT_ROUND` 调。**渲染即推进**：它自己把轮次加一、建好本轮记录、把 phase 推到 `SPEAK_RUNNING`。

返回 `yaml_path`、`input_path`、`binding_args`、`attempt`，以及一条拼好的 `run_command`。
**仅供维护者测试；主持人不能用它绕过 open-round 失败。**

`--retry` 用来重开当前这一轮：只能在 `SPEAK_RUNNING` / `PK_SPEAK_RUNNING` 且当前阶段发言还没收齐时调，**轮次不推进、本轮记录不重建**，只是把同一份 YAML 重渲染一次。上一次提交的运行已被服务端确认失败时才用；失败结果唤醒后按 SX 自动恢复，“卡住了”仅为最后兜底。

### `speeches-set`

```bash
uc speeches-set --session S --json '{"1":"...","2":"..."}' [--flag 3=谈论了身份]
```

可在 `SPEAK_RUNNING` / `PK_SPEAK_RUNNING` 调。常规提交全体存活玩家，PK 仅提交 PK 玩家。

对每条发言做泄词判定并遮蔽，返回 `speeches[]`：`seat` / `player` / `label` / `kind` / `text`（**遮蔽后的可展示文本**）/ `violation`。phase 推到 `AWAIT_VOTE_START` / `AWAIT_PK_VOTE_START`。

**phase 变成 `AWAIT_VOTE_START` 不等于现在就能开投。** 这条命令只可能在「本轮发言汇总」
节点里跑，而那个节点是发言运行的末节点：念完稿子结束激活，开投是下一次（回灌）激活的事。
所以它的 `next_action` 是「结束激活」，不是 `NEXT_ACTION["AWAIT_VOTE_START"]` 那句通用文案。

**`label` 是念稿用的称呼**（`和事佬阿和（1号）`），每个人第一次出现都要用它。人类在副屏里
投的是号码、在群里听到的是名字，中间那次映射不该由他来做。

泄词判定三种，和告诉玩家的规则一字不差：说出完整词、说出词里连续两个字、把词拆散了说全。单个常用字命中不算违规。

`--flag` 用来补脚本判不了的语义违规（谈身份、点评他人）。

### `render-vote-run`

```bash
uc render-vote-run --session S [--retry]
```

可在 `AWAIT_VOTE_START` / `AWAIT_PK_VOTE_START` 调，同样渲染即推进，到对应的 `VOTE_RUNNING` / `PK_VOTE_RUNNING`。返回字段同
`render-speak-run`。**仅供维护者测试；主持人不能用它绕过 open-vote 失败。**

`--retry` 用来重开当前这一轮的投票，只能在 `VOTE_RUNNING` / `PK_VOTE_RUNNING` 调，且服务端已确认当前 run 失败。SX 根据当前常规/PK 阶段返回恢复动作；不带 `--retry` 的正常开投仅用于等待开投阶段。重开后之前投过的票作废，要向人类说明。

### `votes-set`

```bash
uc votes-set --session S --json '{"1":"我投3号","2":"我弃权"}'
```

外层 JSON 的键是本轮座位号，值是各自的原始票面字符串。Human 结构化票面已经是
JSON 字符串时原样保留；如果上游提供对象，先用 `json.dumps()` 将该对象转为字符串，
再用 `json.dumps(payload)` 序列化外层映射。例如一个座位的条目是
`"4":"{\"kind\":\"vote\",\"target_actor_id\":\"player-b\"}"`，弃权为
`"4":"{\"kind\":\"vote\",\"abstain\":true}"`。保留完整字段，不提取目标 ID，
不自行换算号码，也不使用 `str(dict)`。

脚本兼容被剥掉 JSON 外壳的裸 actor_id：先精确匹配本局名单，再检查自投和存活状态。
未知 ASCII 标识符不会按其中的数字猜座位；正常票面仍应传完整 JSON 字符串。

可在 `VOTE_RUNNING` / `PK_VOTE_RUNNING` 调。一次做完解析、计票、平票规则、出局、胜负判定。返回：

- `votes[]`：`seat` / `player` / `label` / `text`（**规范化后的票面**）/ `target_seat` / `target_player` / `target_label` / `violation` / `note`
- `counts[]`：按票数降序的 `seat` / `player` / `label` / `votes`
- `tie`、`eliminated`（带 `label`）、`alive[]`（带 `label`）
- `verdict` 取 `pk`、`continue` 或 `finished`。有投票运行记录的对局判胜时，仅在本地保存胜负，
  命令返回 `winner: null` 和空的 `win_reason`。等待本次 `reveal` 成功后再公布胜方和原因。
  没有运行记录的旧局和离线渲染仍返回原来的胜负字段值。
- `ping`：继续时给出该派谁、派什么类型
- phase 推到 `AWAIT_PK_SPEAK_START`、`AWAIT_NEXT_ROUND` 或 `FINISHED`

`text` 一律是规范化的票面——`我投N号`、`我弃权` 或 `无效票`，**永远不是玩家的原话**。
玩家这一轮只被要求交票号，但指令是软的：万一有谁多写了半句理由，这里也会被抹掉，
所以主持稿里不可能出现投票理由。我拿不到原话，也不许去猜他们为什么这么投。

投票内容如果泄词，该票直接作废（`target_seat` 为 null，`text` 是 `无效票`）。
超字不作废，只在 `violation` 里记一笔。

`verdict=pk` 表示常规最高正票数并列，`pk_candidates` 给出全部并列席位；本次不淘汰、不判轮数上限。PK 再平票或零有效票无人出局、不追加 PK；常规零有效票不触发 PK。最终唯一最高票出局后按原胜负优先级结算，最后一轮同样先完成 PK。

### PK 阶段与提交范围

- `open-round` / `render-speak-run` 在 `AWAIT_PK_SPEAK_START` 开同轮 PK，不增加 round；重试在 `PK_SPEAK_RUNNING` 使用 --retry。
- `open-vote` / `render-vote-run` 在 `AWAIT_PK_VOTE_START` 开 PK 投票；重试在 `PK_VOTE_RUNNING` 使用 --retry。重试只使当前 PK 阶段产物作废。
- `speeches-set` / `votes-set` 使用节点固定的 `--round R --stage regular|pk --attempt N`。缺省 stage=regular 兼容旧普通节点；PK 必须携带匹配的 round 与 attempt。WRONG_STAGE / STALE_ROUND / STALE_ATTEMPT 说明产物过期，停止且不修改参数重交。
- PK 发言仍限 25 字且允许基于公开信息辩解；发言保存于独立 PK 记录。PK 投票由所有存活玩家参加，脚本仅接受 PK 候选且禁止自投、弃权；违规票作废不补投。
- 两次发言、票面及各自 renders 分别保存。PK 的文件路径使用 pk-speak / pk-vote，终局文件为 `undercover-result-v1-rN-pk-aM.json`，普通文件名保持原样。
- 当前 `status` 返回 PK 阶段及 next_action；所有 collect/tally 的收尾纪律保持，下一运行只在回灌后提交。

### `render-ping`

只能在有 `pending_ping` 时调。返回 `kind`（`eulogy` 遗言 / `standby` 预备）、`seat`、`target_bot`、`label`、`message`。
用 `bcs_assign_task` 把 `message` 原样发给 `target_bot`。**这条回执是下一轮的唤醒源。**

遗言那条任务里已经带好了全场公开发言当素材，并要求出局者**点一个怀疑的座位号 + 说清是
他哪句话让自己在意**，同时禁止提自己的词、禁止说自己是不是卧底、禁止拿自己的词去和别人
比。这不是装饰：遗言是整局唯一一条只流向人类玩家的线索通道（Bot 收不到群广播，也看不到
别人的任务回执），以前那条"可以喊冤也可以放狠话"的 20 字任务换回来的是一句纯情绪。

回执拿到之后先过 `mask` 再念，见下条。

**不要在开票节点里做这件事。** 开票节点只负责念稿；派唤醒源在开票稿发出去之后的那次
激活里做（S4b）。判据是 `status` 里 `phase = AWAIT_NEXT_ROUND` 且 `pending_ping` 非空。

派任务只有 `bcs_assign_task` 这一个办法。**不要去查 `bcs --help`，不要用 `bcs chat`**
——那是一对一会话，会脱离本局，而且它的回执不是任务回执。

### `my-word`

```bash
uc my-word --session S
```

人类玩家忘了自己的词时用。返回 `human_seat` 和 `human_word`，只有他自己那一个词，
随时可以调、次数不限。**只说给他一个人听**——虽然群聊本来就只有他看得到。

### `mask`

```bash
uc mask --session S --seat N --text "遗言原话" [--max-chars 35]
```

把一句自由文本过一道和发言、投票一模一样的泄词判定：返回遮蔽后的 `text` 和 `violation`。

发言和投票都走协作节点，我在人类看到之前就能遮蔽；**遗言不走节点，是公开的任务回执**，
这条路上以前没有任何机器兜底。念遗言之前先跑这一条，只念返回的 `text`。

### `reveal`

只能在 `FINISHED` 调。每局成功揭晓一次：成功后再次执行返回 `ALREADY_REVEALED`。
有运行记录的对局核对本轮常规或 PK 投票的提交状态、尝试次数、运行 ID、会话、群和主持人。
提交时保存的 `correlation.nonce` 必须与服务端 `client_reference` 一致。缺失或错配时返回
`SUBMISSION_UNCERTAIN`。计票节点仍在运行时可以揭晓。
若运行已中止或范围失效，返回 `RECOVERY_STOPPED`，不得继续上传、念稿或关闭会话。
无法确认提交或核实服务端结果时也停止。没有运行记录的旧局和离线渲染沿用本地校验。

新版投票运行先保存公开结果快照，再通过 BCS 会话文件接口发布。发布失败返回
`RESULT_PUBLISH_FAILED`，尚未确认揭晓。先按上方 `status` 步骤核验投票运行。
仅在明确提示重试且维护者确认修复后重试 `reveal`。重试时核对同会话、同名、同主持人的
已有文件及其内容，避免上传响应丢失后重复发布。公开结果只包含终局事实，不包含原始投票和隐藏发言。
返回 `winner`、`win_reason`、`words`、每个座位的身份与词、每轮的发言与投票流向，
以及主持稿应原样使用的两行 `finale_header`。

公布答案是不可撤销的，所以这里额外上了一道闸：真相已经公布过还想再公布，多半是认错了
局（在新会话里读到了上一局的状态）。看到 `ALREADY_REVEALED` 就核对 `--session`，
终局稿已经发过就别再发一遍。

### `publish-result`

```bash
uc publish-result --session S
```

仅重试由 `reveal` 已生成的公开结果发布，不重新判胜、不重复主持稿、不关闭会话。
暂存后发生可核实的非取消类失败，仍可核对并补发。尚未揭晓时，`reveal` 和
`publish-result` 在发布前、实际上传前、确认上传或复用文件后都会核验投票运行。
若最后一次核验发现取消，已发出的文件无法撤回。脚本保留已确认的文件 ID，返回
`RECOVERY_STOPPED`，不报告成功、不返回主持稿。暂时无法查询也会停止本次操作，
但不写永久停止标记。恢复后重新核验，可复用已确认的文件。
已有结果内容必须一致；冲突或无法验证时失败，不覆盖。旧局没有结果快照时拒绝发布，
由副屏的旧播报兼容逻辑展示。

### `finish`

```bash
uc finish --session S
```

在 `FINISHED` 且已执行 `reveal` 后关闭 BCS 会话，成功返回 `completed=true`。
脚本统一准备 CLI 环境，认证仍由 CLI 自动发现。失败如实报告；维护者修复后可只重试
此命令，服务端接受重复关闭。已确认揭晓和文件 ID 时，重试关闭不再查询投票运行或上传文件，
也不会再次公布答案或修改本地 reveal 记录。

### `parse-vote`

```bash
uc parse-vote --session S --voter 1 --text "我投4号"
```

单独解析一句投票，调试和兜底用。正常流程里不需要——`votes-set` 内部用的就是同一套解析。

## 状态文件

路径是 `$BOT_DATA_DIR/undercover-game/<session_id>.json`，一个 session 一局。
渲染出来的 YAML 和输入放在 `$BOT_DATA_DIR/undercover-game/work/<session_id>/`。

**永远不要手工编辑状态文件，也不要用 `cat` 把它贴出来** —— 里面有全部答案。需要什么信息就调对应命令。
