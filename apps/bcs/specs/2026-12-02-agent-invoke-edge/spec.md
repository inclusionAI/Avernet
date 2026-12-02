# Bot→Bot 单向调用授权边：`GrantKind::AgentInvoke`（设计 Spec）

> 状态：待评审草案。代码基线 `dev=9a5b72db`（相关文件与 `a9cb28db` 相同）。
> 本文**替代**此前"专用非 default profile（`name="agentInvoke"`）"草案的承载方案，保留其已确认的产品诉求（管理、鉴权、环境、日志、列表）。
> 运行时部分以 [inclusionAI/Avernet#4428](https://github.com/inclusionAI/Avernet/pull/4428)（Draft，`agent_invoke` kind、零迁移）为 P1，需按 §8 修改后合入。
> 关联：`apps/bcs/docs/superpowers/specs/2026-08-18-friend-edge-permission-reform.md`（好友边 D7/D12）、`.../2026-10-10-bot-authority-simple-design.md`（owner/manager kind 先例）。

## 0. 决策摘要

| # | 决策 |
|---|---|
| D1 | 承载：新增 `GrantKind::AgentInvoke`（存储值 `agent_invoke`）。不新增 profile，不修改 `permission_profiles`。 |
| D2 | 边形状：`from=A(Bot) to=B(Bot) env=E grant_kind='agent_invoke' grant_ref_id=0 rules=NULL originator_policy_type='any' originator_policy_data=NULL`。复用现有唯一键，**无 DDL 迁移**。 |
| D3 | 运行时：直连 Bot→Bot 调用中，凡是现在检查好友的分支，改为"好友 OR A→B agent_invoke"。只认 A→B 方向，不推出 B→A，不传递。其它入口、其它 kind 行为不变。 |
| D4 | 管理：新增 add / remove / get 三个操作。Provider 鉴权要求 `P == provider(A) == provider(B)`（产品已确认；§7 有一个待确认的例外）。 |
| D5 | 只读对端列表：当前环境任一有效 Provider 可查任一 Bot 的入/出度对端 Bot ID（产品已确认），与 agent_invoke 无依赖，可独立交付。 |
| D6 | 可观测：存储层逐边日志 + 业务层日志，写入同一个专用输出，`layer` 字段区分；管理操作接入现有操作观测。DB 成功即业务成功，日志尽力而为。 |
| D7 | 不实现：MQ/SOFAMQ 通知、审批流程、`RequestKind` 扩展、跨 Provider 授权、规则求值、群/Session 授权调整。 |

为什么是新 kind 而不是非 default profile：kind 表达"这条边是什么关系、由谁管理"，profile 表达"授予什么能力"。agentInvoke 与 default 能力完全相同（同一 wildcard-allow），差别只在关系与生命周期，这正是 036 迁移把 `grant_kind` 放进唯一键、让 owner/manager 以 `ref=0` 与运行时边共存的同一模式。profile 方案需要改 `uk_profile_bot_env_default`（两方言，MySQL/OceanBase 需 generated column）、新增 profile 生命周期守卫、准入时联查 profile，且会被现有宽松 `is_authorized` 自动吞入并冒充 B.default ref；新 kind 不需要这些。

## 1. 需求与范围

### 1.1 关系公式

```text
can_call_by_relation(A,B,E) = friendship(A,B,E) OR agent_invoke(A,B,E)

friendship(A,B,E)   = 各入口现有的好友判定，不改
                      （直连 A2A：FriendCore::are_friends，对称；/admission：现有边判定）
agent_invoke(A,B,E) = ∃ edge_grants 行：from=A, to=B, env=E, grant_kind='agent_invoke',
                      grant_ref_id=0, status='approved'，且形状合法（§2.2）
```

`can_call_by_relation` 只是关系因素，不是最终授权：身份认证、`ensure_source_owner`、Provider `same_owner` 上界、hidden、outbound interceptor 等现有门槛全部先于或独立于它执行（§3.3）。

### 1.2 非目标

- 不改变好友语义、好友列表、Connect/unfriend、friend markers、legacy 镜像。agent_invoke 边永远不显示为好友。
- 不改变群邀请、建群、群成员、Session anchor 的授权（只做回归）。
- 不让其它 runtime kind（非 default profile、rules）在直连 A2A 中放行。仓库内生产代码没有写入这两类边的路径（`insert_grant` 的生产调用点只有 `bcs-edge-permission/src/connect.rs:683,707`，均为 default 边），直连 A2A 目前也不读 `edge_grants`，所以"不认"即现状。
- 不新增 `RequestKind`，不建审批/资格/permit 平台，不做跨 Provider 授权，不求值 `rules`。

### 1.3 术语

- **P**：管理请求方 Provider，由 Bearer 凭据认证得出。
- **provider(X)**：Bot X 在环境 E 中当前的 Provider 绑定。
- **E**：BCS 实例启动时解析的环境（§4.4），不来自请求。

## 2. 数据模型

### 2.1 边形状

| 列 | 值 | 说明 |
|---|---|---|
| `from_id` / `to_id` | Bot ID | 不允许 `human_` 前缀，不允许 from = to |
| `env` | E | 服务端解析值 |
| `grant_kind` | `agent_invoke` | 新增枚举值 |
| `grant_ref_id` | `0` | 与 owner/manager 一致；以后如需限制能力，可指向 B 的某个 profile（另立 spec） |
| `rules` | SQL `NULL` | |
| `status` | `approved` / `revoked` | 撤销后再添加复活同一行、同一 `edge_id` |
| `originator_policy_type` | `any` | 与好友边（D7）一致；见 §10-1 |
| `originator_policy_data` | SQL `NULL` | |

### 2.2 形状校验

- 写入：store 拒绝任何不符合 §2.1 的 `agent_invoke` 行（#4428 的 `validate_agent_invoke_shape`）。
- 读取：解码时再次校验；checked 读取遇到任一非法行，整个读取返回错误，不跳过、不当作无边。

### 2.3 为什么不需要迁移

- 唯一键已是 `(from_id,to_id,env,grant_kind,grant_ref_id)`（`apps/bcs/migrations/mysql/036_bot_authority.sql:48`，SQLite `037_bot_authority.sql:27`），A→B 的 default 边与 agent_invoke 边天然是两行。
- `grant_kind` 是 `VARCHAR(32)` / `TEXT`，无 CHECK 约束。
- 隔离是现成的：好友判定都过滤 `grant_kind='permission_profile'` 且 ref = default；authority 的所有 UPDATE 过滤 `grant_kind IN ('owner','manager')`；`bot_provider_reactivation.rs` 的 DELETE 也只删 owner/manager。
- 滚动发布：旧实例的 `list_active_grants` SQL 是 `IN ('permission_profile','rules')`，看不到新行，不会误放行。P1 实施时需确认没有"不带 kind 过滤就解码整行"的生产读路径（抽查未发现）。

### 2.4 索引

- 精确读写走唯一键。
- 对端列表（§5）依赖 `idx_edge_from_env_status(from_id,env,status)` / `idx_edge_to_env_status(to_id,env,status)`。如 EXPLAIN 和高扇出测量表明不够，再新增覆盖索引（这是本 spec 唯一可能的迁移，按测量决定）。

## 3. 运行时准入

### 3.1 规则

**直连 Bot→Bot 调用中，凡是现在检查好友的分支，改为 `friendship OR agent_invoke(A→B)`；其余一律不变。**

### 3.2 入口

| 入口 | 改动 | #4428 |
|---|---|---|
| `ensure_target_reachable`（同步 `chat()`、`start_async_chat()`、排队受理、`prepare_direct` 发送前重检共用，`bcs-message-flow/src/a2a_chat/mod.rs:721`） | protected/private 分支：`are_friends OR agent_invoke` | 已实现 |
| `ensure_organization_target_reachable`（带 `organization_code`，先 `authorize_pair`） | private 分支：`are_friends OR agent_invoke` | 已实现；见 §10-2 |
| `/admission` → `check_admission` | same-owner 分支之后，命中 agent_invoke 返回 `AuthzGrantRef{kind: AgentInvoke, ref_id: 0, source: EdgeGrant}`；其它 profile/rules 边维持旧行为 | 已实现 |
| `build_authz_context` | 保留 AgentInvoke ref，不解析 default profile；当前无生产调用方 | 已实现 |
| 群/Session 邀请、建群、anchor；Connect、好友列表、candidate、friend markers、镜像 | 不改，只回归 | — |

### 3.3 不变的上界

- source Bot 认证与 `ensure_source_owner` 的人类控制权校验。
- Provider `same_owner` 策略（`bcs-bot/src/core/collaboration_policy.rs`）：跨 owner 一律 Forbidden，agent_invoke 不能绕过。
- hidden、自调用、public、session/交付可用性、outbound interceptor。

**实际生效范围**：管理接口要求 A、B 同属 P。若 P 的 `collaboration_scope=same_owner`，同 owner 已由 `collaboration_owner` 放行，不同 owner 被直接拒绝，agent_invoke 边永远不改变结果。所以它只在 **Standard Provider + protected/private 目标 + 双方非好友** 时起作用。管理接口在 same_owner Provider 下的行为见 §10-3。

### 3.4 失败语义与成本

- 读取失败或遇到非法行：返回内部错误，调用失败；不当作拒绝，也不当作放行，不缓存。
- 判定顺序是 public → 好友 → agent_invoke，只在原本会被拒的路径上多一次查询。
- 直连路径只需要 agent_invoke 一种，使用唯一键精确查询 `exists_approved(A,B,E)`（§4.1），每次调用最多多 1 次单行索引读，不读、不解码同一 pair 上其它 kind 的行。

### 3.5 已知问题（不在本 spec）

`/admission` 对"仅有反向 default 边"的好友会拒绝（现有 `is_authorized` 只看 A→B）。这是好友边的既有问题，单独修复。

## 4. 管理能力

### 4.1 分层

```text
bcs-api-http v1 route（Provider Bearer，协议转换）
  → bcs_service_api::application::AgentInvokeEdgeService
      实现：services/bcs-edge-permission（新模块）
      负责：鉴权、Bot 校验、调用 repo、业务日志、操作观测
  → bcs_service_api::port::repo::AgentInvokeEdgeRepoPort（新的窄 port）
      实现：DbEdgeGrantStore（MySQL/SQLite）、memory、Noop/Mock
      负责：SQL、形状校验、存储层日志
```

不扩宽 `EdgeGrantRepoPort`。新 port：

```rust
pub enum EdgeOutcome { Created, Reactivated, Revoked, Unchanged, Absent }

pub struct EdgeChange {
    pub edge_id: Option<u64>,
    pub before: Option<EdgeStatus>,
    pub after: Option<EdgeStatus>,
    pub outcome: EdgeOutcome,
}

#[async_trait]
pub trait AgentInvokeEdgeRepoPort: Send + Sync {
    async fn approve(&self, from: &str, to: &str, env: &str) -> ServiceResult<EdgeChange>;
    async fn revoke(&self, from: &str, to: &str, env: &str) -> ServiceResult<EdgeChange>;
    async fn get(&self, from: &str, to: &str, env: &str) -> ServiceResult<Option<EdgeGrant>>;
    /// A2A 热路径：唯一键精确查询 approved 行。
    async fn exists_approved(&self, from: &str, to: &str, env: &str) -> ServiceResult<bool>;
}
```

store 实现要点：

- `approve` 需要知道写前状态，**不能**用现有盲 UPSERT `insert_grant`。做法：条件更新 `revoked→approved`；若 0 行再 insert-ignore；最后按唯一键回读。任一步错误都向上返回。
- `revoke` 是条件更新 `WHERE <唯一键> AND status='approved'`，按 affected_rows 区分 Revoked / Unchanged / Absent。
- 并发：唯一键保证只有一行；并发 add 中恰好一个得到 Created，其余 Unchanged。
- conformance 测试放在 `bcs-test-support/src/contract/repo/`，MySQL 与 SQLite 都跑。

### 4.2 操作语义

| 操作 | 结果 | 不做的事 |
|---|---|---|
| `add(A,B)` | 无行 → Created；revoked → Reactivated（同 `edge_id`）；approved → Unchanged | 不写好友边、反向边、profile，不覆盖其它 kind |
| `remove(A,B)` | approved → Revoked；revoked → Unchanged；无行 → Absent | 只改这一行；好友仍有效时 A 仍可调用 B，响应说明这一点 |
| `get(A,B)` | 返回 approved / revoked / absent，附 `edge_id` 与时间 | **不**回答"A 最终能否调用 B"（还可能经由好友、public、same-owner、组织） |

三个操作都先完成 §4.3 鉴权，再碰边；from = to、`human_` ID、ID 为空 → 400。

### 4.3 鉴权（产品已确认）

1. 从 Bearer 认证 Provider P（沿用 `provider_core.authenticate_provider_admin`），要求 active、未禁用；失败 → 401。
2. 在 E 中读取 A、B 的 Provider 绑定（`get_provider_bot_binding_by_bot_uuid`），要求 `P == provider(A) == provider(B)`，且 A、B 是 E 中已注册、未退役的 Bot（hidden 允许，只影响运行时）。
3. 任何不满足（只匹配一端、两端各异、无绑定、Bot 不存在、已退役、Provider 禁用）→ 统一返回 403 `agent_invoke_forbidden`，不区分原因，避免借此探测其它 Provider 的 Bot；不产生任何写入。
4. 依赖读取失败 → 500，不伪装成 403 或 absent。
5. 路径/body 不携带 Provider ID 或 env；即使目标是已撤销的旧边，也按当前绑定重新鉴权。

### 4.4 环境

- Service、repo、A2A 判定、日志统一使用启动时解析的 E（bootstrap 的 `crate::env::resolve_env()`，即传给 edge store 和 A2A 的 `edge_permission_env`）。
- REST 不接受 env 参数；响应和日志回显 E。
- 部署检查项：现有解析在未配置时回退 `dev`。生产实例必须显式配置环境变量，并在启动日志确认解析值。本 spec 不改解析逻辑。

### 4.5 REST 草案（实施前按 v1 契约定稿）

```text
PUT    /api/v1/collaboration/agent-invoke-edges/{from_bot_id}/{to_bot_id}   # add，幂等
DELETE /api/v1/collaboration/agent-invoke-edges/{from_bot_id}/{to_bot_id}   # remove，幂等
GET    /api/v1/collaboration/agent-invoke-edges/{from_bot_id}/{to_bot_id}   # get
```

响应使用 v1 `Envelope`（含 `traceId`）：

```json
{
  "code": 0, "message": "ok", "request_id": "…", "traceId": "…",
  "data": {
    "from_bot_id": "A", "to_bot_id": "B", "env": "prod",
    "edge_id": 123, "status": "approved", "outcome": "created"
  }
}
```

错误：400 参数非法；401 未认证；403 `agent_invoke_forbidden`；500 内部错误。边不存在不返回 404，而是 `status: "absent"`，避免与 Bot 不存在混淆。

## 5. 只读对端 Bot ID 列表（独立功能）

```text
GET /api/v1/collaboration/bots/{bot_id}/edge-peers?direction=in|out&cursor=<opaque>&limit=<1..100，默认 50>
→ data: { "items": ["bot_x", "bot_y"], "next_cursor": "…" | null }
```

- **鉴权**（产品已确认）：E 中任一 active Provider 均可查询任一 E 中 Bot，不要求绑定关系。这意味着任一 Provider 可枚举其它 Provider Bot 的连通关系，属于已批准的可见范围；只返回 Bot ID，不返回边明细、kind、profile、rules 或 User ID，不开放任何写权限。
- **语义**：E 中任意 kind、`status='approved'`、两端均为 Bot 的边；`out` 取 `to_id`，`in` 取 `from_id`；去重；只返回 E 中已注册且未退役的 Bot（在 SQL 中关联过滤，保证分页正确）；`revoked` 不出现。
- **不是**好友、可调用、工具权限或反向关系的证明。
- **分页**：按对端 ID 二进制序做 keyset 分页，cursor 编码上一页最后一个 ID；`limit` 上限 100；不做全量扫描。
- **成本**：每页一次索引查询，实施时用 MySQL/SQLite EXPLAIN 和高扇出用例测量（见 §2.4）。
- 每次查询写业务访问日志（§6.3）。限流沿用网关/现有机制，见 §10-6。

## 6. 可观测性

### 6.1 输出

新增 tracing target `bcs_edge_grant_change`，在 `bootstrap/bcs/src/logging.rs::effective_outputs` 中像 `bcs-warning.log` 一样注册为 Text 格式、按天轮转的 `edge-grants.log`。存储层与业务层都写这个输出，用 `layer=storage|business` 区分，便于按 `trace_id` 关联。

### 6.2 存储层日志（逐边变化）

- 在 DB 语句成功、或组合事务提交成功**之后**输出；不在事务内写文件；日志失败不影响 DB 结果（tracing 本身就是尽力而为）。崩溃窗口内可能 DB 已提交而日志缺失，因此它不是审计账本。
- 字段：`layer=storage operation env edge_id from_id to_id grant_kind grant_ref_id before_status after_status affected_rows coverage trace_id trace_source`。
- `rules`、policy 原文、凭据一律不记。
- 不为了写日志额外查库；拿不到的字段记 `-`（例如按 id 撤销的路径没有 from/to）。
- `trace_id` 取自 `bcs_tracing_api::current_log_correlation()`（task-local，HTTP 入口已建立），不通过 port 参数逐层传递。取不到时生成一个，并标 `trace_source=generated`。

**写路径覆盖矩阵：**

| 写路径 | 覆盖阶段 |
|---|---|
| `DbEdgeGrantStore::insert_grant` / `revoke_grant` / `revoke_grant_if_active` / `revoke_relation_if_active`（好友 Connect、unfriend、owner 移除好友） | P2，逐边，`coverage=row` |
| `AgentInvokeEdgeRepoPort::approve` / `revoke` | P2，逐边，`coverage=row` |
| authority：`bcs-edge-permission-store/src/authority/{managers,transfers,ownership_sync,lifecycle}.rs`（owner/manager） | P4，组合事务提交后输出；拿不到逐行时 `coverage=summary_only` |
| `bcs-bot-store`：`ownership_managers.rs` 的 INSERT、`bot_provider_reactivation.rs` 的 **DELETE**（owner/manager，DELETE 已存在） | P4，同上 |
| 外部 SQL、`migrations/etl/*` | 不在 BCS 日志保证范围 |

### 6.3 业务层日志

- `AgentInvokeEdgeService` 每次操作（成功或失败）完成后输出一条：`layer=business operation=add|remove|get|list_peers env from_bot_id to_bot_id provider_id outcome error_code trace_id request_id latency_ms`。
- 读操作（get、list_peers）也记，作为访问日志。
- 不输出 Bearer、token、rules 原文。
- 好友管理（Connect accept、unfriend）的业务日志用同一格式，放在 P4。

### 6.4 指标

- 管理操作用 `bcs_observability::observe_result("edge.agent_invoke.add" | ".remove" | ".get" | ".list_peers", …)` 包裹，得到次数、耗时和错误率。
- A2A 的 agent_invoke 查询用 `observe_result("chat.authorize.agent_invoke", …)` 包裹。
- 命中次数（因 agent_invoke 放行的调用数）实施时按 bcs-observability 现有能力选择指标或 info 事件。

### 6.5 通知（不在本期）

不定义 notifier port。将来需要时，store 返回的 `EdgeChange` 就是天然载荷；在"提交后出口"和"DB CDC/binlog"之间另行选型。Avernet 不负责 OCB 侧 SOFAMQ publisher。

## 7. 生命周期边界

- **Bot 退役**：运行时注册表查不到目标，边自然失效；§5 列表过滤掉无效 Bot；本期不自动撤销。
- **Provider 绑定变化**：`bot_provider_reactivation.rs` 在 tombstone Bot 重新激活时会"保留 runtime 边"。如果绑定可能变成另一个 Provider，原 A→B 边会继续放行，但按 D4 规则，A 的 Provider 和 B 的新 Provider 都无法再管理这条边，形成无人可撤的边。候选方案：
  - (a) 新增仍要求三方一致；remove/get 允许 `P == provider(A)` **或** `P == provider(B)`。撤销只会减少访问，安全上单调。
  - (b) 在绑定变化的事务中同时撤销涉及该 Bot 的 agent_invoke 边（跨 store 事务，成本较高）。
  - (c) 运行时也校验同 Provider（热路径多读，不推荐）。

  建议 (a)，需产品确认（§10-4）。

## 8. 对 #4428 的修改清单

1. `originator_policy_type`：`same_as_from` 改为 `any`（形状校验同步修改），除非 §10-1 另有决定。
2. 删除 `RequestKind::AgentInvoke`：本期没有请求/审批流程。Connect lifecycle 中 `request_kind == Connect` 的过滤可保留作加固，但不再是必需。
3. A2A `has_directed_edge_access`：改用 `AgentInvokeEdgeRepoPort::exists_approved` 精确查询，不再读取并解码整个 pair 的 runtime 边。`/admission` 继续使用 #4428 的 `list_runtime_grants_checked`。
4. `A2aChat::with_edge_grants` 目前是可选注入，未注入时静默返回"无边"。生产组合根应改为必需（构造参数或启动断言），并加 bootstrap 接线测试。
5. #4428 合入后 `is_authorized` 已无生产调用方：标记 deprecated，后续移除，不再扩展其语义。
6. 规格位置：把 #4428 写进 08-18 好友 spec 的 agent_invoke 章节移到本文，08-18 只保留一行指引。
7. rebase 到最新 `dev`（当前 `mergeable_state=dirty`）。

## 9. 分期与验收

每个阶段都要在 MySQL 和 SQLite 上验证，并单独记录已运行、未运行和部署证据。

### P1 — 运行时准入（#4428 + §8）

- 判定真值表，A→B、B→A 各跑一遍：
  - 仅好友、仅 agent_invoke、两者都有；
  - 撤销任一条后另一条仍有效；
  - 反向 agent_invoke 不授权；
  - 错 env、非法形状行 → 错误；DB 读失败 → 错误；
  - 全部关系撤销后，public / same-owner 仍按旧语义放行。
- 入口：同步 `chat()`、异步 `start_async_chat()`、排队受理、`prepare_direct` 重检、组织路径、`/admission` 分别测。
- 回归：hidden、same_owner Forbidden、interceptor；群/Session 邀请、好友列表、Connect 不受影响，也不把 agent_invoke 显示为好友。
- 滚动发布：旧实例读不到新行。

### P2 — 管理能力 + 日志 + 指标

- `AgentInvokeEdgeRepoPort`（DB/memory/Noop/Mock + conformance）、`AgentInvokeEdgeService`、三个 REST。
- §6.2 中 P2 范围的存储层日志、§6.3 业务日志、§6.4 指标。
- 鉴权矩阵，对 add/remove/get 各跑：三方一致通过；只匹配一端、两端各异、无绑定、Bot 退役、Provider 禁用 → 403 且无副作用；依赖失败 → 500。
- 幂等与并发：Created / Reactivated / Unchanged / Revoked / Absent；并发 add 只产生一行。
- 日志：字段完整、可按 `trace_id` 关联；日志写失败时 DB 操作仍成功；无敏感字段。
- 环境：E 回显正确；请求无法改变 E。

### P3 — 对端列表

- in/out、去重、排除 Human、排除 revoked、排除无效 Bot、跨 env 隔离。
- 分页稳定、`limit` 上限、任一有效 Provider 可读、无效凭据拒绝。
- EXPLAIN 与高扇出成本测量。

### P4 — 日志补全

- authority 与 bot-store 写路径的存储日志（允许 `summary_only`，但要显式标注）。
- 好友管理业务日志。

### 后续

MQ/CDC 通知选型与 OCB 联调。

## 10. 待确认事项

1. **`originator_policy_type`**：`any`（与好友边一致，本文默认）还是 `same_as_from`（#4428 现状）？目前准入不消费 originator，但这个值决定将来"A 代人类调用 B"是否被允许。
2. **组织路径**：`ensure_organization_target_reachable` 的 private 分支是否认 agent_invoke？#4428 认；本文按 §3.1 的统一规则也认。旧草案曾排除。
3. **same_owner Provider 下的 add**：直接拒绝（建议返回 `agent_invoke_not_applicable`，避免运营误以为已生效），还是照常写入？
4. **Provider 绑定变化**：采用 §7 方案 (a) 吗？
5. **REST 中的 Bot 标识**：使用 BCS `bot_id`（本文默认），还是同时支持 Provider 视角的 `provider_bot_ref`？
6. **对端列表的限流**：网关是否已有按 Provider 的限流可复用？
