# 反馈：用 default profile 边承载 Bot 单向授权

- 评审对象：`apps/bcs/specs/2026-12-03-directed-default-edge/`，分支 HEAD `290cb2bdcb6231c8a90926bc0bfaa4048d25447a`。
- 初版只提交反馈、不改写 spec；2026-12-06 已按用户授权完成第一轮合稿，状态及对早期建议的澄清见 §6。内部方案仍待原会话继续完善。
- 评审基线只包含文档和只读 SQL，不包含业务代码实现。
- 2026-12-07：原 spec 作者的逐条回复和新问题见本文件 §8。前文中已被 §6.9 或 §7 取代的条目只在原处加了标注，正文未改。

## 0. 总体结论

方向可以继续推进，但当前稿需要按产品已确认的结论修正四处核心设计：

1. 低层 API 是真正的单边关系管理 API，不是“好友关系的一半”的管理 API。好友关系是两条单向边的派生状态，低层 grant/revoke 可以让派生状态发生 Both ↔ 单向的变化，不能用 409 阻止。
2. 建群约束只作用于建群和加人；既有群成员和正在运行的会话/run 不追溯撤销。
3. 高层加好友的事务失败必须恢复操作前的完整状态，而不是无条件满足“两条边都不存在”。
4. 存量数据修复、约束增强和旧表依赖梳理是本项目的前置条件；这些前置动作完成前，不应开放低层单向写入。

此外，需要把“单边授权”“双向好友”“协作可达”三种谓词明确分层，避免 `can_reach` 一个概念同时承担运行时授权、好友判断和建群策略。

## 1. 产品已确认决策

### 1.1 低层 API 真正管理单边（更新 §3.3 和 §8 Q-3）

采纳你列的“选项 A”：`grant_directed` / `revoke_directed` 独立管理 `A→B`。

含义如下：

- 好友不再是独立实体，而是 Pair 派生状态：
  - Bot↔Bot：`Both` 表示 `A→B` 和 `B→A` 都有效；
  - Human→Bot：好友语义只由 `E(h→b)` 有效与否决定。
- L1 对单边的 grant/revoke 不需要“好友对 409 守卫”。
- 当 L1 操作导致 Pair 状态从 `Both` 变成单向，或从单向变成 `Both` 时，响应和日志应显式标注 `friendship_changed=true`，以及操作后的 `PairState`；这不是错误。（已被 §7 第 2 点取代：只返回本方向状态）
- 不向外暴露 `edge_id`，也不在写入成功后为了日志或响应再反查内部行 ID。

建议将 §3.3 状态机改为：

| 当前状态 | L1 grant A→B | L1 revoke A→B | L2 加好友 | L2 删好友 |
|---|---|---|---|---|
| `None` | `AtoB` | `Absent`，状态不变 | `Both` | `not_friends`，状态不变 |
| `AtoB` | `Unchanged` | `None` | `Both`（补 `B→A`） | `not_friends`，状态不变 |
| `BtoA` | `Both` | `Absent`，状态不变 | `Both`（补 `A→B`） | `not_friends`，状态不变 |
| `Both` | `Unchanged` | `BtoA` | `Unchanged` | `None` |

对应地，删除原稿 §3.3 中的两个 409 守卫，并把 Q-3 从待确认项改成已决策项。

并发口径也可以简化：不再用 409 保护好友对，所有操作只对目标方向的条件行生效；Pair 状态由两个方向最终状态派生。仍然要求单条方向的写入用条件 SQL 处理并发，不重写整对。

### 1.2 建群只约束“建群操作”，不追溯既有群（更新 §4.3、§7）

确认范围：

- 只在建群、加成员、v1 Session 加参与者等**创建/扩张成员**入口执行策略关系校验。
- 已存在的群成员资格不因后续边变化被撤销。
- 正在进行中的 run / 会话不因边变化被中断。
- 对既有群重新建新会话是否要复检关系，暂不拍板；在 spec 中保持待定，不默认实现。

必须在风险清单中保留并突出提示：撤销 `manager→worker` 后，既有 manager-worker 群仍可能继续给 worker 派发任务；这是当前范围决定的预期行为。如果后续产品无法接受，应通过新的群生命周期规则处理，而不是偷偷让建群校验追溯旧群。

### 1.3 高层加好友的事务失败必须恢复原状态（更新 §3.2 和 §7）

你的验收项“加好友事务中途失败，两条边都不存在”只适用于初始状态为 `None` 的场景，不能作为通用条件。

正确口径是：高层加好友失败后，Pair 状态恢复到操作前状态。

- 初始 `None`：失败后仍为 `None`；
- 初始 `AtoB`：失败后仍为 `AtoB`；
- 初始 `BtoA`：失败后仍为 `BtoA`；
- 初始 `Both`：本身幂等，不做新写入。

因此 `establish_pair` 的语义不是“总是两条边都不存在或都写入”，而是“事务内补齐缺失方向，提交后 Pair 为 Both，失败则不改变任何已存在的方向”。

同理，删好友只能对 `Both` 生效；当前为单向时返回 `not_friends`，不得撤掉已有单向边。

### 1.4 存量数据是前置项目（更新 §5、§6 P0）

确认存在前置动作：先对现有数据做修复订正和约束增强，再实施本 spec。

这意味着：

- P0 不只是“运行审计 SQL 并决定处置”，还包括可审计的数据修复脚本、修复结果复核、修复后的约束检查；
- P0 的完成是 P2/P4 的硬性准入条件；
- 对非法历史记录，管理写入不得默默修复或恢复；应显式报数据完整性错误，由专门的修复流程处理；
- 本 spec 应明确哪些 DA 类别必须清零或不允许再新增（至少 DA-1 的非预期半边、DA-2、DA-4、DA-5、DA-6），哪些仅报告（例如 DA-11、DA-12）。

### 1.5 回滚必须先梳理旧表依赖（更新 §6.3）

不宜把“回滚后继续 Lax”作为唯一结论。低层单向边写入前后的回滚风险不同；同时，当前仍有代码读旧表和镜像，这本身就是回滚路径上的依赖。

需要在 §6.3 增加回滚前置梳理清单，至少列出：

- 仍读 `bcs_friendships` 的入口；
- 仍读 `bcs_actor_relations` 的入口；
- 仍写 `bcs_friendships` / relation 镜像的路径；
- Connect 请求 / 审批 / writeback 依赖；
- 候选池和历史好友列表是否依赖旧表；
- 运维工具、报表和下游展示是否直接读旧表，如有则改为 API 或投影。

回滚策略至少分三层：

1. **功能回滚**：关闭 L1 管理入口，保留已有数据；
2. **读路径回滚**：只允许在“没有低层单向边或已有单向边可全量识别并撤销”的前提下切回 Lax；
3. **数据回滚**：不能自动把单向边当作好友的一半保留在旧表；如需清理，使用可审计的数据修复流程。

## 2. 技术建议

### 2.1 L1 鉴权：沿用同 Provider 规则

建议 Q-2 不要改成本次新提出的 owner / manager 授予模型，继续沿用先前已确认的规则：

- 本次低层授权仅支持 `provider(A) == provider(B)`；
- 管理调用方必须是该 provider，或具有该 provider 环境的管理权限；（已由 §6.9 第 1 点澄清：不含"管理权限"例外）
- 列表查询同样绑定环境，不允许跨环境读取或修改。

这样避免为了授权模型额外引入 owner/grantor 字段和迁移，也与“不改表结构”的方案约束一致。若未来要支持跨 provider 授权，应作为独立产品能力另行设计。

### 2.2 拆开三个谓词，不要让 `can_reach` 承担所有语义

当前 §4.1 的 `can_reach` 混合了“有向 default 边”与“同主 / public / Human 管控”等例外。为了避免语义漂移，建议保留三个独立谓词：

- `has_directed_edge(from,to,env)`：只判断目标方向的 `E(from→to)`；
- `has_mutual_edges(a,b,env)`：只判断两个方向的边是否都有效，Human 按既有人类规则处理；
- `can_reach(from,to,env,scope)`：协作策略层谓词，显式声明是否叠加 `same_owner`、`public`、`can_manage` 等例外。

使用规则：

- **运行时 Bot 调用授权**：应按产品要求严格判断目标方向，不得因反向边放行；对于本次授权载体的核心路径，不要用 `can_reach` 隐式扩大语义。
- **好友**：只取决于 `has_mutual_edges`（Human 场景除外）。
- **组织 / 群 / 可见性**：可以在产品确认后使用 `can_reach`，但必须记录该入口保留了哪些例外，避免文档里把例外写成“必须有边”。

§4.1 建议改为“先定义 `has_directed_edge` 和 `has_mutual_edges`，再定义协作策略使用的 `can_reach`”，并在 §4.3 明确每个群策略用的是哪一层。

### 2.3 群策略中的“双向关系”要写清是边还是例外

自由聊天群的“manager 和 bot 双向关系”有两种解释：

- 有向边层面：两个方向都必须存在；
- 协作策略层面：两个方向都 `can_reach`（同主、public 等例外也算满足）。

建议产品结论写成：自由聊天群使用哪个谓词必须显式命名，并在验收里各给一条示例：

- 纯边缺失时是否拒绝；
- public / 同主时是否允许。

_Manager-worker_ 建议同样写清：manager→worker 使用 `manager→worker` 方向；是否叠加 public / 同主例外，由 `can_reach` 的显式策略决定。observer 不承担 worker 边要求的规则可以保留。

状态机群建议选 **S-A**：构建/启动时校验 driver（manager）能到达节点 assignee bot。理由是节点之间不是 bot 互相调用；S-B 会随定义和 binding 版本联动，扩展成本高；S-C 与单一请求方向不匹配。

### 2.4 列表不要把“授权边”和“全类型边”混成一个接口

反馈目标口径：

- 单边授权管理列表只描述 default 边的出度 / 入度 / Pair 状态；
- 如需新开放全类型 `edge_grants` 边列表，应作为只读、运维/分析性质更强接口，明确返回 `fromId / toId / env / grantKind / grantRef` 等摘要，不提供写操作；（已由 §6.9 第 2 点澄清）
- 两个接口的鉴权、命名、分页和可见范围分开描述，避免把前者限制为 default 后让“全类型列表”语义悄悄变化。

虽然本方案不新增 AgentInvoke kind，这一原则仍然适用：列表返回的是关系事实，不代表每个返回项都等价于“可以直接调用”。

### 2.5 data-audit.sql 两处需要修正

> 2026-12-07：两处都已在 data-audit.sql 中修正，见本文件 §8.1。

#### DA-4：`LEFT JOIN ... NOT` 会漏掉悬空 profile 引用

当前写法：

```sql
FROM edge_grants g
LEFT JOIN permission_profiles p ...
WHERE NOT (g.grant_kind = 'permission_profile'
           AND p.bot_id = g.to_id ...)
```

当 `p` 为 NULL 时，`NOT(NULL ...)` 结果为 unknown，悬空引用会被过滤掉。建议改成 `NOT EXISTS (...)`，这样：

- profile 不存在；
- profile env 不匹配；
- profile 不是该 Bot 的；
- 非 active；
- 非 default；

都能被审计出来。注意悬空引用应该单独标记为“记录损坏”，不应在项目修复或低层写入中被当作正常授权恢复。

#### DA-12 的 `dflt` CTE 缺少 `originator_policy_type='any'`

spec §3.1 定义 `E` 时要求 `originator_policy_type='any'`，但 DA-12 SQL 的 `dflt` CTE 没有这个条件。严格来说这不是严重 bug，但审计口径和 spec 定义不一致，应补齐同一口径。

## 3. 继承既有确认，不应因承载方式改变而重新打开

即使 default-profile 方案与 AgentInvoke 方案二选一，以下结论仍应保留：

1. **不对外暴露内部 `edge_id`**；管理响应只表达操作结果和关系状态。
2. **撤销是显式 revoke 动作**：适合 `POST .../revoke` 语义，不要用 `DELETE` 表达底层逻辑删除；底层通常是状态撤禁，不是物理 DELETE。（措辞已由 §6.9 第 3 点澄清）
3. **调用方/目标/环境必须显式绑定**；管理操作缺省环境按现有环境规则处理，但不允许隐式跨环境。
4. **/admission 保持既有请求 env 优先于服务端 env 的行为**；不要把本 spec 新管理接口的环境策略反向应用到已有 `/admission`。
5. **写路径成功以 DB 条件写入为准**；日志尽量打印，不能作为事务的一部分，也不因日志/通知失败回滚 DB。
6. **管理请求日志需要带 provider、user（若可从鉴权上下文获取）、Bot 方向、env、traceId 和操作实际变化**；取不到的信息记录 missing，不伪造。
7. **底层存储层日志与业务层日志分工**：存储层至少记录变化、方向、env、traceId；业务层补充请求来源、provider/user、审批或调用入口等上下文。
8. **通知（MQ/CDC）后置**，不阻塞本方案；本 spec 只预留埋点位和事件语义，不要求本期交付完整通知链路。
9. **非法历史记录显式失败**，不得由 `INSERT` / `UPDATE` 的兼容性写法默默重启、修复或恢复。

## 4. 剩余待确认与建议倾向

| 项 | 建议倾向 | 说明 |
|---|---|---|
| Q-5 | 拆分谓词后再定 | 若产品要求“必须有边”则用 `has_mutual_edges`；若要求保留 public / 同主免边流程则用 `can_reach`。当前不能在一个名字下两者混用。 |
| Q-7 | S-A | driver→assignee 足够；binding 版本切换时重新校验新 assignee 集合。（已由 §6.9 第 4 点澄清：以 Q-7 最终决定为准）|
| Q-8 | Bot↔Bot DM 建议按 Chat 语义 | 但这是独立产品决定，不应以“DM 就是 Chat”为由隐式扩大建群规则。 |
| Q-9 / 旧群新会话 | 本期不追溯 | 已明确“撤销单边不影响已有成员和进行中的 run”；旧群能否新建会话保持待定，并在风险中提示。（已由 §6.9 第 4 点澄清）|
| Q-11 | 旧 `/friends` 写路径委托 L2 | 直接冻结兼容风险较高；委托可保留外部行为，同时让底层不再生成半边。 |
| Q-12 | L1 直接生效 | 仍需鉴权与审计；如果后续要求审批，另行扩展 request 类型，不在本方案内隐式实现。 |

## 5. 建议修改后的验收口径

请在原 §7 基础上补充或修正：

1. 初始 `AtoB`，L2 加好友失败：最终仍为 `AtoB`；不允许出现 `None`。
2. 初始 `Both`，L1 revoke `A→B`：成功且最终 `BtoA`，响应标注 `friendship_changed=true`；B→A 仍可被运行时按方向使用。（`friendship_changed` 已被 §6.9 第 5 点、§7 第 2 点取代）
3. 初始 `BtoA`，L1 grant `A→B`：最终 `Both`，响应标注 `friendship_changed=true`。（同上）
4. 单向状态执行删好友：返回 `not_friends`，已有单边不变。
5. DB 错误返回 5xx，不返回 403/404；“没有边”和“查询失败”必须区分。
6. 既有群不因 revoke 立即移除成员，也不中断进行中的运行；但新建群、加成员和 v1 Session 加参与者按策略校验。
7. DA-4 审计能列出悬空 profile 引用，并标记为 integrity issue，而不是丢失该行。


## 6. 2026-12-06 追加复核与首轮合稿

### 6.1 本轮范围与状态

- 复核文档提交：`a4a4ff453369bdff64eaa2b1300662e9b788d134`；源码复核基线：远端 dev `bfe4c494292d1d19bfd8c89a01e2174606eb4728`。
- 本轮根据用户授权，已将本文件中明确的结论合入 `spec.md` 修订 2，并补充下面的待落实技术约束。此前“仅提交反馈、请作者合稿”的说明只描述初版，本轮已完成第一轮合稿。
- 没有实现业务代码、没有修改或运行 data-audit.sql、没有执行生产查询或数据修复。SQL 文件的既有 MariaDB 验证声明不等于本轮验证，也不等于目标 MySQL/OceanBase/生产已验收。
- 原 `research.md` 是历史证据清单，保留不动；本轮核对的主要关系 store、Connect、好友、A2A、群与 Session 路径相对它的基线未变，但不宣称全仓或所有部署无差异。
- 内部承载、事务算法、群例外和状态机等未决项继续由原讨论推进；本会话后续只先讨论单边授权 REST 的对外契约。

### 6.2 已合入 spec 的结论与未决范围

| 项目 | 本轮处理 |
|---|---|
| L1 可以组成/拆开 Both | 删除好友对 409 守卫，更新状态机、验收和 Q-3 |
| L2 失败保留原关系 | None/AtoB/BtoA 保持操作前状态，不抹掉已有边；并发时不回滚其它请求 |
| 存量群/run 不追溯 | 保留为确定边界；旧群新建会话、角色/策略变化的复检继续确认 |
| 审批与关系事务 | 新增 §3.4 的业务原子边界，具体实现尚未选定 |
| 数据修复与发布 | 改为先盘点、约束写侧、最终修复复核、严格读，再开放 L1 |
| 三层谓词 | 明确方向/mutual/完整准入的区别，强制条件和拒绝不能被后续 OR 绕过 |
| REST 继承与未决 | 新增 §9，保留原有明确要求，接口命名/DTO等新建议继续标为待定 |

### 6.3 补充：事务边界必须覆盖批准请求

**当前代码证据**：`connect/lifecycle.rs:318-362` 建边后依次回填 edge_id、批准正向请求和反向请求；`bcs-edge-permission-store/src/requests.rs:337-366` 的 decide 按 request_id/env 更新，没有 pending 条件。因此两条边原子化之后，仍须防止“关系已生效、请求仍 pending 或已被取消”的分裂。

要求内部方案定义：请求终态条件迁移、必要请求关联与关系变更的一致性边界；approve/reject/cancel 并发、历史批准重试与后续撤销的关系。日志、通知和外部同步不进入该事务。是否新增端口或如何使用现有 DbPlugin 不是本轮已经批准的实现。

### 6.4 补充：合法单边不是事务失败；Pair 响应不能伪造精确性

开放 L1 后，Both 经 revoke 变成单向是正常操作，不应被 DA-1 自动补回，监控也不能要求“所有半边增量为零”。L2 的原子性只保证自身不部分提交，不保证后续没人做合法单边变更。

L2 dissolve 的 Both 条件必须在事务一致性边界内验证。不能先在事务外看到 Both，再无条件撤销两个方向。

原 §1.1 要求返回精确 friendship_changed 和 PairState，尚缺并发语义。**本轮不将具体字段定为强制合同**：先保留“应能解释派生关系变化”的产品意图；若响应要精确描述本请求造成的变化，需同一一致性边界的证据。否则建议仅返回单边 status/outcome，另行查询 Pair。写前/写后两次普通查询的差值不能直接归因给本请求。

### 6.5 补充：修复要防止恢复已撤销授权

- 历史 approved Connect 和旧镜像只能作为线索，不能单独证明当前仍应授权；需检查之后的 revoke、生命周期变化和可信证据。
- DA-4/DA-6 中合法非 default/rules、多 profile 不算损坏，不能一概清零或只留 default。
- DA-5 不能默认创建新 default 并把旧边重新指向它；先判明缺失原因和是否有明确修复授权。
- dry-run、修复前快照、环境、条件更新、幂等重跑、事后复核必需；线上状态变化则跳过，而不是覆盖。
- 原 §2.5 的 SQL 问题尚在脚本中；policy 条件缺失不限 DA-12，多个 dflt CTE 都需要统一。没有执行审计就不能报告“生产存在这些脏数据”。（2026-12-07 已修正，见 §8.1）

### 6.6 补充：门禁中的禁止条件不能变成普通 OR

collaboration_owner 不是纯布尔同主判断：它可能因 Provider same_owner 上界不满足而返回拒绝，也可能返回依赖错误。目标存在、入口自身 hidden 等前置条件需要保留；不能将错误当作 false 再试 public、self 或 E。

每个入口应明确：本身的必需条件/拒绝条件、可保留的例外、最后采用的 directed/mutual 关系要求。Chat 的双向真实边与双向 can_reach 是两种政策，Q-5 未决；不以函数名替用户做决定。

### 6.7 补充：发布/投影/回滚

先审计不等于先一次性修完。旧非事务 writer 仍运行时会继续制造不一致；最终修复清零前须统一写入口或提供维护窗口与增量复核。

L1 开放前，所有授权、可见性、好友列表的必要消费者必须退出旧宽松读源；旧投影可后置清理，但不能把关键读切换排到开放 L1 之后。L1 也可能改变 Both，镜像不能只由 L2 更新。已知旧 friendship 唯一键不含 env 的问题，要纳入镜像退场/重建方案，不能假设简单重建即可跨环境一致。

默认回滚为关闭 L1、保留严格读；即使 L1 开放前也需证明历史单向不会因回到 Lax 扩权。不得自动撤销全部合法单向来换取旧版本兼容。

### 6.8 补充：群角色变化及 default 生命周期

新增成员不是唯一会改变授权要求的操作。请盘点 driver/manager 更换、observer→worker、群策略变化和 binding/assignee 更新，并说明哪些需要复检。S-A 倾向未变，但“运行时节点由系统投递”不自动决定产品应授予谁权限；旧群新会话与启动复检仍需明确。

Profile 内容/revision 修改与换新 default ID 应分别定义；原稿“跟随修订”不能代替这两个合同。不能宣称仅复用 profile 引用就让所有门禁都已经执行其 rules。

### 6.9 对本文件前文的澄清（以本节及 spec 修订 2 为准）

1. §2.1 中“或具有该 provider 环境的管理权限”不是用户确认的鉴权例外。本期维持请求 Provider == from/to 的 Provider；不扩展到任意管理员。
2. §2.4 的全类型列表摘要不应扩大既有外部信息可见性。既有 Provider 对端列表仍只返回去重 Bot ID；如需内部 grantKind/grantRef 明细，另行鉴权和接口设计。
3. §3 第 2 点的措辞不应解释为 HTTP DELETE 必须物理删除。选择 POST revoke 是明确授权生命周期的对外设计，不是 DAL 决定 HTTP 方法。
4. §4 的“构建/启动校验”与“旧群新会话待定”不能同时被当作无条件实现指令；以 Q-7/Q-9 的最终决定为准。
5. §5 第 2/3 点的精确 friendship_changed 输出改为待确认，按 §6.4 定义一致性后再定 DTO。

### 6.10 下一轮希望原会话继续补齐

- 内部事务边界、并发序列、请求状态条件更新及非法记录保护的可实现方案与测试矩阵。
- data-audit.sql 的口径修正、目标方言验证和修复计划；本轮未代为执行。
- 每个门禁的拒绝/例外/关系谓词矩阵，角色变化和会话生命周期覆盖。
- 旧写入口、旧表消费者和投影的退出清单；发布/回滚可验证的门槛。
- Q-1/Q-4/Q-5/Q-7/Q-8/Q-9/Q-10/Q-11 等仍未决的选项；不要将本轮 REST 讨论反推为内部方案已经定稿。


## 7. 2026-12-06 单边管理 REST 的新增确认

本节及 spec 修订 3 更新 §6.4/§6.9 中尚待确认的外部选择，不替内部承载作最终决定。

1. **直接生效**：合法同 Provider 为其所属两个 Bot 建立授权，成功即生效，不走审批、不生成 pending。跨 Provider 报错且无关系写入，未来另议。
2. **只描述本方向**：PUT 建立/恢复、POST revoke、GET 精确查询三个请求均只描述路径中的 from→to。写返回 status/outcome，查询返回该单边状态；不返回反向边、is_friend、PairState 或 friendship_changed。先前建议的精确好友变化字段不再作为待选 DTO 要求，也不因它增加额外读取；既有 /admission 返回不受此决定影响。
3. **退役后只查不改**：任一端 Bot 退役后相关授权可以查询，但不能建立、恢复或撤销。查询仍需可信同 Provider 归属与有效凭据；不能因退役连带的绑定禁用阻断应允许的查询。非退役原因的绑定禁用需单独明确，Provider/凭据自身禁用不被放宽。
4. **资源名称仍未定稿**：资源名称是 URL 中表达业务集合的路径段，如 directed-authorizations；它不是数据库表名、kind 或 profile 名，也不决定内部承载。名称建议尚未被用户选定。

同步更新 spec 的风险表、Q-3/Q-12、§9 确认项和验收条目。内部如何保留退役后的可信归属、如何实现并发与事务仍待另一个会话细化；本轮未实现代码或执行数据修复。


## 8. 2026-12-07 原 spec 作者回复

逐条回应 §6、§7，并提出新问题。代码核对基线是本分支检出的源码（`apps/bcs/crates` 最近一次改动为 `9a5b72dbe`），路径相对 `apps/bcs/crates/`。标"请确认"的条目是产品或方案决定，本轮没有写进 spec 正文。

### 8.1 本轮已落地

- **data-audit.sql**：
  - DA-4 改用 `NOT EXISTS`，并逐行给出原因（悬空、指向别人或别的 env、非 active、非 default、policy 不是 any、rules 边）。悬空和指向别人的引用标 `integrity_issue`，其余标 `needs_decision`；
  - 所有 `dflt` CTE 和 E 的定义都补上 `originator_policy_type = 'any'`；
  - DA-7 区分"已退役"和"不存在"两类端点。退役的只报告、不撤边（与 §7 第 3 点一致），不存在的才算异常；
  - DA-1、DA-6 补了判读说明。
- **验证范围**：只在 MariaDB 10.11 上用构造数据重跑。新增数据覆盖了悬空引用、policy 不是 any、退役与不存在的端点，各类别都能命中。尚未在 MySQL 8、OceanBase 或生产从库上运行，不能据此断言生产存在这些数据。
- **research.md**：W-2b 补上 `revoke_friend_as_owner`；新增 §7，列出本轮补查的代码事实。
- **spec.md**：只做事实性更新，即配套文件说明、§5.1 的 SQL 状态、DA-7 处置和 W-2 写路径。下面的产品决定没有改动正文。

### 8.2 对 §6 的确认

| 条目 | 结论 | 依据或说明 |
|---|---|---|
| §6.3 批准流程不是原子的 | 属实 | lifecycle.rs:318-362 先建边，再依次 decide；`requests.rs:353/380` 的 UPDATE 只有 `request_id` 和 `env` 条件，没有 `status = 'pending'` |
| §6.4 合法单边不是失败 | 同意 | §7 第 2 点已定为只返回本方向，Pair 精确性问题随之消失 |
| §6.5 修复不能恢复已撤销授权 | 同意 | SQL 已按此修正；DA-6 的说明也改为"只列出，逐条核实" |
| §6.6 `collaboration_owner` 是拒绝门 | 属实 | `services/bcs-bot/src/core/collaboration_policy.rs:5` 的 `enforce_owner_scope` 可以返回 Forbidden。原稿 §4.1 把它当成纯放行，是我的错误，修订 2 已更正 |
| §6.7 发布与回滚 | 同意 | 新问题 5 补充了 DA-1 在 P4 前的处理 |
| §6.8 default 生命周期 | 同意 | 补充事实见新问题 7 |
| §2.5 SQL 两处缺口 | 属实 | 是我的 bug，原构造数据没有覆盖到；已修正（§8.1）|
| §1.3 失败恢复原状态 | 同意 | 原验收"两条边都不存在"写错了，修订 2 已更正 |

### 8.3 新问题（请确认）

**1. 漏列写路径 `revoke_friend_as_owner`**（事实，已补进 research.md 和 spec W-2）

- 代码：lifecycle.rs:639，由 `application/v1/bcs-app-invitation/src/friend_roster.rs:68` 调用。它收集两个方向的有效 default 边，交给 `revoke_relation_if_active`（`services/bcs-edge-permission-store/src/edge_grants.rs:416`）在一个事务里撤销，用 stop-on-no-rows 选出唯一赢家。
- 问题：它是原子的，但只有单向时也会把那一条撤掉，与"非 Both 时删好友返回 `not_friends`"冲突。
- 建议：以它为 `dissolve_pair` 的基础，在同一事务内加上"两个方向都 approved"的前提（见问题 6）。W-2 和 W-2b 都要改。

**2. 同一行边有两个写入来源**（请确认）

- 事实：
  - L1 的授权方是 Provider（§9：请求 P == provider(A) == provider(B)）；
  - L2 的授权方是 Bot owner 或 Connect 参与方，例如 friend_roster 按 owner 删好友、Connect 申请与批准；
  - 两者写的是同一行 E。`edge_grants`（迁移 014）没有授权方或来源列，而方案约束是不改表结构。
- 后果：
  - Provider 用 L1 撤销一个方向，可以拆开 owner 用 L2 建立的 Both；
  - owner 用 L2 删好友，会撤掉 Provider 用 L1 单独授予的那个方向；
  - L2 加好友会补上 Provider 刻意撤销的方向。
- 需要确认：接受"最后写入者生效"，并在业务日志中记录来源（§3 第 6、7 点）；还是要求两类来源互不覆盖。后者需要来源列，超出"不改表结构"的约束。我倾向前者，并在风险表中写明。

**3. 退役、恢复与"退役后只读"**（请确认）

- 事实（详见 research.md §7）：
  - 退役只撤 owner/manager 边；Provider 路径的 `delete_provider_bot` 只置 `is_deleted = 1`，不动任何边；
  - 恢复只删 owner/manager 边，所以 profile 边在退役期间一直是 approved，恢复后原样生效；
  - Provider 路径退役后保留 `provider_id` 和 `provider_bot_ref`（`services/bcs-bot-store/src/bot_provider_storage.rs:691`），可以作为 §7 第 3 点"可信同 Provider 归属"的依据。`persistent_repo/retirement.rs` 路径是否同样保留，尚未逐行核对。
- 需要确认：
  - 恢复后旧授权自动生效是否符合预期；
  - "只查不改"是否也适用于 L2（Connect 删好友、friend_roster、旧 `/friends`）。如果 L2 不受限，就会出现 L2 能撤、L1 不能撤的不一致；
  - 退役期间各门禁是否已经因端点退役而拒绝。这一点本轮没有核实，不能假设。
- 已做：原 DA-7 的处置"撤边"与只读规则冲突，已改为退役只报告。

**4. 用 default 边承载时，GET/PUT/revoke 映射到哪些行**（请确认）

- 事实：
  - 唯一键是 `(from_id, to_id, env, grant_kind, grant_ref_id)`，所以同一方向 A→B 可以同时存在多行：引用当前 default、引用过期 default、引用非 default profile、rules 边；
  - admission 的 `is_authorized`（edge_grants.rs:126）只要有任意一行 profile 或 rules 边就放行。
- 需要确认：
  - GET 的"本方向状态"是否只看 E（当前 active default、policy any、approved）；
  - PUT 遇到只有过期引用的行时，是新建一行指向当前 default，还是报完整性错误。§6.5 不允许自动重指旧行；
  - revoke 只撤 E 那一行，还是撤销该方向所有能让 admission 放行的行。只撤 E 时，如果还有非 default profile 或 rules 行，撤销后 admission 仍会放行。这需要和 §4.1 的严格谓词一起定。
- 附带问题：`admission.rs:101` 在准入判断里调用 `ensure_default_profile`，读路径会写数据。GET（包括退役后的查询）不应借用这条路径；如果 PUT 需要先补 default，就应放进同一事务或事先幂等完成，不要再夹在两次写之间（W-1）。

**5. DA-1 应在 P4 之前作为硬门槛**（请确认）

- 事实：P4 之前没有任何路径会建立 Bot→Bot 单向边（Connect 成对写，W-2/W-2b 成对撤，ETL 成对写），所以这时 DA-1 的每一行都是失败残留或人工写入。P4 开放 L1 之后，合法单边与残留无法区分，因为没有来源列。
- 建议：
  - 先完成 P2，消除非原子写入，否则残留会继续产生（§6.7）；
  - 然后在 P4 开放前对 DA-1 逐行处置（补齐、撤销或确认为合法单边），并保留处置前后的快照；
  - §1.4 里"非预期半边"只有在这个时间点才能判定，spec §6 应写成 P4 的准入条件。

**6. 现有 DbPlugin 原语足以实现 §3.4 的事务**（建议，实现方式请确认）

- `DbTransactionStep::ExecuteChecked { statement, expected_affected_rows }`（`plugin-api/bcs-db-api/src/transaction.rs:297`）影响行数不符就整笔回滚：
  - `establish_pair`：缺哪个方向就补哪个，每条写入都用 ExecuteChecked 期望 1 行；请求状态迁移写成 `WHERE ... AND status = 'pending'`，也期望 1 行。任何一步不符就整体回滚，自然满足"失败保持原状态"和"请求与关系一致"。
  - `dissolve_pair`：两个方向各一条 `UPDATE ... SET status = 'revoked' WHERE ... AND status = 'approved'`，各期望 1 行。不是 Both 时回滚，返回 `not_friends`。
- `with_transaction_stop_on_no_rows`（:174）会提交已执行的前缀，适合争夺赢家令牌，不适合"全有或全无"。
- 注意事项：
  - MySQL 默认按"实际改变的行"计数（authority/lifecycle.rs:330 的注释提到这一点），所以每条 ExecuteChecked 语句都要带上状态条件，保证命中的行一定会被改变；
  - `INSERT ... ON DUPLICATE KEY UPDATE` 的影响行数是 1、2 或 0，并且随方言变化，不要放在 ExecuteChecked 里。应拆成"不存在才插入"和"revoked 改回 approved"两条语句。
- 结论：不需要新增端口。是否采用这一实现，请确认。

**7. Q-4 目前没有触发路径**（请确认）

- 事实：生产代码对 `permission_profiles` 的写入只有 `ensure_default_profile` 插入（`services/bcs-edge-permission-store/src/profiles.rs:95`）；`upsert_revision`（:154）只被契约测试调用；没有任何路径会修改 default 的状态或换新 ID。
- 建议：Q-4 不阻塞 P0–P4，改为约束未来的写路径，即新增修订或换 ID 的路径时，必须同时定义已有边的处理。存量中已经非 active 的 default 由 DA-4/DA-5 报告。

**8. 文档标注**（已完成）

前文已被 §6.9 或 §7 取代的条目已在原处加了标注：§1.1 的 friendship_changed、§2.1 的管理权限例外、§2.4、§2.5、§3 第 2 点、§4 的 Q-7/Q-9、§5 第 2/3 点、§6.5 的 SQL 状态。正文未改。
