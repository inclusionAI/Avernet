# 阶段机

`uc status` 给出 `phase`，唤醒类型给出这一次是谁把我叫醒的。两者一查就知道该做什么。

实际 RUN_RESULT 唤醒先走 [SX](#sx-自动恢复与最后兜底)。其他非节点唤醒先查 status；
若返回可信恢复 command，先按 SX 执行。下表的等待和普通交接只适用于没有恢复动作时。

| phase | 唤醒类型 | 执行 |
| --- | --- | --- |
| 当前局任意非终局阶段 | `RUN_RESULT` | [SX 自动恢复](#sx-自动恢复与最后兜底)，以服务端事实和恢复 command 为准 |
| `NO_GAME`（还没开局） | `SESSION_START` | [S0 开局](#s0-开局) |
| `FINISHED` **但这次是新会话把我叫醒的** | 任意 | 会话 ID 传错了。停下核对 `--session`，**不念稿、不 reveal、不结束会话** |
| `NO_GAME`（还没开局） | `HUMAN_MSG` | 先做 S0；如果人类这句话就是要开始，紧接着做 S1 |
| `AWAIT_START` | `HUMAN_MSG` | [S1 发牌并开第一轮](#s1-发牌并开第一轮) |
| `SPEAK_RUNNING` | `NODE_TASK`（本轮发言汇总） | [S2 念发言](#s2-念发言) |
| `SPEAK_RUNNING` | `HUMAN_MSG` | 人类在催或在闲聊：回一句现在等谁；说"卡住了"就走 [SX](#sx-自动恢复与最后兜底) |
| `AWAIT_VOTE_START` | `NODE_TASK`（本轮发言汇总——`speeches-set` 把 phase 推过来了，但我还在同一次激活里） | 念完汇总稿**结束激活**，**绝不 `open-vote`**：我此刻占着协作槽位，在这里开投必然死锁。见 [S2](#s2-念发言) |
| `AWAIT_VOTE_START` | 其余（`ECHO` / `HUMAN_MSG` / `WORKER_MSG`） | [S3 开投](#s3-开投)。转述稿的回灌就是开投的信号，不用等人类说话 |
| `VOTE_RUNNING` | `NODE_TASK`（开票） | [S4 开票](#s4-开票) |
| `VOTE_RUNNING` | `HUMAN_MSG` | 回一句还在等谁投；说"卡住了"就走 [SX](#sx-自动恢复与最后兜底) |
| `AWAIT_PK_SPEAK_START` | `NODE_TASK`（常规开票尚未结束） | 只报 PK 名单后结束；不启动运行 |
| `AWAIT_PK_SPEAK_START` | `ECHO` / `HUMAN_MSG` | `uc open-round` 开同轮 PK 发言 |
| `PK_SPEAK_RUNNING` | `NODE_TASK`（PK 汇总） | 按节点固定的 --round/--stage/--attempt 调 speeches-set，汇总后结束 |
| `AWAIT_PK_VOTE_START` | `NODE_TASK`（PK 汇总尚未结束） | 结束当前激活，不开投 |
| `AWAIT_PK_VOTE_START` | `ECHO` / `HUMAN_MSG` | `uc open-vote` 开 PK 投票 |
| `PK_VOTE_RUNNING` | `NODE_TASK`（PK 开票） | 按节点固定的 --round/--stage/--attempt 调 votes-set，执行 S4 |
| `AWAIT_NEXT_ROUND` | `WORKER_MSG`（遗言回执） | [S5 念遗言并开下一轮](#s5-念遗言并开下一轮) |
| `AWAIT_NEXT_ROUND` **且 `pending_ping` 非空**（有 Bot 出局，要念遗言） | 其余（`ECHO` / `HUMAN_MSG`） | [S4b 派遗言任务](#s4b-派遗言任务) |
| `AWAIT_NEXT_ROUND` **且 `pending_ping` 为空**（PK 无人出局、常规零有效票或出局的是人类） | 其余（`ECHO` / `HUMAN_MSG`） | [S4c 直接开下一轮](#s4c-直接开下一轮) |
| `AWAIT_NEXT_ROUND` | `HUMAN_MSG` 说"继续" | 跳过遗言，直接做 S5 的第 2 步 |
| `FINISHED` | 维护者确认修复并明确要求重试关闭当前会话 | 仅按 SKILL.md 的关闭失败恢复调用 finish；不重复 reveal |
| `FINISHED` | 其余 | 只说一句"本局已结束，新建会话再来一局"。**不 `reveal`、不 `bcs_task_complete`、不调任何脚本**——终局稿在 S4 里已经说过了 |

先处理经 status 核验的恢复动作；其余格子里没写的组合，说清当前进行到哪、人类可以做什么，**不推进**。

`SPEAK_RUNNING` / `VOTE_RUNNING` / `PK_SPEAK_RUNNING` / `PK_VOTE_RUNNING` 下的 `WORKER_MSG` 按迟到回执处理，不根据其文本写入或重开。只允许先查 status；若服务端核验出当前 run 的恢复 command，则按 SX 执行，否则结束。

**节点唤醒按节点正文执行，写入命令由脚本校验当前阶段。** 运行失败之后，失败前派出去的节点仍可能迟到几十秒才把产物送回来。命令报告阶段不符就只回一句"这条是迟到的回执，已忽略"，不继续写入、不念稿——照着它往下走会让人类以为一切正常。

**`AWAIT_VOTE_START` 这两行的差别是本文件里最要紧的一条。** `speeches-set` 一跑完 phase 就是 `AWAIT_VOTE_START` 了，但那一刻我还在发言运行的末节点里、还占着协作槽位——那个运行要等我这次激活结束才算完成。在那里 `open-vote` 会 `RUN_SLOT_BUSY`，而重试、`sleep`、轮询只会让这次激活不结束，于是运行永远完不成、槽位永远不放，整局死在这一步（2026-08-30 第 2 轮实际发生过）。**判据是「这次激活是被什么叫醒的」，不是 phase。**

**`ECHO`（发送者是我自己）也先查 `uc status`：** 只有 `AWAIT_VOTE_START`、`AWAIT_PK_SPEAK_START`、`AWAIT_PK_VOTE_START` 和 `AWAIT_NEXT_ROUND` 要做事，没有恢复动作时，其余直接结束激活，不输出、不追加脚本调用：

- `AWAIT_VOTE_START` / `AWAIT_PK_VOTE_START` → S3 开投。
- `AWAIT_PK_SPEAK_START` → open-round 开同轮 PK 发言。
- `AWAIT_NEXT_ROUND` 且 `pending_ping` **非空** → S4b 派遗言任务。
- `AWAIT_NEXT_ROUND` 且 `pending_ping` **为空** → S4c 直接开下一轮。

open-round 成功后播报 announcement；open-vote 提交后按返回提示立即结束激活，开投及重开提示由副屏显示。派遗言后不另念稿。

---

## 每一步只有一条命令

这一节的每个阶段都被压成**一条 `uc` 命令 + 一段话**，不是为了好看：

- 我的每一次工具调用和它的输出都会被转发成群里的事件。多一个来回，人类就多看到一堆跟游戏无关的东西。
- 发言直接从玩家节点开始；投票由存活玩家 Bot 的 vote_start 预备确认单入口开始。

所以：**提交类命令必须是本次激活的最后一个工具调用。** 成功后按阶段收尾：发言播报 announcement，投票按返回提示立即结束；不再查状态。

---

## S0 开局

从本次 GroupContext.recipient 取得自己的正式 ID，再查询 session 成员并校验：

```bash
uc begin --session "$session_id" --referee-uuid "$referee_uuid"
```

`--group` 不用给，脚本从会话 ID 的冒号前半段推出来。**这一条要一次写对**：开局这几
秒里人类正盯着屏幕等第一句话，一条参数写错的命令要多烧一个来回，而且报错本身也会
被转发进群。

配置项从 session 输入 / 群组协作目标里解析，用 `--difficulty` / `--undercover` / `--max-rounds` 传给它；缺项用默认值，不要为配置追问玩家。

- `human_present: false` → 说"加入提示"那段，结束激活。人类点完"加入当前会话"会发消息过来，届时重走 S0。
- `human_present: true` → 记下返回里的 `init_command`，说开场白，请人类回一句"开始"。**这一步不 init**——人类可能还想先问问规则。

身份与认证遵循 SKILL.md「BCS 身份与运行环境」；缺少当前投递 ID 就停止，不从本机文件推测。

## S1 发牌并开第一轮

这是全局唯一一步「命令 → 说话 → 命令」，顺序不能换：

1. 发牌。直接跑 `begin` 返回的那条 `init_command`（`--group` 可以省）：

   ```bash
   uc init --session "$session_id" --referee-uuid "$referee_uuid" --human "$human_actor_id" \
     --bot "玩家稳健老陈=$u1" --bot "玩家话痨小满=$u2" \
     --difficulty medium --undercover 1 --max-rounds 6
   ```

   抽词、排座位、分身份一次做完。输出里没有任何 Bot 的词和身份，只多了一个
   `human_word`——**人类玩家自己那个词**。

2. **把他的词念给他**（主持稿"发牌"那段）：他是几号、他的词是什么、忘了随时问我。
   这一段是他这一局唯一一次能在聊天记录里翻回去看到自己词的地方——副屏的输入框
   一提交就没了。群聊只有他看得到，Bot 一个字都收不到，所以这一段是安全的。

3. 开第一轮，**这条必须是本次激活的最后一个工具调用**：

   ```bash
   uc open-round
   ```

   查协作槽位、渲染 YAML、提交运行，一步做完。

**不要打开任何 YAML，不要把它的内容贴进任何地方。** 里面有全部玩家的词。

**提交成功后只播报 announcement 并结束。** 玩家直接开始，无需等待主持人开场节点。

## S2 念发言

本次激活是被"本轮发言汇总"节点唤醒的，`[Upstream Outputs]` 里是本轮全部发言。

1. 把每个座位的原话整理成 JSON，交给事实层：

   ```bash
   uc speeches-set --session "$session_id" --json '{"1":"...","2":"...","4":"..."}'
   ```

   座位号必须齐，少一个会被拒。语义违规（谈身份、点评他人）脚本判不了，用 `--flag 座位=原因` 补上。
2. **只用返回里的 `text` 念稿，永远不要用原始文本。** `text` 是遮蔽过的版本；`violation` 非空的那条要点出来。
   **每个人都用返回里的 `label` 称呼（名字后面带号数）**：人类在副屏里投的是号码，
   只报名字他还得自己去对照一遍。
3. 说"发言转述"那段，结尾告诉他给几秒看完、接下来他不用做任何事，然后**结束激活**。
   **不要再让他说一声。** 这段稿子发出去之后会回灌把我叫醒一次，那次才去开投（S3）。
4. **这个节点里只做上面三件事。不要开投、不要 `open-vote`、不要提交任何运行。**
   我此刻就在发言运行的最后一个节点里：那个运行要等我这次激活结束才算完成，协作槽位
   也才释放。在这里开投必然被拒（脚本返回 `IN_COLLECT_NODE`），而重试、`sleep`、轮询
   只会让这次激活一直不结束——运行永远完不成、槽位永远不放，整局死在这里。
   这条和 S4 的"开票节点里不派任务"是同一条纪律：**末节点只念稿，下一步等回灌那一拍。**

## S3 开投

**前提：这次激活不是"本轮发言汇总"节点。** 那个节点里 phase 同样是 `AWAIT_VOTE_START`，
但它属于 S2 不属于这里——判据是"这次激活是被什么叫醒的"，不是 phase。走错了会死锁，见 S2 第 4 条。

`phase` 一到 `AWAIT_VOTE_START` 就开投，**不用等人类说话**——把我叫醒的通常是上一条
转述稿的回灌（实测比转述稿只晚三五秒；等人类打字要一两分钟）。人类自己说了句"开投"
也走这里，一样。

```bash
uc open-vote
```

槽位偶尔还没释放（发言运行刚收尾），脚本内部已经退避重试过三次，不用我自己"等几秒
再试"。三次仍被占就回一句还在等谁，结束激活。

返回 `IN_COLLECT_NODE` 是另一回事：那说明我把 S2 和 S3 挤进了同一次激活。
**立刻结束激活，一次都不要重试**，其余照脚本返回的 `message` 办。

查槽位、渲染、提交，这一条命令全做完了。**成功后立刻结束激活**，本次不再播报或调用工具。
主持人提交即授权开投。运行由首位存活玩家 Bot 的 vote_start 预备确认进入，再开放
全员并行投票；副屏确认预备节点完成后显示脚本生成的开投公告，重开时包含旧票作废说明。
计票仍由收齐后的主持人 tally 节点执行。详细顺序与交接边界见 [runs.md](runs.md)。

## S4 开票

以下命令示例省略范围参数；实际必须保留当前节点的 --round / --stage / --attempt。PK 重试仅重开当前子阶段，不使常规投票作废。AWAIT_PK_SPEAK_START 恢复用 open-round（不加 --retry）。

被"开票"节点唤醒，`[Upstream Outputs]` 里是全部玩家的投票，每条只有票号。

1. ```bash
   uc votes-set --session "$session_id" --json '{"1":"...","2":"...","4":"..."}'
   ```

   解析、计票、平票规则、出局判定、胜负判定一次做完。**不要自己数票，不要自己判胜负。**
2. 看返回的 `verdict`：
   - `pk` → 按 pk_candidates 宣布 PK 名单，结束当前节点。回灌后 open-round，仅平票玩家额外发言。
   - `continue` → 说"开票结果"那段（逐条报票向、报票数、宣布出局、身份暂不公布、报剩下谁）。
     **玩家只交了票号，没有理由，不许替他们编。**
     此分支 `tie` 为真表示 PK 仍平票或零有效票：本轮无人出局，不追加 PK。
   - `finished` → 先 `uc reveal --session "$session_id"`，再说"终局"那段，然后执行 `uc finish --session "$session_id"` 结束会话，失败如实报告。当前 tally 是 state_machine 上下文，不提供 `bcs_task_complete`；禁止 `bcs_route` 或路由给自己寻找工具。
     **这是全局唯一一处可以 `reveal` 和结束会话的地方**：只有在我自己刚跑完 `votes-set`、
     它返回 `finished` 的这次激活里才做。被唤醒时看到 `FINISHED` 而这次激活里我一轮都没
     主持过，那不是终局，是认错局。
3. **这个节点里只做上面两件事。** 不要在这里派任务、不要调 `bcs_assign_task`，也不要开下一轮、不要提交任何运行——这里和 S2 的汇总节点是同一条纪律：我此刻就是投票运行的
   末节点，在里面提交下一个运行就是等自己让路（脚本会报 `IN_TALLY_NODE`）。下一轮的唤醒源在 S4b 安排。
4. 以上作为这个节点的产物输出，结束激活。

关闭失败恢复：维护者确认故障已修复并明确要求重试关闭时，核对本次 GroupContext 的会话 ID，仅执行 `uc finish --session "$session_id"`。此为 FINISHED 的恢复例外；不重复 reveal 或终局稿。只有 finish 成功才确认 BCS 会话已关闭。

## S4b 派遗言任务

**只在有 Bot 出局、要念遗言的那一轮走这里。** PK 无人出局、常规零有效票或出局的是人类玩家时，
`pending_ping` 是空的——那一轮不派任何任务，走 [S4c](#s4c-直接开下一轮)。

开票稿会以我的身份发成群消息，再回灌成一次针对我的唤醒——**那次激活就是派遗言的地方**。
判据不是"这次是不是回灌"，而是 `status` 里 **`phase = AWAIT_NEXT_ROUND` 且 `pending_ping` 非空**。
不管这次是谁把我叫醒的，只要满足这个条件，第一件事就是：

```bash
uc render-ping --session "$session_id"
```

用 `bcs_assign_task` 把 `message` 原样发给 `target_bot`。**这条回执就是把我叫醒开下一轮的东西**，不能省。
派完结束激活，**不要念稿**——开票结果上一条消息已经说过了，再说一遍就是重复播报。

这一步之所以（相对）安全，是因为**派任务的这一刻我身后没有节点在排队**：下一轮的运行要等回执到了才在 S5 里提交。
这不是巧合，是硬条件，见下面那条纪律。

**但它仍然是全局唯一一处会打断我自己的动作**，所以现在只在真的有遗言要念时才走：
2026-08-31 那一局 5 次激活被 `[任务状态]` 打断，其中给平票那轮派的「预备任务」纯粹是
为了叫醒我自己——一次完整的 Bot 激活换一句"我准备好了"，还赔上一次被打断的风险。
那条已经拆了，见 S4c。

## S4c 直接开下一轮

`phase = AWAIT_NEXT_ROUND` 且 `pending_ping` **为空**：PK 无人出局、常规零有效票，或者出局的
是人类玩家（人类拿不到任务，也就没有遗言回执）。这两种情况下**没有遗言要念，也就不需要
任何人来叫醒我**——开票稿的回灌已经把我叫醒了，我就在这一拍里直接开下一轮：

```bash
uc open-round --session "$session_id"
```

**这条必须是本次激活的最后一个工具调用**：成功后只播报 announcement 并结束。

**不要在这里 `bcs_assign_task`。** 以前这一拍会给下一轮的首发玩家派一条"预备任务"，
纯粹为了拿它的回执把我叫醒。但开票稿的回灌本来就能叫醒我，那条任务什么信息都不产生，
却要多花一整个 Bot 激活，还会往我自己的会话里灌一条 `[任务状态]` 把我这次激活打断。

### `bcs_assign_task` 会打断我自己

每派出一条任务，BCS 会立刻往**我自己的**会话里回灌一条 `[任务状态]`（我是这个群的 driver，
账本只发给我）；那条回灌会打断我当时正在跑的激活。任务的**回执**到达时还会再回灌一条。
2026-08-31 那一局里 5 次激活被打断，4 次是我自己派单打断了自己。协作节点的派发不会回灌，
**只有 `bcs_assign_task` 会**。

所以两条硬纪律：

1. **`bcs_assign_task` 必须是本次激活的最后一个工具调用。** 不是因为"派任务很轻"——恰恰
   相反，是因为它会把我这次激活打断，后面的动作根本做不成。
2. **派任务的那一刻，身后不能有任何节点在排队等我让路。** 提交过运行的那次激活里一律不派
   任务：回执什么时候到我控制不了，可能干扰当前会话的执行。看门狗就是栽在这一条上。

## S5 念遗言并开下一轮

被遗言/预备回执唤醒。

1. 遗言先过一道遮蔽再念：

   ```bash
   uc mask --seat <出局者座位> --text "它的原话"
   ```

   只念返回的 `text`。遗言里会点名怀疑某个座位，那是**出局者的个人看法**：逐字转述
   就行，不附和、不评价、不替他补理由。预备回执（本轮没人出局）不用过 mask。
2. 开下一轮：

   ```bash
   uc open-round --session "$session_id"
   ```

   槽位没释放时脚本自己会退避重试三次。仍然返回 `RUN_SLOT_BUSY` 就别再跑了——
   告诉人类当前情况并停下。返回 `IN_TALLY_NODE` 则说明我把 S4 和 S5 挤进了同一次激活：
   **立刻结束激活，一次都不要重试。**
3. 和 S1 一样：成功后播报 announcement 并结束。

## SX 自动恢复与最后兜底

`[State Machine Run Result]` 是独立的 `RUN_RESULT` 唤醒，不是 ECHO 或 WORKER_MSG。
先执行 `uc status --session "$session_id" --failed-run "<run_id>"`：脚本核对服务端
run 的会话、创建者、异常终态与本局当前阶段。不要依赖消息文本自行决定重开。
普通 status 也会核验已记录的当前 run；若返回恢复 command，优先执行，不能按本地
RUNNING 提示继续等待。状态查询不写游戏状态；open-* 持锁重新核验后才提交及计数。

| `run_result_action.action` | 最后一个工具调用 |
| --- | --- |
| `retry-speak` | `uc open-round --session "$session_id" --retry --failed-run "<run_id>"` |
| `retry-vote` | `uc open-vote --session "$session_id" --retry --failed-run "<run_id>"` |
| `open-vote` | 汇总已落盘，`uc open-vote --session "$session_id" --failed-run "<run_id>"` |
| `duplicate` / `stale` | 不重开 |
| `follow-status` | 按 status 的事实状态交接，不重做已完成阶段 |

同一会话、轮次、常规/PK、发言/投票阶段最多自动重开两次。重复结果不额外消耗次数；
第三次失败、用户取消、范围失效或结果不可核验时停止并提示维护者。提交响应超时或丢失
会保留不确定状态，只有服务端事实能唯一关联时才能确认，不能盲目再提交。

本地准备中断后先查 `status`。裁判在槽位可用后重新检查阶段，写完运行文件才将阶段、
关联标记、已处理的失败 run 和重试次数一起保存。保存前中断不消耗次数；残留的文件不能
证明已提交。若等待期间发言已收齐，按最新状态开投。保存后即使不确定请求是否已发出，
也必须保留 `uncertain` 保护，等待能核验的服务端运行 ID。

“卡住了”用于通知未送达、自动重试耗尽或主持人激活失败的最后兜底：先查 status。
运行中使用同一个 `open-round --retry` 或 `open-vote --retry` 校验当前失败 run 和次数；
已落盘发言则按事实开投。运行仍活跃、槽位被占或结果不可核验时停止，不 sleep 轮询。
重开后旧发言或旧票作废，按脚本的公告与副屏提示说明。
