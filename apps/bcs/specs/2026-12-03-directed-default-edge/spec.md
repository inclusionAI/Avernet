# 用 default profile 边承载 Bot 单向授权：风险与改造方案（设计 Spec，草案）

> 状态：草案，待产品确认 §8。只有设计，不含业务代码。
> 代码基线：`dev=04de135aa`（本分支 HEAD `05edd3b79` 只改了文档）。
> 本文是 [`../2026-12-02-agent-invoke-edge/spec.md`](../2026-12-02-agent-invoke-edge/spec.md)（新增 `GrantKind::AgentInvoke`）的**备选方案**，两者只能二选一（Q-1）。
> 配套文件：[`research.md`](research.md)（逐个列出调用点，带 file:line）、[`data-audit.sql`](data-audit.sql)（只读审计 SQL）。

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
| R-1 | 单向授权和"好友的一半"是同一行（`edge_grants` 唯一键 `(from,to,env,grant_kind,grant_ref_id)`），没有来源字段 | 先授权 A→B，再加好友，再删好友：`revoke_friend` 两个方向都撤（lifecycle.rs:563/583），原来的单向授权也没了。反过来，单独撤销好友对里的一个方向，好友关系就被拆散 | 撤销范围不符合预期 | §3.3 状态机，加守卫 |
| R-2 | 旧表 `bcs_friendships` 没有方向（`normalize_pair`，friend-store lib.rs:745），而 A2A、建群、v1 群和 Session 仍通过 `FriendCore::are_friends` 读它（组合根 server_infrastructure.rs:324-332 注明 friend_svc 读旧表） | 单向边如果不镜像，这些入口看不到它；如果镜像，就变成了双向 | 单向授权要么不生效，要么被放大成双向 | §4：门禁全部改读 `edge_grants`；单向边不写镜像 |
| R-3 | 现有谓词按任一方向判定：`has_friend_edge`（edge_grants.rs:134）、`list_friends`（:155，两个方向取并集）、`list_friends_paginated`（UNION，mapping.rs:427-438）| 一条单向边 A→B 就会让双方互相显示为好友；Connect 判为"已是好友"直接返回（lifecycle.rs:56）；协作候选池也会放入对方（control_plane.rs:194/200）| 显示、幂等判断和候选池都出错 | §4.2，L-1 到 L-4 |
| R-4 | 两条边不是原子写入：Connect 分两次调用 `insert_grant`（connect.rs:683/707）；旧 `FriendCore::add_friendship` 先写旧表，同步 edge 失败只打 warn（friend_core.rs:108 起）；`revoke_friend` 逐条撤（lifecycle.rs:563/583）| 中途失败就留下半边 | 门禁严格化之后，半边会表现为单方向不通 | §3.2 事务；用 DA-1 审计 |
| R-5 | 门禁换读源会在两个方向上改变结果 | 只在 `bcs_friendships` 里有的对：原来通，之后不通（收紧）。只在 `edge_grants` 里双向都有的对：原来 A2A 不通，之后通了（放宽）| 静默改变行为 | §5 审计，§6 影子比对 |
| R-6 | `/admission` 用的 `is_authorized`（edge_grants.rs:126）会放行任意 approved 的 profile 或 rules 边，包括引用旧 default 的、非 default profile 的边；而且无论命中哪条边，都返回 B 的 default 引用（admission.rs:154）| 改成严格的有向 default 边之后 | admission 会收紧 | DA-4 审计后决定（Q-10）|
| R-7 | default profile 是 wildcard 全量放行，并且跟随 default 的后续修订 | 单向授权的内容与好友完全相同，没法单独收窄 | 与 12-02 的 R2 相反 | 需产品确认（Q-4）|
| R-8 | 回滚不对称 | 低层 API 开放后，再切回宽松读法，单向边会被"任一方向"谓词当成好友 | 放宽授权 | §6.3 |
| R-9 | 新建群约束不追溯存量群；群内派发只看成员资格（native_task 和 coordination 没有关系判断）| 已有群可能不满足新规则 | 存量群里的旧关系继续生效 | 只约束新建群和加人；存量群用 DA-12 报告 |
| R-10 | 撤销单边不影响已建群的成员和进行中的 run（现状如此）| 撤销 manager→worker 之后，群内照样能派发任务 | 撤销效果比预期小 | 待确认（Q-9）|
| R-11 | 低层 API 走不走审批（`permission_requests`），由谁授予、谁撤销，都还没定义 | — | — | 待确认（Q-2、Q-12）|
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
- 引用旧 default、非 default profile 的边和 rules 边，都不算 `E`。是否保留其他放行语义，按 DA-4 的审计结果决定（Q-10）。

### 3.2 API 分层

**L0：存储端口**（扩展 `EdgeGrantRepoPort`，store 实现放在 `bcs-edge-permission-store`）

| 方法 | 语义 | 实现要点 |
|---|---|---|
| `has_directed_edge(from,to,env) -> ServiceResult<bool>` | 判断 `E(from→to)` | 一条 SQL，JOIN active default（与 `find_human_friend_bots` 同形，edge_grants.rs:274），沿用 MySQL 二进制精确比较 |
| `directed_targets(from, to_ids, env)` / `directed_sources(from_ids, to, env)` | 批量判断 | 每批最多 100 个，建群时避免 N+1 |
| `pair_state(a,b,env) -> ServiceResult<PairState>` | `None / AtoB / BtoA / Both` | 一条 SQL 返回两个方向 |
| `grant_directed(from,to,env) -> EdgeOutcome` | 新建或恢复单边 | 条件写入，结果为 `Created / Reactivated / Unchanged` |
| `revoke_directed(from,to,env) -> EdgeOutcome` | 撤销单边 | `UPDATE … SET status='revoked' WHERE … AND status='approved'`，结果为 `Revoked / Absent` |
| `establish_pair(a,b,env)` | 建立双向（事务） | 双方的 default 在事务前确保存在并读出 id；事务内是两条固定的 upsert，满足 DbPlugin `transaction(steps)` 固定步骤的限制 |
| `dissolve_pair(a,b,env)` | 解除双向（事务） | 事务内两条条件 `UPDATE` |
| `list_outbound / list_inbound / list_friends`（分页）| 我能调用谁 / 谁能调用我 / 双向 | 只读 `edge_grants` 与 `permission_profiles` |

**L1：低层应用 API**（新增，最后开放，见 §6）

- `grant / revoke / get` 单向关系 A→B。
- 由谁授权、谁可撤销待确认（Q-2）。两个候选：B 的 owner 或 manager；或者沿用 12-02 R3 的同 Provider 规则。
- 不写 `bcs_friendships`，也不写 relation 镜像。
- 遇到好友对时的守卫，见 §3.3。

**L2：高层应用 API**（改造现有 Connect）

- 加好友：沿用现有 Connect 请求和审批（包括 auto-accept）。审批通过后改为一次 `establish_pair` 写入：Bot↔Bot 写两条，Human→Bot 写一条。如果已有一个方向，就补齐另一个方向。
- 幂等判断改为"`pair_state == Both` 时直接返回 Approved"（Human 为 `E(h→b)`）；不再用 `has_friend_edge`（lifecycle.rs:56）。
- 删好友：只在 `Both` 时执行 `dissolve_pair`。处于单向状态时返回 `not_friends`，不动单向边。
- 镜像：事务提交后才写 `bcs_friendships` 和 relation，而且只写 `Both` 的对；失败时的处理沿用现状。因为门禁已经不读镜像，镜像失败不影响授权。
- 旧 `/friends` 写路径（W-3 到 W-5）：要么改为委托 L2，要么冻结写入（Q-11）。两套写入并存，是产生半边的主要来源之一。

### 3.3 Pair 状态机（建议：L1 不改变好友对）

| 当前状态 | L1 grant A→B | L1 revoke A→B | L2 加好友（审批通过）| L2 删好友 |
|---|---|---|---|---|
| None | → AtoB | Absent（无变化）| → Both | `not_friends`（无变化）|
| AtoB | Unchanged | → None | → Both（补 B→A）| `not_friends`（无变化）|
| BtoA | **409 `would_form_friendship`** | Absent | → Both（补 A→B）| `not_friends`（无变化）|
| Both | Unchanged | **409 `relation_is_friendship`** | Unchanged | → None |

另一种做法（Q-3）：L1 可以把单向升级为 Both，也可以把 Both 降为单向，响应和日志里标注 `friendship_changed`。代价是好友关系可能绕过审批产生，或被单边操作无声拆散。

并发：

- `establish_pair` 和 `dissolve_pair` 都是单事务，不会产生半边。
- L1 守卫是先读后写：
  - 与反向的 L1 grant 并发，可能得到 Both。两个方向都是各自授权的，可以接受。
  - 与 L2 删好友并发，结果是 None，可以接受。
  - 与 L2 加好友并发的 L1 revoke，可能留下单向。这种情况用 DA-1 定期检测并打告警日志，不引入锁表。

## 4. 运行时门禁规则

### 4.1 统一谓词 `can_reach(x→y)`

按顺序判断，任一条成立即放行：

1. `x == y`；
2. `collaboration_owner(x,y)` 同主（已有，hidden 规则不变）；
3. y 为 public（只在现状已有此放行的入口保留）；
4. Human x 通过 `can_manage` 管控 y（已有，只在群和 Session 入口）；
5. `E(x→y)`。

都不满足就拒绝，错误形态与各入口现状一致（protected 返回 403，private 返回 404）。

第 5 条取代 `are_friends`、`try_are_friends`、`has_friend_edge`、`is_authorized`、"在 `list_friends` 里"以及 relation 双向判断。谓词出错时返回错误，不再当作 false。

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
| W-2 | 删好友（lifecycle.rs:538/563/583）| 逐条无条件撤 | 非原子；会撤掉原有的单向 | `dissolve_pair`，只在 Both 时执行 |
| W-3 到 W-5 | 旧 `FriendCore::add_friendship`（friend_core.rs:107，由 friend_request_core.rs:101/177 调用）、`remove_friendship`（:191）、writeback（friendship_writeback.rs:51/71）| 先写旧表，同步失败只打 warn | 产生半边和不一致 | 委托 L2 或冻结；writeback 只镜像 Both |

不在改造范围内的判断：
- 群内派发（native_task、coordination）不做关系判断，以成员资格为准；
- 状态机 run 只允许 driver 启动（access.rs:148）；
- 订阅边（guards.rs 的 `try_write_subscription_edge`）只写不读，不参与门禁。

### 4.3 建群约束（按策略）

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

无论选哪个，binding 版本切换时都要对新的 assignee 集合重新校验。

"双向关系"是否包含 public 或同主放行（Q-5）：建议包含（即 `can_reach` 双向）。如果要求两个方向都必须有边，现有"任何人都能邀请 public bot"和"同主 bot 免申请"的建群流程都会失效，这是很大的产品改动。

实现：在 `bcs-group` management guards 中写一个 `ensure_strategy_relations(strategy, lead, participants)`。建群（create.rs）、加成员（operations.rs:104）和 v1 Session 加参与者（G-10）都调用它，各自传入新成员对应的角色。用批量读控制查询次数：Chat 2 次，MW 1 次，SM 1 次。

存量群不追溯（R-9），用 DA-12 报告。

## 5. 存量数据审计（SQL 见 data-audit.sql，全部是只读 SELECT）

"掩盖"指现状下因为宽松判断而看起来正常，或者不一致被藏起来了。

| ID | 类别 | 现在被什么掩盖 | 严格化后的影响 | 建议处置（Q-10）|
|---|---|---|---|---|
| DA-1 | Bot↔Bot 半边：只剩一个方向的有效 default 边 | `has_friend_edge` 和 `list_friends` 取并集；A2A 和群读 `bcs_friendships` | 反方向不通 | 有旧表 pair 或 approved connect 请求时补齐反向；否则保留为单向（需确认）|
| DA-2 | `bcs_friendships` 有这一对，但 `edge_grants` 的两条边不全 | `FriendCore::are_friends`（G-1/G-4/G-9/G-10/G-14）只读旧表 | **收紧**：原来通的不通了 | 确认是有效好友后补边；否则删除镜像 |
| DA-3 | `edge_grants` 两条边都在，但 `bcs_friendships` 没有（Bot↔Bot 的 writeback 失败只打 warn，connect.rs:132-150）| 不是被掩盖，而是 A2A 和群一直拒绝，admission 和列表却放行 | **放宽**：原来 A2A 不通的变通 | 逐一确认后接受（补镜像），或撤边 |
| DA-4 | approved 的 profile 或 rules 边，不引用目标当前 active default（引用旧 default、非 default profile，或 rules）| `is_authorized` 放行；好友谓词忽略 | admission **收紧** | 生产代码只会写 default 边（connect.rs:683/707 是唯一调用方），这类边来自 ETL 或人工；逐条决定 |
| DA-5 | 目标有入边，但没有 active default | 无（好友谓词把它视为无关系）；`is_authorized` 放行 | admission 收紧 | 补 seed default 并重新指向，或撤边 |
| DA-6 | 同一 (from,to,env) 有多条 approved 的 profile 边 | `list_active_grants` 能读到其中任意一条 | 计数和撤销不完整（只撤 default 那条）| 只保留 default 那条 |
| DA-7 | 端点异常：自环、to 是 Human、端点 bot 已删除或不存在 | 列表里出现"幽灵好友" | 只影响列表 | 撤边 |
| DA-8 | Human 关系镜像不一致：有 `E(h→b)`，但 relation 或旧表缺失，或反过来 | G-7 读 relation 或旧表，G-5 读边，不同入口结论不一致 | G-7 结论变化 | 以边为准，重建镜像 |
| DA-9 | `bcs_actor_relations` 中订阅边和好友边混存（`add_relation_edge` 同样是 `is_creator=0`，relation-store lib.rs:342）| `list_friends_via_relation` 会把互相订阅的一对当成好友。目前只有 G-7 以 Human 身份调用，没有发现实际影响 | 迁移后不再读 | 只记录，不处置 |
| DA-10 | `bcs_friendships.uk_pair` 不含 env | 同一对在一个 env 写入后，另一个 env 写不进去，`are_friends(env)` 返回 false | 改读边后行为变化 | 以 `edge_grants` 为准 |
| DA-11 | 好友对已经是 Both（Human 为 `E(h→b)`），但仍有 pending 的 connect 请求，包括反向镜像请求。approved 请求指向已撤销的边，是删好友后的正常状态，不算脏数据 | 不影响门禁 | 不影响门禁 | 只记录，审批收件箱需要清理 |
| DA-12 | 存量群不满足 §4.3 的新约束 | 群内只看成员资格 | 不追溯；以后加人时会校验 | 只报告 |

SQL 不能完整计算同主（`collaboration_owner`）放行，所以 DA-12 的结果只是上界，最终以应用侧影子比对（§6 P1）为准。

## 6. 分阶段上线

| 阶段 | 内容 | 退出条件 |
|---|---|---|
| P0 | 运行 data-audit.sql，按类别决定处置；修复走一次性、可审计的数据修复，不改已提交的 migration | DA-1 到 DA-8 都已决定处置 |
| P1 | 新增 L0 读原语。在组合根注入 `RelationGateMode {Lax, Shadow, Strict}`，不在各处散写 `if`。Shadow 模式下每个 G 和 L 入口并行计算严格结果，输出结构化日志 `relation_gate_shadow{gate, from, to, env, lax, strict}`，行为不变 | 不一致都已解释或已修复 |
| P2 | 写侧改造：`establish_pair` / `dissolve_pair`；Connect 审批和 auto-accept 改用它们；旧 `/friends` 写路径委托或冻结；镜像只写 Both | 不再新增半边（DA-1 增量为 0）|
| P3 | 切到 Strict，分批进行：admission 和 A2A，然后群和 Session，最后列表 | 拒绝率与影子预测一致 |
| P4 | 开放 L1 | — |
| P5 | 门禁和列表不再读 `bcs_friendships` 和 relation，表保留一段时间 | — |

### 6.3 回滚

- P1 到 P3：随时可以切回 Lax，因为此时还不存在单向边。
- P4 之后：**不能切回 Lax**。回滚方式是关闭 L1 写入，保持 Strict。如果必须回到 Lax，先撤销全部单向边（DA-1 的查询可以列出），再切换。

## 7. 验收要点

- 只有 `E(A→B)`：
  - A 能 A2A 到 B，B 不能 A2A 到 A；
  - 双方好友列表都没有对方；outbound 和 inbound 各显示一次；
  - Connect A→B 不会直接返回"已是好友"，而是进入审批，审批通过后补齐 B→A。
- 加好友事务中途失败（任一 upsert 失败），两条边都不存在。
- 状态为 Both 时：L1 revoke 返回 409；删好友后两条边都是 revoked。删好友不会撤销状态为 AtoB 的边。
- Chat 建群：driver→P 有边、P→driver 无边，且 P 不是 public、不同主时，建群被拒绝；
  MW 建群：manager→W 有边即可。
- 谓词遇到 DB 错误时返回 5xx，不返回 403 或 404。
- Shadow 模式下行为与现状完全一致，只多出日志。

## 8. 待确认

| # | 问题 | 建议 |
|---|---|---|
| Q-1 | 采纳本方案，就放弃 12-02 的 AgentInvoke 方案及其 R1、R2、R8？| 二选一，不并存 |
| Q-2 | L1 由谁授予、谁可撤销？| B 的 owner 或 manager 授予；grantor 和 A 都可以撤销 |
| Q-3 | L1 遇到好友对时：拒绝（§3.3），还是允许升级或降级？| 拒绝 |
| Q-4 | 单向授权等于 default 的全量 wildcard，并且跟随 default 修订，可以接受吗？| 采纳本方案就必须接受 |
| Q-5 | 自由聊天群的"双向关系"是否包含 public 或同主放行？| 包含（`can_reach` 双向）|
| Q-6 | MW 的方向是 manager→worker？observer 需要边吗？| 是；observer 不需要 |
| Q-7 | 状态机群选 S-A、S-B 还是 S-C？| S-A |
| Q-8 | Bot↔Bot DM 按自由聊天要求双向吗？| 是 |
| Q-9 | 撤销单边后，是否影响存量群成员和进行中的 run？| 不追溯（与现状一致）|
| Q-10 | DA-1 到 DA-8 各类数据怎么处置？DA-4 的非 default 边是否仍在 admission 放行？| 见 §5 |
| Q-11 | 旧 `/friends` 接口是委托 L2，还是冻结？| 委托 |
| Q-12 | L1 需要审批请求（新的 `request_kind`），还是直接生效？| 由授权方直接生效，不走审批 |
