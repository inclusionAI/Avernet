# 用 default profile 边承载 Bot 单向授权：实施 Spec

> Rebase note (2026-12-10): this document includes the original inventory and
> phased design, not a live inventory of `dev`. Base `394411b15b` already includes
> reciprocal friendship reads, atomic Connect writes and legacy friendship
> retirement. Preserve those implementations; see [architecture review](architecture-review.md)
> for this PR's log-context and application-boundary corrections.

> 状态：修订 7（2026-12-08）。当前实施包已收敛为单向 REST → service → DAL、default 补建与边写入的原子事务、业务/DAL 两层日志（§0.1–§0.4、§7.1、§9）。数据治理和旧门禁改造由另一会话推进；第二期见 §10，不在本次实现。本期代码与验证进度见 [plan.md](plan.md)；本任务不代表存量数据已修复或联合发布已就绪。
> 原调研基线：`dev=04de135aa`。2026-12-06 在 `dev=bfe4c494292d1d19bfd8c89a01e2174606eb4728` 复核了主要关系 store、Connect、好友、A2A、群和 Session 模块，相关路径未变；不是全仓或生产验收。
> 当前实施采用目标 Bot 的 default profile 承载单向边，不新增独立授权 kind/profile。已确认的鉴权、环境、revoke 和不暴露 edge_id 等契约继续保留（§9）。§1–§6 的整体迁移背景不等于本任务全部工作清单。
> 对外单向接口详情：[directed-rest-api.md](directed-rest-api.md)（公共约定、三个接口的请求/响应和基础错误处理；原子存储要求见 §0.2）。

## 0. 结论

可以做，但有两个前提，缺一不可：

1. **"好友"不再是独立实体，而是派生状态**：好友 ⇔ 两个方向的 default 边都有效（Human→Bot 只需一条）。`bcs_friendships`、`bcs_actor_relations` 降为展示镜像，最终不再参与任何判断。
2. **开放低层单向 API 之前**，必须先把所有"任一方向有边就放行"或读无方向旧表的门禁和列表改成按方向严格判定（§4），并把存量数据治理完（§5）。顺序反过来，单向边会被宽松谓词当成好友（R-3）。

代价：

- 同一行既是"单向授权"，又是"好友的一半"，两者生命周期耦合（R-1）。
- 约 20 个入口要改，其中会改变结果的门禁有 14 个。
- 需要清理存量数据。
- 低层 API 开放后，回滚不再对称（R-8）。

当前共用 default 边，不承诺独立授权来源生命周期或独立固定模板。整体门禁迁移范围虽包含建群/Session，但由另一会话推进，不纳入本任务实现包。

### 0.1 当前实施包与协作边界（2026-12-08，执行入口）

| 工作 | 本任务范围 |
|---|---|
| 单向关系管理 | 实现 PUT、POST revoke、GET 三个 `/api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}` 相关接口，打通 HTTP → 应用/service → repo/DAL → DB；不是只加路由或 mock |
| 原子写入 | 目标 default profile 不存在才补建，补建与目标方向边建立/恢复处于同一数据库事务；已有合法 default 不覆盖、不修订 |
| 可观测日志 | 新业务链路日志与底层 edge_grants 变更 text 明细日志均必须落实；以 DB 提交为成功口径，日志失败不回滚业务 |
| 另一个会话负责 | edge 表补充数据、现存单边好友的人工分类及修复、friend 严格双边判断等旧门禁/列表/好友写路径改造；本任务不重复编写/执行修复脚本或重构这些模块 |
| 本任务不实现 | `/edges/bidirectional` 新接口、全类型入出度列表、A2A/admission/建群规则改造、跨 Provider 凭证、持久化操作审计、MQ/CDC、通用事件机制 |

可以独立开发和完成本任务的接口/存储验收；**生产开放单向写入前仍须与另一会话完成联调和发布依赖确认**，确保旧门禁不会把单向边放大为双向好友。§6 的全局上线次序不是要求本任务包办其他会话工作。

现存单边安排人工处置一轮：记录环境、原状态、批准依据和处置结果；执行时状态已变化则跳过复核，不盲目补齐或要求所有单边清零。相关执行由另一会话负责。

### 0.2 单向写入的原子事务要求

- A→B 只引用 **B 的 active default**，不为这个操作额外创建 A.default，不创建 B→A，不创建好友审批请求或写旧好友镜像。
- default 确实缺失时，使用既有 default 初始模板及创建约定补建；已有合法 default 原样复用，不重置 rules/revision/digest。多份 active default、错误引用或形状非法的旧边应报错，不自动修复或把异常当缺失。
- PUT 的 Provider/环境/两端 Bot 校验、default 缺失判断与补建、default 引用取得、边建立/恢复及必要状态守卫必须组成一致的事务流程。可有入口预校验，但竞争敏感的归属、生命周期和数据前提须在提交边写入时受保护；不能只依赖事务外旧读数。
- **default 的补建和 edge_grants 写入必须在同一 DB 事务、同一事务连接中**。不得先调用独立提交的 ensure_default_profile，再开始写边事务；缺失 profile 的并发创建冲突须在同一事务模型下处理，必要时有界重试整个事务。
- 任一步执行/校验失败则回滚本次所有 DB 写入：不留下本次新建的孤立 default，也不改变原有关系。并发请求独立提交的 profile/边不属于本次回滚对象。提交结果不确定时按真实错误返回，不谎称确定未写入。
- 事务内为确定 grant_ref_id 读取 default ID 是合法内部操作；禁止写成功后为外部响应或日志补查 edge_id。内部可利用事务返回值，外部不持有 edge_id。
- 普通 INSERT/条件 UPDATE、ExecuteChecked 等沿用现有 DB 抽象；具体步骤由实现方验证，影响行数检查不替代合法形状、default 归属及并发校验。稳定锁顺序、唯一键冲突和重试上限须有测试。
- POST revoke 只撤销本接口管理的目标方向 default-profile 边，不撤反向或其它 profile/rules；不补建 profile，不物理删除。GET 完全只读，不复用会 ensure_default_profile 的 admission 路径。
- 合法的 revoked 和 absent 在 GET 均为 effective=false；DB/解码/完整性错误必须报错。不存在合法当前 default 但有无法解释的旧引用时，不借普通 grant/revoke 自动重指或清理，应交专门处置；无 default 且无相关授权记录的 GET/revoke 可按无有效关系/absent 处理。
- 任一端 Bot 退役：允许鉴权后的 GET/revoke，禁止 PUT 建立/恢复（包括退役时重复 PUT）；撤销需要可信 Provider 归属，不能因退役相关绑定状态机械地全拒绝。Provider 凭据自身无效不因此获豁免。各管理入口统一这一规则，旧入口改造交另一会话协同。

### 0.3 两层可观测日志（本期必做，不是第二期持久化审计）

| 层次 | 切入点与内容 |
|---|---|
| 业务层 | 单向管理请求结果处记录操作、from/to、服务端 env、结果及变化类型、错误类别、耗时、request_id/traceId、经认证的 Provider；仅在实际存在终端用户时记录 userId，不编造 |
| DAL 层 | 在共享 edge_grants 变更/事务提交边界记录独立 text 明细日志，沿用 BCS 现有日志组织方式；记录操作、方向、env、提交结果、实际变化/无变化、已有前后状态等；user/provider 能取得则带，取不到不阻塞 |

- 日志埋点尽量下沉到共享边写入与事务完成处，不在每个管理接口复制 SQL 变更日志。复用该边界的既有写路径一并受益；实现列出实际覆盖的 writer，未经过该边界的旧路径与另一会话衔接，未覆盖前不宣称完成全表所有写入日志。应用外直接 SQL 不可能由应用 DAL 日志自动覆盖。
- 事务内可收集日志所需信息，**只有提交成功后才打印已提交变更明细**；回滚时不打印 created/reactivated/revoked 成功事件。失败尝试可记录失败，重试不得重复声称发生业务变更。
- 区分请求成功与实际变化；重复 PUT/revoke 可为成功但无变化。不能为丰富日志额外查询 edge_id，也不能把后查到的并发状态归因于当前请求。
- traceId 在请求入口取得/生成一次，贯通业务与 DAL；底层不得各自生成。非请求路径缺失时明确标记 missing，不编造同一链路。
- 日志尽力写入，失败不影响已提交业务成功；不与 DB 形成强事务，不发送 MQ，不建设持久化审计表。日志失败的兜底须有界，不能递归写同一个失败日志源。
- 日志不记录 Authorization、Provider token、密钥；测试须验证敏感信息不落日志。
- 日志字段使用 `request_id`、`actor_id`、`caller_type`（user/bot/provider）和 `providerId`；只记录可信调用者，不用目标 Bot 归属冒充调用者。User 不做员工号映射，Bot 不冒充 User/Provider；缺失记 missing，不为日志新增身份查询。既有好友路径将入口选定的 traceId 与 request_id/主体一并通过异步日志上下文传至 DAL，优先入口 ID、其次已有 ambient correlation；两者都缺失时记 missing。不读取原始 header 冒充 trace，不新建 span。
- shared writer 的 `insert_grant` / `revoke_grant` 保留 unknown，不凭 affected_rows 推断前态；条件撤销为 revoked/none，关系撤销只记录实际 revoked。专用输出继续排除 console/普通文件，路径遵循 logging output 配置，详见 [日志说明](../../docs/observability/edge-grant-logging.md)。

### 0.4 当前实施顺序

1. 确认 REST 契约（§9 / directed-rest-api.md），实现 Provider 鉴权、服务端环境与 DTO；复用既有错误封装，不新增专用错误码体系。
2. 定义 service/repo 的单向操作契约，完成同事务 default 补建与边写入，以及纯读取 GET/不补建的 revoke；保持 core 传输无关，不让路由拼 SQL。
3. 接入两层日志及 traceId，完成 §7.1 的接口、存储、并发和故障测试。
4. 对接另一会话的门禁/数据治理结果；分别报告“本任务实现验收”和“联合发布就绪”，不能用其中之一替代另一项。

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
| R-11 | L1 管理权限不得扩大到跨 Provider | 授权由同一 Provider 为其所属两个 Bot 直接建立，不走好友审批 | 跨 Provider 必须报错且无关系写入 | 直接生效已确认（Q-12），跨 Provider 第二期规划见 §10 |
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
- 本任务规范边还要求 rules IS NULL、originator_policy_data IS NULL，查询、条件写入与数据质量盘点使用相同合法性口径；非法旧记录显式失败，普通管理操作不负责修复。盘点 SQL 由另一会话对齐，不把旧脚本视为已完成本轮口径验收。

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
- 已确认单边管理三个请求的响应均只描述路径指定的 from→to：PUT/POST revoke 返回该方向 status/outcome，GET 仅返回该方向是否有效（effective），不区分 revoked/absent。不附带反向边、is_friend、PairState 或 friendship_changed；派生好友变化仅在语义说明中解释。不得把后来查询到的并发变化归因于本请求，不为响应补查内部 ID。

### 3.4 业务事务边界（本轮补充，待内部方案落实）

现有 `approve` 在建边后分别回填请求、决定正向请求及反向请求（`connect/lifecycle.rs:318-362`）；请求 store 的 `decide` 只按 request_id/env 更新（`requests.rs:337-366`）。只把两条边包入事务还不能保证整个批准操作一致。

- 审批请求合法终态迁移、两方向授权变更及必须一致的请求关联，须有明确的原子边界。补齐自动审批与手动审批两个路径；批准与拒绝/取消并发时不能重复获胜。
- 历史 approved 请求不是当前有效授权凭据，重试不能恢复之后主动撤销的边；投影重试也不能越过当前关系状态。
- `dissolve_pair` 的 Both 前提必须在同一事务一致性边界内成立；失败不撤掉原本合法的单向授权。
- 当前单向 PUT 的 default 补建不能独立提交，必须与边写入在同一原子事务（§0.2）。L2 的相应事务整理由另一会话对齐，不得用“前置准备”绕过本任务要求。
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

下表中的 G-n 是会改变放行结果的门禁，L-n 是列表和标记，W-n 是写路径。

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

## 5. 存量数据审计（由另一会话负责，不在本实现包执行）

"掩盖"指现状下因为宽松判断而看起来正常，或者不一致被藏起来了。

| ID | 类别 | 现在被什么掩盖 | 严格化后的影响 | 建议处置（Q-10）|
|---|---|---|---|---|
| DA-1 | Bot↔Bot 仅一个方向有效 | 宽松谓词和旧镜像掩盖了来源差异 | 反方向可能不通 | 区分合法单向、确认部分失败和有意撤销；历史 approved/镜像仅为线索，不自动补授权 |
| DA-2 | `bcs_friendships` 有这一对，但 `edge_grants` 的两条边不全 | `FriendCore::are_friends`（G-1/G-4/G-9/G-10/G-14）只读旧表 | **收紧**：原来通的不通了 | 确认是有效好友后补边；否则删除镜像 |
| DA-3 | `edge_grants` 两条边都在，但 `bcs_friendships` 没有（Bot↔Bot 的 writeback 失败只打 warn，connect.rs:132-150）| 不是被掩盖，而是 A2A 和群一直拒绝，admission 和列表却放行 | **放宽**：原来 A2A 不通的变通 | 逐一确认后接受（补镜像），或撤边 |
| DA-4 | approved 的 profile 或 rules 边，不引用目标当前 active default（引用旧 default、非 default profile，或 rules）| `is_authorized` 放行；好友谓词忽略 | admission **收紧** | 当前仓库 writer 只发现 default，不足以证明历史来源或这些行非法；区分合法旧授权与损坏引用，逐条决定 |
| DA-5 | 目标有入边，但没有 active default | 好友谓词与 admission 可能分歧 | admission 收紧 | 先判明退役/替换/损坏原因，专门修复需明确批准；不自动 seed 后重指授权 |
| DA-6 | 同一 (from,to,env) 有多条 approved 的 profile 边 | `list_active_grants` 能读到其中任意一条 | 与只认 default 的新口径可能不同 | 多 profile 不必然非法，不自动只留 default；先核实各引用用途与消费者 |
| DA-7 | 端点异常：自环、to 是 Human、端点 bot 已删除或不存在 | 列表里出现"幽灵好友" | 只影响列表 | 撤边 |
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
- 盘点脚本和执行结果不随本实现包提交；必须先统一 E 口径再验证，不能把构造库通过当生产验收。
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

### 7.1 当前实施包验收（本任务）

- 三个真实 REST 接口贯通实际 service/repo/DAL；验证同 Provider 成功、跨 Provider/非法凭据拒绝、服务端 env 隔离、无客户端 env 覆盖、不返回内部 edge_id。
- PUT 覆盖 default 缺失/已存在，边不存在/已撤销/已有效；只建 B.default 及 A→B，不碰反向边；已有 default 内容和版本不变。
- default 补建成功后注入边写入失败，验证 profile 和边一起回滚；已有 profile 时失败不得改变它。覆盖事务守卫失败和提交错误，日志与响应不谎报成功。
- 同目标 default 的并发补建、同边并发 PUT、PUT/revoke 交错及退役与 PUT 交错；验证唯一性、合法状态、无越权恢复与可解释顺序。撤销本身不是永久 deny，活动 Bot 的后续合法 PUT 仍可重新授权。
- GET 只返回 effective：approved 合法边为 true，revoked/absent 为 false；DB 或非法记录错误不得转 false。GET/revoke 不创建 default。
- 任一端退役时 GET/revoke 可经鉴权成功，PUT 拒绝；另一方身份不匹配或 Provider 凭据禁用仍拒绝。保留可信归属，不因退役直接赋予访问权限。
- 两层日志均验证：业务身份与结果、DAL 实际变化、同一 traceId、成功/无变化/失败/回滚、日志失败不影响 DB 已提交结果、敏感凭据不落日志；附实际 writer 覆盖清单。
- 跑对应接口契约、service/store 测试及支持数据库插件的事务/并发测试；目标生产数据库未验证时明确标记，不能以 mock 或 SQLite 通过替代。

### 7.1.1 Singlebox 覆盖与测试资源回收（2026-12-08）

- 在 singlebox 的真实 BCS 服务上执行三个新增 HTTP 接口的用户故事，纳入既有测试发现、HTTP route 覆盖清单和 LLVM 运行时/变更行覆盖统计；不能只增加未被 runner 调用的脚本或仅断言 HTTP 200。
- 统一验收入口为仓库根目录 `bash singlebox/ci/singlebox_coverage.sh`，完成后执行 `python3 singlebox/ci/verify_singlebox_coverage_artifacts.py --reports-dir singlebox/.dependencies/coverage/singlebox/reports` 验证产物。具体参数以当前脚本为准；局部诊断不能代替最终完整 gate。
- 合并的 dev 基线 `c49b5d46619f59dae1a1c559f442aee5a9a9fb85` 要求 BCS 故事全通过、运行时行覆盖至少 60%、方法覆盖至少 56%、HTTP/CLI 覆盖 100%；E2E 范围内变更达到 20 个可插桩行时变更行覆盖须高于 65%。后续以目标分支实际门禁为准，不降低阈值、不排除新增生产代码换取通过。
- 必做正反向闭环：GET false → PUT 建立 → GET true → 重复 PUT 无变化 → revoke → GET false → 重复 revoke 无变化；再 PUT 恢复 → GET true → 最终 revoke → GET false。
- 验证方向隔离：A→B 的建立/撤销不影响 B→A；若测试创建两方向，最终逐个撤销并查询 false。校验时不用好友谓词代替单向状态。
- 退役闭环：为自建 Bot 建边 → 退役 → PUT 被拒绝且无新增权限 → revoke 仍成功 → GET false；与现有 Bot 生命周期接口衔接，不要求物理删除关系行。
- 反例须断言没有意外写入：跨 Provider、无效凭据、非法记录、失败回滚不得遗留本次创建的 default/边。数据库回滚明细由可控的 store 集成测试验证，不新增生产调试接口供 E2E 读库。
- 每个测试只操作本次明确登记的自建资源；使用独立命名/标识，资源创建成功即登记。正常结束和断言失败都执行 finally/teardown 或等价清理，重复执行安全；不能覆盖共享 runner 的 EXIT trap 或删除共享 fixture。
- 清理顺序优先撤销测试授权、取消测试申请（如有），再按既有 API 退役/清理自建 Bot 和临时资源；清理结果也要验证。失败时保留原始测试失败，同时报告脱敏资源标识和清理失败，不能用忽略错误掩盖残留。
- revoke 保留 revoked 行，default 也可能随 Bot 保留，这是业务语义而非完整物理回收。对一次性本地测试数据库由测试框架统一回收；共享/远端环境仅做授权的 API 清理，禁止为“测试零残留”直接 DELETE 生产表或改变生产生命周期。报告仍保留的必要记录，不承诺所有历史行归零。
- 验收报告分别列出故事通过率、路由覆盖、运行时与变更行覆盖、清理成功/失败和实际残留；不得将文档检查、lint-only pre-push 或单测通过当作 singlebox 通过。

### 7.2 整体迁移与联合验收（含另一会话工作，不是本任务独占范围）

- 只有 E(A→B)，且其它放行例外不适用时：A→B 通过关系门禁，B→A 不通过；双方不显示为 Bot 好友，inbound/outbound 方向正确。
- Connect 在单向状态不直接返回“已是好友”；审批通过后补齐另一方向。
- 加好友任一步失败，无并发时 None/AtoB/BtoA 保持原状态；有并发时仅回滚本次写入，不丢失别人的合法操作。
- Both 时 L1 revoke A→B 成功成为 BtoA；BtoA 时 L1 grant A→B 成为 Both。单向状态执行 L2 删好友返回 not_friends，不改变该单向。
- approve 与 reject/cancel、L1 与 L2、相反参数顺序的 L2 并发结果符合定义；请求状态与授权结果一致；历史批准重试不恢复已撤销边。
- Chat/MW/SM 按最终确认的边规则及例外分别测试；区分真实双向边与 public/同主免边。
- 既有群成员与进行中 run 不因 revoke 自动删除/中断；成员扩张按规则验证；旧群新会话按 Q-9 的最终决定测试。
- L1 建立成功立即生效，无审批/pending；跨 Provider 建立、恢复、撤销或精确查询均拒绝，不产生关系写入。
- 单边管理 PUT/POST revoke/GET 响应只含目标方向业务结果，不包含反向边、PairState/friendship_changed 或内部 ID；不改变 /admission 响应。
- 任一端退役：合法同 Provider 可查询有效性、撤销关系；PUT 建立/恢复（包括幂等 PUT）拒绝。各类边关系管理入口统一，不允许通过旧好友入口补回权限；其它 Provider 或禁用凭据不能借退役访问。
- 读取失败返回错误，不伪装为无关系；非法旧记录不被管理写入默默恢复或修复。
- 审计覆盖悬空引用、policy 不符、有意撤销、合法多 profile、合法单向；修复遇到在线变更不覆盖；不能只验证脚本能运行。
- Shadow 不改变现有判定、也不触发新的写入；严格读上线与回滚均通过入口矩阵验证。

## 8. 决策状态与待确认

| # | 问题 | 状态/倾向 |
|---|---|---|
| Q-1 | 当前单向接口承载？ | 本任务按目标 default profile 边实施，缺失才创建且与边写入原子提交；不实现独立授权 kind/profile |
| Q-2 | L1 鉴权？ | 沿用同 Provider：请求 P == provider(A) == provider(B)，不新增 owner/manager 例外 |
| Q-3 | L1 可以组成/拆开 Both？ | 已确认允许，不返回好友对 409；单边管理响应只描述本方向，不返回 PairState/friendship_changed（§9） |
| Q-4 | default 内容修订及替换 ID 的处理？ | 本任务只缺失补建、不修订/换代；不自动重指旧边。未来修订/换代语义另议，不阻塞当前正常数据路径 |
| Q-5 | 自由聊天双向要求是否接受 public/同主免边？ | 待产品确认；纯边与完整准入谓词分别表达，不能混称 |
| Q-6 | MW 的方向与 observer 规则？ | manager→worker 为当前方向；observer 是否有额外约束仍需确认 |
| Q-7 | 状态机群的规则？ | 倾向 S-A，但尚未定稿；明确与 binding/启动/存量会话边界的关系 |
| Q-8 | Bot↔Bot DM 要求双向吗？ | 独立产品选择，不因策略名 Chat 自动决定 |
| Q-9 | revoke 对既有群/run 的影响？ | 不追溯成员/进行中运行已确认；旧群新建会话是否复检仍待定 |
| Q-10 | 历史数据处置与非 default/rules 兼容？ | 当前单边人工处置一轮，由另一会话负责；保留合法关系，不一概清零或自动补边；本任务不扩大 revoke 到其它授权 |
| Q-11 | 旧 /friends 写路径？ | 倾向委托统一 L2；冻结须有明确兼容计划 |
| Q-12 | L1 直接生效还是审批？ | 已确认：同 Provider 鉴权通过并成功建立授权后直接生效，不走审批、不生成 pending；本期跨 Provider 报错；第二期见 §10 |

## 9. 单边管理 REST：当前实施契约

### 9.1 继承的确定边界

- **资源命名已确认**：`/api/v1/collaboration/edges/directed` 为单向关系管理，`/api/v1/collaboration/edges/bidirectional` 为双向关系管理。单向三个操作及完整请求/响应见 [REST 文档](directed-rest-api.md)；双向目前只确认命名，不据此新增方法、审批或 DTO 决策。

- 本次低层授权限 Bot→Bot，方向明确；只授予当前方向，不承诺最终调用一定成功。
- 单边接口 Request Headers 只保留 `Authorization: Bearer <provider_admin_token>`；不要求客户端传请求 ID、追踪或内容协商 Header，响应 request_id/traceId 由入口处理。
- grant/revoke/get 均由合法 Provider-admin 凭据识别请求 Provider，并满足同环境内三方 Provider 一致；不接受客户端自报身份替代认证。建立授权成功即生效，不走好友审批、不生成 pending。本期跨 Provider 报错且无关系写入；第二期扩展见 §10。
- **返回范围已确认**：PUT 建立/恢复和 POST revoke 返回本次 from→to 的 status/outcome；GET 精确查询只返回这一方向是否有效（effective），revoked/absent 均为 false。不包含反向状态、is_friend、PairState、friendship_changed 或最终可调用 allowed；不改变既有 /admission 的响应。
- **Bot 退役后可查询、可撤销，不可新增/恢复**：任一端退役时，GET/revoke 仍需请求 Provider 与两端可信所属 Provider 一致；PUT（含幂等 PUT）拒绝。不得因退役附带的绑定禁用一律挡住已允许的查询/撤销，也不得放宽凭据有效性要求。此规则在各类边关系管理入口一致，旧入口由另一会话对齐。
- 退役不会由管理 GET 触发自动撤销、补边或状态修复；GET 的授权状态不等于 Bot 当前可调用。Provider/凭据自身禁用仍不授予查询或撤销权限；非退役原因的绑定禁用规则见 §9.2。
- 撤销用显式 POST `…/{from_bot_id}/{to_bot_id}/revoke`，无 body，业务幂等。只撤销目标方向，不物理删除；revoked/absent 的重复操作不新增授权。
- 不对外暴露 edge_id，不要求客户端理解 profile/kind/ref/rules；不为外部响应或日志额外补查内部 ID。
- 三个单边管理接口无 Query 参数，env 不作为请求参数；服务端根据自身运行环境取得 E，同次鉴权、读写、响应和日志使用该 E，不接受客户端 env 覆盖或比对。既有 /admission 保持请求 env 优先，不改其输入/输出封装；其它接口的 Query 契约不由本次澄清扩展。
- 全类型对端列表维持既有确认：对应环境任一合法未禁用 Provider 可查，去重分页，只返回对端 Bot ID。不得因承载变化扩大为 grantKind/grantRef 等明细；内部运维明细另行授权设计。
- 两层日志、traceId、DB 成功优先、MQ/CDC 后置维持原有要求；不恢复通用事件平台。

### 9.2 当前交付边界与后续扩展

1. **Bot 标识**：本任务仅接受路径中的 BCS bot_id，不扩展 provider_bot_ref；具体 Path 与方法见 [directed-rest-api.md](directed-rest-api.md)。
2. **查询字段**：本任务 GET 返回 from_bot_id/to_bot_id/env/effective，不加时间字段或 outcome，不区分 revoked/absent。
3. **非退役原因的绑定禁用**：复用现有 Provider 鉴权规则，不扩大其权限；退役导致的查询/撤销可用性按 §9.1 单独保障，不能与 Provider/凭据自身禁用混淆。
4. **错误处理**：沿用现有公共错误响应和 code/message，不为单边接口新增专用错误码体系；内部错误不伪装为关系不存在。
5. **列表产品范围**：全类型对端列表不变；是否同时新增仅描述本类单边授权的出/入度列表需确认，不能用一个接口悄悄替换另一语义。

Header、JSON 字段命名、时间格式、分页 cursor 约束等技术细节应遵守既有 HTTP 契约，不因本讨论引入新的内部设计。/admission 多授权同时命中的返回规则另行定稿，不阻塞当前单向管理接口实施。

## 10. 第二期：跨 Provider 授权与边关系审计

第二期设计**不属于本期实现、P0–P5 上线步骤或验收门槛**，不改变本任务按目标 default 承载的决定。本文前述管理权限与提交后日志规则适用于本期；第二期单独定义新增的审计一致性边界。

- 跨 Provider 建立授权必须双方明确同意，任意一方可撤销；平台以 HMAC 签发并验证 120 秒短期同意凭证，不保存逐 token 消费状态，允许安全幂等重试。撤销后旧凭证不得恢复授权；具体状态新鲜度方案先基于现有表/写路径验证，不先新增版本字段或凭证表。
- 暂不支持边建立前撤回未使用凭证；不把凭证有效期当成授权边有效期，遵守退役 Bot 可查可撤、不可新增/恢复的限制。本期 REST 仍只支持同 Provider。
- 第二期增加由运行配置决定是否启用的边关系操作审计：agentclawscs 关闭，bcn 开启。覆盖单双边的建立/恢复/撤销，以及申请、临时授予等实际支持的动作和系统变更；与 §5 的存量数据盘点区分。
- 一致性尚未拍板。优先建议“业务与本地审计同事务、外部 MQ 异步”；若选业务优先的弱一致，明确可能缺失与监控补偿边界。text 日志不升级为强事务要求，不恢复通用事件框架。
