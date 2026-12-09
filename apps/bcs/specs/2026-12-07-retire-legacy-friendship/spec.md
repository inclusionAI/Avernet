# BCS 旧 Friendship 链路退役：只保留边权限

- 状态：已按确认的迁移前提在 PR #4939 实施，未发布。
- 日期：2026-12-07。
- 归属：`apps/bcs`；涉及 Frontend Nextgen、Gateway 契约和 Singlebox。
- 源码基线：Avernet `bdf4e42a9d`。
- 数据前提：**线上好友数据已迁移到边权限模型（2026-12-07 已确认）**。本 PR 只退役旧代码和表，不回填数据，也不以旧表兜底。该确认不代表已在生产执行删表 DDL。

## 1. 目标和边界

[上一轮 cutover](../2026-11-11-edge-friend-cutover/spec.md) 已把非 V1 好友 HTTP 接口切到 `EdgeConnectFriendService` → `ConnectService`。为了兼容剩余协作消费者，Connect 仍回写旧表；V1 旧好友列表、协作准入和部分搜索也仍读旧关系。

本次收敛到一条业务链路：`edge_grants` 与 `permission_profiles` 决定好友关系，`permission_requests` 保存好友申请，Connect 独占好友生命周期。依次迁移消费者、删除旧接口与镜像、退役旧存储；最终不保留 `FriendCoreService` 转接层、双写、旧表 fallback 或切换开关。仅删除 V1 旧 HTTP 路由不足以退役旧表。

不重做生产数据迁移，不导入历史请求，不执行旧 ETL，不恢复只有旧表可见的关系。运行时不识别或修复旧 ETL 的申请格式；Bot↔Bot 批准需要 Connect 创建的一对请求。旧版 Connect 只写入正向 pending 时，发起方可撤回、接收方可拒绝，关闭后任一方可重新申请；不补反向记录，也不授予权限。没有有效边就不是好友；即使旧表有记录，也不能绕过撤销。不改 Bot Authority、非好友授权、组织、Provider scope 或协作规则。不顺带删除老客户端仍使用的非 V1 好友协议，也不删 `bcs_actor_relations` 整表。

## 2. 接口和调用方

### 2.1 删除六个 V1 旧操作

路径省略 `/openapi/v1/collaboration` 前缀。右列是现有操作，不是重定向；调用方使用新操作自己的请求、响应和鉴权契约。

| 退役操作 | 保留操作 |
| --- | --- |
| `GET /bots/{bot_uuid}/friendships` | `GET /friend-connections` |
| `DELETE /bots/{bot_uuid}/friendships/{friend_bot_uuid}` | `DELETE /friend-connections` |
| `POST /bots/{bot_uuid}/friend-requests` | `POST /friend-connections/requests` |
| `GET /bots/{bot_uuid}/friend-requests` | `GET /friend-connections/requests` |
| `POST /friend-requests/{request_id}/accept` | `POST /friend-connections/requests/{request_id}/accept` |
| `POST /friend-requests/{request_id}/reject` | `POST /friend-connections/requests/{request_id}/reject` |

保留 `POST /friend-connections/requests/{request_id}/cancel`。删除旧路由后，认证通过的请求不再匹配旧操作。不为旧好友列表另做基于边的 `created_at` 排序、分页或兼容投影。

调用方迁移有两个不能按路径替换推断的边界：

- **谁能解除关系**：[旧 DELETE](../../crates/application/v1/bcs-app-invitation/src/lib.rs) 接受能管理任一端 Bot 的用户（`can_manage`）。[新 DELETE](../../crates/application/v1/bcs-app-invitation/src/friend_roster.rs) 不传 `actor` 是解除调用者自己的关系；显式传 Bot `actor` 是代 Bot 解除，仅该 Bot 的当前 Owner 可操作。只有 Manager 权限的调用方没有等价替代；发布前确认这类调用已退出，不放宽新接口。
- **哪些请求能继续处理**：按存储而非签发路由区分 ID。只在 `bcs_friend_requests` 中存在的 ID 返回 not-found，也不阻止同一对 Actor 创建新申请。旧 V1 经 [Connect 兼容服务](../../crates/services/bcs-edge-permission/src/connect_friend_service.rs) 创建、已在 `permission_requests` 的有效正向 pending 请求则保留原 ID；切换后接收方可在保留接口继续批准或拒绝，无需重发。生成的反向行不是可独立决定的请求。其他权限工作流的 ID 在好友接口返回 not-found，也不计入好友申请列表或总数。

下线范围：

- 删除 [V1 routes/friendship.rs](../../crates/adapters/http/bcs-api-http/src/v1/openapi/routes/friendship.rs)、对应 `dto/friendship.rs`、[router 注册](../../crates/adapters/http/bcs-api-http/src/v1/openapi/mod.rs) 以及 [ApiState](../../crates/adapters/http/bcs-api-http/src/v1/common/state.rs) 的 `friendship_service` 装配。保留 [friend_connection.rs](../../crates/adapters/http/bcs-api-http/src/v1/openapi/routes/friend_connection.rs)。
- 删除 V1 `FriendshipService`、其独占 command/DTO 和 [bcs-app-invitation](../../crates/application/v1/bcs-app-invitation/src/lib.rs) 中的对应 `impl`、`friends`、`legacy_friend` 注入及独占 helper。保留 `InvitationService`、`FriendConnectionService` 及 Bot Owner roster。
- 更新 [OpenAPI 入口](../../api-contracts/v1/openapi.yaml) 和 [friendships.yaml](../../api-contracts/v1/openapi/friendships.yaml)，只删除旧操作及其独占 schema；保留 Friend Connection 和共享定义。重新生成 [Gateway 公共 schema](../../../gateway/configs/schemas/bcn.openapi.json)，更新 operation inventory 和发布契约测试。

### 2.2 Frontend Nextgen 与非 V1 兼容协议

Frontend Nextgen 的协作广场、工作台好友列表、成员选择和 Bot 好友管理已使用 [collaborationFriendConnectionController](../../../frontend-nextgen/src/services/backendApi/collaboration/collaborationFriendConnectionController.ts)。基线调用证据：[广场创建申请](../../../frontend-nextgen/src/services/collaborationSquare/collaborationSquareApiAdapter.ts)、[广场关系查询](../../../frontend-nextgen/src/services/collaborationSquare/friendConnectionRelationships.ts)、[工作台好友查询](../../../frontend-nextgen/src/services/workspace/collaborationCandidateService.ts)、[Bot roster](../../../frontend-nextgen/src/services/workspace/botFriendConversationService.ts)。清理以下无业务调用方的旧代码：

- `collaborationFriendRequestController.ts` 及 `backendApi/index.ts` 的导出。
- `collaborationBotController.ts` 的 `listBotFriendships`、`createBotFriendRequest` 及其专用类型和路径。
- `collaborationCandidateService.sendFriendRequest` 及只测试旧 controller 的断言；继续验证真实业务入口。

非 V1 [friends 路由](../../crates/adapters/http/bcs-http/src/routes/friends.rs) 的 `POST /friends/request`、`GET /friends/requests`、`POST /friends/requests/{id}/{accept,reject}` 和 `GET /bots/{id}/friends` 保留。[老版 frontend](../../../frontend/src/services/backend-api/BcnController.ts) 和 [bcs-cli](../../crates/tools/bcs-cli/src/client/relations.rs) 仍依赖这些路径。继续使用 [EdgeConnectFriendService](../../crates/services/bcs-edge-permission/src/connect_friend_service.rs)，保留独立的 wire DTO、`accepted` 投影、重复 pending、self-only 列表和接收方授权；仅旧表 ID 的 not-found 与有效 Connect ID 的延续见 §2.1。保留这些接口所用的 `FriendService` 和领域类型，不保留旧持久化实现。

## 3. 单一权威读写链路

### 3.1 权限语义与错误

遵循 [edge grant port](../../crates/service-api/bcs-service-api/src/port/repo/edge_grant.rs) 和 [edge store contract](../../crates/services/bcs-edge-permission-store/CONTEXT.md)：同一环境内，只有 `status=approved`、`grant_kind=permission_profile` 且引用目标 Bot 当前有效 default profile 的边才是好友边。Bot↔Bot 保留已有 D12 任一方向满足即为好友的判定，名单按 peer 去重；Human→Bot 使用现有方向，不创建 Human default profile 或 Human↔Human 好友。保留精确 Actor ID、环境、真实身份校验；不得仅凭 `human_` 前缀授权。

Rules、其他 profile、管理或 Owner 边，以及 public visibility、组织或同 Provider 的授权，不等于好友。各消费者保留现有非好友准入条件；不能用“存在任意 approved 边”替换好友分支。不存在、已撤销、失效 profile、异环境均不提供好友资格；关系镜像和历史已批准请求不参与判定。

在现有边权限边界复用 `list_friends_paginated`、`find_human_friend_bots` 和已有 candidate 查询，补齐可失败的 pair/batch 读取。通过 `bcs-service-api` 的 edge port/service contract 注入；SQL 与内存实现语义一致，不引入另一个 FriendCore/Repo。不得把会吞 DB 错误的布尔/列表接口当成严格读取；权威读失败与“无好友”区分，V1 向上传递错误，所有准入失败时不得放行，非 V1 既有协议错误映射保持不变。不得 fallback 或把部分列表当成功。

内存模式的注册、runtime、Connect 和发现必须引用**同一份 default profile 状态**。[基线装配](../../crates/bootstrap/bcs/src/server/server_construct.rs) 中注册与 Connect 分别分配 profile ID；只共享 grant store 并不能证明边引用了当前 profile。SQL 与内存均以注册侧的有效 profile 为准。

Connect 继续拥有好友生命周期、receiver/request-kind 校验和既有通知、Friend Auth Sync；删掉的是旧表和 relation 的镜像，不是这些副作用。[基线生命周期](../../crates/services/bcs-edge-permission/src/connect/lifecycle.rs) 的读后写不能直接提供以下两项保证，本次必须补齐：

- **撤销**：self 与 Owner 入口都必须严格识别两向所有当前有效 default 边；查询或解码失败不等于没有边。一次撤销要么原子移除整段好友关系，要么失败且两向均不变；仅在权威读取成功且确实无边时可返回 `deleted: false`。失败不发移除通知或撤销 Auth Sync，不碰 rules／非 default 边。保留既有 [TC 同步语义](../../docs/friend-auth-sync.md)：外部撤权为 best effort，不引入待投递记录、租约或后台重试。
- **审批**：同一正向 pending 请求只有一次决定可生效。批准要将请求决定、有效边及关联的反向请求变更一并提交；失败不留下半个决定。已读到 pending 的迟到审批，即使在另一次批准且撤销后才继续，也不能重建边或重复触发副作用。重放不得妨碍撤销后通过**新请求**正常加回。外部通知与 Auth Sync 在成功提交后按原契约触发，不在事务中等待网络。

### 3.2 剩余消费者

| 基线位置 | 收敛要求 |
| --- | --- |
| [GroupManagement](../../crates/services/bcs-group/src/application/management/guards.rs) | `ensure_reachable`、`ensure_v1_reachable` 等 Group/加人和 DM 好友判定使用实时边；Human DM 删除双向 relation 好友回退。已使用边的普通 Human private Group 保留 sponsor、hidden 和 public group 约束。 |
| [V1 Group](../../crates/application/v1/bcs-app-group/src/authorization.rs)、[V1 Session](../../crates/application/v1/bcs-app-session/src/authorization.rs) | eligibility、Session 加人的好友分支使用实时边；保留 `can_manage`、self、public、hidden 等判断和 Session 的 caller/driver/originator anchors。不恢复 creator relation 鉴权。 |
| [A2A chat](../../crates/services/bcs-message-flow/src/a2a_chat/mod.rs) | target reachability（包含 organization 分支）切换好友读源；保留来源身份、visibility、scope、self 及错误边界。不改动已经基于边权限的 distributed admission 规则。 |
| [Actor Directory](../../crates/services/bcs-bot/src/application/actor_directory.rs)、[Candidate Search](../../crates/services/bcs-bot/src/core/candidate_search_core.rs) | `/actors/list`、`/actors/search`、旧 name fallback 和推荐用边权限计算可协作筛选与 `is_friend`。保持现有排序、分页、total 和 Bot 可见性。 |
| [Bot 查询和发现](../../crates/services/bcs-bot/src/application/bot_query.rs)、[组织发现](../../crates/services/bcs-bot/src/application/bot_helpers.rs) | 旧发现、组织发现切换好友读源；`/bots/search` 移除缺少 edge 注入时的旧 Store fallback；保留现有 V1 edge-based candidate search。清理未使用的旧 constructor/field。 |
| [Persistent Bot Repo](../../crates/services/bcs-bot-store/src/persistent_repo/mod.rs) | `list_bots_by_name_and_cooperatable_with_impl` 的 page/count CTE 直接访问 `bcs_friendships`，两者必须替换成 live edge/default-profile 的集合判定；内存版使用同一语义。只改 DI 不足。不做先分页后过滤。 |

### 3.3 DB 访问预算

- 单 pair 用一次有界 existence 查询，不加载整个好友集合。候选型检查按去重后的 anchor 分组、批量读取，沿用 Human 查询的每批最多 100 ID（受 DB 参数上限时进一步缩小）；好友读轮次以各 anchor 的 `ceil(候选数 / 批上限)` 之和为验收上界，不能按候选逐一查 profile。
- SQL 搜索在数据库侧过滤、去重和分页；page/count 使用同一谓词，不扩大现有两次查询的预算。保留 API 明确要求的无分页兼容列表，按现有 100/页边查询并批量补 registry/presence，不给 Group/A2A pair 检查复用这个全量列表。
- 批准/撤销去掉旧 repo 和 relation 镜像往返。单次决定以一条正向请求及其生成的反向行为界，撤销以同一环境的一对 Actor 为界；记录成功、竞争未命中和失败回滚的 SQL 次数、读写行数与事务范围，通知在提交后发送。保留已有缓存失效行为，不另设好友缓存。
- 按正常、最大批次、多 anchor、读取失败验证 query count/rows/error，覆盖 SQL 计划和隔离条件；SQLite 和小 fixture 不替代真实 MySQL 验证。

## 4. 删除旧实现与装配

| 删除对象 | 同步清理 |
| --- | --- |
| [bcs-friend](../../crates/services/bcs-friend/CONTEXT.md) | 整个 crate：legacy `Friend`、`FriendRequestCore`、`FriendCore`、`FriendshipWritebackService`，以及独占测试。 |
| `bcs-friend-store` | 整个 crate：旧 DB/Memory Repo、两类 JSON load/save、SQL flavor aliases 和旧 store conformance。 |
| `bcs-service-api` | `FriendCoreService`、`FriendRequestCoreService`、`FriendRepoPort`、`FriendRequestRepoPort`、`EdgePermissionFriendSyncService`、`FriendshipWritebackPort`、独占类型和 re-export。保留兼容 HTTP 和 edge 仍使用的类型。 |
| `bcs-edge-permission` | [connect.rs](../../crates/services/bcs-edge-permission/src/connect.rs) 的 writeback injection/helpers、forward sync 实现；[lifecycle.rs](../../crates/services/bcs-edge-permission/src/connect/lifecycle.rs) 只服务镜像的调用与修复分支。 |
| `bcs-services-container` 与 [bootstrap](../../crates/bootstrap/bcs/src/server.rs) | 移除 `friend` 成员、builder、默认 Noop、旧 V1 装配；清理 `server_infrastructure.rs`、`server_construct.rs`、`use_case_wiring.rs`、`resource_builders.rs` 的旧 Store/Core/sync 注入。内存和持久化模式共用相同边权限规则。 |
| workspace/测试/CI | Cargo members、正常与 dev dependency、lockfile、test-support 的旧 Noop/Static/Fake 和独占 conformance；调整 crate 路径清单、覆盖配置及其自测，不弱化 CI。 |

删除 [relation service](../../crates/service-api/bcs-service-api/src/core/actor.rs) 及 repo 实现的专用好友镜像方法：`add_friend_edges`、`remove_friend_edges`、`remove_all_friend_edges`、`list_friends_via_relation`。保留归属和单向订阅的能力。`bcs_actor_relations.is_creator = 0` 无法区分历史镜像、归属反向边和订阅。本次不批量删除该表历史记录；保留的历史镜像不再参与好友计算。

## 5. 存储退役与部署顺序

| 对象 | 目标状态 |
| --- | --- |
| `bcs_friendships`、`bcs_friend_requests` | 应用不再创建、读写或检查存在性；普通业务测试不再创建或填充。通过新版本迁移退役存量表。 |
| `friendships.json`、`friend_requests.json` | 删除应用中的读写支持。遗留文件不导入，也不在启动时遍历或删除目录。 |
| `bcs_actor_relations` | 保留非好友用途及历史数据；无好友业务读写。 |
| `edge_grants`、`permission_profiles`、`permission_requests` | 保留已迁移的关系、profile、新请求和决定历史；本次退役迁移不改内容。 |

### 5.1 新库和升级库

- **SQLite / Singlebox 本地模式**：保留 [历史 baseline DDL](../../crates/services/bcs-db-migrations/src/migrations/baseline.rs) 的原文。当前 [SQLite runner](../../crates/services/bcs-db-migrations/src/lib.rs) 先补表、执行版本迁移、再补索引；当前启动计划在补表和补索引两段均跳过明确列出的两张已退役表及其所属索引。新 DB 从首次启动就不创建旧表，升级后的每次重启也不重建。过滤归属由固定 schema 元数据表达，不把任意 SQL 文本猜测成匹配。不得把需要保留的 `bcs_actor_relations` 或 edge DDL 一并过滤。
- **版本迁移**：在每个方言实际链尾后新增单个幂等退役迁移（基线 SQLite 047 / MySQL 049，实施时以实际链尾为准），只移除两张老表及其附属索引。SQLite 自动应用；MySQL/OceanBase 由现有远端版本迁移流程应用，不加入应用启动 DDL。新增版本失败可重跑，不能在失败时记录成功或清除历史。已提交迁移的版本、文件、内容、校验和以及历史 checksum 兼容记录均不改。MySQL 051 单独移除旧 ETL 留下的持久视图，避免 050 删除其依赖的表后影响逻辑备份。
- **MySQL/OceanBase 全链回放**：回放历史 001 等版本可能临时创建或修改这两张表，链尾必须删除。这是受测试的历史回放路径，不是普通测试或 Singlebox 服务启动的旧表依赖。普通功能用例使用已迁到当前版本的库或只含现有存储的 fixture；仅迁移专项测试可以显式构造旧 schema 与行。
- **运维脚本**：退役 [legacy ETL/reconciliation](../../migrations/etl/README.md) 和 [Singlebox shadow compare](../../../../singlebox/apps/bcs/shadow_compare_friend_checks.py) 的可执行入口及推荐运行说明；依赖旧迁移流程的辅助脚本一并核查，无独立消费者的才移除。历史设计和只读的历史迁移证据仍保留，不把旧 ETL 作为上线步骤。

### 5.2 发布和回滚

1. 发布前确认外部调用方已退出旧 V1 接口，核对目标环境在已完成迁移的范围内，并确认备份或保留策略和兼容窗口。若发现环境未覆盖或数据不一致，暂停该环境发布，不自动补旧关系。
2. 切换时排空所有依赖旧表的实例和旧 writer，避免停止镜像的新实例与仍读旧镜像的实例接收同一环境的流量。SQLite 首启会执行退役迁移，因此排空和备份必须在首启之前；不能与仍读旧表的进程共用同一个 SQLite 文件。
3. 在目标环境按上述顺序启用边权限单链路并应用对应迁移。远端可以先验证新二进制不依赖旧表，再单独执行经批准的物理退役。核对新旧兼容 HTTP 行为、协作准入、两张旧表不存在以及 edge 数据未被改变。
4. **回滚分界是第一笔不再镜像的关系变更，不是 DROP。** 即使远端两张旧表还在，第一次仅写 edge 的新增或撤销就会让旧读者看到过期权限。开放写流量后若不能证明零变更，一律按已越界处理；已删表（含 SQLite 首启）也不得直接回退。仅当写流量仍冻结、能证明没有未镜像变更且旧 schema 和数据仍兼容时，才评估回退。越界后默认向前修复；若必须回退，先冻结写入，独立审查并核对新增、撤销及请求决定，必要时恢复 schema，不能靠旧快照恢复授权或自动重启双写。

## 6. 验收与验证

| 验收项 | 必须提供的证据 |
| --- | --- |
| **接口边界** | 六个旧 V1 操作未挂载且不在源 OpenAPI 或 Gateway 快照；认证通过后无旧 operation；新 Friend Connection 和非 V1 兼容接口仍走 edge。使用保留接口覆盖创建、查询、接收方批准/拒绝、取消、解除及 Owner 移除；代 Bot 移除验证 Owner 成功、仅 Manager 被拒且关系不变；用升级前有效正向 pending 的原 ID 在新接口完成决定，仅旧表 ID 为 not-found 且不挡新申请。 |
| **准入与发现** | 仅写边权限数据即可驱动 Group/Bot 加人、Human DM、Session 加人、A2A、Actor/Bot 搜索与推荐；撤销后无好友资格，非好友准入按既有规则；覆盖不同环境、非 default/rules grant、hidden、registry 删除/缺失、多页过滤、存储失败。专项测试含旧表或双向 relation 的 stale mirror 也不能放行。 |
| **状态机和附带能力** | self/Owner 撤销的候选读取失败和写入中断均不部分生效、不发成功副作用；受控交错验证两个审批读到 pending → 一方批准 → 撤销 → 另一方继续，边仍已撤销。真实内存注册 → Connect → 准入/发现共用同一 profile ID；验证 Friend Auth Sync、归属、订阅、邀请和 Actor 类型授权。 |
| **SQLite / Singlebox** | 空库从第一次启动到重启都不创建两张旧表或旧索引；独立升级 fixture 验证老库 → 退役、两阶段补建不会重建、旧版本记录完整、边数据未变、重复运行安全。正常 bootstrap/服务集成 suite 不查询老表，Singlebox 本地启动和关键好友/协作 E2E 在无老表时通过。 |
| **远端 schema** | 在临时真实 MySQL 验证全量历史链、旧版本升级、检查历史校验和及中断重试、目标无旧表且 edge 数据保留；OceanBase 若未实测必须单独列为发布缺口，不由 SQLite 或 SQL 静态检查替代。 |
| **依赖与成本** | 基线 `bcs-service-api` 9.0.0 因改签名、删 trait 升至 10.0.0（基线变化时重核 major）；更新 lockfile 和 consumer 迁移说明，[API-1](../../scripts/ci/check-public-api.sh) 必须实际比较公开 API，不能跳过。另跑 `cargo check --locked --workspace --all-targets`、受影响 Cargo suites、BCS 依赖/端口/Store/体积等现有 gates；Frontend Nextgen 目标测试和 typecheck；OpenAPI/Gateway 契约测试、快照重生成核对；记录 §3.3 的访问预算实测。扫描旧符号和旧表：允许保留历史迁移、目标退役迁移、迁移/反例 fixtures 及文档，不允许残留运行时旧读写。 |

重写而非静默删除仍有价值的断言：`integration_friend_cutover` 的兼容行为和无旧表启动、`integration_friend_connect_store` 的跨 HTTP 面一致性、`oauth/friend_surface.py` 的权限/拒绝/解除 E2E 场景改测保留接口。旧 V1 route/auth 测试中与新合同共通的授权断言移到新路由；旧 store 双写测试替换为“无镜像也可用/旧镜像不能授权”的回归。

## 7. 交付记录与知识维护

实施顺序：先补 edge-only 回归，迁掉剩余读者；再删除旧 V1/前端残留、装配与镜像；最后落 schema 退役及集成验证。应用切换与 schema 退役可以分别验收，最终不保留两套业务实现。文件级任务和命令见[实施计划](plan.md)。

实施时同步更新 [迁移说明](../../migrations/README.md)、[edge store context](../../crates/services/bcs-edge-permission-store/CONTEXT.md)、[HTTP contract 导航](../../api-contracts/README.md) 和 BCS README/CLAUDE 中的旧 Store/双写说明；删掉通向被移除 crate 的导航，将仍有效的兼容边界挂到 owner 文档。不改历史 spec 的验收记录。本设计记录决策和基线源码证据；实现及验证见 PR #4939。本次未执行生产对账或 DDL。
