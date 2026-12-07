# 调研：关系谓词、门禁与写路径清单

> 配套 [`spec.md`](spec.md)。代码基线 `dev=04de135aa`，路径相对 `apps/bcs/crates/`。
> 方法：在生产代码（排除 tests、memory 实现和测试支撑代码）中 grep `are_friends | try_are_friends | are_all_friends | has_friend_edge | is_authorized | list_friends* | find_human_friend_bots | list_friends_via_relation | add_friendship | remove_friendship`，再逐个读调用点上下文。

## 0. 三份"关系"存储

| 存储 | 形状 | 写入方 | 读取方 |
|---|---|---|---|
| `edge_grants` + `permission_profiles`（迁移 014，唯一键在 036/037 加入 `grant_kind`）| 有向。friend 边的 `grant_ref_id` 等于目标的 default profile id | Connect（`services/bcs-edge-permission/src/connect.rs:683/707`）；旧接口同步（connect.rs:859 `sync_add_friendship`）| admission、Connect 列表、bot search、Human 建群 |
| `bcs_friendships`（001_init_schema.sql:180）| **无方向**，`normalize_pair` 按字节排序（`services/bcs-friend-store/src/lib.rs:745`）；`uk_pair(left_bot,right_bot)` **不含 env** | 旧 FriendCore（`bcs-friend/src/core/friend_core.rs:108`）；Connect writeback（`friendship_writeback.rs:51`）| `FriendCore::are_friends / try_are_friends / list_friends`，见 §1 |
| `bcs_actor_relations`（001_init_schema.sql:18）| 有向行，`add_friend_edges` 写两个方向（`services/bcs-relation-store/src/lib.rs:300`）；订阅边 `add_relation_edge`（:342）也是 `is_creator=0` | FriendCore relation 双写（friend_core.rs:110 起）；writeback；建群订阅边（`bcs-group/.../guards.rs` `try_write_subscription_edge`，调用方 create.rs:256、operations.rs:152）| `list_friends_via_relation`（:346，要求双向 JOIN），只有 G-7 调用 |

组合根：`bootstrap/bcs/src/server/server_infrastructure.rs:324-332`。注释写明 `friend_svc` 是读 `bcs_friendships` 的旧 FriendCore，同时把写入同步到 `edge_grants`，两套接口并行运行。

## 1. 谓词定义（宽松程度）

| 谓词 | 位置 | 语义 | 宽松之处 |
|---|---|---|---|
| `FriendCore::are_friends` | friend_core.rs:74 → friend-store lib.rs:130 | 读 `bcs_friendships` 的无方向 pair | 无方向；出错返回 false |
| `FriendCore::try_are_friends` | friend_core.rs:84 | 同上，出错时返回错误 | 无方向 |
| `FriendCore::list_friends` | friend_core.rs:64 → friend-store | 旧表的无方向列表 | 无方向；出错返回空 |
| `EdgeGrantRepoPort::is_authorized` | `services/bcs-edge-permission-store/src/edge_grants.rs:126` | `list_active_grants(from,to)` 非空就放行；只扫 `permission_profile` 和 `rules`（:86）| 有方向，但任意 profile 或 rules 边都放行，不核对是否 default |
| `has_friend_edge` | edge_grants.rs:134 | x→y（ref 等于 y 的 default）或 y→x（ref 等于 x 的 default）| **任一方向** |
| `list_friends` | edge_grants.rs:155 | 出边与入边的并集 | **任一方向**；出错时 warn 并返回空 |
| `list_friends_paginated` | edge_grants.rs:252；SQL 在 mapping.rs:427-438 | 出边与入边的 UNION | **任一方向** |
| `find_human_friend_bots` | edge_grants.rs:274 | human→bot，JOIN active default | **严格有向**（可作为新谓词的模板）|
| `has_default_edge` | edge_grants.rs:487 | 指定 ref 的单方向 approved 边 | 有方向，但 ref 由调用方传入 |
| `list_friends_via_relation` | relation-store lib.rs:346 | relation 双向 JOIN | 订阅边与好友边混在一起 |

## 2. 门禁调用点（会改变放行结果）

| ID | 调用点 | 谓词 | 上下文与放行顺序 |
|---|---|---|---|
| G-1 | `services/bcs-message-flow/src/a2a_chat/mod.rs:745`（protected）、`:748`（private）| `are_friends(from,target)` | 依次判断：`collaboration_owner`（:732）→ 自己 → public → 好友。调用方：dispatch.rs:22、queued_runtime.rs:32 |
| G-2 | a2a_chat/mod.rs:767 | `are_friends` | 组织路径：public 和 protected 直接放行，private 需要好友。调用方：dispatch.rs:20、queued_runtime.rs:31 |
| G-3 | `services/bcs-edge-permission/src/admission.rs:154` | `is_authorized(actor,bot)` | 先判同主（:141），命中后返回 B.default 引用，不管实际命中的是哪条边 |
| G-4 | `services/bcs-group/src/application/management/guards.rs:107`（`ensure_reachable`，:89）、`:144`（`ensure_v1_reachable`，:123）| `are_friends` / `try_are_friends(driver_or_originator, bot)` | 顺序：hidden → 同主 → public → 好友。调用方：create.rs:128 和 :126（建群，originator→每个 bot）|
| G-5 | `bcs-group/.../management/create.rs:168` | `find_human_friend_bots` | Human originator 建 private 群时，对非 public 且未管控的 bot 做检查。**已严格** |
| G-6 | `bcs-group/.../management/operations.rs:104` | `ensure_reachable(group.driver_bot, bot)` | 加成员；只校验 driver→bot，不区分策略 |
| G-7 | guards.rs:273 → `has_bidirectional_relation_or_friendship`（:230，读 relation :237，回退旧表 :250/:252）| relation 双向，或 `bcs_friendships` | 旧版 Human DM（create.rs:475 → `ensure_human_can_dm_bot`，:255）；先判 `can_manage` |
| G-8 | create.rs:493/495 | 同 G-4 | 旧版 Bot 发起 DM（caller→target）|
| G-9 | `application/v1/bcs-app-group/src/authorization.rs:200`（`ensure_collaboration_eligible`，:163）| `try_are_friends(principal, bot)` | v1 `create_dm`（bcs-app-group create.rs:430）；顺序：hidden → 自己或 public → Human `can_manage` → 好友 |
| G-10 | `application/v1/bcs-app-session/src/authorization.rs:480`（`anchor_reaches_bot`，:460；外层 :408、:445）| `try_are_friends(anchor, bot)` | 锚点为 {principal, group.driver, group.originator}；调用方 bcs-app-session lib.rs:658 |
| G-11 | `services/bcs-edge-permission/src/connect/lifecycle.rs:56` | `has_friend_edge(caller,to_bot)` | Connect 幂等：命中即返回 Approved，不再建边 |
| G-12 | lifecycle.rs:290 | `has_friend_edge`（仅 Human）| 重复批准历史请求时的保护 |
| G-13 | connect.rs:878 | `has_friend_edge`（仅 Human）| 旧接口同步时短路 |
| G-14 | `services/bcs-friend/src/core/friend_request_core.rs:88` | `are_friends` | 旧版好友申请：已是好友就直接返回 |

## 3. 列表与标记（不直接放行，但有语义或可见性影响）

| ID | 调用点 | 谓词 | 影响 |
|---|---|---|---|
| L-1 | `services/bcs-bot/src/application/bot_helpers.rs:56` | `FriendCore::list_friends(requester)` | 组织发现：不可见的 bot 只要是好友就显示（:72-74），**属于可见性门禁** |
| L-2 | `services/bcs-bot/src/core/candidate_search_core.rs:97/160` → `bcs-bot-store/src/persistent_repo/control_plane.rs:194/200` | 旧表 `list_friends` | Collaboration 候选池为 `public OR friend`，**决定能拉谁进群** |
| L-2 | `services/bcs-bot/src/application/bot_query.rs:283`（edge `list_friends`）/ `:289`（旧表回退）| 并集 | bot search 的 `is_friend` 和 `friendship` 过滤 |
| L-3 | bot_query.rs:418 | 旧表 `list_friends(collaborate_bot)` | 发现页的 `is_friend` 标记 |
| L-3 | `services/bcs-bot/src/application/actor_directory.rs:67/157` | 旧表 `list_friends` | Actor 目录的 `is_friend` |
| L-4 | lifecycle.rs:788（`list_friends`）、:810（paginated）、:826（Human）| 并集 | Connect 好友列表 |
| L-4 | `services/bcs-edge-permission/src/connect_friend_list.rs:23/67`、`application/v1/bcs-app-bot/src/candidate_friends.rs:36`、`application/v1/bcs-app-invitation/src/lib.rs:882` | paginated 并集 | v1 好友和候选列表 |
| L-4 | `services/bcs-friend/src/application/friends.rs:195`；HTTP `adapters/http/bcs-http/src/routes/friends.rs:252`、`friend_connections.rs:202/221` | 旧表或 Connect 列表 | 旧版好友列表 |

## 4. 写路径

| ID | 位置 | 行为 | 问题 |
|---|---|---|---|
| W-1 | connect.rs:667 `build_connect_edges`（:683 正向，:707 反向）| 两次独立 upsert，`ensure_default_profile` 夹在中间 | 非原子；反向写失败就留下半边 |
| W-2 | lifecycle.rs:538 `revoke_friend`（:563 正向，:583 反向）| 逐条无条件 `revoke_grant` | 非原子；不分来源，两个方向都撤 |
| W-2b | lifecycle.rs:639 `revoke_friend_as_owner`（由 `application/v1/bcs-app-invitation/src/friend_roster.rs:68` 调用）| 收集两个方向的有效 default 边，交给 `revoke_relation_if_active`（edge_grants.rs:416）：一个事务，带 stop-on-no-rows 赢家令牌 | 原子；但只有单向时也会把那一条撤掉，与"非 Both 时删好友返回 `not_friends`"冲突。可作为 `dissolve_pair` 的基础（2026-12-07 补充）|
| W-3 | friend_core.rs:107 `add_friendship`（由 friend_request_core.rs:101/177 调用）| 依次写旧表 → relation（失败报错，但旧表已写入）→ edge 同步（失败只打 warn）| 三份数据可能不一致 |
| W-4 | friend_core.rs:191 `remove_friendship`、:144 `remove_all_friendships` | 旧表优先；relation 失败只打 warn | 同上 |
| W-5 | connect.rs:134 / :156（writeback add / remove）| Bot↔Bot 镜像失败只打 warn，Human 镜像失败返回错误 | 导致 DA-3 |

## 5. 已核对、不需要改造的位置

- 群内派发：`bcs-message-flow/src/native_task.rs`、`bot_event/coordination.rs`、`bcs-routing/src/core/router.rs`、`caller_dispatch_pipeline.rs` 都没有关系判断，以群成员资格为准。
- 状态机：只有 group driver 能启动 run（`services/bcs-collaboration-runtime/src/runtime/access.rs:148`）；节点消息由 BCS 系统发送方投递（`runtime/events.rs:214/305`）；节点 assignee 通过 binding 解析为 session 参与者（`runtime/bindings.rs:90`、`start.rs:286`）。
- `bcs-collaboration-draft`、`bcs-collaboration-template` 和 `application/v1/*` 中，除了上面已列出的调用点，没有其他关系谓词。
- `services/bcs-eventing/src/resource_authorizer.rs:214` 是测试函数名里的 `is_authorized`，与此无关。

## 6. 与建群策略相关的现有校验

- `validate_participants_for_strategy`（`bcs-group/.../management/mod.rs:577`）：MW 要求恰好一个 Manager。
- `validate_human_constraints`（mod.rs:597）：Chat 和 SM 中 Human 只能是 consultant 或 observer；MW 中 Human 只能是 worker 或 observer；driver 必须是 bot。
- `ensure_manager_worker_accepts_participants`（guards.rs:196）目前是空实现，可以作为 §4.3 MW 约束的落点。
- `GroupStrategy::lead_role`（`contracts/bcs-domain/src/group.rs:587`）：Chat 和 SM 为 Driver，MW 为 Manager。

## 7. 2026-12-07 补充核对

回应 [`feedback.md`](feedback.md) §6 后补查的代码事实，基线同上。

- **`collaboration_owner` 也能拒绝**：`services/bcs-bot/src/core/collaboration_policy.rs:5` `enforce_owner_scope` 可以返回 Forbidden，因此它是拒绝门，不只是放行捷径。§2 G-1 的顺序描述照旧，但谓词改造要保留这一拒绝分支。
- **批准流程不是原子的**：lifecycle.rs:318-362 依次建边 → `backfill_edge_id` → 正向 `decide` → 反向 `decide`。`decide`（`services/bcs-edge-permission-store/src/requests.rs:337`）的条件是 `WHERE request_id = ? AND env = ?`，没有 `status = 'pending'`。
- **事务原语够用**：`DbTransactionStep::ExecuteChecked { statement, expected_affected_rows }`（`plugin-api/bcs-db-api/src/transaction.rs:297`）影响行数不符时整笔回滚；`with_transaction_stop_on_no_rows`（:174）在某步零行时停止并提交已执行的前缀。前者适合"补齐缺失方向、失败保持原状"，后者是 W-2b 的赢家令牌用法。
- **退役与恢复**：
  - 退役只撤 owner/manager 边：`revoke_authority_edges_statement`（`services/bcs-edge-permission-store/src/authority/lifecycle.rs:334`），调用方 `services/bcs-bot-store/src/persistent_repo/retirement.rs:250`、`bot_provider_storage.rs:334`。Provider 路径的 `delete_provider_bot`（bot_provider_storage.rs:682）只把 `is_deleted` 置 1（:691），保留 `provider_id` 和 `provider_bot_ref`，不动任何边。
  - 恢复只删 owner/manager 边（`bot_provider_reactivation.rs:115-119`），所以 profile 边在退役期间保持 approved，恢复后会原样生效。
- **读路径有写**：`admission.rs:101` 在准入判断里调用 `ensure_default_profile`，可能为没有 default 的 bot 新建一条。
- **`upsert_revision` 没有生产调用方**：`services/bcs-edge-permission-store/src/profiles.rs:154` 只被 `test-support/bcs-test-support/src/contract/repo/permission_profile.rs:64` 的契约测试调用；生产中没有"default profile 换代"的路径。
- **目前没有建 Bot→Bot 单向边的路径**：connect.rs:683/707 成对写；W-2、W-2b 两个方向一起撤；ETL（`apps/bcs/migrations/etl/full_etl_friend_migration.sql:172-206`）从 `bcs_friendships` 成对写 default permission_profile 边。因此 P4 上线前 DA-1 命中的每一行都是失败残留或人工写入。
