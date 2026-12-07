# 用 default profile 边承载 Bot 单向授权：风险与改造方案（设计 Spec，草案）

> 状态：讨论稿修订 3（2026-12-06），已合入反馈中明确的结论；其余产品选项见 §8，REST 独立讨论见 §9。只有设计，不含业务代码或数据修复执行。
> 原调研基线：`dev=04de135aa`。2026-12-06 在 `dev=bfe4c494292d1d19bfd8c89a01e2174606eb4728` 复核了主要关系 store、Connect、好友、A2A、群和 Session 模块，相关路径未变；不是全仓或生产验收。
> 本文是 [`../2026-12-02-agent-invoke-edge/spec.md`](../2026-12-02-agent-invoke-edge/spec.md) 的当前备选讨论方向；内部承载仍待定（Q-1），不得将两份互斥方案同时交给实现。外部接口中已确认的鉴权、环境、revoke 和不暴露 edge_id 等要求继续保留（§9）。
> 配套文件：[`research.md`](research.md)（调用点）、[`data-audit.sql`](data-audit.sql)（只读审计 SQL，2026-12-07 已按反馈修正，仅在 MariaDB 构造数据上重跑）、[`feedback.md`](feedback.md)（反馈、合入状态及原作者回复）。SQL 状态见 §5.1。

## 0. 结论

可以做，但有两个前提，缺一不可：

1. **"好友"不再是独立实体，而是派生状态**：好友 ⇔ 两个方向的 default 边都有效（Human→Bot 只需一条）。`bcs_friendships`、`bcs_actor_relations` 降为展示镜像，最终不再参与任何判断。
2. **开放低层单向 API 之前**，必须先把所有"任一方向有边就放行"或读无方向旧表的门禁和列表改成按方向严格判定（§4），并把存量数据治理完（§5）。顺序反过来，单向边会被宽松谓词当成好友（R-3）。

代价：

- 同一行既是"单向授权"，又是"好友的一半"，两者生命周期耦合（R-1）。
- 约 20 个入口要改，其中会改变结果的门禁有 14 个。
- 需要清理存量数据。
- 低层 API 开放后，回滚不再对称（R-8）。

与 2026-12-02 spec 的冲突：采纳本方案，就推翻了该 spec 的 R1（单向授权与好友各自建立、各自撤销）、R2（授权内容固定，不跟随 default 修订）和 R8（本期不改建群和 Session）。

## 1. 输入（本次给定）

| # | 输入 |
|---|---|
| I-1 | 分两层 API。低层建单向关系（单向 default profile 边）；"加好友"是高层 API，建双向关系，要求事务保证。 |
| I-2 | 运行时各类门禁都必须严格判断"目标方向的单边是否存在"，不能沿用 is_friend 一类"任一方向有边就放行"。要逐个列出不严谨的位置，并排查存量数据里被宽松判断掩盖的脏数据。 |
| I-3 | 建群约束：自由聊天群，manager（driver）与其他 bot 都要有双向关系，现有其他条件保留；manager-worker 群，manager 与 bot 之间有固定方向的单边即可；状态机群，有状态机关系的两端是否需要单边，待定。 |

## 2. 风险清单

| ID | 风险 | 触发与证据 | 后果 | 对策 |
|---|---|---|---|---|
| R-1 | 单向授权与好友共用关系事实，没有独立来源生命周期 | 先授权 A→B、再加好友、再删好友，两方向均被撤销；L1 撤销任一方向也会使 Both 变成单向 | 必须明确这是模型语义，不承诺恢复加好友前的单向授权 | §3.3 允许 L1 组成/拆开 Both，不设置好友对 409 守卫 |
| R-2 | 旧表 `bcs_friendships` 没有方向（`normalize_pair`，friend-store lib.rs:745），而 A2A、建群、v1 群和 Session 仍通过 `FriendCore::are_friends` 读它（组合根 server_infrastructure.rs:324-332 注明 friend_svc 读旧表） | 单向边如果不镜像，这些入口看不到它；如果镜像，就变成了双向 | 单向授权要么不生效，要么被放大成双向 | §4：门禁全部改读 `edge_grants`；单向边不写镜像 |
| R-3 | 现有谓词按任一方向判定：`has_friend_edge`（edge_grants.rs:134）、`list_friends`（:155，两个方向取并集）、`list_friends_paginated`（UNION，mapping.rs:427-438）| 一条单向边 A→B 就会让双方互相显示为好友；Connect 判为"已是好友"直接返回（lifecycle.rs:56）；协作候选池也会放入对方（control_plane.rs:194/200）| 显示、幂等判断和候选池都出错 | §4.2，L-1 到 L-4 |
| R-4 | 两条边不是原子写入：Connect 分两次调用 `insert_grant`（connect.rs:683/707）；旧 `FriendCore::add_friendship` 先写旧表，同步 edge 失败只打 warn（friend_core.rs:108 起）；`revoke_friend` 逐条撤（lifecycle.rs:563/583）| 中途失败就留下半边 | 门禁严格化之后，半边会表现为单方向不通 | §3.2 事务；用 DA-1 审计 |
| R-5 | 门禁换读源会在两个方向上改变结果 | 只在 `bcs_friendships` 里有的对：原来通，之后不通（收紧）。只在 `edge_grants` 里双向都有的对：原来 A2A 不通，之后通了（放宽）| 静默改变行为 | §5 审计，§6 影子比对 |
| R-6 | `/admission` 用的 `is_authorized`（edge_grants.rs:126）会放行任意 approved 的 profile 或 rules 边，包括引用旧 default 的、非 default profile 的边；而且无论命中哪条边，都返回 B 的 default 引用（admission.rs:154）| 改成严格的有向 default 边之后 | admission 会收紧 | DA-4 审计后决定（Q-10）|
| R-7 | 单向授权引用与好友相同的 default，初始模板为 wildcard allow | 单向能力没有独立模板；内容修订及 default 换 ID 的影响尚需明确 | 不再承诺 12-02 的固定独立模板语义 | 区分关系准入与规则消费后确认（Q-4）|
| R-8 | 回滚不对称 | 低层 API 开放后，再切回宽松读法，单向边会被"任一方向"谓词当成好友 | 放宽授权 | §6.3 |
| R-9 | 新建群约束不追溯存量群；群内派发只看成员资格（native_task 和 coordination 没有关系判断）| 已有群可能不满足新规则 | 存量群里的旧关系继续生效 | 只约束新建群和加人；存量群用 DA-12 报告 |
| R-10 | 撤销单边不追溯既有群成员和进行中的 run | 撤销 manager→worker 后，既有群仍可能派发任务 | 必须明示 revoke 不是终止所有既有协作 | 不追溯已确认；旧群新建会话是否复检仍待定（Q-9）|
| R-11 | L1 管理权限不得扩大到跨 Provider | 授权由同一 Provider 为其所属两个 Bot 直接建立，不走好友审批 | 跨 Provider 必须报错且无关系写入 | 直接生效已确认（Q-12），未来跨 Provider 另议 |
| R-12 | 现有谓词出错时吞掉错误：`FriendCore::are_friends` 出错返回 false（friend_core.rs:75），`has_friend_edge` 和 `list_friends` 出错时返回 false 或空 | DB 故障会被当成"没有关系" | 拒绝了请求，但看不出是 DB 故障 | 新谓词返回 `ServiceResult`，DB 错误报 5xx |
| R-13 | Human→Bot 本来就只有一条边（D12），Human"加好友"其实就是单向授权 | — | — | 高层 API 对 Human 保持一条边，不新增 Bot→Human |

## 3. 模型与 API 分层

### 3.1 关系模型（不改表结构）

- **有向 default 边** `E(A→B)`：`edge_grants` 中满足以下条件的一行：
  - `grant_kind='permission_profile'`；
  - `grant_ref_id` 等于 B 当前 active default（`permission_profiles.is_default=1 AND status='active'`，`bot_id=B`，`env` 相同）；
  - `status='approved'`，`originator_policy_type='any'`。
- **好友**：Bot↔Bot 为 `E(A→B) ∧ E(B→A)`；Human h 与 Bot b 为 `E(h→b)`。
- **可达**：`can_reach(x→y)`，定义见 §4.1。
- 引用旧 default、非 default profile 的边和 rules 边，都不算 `E`；但“不算 E”不等于脏数据。是否保留其既有放行语义，结合 DA-4 的数据与消费者盘点作产品决定（Q-10）。
- 同一 default ID 的内容/revision 修订，与替换成新 default ID 是两个问题：前者的能力消费范围需明确，不能声称所有入口已求值 rules；后者会使旧引用不再满足 E，不得由普通 grant 自动重指修复（Q-4）。
- 规范边的完整形状（包括 rules/policy_data 的 NULL 约束）需在技术定稿时与审计、读取、条件写入保持一致；非法旧记录显式失败，普通管理操作不负责修复。

### 3.2 API 分层

**L0：存储端口**（扩展 `EdgeGrantRepoPort`，store 实现放在 `bcs-edge-permission-store`）

| 方法 | 语义 | 实现要点 |
|---|---|---|
| `has_directed_edge(from,to,env) -> ServiceResult<bool>` | 判断 `E(from→to)` | 一条 SQL，JOIN active default（与 `find_human_friend_bots` 同形，edge_grants.rs:274），沿用 MySQL 二进制精确比较 |
| `directed_targets(from, to_ids, env)` / `directed_sources(from_ids, to, env)` | 批量判断 | 每批最多 100 个，建群时避免 N+1 |
| `pair_state(a,b,env) -> ServiceResult<PairState>` | `None / AtoB / BtoA / Both` | 一条 SQL 返回两个方向 |
| `grant_directed(from,to,env) -> EdgeOutcome` | 新建或恢复单边 | 条件写入，结果为 `Created / Reactivated / Unchanged` |
| `revoke_directed(from,to,env) -> EdgeOutcome` | 撤销单边 | `UPDATE … SET status='revoked' WHERE … AND status='approved'`，结果为 `Revoked / Unchanged / Absent` |
| `establish_pair(a,b,env)` | 原子补齐双向，失败保留原关系状态 | 事务内完成必要关系写入；default 引用有效性、非法旧记录保护与请求状态的一致性须在技术方案中落实，不能仅以两条 upsert 宣称完成 |
| `dissolve_pair(a,b,env)` | 只对 Both 原子解除双向 | Both 前提与两方向条件变更处于同一事务一致性边界，不用事务外读取作为唯一守卫 |
| `list_outbound / list_inbound / list_friends`（分页）| 授权出度 / 授权入度 / 双向（不等于最终可调用） | 只读 `edge_grants` 与 `permission_profiles` |

**L1：低层应用 API**（新增，最后开放，见 §6）

- `grant / revoke / get` 单向关系 A→B。
- grant/revoke/get 沿用既有确认：请求 Provider == provider(A) == provider(B)，在实际操作环境内检查有效性。不新增 owner/manager 或“任意环境管理者”代替 Provider 的例外（Q-2）。
- 关系真相写入 edge_grants；L1 可能改变派生好友状态，旧镜像是否同步或退出需按 §6 处理，不能以“不写镜像”为由容忍仍被使用的授权/列表结论过期。
- 允许组成或拆开 Both，不加好友对 409 守卫（§3.3）。

**L2：高层应用 API**（改造现有 Connect）

- 加好友：沿用现有 Connect 请求和审批（包括 auto-accept）。审批通过后改为一次 `establish_pair` 写入：Bot↔Bot 写两条，Human→Bot 写一条。如果已有一个方向，就补齐另一个方向。
- 幂等判断改为"`pair_state == Both` 时直接返回 Approved"（Human 为 `E(h→b)`）；不再用 `has_friend_edge`（lifecycle.rs:56）。
- 删好友：只在 `Both` 时执行 `dissolve_pair`。处于单向状态时返回 `not_friends`，不动单向边。
- 镜像：在所有授权/可见性消费者退出旧读源后，镜像可作为提交后的派生投影；Bot 好友投影对应 Both，Human 保持单方向例外。L1/L2 都可能改变投影，写回乱序与失败需有复核方式，不能让旧投影重新决定授权。
- 旧 `/friends` 写路径（W-3 到 W-5）：要么改为委托 L2，要么冻结写入（Q-11）。两套写入并存，是产生半边的主要来源之一。

### 3.3 Pair 状态机（已确认：L1 真正管理单边）

| 当前状态 | L1 grant A→B | L1 revoke A→B | L2 加好友（审批通过）| L2 删好友 |
|---|---|---|---|---|
| None | AtoB | Absent，无变化 | Both | not_friends，无变化 |
| AtoB | Unchanged | None | Both，补 B→A | not_friends，无变化 |
| BtoA | Both | Absent，无变化 | Both，补 A→B | not_friends，无变化 |
| Both | Unchanged | BtoA | Unchanged | None |

- 不使用 `would_form_friendship` 或 `relation_is_friendship` 阻止 L1；派生好友发生变化不是操作错误。
- L2 失败回滚本次操作的写入，不丢失操作前已有关系。无并发时 None/AtoB/BtoA 分别保持原状态；有并发时不回滚其它请求的合法变更。
- 合法单向是正常状态。L2 提交后再执行 L1 revoke 得到单向，并不违反 L2 的事务原子性；不得再要求开放 L1 后“所有半边增量为零”。
- L1/L2 并发必须能解释为合法的先后执行顺序。不得用定期修复掩盖一次高层事务的部分提交；锁顺序、隔离级别和重试策略交由内部方案定稿。
- 已确认单边管理三个请求的响应均只描述路径指定的 from→to：PUT/POST revoke 返回该方向 status/outcome，GET 返回该方向状态。不附带反向边、is_friend、PairState 或 friendship_changed；派生好友变化仅在语义说明中解释。不得把后来查询到的并发变化归因于本请求，不为响应补查内部 ID。

### 3.4 业务事务边界（本轮补充，待内部方案落实）

现有 `approve` 在建边后分别回填请求、决定正向请求及反向请求（`connect/lifecycle.rs:318-362`）；请求 store 的 `decide` 只按 request_id/env 更新（`requests.rs:337-366`）。只把两条边包入事务还不能保证整个批准操作一致。

- 审批请求合法终态迁移、两方向授权变更及必须一致的请求关联，须有明确的原子边界。补齐自动审批与手动审批两个路径；批准与拒绝/取消并发时不能重复获胜。
- 历史 approved 请求不是当前有效授权凭据，重试不能恢复之后主动撤销的边；投影重试也不能越过当前关系状态。
- `dissolve_pair` 的 Both 前提必须在同一事务一致性边界内成立；失败不撤掉原本合法的单向授权。
- Profile 的前置准备不等于授权提交；如创建空闲 default 可独立发生，要显式说明，不能混称整个业务“完全无写入”。
- 日志、通知、外部同步放在提交后，失败不回滚已成功的授权事务。内部仍需在现有 DbPlugin 能力下论证实现，不新增通用事件平台。

## 4. 运行时门禁规则

### 4.1 分层谓词与拒绝优先

- `has_directed_edge(x,y,env)`：只判断 E(x→y)。
- `has_mutual_edges(a,b,env)`：Bot 要求 E(a→b) 与 E(b→a)；Human 好友例外单独处理，不制造 Bot→Human 边。
- `can_reach(x,y,env,scope)`：某个入口的完整协作政策，不等同于“有边”或“好友”。

每个入口先执行原有必要条件和禁止条件（目标存在、该入口的 hidden 规则、Provider 协作上界等），然后才判断明确保留的 public/同主/Human 管控例外，或要求的有向关系。`collaboration_owner` 可能返回拒绝或依赖错误，不可当作 false 后继续尝试其它放行条件；不以自调用/public 提前返回绕过既有上界。

方向性是确定要求：关系分支不能用反向边代替正向边；双向好友不能用两方向并集。各入口是否保留免边例外应列成矩阵确认（Q-5），不能从 `can_reach` 的名字隐含推出。错误继续传播，不降级为 false；入口拒绝形态保持其契约。

下表中的 `can_reach` 必须按此处定义解释，不能实现成无条件 OR。关系/可见性列表改用相应方向或 mutual 谓词；原有 Human 特例、组织边界仍逐入口核对。

### 4.2 逐入口改造

完整证据见 research.md §1。下表中的 G-n 是会改变放行结果的门禁，L-n 是列表和标记，W-n 是写路径。

| ID | 入口 | 现在的判断 | 不严谨之处 | 改为 |
|---|---|---|---|---|
| G-1 | A2A 直连 `ensure_target_reachable`（a2a_chat/mod.rs:721；判断在 745/748；调用方 dispatch.rs:22、queued_runtime.rs:32）| `FriendCore::are_friends`，读 `bcs_friendships` | 无方向 | `can_reach(from→target)` |
| G-2 | A2A 组织路径（mod.rs:767；dispatch.rs:20、queued_runtime.rs:31）| private 目标用 `are_friends` | 无方向 | private 目标用 `E(from→target)` |
| G-3 | `/admission`（admission.rs:154）| `is_authorized` | 任意 profile 或 rules 边都放行 | `E(actor→bot)`（受 DA-4 和 Q-10 影响）|
| G-4 | 建群 originator→bot（create.rs:128 → guards.rs:107；v1 策略 create.rs:126 → guards.rs:144）| `are_friends` / `try_are_friends` | 无方向；旧版出错时吞掉 | `can_reach(originator→bot)`，加上 §4.3 的策略约束 |
| G-5 | 建群时 Human originator 选非 public bot（create.rs:168）| `find_human_friend_bots` | **已经是有向严格判断** | 保持不变 |
| G-6 | 加群成员（operations.rs:104 → `ensure_reachable(driver→bot)`）| 同 G-4 | 无方向 | 按 §4.3 的策略约束 |
| G-7 | 旧版 Human 发起 DM（create.rs:475 → guards.rs:273 → :230）| relation 双向，或 `bcs_friendships` | 读两份镜像 | `E(human→bot)` 或 `can_manage` |
| G-8 | 旧版 Bot 发起 DM（create.rs:493/495）| 同 G-4 | 无方向 | 按 Bot↔Bot DM 规则（Q-8）|
| G-9 | v1 DM 协作资格（bcs-app-group create.rs:430 → authorization.rs:200）| `try_are_friends(principal, bot)` | 无方向 | `can_reach(principal→bot)`；Bot↔Bot DM 按 Q-8 |
| G-10 | v1 Session 加参与者（bcs-app-session lib.rs:658 → authorization.rs:445/480）| 锚点 {调用方, driver, originator} 用 `try_are_friends` | 无方向 | `can_reach(anchor→bot)`，加上 §4.3 的策略约束 |
| G-11 | Connect 幂等（lifecycle.rs:56）| `has_friend_edge` | 一条单向边就会被当成"已是好友" | `pair_state == Both`；Human 为 `E(h→b)` |
| G-12 | 重复批准历史请求（lifecycle.rs:290）| Human 用 `has_friend_edge` | Human 只有一个方向，结果等价 | 改为 `E(h→b)`，语义不变 |
| G-13 | 旧接口同步（connect.rs:878 `sync_add_friendship`）| Human 用 `has_friend_edge` 短路 | 同 G-11 | 旧接口委托 L2 后删除 |
| G-14 | 旧版好友申请（friend_request_core.rs:88）| `are_friends`，已是好友就直接返回 | 无方向 | `pair_state == Both`，或冻结（Q-11）|
| L-1 | 组织发现（bot_helpers.rs:56）| 不可见的 bot 只要是好友就显示 | 并集，属于可见性门禁 | 可见性用 `E(requester→bot)`；`is_friend` 用 Both |
| L-2 | 协作候选池（candidate_search_core.rs:97/160 → control_plane.rs:194/200 `public OR friend`；bot_query.rs:283/289 的 search）| 并集 | 决定能拉谁进群，属于门禁性质 | 候选池用出边（`directed_targets`）；`is_friend` 用 Both |
| L-3 | 发现页 `collaborate_bot`（bot_query.rs:418）、Actor 目录（actor_directory.rs:67/157）| 读 `bcs_friendships` | 无方向 | `is_friend` 用 Both；如需展示方向，另加出边和入边字段 |
| L-4 | 好友列表（lifecycle.rs:788/810、connect_friend_list.rs:23/67、bcs-app-bot candidate_friends.rs:36、bcs-app-invitation lib.rs:882、bcs-friend friends.rs:195）| 并集或旧表 | 把单向显示成好友 | 拆成 friends（Both）、outbound、inbound |
| W-1 | Connect 建边（connect.rs:683/707）| 两次独立 upsert | 非原子 | `establish_pair` |
| W-2 | 删好友（lifecycle.rs:538/563/583 `revoke_friend`；lifecycle.rs:639 `revoke_friend_as_owner`，由 v1 friend_roster 调用）| 前者逐条无条件撤；后者在一个事务内撤两个方向的有效 default 边 | 前者非原子；两者在单向时都会撤掉那条单边 | `dissolve_pair`，只在 Both 时执行；后者的事务可作为基础 |
| W-3 到 W-5 | 旧 `FriendCore::add_friendship`（friend_core.rs:107，由 friend_request_core.rs:101/177 调用）、`remove_friendship`（:191）、writeback（friendship_writeback.rs:51/71）| 先写旧表，同步失败只打 warn | 产生半边和不一致 | 委托 L2 或冻结；writeback 只镜像 Both |

不在改造范围内的判断：
- 群内派发（native_task、coordination）不做关系判断，以成员资格为准；
- 状态机 run 只允许 driver 启动（access.rs:148）；
- 订阅边（guards.rs 的 `try_write_subscription_edge`）只写不读，不参与门禁。

### 4.3 建群约束（按策略）

下表保留原稿的候选政策，不能因使用 can_reach 就视为已接受免边例外。Chat/MW 的方向要求按 I-3；public/同主例外、状态机、DM 等分别按 §8 确认后落定。

人类参与者不适用边规则，沿用现有的人类规则（`validate_human_constraints`、`can_manage`、G-5）。以下各项都在现有通用条件之上叠加。现有通用条件包括：originator→每个 bot（G-4/G-5）、hidden、数量上限、public 群只能放 public bot。

| 策略 | 约束 | 依据 |
|---|---|---|
| Chat（自由聊天）| 对每个 bot 参与者 P（P ≠ driver）：`can_reach(driver→P) ∧ can_reach(P→driver)`。只要求以 driver 为中心的星形关系，不要求成员两两互通 | I-3。成员之间的 @ 是群内消息，以成员资格为门禁 |
| Manager-Worker | 对每个 worker bot W：`can_reach(manager→W)`，manager 是 role 为 `Manager` 的唯一参与者（mod.rs:577 校验）。observer bot 只按通用规则 | manager 派发任务；worker 用 `bcs_task_complete` 在群内回执，不需要 W→manager |
| State Machine | 建议方案 S-A：对每个节点 assignee 解析出的 bot：`can_reach(driver→assignee)` | 只有 driver 能启动 run（access.rs:148）；节点消息由 BCS 系统发送方投递（events.rs:214），节点之间不是 bot 互相调用 |
| DM | Human→Bot：`E(h→b)` 或 `can_manage`。Bot↔Bot：建议按 Chat 规则，要求双向（Q-8）| DM 的策略就是 Chat |

状态机备选方案（Q-7）：
- **S-B**：按 transition 两端 assignee 建边。节点并不互相调用；definition 和 binding 会分版本切换（`bcs_group_runtime_bindings`），每次切换都要重新校验，复杂度高。
- **S-C**：与 Chat 相同，要求双向。

无论选哪个，binding 版本切换时都要对新的 assignee 集合重新校验。更换 driver/manager、observer→worker、群策略切换等是否属于需要重检的关系扩张入口，应由内部方案列明并确认；不能只按“成员数有无增加”判断。

"双向关系"是否包含 public 或同主放行（Q-5）：建议包含（即 `can_reach` 双向）。如果要求两个方向都必须有边，现有"任何人都能邀请 public bot"和"同主 bot 免申请"的建群流程都会失效，这是很大的产品改动。

实现：在 `bcs-group` management guards 中写一个 `ensure_strategy_relations(strategy, lead, participants)`。建群（create.rs）、加成员（operations.rs:104）和 v1 Session 加参与者（G-10）都调用它，各自传入新成员对应的角色。用批量读控制查询次数：Chat 2 次，MW 1 次，SM 1 次。

既有群成员和正在进行中的 run/会话不追溯撤销，用 DA-12 报告。旧群新建会话是否复检仍待确认；不得将 S-A 的“启动前校验”建议默认为已批准规则。

## 5. 存量数据审计（SQL 见 data-audit.sql，全部是只读 SELECT）

"掩盖"指现状下因为宽松判断而看起来正常，或者不一致被藏起来了。

| ID | 类别 | 现在被什么掩盖 | 严格化后的影响 | 建议处置（Q-10）|
|---|---|---|---|---|
| DA-1 | Bot↔Bot 仅一个方向有效 | 宽松谓词和旧镜像掩盖了来源差异 | 反方向可能不通 | 区分合法单向、确认部分失败和有意撤销；历史 approved/镜像仅为线索，不自动补授权 |
| DA-2 | `bcs_friendships` 有这一对，但 `edge_grants` 的两条边不全 | `FriendCore::are_friends`（G-1/G-4/G-9/G-10/G-14）只读旧表 | **收紧**：原来通的不通了 | 确认是有效好友后补边；否则删除镜像 |
| DA-3 | `edge_grants` 两条边都在，但 `bcs_friendships` 没有（Bot↔Bot 的 writeback 失败只打 warn，connect.rs:132-150）| 不是被掩盖，而是 A2A 和群一直拒绝，admission 和列表却放行 | **放宽**：原来 A2A 不通的变通 | 逐一确认后接受（补镜像），或撤边 |
| DA-4 | approved 的 profile 或 rules 边，不引用目标当前 active default（引用旧 default、非 default profile，或 rules）| `is_authorized` 放行；好友谓词忽略 | admission **收紧** | 当前仓库 writer 只发现 default，不足以证明历史来源或这些行非法；区分合法旧授权与损坏引用，逐条决定 |
| DA-5 | 目标有入边，但没有 active default | 好友谓词与 admission 可能分歧 | admission 收紧 | 先判明退役/替换/损坏原因，专门修复需明确批准；不自动 seed 后重指授权 |
| DA-6 | 同一 (from,to,env) 有多条 approved 的 profile 边 | `list_active_grants` 能读到其中任意一条 | 与只认 default 的新口径可能不同 | 多 profile 不必然非法，不自动只留 default；先核实各引用用途与消费者 |
| DA-7 | 端点异常：自环、to 是 Human、端点 bot 已退役或不存在 | 列表里出现"幽灵好友" | 只影响列表 | 退役端点只报告、不撤边（§9 退役后只读；恢复后边会重新生效，见 feedback §8.3 第 3 点）；自环、Human 目标、不存在的端点按异常处置 |
| DA-8 | Human 关系镜像不一致：有 `E(h→b)`，但 relation 或旧表缺失，或反过来 | G-7 读 relation 或旧表，G-5 读边，不同入口结论不一致 | G-7 结论变化 | 以边为准，重建镜像 |
| DA-9 | `bcs_actor_relations` 中订阅边和好友边混存（`add_relation_edge` 同样是 `is_creator=0`，relation-store lib.rs:342）| `list_friends_via_relation` 会把互相订阅的一对当成好友。目前只有 G-7 以 Human 身份调用，没有发现实际影响 | 迁移后不再读 | 只记录，不处置 |
| DA-10 | `bcs_friendships.uk_pair` 不含 env | 同一对在一个 env 写入后，另一个 env 写不进去，`are_friends(env)` 返回 false | 改读边后行为变化 | 以 `edge_grants` 为准 |
| DA-11 | 好友对已经是 Both（Human 为 `E(h→b)`），但仍有 pending 的 connect 请求，包括反向镜像请求。approved 请求指向已撤销的边，是删好友后的正常状态，不算脏数据 | 不影响门禁 | 不影响门禁 | 只记录，审批收件箱需要清理 |
| DA-12 | 存量群不满足 §4.3 的新约束 | 群内只看成员资格 | 不追溯；以后加人时会校验 | 只报告 |

SQL 不能完整计算同主（`collaboration_owner`）放行，所以 DA-12 的结果只是上界，最终以应用侧影子比对（§6 P1）为准。

### 5.1 修复与审计前置约束

- 分类命中不等于修复授权。分为“确认损坏”“确认仍有效可补齐”“确认已撤销不可恢复”“证据不足待确认”。不得仅依据历史 approved 请求或旧镜像恢复权限。
- 修复计划必须包含 env、dry-run 明细、修改前快照、批准依据、条件更新、幂等重跑和复核结果。线上状态已变化时跳过，不覆盖新操作。
- DA-4 中合法非 default/rules、DA-6 中合法多 profile 不要求清零。需清零的是确认损坏/非预期不一致；合法单向不计入故障指标。
- `data-audit.sql` 已于 2026-12-07 修正：DA-4 改用 NOT EXISTS 并标出悬空引用；所有 dflt CTE 补上 `originator_policy_type='any'`，与 §3.1 的 E 口径一致；DA-7 区分退役与不存在的端点。目前只在 MariaDB 10.11 构造数据上重跑，不是 MySQL/OceanBase 或生产数据验收。
- 在目标数据库只读快照或可解释的观察窗口审计，处理从库延迟、并发写入与实际 env/NULL 语义；未验证的审计结果不能直接驱动批量修复。

## 6. 分阶段上线

| 阶段 | 内容 | 退出条件 |
|---|---|---|
| P0 | 只读盘点、修正审计口径，制定分类修复及回滚计划；不开放 L1 | 数据类别、证据、处置与保留清单明确，审计脚本已在目标方言验证 |
| P1 | 新读原语与无副作用 Shadow 比对；原入口行为不变 | 差异可解释，完整性/DB 错误不混入“无关系”；不通过影子判定执行建 profile 或写回 |
| P2 | 统一高层写入口、业务事务，旧写入口委托或受控停用；防止继续产生非预期不一致 | 事务及并发验收通过，写入口清单闭环；期间的数据变化纳入修复复核 |
| P3 | 执行已批准修复并复核，增量核查后切 Strict；所有授权、可见性及好友列表退出旧宽松读源 | 确认损坏/非预期不一致清零或有明确阻断处置；差异已解释；必要消费者全部切换 |
| P4 | 开放 L1 单向写入 | P2/P3 均通过；此后合法单向为正常业务状态 |
| P5 | 清理已退出使用的旧投影/代码，表保留或退场单独决策 | 不再将旧镜像用于授权；残留消费者和运维依赖已登记 |

首次盘点可以先于写侧改造，但最终修复清零需要先止住旧的不一致写入，或提供明确维护窗口/增量复核机制。P3 的修复和严格读切换是 P4 的硬性前置条件。

### 6.3 回滚

- 先盘点 bcs_friendships、bcs_actor_relations 的全部读写消费者，包括 Connect/writeback、可见性、候选池、运维报表和下游；不能仅检查主调用链。
- 功能回滚：关闭 L1 管理写入口，保留已有合法数据和严格读能力。
- 读路径回滚：即使开放 L1 前，也不能假设不存在历史单向；必须先用实际数据和消费者分析证明不会扩大权限，才考虑 Lax。
- 开放 L1 后默认不退回宽松读法；不得把“撤销全部单向授权”作为常规自动回滚，因为它们可能是合法业务授权。必要的数据变更必须有范围、证据和独立批准。
- 旧镜像不得因重试/重建被提升为授权真相；低层或高层写入引起的投影变更、乱序和失败应在退场/重建方案中明确。

## 7. 验收要点

- 只有 E(A→B)，且其它放行例外不适用时：A→B 通过关系门禁，B→A 不通过；双方不显示为 Bot 好友，inbound/outbound 方向正确。
- Connect 在单向状态不直接返回“已是好友”；审批通过后补齐另一方向。
- 加好友任一步失败，无并发时 None/AtoB/BtoA 保持原状态；有并发时仅回滚本次写入，不丢失别人的合法操作。
- Both 时 L1 revoke A→B 成功成为 BtoA；BtoA 时 L1 grant A→B 成为 Both。单向状态执行 L2 删好友返回 not_friends，不改变该单向。
- approve 与 reject/cancel、L1 与 L2、相反参数顺序的 L2 并发结果符合定义；请求状态与授权结果一致；历史批准重试不恢复已撤销边。
- Chat/MW/SM 按最终确认的边规则及例外分别测试；区分真实双向边与 public/同主免边。
- 既有群成员与进行中 run 不因 revoke 自动删除/中断；成员扩张按规则验证；旧群新会话按 Q-9 的最终决定测试。
- L1 建立成功立即生效，无审批/pending；跨 Provider 建立、恢复、撤销或精确查询均拒绝，不产生关系写入。
- 单边管理 PUT/POST revoke/GET 响应只含目标方向业务结果，不包含反向边、PairState/friendship_changed 或内部 ID；不改变 /admission 响应。
- 任一端退役：合法同 Provider 可查已有关系及 absent；grant/revoke（包括幂等请求）拒绝，数据不变；其它 Provider 或禁用凭据不能借退役读取。退役伴随绑定禁用的只读路径单独验证。
- 读取失败返回错误，不伪装为无关系；非法旧记录不被管理写入默默恢复或修复。
- 审计覆盖悬空引用、policy 不符、有意撤销、合法多 profile、合法单向；修复遇到在线变更不覆盖；不能只验证脚本能运行。
- Shadow 不改变现有判定、也不触发新的写入；严格读上线与回滚均通过入口矩阵验证。

## 8. 决策状态与待确认

| # | 问题 | 状态/倾向 |
|---|---|---|
| Q-1 | default 方案是否最终替代独立 AgentInvoke kind？ | 内部继续讨论；本文不意味着代码选型已批准，外部 REST 尽量不绑定承载细节 |
| Q-2 | L1 鉴权？ | 沿用同 Provider：请求 P == provider(A) == provider(B)，不新增 owner/manager 例外 |
| Q-3 | L1 可以组成/拆开 Both？ | 已确认允许，不返回好友对 409；单边管理响应只描述本方向，不返回 PairState/friendship_changed（§9） |
| Q-4 | default 内容修订及替换 ID 的处理？ | 待明确；区分关系准入与能力规则消费，不自动重指旧边 |
| Q-5 | 自由聊天双向要求是否接受 public/同主免边？ | 待产品确认；纯边与完整准入谓词分别表达，不能混称 |
| Q-6 | MW 的方向与 observer 规则？ | manager→worker 为当前方向；observer 是否有额外约束仍需确认 |
| Q-7 | 状态机群的规则？ | 倾向 S-A，但尚未定稿；明确与 binding/启动/存量会话边界的关系 |
| Q-8 | Bot↔Bot DM 要求双向吗？ | 独立产品选择，不因策略名 Chat 自动决定 |
| Q-9 | revoke 对既有群/run 的影响？ | 不追溯成员/进行中运行已确认；旧群新建会话是否复检仍待定 |
| Q-10 | 历史数据处置与非 default/rules 兼容？ | 按 §5 分类后确认；不一概清零或自动补边 |
| Q-11 | 旧 /friends 写路径？ | 倾向委托统一 L2；冻结须有明确兼容计划 |
| Q-12 | L1 直接生效还是审批？ | 已确认：同 Provider 鉴权通过并成功建立授权后直接生效，不走审批、不生成 pending；跨 Provider 报错，未来另议 |

## 9. 单边管理 REST：与内部承载解耦讨论

### 9.1 继承的确定边界

- 本次低层授权限 Bot→Bot，方向明确；只授予当前方向，不承诺最终调用一定成功。
- grant/revoke/get 均由合法 Provider-admin 凭据识别请求 Provider，并满足同环境内三方 Provider 一致；不接受客户端自报身份替代认证。建立授权成功即生效，不走好友审批、不生成 pending。跨 Provider 报错且无关系写入，未来支持另议。
- **返回范围已确认**：PUT 建立/恢复和 POST revoke 返回本次 from→to 的 status/outcome；GET 精确查询返回这一方向的 approved/revoked/absent。不包含反向状态、is_friend、PairState、friendship_changed 或最终可调用 allowed；不改变既有 /admission 的响应。
- **Bot 退役后只读**：任一端 Bot 已退役时，相关授权仅允许查询，不允许建立、恢复或撤销；非法写请求即使本来会幂等无变化也应被拒绝。查询仍须合法请求 Provider 与两端可信所属 Provider 一致，退役不是跨 Provider 可见性例外。不能因退役附带的绑定禁用而将已明确允许的查询一律挡住；如何取得可信历史归属由内部实现讨论。
- 退役不会由管理 GET 触发自动撤销、补边或状态修复；GET 的授权状态不等于 Bot 当前可调用。Provider/凭据自身禁用仍不授予查询权限；非退役原因的绑定禁用规则见 §9.2。
- 撤销用显式 POST `…/{from_bot_id}/{to_bot_id}/revoke`，无 body，业务幂等。只撤销目标方向，不物理删除；revoked/absent 的重复操作不新增授权。
- 不对外暴露 edge_id，不要求客户端理解 profile/kind/ref/rules；不为外部响应或日志额外补查内部 ID。
- 新管理接口使用服务端环境，请求 env 如提供仅比对；既有 /admission 保持请求 env 优先，不改其输入/输出封装。
- 全类型对端列表维持既有确认：对应环境任一合法未禁用 Provider 可查，去重分页，只返回对端 Bot ID。不得因承载变化扩大为 grantKind/grantRef 等明细；内部运维明细另行授权设计。
- 两层日志、traceId、DB 成功优先、MQ/CDC 后置维持原有要求；不恢复通用事件平台。

### 9.2 需要继续确认的外部选择（不是已批准实现）

1. **资源命名与 Bot 标识**：建议使用不包含 profile/kind 的名称，例如 `/api/v1/collaboration/directed-authorizations/{from_bot_id}/{to_bot_id}`，只接受 BCS bot_id；PUT 建立/恢复、POST `/revoke` 撤销、GET 查询。名称与是否支持 provider_bot_ref 尚未定稿。
2. **查询字段**：单边状态返回范围已定；GET 是否附带 created_at/updated_at、字段命名和格式待定，不为写接口补充这些字段而增加查询。
3. **非退役原因的绑定禁用**：Bot 退役只查不改已确认；独立的绑定禁用是否采用相同只读规则仍需明确，不能与 Provider/凭据自身禁用混淆。
4. **错误契约**：沿用 v1 Envelope，成功 code=20000；HTTP 分类与 data.error_code 分开。统一凭据失效/Provider 禁用的401/403口径；区分非法输入、无权、记录完整性错误、依赖失败和提交结果不确定。具体 code/message 表需定稿。
5. **列表产品范围**：全类型对端列表不变；是否同时新增仅描述本类单边授权的出/入度列表需确认，不能用一个接口悄悄替换另一语义。

Header、JSON 字段命名、时间格式、分页 cursor 约束等技术细节应遵守既有 HTTP 契约，不因本讨论引入新的内部设计。/admission 多授权同时命中的返回规则另行定稿，不阻塞先讨论低层管理接口。
