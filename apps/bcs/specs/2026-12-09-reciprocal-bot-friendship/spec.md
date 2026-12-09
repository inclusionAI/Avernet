# Bot↔Bot 好友必须双向有效

归属：BCS 边权限。基线：`dev@547a4f9590`。状态：已在功能分支实施，未发布。实施和验证见[实施记录](plan.md)。

## 判定契约

一次新的 Bot↔Bot 申请获批时，Connect 已在同一事务写入两条边。但基线的[好友查询](../../crates/services/bcs-edge-permission-store/src/friend_queries.rs)取出边和入边的并集：只剩一条边时，两端仍能互相查到，也无法按正常流程重新申请。本变更收紧[好友读取契约](../../crates/service-api/bcs-service-api/src/port/repo/edge_grant.rs)，不改变审批事务。

在同一环境中，`有效(X→Y)` 指一条 `approved` 的 `permission_profile` 授权，其引用的是目标 Bot Y 当前 active 的默认 profile。Actor ID、环境和 profile 所属 Bot 的匹配保持精确。

| 两端 | 判为好友的充分必要条件（从任一端查询） |
| --- | --- |
| 两个不同的 Bot A、B | `有效(A→B) AND 有效(B→A)`。任一方向缺失、撤销或引用了失效 profile，都不是好友。 |
| Human H 和 Bot B | 只需 `有效(H→B)`。两端都能查到对方，不要求或创建 `B→H`；只有 `B→H` 不算。 |
| 同一 Actor，或两个 Human | 不构成好友；同一条自环不能同时充当两条边。 |

## 统一读取，不迁移数据

- 在[共享 SQL 查询](../../crates/services/bcs-edge-permission-store/src/friend_queries.rs)和[内存实现](../../crates/services/bcs-edge-permission-store/src/memory.rs)分别实现同一规则。Bot↔Bot 对符合条件的两个方向取交集，Human→Bot 按方向单独判定。保留既有 Actor 标识规则、查询错误传播和每批最多 100 个不同候选的界限；不让每个调用方自行查两次。
- `has_friend_edge`、批量候选、未分页和分页好友名单、发现的 `is_friend` 标记，以及 Group、Session、A2A **依赖好友关系的分支**使用同一结果。先筛选好友再计算总数和分页。可公开发现、当前管理权限等独立准入条件不变；`is_authorized` 仍判断定向授权，不改为好友检查。
- Connect 的创建前检查及[事务内去重](../../crates/services/bcs-edge-permission-store/src/connect_write.rs)都不能把单边 Bot 对当作 `AlreadyFriends`。若已有有效 pending 申请，仍复用它；否则两端均可按既有策略重新发起。只有正常审批或自动通过才可写齐边。读取和重放旧决定均不补边。
- 不增加表、DDL、回填或旧表兼容。新旧版本并存时，对历史单边 Bot 对的判定不同；只有相关读者和 Connect 实例都切换后才能依赖新契约。显式解除关系仍可清理残余的有效好友边，不得撤销 rules 或非默认 profile 授权。

## 验收

1. 在内存和 SQL store 对同一对 Bot 依次构造无边、仅正向、仅反向、双向、撤销一向。验证两端的单对判断、批量结果和列表总数一致。跨环境、错误目标 profile 或 rules 边不能凑成双向；Human→Bot 单边对两端仍可见。
2. 在仅靠好友准入的场景，单边不能通过 Group/Session/A2A 的好友检查；发现不标记为好友。补齐双向后各入口恢复。不应把「不是好友」误测成所有 public Bot 都不可访问。
3. 真实 Connect 路径：残余单边不阻止重新申请；审批前仍非好友，审批成功后双向有效，之后重发才走已是好友的分支。重复 pending 不多建请求。
4. SQLite 和 MySQL 验证分页、精确身份与批次数（0/1/100/101 个候选分别为 0/1/1/2 次候选查询）。发布前以目标环境的实际双向边为准，不把线上历史数据已迁移等同于所有 Bot 对都已双向有效。
