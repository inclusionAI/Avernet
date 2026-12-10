# 用 default profile 边承载 Bot 单向授权：实施 Spec

> 状态：修订 8（2026-12-10）。实现核对基线为本分支 `45c01f10bc`，已包含 `dev@b5c668627b`。
> 当前实施包是单向 REST、default/边原子写入和业务/DAL 日志；并不等于本文件所有后续设计均已交付。
> `dev` 已完成严格双边好友读、Connect 原子创建/审批/删除及旧好友持久化链退役（#4939、#5025）。不得再按原调研清单重复实施或恢复旧链。
> 本轮确认：单向状态下删好友也撤销剩余单向授权；此前“仅 Both 可删、单边 not_friends 不变”的规则作废。
> 接口契约见 [directed-rest-api.md](directed-rest-api.md)，当前工作/验收与历史证据见 [plan.md](plan.md)。代码、目标环境数据处置和部署就绪分别验收。

## 0. 当前结论与范围

- 关系真相是 `edge_grants` 与目标 active default profile；Bot 好友由两个方向的有效边派生，Human→Bot 只需一条。两次成功的单向 PUT 自然组成好友，**不需要再调用加好友或审批接口**，也不补造审批历史。
- 好友删除撤销双方之间现存的 default-profile 授权，不区分它来自 Provider 单向管理还是 Connect；只有一条也删除，没有则幂等成功。不影响其它对端、非 default profile/rules 授权。
- 单向撤销只改路径方向，可能令好友状态消失但保留反向授权；授权来源不具有独立生命周期，不承诺删好友时恢复“加好友前的单向授权”。
- 当前严格好友读已避免把单边误认成好友，但 **不等于 A2A、建群和 Session 已按本 spec 的全部方向性政策改造**。剩余消费者工作见 §4；不能把“已换掉旧表”当作“已支持单向放行”。
- 开放接口仍需确认所有目标实例运行严格读版本、目标环境数据处置及回滚方案。源码已合入 dev 不证明部署完成，也不要求合法单向数据清零。

### 0.1 当前实施包与协作边界（2026-12-10）

| 工作 | 本任务范围 |
|---|---|
| 单向关系管理 | 实现 PUT、POST revoke、GET 三个 `/api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}` 相关接口，打通 HTTP → 应用/service → repo/DAL → DB；不是只加路由或 mock |
| 原子写入 | 目标 default profile 不存在才补建，补建与目标方向边建立/恢复处于同一数据库事务；已有合法 default 不覆盖、不修订 |
| 可观测日志 | 新业务链路日志与底层 edge_grants 变更 text 明细日志均必须落实；以 DB 提交为成功口径，日志失败不回滚业务 |
| dev 已提供／协作交接 | 严格好友读、Connect 原子事务、旧链退役已有实现；另一会话的数据分类处置及目标环境发布结果仍需交接，本任务不重复执行修复或重写已有好友链 |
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
- traceId 只继承统一 tracing 入口选定的真实身份，贯通业务与 DAL；业务路由和底层不得自行生成替代 ID。无真实 trace 时日志明确标记 missing、HTTP 响应省略 traceId，仍可用 request_id 关联请求，不编造同一链路。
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

## 2. 当前风险与已关闭的历史缺口

| 状态 | 内容 | 处理边界 |
|---|---|---|
| 已有实现 | 任一方向算好友、列表取并集、Connect 误判 AlreadyFriends | #5025 已统一严格 Bot 双边/Human 单边；用组合测试验证单向 writer 与这些读者共用相同数据 |
| 已有实现 | 两条授权/请求分步提交、删除部分成功 | #4939 已提供原子 Connect 创建、审批与关系撤销；不得拆回多次 service 提交 |
| 已退役 | FriendCore、旧好友表/文件及 writeback 作为授权真相 | 不恢复旧持久化链；仍保留的兼容 `/friends` 入口走 EdgeConnectFriendService → Connect |
| 已确认语义 | 单向授权和好友共用关系事实 | 好友删除影响剩余单边；单向 revoke 影响派生好友，不额外返回好友状态 |
| 尚未完成 | A2A/群/Session 的方向政策和 admission 收敛 | 见 §4、§8；不能以严格双边好友谓词代替所有单向准入 |
| 持续风险 | 非 default/rules 边、损坏引用、历史半边与正常单边混淆 | 按 §5 分类，不自动补授权、不一概清零 |
| 持续风险 | 并发、退役竞争与提交结果不确定 | 守卫、固定锁顺序、已知回滚有界重试；未知提交结果不重放、不伪造成功 |
| 已确认边界 | revoke 不移除既有群成员、不终止进行中 run | 旧群新 Session 是否复检仍待确认；不把撤销等同终止一切协作 |
| 发布风险 | 旧宽松实例或回滚版本把合法单边放大成好友 | 所有实际 reader/Connect 实例版本与回滚兼容单独验收；不开倒车到宽松读 |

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

### 3.2 当前 API 分层与复用边界

| 层次／能力 | 当前实现 | 剩余工作 |
|---|---|---|
| L1 单向管理 | DirectedEdgeManagement → DirectedEdgeCore → DirectedEdgeRepoPort/DbDirectedEdgeStore；GET/PUT/revoke 已实现 | 本次组合验证与最终验收 |
| 好友读 | `find_friend_peers`、`has_friend_edge`、好友分页列表；Bot 严格双边，Human 单边，批量每次最多 100 个候选 | 不需要换函数名重做同一语义 |
| L2 Connect 创建/审批 | `create_connect_requests`、`decide_connect` 原子写请求及批准边 | 保留申请、审批、自动接受和副作用归属；不能外接独立建边提交破坏事务 |
| L2 好友删除 | `revoke_friend_relation` 在一个事务内撤销现存一条或两条边 | 沿用；没有 Both 前提，不恢复旧 not_friends 设计 |
| 双边管理 REST | `/edges/bidirectional` 仅名称已确认，尚无完整 HTTP/应用契约 | 定义鉴权、响应和审批边界；复用事务步骤，不调用两次独立 directed 操作 |
| 有向批量读／四态查询／方向列表 | 尚未提供原规划的完整公共能力 | 根据实际消费者补，不为匹配草案中的 `pair_state` 等名字创建重复抽象 |

L1 要求请求 Provider == provider(A) == provider(B)，使用服务端 env；日志身份不参与鉴权。直接授权不生成 pending，不写好友镜像。

L2 已使用严格的 `has_friend_edge`：只有 Bot 双向有效才直接返回 AlreadyFriends。部分关系仍按策略走新申请/审批；历史 approved 请求重放不会补回已撤销的方向。兼容 `/friends` 只是同一 Connect 的适配器，不是第二套 writer。

### 3.3 Pair 状态机（已确认：L1 真正管理单边）

| 当前状态 | L1 grant A→B | L1 revoke A→B | L2 加好友（审批通过）| L2 删好友 |
|---|---|---|---|---|
| None | AtoB | Absent，无变化 | Both | None，幂等成功、无变化 |
| AtoB | Unchanged | None | Both，补 B→A | None，撤销 A→B |
| BtoA | Both | Absent，无变化 | Both，补 A→B | None，撤销 B→A |
| Both | Unchanged | BtoA | Unchanged | None |

- 不使用 `would_form_friendship` 或 `relation_is_friendship` 阻止 L1；派生好友发生变化不是操作错误。
- L2 失败回滚本次操作的写入，不丢失操作前已有关系。无并发时 None/AtoB/BtoA 分别保持原状态；有并发时不回滚其它请求的合法变更。
- 合法单向是正常状态。L2 提交后再执行 L1 revoke 得到单向，并不违反 L2 的事务原子性；不得再要求开放 L1 后“所有半边增量为零”。
- L1/L2 并发必须能解释为合法的先后执行顺序。不得用定期修复掩盖一次高层事务的部分提交；锁顺序、隔离级别和重试策略交由内部方案定稿。
- 已确认单边管理三个请求的响应均只描述路径指定的 from→to：PUT/POST revoke 返回该方向 status/outcome，GET 仅返回该方向是否有效（effective），不区分 revoked/absent。不附带反向边、is_friend、PairState 或 friendship_changed；派生好友变化仅在语义说明中解释。不得把后来查询到的并发变化归因于本请求，不为响应补查内部 ID。

### 3.4 已有事务边界与双边扩展约束

- Connect 请求创建/审批的状态迁移、两方向边及请求关联由 request-store 单次事务负责；只有获胜提交者拥有提交后通知等副作用。拒绝、取消、重放不伪造授权写入。
- 好友删除候选读取和现存边撤销在一个事务内，失败整体回滚；无有效边返回空变更，支持只有一条边的状态。
- Connect 当前在请求事务前解析/补建 default profile；其请求/边原子性不等于“default 补建也在同一事务”。L1 已做到 profile/边同事务。后续双边管理如沿用该保证，必须把两端缺失 profile 与两条边的写入共同纳入事务。
- 双边管理优先提取已有 transaction steps/守卫，不套用完整 Connect 请求，不新增虚假审批记录，也不先提交边再修改审批状态。
- 保留非法引用/形状检查、环境与 Provider 精确匹配、生命周期校验及回滚语义。Connect 的 upsert 不能不加区分地替代管理接口的非法旧记录拒绝规则。
- DB/解码错误传播；未知提交结果不能假装无变化。日志只在确认提交后记录，不能参与鉴权或改变业务重试。

## 4. 运行时门禁规则

### 4.1 分层谓词与拒绝优先

- `has_directed_edge(x,y,env)`：只判断 E(x→y)。
- `has_mutual_edges(a,b,env)`：Bot 要求 E(a→b) 与 E(b→a)；Human 好友例外单独处理，不制造 Bot→Human 边。
- `can_reach(x,y,env,scope)`：某个入口的完整协作政策，不等同于“有边”或“好友”。

每个入口先执行原有必要条件和禁止条件（目标存在、该入口的 hidden 规则、Provider 协作上界等），然后才判断明确保留的 public/同主/Human 管控例外，或要求的有向关系。`collaboration_owner` 可能返回拒绝或依赖错误，不可当作 false 后继续尝试其它放行条件；不以自调用/public 提前返回绕过既有上界。

方向性是确定要求：关系分支不能用反向边代替正向边；双向好友不能用两方向并集。各入口是否保留免边例外应列成矩阵确认（Q-5），不能从 `can_reach` 的名字隐含推出。错误继续传播，不降级为 false；入口拒绝形态保持其契约。

下表中的 `can_reach` 必须按此处定义解释，不能实现成无条件 OR。关系/可见性列表改用相应方向或 mutual 谓词；原有 Human 特例、组织边界仍逐入口核对。

### 4.2 当前消费者盘点（不是旧路径改造清单）

| 消费者 | 当前事实 | 尚待决策／实施 |
|---|---|---|
| A2A 直连/组织路径：`bcs-message-flow/src/a2a_chat/mod.rs` | 已退出 FriendCore/旧表，部分受限目标分支用严格双边 `has_friend_edge` | 若按 E(from→target) 放行，仍需方向谓词、兼容政策及真实入口测试 |
| `/admission`：`bcs-edge-permission/src/admission.rs` | 保留 `is_authorized`，可接受非 default/rules，既有 env/响应契约不变 | Q-10 的兼容与多授权规则另定，不在本管理 PR 收紧 |
| Group 创建/加人：`bcs-group/src/application/management/` | 好友分支已改读边，仍保留 public/同主等独立分支 | §4.3 策略化方向校验尚未完整落地 |
| V1 Group/Session 参与资格：`bcs-app-group`、`bcs-app-session` | 已使用严格好友读；Session 仍按调用方/driver/originator 等锚点判定 | 不等于完成 manager→worker 等方向性政策；角色/绑定变更覆盖需补 |
| Human→Bot 好友资格 | Human→Bot 单边及既有管理权限路径 | 保持 Human 例外，不强制不存在的 Bot→Human 边 |
| Connect 幂等、申请与审批重放 | 严格好友判定；部分关系走新申请，旧批准不恢复授权 | 已实现；补与 L1 真实 HTTP 写入的组合回归 |
| 好友列表、发现、候选查询 | 已基于边的同一严格好友语义，不读旧好友镜像 | 现有 friends 不等于有向入/出度列表，后者仍待实施 |
| Connect 写与兼容 `/friends` | 共享原子请求/边写入及关系撤销 | 保留，不重写已退役的 FriendCore/writeback |

群内派发仍以成员资格为边界；关系撤销不追溯删除成员或中止 run。历史路径与行号留在 Git 历史中，不再作为当前开发指引。

### 4.3 建群约束（按策略）

下表保留原稿的候选政策，不能因使用 can_reach 就视为已接受免边例外。Chat/MW 的方向要求按 I-3；public/同主例外、状态机、DM 等分别按 §8 确认后落定。

人类参与者不适用边规则，沿用现有的人类规则（`validate_human_constraints`、`can_manage`）。以下各项都在现有通用条件之上叠加。现有通用条件包括：originator→每个 bot、hidden、数量上限、public 群只能放 public bot。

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

后续实现候选：在 Group/Session 的应用/Core 边界统一策略化关系检查，覆盖建群、加成员及角色/绑定变化；按参与者角色使用方向性批量查询，避免逐成员 N+1。具体 SQL 次数以真实 store 和批次测试为准，不把草案函数名或固定次数当作已实现能力。

既有群成员和正在进行中的 run/会话不追溯撤销，用 DA-12 报告。旧群新建会话是否复检仍待确认；不得将 S-A 的“启动前校验”建议默认为已批准规则。

## 5. 存量数据审计（协作交接，不在本实现包执行）

本分支没有目标环境最终处置/部署证据；这不是断言另一会话未完成。下面是当前仍需核对的分类，不要求恢复已退役表来跑旧审计。

| 分类 | 证据与处置边界 |
|---|---|
| DA-1：只有一个方向 | 可能是合法授权、明确撤销或历史部分失败；不得自动补齐。合法单向不是脏数据 |
| DA-4／DA-6：非 default、rules、多 profile | 先确认用途与消费契约；合法授权保留，不能因为新管理接口范围较窄就删除 |
| DA-5：缺失/错误 default 引用 | 区分损坏、替换与退役；普通 grant/revoke 不静默重指或修复 |
| DA-7：自环/端点异常 | 分类核对；退役 Bot 保留边不自动等于损坏，遵守可查可撤、不可新增/恢复 |
| DA-11：请求与当前授权状态不同 | 已批准后被撤销是正常历史；有效双边并存 pending 也不能仅凭状态差异自动批准/撤边 |
| DA-12：存量群与候选策略不一致 | 策略未定项不能先执行修复；既有成员/run 不追溯，仅报告 |
| DA-2／3／8／9／10：旧表/镜像差异 | 已退役链的升级核对与回滚资料，不再是运行时镜像重建任务；按退役迁移的留存证据交接，不复活旧授权源 |

目标 env、实际 schema/迁移版本、部署中的 reader/writer 版本和外部消费者需一起确认。SQL 不能代替完整应用准入判断。

### 5.1 修复与审计前置约束

- 分类命中不等于修复授权。分为“确认损坏”“确认仍有效可补齐”“确认已撤销不可恢复”“证据不足待确认”。不得仅依据历史 approved 请求或旧镜像恢复权限。
- 修复计划必须包含 env、dry-run 明细、修改前快照、批准依据、条件更新、幂等重跑和复核结果。线上状态已变化时跳过，不覆盖新操作。
- DA-4 中合法非 default/rules、DA-6 中合法多 profile 不要求清零。需清零的是确认损坏/非预期不一致；合法单向不计入故障指标。
- 盘点脚本和执行结果不随本实现包提交；必须先统一 E 口径再验证，不能把构造库通过当生产验收。
- 在目标数据库只读快照或可解释的观察窗口审计，处理从库延迟、并发写入与实际 env/NULL 语义；未验证的审计结果不能直接驱动批量修复。

## 6. 发布依赖与回滚

原 P0–P5 是旧链尚未退役时的顺序，不能继续作为六个都未开始的开发任务。当前按以下证据交接：

| 检查项 | 当前状态 | 放行条件 |
|---|---|---|
| 严格好友读、原子 Connect、旧链退役 | dev 已有代码 | 目标环境全部相关实例/迁移版本已升级；不是仅 PR 合并 |
| 单向管理与日志 | 本 PR 已有实现 | 当前最终提交的完整验收与组合回归通过 |
| 数据分类处置及存量/外部消费者 | 本会话未取得最终执行证据 | 环境化清单、批准依据、执行/跳过结果及复核交接 |
| 双边 REST、方向列表、方向性运行规则 | 后续范围，部分待决策 | 各自定义契约、测试与发布，不冒充当前单向管理已交付 |

### 6.3 回滚

- 功能回滚先关闭管理写入口，保留合法授权和严格好友读；当前单向可能是正常业务状态。
- 不把回滚到旧宽松好友读、恢复旧好友表或撤销全部单向授权作为默认回滚方案。
- 退役迁移的降级/升级兼容按其专门计划交接；旧留存快照仅为历史证据，不能重新变成授权真相。
- 数据变更需要独立范围和批准；运行时未按本 spec 实施的后续政策不被本管理接口“隐式上线”。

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

- 后续方向性运行入口/方向列表交付时：只有 E(A→B) 且其它放行例外不适用，A→B 通过对应关系门禁、B→A 不通过，列表方向正确。当前好友列表已应对双方都不显示好友，不因此宣称 A2A 全路径已支持单向放行。
- Connect 在单向状态不直接返回“已是好友”；审批通过后补齐另一方向。
- 加好友任一步失败，无并发时 None/AtoB/BtoA 保持原状态；有并发时仅回滚本次写入，不丢失别人的合法操作。
- Both 时 L1 revoke A→B 成功成为 BtoA；BtoA 时 L1 grant A→B 成为 Both。单向状态执行 L2 删好友撤销剩余单边，变为 None；无边重复删除幂等成功。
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
| Q-3 | L1 可以组成/拆开 Both？ | 已确认允许；两次单向授权即派生好友，不补审批记录。单向状态删好友也撤销剩余单边。L1 响应仍只描述本方向（§9） |
| Q-4 | default 内容修订及替换 ID 的处理？ | 本任务只缺失补建、不修订/换代；不自动重指旧边。未来修订/换代语义另议，不阻塞当前正常数据路径 |
| Q-5 | 自由聊天双向要求是否接受 public/同主免边？ | 待产品确认；纯边与完整准入谓词分别表达，不能混称 |
| Q-6 | MW 的方向与 observer 规则？ | manager→worker 为当前方向；observer 是否有额外约束仍需确认 |
| Q-7 | 状态机群的规则？ | 倾向 S-A，但尚未定稿；明确与 binding/启动/存量会话边界的关系 |
| Q-8 | Bot↔Bot DM 要求双向吗？ | 独立产品选择，不因策略名 Chat 自动决定 |
| Q-9 | revoke 对既有群/run 的影响？ | 不追溯成员/进行中运行已确认；旧群新建会话是否复检仍待定 |
| Q-10 | 历史数据处置与非 default/rules 兼容？ | 当前单边人工处置一轮，由另一会话负责；保留合法关系，不一概清零或自动补边；本任务不扩大 revoke 到其它授权 |
| Q-11 | 旧 /friends 写路径？ | dev 已保留兼容适配器并委托 Connect，旧持久化链退役；不再是待决策项 |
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

第二期设计**不属于本期实现、当前发布依赖或验收门槛**，不改变本任务按目标 default 承载的决定。本文前述管理权限与提交后日志规则适用于本期；第二期单独定义新增的审计一致性边界。

- 跨 Provider 建立授权必须双方明确同意，任意一方可撤销；平台以 HMAC 签发并验证 120 秒短期同意凭证，不保存逐 token 消费状态，允许安全幂等重试。撤销后旧凭证不得恢复授权；具体状态新鲜度方案先基于现有表/写路径验证，不先新增版本字段或凭证表。
- 暂不支持边建立前撤回未使用凭证；不把凭证有效期当成授权边有效期，遵守退役 Bot 可查可撤、不可新增/恢复的限制。本期 REST 仍只支持同 Provider。
- 第二期增加由运行配置决定是否启用的边关系操作审计：agentclawscs 关闭，bcn 开启。覆盖单双边的建立/恢复/撤销，以及申请、临时授予等实际支持的动作和系统变更；与 §5 的存量数据盘点区分。
- 一致性尚未拍板。优先建议“业务与本地审计同事务、外部 MQ 异步”；若选业务优先的弱一致，明确可能缺失与监控补偿边界。text 日志不升级为强事务要求，不恢复通用事件框架。
