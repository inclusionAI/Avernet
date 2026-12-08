# BCS Legacy Friendship Retirement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task; use superpowers:subagent-driven-development only if the user explicitly asks for delegation. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 删除 BCS 旧好友业务链路、6 个旧 V1 操作和两张旧表的运行时依赖，保留由边权限实现的新接口和非 V1 兼容接口。

**Architecture:** 应用和 Core 通过 `bcs-service-api` 的 `EdgeGrantRepoPort` 使用同一个可失败的好友谓词；SQL 查询在 Store 层组合，Connect 仍负责所有好友写入。先切读者和公开 API，再拆旧 Store/镜像，最后追加删表迁移并让当前 SQLite bootstrap 跳过旧对象。

**Tech Stack:** Rust / Cargo / Axum、SQLite / MySQL（OceanBase 兼容链）、BCS OpenAPI / Gateway 发布快照、Frontend Nextgen TypeScript / Jest、Singlebox。

---

设计依据：[spec.md](spec.md)。业务基线 `bdf4e42a9d`；实施工作分支 `cleanup/bcs-retire-legacy-friendship`，不提交到 `dev`。线上历史关系已迁移由用户确认，不设计回填。所有命令从仓库根执行，除非命令内 `cd`。只用可丢弃 DB 和隔离 Singlebox 环境；**本计划不授权触碰线上库或推送**。施工前读 [BCS AGENTS](../../AGENTS.md)、[开发规则](../../../../docs/agents/development.md) 和 [迁移说明](../../migrations/README.md)，用 TDD；禁止全局 `cargo fmt`。计划按 **1 → 2/3 → 4 → 5 → 6 → 7** 执行；2 和 3 都完成才可拆镜像，5 未过不得删表。前置提交用于评审，不能当作可混合发布的开关。

## 文件与职责

下表 `BCS/` 指 `apps/bcs/`；下文测试命令使用实际路径。

| 切片 | 文件边界 | 阶段成果 |
| --- | --- | --- |
| 1. Edge 查询 | `BCS/crates/service-api/bcs-service-api/src/port/repo/edge_grant.rs`；`BCS/crates/services/bcs-edge-permission-store/src/{edge_grants,mapping,memory}.rs` 和新 `friend_queries.rs`；`BCS/crates/services/bcs-edge-permission/src/connect/lifecycle.rs` | 严格 pair/batch/list；内存注册与 Connect 共用 profile；首次 breaking 签名变更同步升 major。 |
| 2. 协作准入 | `BCS/crates/services/bcs-group/src/application/management/{mod,guards,create,operations}.rs`；`BCS/crates/application/v1/bcs-app-{group,session}/src/{lib,authorization}.rs`；`BCS/crates/services/bcs-message-flow/src/a2a_chat/mod.rs` | Group、DM、Session、A2A 只用 live edge 好友判断；保留非好友策略。 |
| 3. 发现 | `BCS/crates/services/bcs-bot/src/{application/{actor_directory,bot,bot_helpers,bot_query},core/{candidate_search_core,bot_core}}.rs`；`BCS/crates/services/bcs-bot-store/src/{memory_bot_repo_port,persistent_repo/mod,persistent_repo/bot_repo_port}.rs`；`BCS/crates/adapters/http/bcs-http/src/routes/actors.rs` | 搜索和计数不读旧表，失败不返回假空/部分结果。 |
| 4. 旧 V1 | `BCS/crates/adapters/http/bcs-api-http/src/v1/{common/state,openapi/mod,openapi/routes/friendship,openapi/dto/friendship}.rs`；`BCS/crates/service-api/bcs-service-api/src/application/v1/friendship.rs`；`BCS/crates/application/v1/bcs-app-invitation/src/lib.rs`；Frontend/Gateway 契约 | 六个旧操作不再挂载/发布，保留实际仍用的接口。 |
| 5. 镜像与旧实现 | `BCS/crates/services/bcs-friend{,-store}/`；BCS `service-api`、`bcs-edge-permission{,-store}`、`bootstrap/bcs/src/server/`、relation 服务和 CI 测试依赖 | 双向撤销与请求决定原子提交后再拆镜像；新二进制可用含旧表的 schema，但旧表不再同步。 |
| 6. Schema | `BCS/crates/services/bcs-db-migrations/src/lib.rs` 与新 migration helper；`BCS/migrations/{sqlite,mysql}/` 新版；`BCS/crates/tools/bcs-admin/src/migrate_mysql_chain_tests.rs` | 新 SQLite 不创建旧表；存量迁移删除并不重建；远端历史可回放。 |
| 7. 交付 | `BCS/scripts/e2e-test/`、Singlebox、owner docs、契约与依赖检查 | 本地链路和发布验收证据，不改变生产状态。 |

## Task 1：在边权限 Store 内收敛好友查询

- [ ] **先补测试**：在 `apps/bcs/crates/services/bcs-edge-permission-store/src/tests/human_friend_bots.rs` 的 fixture 旁新增 `src/tests/friend_peers.rs`，用真实 SQLite／`MemoryEdgeGrantStore` 跑同一矩阵。沿用 `tests/authority_batch_cost.rs` 的 `CountingDb` 模式，新建 `tests/friend_read_cost.rs`；只计真正发出的 edge/profile SQL，能让第 N 次 `query` 返回真实 DB 错误。

  ```rust
  // fixture 分别写入：A→B active default，C→A active default，
  // A→"B " revoked，A→"b" non-default，other env A→D approved，rules A→E。
  let candidates = ["B", "C", "B", "B ", "b", "D", "E"].map(str::to_owned);
  let peers = repo.find_friend_peers("A", "dev", &candidates).await.unwrap();
  assert_eq!(peers, HashSet::from(["B".into(), "C".into()]));
  assert!(repo.has_friend_edge("C", "A", "dev").await.unwrap());
  assert!(!repo.has_friend_edge("A", "D", "dev").await.unwrap());
  assert!(repo.find_friend_peers("A", "dev", &[]).await.unwrap().is_empty());
  ```

  加入 profile 非 active、Human→Bot（两端查询一致）、精确大小写/尾空格、双向去重和 0/1/100/101/257 个 distinct 候选；DB spy 验证批次失败不返回已有部分数据、pair 1 次、批次 `ceil(distinct/100)` 次、返回行数不超本批 distinct。运行 `BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-edge-permission-store friend_`：红灯应为新严格方法缺失，或临时 stub 未满足断言，不接受 fixture 本身损坏。
- [ ] **公开 Rust 契约随首次破坏性修改升版**：基线 `apps/bcs/crates/service-api/bcs-service-api/Cargo.toml` 为 `9.0.0`，本次整体升至 `10.0.0`（若实施基线已变，按实际 major 重新确定）。在同一提交刷新 `apps/bcs/Cargo.lock`，检查 workspace/path 依赖及显式版本约束，避免无关升级。在该 crate 的 `CONTEXT.md` 记录签名、移除项和 consumer 迁移；后续 Task 4/5 的删除计入同一次 breaking 发布，不为中间提交单独发版。Task 7 对最终提交范围跑 API-1。
- [ ] **落 port 签名**：在 `apps/bcs/crates/service-api/bcs-service-api/src/port/repo/edge_grant.rs` 更新原 `has_friend_edge`、`list_friends`（不要另留 bool/Vec 版本），定义唯一的候选批查询。`find_human_friend_bots` 保留既有 Human→Bot 专用过滤，不用弱化成任意双向授权。

  ```rust
  async fn find_friend_peers(
      &self, actor: &str, env: &str, peer_ids: &[String],
  ) -> ServiceResult<HashSet<String>>;

  async fn has_friend_edge(&self, actor: &str, peer: &str, env: &str) -> ServiceResult<bool> {
      let ids = [peer.to_owned()];
      Ok(self.find_friend_peers(actor, env, &ids).await?.contains(peer))
  }

  async fn list_friends(&self, actor: &str, env: &str) -> ServiceResult<Vec<String>>;
  ```

- [ ] **实现 SQL / Memory**：从 `mapping.rs::friend_list_statement` 抽出 `friend_peers_cte(flavor, actor, env, candidate_ids: Option<&[String]>) -> (String, Vec<DbValue>)` 至 `apps/bcs/crates/services/bcs-edge-permission-store/src/friend_queries.rs`，由 `lib.rs` 导出纯 SQL 构造器（Bot Store 已依赖该 crate）。CTE 名固定 `friend_ids(peer_id)`；page、all 和 candidate 都由该 CTE 读。两条分支结构如下；用占位符和 bind values，禁止拼接 actor/peer 值。

  ```sql
  WITH friend_ids AS (
    SELECT g.to_id AS peer_id FROM edge_grants g
      JOIN permission_profiles p ON p.id = g.grant_ref_id
        AND p.env = g.env AND p.bot_id = g.to_id
        AND p.is_default = 1 AND p.status = 'active'
      WHERE g.from_id = ? AND g.env = ? AND g.status = 'approved'
        AND g.grant_kind = 'permission_profile'
        /* bounded lookup: AND g.to_id IN (bound peers) */
    UNION
    SELECT g.from_id AS peer_id FROM edge_grants g
      JOIN permission_profiles p ON p.id = g.grant_ref_id
        AND p.env = g.env AND p.bot_id = g.to_id
        AND p.is_default = 1 AND p.status = 'active'
      WHERE g.to_id = ? AND g.env = ? AND g.status = 'approved'
        AND g.grant_kind = 'permission_profile'
        /* bounded lookup: AND g.from_id IN (bound peers) */
  )
  ```

  保留现有方言二进制 peer 投影；匹配 actor/peer/env/profile owner 时对旧非精确排序规则保留可用索引的谓词，再加精确 residual（参照 `edge_grants.rs::find_human_friend_bots`），不能只修结果排序。不附 `IN` 为全表关系查询的情况仅限已有无分页 API 或 SQL 分页复用；`Some` 只接受非空且不超 chunk 上限。`find_friend_peers` 先用 `HashSet` 去重并稳定化候选，再 `chunks(100)` 执行 `SELECT peer_id FROM friend_ids`，空集合零查询；`list_friends` 用 `ORDER BY peer_id`；`list_friends_paginated` 接回原 count/page projection。内存版复用 `memory.rs::friend_edge_candidates`/default profile 校验，在枚举候选时加可选 peer 过滤，不能在 pair 读路径逐一拉全列表或查其它 peer profile。
- [ ] **统一内存 profile 的状态与装配**：`bcs-bot-store/src/{memory,memory_permission_profile}.rs` 中已有注册事务使用的 profile 记录、ID 分配器和锁。把同一状态作为独立可共享的 profile port 传给 `MemoryEdgeGrantStore` 与 Connect；`server/server_construct.rs` 不再另建 `MemoryPermissionProfileStore`。保持注册与 default profile 一起提交；不能复制记录、另起计数器，或让 BotRepo 与 EdgeStore 互相强引用。
  - 在 `apps/bcs/crates/bootstrap/bcs/tests/integration_friend_connect_store.rs` 经真实内存 server 注册多个 Bot，再以**不同于注册的顺序**创建好友申请，断言 Connect 写入边的 `grant_ref_id` 等于注册侧同一 Bot 的 active default ID。禁止直接 seed 任一 profile。Task 2/3 切换后复用该装配验证 protected Bot 的准入与发现，撤销后两者均不再认作好友。运行 `BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs --test integration_friend_connect_store`；先在基线上确认 ID 不一致使断言失败，再验证共享状态后通过。
- [ ] **更新直接调用方**：`apps/bcs/crates/services/bcs-edge-permission/src/connect/lifecycle.rs` 的 create 检查、历史批准检查、compatibility list 用 `.await?`；`src/connect.rs` 的过渡 forward sync 同步改 signature，Task 5 删除。`apps/bcs/crates/services/bcs-bot/src/application/bot_query.rs` 暂对已注入 Edge 的读取传播查询错误，Task 3 删除 fallback。更新 `apps/bcs/crates/test-support/bcs-test-support/src/edge_permission_noop.rs`、`src/contract/repo/edge_grant.rs` 与 `bcs-bot/tests/bot_search_contract.rs` 的 mock/断言。仅指出真实测试 Noop 返回 `Ok(empty)`；生产装配不得默认为 Noop。不要把 `is_authorized` 改成好友查询。
- [ ] **验收并提交**：`BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-edge-permission-store -p bcs-edge-permission -p bcs-bot`；预期文档化的 DB-dependent ignore 之外通过，记录正常、最大和失败查询数。提交 `refactor(bcs): make edge friendship reads fallible and bounded`。

## Task 2：迁移 Group、DM、Session、A2A 准入

- [ ] **红灯用例**：扩充 `apps/bcs/crates/bootstrap/bcs/tests/human_friend_group_creation.rs`，并在 `apps/bcs/crates/services/bcs-group/tests/management/`、`apps/bcs/crates/application/v1/bcs-app-session/tests/conformance_session_authorization.rs`、`apps/bcs/crates/services/bcs-message-flow/src/a2a_chat/tests.rs` 添加 `edge_only` 用例。用 edge store 直接 seed，不经 Connect 的过渡镜像。保护 Bot 场景先断言无有效边拒绝，再写 default grant 通过，最后撤销且保留旧关系数据时拒绝。Human DM 的负例只写双向 relation（独立反例 fixture）、规则边和旧表行，不期望它们授权。Session 覆盖实际 caller/driver/originator sponsor；A2A 覆盖直接和 queued replay、非好友 private 404/protected 拒绝与读取错误。运行 `BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-group -p bcs-app-group -p bcs-app-session -p bcs-message-flow edge_only`，旧读链应失败；确保过滤器实际选中测试。
- [ ] **换构造和热路径**：上述 core/application 的 `friends: Arc<dyn FriendCoreService>` 换成必需的 `edge_grants: Arc<dyn EdgeGrantRepoPort>`，同时传递构造时确定的环境名。`server/use_case_wiring.rs`、`server/resource_builders.rs`、内存和持久化入口同步注入同一 edge Store；只在这些用途删除旧 friend 参数。不得因删除关系类依赖移除归属或 public 订阅所需的 relation 入口。

  ```rust
  // 先做既有的身份、scope、状态及独立准入判断；这里只替换好友分支。
  let is_friend = self.edge_grants.has_friend_edge(anchor_id, target_id, &self.env).await?;
  // 多候选入口收集需要好友兜底的目标，不能在循环内逐个查 profile。
  let friends = self.edge_grants.find_friend_peers(anchor_id, &self.env, &targets).await?;
  let permitted = friends.contains(target_id);
  ```

  - `management/create.rs` 按真实 originator / acting Bot 收集剩余候选，在校验的目标顺序应用结果，保持订阅与持久化发生在校验之后；`operations.rs` 等单目标路径走 pair。`guards.rs` 删除 `has_bidirectional_relation_or_friendship`，Human DM 在 `can_manage`、public 等原有独立条件后用 live edge；未启用的 friend Connect 不走旧表。
  - V1 Group 的 `ensure_collaboration_eligible` 使用实际 principal；V1 Session 的 `anchor_reaches_bot` 保留 anchor 顺序及去重、有权 sponsor 即短路；一批 Bot 则按 anchor 对尚未允许的 Bot 批查。`ServiceError` 走 `map_service_error`，不得 `unwrap_or(false)`。
  - A2A `ensure_target_reachable`、`ensure_organization_target_reachable` 只替换依赖好友的分支并向上传递错误；两者的 private/protected 策略原本不同，保留该区别。确保 `dispatch.rs` 与 queued admission 复用 guard，不在 adapter 另做判断。
- [ ] **验收并提交**：跑 Task 2 红灯命令、`BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs --test human_friend_group_creation`，再跑四个受影响 Cargo 包的不加过滤全量用例。补 Group 多成员和 Session 多 anchor 的真正 edge 查询计数；归属、可见性和非好友协作既有用例不得退化。提交 `refactor(bcs): authorize collaboration friendship through edges`。

## Task 3：切换 Actor/Bot 列表、发现和推荐

- [ ] **红灯用例**：在 `apps/bcs/crates/services/bcs-bot-store/tests/conformance_bot_control_plane_repo.rs` 的 legacy name/cooperatable 用例新增 edge-only 对照（可建 sibling test）；先 seed public/protected/private/hidden/已删除/Human/自身候选和多页数据，保护 Bot 只存在 edge。保持当前 endpoint 各自的隐私和 hidden 规则，不在这一步统一产品筛选。两页和越界页的 `total` 必须是过滤后总数，`is_friend` 随 live edge 撤销即时变化，旧镜像不影响结果。补 `apps/bcs/crates/services/bcs-bot/tests/{candidate_search_core,bot_search_contract}.rs` 的推荐、name fallback 与失败用例。在 `apps/bcs/crates/adapters/http/bcs-http/tests/` 的 actor 路由契约覆盖有效空结果与 DB 失败返回非 2xx。

  ```rust
  // 对单独 fixture：protected-peer 只由 A↔peer 边可发现；public-peer 无需好友。
  assert_eq!(total, 2);
  assert_eq!(page_bots.len(), 1);
  assert_eq!(oob_total, 2);
  assert!(oob_bots.is_empty());
  assert!(recommend.result.hits.iter().any(|hit| hit.bot.bot_uuid == "protected-peer" && hit.is_friend));
  ```

  `BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-bot-store -p bcs-bot -p bcs-http edge_only` 应在旧表读取的列表/推荐或失败传播断言失败；所有新增 test 名含 `edge_only`。
- [ ] **替换 SQL read model**：`apps/bcs/crates/services/bcs-bot-store/src/persistent_repo/mod.rs::list_bots_by_name_and_cooperatable_with_impl` 不再读取 `bcs_friendships`。取 Task 1 `friend_peers_cte` 无候选参数的集合；page/count 都使用下列 join 和同一组 WHERE（显示为 fragment，原 visibility、组织 scope、name LIKE、status、ordering 保留）：

  ```sql
  LEFT JOIN friend_ids f ON f.peer_id = b.bot_uuid
  -- page: f.peer_id IS NOT NULL AS is_friend
  -- cooperatable_only: b.visibility = 'public' OR f.peer_id IS NOT NULL
  ```

  对 MySQL/SQLite 使用配对的精确 ID 表达式，不用非精确 collation 把其他 ID 连进来。新查询使用原来的两次 DB 往返做 page/count；不要先查全量好友再送进 SQL 分页。将 `list_bots_by_name_and_cooperatable_with` 的 store/core 层签名改为 `ServiceResult`；删除 `_friend_uuids` 参数；内存 `MemoryBotRepo` 通过必需的 `EdgeGrantRepoPort` 读同一个 `MemoryEdgeGrantStore`。按“Task 1 的注册 profile 共享状态 → edge store → registry”装配，让 Bot Repo 与 Connect 使用同一份 grant 数据；现有不相关的测试 builder 可只在 fixture 内提供独立、空的 edge repo。查 `memory_bot_repo_port.rs`、`persistent_repo/bot_repo_port.rs` 及 core bridge 是否还有 `warn + empty`。
- [ ] **替换应用 reads**：`actor_directory.rs::list_actors` 直接走上述分页；`candidate_search_core.rs` 的 name fallback 不再读全量好友，推荐成功后仅对候选 ID `find_friend_peers`。`bot_helpers.rs` 和 `bot_query.rs` 按当前候选或现有控制面的确切 filtering 输入获取实时好友集合；`/bots/search` 删除 fallback，正常装配把 `EdgeGrantRepoPort` 作为必需依赖。V1 已授权 candidate search 不更换策略；删 `apps/bcs/crates/application/v1/bcs-app-bot/src/lib.rs` 中不再使用的旧 `friends` 构造参数。同步在 `apps/bcs/crates/bootstrap/bcs/src/server/{resource_builders,use_case_wiring}.rs` 将 candidate 装配接到共享 edge Store。更新 `apps/bcs/crates/service-api/bcs-service-api/src/{application/actor_directory,core/candidate_search,core/registry}.rs` 和 `apps/bcs/crates/service-api/bcs-service-api/src/port/repo/bot.rs` 对应签名；Actor 路由的成功投影不改，以现有 `HttpAdapterError` 映射实际 `Err`。

  ```rust
  let friend_ids = self.edge_grants.find_friend_peers(actor_id, &self.env, &candidate_ids).await?;
  let is_friend = friend_ids.contains(&bot.bot_uuid);
  // ActorDirectoryService: Result/ServiceResult 返回值直接进入既有 adapter error map。
  let result = state.services.actor_directory.list_actors(command).await?;
  ```

- [ ] **验收并提交**：重复 Task 3 红灯命令，再跑 `BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-bot-store -p bcs-bot -p bcs-app-bot -p bcs-http`；重跑 Task 1 的内存 bootstrap 测试，断言同一好友在准入与协作搜索中均随撤销失效。真实 MySQL 在 Task 6 回归 page/count 计划和精确匹配。提交 `refactor(bcs): move actor and bot discovery off legacy friendships`。

## Task 4：下线旧 V1 Friendship API 与 Nextgen 残留

- [ ] **红灯用例**：在 `apps/bcs/crates/adapters/http/bcs-api-http/tests/friendship_routes/` 用现有有效 authenticated fixture 加 `retired_friendship_routes_are_not_mounted`：用 GET/DELETE/POST 测 spec §2 对应 6 组合，提供合法 body，断言 404，确保不是 401 或 403 造成假阳性。将 `apps/bcs/tests/openapi/test_contract.py` 中旧 expected ops 移到禁止集合，并保留对新 operation inventory 的精确检查。

  ```python
  prefix = "/openapi/v1/collaboration"
  for suffix in ("/bots/{bot_uuid}/friendships",
                 "/bots/{bot_uuid}/friendships/{friend_bot_uuid}",
                 "/bots/{bot_uuid}/friend-requests",
                 "/friend-requests/{request_id}/accept",
                 "/friend-requests/{request_id}/reject"):
      assert prefix + suffix not in paths
  ```

  `BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-api-http retired_friendship_routes_are_not_mounted` 和 `uv run --with pytest --with pyyaml pytest apps/bcs/tests/openapi -q` 在旧 router/paths 上应失败。
- [ ] **删除唯一的旧 V1 装配**：删除 `apps/bcs/crates/adapters/http/bcs-api-http/src/v1/openapi/{routes,dto}/friendship.rs` 及两个 `mod.rs` export；`openapi/mod.rs` 移除 `.merge(routes::friendship::router())`，`v1/common/state.rs::ApiState::new` 去掉 `friendship_service`。`apps/bcs/crates/service-api/bcs-service-api/src/application/v1/{friendship,mod}.rs` 删除独占契约和 re-export；`apps/bcs/crates/application/v1/bcs-app-invitation/src/lib.rs` 删除旧 `impl FriendshipService`、`friends`、`legacy_friend` 字段/构造参数和独占 helper。`apps/bcs/crates/bootstrap/bcs/src/server/resource_builders.rs` 只保留邀请和 `.with_friend_connection_service(invitation_service)`；两个 bootstrap 调用点和 `rg -n 'ApiState::new\(' apps/bcs/crates` 的测试调用方同步修改。不要删除 `EdgeConnectFriendService` 和非 V1 `FriendService`。
- [ ] **验证退役不等于换权限或作废请求**：用 authenticated HTTP fixture 向保留 DELETE 显式传 Bot `actor`；只有 Manager 权限者获 403 且关系不变，当前 Owner 能移除；不传 `actor` 的 self 语义另测。退役说明写明“能管理任一端”不再足够，不新增权限兼容分支。
  - 删除旧路由前，以基线旧 V1 POST 和隔离 SQLite 库生成升级 fixture：两组不同 Actor 对各建一条正向 pending，保存原 ID，同时在第三对 Actor 上构造仅旧表存在的 pending。保留可复现的生成步骤或等价的最小行 fixture（与基线返回的 ID、行结构核对），不在新 router 重挂旧 handler。Task 6 负责升级后以新 HTTP 接口消费这份 fixture。
- [ ] **移动有用的回归**：`apps/bcs/crates/adapters/http/bcs-api-http/tests/{api_auth_boundary,friendship_routes}.rs` 把共通认证和 receiver 权限断言迁到 `friend-connections`，保留已覆盖 roster 与 cancel 的 fixture；`apps/bcs/crates/bootstrap/bcs/tests/integration_friend_connect_store.rs` 用新 endpoint 读写，继续验证非 V1 与新 endpoint 同源。`apps/bcs/crates/application/v1/bcs-app-invitation/tests/v1_invitation_friendship_service.rs` 删除旧分页/类型测试，只迁仍适用的鉴权、通知及邀请行为。不要删除供新路由复用的整个测试目录。
- [ ] **清前端和 OpenAPI**：删 `apps/frontend-nextgen/src/services/backendApi/collaboration/collaborationFriendRequestController.ts` 及 `../index.ts` 的导出；同目录 `collaborationBotController.ts` 去掉 `listBotFriendships`、`createBotFriendRequest` 及独占依赖。删除 `apps/frontend-nextgen/src/services/workspace/collaborationCandidateService.ts::sendFriendRequest`，保留 `listFriends` 的新读链。更新 `apps/frontend-nextgen/test/services/{backendApi/collaborationControllers,workspace/collaborationCandidateService}.test.ts`；在广场/roster 既有验证中钉住 `/friend-connections` 请求。改 `apps/bcs/api-contracts/v1/{openapi.yaml,openapi/friendships.yaml,domain-models.yaml}` 只删旧操作和无引用 schema。根据实际快照文件重新生成，不手改 JSON 内容：

  ```bash
  uv run --with pyyaml python apps/bcs/scripts/dump_openapi.py \
    --root apps/bcs/api-contracts/v1 apps/gateway/configs/schemas/bcn.openapi.json
  uv run --with pytest --with pyyaml pytest apps/bcs/tests/openapi -q
  BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked \
    -p bcs-api-http -p bcs-app-invitation
  BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked \
    -p bcs --test integration_friend_connect_store
  (cd apps/frontend-nextgen && npm run typecheck && npm test -- --runInBand \
    test/services/backendApi/collaborationControllers.test.ts \
    test/services/workspace/collaborationCandidateService.test.ts \
    test/services/workspace/botFriendConversationService.test.ts \
    test/services/workspace/managedBotConversationService.test.ts \
    test/services/collaborationSquare/collaborationSquareApiAdapter.test.ts)
  ```

- [ ] **提交**：六个旧操作缺失及所有新接口、邀请、兼容 HTTP 跨面用例通过，提交 `refactor(bcs): retire superseded v1 friendship operations`。

## Task 5：移除双写、旧 Store 和构造路径

- [ ] **红灯用例**：修改 `apps/bcs/crates/bootstrap/bcs/tests/integration_friend_cutover.rs`：此阶段利用单独的临时 SQLite 文件，先启动 BCS，随后在测试内移除两张兼容表，再以 live Human→Bot 申请、批准、列出、撤销、重试来检查运行时。如果旧 writeback 还在，Human 路径必须先红（仅 Bot↔Bot 可能因为 best-effort 隐藏故障）。用 `apps/bcs/crates/services/bcs-edge-permission/src/tests/{connect_lifecycle,friend_cutover}.rs` 验证 route 操作仍不能决定仅旧表 ID、已批准请求重放不复活边、实际边写错误仍传播。不要把 `DELETE FROM bcs_actor_relations WHERE is_creator=0` 用作任何 fixture 清理。

  ```rust
  // 临时库专用；Task 6 改为干净启动后的不存在断言。
  db.execute(DbStatement::new("DROP TABLE IF EXISTS bcs_friendships")).await.unwrap();
  db.execute(DbStatement::new("DROP TABLE IF EXISTS bcs_friend_requests")).await.unwrap();
  // HTTP 驱动 Human connect/approve 后断言列表有目标；撤销后对同一 ID replay，列表仍无目标。
  ```

  `BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs --test integration_friend_cutover` 先失败于旧写回。
- [ ] **先补撤销故障测试，再改 self/Owner 共用的 Store 操作**：在 `bcs-edge-permission` 的 `connect_lifecycle` 和 Store conformance 中为 Bot↔Bot 准备两条有效 default 边及一条非好友边。对 self、Owner 分别模拟读取反方向失败（整句查询实现则注入查询错误或第二行解码错误），再模拟中途写失败。断言调用返回错误、两向边和非好友边未变、无成功通知或撤销 Auth Sync；HTTP 不得返回 2xx。另测单向好友、两向好友和确实无边的幂等返回。
  - 在 `bcs-service-api` 的 edge port 定义按 `(env, actor, peer)` 撤销并返回**实际发生变更的 ID**的严格操作。SQL Store 用同一事务识别并撤销两向符合 Task 1 谓词的边，候选集有界，使用稳定顺序和条件更新；错误回滚整次操作。Memory 在同一临界区作等价变更。self 与 Owner 都调用此操作；不得靠 `get_default_profile_id: Option` / `list_active_grants: Vec` 拼部分结果再逐条 revoke。Owner 通知仍仅由实际完成撤销的一方触发。
- [ ] **先复现迟到审批，再让请求决定与写边一起提交**：在 `connect_lifecycle` 用屏障（不用 sleep）使同一合法接收方的两次批准 A/B 都读到同一正向 pending；暂停 B，让 A 批准并完成、再撤销，最后释放 B。断言原请求保持已批准历史、没有有效好友边、B 未触发额外 Auth Sync/通知；另起新请求仍能加回。先验证基线会在此交错中复活边；再给原子操作注入写边或回填失败，断言请求仍 pending、没有半条边或反向行的部分决定。覆盖 Human→Bot 和 Bot↔Bot；同一 Store 契约在内存与 SQLite 跑，在 Task 6 的真实 MySQL 链复验竞争与回滚。
  - 在 `bcs-service-api` 增加 Connect 请求决定的持久化契约，由 `bcs-edge-permission-store` 实现；Connect 保留接收方、请求种类及生成反向行校验。SQL 在同一事务内以 `(env, request_id, request_kind=connect, status=pending)` 条件更新抢占正向决定；仅命中者写入/激活边、回填 ID 并决定该请求对应的生成反向行。reject/cancel 也须以 pending 为条件，避免旧读覆盖已提交的决定。未命中则严格读取已提交状态，按原接口幂等或冲突语义返回，不写边；读取失败向上传递。内存 request/grant 使用同一原子变更边界；SQL 不靠进程锁。存储步骤失败则整笔回滚；仅成功改变状态的一方在提交后触发既有审批副作用。记录批准及撤销在成功、竞争和失败时的 SQL 轮次、行数与锁定范围。不要先提交状态再写边，也不要先 upsert 边再判断谁赢。
- [ ] **拆生命周期镜像**：`apps/bcs/crates/services/bcs-edge-permission/src/connect.rs` 去掉 `friendship_writeback` 字段、builder、两个 helper、`impl EdgePermissionFriendSyncService`；`src/connect/lifecycle.rs` 去掉 add/remove/repair hook，以及仅供补旧 mirror 的探测。保留上述严格撤销、决定事务和提交后的 Owner 通知与 Friend Auth Sync；移除镜像不能绕过这些写入边界。阅读以往依赖 writeback 副作用的测试，迁剩余语义到真实 edge 请求，不把以前镜像写失败的断言当成权威写失败测试。
- [ ] **拆旧类型/持久化**：从 `apps/bcs/crates/bootstrap/bcs/src/server{.rs,/server_construct.rs,/server_infrastructure.rs,/use_case_wiring.rs,/resource_builders.rs}` 和 `apps/bcs/crates/service-api/bcs-services-container/src/{services,test_support}.rs` 移除余下旧字段、store/core 构造、`FriendshipWritebackPort` 注入与 `services.friend`。删除 `apps/bcs/crates/services/bcs-friend/`、`bcs-friend-store/`；同步删除 `apps/bcs/crates/service-api/bcs-service-api/src/{core/friend,port/repo/friend,port/friendship_writeback}.rs` 中独有接口及 re-export；先用 `rg -n` 核对类型是否被兼容 DTO 重用再删除。移除 relation 在 `src/core/actor.rs`、`src/port/repo/relation.rs` 和 `bcs-relation{,-store}/src/` 的四个好友镜像方法；保留 owner/subscription。将 `apps/bcs/crates/bootstrap/bcs/tests/{integration_friendship,human_friend_dual_write_integration,human_actor_orthogonality_integration}.rs` 中仍有效的身份、通知、协作测试改为 edge fixtures；仅移除旧 Store 独占部分。
- [ ] **依赖与 gate**：删 `apps/bcs/Cargo.toml` workspace entries 和每个 crate 的正常/dev dependency，刷新 `apps/bcs/Cargo.lock`，检查无无关升级。处理 `apps/bcs/crates/test-support/bcs-test-support/src/{noop,contract/core/mod}.rs` 和本地 fake；单纯 Noop 测试替换成同一个 edge fixture。更新 `apps/bcs/scripts/ci/check-store-boundaries.sh`、`apps/bcs/scripts/ci/tests/checker_scope_regression.sh`、`apps/bcs/scripts/e2e_coverage.sh`：用仍存在的真实 service target 验证 checker 缺目录失败，不降低覆盖要求。
- [ ] **验收并提交**：运行 `BCS_STATIC_VERSION=1 cargo check --manifest-path apps/bcs/Cargo.toml --locked --workspace --all-targets`，重跑 Tasks 1–5 相关套件，尤其 `-p bcs-edge-permission --test friend_auth_sync_triggers` 与 bootstrap 的 edge-only cutover。以下查找在正常 Rust 运行时代码中应无匹配；仅历史 DDL 和迁移/反例 fixture 有旧表名。提交 `refactor(bcs): remove legacy friendship stores and mirror writes`。

  ```bash
  rg -n 'FriendCoreService|FriendRequestCoreService|FriendRepoPort|FriendRequestRepoPort|FriendshipWritebackPort|EdgePermissionFriendSyncService|DbFriendStore|MemoryFriendRepo' apps/bcs/crates
  rg -n 'bcs_friendships|bcs_friend_requests|friendships\.json|friend_requests\.json' apps/bcs/crates singlebox
  ```

## Task 6：新增退役迁移，阻止 SQLite bootstrap 重建

- [ ] **红灯一：首次启动不创建**。新建 `apps/bcs/crates/services/bcs-db-migrations/src/migrations/retire_legacy_friendship_tests.rs`，在 `src/lib.rs` 注册 test 模块；`DbPlugin` spy 记录实际 SQL，分别调用当前 `run_sqlite_bootstrap_tables` / `run_sqlite_bootstrap_indexes` 后断言从未执行两表或六个索引的 CREATE（只断言最终 `sqlite_master` 不足以发现先建后删）。从空文件运行两次 `run_sqlite_migrations_with_report`，检查活跃边、请求、profile 与 relation 表存在，旧两表和索引不存在。

  ```sql
  SELECT name FROM sqlite_master
  WHERE (type = 'table' AND name IN ('bcs_friendships', 'bcs_friend_requests'))
     OR (type = 'index' AND tbl_name IN ('bcs_friendships', 'bcs_friend_requests'));
  ```

- [ ] **红灯二：老库升级与中断**。把 `apps/bcs/crates/services/bcs-db-migrations/src/migrations/friend_cutover_tests.rs` 的 no-import 用例迁入上面专项：用冻结 baseline 的历史两表 DDL 初始化专项 fixture，apply 历史版本到退役前，seed 两张旧表／有效及 revoked edge／profile／新 `permission_requests` 状态／归属和订阅行。抓取前序历史的 `(version,name,dialect,checksum)` 和活跃表内容快照。模拟第一张表已经 drop、第二张表未 drop 且新版未记录，应用需成功；另让 DROP 返回错误，断言新版不落成功记录，重试可成功。重开文件两次，校验旧表未重建、旧记录和 edge/profiles/requests/relation 不变。`BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-db-migrations retire_legacy_friendship` 应因旧表仍创建/存在而红。
- [ ] **加版本和 current bootstrap filter**。新增 `apps/bcs/migrations/sqlite/048_retire_legacy_friendship.sql` 和 `apps/bcs/migrations/mysql/050_retire_legacy_friendship.sql`（基线链尾分别为 047/049；落地前重查，若已有新增只调整这两个未提交的新文件名和本任务预期）。每个方言一个文件，内容为：

  ```sql
  DROP TABLE IF EXISTS bcs_friendships;
  DROP TABLE IF EXISTS bcs_friend_requests;
  ```

  SQLite 在 `apps/bcs/crates/services/bcs-db-migrations/src/lib.rs` 的 registry/body/checksum 注册同一文件：`SqliteMigration { version: 48, name: "retire_legacy_friendship" }`；每个非空 statement 通过 `db.execute(...).await?` 执行后才记成功，`sqlite_migration_checksum` 对 48 计入该文件字节，保持 47 及以前算法不变。不改 `migrations/baseline.rs` 及历史 `.sql`。在新 `migrations/retired_bootstrap_objects.rs` 按明确的表/索引名过滤两个 current bootstrap 阶段，只识别冻结 DDL 的 CREATE 头部（`CREATE TABLE IF NOT EXISTS`、`CREATE INDEX IF NOT EXISTS`、`CREATE UNIQUE INDEX IF NOT EXISTS` 后的对象名），不按 `contains("friend")` 过滤。对象集合为：

  ```rust
  const RETIRED_BOOTSTRAP_OBJECTS: &[&str] = &[
      "bcs_friendships", "bcs_friend_requests",
      "uk_friendships_pair", "idx_friendships_left", "idx_friendships_right",
      "uk_friend_requests_req", "idx_friend_requests_from", "idx_friend_requests_to",
  ];
  // helper 从 CREATE 头部解析 object；两个循环均用同一过滤，test-only 可以运行历史 DDL。
  ```

  退役迁移不对 `bcs_actor_relations` 执行 DELETE，不写入 edge 三表。`apps/bcs/crates/bootstrap/bcs/tests/integration_friend_cutover.rs` 移除 Task 5 启动后的手动 drop，改为正常启动及重启后直接断言上述 `sqlite_master` 查询为空；不 seed 旧数据。迁移版本/计数、package test 硬编码更新必须包含新增版本，不停用原断言。
- [ ] **升级前签发的 ID 经新接口仍可用**：在独立的 bootstrap 升级测试中打开 Task 4 的 predecessor fixture，正常执行 SQLite 退役迁移后启动新服务。接收方用新 `friend-connections/requests/{id}` 的 accept/reject 分别处理两条原 ID，验证状态和边；非接收方仍被拒。仅旧表 ID 返回 404，同一对 Actor 可以创建新申请。用 `BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs --test integration_friend_cutover` 运行，和正常无旧表启动用例分开构造数据。
- [ ] **远端真实链**：扩展 `apps/bcs/crates/tools/bcs-admin/src/migrate_mysql_chain_tests.rs` 的 `full_mysql_migration_chain_applies_and_preserves_history`：
  1. 空库全链验证新尾号与无旧表。对独立的 predecessor→retired 场景应用 `--to 49` 等价 `MigrateArgs`，准备旧表及 edge 数据。
  2. **在首次 DROP 前**，对独立的一对已镜像好友用新服务撤销，确认 edge 已失效而旧表行仍在，记录旧读者会得出相反结论。停止服务后，以此时的活跃表和历史记录为快照，执行第一条 DROP 模拟中断、运行尾部迁移、重跑校验。逐项比较历史名称、校验和及 edge 内容。
  3. 比较完快照后，在独立测试数据上复跑 Task 5 的审批竞争、双向撤销和事务失败契约。在 `apps/bcs/crates/services/bcs-bot-store/tests/candidate_friend_set_mysql.rs` 或同 MySQL conformance 入口验证 精确 ID 匹配下的 page/count、case/trailing-space 和计划。生产执行保留既有 DBA 审核流程；远端绝不在 BCS 启动自动迁移。

  ```bash
  export BCS_STATIC_VERSION=1
  cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-db-migrations
  cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs --test integration_friend_cutover
  (cd apps/bcs && cargo run --locked -p bcs-admin -- db migrate --dialect mysql --check-files)
  # BCS_TEST_MYSQL_URL 只能由执行者设置为独占、可删除的临时 MySQL 库；不打印其值。
  : "${BCS_TEST_MYSQL_URL:?需要空的临时 MySQL 测试库}"
  cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-admin \
    full_mysql_migration_chain_applies_and_preserves_history -- --ignored --nocapture --test-threads=1
  ```

- [ ] **提交**：验证历史 `mysql/001...049`、`migrations/legacy/` 和 SQLite baseline 原文无 diff；两表不存在且没有 bootstrap `CREATE`。真实 MySQL/OceanBase 未测或失败分别写入交付缺口，不能以静态检查替代或宣称可上线。提交 `chore(bcs): retire legacy friendship tables from schema startup`。

## Task 7：端到端验证、脚本归档与发布交接

- [ ] **整理测试和运维入口**：改 `apps/bcs/scripts/e2e-test/oauth/friend_surface.py` 的旧 V1 请求为 `friend-connections`，保留真实登录、received actor 非法/合法决定、状态、解除与重新申请；`apps/bcs/scripts/e2e-test/oauth/README.md` 更新路径和语义。保留 `apps/bcs/scripts/e2e-test/friends.sh` 的非 V1/CLI，用 `owner_friend_roster_story.sh` 走新 DELETE。移除 `apps/bcs/migrations/etl/{full_etl_friend_migration,incremental_reconciliation}.sql` 与 `singlebox/apps/bcs/shadow_compare_friend_checks.py` 的可执行旧入口，`migrations/etl/README.md` 将旧流程标为退役，删断链指令；检查 `phase0_backfill_missing_bots.py` 是否仍有独立消费者，若有保留、不作为此次发布步骤。
- [ ] **Singlebox 无表验证**：用隔离的 stand-alone 数据目录和不冲突端口；检查命令打印的 `[database.sqlite].path` 与目标临时文件一致。下面 SQL 通过 SQLite CLI 的 `-readonly` 执行，不能因为 DB 路径拼错而在新空文件上假通过。

  ```bash
  (
  set -euo pipefail
  scratch="$(mktemp -d)"
  export STANDALONE_RUNTIME_DIR="$scratch/runtime"
  export STANDALONE_OPENCLAW_ROOT="$scratch/openclaw"
  export BCS_PORT=22150  # 执行前确认未占用；所有命令统一读取此变量。
  export BCS_API_BASE_URL="http://127.0.0.1:$BCS_PORT"
  db="$STANDALONE_RUNTIME_DIR/bcs_data/bcs.db"
  trap './singlebox/singlebox.sh stop bcs_bots --bcs-port "$BCS_PORT"' EXIT
  ./singlebox/singlebox.sh start bcs_bots --bcs-port "$BCS_PORT"
  test -s "$db"
  test "$(sqlite3 -readonly "$db" "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('edge_grants','permission_profiles','permission_requests');")" = 3
  test "$(sqlite3 -readonly "$db" "SELECT count(*) FROM sqlite_master WHERE tbl_name IN ('bcs_friendships','bcs_friend_requests');")" = 0
  bash apps/bcs/scripts/e2e-test/e2e.sh -t stories edge_permission
  ./singlebox/singlebox.sh restart bcs --bcs-port "$BCS_PORT"
  test "$(sqlite3 -readonly "$db" "SELECT count(*) FROM sqlite_master WHERE tbl_name IN ('bcs_friendships','bcs_friend_requests');")" = 0
  )
  ```

  若某命令失败也停止该隔离实例，不运行全环境 `clean`。针对 OAuth companion 可独立跑 `BCS_STATIC_VERSION=1 CARGO_TARGET_DIR="$PWD/apps/bcs/target" cargo build --manifest-path apps/bcs/Cargo.toml --locked -p bcs --bin bcs-oauth-e2e --features test-utils` 后执行 `python3 apps/bcs/scripts/e2e-test/oauth/friend_surface.py --binary apps/bcs/target/debug/bcs-oauth-e2e`。正式覆盖走已有 `bash apps/bcs/scripts/oauth_e2e_coverage.sh`/Singlebox CI，不能修改阈值或跳过需要的 gate。
- [ ] **交接回滚分界**：将 Task 6 在 MySQL 首次 DROP 前实测的 edge 与旧表分歧写入交接记录：远端推迟 DROP 不是回滚窗口。以第一笔不再镜像的关系变更为界；若已开放写入且不能证明零变更，按已越界处理。越界或已删表均不得直接回切；需回退则先冻结写流量、独立对账并审查恢复方案。SQLite 的冻结和备份必须在新版本首次启动前完成。
- [ ] **同步知识**：`apps/bcs/migrations/README.md` 写明 no bootstrap/replay 区别、排空旧实例、备份、远端物理退役、重启和回滚限制；`apps/bcs/crates/services/bcs-edge-permission-store/CONTEXT.md` 记录边谓词和实际访问成本；更新 `apps/bcs/{README,CLAUDE}.md` 和 `apps/bcs/api-contracts/README.md` 的路由、crate 列表和导航，撤下指向已删除 owner context 的现行链接，保留历史 spec 记录。
- [ ] **单独验 API-1，不把跳过当通过**：在实现提交完成后，以实际 PR base 和 `HEAD` 为比较范围；基线为 `bdf4e42a9d` 时可用下列命令。`PR_BODY_FILE` 指向本地 PR 描述草稿，含“影响的 consumer”：列出变动的 port/trait、需重编译的 Store、应用、adapter、test-support，以及外部 Rust 实现者的替代调用。保留 `bcs-service-api` 公开项删除/签名变化的 diff 和 major 对比。若缺工具、base 不可读、diff 意外为空或 gate 跳过，记为未验证，不能用 workspace check 或 arch-check 汇总分替代。

  ```bash
  (cd apps/bcs && : "${PR_BODY_FILE:?需要含 consumer 迁移说明的 PR 草稿绝对路径}" &&
    test -s "$PR_BODY_FILE" && cargo public-api --version &&
    BCS_BASE_REF="${BCS_BASE_REF:-bdf4e42a9d}" PR_BODY_FILE="$PR_BODY_FILE" bash scripts/ci/check-public-api.sh)
  ```

- [ ] **发布前验证**：执行以下 gate 与前面各 task 的端到端/前端/真实 DB 命令，确认覆盖测试和证据无缺失。单独记录现有基线失败、环境未运行的测试和真实发布状态；不扩大豁免。生产切换另行确认外部消费者、环境覆盖、旧实例已退出及数据库保留策略，不直接回滚到旧二进制。

  ```bash
  export BCS_STATIC_VERSION=1
  cargo check --manifest-path apps/bcs/Cargo.toml --locked --workspace --all-targets
  cargo test --manifest-path apps/bcs/Cargo.toml --locked \
    -p bcs-edge-permission-store -p bcs-edge-permission -p bcs-db-migrations \
    -p bcs-group -p bcs-app-group -p bcs-app-session -p bcs-message-flow \
    -p bcs-bot-store -p bcs-bot -p bcs-app-bot -p bcs-app-invitation \
    -p bcs-api-http -p bcs-http -p bcs-admin
  bash apps/bcs/scripts/ci/arch-check.sh
  bash apps/bcs/scripts/ci/tests/checker_scope_regression.sh
  uv run --with pytest --with pyyaml pytest apps/bcs/tests/openapi -q
  git diff --check bdf4e42a9d..HEAD
  ```

  核对已改/新增源码物理行数 ≤ 仓库当前上限，复跑 Task 5 残留扫描。将重生成的 Gateway schema 再 dump 到临时文件，`cmp` 快照并检查仅移除相关操作/模型。先记录实测结果再提交 `test(bcs): verify edge-only friendship retirement end to end`，不推送。

## Spec → 验收映射

| Spec 边界 | 验收位置 |
| --- | --- |
| §2 六个旧 V1 操作下线；兼容、新接口和前端继续工作 | Task 4 的路由、Owner/Manager/self 和前端测试；Task 6 的两类请求 ID 升级用例；Task 7 的 OAuth 与 Singlebox。 |
| §3 权威 edge 谓词、失败不放行、成本 | Task 1 的双实现、SQL spy 和注册 profile ID 对照；Task 2/3 的准入/搜索；Task 5 的双向撤销失败和迟到审批；Task 6 的 MySQL 对照。 |
| §4 删除两个旧 crate、镜像和双写 | Task 5 的编译、符号扫描、无表写入和 Auth Sync；Task 1 升 major，Task 7 验实际 API-1 diff 和 consumer 迁移。 |
| §5 未初始化、可重启、历史冻结及线上策略 | Task 6 验证空库、升级、中断及历史链，并在停双写后、DROP 前验证新旧读者分歧，Task 7 验证 Singlebox 并交接回滚边界。 |
