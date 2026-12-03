# Bot→Bot 单向调用授权边：`GrantKind::AgentInvoke`（设计 Spec）

> 状态：待实施前技术定稿，修订 5（沿用修订 4 的确认结论，撤销授权采用显式 POST revoke，不使用 DELETE）。不包含业务代码，本分支与 `dev` 均未交付任何本文描述的行为。
> 代码基线：`dev=30a6fdf5d`。本文引用的文件与 `9a5b72db` 相比没有改动。
> 本文**替代**此前"专用非 default profile（`name="agentInvoke"`）"草案的承载方式；该草案中已确认的产品要求**原样沿用**（§0.1），不因更换承载方式而改变。
> [inclusionAI/Avernet#4428](https://github.com/inclusionAI/Avernet/pull/4428)（Draft）仅作为运行时部分的**参考实现**。它须按 §9 与本文对齐，并在新基线上重新验证；其中的"已实现/已验收"表述不能视为本方案已完成。
> 关联：`apps/bcs/docs/superpowers/specs/2026-08-18-friend-edge-permission-reform.md`（好友边 D7/D12）、`.../2026-10-10-bot-authority-simple-design.md`（owner/manager kind 先例）。

## 0. 要求与决策

### 0.1 已确认的产品要求（沿用，不在本文修改）

| # | 要求 |
|---|---|
| R1 | Bot A→B 单向授权：不是好友，不产生反向授权，不传递；与好友关系各自建立、各自撤销。好友或专用授权任一成立即满足关系准入。 |
| R2 | 授权内容固定：等同 default profile 初始 wildcard allow 的关系放行语义，不跟随 default 后续修订；`originator_policy_type=any`，`originator_policy_data=NULL`。 |
| R3 | add、revoke、get 三个管理操作一律要求 `请求 Provider P == provider(A) == provider(B)`。跨 Provider 一律拒绝，不创建 pending 边或审批记录。 |
| R4 | 全类型入/出度对端列表：当前环境任一有效 Provider 可查询任一 Bot；去重、分页，只返回 Bot ID；设 page size 上限、限流和访问日志。 |
| R5 | 环境按入口沿用或定义：既有 `/admission` 保持请求 env 优先、未提供时使用服务端环境的现有实现；本次新增的 agent_invoke 判定使用该入口已解析的环境。新增管理接口、对端列表使用服务端 E，请求 env 仅作一致性比对；直接 A2A 沿用现有服务端环境处理。日志记录本次操作实际使用的环境（§4.5）。 |
| R6 | 日志分两层：存储层覆盖 `edge_grants` 的应用内写路径，在 DB 成功或事务提交后输出 text 明细，带 env 和 traceId；业务层在 agentInvoke 管理和好友管理完成后输出业务日志，带可信的 User/Provider。DB 成功即业务成功，日志尽力而为。 |
| R7 | MQ 通知可后置；不做通用 Event Topic/Listener。 |
| R8 | 本期不改群邀请、建群、群成员、Session anchor 的授权；带 `organization_code` 的组织路径不自动接入边判定。 |
| R9 | 直连 A2A 的目标是"好友 OR 任一**具备直接调用放行语义**的有效 A→B 边"。首期只新增 agentInvoke 这一种确定类型；其它类型维持既有行为，以后按明确语义逐类纳入。不得退化为"表里有任意一行就放行"。 |
| R10 | 管理写入不得将形状非法的旧记录当作正常授权恢复、幂等成功或撤销；校验与实际条件写入必须一致。发现非法记录返回完整性错误，本次操作不修改该记录、不自动修复。 |

### 0.2 本文的设计选择（评审认可方向）

| # | 选择 |
|---|---|
| D1 | 用 `GrantKind::AgentInvoke`（存储值 `agent_invoke`）承载 R1/R2，不建 profile 实体，不加用途键。 |
| D2 | 新增窄的 repo port 和 application service；不扩宽 `EdgeGrantRepoPort`，不复用好友 API。 |
| D3 | 精确读取同时做形状校验：区分"无授权""记录损坏""DB 失败"（§3.4）。 |
| D4 | 管理写以单条条件 SQL 为生效点，有界重试，返回准确的变化结果（§4.2）。 |
| D5 | 日志按 `change` 区分"有变化/无变化/未知/汇总"；用覆盖矩阵如实列出各写路径能拿到的字段（§6）。 |
| D6 | 先发布读能力，再开放管理写入；明确回滚时的数据处理（§7）。 |

为什么用 kind 而不用 profile：kind 表达"这条边是什么关系、由谁管理"，profile 表达"授予什么能力"。R2 规定 agentInvoke 的能力就是 default 的初始 wildcard allow，二者差别只在关系和生命周期。036 迁移把 `grant_kind` 放进唯一键，让 owner/manager 以 `ref=0` 与运行时边共存，agentInvoke 是同一种模式。profile 方案在当前需求下多出的成本是：修改 `uk_profile_bot_env_default`、新增 profile 的生命周期守卫、准入时联查 profile。

## 1. 范围

### 1.1 关系公式

```text
can_call_by_relation(A,B,E) = friendship(A,B,E) OR direct_call_grant(A,B,E)

friendship(A,B,E)        = 各入口现有的好友判定，不改
                           （直连 A2A：FriendCore::are_friends，对称；/admission：现有边判定）
direct_call_grant(A,B,E) = 本期仅 agent_invoke(A,B,E)；其它类型见 §1.2
agent_invoke(A,B,E)      = E 中存在 from=A, to=B, grant_kind='agent_invoke', status='approved'
                           且形状合法（§2.2）的行
```

这只是关系因素，不是最终授权。身份认证、`ensure_source_owner`、Provider `same_owner` 上界、hidden、outbound interceptor 等现有门槛不变（§3.3）。

### 1.2 其它边类型（R9 的首期边界）

- **直连 A2A**：首期只把 agent_invoke 纳入 OR。非 default profile、rules 维持既有行为：直连路径目前不读 `edge_grants`（`bcs-message-flow/src/a2a_chat/mod.rs:721-750` 只调用 `FriendCore::are_friends`），所以这些边现在不放行，本期仍不放行。
- **以后纳入某一类型的前提**：先由单独的变更定义该类型可测试的 direct-call allow 判定，以及 deny/冲突处理。
- **始终不得放行**：owner、manager、revoked、反向边、跨环境边、形状非法的边，以及规则条件不满足的边。
- **/admission**：其它类型维持现有宽松行为，即任一 approved profile/rules 边都放行并返回 B.default ref。本期不收紧也不扩大。
- 仓库内未发现写入 rules 边或非 default profile 边的生产代码（`insert_grant` 的生产调用点只有 `bcs-edge-permission/src/connect.rs:683,707`）。这只说明本期暂缓风险较低，**不能证明生产库没有这类数据**。上线前要用 SQL 盘点；即使存在，本文也不改变它们的现有行为。

### 1.3 非目标

- 不改变好友语义、好友列表、Connect/unfriend、friend markers、legacy 镜像；agent_invoke 边永远不显示为好友。
- 不改群、Session、组织路径（R8）。
- 不新增 `RequestKind`，不建审批/资格/permit，不做跨 Provider 授权，不求值规则，不做通用事件平台。

## 2. 数据模型

### 2.1 边形状

| 列 | 值 |
|---|---|
| `from_id` / `to_id` | Bot ID；不允许 `human_` 前缀，不允许 from = to |
| `env` | E |
| `grant_kind` | `agent_invoke` |
| `grant_ref_id` | `0` |
| `rules` | SQL `NULL` |
| `status` | `approved` / `revoked`；应用层从不物理删除 agent_invoke 行 |
| `originator_policy_type` | `any`（R2） |
| `originator_policy_data` | SQL `NULL` |

### 2.2 形状校验

- 写入前校验，拒绝任何不符合 §2.1 的 agent_invoke 行（可参考 #4428 的 `validate_agent_invoke_shape`，需改为 `any`）。
- 读取时再次校验：运行时 approved 读取中任一 agent_invoke 行非法，整次读取返回完整性错误（§3.4）。
- **管理读取与写入（R10）**：对目标 from/to/env/kind 的旧记录做完整形状校验，不能通过只筛 `ref=0` 或合法状态将非法记录隐藏为 absent。合法 approved/revoked 行按正常管理流程处理；任一非法行返回完整性错误，不能报 Unchanged、Reactivated 或 Revoked。
- 条件写入必须与上述校验一致，不能仅在前置读取时校验，随后只按唯一键和 status 无保护地更新；INSERT 也不能绕过已发现的非法同 pair 记录另建一条规范记录并报成功。
- 本次管理操作不修改已发现的非法记录，不补齐、覆盖或修复字段；记录完整性错误及可信定位信息，不输出敏感字段。需要修复时走独立、明确授权的处置流程，本期不新增修复平台。

### 2.3 Schema

**前提**：036/037 迁移已执行，`edge_grants` 唯一键已是 `(from_id,to_id,env,grant_kind,grant_ref_id)`（`apps/bcs/migrations/mysql/036_bot_authority.sql:48`，SQLite `037_bot_authority.sql:27`）。

在此前提下，新增这个 kind 本身**不需要新 DDL**：

- `grant_kind` 是 `VARCHAR(32)` / `TEXT`，没有 CHECK 约束。
- 好友判定都过滤 `grant_kind='permission_profile'` 且 ref 指向 default。
- authority 的所有写入，以及 `bot_provider_reactivation.rs:118` 的 DELETE，都只作用于 `grant_kind IN ('owner','manager')`。

"无 DDL"**不等于没有兼容或发布风险**，见 §7。§5 的对端列表如经测量需要覆盖索引，那是本文唯一可能的迁移。

## 3. 运行时准入

### 3.1 规则

直连 Bot→Bot 调用中，非组织路径上凡是现在检查好友的分支，改为 `friendship OR agent_invoke(A→B)`；其余不变。

### 3.2 入口

| 入口 | 本期 | #4428 参考实现的差异 |
|---|---|---|
| `ensure_target_reachable`（同步 `chat()`、`start_async_chat()`、排队受理、`prepare_direct` 发送前重检共用） | protected/private 分支：`are_friends OR agent_invoke` | 一致 |
| `ensure_organization_target_reachable`（带 `organization_code`） | **不改**（R8） | #4428 在 private 分支加了 agent_invoke，须撤回 |
| `/admission` → `check_admission` | 既有接口及请求 env 优先的解析逻辑不变；使用已解析环境，在 same-owner 分支之后命中 agent_invoke 时返回 `AuthzGrantRef{kind: AgentInvoke, ref_id: 0, source: EdgeGrant}`；其它类型维持旧行为 | 授权识别参考；环境行为按 §4.5 回归 |
| `build_authz_context` | 保留 AgentInvoke ref；当前无生产调用方 | 一致 |
| 群/Session、Connect、好友列表、candidate、friend markers、镜像 | 不改，只做回归 | — |

### 3.3 不变的上界与生效范围

- 现有上界全部不变：source 认证、`ensure_source_owner`、Provider `same_owner`（`bcs-bot/src/core/collaboration_policy.rs`，跨 owner 一律 Forbidden，agent_invoke 不能绕过）、hidden、自调用、public、交付可用性、outbound interceptor。
- **授权边存在，不保证调用一定成功。** 例如在 `same_owner` Provider 下，同 owner 的调用本来就放行，跨 owner 的调用被上界拒绝，这条边对结果没有影响。管理接口**不因此拒绝 add**，照常按 R3 处理；这一点在接口文档和 get 的响应说明中写明。

### 3.4 精确读取：`find_approved_agent_invoke`

```text
SELECT id, env, from_id, to_id, grant_kind, grant_ref_id, rules, status,
       originator_policy_type, originator_policy_data
FROM edge_grants
WHERE from_id = ? AND to_id = ? AND env = ? AND grant_kind = 'agent_invoke' AND status = 'approved'
  AND <逐字节比较的残差条件，同 #4428 runtime_grants.rs 的做法>
```

- 走唯一键前缀 `(from_id,to_id,env,grant_kind)`。**不加 `grant_ref_id=0` 条件**，这样 ref 非法的行也会被读出并报错，不会被静默忽略。
- 返回 `ServiceResult<bool>`：
  - 0 行 → `Ok(false)`：当前环境没有此授权。
  - 每行解码并做形状校验，全部合法且至少 1 行 → `Ok(true)`。按唯一键，合法行最多 1 行，多出的行必然非法。
  - 任一行非法 → `Err`，内部完整性错误，并记录 `edge_integrity_error` 日志（含 edge_id、env）。
  - DB 读取失败 → `Err`，向上传播。
- 入口对 `Err` 的处理：调用失败并返回内部错误；不回退为拒绝或放行，不缓存。
- **其它环境的边不参与**：按 env 过滤，结果是 `Ok(false)`，入口按原有的拒绝语义处理（`NotFriends` / `BotNotFound` / admission deny），不报内部错误。
- 成本：判定顺序是 public → 好友 → agent_invoke，只在原本会被拒的路径上多一次单 pair 的索引读。

### 3.5 已知既有问题（不在本文）

- `/admission` 对"仅有反向 default 边"的好友会拒绝（`is_authorized` 只看 A→B）。

## 4. 管理能力

### 4.1 分层

```text
bcs-api-http v1 route（Provider Bearer 认证，协议转换）
  → bcs_service_api::application::AgentInvokeEdgeService
      实现：services/bcs-edge-permission（新模块）
      负责：鉴权、Bot 校验、调用 repo、业务日志、操作观测
  → bcs_service_api::port::repo::AgentInvokeEdgeRepoPort
      实现：DbEdgeGrantStore（MySQL/SQLite）、memory、Noop/Mock
      负责：SQL、形状校验、存储层日志
```

```rust
pub enum EdgeOutcome { Created, Reactivated, Revoked, Unchanged, Absent }

pub struct EdgeChange {
    pub before: Option<EdgeStatus>,
    pub after: Option<EdgeStatus>,
    pub outcome: EdgeOutcome,
}

#[async_trait]
pub trait AgentInvokeEdgeRepoPort: Send + Sync {
    async fn approve(&self, from: &str, to: &str, env: &str) -> ServiceResult<EdgeChange>;
    async fn revoke(&self, from: &str, to: &str, env: &str) -> ServiceResult<EdgeChange>;
    async fn get(&self, from: &str, to: &str, env: &str) -> ServiceResult<Option<EdgeGrant>>;
    async fn find_approved(&self, from: &str, to: &str, env: &str) -> ServiceResult<bool>; // §3.4
}
```

`EdgeChange` 只承载本次状态变化结果，不要求携带 `edge_id`。外部通过 from/to 和入口确定的环境识别关系；HTTP DTO 不暴露内部 `EdgeGrant`，get 只映射其对外需要的状态等字段，不返回内部行 ID。

conformance 测试放在 `bcs-test-support/src/contract/repo/`，MySQL 与 SQLite 都跑。

### 4.2 写入语义与并发

现有 DB 插件的事务是固定步骤列表，不支持读后分支（`plugin-api/bcs-db-api`）。因此每个结果都以**本请求执行的那一条条件 SQL** 为生效点，不依赖交互式事务或行锁。下文"按键"指 `(from,to,env,'agent_invoke',0)` 加逐字节残差条件。

**管理完整性前提（R10）**：add/revoke/get 均按 §2.2 校验目标旧记录（包括 revoked，不按 ref=0 隐藏非法行），先判定完整性，再判定状态与 outcome。下文 `<合法形状条件>` 指被更新行满足 §2.1 的字段约束（包括 rules/policy 的值及 NULL 约束），须与校验器一致；只有状态符合而形状不合法的记录不能被 UPDATE 命中。条件写入未命中时，通过管理读取区分非法记录、无行和合法并发状态变化，非法记录立即报完整性错误，不进入并发重试。实现时应验证读取与条件写入之间的竞态，不能仅依赖一次前置校验。

**approve（add）**，最多尝试 3 次：

1. 执行 `UPDATE … SET status='approved' WHERE <按键> AND <合法形状条件> AND status='revoked'`。影响 1 行 → **Reactivated**（before=revoked，after=approved），直接返回本次变化结果，不回读 `edge_id`；恢复仍作用于原行，不创建新行。
2. 否则执行**普通 INSERT** 写入规范行。不用 `INSERT IGNORE`（MySQL 会把部分数据错误降级为警告），也不用盲 UPSERT。
   - 成功 → **Created**（before=无，after=approved），直接返回本次变化结果。驱动已有的 `last_insert_id` 可供存储层日志使用；未提供也不补查，不影响成功结果。
   - 报唯一键冲突（`DbError::is_duplicate_key`，`bcs-db-api/src/lib.rs:81`）→ 做一次管理精确读取，先校验形状，再判断状态：
     - approved → **Unchanged**（before=after=approved，来自读取）；
     - revoked（步骤 1 之后被并发撤销）→ 重试；
     - 形状非法 → 完整性错误。
   - 其它错误 → 返回 Err。
3. 3 次都未完成 → 返回冲突错误（409 `agent_invoke_concurrent_update`），不报成功。

**revoke（撤销）**，最多尝试 3 次：

1. 执行 `UPDATE … SET status='revoked' WHERE <按键> AND <合法形状条件> AND status='approved'`。影响 1 行 → **Revoked**（before=approved，after=revoked）。
2. 否则管理精确读取并先校验形状：非法 → 完整性错误且不修改；无行 → **Absent**；合法 revoked → **Unchanged**；合法 approved（被并发恢复）→ 重试。
3. 3 次都未完成 → 409。

**不为 ID 补查**：外部不需要持有 `edge_id`，因此成功写入后不再发起获取 ID 的查询，也不存在“写入成功、补查 ID 失败”的响应分支。完整性校验、并发冲突判定和 get 本身所需的读取仍保留，它们不是为获取 ID 而新增的查询。日志中的 ID 仅取自已有写入结果或业务必需读取；拿不到时记 `-`，使用已知业务键与 traceId 关联。真实 DB 写入失败或提交结果不明仍须传播，不能伪装成功。

**为什么结果准确：**

- 唯一键保证只有一行。
- `status` 条件保证每次状态转换只有一个请求的 UPDATE 能命中。MySQL 中 `status` 值确实改变，所以不受 CLIENT_FOUND_ROWS 设置影响。
- 普通 INSERT 只有一个请求能成功。
- 因此 Created、Reactivated、Revoked 只会归属到真正执行了那条语句的请求；Unchanged、Absent 来自读取，不产生写入。存储日志只按本请求的生效语句记录，不会把其它请求的结果算到自己头上。

**最小并发测试**（SQLite 与原生 MySQL 都要跑；原生 MySQL 测试必须在 CI 中实际执行，不能只在本地标 ignored）：

1. N 个并发 add 作用于不存在的边：恰好 1 个 Created，N-1 个 Unchanged，表中 1 行。
2. N 个并发 revoke 作用于 approved 边：恰好 1 个 Revoked，其余 Unchanged。
3. add 与 revoke 交错：各请求结果能排成合法序列，最终状态等于最后一个生效语句的结果；存储日志中 `change≠none` 的条数等于 Created + Reactivated + Revoked 的总数。

### 4.3 操作结果

| 操作 | 结果 | 不做的事 |
|---|---|---|
| `add(A,B)` | Created / Reactivated（同 `edge_id`）/ Unchanged | 不写好友边、反向边、profile，不覆盖其它 kind |
| `revoke(A,B)` | Revoked / Unchanged / Absent | 只改这一行。好友、public 等其它通路仍有效时，A 仍可能调用 B——**这不是撤销失败**，响应中说明 |
| `get(A,B)` | approved / revoked / absent，附时间；不返回 `edge_id` | 不回答"A 最终能否调用 B" |

### 4.4 鉴权（R3）

1. 从 Bearer 认证 Provider P（沿用 `provider_core.authenticate_provider_admin`），要求 active、未禁用；失败 → 401。
2. 在 E 中读取 A、B 的 Provider 绑定（`get_provider_bot_binding_by_bot_uuid`），要求 `P == provider(A) == provider(B)`，且两端绑定有效。
3. 任何不满足（只匹配一端、两端各异、无绑定、绑定已禁用、Bot 不存在）→ 统一返回 403 `agent_invoke_forbidden`，不产生写入。三个操作规则相同；get 同样受限，因为它涉及边明细的可见性。
4. 依赖读取失败 → 500，不伪装为 403 或 absent。
5. 先鉴权再读边；即使操作对象是已撤销的旧边，也按当前绑定重新鉴权。
6. 参数校验：from = to、`human_` ID、ID 为空 → 400。

**Provider 归属变化**：已核实 Bot 的 Provider 归属不能替换：

- `attach_provider_bot` 只允许首次归属，或同 Provider 下 plugin→gateway 的转换，其它情况返回 "Bot Provider membership cannot be replaced"（`bcs-bot-store/src/bot_provider_storage.rs:501-507`）。
- tombstone 重新激活要求原 provider_ref 记录和原绑定一致（`bot_provider_reactivation.rs:24-52`）。

所以不存在"换绑后无人可管理"的路径，R3 不需要放宽。**Bot 退役**时绑定被置为 `disabled`（`bot_provider_storage.rs:695`）：管理操作返回 403，运行时查不到目标，边自然失效；同一 Provider 恢复该 Bot 后，边重新生效、也可以再被管理。这与好友边的行为一致（重新激活保留 runtime 边）。

### 4.5 环境（R5）：保留既有入口行为

**既有 `/admission` 不新增接口，也不修改环境解析规则。** 现有路由（`crates/adapters/http/bcs-http/src/routes/admission.rs:20`）已经实现：

```rust
let env = q.env.unwrap_or_else(|| state.manifest_env.clone());
```

即请求提供 env 时使用请求值，未提供时使用服务端环境。该值随后传给 `check_admission`。本次新增的 agent_invoke 识别复用这个已经解析出的环境，按其对应的数据判定；不增加“必须等于服务端环境”的限制，也不把该行为视为待修复问题。这里描述的是数据环境的选择，不要求改变现有数据库连接或存储隔离实现。

| 入口 | 本期环境行为 |
|---|---|
| 既有 `/admission` | 沿用请求 env 优先、未提供时使用 `state.manifest_env`；好友/profile/rules 的既有判定与新增 agent_invoke 判定使用传入的同一环境 |
| 新增 agentInvoke 管理接口、全类型对端列表 | 使用启动时解析的服务端 E；请求无需带 env，若携带则只比对，不一致 → 400；响应回显 E |
| 直接 A2A | 沿用现有服务端 `edge_permission_env`，不因 `/admission` 的既有能力新增请求环境覆盖 |

- 新管理 service、repo、对端列表及直接 A2A 使用的 E 来自现有 bootstrap 环境解析（`crate::env::resolve_env()`）；不另造一套解析机制。
- 同一次操作的查询和判定复用入口确定的环境，相关日志中的 `env` 记录**实际使用的环境**；不能用服务端默认值覆盖 `/admission` 请求实际选定的环境。
- 现有解析在未配置时会回退为 `dev`。部署检查项：生产实例必须显式配置环境，并在启动日志中核对解析值。本文不修改解析逻辑。

### 4.6 REST 草案（路径、DTO、Bot 标识在实施前按 v1 契约定稿）

```text
PUT    /api/v1/collaboration/agent-invoke-edges/{from_bot_id}/{to_bot_id}   # add，幂等
POST   /api/v1/collaboration/agent-invoke-edges/{from_bot_id}/{to_bot_id}/revoke   # 撤销，业务幂等
GET    /api/v1/collaboration/agent-invoke-edges/{from_bot_id}/{to_bot_id}   # get
```

- 响应使用 v1 `Envelope`（含 `traceId`），管理写入的 `data` 为 `{from_bot_id, to_bot_id, env, status, outcome}`；get 返回关系标识、status 及时间。所有新增管理接口均不返回 `edge_id`，外部不持有或使用内部行 ID 管理关系。
- 错误：400 参数非法；401 未认证；403 `agent_invoke_forbidden`；409 并发冲突；500 内部或完整性错误。
- 边不存在时返回 `status: "absent"`，不用 404，避免与 Bot 不存在混淆。

**撤销操作已确认采用显式 `POST …/{from_bot_id}/{to_bot_id}/revoke`**，不暴露同资源的 DELETE 或通用 status PATCH。此选择是为了表达“撤销后仍可查询、可以恢复”的授权生命周期，并非 HTTP DELETE 必须对应物理删除。

- 请求无 body；沿用 Provider-admin Bearer、三方 Provider 一致鉴权、服务端环境及可选请求 env 比对规则。
- 只撤销指定方向的 agent_invoke 行，不物理删除、不建立不存在的行、不修改反向边或好友关系；不表示禁用 Bot 或禁止所有调用通路。
- 以下正常结果均为 HTTP 200，使用上面的 v1 Envelope；`data` 包含 from/to、env、status 和 outcome，不返回 edge_id：

| 操作前状态 | 返回 `status` | 返回 `outcome` |
|---|---|---|
| approved | revoked | revoked |
| revoked | revoked | unchanged |
| 不存在 | absent | absent |

- POST 的业务操作保持幂等，重复调用不重复改变状态；不是对“所有 POST 天然幂等”的假设。非法旧记录仍按 R10 返回完整性错误，记录保持不变。

## 5. 只读对端 Bot ID 列表（独立功能，R4）

```text
GET /api/v1/collaboration/bots/{bot_id}/edge-peers?direction=in|out&cursor=<opaque>&limit=<1..100，默认 50>
→ data: { "items": ["bot_x", "bot_y"], "next_cursor": "…" | null }
```

- **鉴权**：E 中任一 active Provider 都可以查询 E 中任一 Bot，不要求绑定关系；无效凭据 → 401。只返回 Bot ID，不开放任何写权限。
- **语义**：
  - E 中任意 kind、`status='approved'`、两端都是 Bot 的边。
  - `out` 取 `to_id`，`in` 取 `from_id`，去重。
  - 只返回 E 中已注册且未退役的 Bot。
  - `revoked` 不出现。
  - 结果**不是**好友、可调用或工具权限的证明。
- **分页**：按对端 ID 二进制序做 keyset 分页，cursor 编码上一页最后一个 ID，`limit` 上限 100。
- **性能是验证项，不是承诺**：去重、多 kind、有效 Bot 过滤和排序叠加后，每页的扫描量是否有界，需要用 MySQL/SQLite EXPLAIN 和高扇出用例测量后再下结论。不够则新增覆盖索引（§2.3），或调整查询。
- 每次查询都写业务访问日志（§6.3）；限流机制在实施前定稿（§11）。

## 6. 日志与可观测性（R6）

### 6.1 两层，都是必需

| 层 | 职责 | 输出位置 |
|---|---|---|
| 存储层 | 记录 `edge_grants` 应用内写路径上实际发生的变化 | 独立 text 输出。建议 target `bcs_edge_grant_change`，在 `bootstrap/bcs/src/logging.rs:43` 的 `effective_outputs` 中像 `bcs-warning.log` 一样注册为 `edge-grants.log`，按天轮转 |
| 业务层 | 管理操作的业务结果与来源身份 | 由各服务选择合适的输出；可以和存储层共用同一 target，但**这只是实现选择，不是要求** |

两层通过 `env` + `trace_id`（以及可用的 `edge_id`、`request_id`）关联。

### 6.2 存储层

- 在写语句成功、或组合事务提交成功**之后**，每次 store 写方法调用输出一条；不在事务内写文件。tracing 本身是尽力而为，日志失败不影响 DB 结果。
- 崩溃窗口内可能 DB 已提交而日志缺失，所以这**不是**审计账本。
- 字段：`layer=storage operation env edge_id from_id to_id grant_kind grant_ref_id before_status after_status affected_rows change coverage trace_id trace_source result`。
- `change` 取值区分"实际变化"和"操作成功"：
  - `created` / `reactivated` / `revoked` / `deleted`：本次确实发生了变化；
  - `none`：执行了写语句但 0 行变化，或幂等无变化；
  - `unknown`：语句成功，但无法判断是否发生变化（例如盲 UPSERT）；
  - `summary`：批量语句，只有汇总数。
- 不记 rules、policy 原文和凭据。
- **默认不为写日志额外查库**；拿不到的字段记 `-`，并通过 `coverage` 如实标注。

**写路径覆盖矩阵：**

| 写路径 | 能拿到的字段 | change | coverage | 阶段 |
|---|---|---|---|---|
| `AgentInvokeEdgeRepoPort::approve` / `revoke`（新） | 完整业务键、before/after、outcome；edge_id 仅在已有写入结果或业务必需读取中可得时记录，否则为 `-`，不为 ID 补查 | created / reactivated / revoked / none | `row`（由完整业务键定位，不要求内部 ID 必填） | P2 |
| `DbEdgeGrantStore::insert_grant`（Connect，盲 UPSERT） | env、from、to、kind、ref、写入后的 status、edge_id（现有回读） | `unknown`（无法区分新建/复活/无变化） | `partial` | P2 |
| `revoke_grant(edge_id)`，无条件 UPDATE（unfriend：`connect/lifecycle.rs:563,583`） | env、edge_id、affected_rows | `unknown`（只知道匹配到行） | `partial`（无 from/to） | P2 |
| `revoke_grant_if_active` / `revoke_relation_if_active`（owner 移除好友：`connect/lifecycle.rs:688`） | env、每个 edge_id 是否发生了转换 | revoked / none | `partial`（无 from/to） | P2 |
| authority：`bcs-edge-permission-store/src/authority/{managers,transfers,ownership_sync,lifecycle}.rs`（owner/manager，组合事务） | 每步的 affected_rows 和语句参数（env、to_id，部分有 from_id） | 单键条件语句可到行级；多行语句为 `summary` | 逐条语句确定，缺省 `summary_only` | P4 |
| `bcs-bot-store/src/ownership_managers.rs:79`（多行 INSERT … ON CONFLICT） | env、to_id、行数 | `summary` | `summary_only` | P4 |
| `bcs-bot-store/src/bot_provider_reactivation.rs:118`（**物理 DELETE** owner/manager） | env、to_id、删除行数 | `deleted`（汇总） | `summary_only` | P4 |
| 外部 SQL、`migrations/etl/*`、人工改库 | — | — | **不覆盖**；如需覆盖另议 CDC | — |

- 好友路径缺少的 from/to，可通过同一 `trace_id` 下好友业务日志里的边明细补齐。如果要求存储日志自身就有完整 from/to，需要调用方把已持有的 `EdgeGrant` 传进来（port 变更）或额外查库，届时另行决定。
- **完成口径**：P2 完成时，只覆盖了 runtime 边（agent_invoke 和好友）的应用内写路径，属于**部分覆盖**。P4 完成后，才评估是否达到"应用内全表覆盖"。凡带 `partial` 或 `summary_only` 的路径，都不能称为逐边全表审计。

### 6.3 业务层

- `AgentInvokeEdgeService`：每次操作完成后（成功或失败）输出一条：`layer=business operation=add|revoke|get|list_peers env from_bot_id to_bot_id provider_id auth_result outcome error_code trace_id request_id latency_ms`。
  - `auth_result` 记三方一致判定的结果，以及拒绝原因的类别（只进日志，不返回给调用方）。
  - Provider REST 调用没有终端用户身份，不填 `user_id`，也不臆造。
- **好友管理**（Connect 的 accept/reject、unfriend、owner 移除好友）：操作完成后输出业务日志，带可信的 `user_id` 或 Bot 身份、涉及的 `edge_id` 和 from/to、实际业务结果。双向边或多步写入部分失败时，按实际结果记录，不能写成整体成功。阶段 P4。
- 任何业务日志都不输出 Bearer、token 或 rules 原文。

### 6.4 traceId 贯通

- **由操作入口负责确保有且只有一个 trace**：
  - HTTP 请求沿用入口已有的 `HttpServerTraceId` / 日志关联；
  - 没有 trace 的入口（后台任务、定时同步等）在入口生成一次，并通过 `with_log_correlation` / `in_current_log_context`（`bcs-tracing-api/src/log_correlation.rs:68,75`）建立上下文。
- 存储层和业务层都只读取 `current_log_correlation()`（同文件 `:54`），**自身不生成**。读不到时记 `trace_id=-`、`trace_source=missing`，作为待补缺口统计，避免各层各自生成而无法关联。
- 需验证：管理 HTTP 路径、Connect 路径、authority 后台同步路径、所有 `spawn` 出去的任务（spawn 前要用 `in_current_log_context` 捕获上下文）。

### 6.5 指标

- 管理操作用 `bcs_observability::observe_result("edge.agent_invoke.add" | ".revoke" | ".get" | ".list_peers", …)` 包裹。
- A2A 的精确读取用 `observe_result("chat.authorize.agent_invoke", …)` 包裹。
- "因 agent_invoke 放行的调用数"，实施时按 bcs-observability 现有能力选择指标或 info 事件。

### 6.6 通知（R7，后置）

不定义 notifier port，不做事件平台。将来如需通知，store 返回的 `EdgeChange` 就是天然载荷，在"提交后出口"和"DB CDC/binlog"之间另行选型。

## 7. 发布、兼容与回滚

### 7.1 发布顺序

1. **R-read（P1）**：先把枚举、映射、形状解码，以及 A2A 和 /admission 对 agent_invoke 的识别，发布到**全部实例**。
2. **R-write（P2）**：全部实例都运行 R-read 及以上版本之后，才开放管理写入。

如果两者合并在一次发布中，滚动期间会出现新实例已写入、旧实例仍拒绝的窗口（只会误拒，不会误放行），需要明确接受后才能这样做。

### 7.2 兼容检查（实施时在最终基线上复核）

1. **解码路径**：
   - `grant_kind` 只在 `row_to_edge_grant` 中解码（`bcs-edge-permission-store/src/mapping.rs:112`）。它唯一的生产调用方 `list_active_grants`（`edge_grants.rs:86-123`）的 SQL 过滤了 `IN ('permission_profile','rules')`。
   - 其它读取 `edge_grants` 的生产 SQL，要么显式按 kind 过滤，要么只做 COUNT（`bcs-bot-store/src/persistent_repo/retirement.rs:331,390`）。
   - 因此旧版本不会解码 agent_invoke 行。
2. **穷尽枚举**：`grant_kind_str`（`mapping.rs:327`）、serde、`is_runtime_grant` 类辅助函数。
3. **`AuthzGrantRef` 消费方**：只有 `/admission` 的 HTTP 响应会序列化 `grants[].kind`（`bcs-http/src/routes/admission.rs`）。仓库内 backend、gateway、frontend 都没有调用它。外部调用方必须能接受 `"agent_invoke"`，在发布说明中写明。
4. **接线**：
   - `DbEdgeGrantStore`（MySQL/SQLite）、`MemoryEdgeGrantStore`、Noop（`bcs-test-support/src/edge_permission_noop.rs`）、Mock；
   - bootstrap 组合根 `server_infrastructure.rs`：A2aChat、admission、新 service、HTTP state；
   - 生产环境必须注入，缺少时启动失败，并加 bootstrap 接线测试。

### 7.3 回滚

- 回滚到不认识该 kind 的版本后，agent_invoke 行仍留在表中。旧版本按 §7.2-1 不会读到它们，相关调用回到"非好友即拒绝"；旧版本没有管理接口。重新发布新版本后恢复。
- 如需永久撤除：由运维执行 `UPDATE edge_grants SET status='revoked' WHERE grant_kind='agent_invoke'`（不物理删除）。这属于外部 SQL，不在应用日志覆盖范围内（§6.2），需要人工留痕。
- 回滚演练纳入 P2 验收：写入 agent_invoke 行后，用旧版本二进制启动并跑好友、admission、A2A 的冒烟测试，不应出现解码错误。

## 8. 生命周期边界

- **Bot 退役 / 恢复**：见 §4.4。
- **Provider 归属**：不可替换（§4.4），不需要额外处理。
- **好友与 agent_invoke 独立**：任一方撤销不影响另一方；全部撤销后，public、same-owner 等独立通路仍按旧语义放行。

## 9. #4428 需要与本文对齐的地方

1. `originator_policy_type` 从 `same_as_from` 改为 `any`（R2），形状校验同步修改。
2. 删除 `RequestKind::AgentInvoke`（本期没有请求流程）。Connect lifecycle 中 `request_kind == Connect` 的过滤可以保留作加固。
3. **撤回** `ensure_organization_target_reachable` 中的 agent_invoke（R8）。
4. A2A 改为调用 §3.4 的 `find_approved`，不再读取并解码整个 pair 的 runtime 边。
5. `A2aChat::with_edge_grants` 在生产中改为必须注入（§7.2-4）。
6. #4428 合入后 `is_authorized` 已无生产调用方：标记为 deprecated，不再扩展其语义。
7. 把 #4428 写进 08-18 spec 的那一节移到本文，08-18 只保留一行指引。
8. #4428 已于 2026-12-02 rebase 到 `30a6fdf5d`。完成上述对齐后，须在当前基线上**重新验证**；其原 PR 描述中的测试结论不能直接沿用。

## 10. 分期与验收

P1～P4 都属于本期，MQ 后置。每个阶段都在 MySQL 和 SQLite 上验证，并分别记录已运行、未运行和部署证据。

### P1 — 读能力与运行时准入

- **判定真值表**，A→B、B→A 各跑一遍：
  - 仅好友、仅 agent_invoke、两者都有；
  - 撤销任一条后另一条仍有效；
  - 反向 agent_invoke 不授权；
  - **其它 env 中的边 → 当前环境无授权**（按入口原有的拒绝语义）；
  - 形状非法的行 → 完整性错误；DB 读取失败 → 错误；
  - 全部关系撤销后，public / same-owner 仍按旧语义放行。
- **R9 边界**：非 default profile 边、rules 边、owner/manager、revoked 边在直连 A2A 中不放行（与现状一致）；/admission 对它们的行为与现状一致。
- **入口**：同步 `chat()`、异步 `start_async_chat()`、排队受理、`prepare_direct` 重检、`/admission` 分别测；组织路径保持原行为。
- **回归**：hidden、same_owner Forbidden、interceptor；群/Session、好友列表、Connect 不受影响，也不把 agent_invoke 显示为好友。
- **既有 `/admission` 环境回归**：不传 env 使用服务端环境；显式传同环境使用该环境；显式传不同环境按请求环境判定，不因不同而返回 400。同一 A/B 在两个环境中授予不同的边，验证既有关系判定和新增 agent_invoke 识别都使用入口已解析的环境，相关日志不得误记为服务端默认环境。不新增环境参数校验规则。
- **兼容**：§7.2 的复核清单。

### P2 — 管理能力、runtime 边存储日志、业务日志、指标

- port（DB/memory/Noop/Mock + conformance）、service、三个 REST。
- **鉴权矩阵**，add/revoke/get 各跑：
  - 三方一致 → 通过；
  - 只匹配一端、两端各异、无绑定、绑定已禁用（含 Bot 退役）、Provider 已禁用 → 403，且无写入、无 profile 或边副作用；
  - 依赖失败 → 500。
- **结果与并发**：五种 outcome 都覆盖；§4.2 的三组并发测试。
- **撤销 REST 契约**：使用无 body 的 POST `/agent-invoke-edges/{from_bot_id}/{to_bot_id}/revoke`；approved/revoked/absent 三种正常结果均返回 200 及正确 status/outcome。重复请求不重复变更，不物理删除记录、不影响好友或反向授权；原资源 DELETE 不触发撤销（405）。
- **不向外返回或补查 ID**：add/revoke/get 的 HTTP 响应均不包含 `edge_id`；模拟写入成功但无 `last_insert_id`，仍正常返回 Created。用 DB 调用序列断言证明成功 INSERT/状态 UPDATE 后没有为获取 ID 发起的查询；此前完整性校验、并发判断所需读取不因此移除。存储日志缺少 ID 不影响业务结果。
- **管理完整性（R10）**：
  - 合法 revoked 行 add → Reactivated，edge_id 不变；合法 approved 行 add → Unchanged。
  - 非法 revoked 行 add → 完整性错误，所有原字段保持不变，不另建规范行掩盖错误。
  - 非法 approved 行 add/revoke → 完整性错误，不能报正常 Unchanged/Revoked，原记录保持不变；get 同样不得返回正常记录或 absent。
  - 覆盖非零 ref、非 NULL rules、错误 policy/data 及非法 status；管理读取不能因过滤条件而漏掉这些行。
  - 用受控故障注入覆盖前置读取后、条件更新前记录变为非法的情况，证明不能只靠前置校验；合法记录的幂等与并发测试继续通过。
- **日志**：
  - 两层字段齐全，`change` 分类正确（不会把 none/unknown 记成变化）；
  - 按 `trace_id` 可关联，各层不各自生成 trace；
  - 日志写失败时 DB 操作仍成功；无敏感字段；
  - §6.2 矩阵中 P2 范围内的路径都已覆盖，并明确标注为**部分覆盖**。
- **新管理接口环境**：E 回显正确；请求带不一致的 env → 400。此项不适用于保持现有参数优先行为的 `/admission`（P1 单独回归）。
- **发布**：§7.1 的顺序，§7.3 的回滚演练。

### P3 — 对端列表

- in/out、去重、排除 Human、排除 revoked、排除无效 Bot、跨 env 隔离。
- 分页稳定、`limit` 上限、任一有效 Provider 可读、无效凭据被拒、限流生效、访问日志。
- EXPLAIN 和高扇出测量，结论写进验收记录。

### P4 — 日志补全

- authority 和 bot-store 写路径（含物理 DELETE）的存储日志，`summary_only` 要显式标注。
- 好友管理业务日志。
- 后台路径的 trace 贯通验证。
- 完成后评估是否达到"应用内全表覆盖"（§6.2 的口径）。

### 后续

MQ/CDC 通知选型与 OCB 联调。

## 11. 待确认与实施前定稿

### 已确认，不再列为开放问题

- 撤销授权使用 `POST …/{from_bot_id}/{to_bot_id}/revoke`；不采用 DELETE 或通用 status PATCH，状态转换、幂等和鉴权保持不变（§4.6）。
- `/admission` 是既有接口，直接沿用已经实现的请求 env 优先逻辑，本次只扩展授权类型识别（R5、§4.5）。
- 管理写入不恢复、撤销或自动修复非法旧记录；校验与实际条件写入一致，返回完整性错误并保留原记录（R10、§2.2、§4.2）。
- 外部不需要持有 `edge_id`，管理响应不返回该字段；成功写入后不为获取 ID 补查，因此删除此前“补查 ID 失败如何返回”的待定项（§4.1、§4.2、§4.6）。

### 实施前的技术定稿（不涉及产品范围）

1. 其余 REST 路径、DTO，以及 Bot 标识用 BCS `bot_id` 还是同时支持 `provider_bot_ref`（按 v1 契约）；撤销的 POST `/revoke` 形式已确认，不再作为开放选择。
2. 对端列表的限流机制：网关是否已有按 Provider 的限流可以复用。
3. 对端列表是否需要新增覆盖索引（看 §5 的测量结果）。

### 以后另议（不阻塞本期）

- 组织路径是否纳入 agent_invoke。
- 其它边类型的 direct-call allow 判定（R9）。
- 好友存储日志是否需要自带完整 from/to（§6.2）。
- MQ/CDC 通知。
