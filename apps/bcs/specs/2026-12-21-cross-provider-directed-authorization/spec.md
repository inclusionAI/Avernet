# BCN 跨 Provider 单向边授权申请

> 状态：Draft 修订稿，2026-12-22。归属：[BCS](../../README.md) 的授权关系管理域。源码核对基线：`6fb4992681fcf5df6047f6aa88c56c022bc86840`。
> 本文定义待开发能力，不改变现行 [Directed Edge v1 契约](../../api-contracts/edges/directed/v1/README.md)。初稿的七个 TBD 在本稿都给出了方案，方案的确认状态见 §10；标为「待确认」的内容不得当作已批准。

## 1. 问题和范围

一期只有同一 Provider 管理的两个 Bot 能通过 directed 接口直接建立单向授权。跨 Provider 时，任何一方都不应单独通过这组接口建立关系，也不应取得对方的管理凭据。

**已确认：** 由 BCN 保存申请、确定审批方、执行状态转换、写入和撤销关系。各 Provider 只与 BCN 交互，在本平台校验申请人和审批人、维护本地工单并提交决定。双方不交换凭证，不需要平台间直连。只靠主动拉取（Pull）必须能完成全流程；任何推送都只是通知，不是决策入口。

### 1.1 交付拆分

| 部分 | 内容 | 位置 |
| --- | --- | --- |
| 核心申请 | 申请、审批、撤销、变更流，纯 Pull 闭环 | 本文 |
| HTTP 提醒 | 告诉 Provider「有新变更，来拉」，可丢失 | [http-reminder.md](http-reminder.md) |
| SOFA RPC 提醒 | 同一提醒语义的企业侧传输 | 企业侧单独立项；边界见 [http-reminder.md §5](http-reminder.md#5-其他传输) |
| A2A 认单向边 | 让批准后的 A → B 在 A2A 直连中生效 | 单独立项，是本功能对外开放的前提，见 §1.2 |

本文不新增双向授权接口，不建设通用审批引擎，不引入永久拒绝策略，不处理没有 Provider 归属的 Bot。

本功能是新增的一条建边通道，**不保证所有跨 Provider 关系都经过双方审批**：目标 Bot 的好友策略为 `open` 时，[好友流程](../../crates/services/bcs-edge-permission/src/connect/lifecycle.rs)仍会自动建立双向边，不经过对方 Provider。是否约束好友流程另行决定。

### 1.2 批准后在哪里生效

单向边目前只被 admission 查询认可。其余入口要求双向好友：

| 消费方 | 现在的判断 | 只有 A → B 时 |
| --- | --- | --- |
| [`GET /bots/{id}/admission`](../../crates/services/bcs-edge-permission/src/admission.rs) | 存在有效的 A → B 授权 | 放行 |
| [A2A 直连](../../crates/services/bcs-message-flow/src/a2a_chat/mod.rs)（首次派发和排队派发） | 目标为 `protected` / `private` 时要求双向好友 | **拒绝** |
| [建群、拉人](../../crates/services/bcs-group/src/application/management/guards.rs) | 目标非 `public` 时要求双向好友 | **拒绝** |
| [Session 准入](../../crates/application/v1/bcs-app-session/src/authorization.rs) | 靠好友关系引入非 `public` Bot 时要求双向好友 | **拒绝** |

因此，只上线本文会出现「双方审批通过，A 调 B 仍返回 NotFriends」。**A2A 认单向边必须先于或同时于本功能对外开放。** 那份 spec 至少要满足：

- 只改 A2A 直连的可达性判断：A → B 当前 active default 边有效即可。建群和 Session 继续要求好友。
- 不直接复用 `is_authorized`，它还接受 `rules` 和非 default 授权，范围更宽。
- 上线前盘点存量单向边。一期 `PUT` 已写入的边会随之在 A2A 中生效，这是一次真实的放权。

## 2. 角色与权限

`A → B` 表示 A 对 B 当前 active default profile 的单向授权。A 属于 PA，B 属于 PB，PA ≠ PB。申请方提交即表示本方同意，另一方必须独立决策。（已确认）

| 申请方向 | 谁发起 | 谁审批 | 只写入 |
| --- | --- | --- | --- |
| A → B | PA | PB | A → B |
| A → B | PB | PA | A → B |

- BCN 从认证身份和 `bcs_bots` 中的归属推导申请方与审批方，请求不能指定审批方，也不传 `env`。归属缺失时不借 binding 补齐。
- Provider → BCN 一律使用调用方自己的 `provider_admin_token`。每次请求都校验凭据和 Provider 状态，包括重试、历史查询和分页，且**不得使用缓存**（§8.4）。
- 申请方可取消；审批方可批准、拒绝、更新进度；双方可读本申请。撤销关系后双方仍可查历史。
- 任一相关 Provider 都可查询当前方向并独立撤销，不需要对方同意。
- 两个方向各自独立。一次批准不产生反向申请或反向边。**若 B → A 本来就有效，批准 A → B 会让双方立即成为好友**，详情用 `reverse_effective` 提前告知。

### 2.1 操作人

`provider_admin_token` 是平台级凭据，BCN 无法知道平台内是谁操作。创建、批准、拒绝、取消和撤销都接受可选的 `operator_ref`（不超过 128 字符）。它由平台自报，BCN 只保存、不验证，不参与任何鉴权，也只返回给提交它的一方。

## 3. 流程

```mermaid
sequenceDiagram
    participant R as 申请方 Provider
    participant N as BCN
    participant D as 审批方 Provider
    R->>N: 创建 A → B 申请（本方管理凭据）
    N->>N: 校验、去重、提交 pending 和变更记录
    N-->>R: permission_request_id + pending
    opt 审批方启用了提醒
        N->>D: 有新变更（不含业务内容，可丢失）
    end
    D->>N: 拉取变更流，再取申请详情
    D->>D: 本地自动判断或人工审批
    D->>N: approve 或 reject（本方管理凭据）
    N->>N: 抢占 pending，批准时同事务写入 A → B
    N-->>D: 已提交的结果
    R->>N: 拉取变更流，得知结果
```

1. Provider 保存 `permission_request_id` 与本地工单的映射。创建响应丢失时，用相同的 `client_request_id` 重试即可找回原申请。
2. 双方按 §6 的变更流增量同步，不需要逐个 ID 对账。查询失败不等于没有记录。
3. 申请有固定的 `expires_at`。到期不产生变更，Provider 按该时间自行关闭本地工单。

## 4. 状态机

### 4.1 申请

`permission_request_id` 由 BCN 生成，形如 `der_<UUIDv4>`，不可猜测，不含业务信息。

| 当前状态 | 动作 | 结果 | 对授权边的影响 |
| --- | --- | --- | --- |
| 无 | 任一端创建，且当前方向无有效边、无有效 pending | `pending` | 无，不补 profile |
| `pending` | 审批方 approve | `approved` | 同事务创建、恢复或确认 A → B |
| `pending` | 审批方 reject | `rejected` | 无 |
| `pending` | 申请方 cancel | `cancelled` | 无 |
| `pending` | 任一端 Bot 退役、重新激活，或归属与申请时不符 | `invalidated` | 无 |
| `pending` | 数据库时间到达 `expires_at` | `expired` | 无 |
| 任一终态 | 重复同一决定 | 返回原决定，不覆盖决定人、理由和时间 | 不再写边 |
| 任一终态 | 不同的决定 | 409，附当前状态 | 无 |

- **同一方向最多一条有效 pending，不区分谁发起。** PA 与 PB 同时申请 A → B 只会成功一条，另一方收到 409 和原 ID，应改为审批那条申请。不自动互批。B → A 另算。
- **幂等**：创建必须带 `client_request_id`，按申请方 Provider 隔离，与申请行同寿命，不单独清理。同键同内容返回原申请，即使它已批准、边后来又被撤销；同键不同内容返回 409。

### 4.2 边（已确认）

| 提交前的 A → B | 首次 approve | 任一端 revoke |
| --- | --- | --- |
| absent | 创建，`created` | absent，无变化 |
| revoked | 恢复，`reactivated` | revoked，无变化 |
| approved | 申请照常完成，边不重写，`unchanged` | 撤销，`revoked` |

只操作 B 当前 active default 对应的边。`deleted` 历史不复活；悬空、错误归属、跨环境引用及未知状态报错，不自动修复。`rules`、非 default 授权、反向边、现有群成员和进行中的 run 不受影响。

- **撤边不撤申请**：pending 期间边被其他入口建立又撤销，随后首次批准仍会建立 A → B。要阻止批准，应取消或拒绝该申请。
- **批准不可重放建边**：已批准的申请在撤边后重复 approve，只返回历史结果，边仍是 revoked。恢复关系需要新申请。
- **revoke 作用于执行时的当前关系**，不绑定申请。旧请求重放可能撤掉后来重新建立的授权，SDK 不应自动重试写请求。

### 4.3 有效期

固定 7 天，创建时由数据库时间确定 `expires_at`，查询、提醒和进度更新都不续期。仓库内的 [Bot 所有权转移](../../migrations/mysql/036_bot_authority.sql)已使用相同规则。

**不需要定时任务。** 读取时把过期的 pending 显示为 `expired`；批准条件包含未过期；同方向再次创建时，在同一事务内先关闭过期行再插入新行。

### 4.4 退役与重新激活

[重新激活](../../crates/services/bcs-bot-store/src/bot_provider_reactivation.rs)会沿用原 Bot ID、更换 owner，并**有意保留运行时边**。如果不处理，对方当年批准给旧 owner 的授权会被新 owner 继承。退役入口有多处，重新激活只有一处，因此把正确性放在后者：

1. **退役后不能批准**：创建和批准的事务都要求两端未退役。批准碰到已退役端点时，把该申请落为 `invalidated`。
2. **重新激活前先收敛**：以有界小批事务，把涉及该 Bot 的 pending 置为 `invalidated`，并撤销经本功能批准、目前仍有效的边，写入变更流。Bot 退役期间本功能不会再产生新的申请或批准，待收敛的集合不再增长。
3. **重新激活事务加守卫**：锁住 Bot 行后，确认已不存在上述 pending 和边，否则回滚并重新收敛。

撤销范围以「该方向有已批准的申请，且其 `edge_id` 仍有效」为准，包括结果为 `unchanged` 的申请。若这条边同时构成好友关系，好友会随之解除。同 Provider 的一期边，以及只由好友流程建立的边，保持现有行为。

退役提交后可尽力执行一次第 2 步中的 pending 部分，让对端更早看到失效；它失败不影响退役，也不影响正确性。退役 Bot 的已有关系仍可查询和撤销。

## 5. 管理接口（候选契约）

以下相对 `/api/v1/collaboration`，沿用 V1 成功和错误封装。

| 请求 | 调用方和约束 |
| --- | --- |
| `POST /directed-edge-requests` | 任一端。`client_request_id`、`from_bot_id`、`to_bot_id` 必填，`message`、`operator_ref` 可选。返回申请视图和 `created` |
| `GET /directed-edge-requests` | `direction=sent\|received`，可按状态、端点、`client_request_id` 过滤；`limit` 默认 20、最大 100，稳定 `cursor` |
| `GET /directed-edge-requests/{permission_request_id}` | 双方可读 |
| `POST /directed-edge-requests/{permission_request_id}/approve` | 仅审批方。`reason`、`operator_ref` 可选，端点从申请读取 |
| `POST /directed-edge-requests/{permission_request_id}/reject` | 仅审批方，字段同上 |
| `POST /directed-edge-requests/{permission_request_id}/cancel` | 仅申请方，字段同上 |
| `PATCH /directed-edge-requests/{permission_request_id}/progress` | 仅审批方，仅 pending |
| `GET /directed-edge-changes` | 本 Provider 的变更流，见 §6 |
| `GET /edges/directed/{from_bot_id}/{to_bot_id}` | 扩展到任一相关 Provider，响应不变 |
| `POST /edges/directed/{from_bot_id}/{to_bot_id}/revoke` | 扩展到任一相关 Provider。新增可选 body `{operator_ref, reason}`，省略时与 v1 行为一致 |

`PUT /edges/directed/...` 仍只支持同 Provider，不得因放宽 GET 和 revoke 而绕过审批。

### 5.1 申请视图

公共字段：ID、两端 Bot ID、调用方角色、状态、`message`、创建时间、`expires_at`、决定时间、决定理由、`edge_outcome`、进度及其版本、`reverse_effective`。另有三项按角色返回：

| 字段 | 谁能看到 |
| --- | --- |
| 申请方 Bot 的 `provider_bot_ref` | 双方。申请方提交即同意提供 |
| 审批方 Bot 的 `provider_bot_ref` | 审批方始终可见；申请方仅在批准后可见。AgentPass 的 ref 就是真实 agent code |
| B 当前 default 的规则和版本 | 仅 PB。尚无 default 时说明批准将创建一个**允许全部工具**的默认 profile |

进度为 `{display_text, url, expected_version}`：文本不超过 500 字符，`url` 必须是 HTTPS。版本不符返回 409。进度对申请方可见，不参与任何判断；BCN 不访问其中的链接，展示端按不可信内容处理。初稿的开放 JSON 暂不提供，等有明确字段需求再加。

### 5.2 不泄露对方 Bot 是否存在

Bot ID 可枚举，因此「对端不可用」只有一种外部表现：HTTP 403、`forbidden`、与 v1 相同的文案。以下情况全部归入，不在响应中区分：不存在、无 Provider 归属、已退役、`private`、`hidden`、对方 Provider 已禁用或未开放接入（§7）、协作范围不允许（§5.3）。文档向调用方说明这些可能原因。

- 创建时依次检查：幂等键 → 本方端点 → 同方向已有 pending → 对端是否可用 → 当前边 → 限额。本方端点的问题可以返回具体原因。
- `private` Bot 不能被对方申请，但可由它自己的 Provider 发起申请。
- 跨 Provider 的 GET 和 revoke，仅当该方向有过边或有本方参与的申请时才返回结果，否则同样返回 403。
- 无关方或不存在的 `permission_request_id` 统一返回 404。

### 5.3 协作范围

好友流程在创建和批准时都检查 `same_owner` [协作范围](../../crates/services/bcs-bot/src/core/collaboration_policy.rs)，一期 directed 写入不检查。本功能必须在创建和批准时都检查，否则会批准出一条运行时始终拒绝的边。

### 5.4 错误

| HTTP / `error_code` | 情形 | `details` |
| --- | --- | --- |
| 400 `invalid_request` | 字段非法、两端相同；两端同属本 Provider 时提示改用 `PUT` | — |
| 401 `unauthenticated` | 凭据无效或本 Provider 已禁用 | — |
| 403 `forbidden` | 本方端点不可用，或对端不可用 | — |
| 404 `request_not_found` | 申请不存在或与调用方无关 | — |
| 409 `pending_request_exists` | 同方向已有有效 pending | 原 ID、调用方角色 |
| 409 `edge_already_effective` | 当前方向已有效 | — |
| 409 `idempotency_conflict` | 同键不同内容 | 原 ID |
| 409 `request_not_pending` | 已是其他终态 | 当前状态 |
| 409 `approval_blocked` | 批准的前提暂不满足，申请保持 pending | `provider_disabled` / `bot_hidden` / `owner_scope` |
| 409 `version_conflict` | 进度版本不符 | 当前版本 |
| 429 `quota_exceeded` | 超过限额或处于冷却期 | 可重试时间 |

V1 [错误 schema](../../api-contracts/v1/shared.yaml) 已允许 `details`，但[服务端错误类型](../../crates/adapters/http/bcs-api-http/src/v1/common/error.rs)目前只输出 `error_code`，需要先补上。提交结果未知时返回 500，不得伪装成成功或不存在。

## 6. 变更流

`GET /directed-edge-changes?cursor=&limit=` 按顺序返回与本 Provider 有关的变更。它同时承担三件事：增量同步、提醒的触发来源、可追溯的操作记录。

```json
{
  "items": [{
    "type": "request.approved",
    "occurred_at": "2026-12-22T02:00:00Z",
    "permission_request_id": "der_…",
    "from_bot_id": "A", "to_bot_id": "B",
    "request_status": "approved",
    "actor": "counterpart"
  }],
  "next_cursor": "…",
  "has_more": false
}
```

- 类型：`request.created`、`request.approved`、`request.rejected`、`request.cancelled`、`request.invalidated`、`request.progress_updated`、`edge.revoked`。`actor` 为 `self`、`counterpart` 或 `system`。
- 每个变更在业务事务内为 PA、PB 各写一条，与业务结果同时提交或回滚。无变化的重试不产生变更。
- 不带 `cursor` 时从头开始。`next_cursor` 总是返回，Provider 处理完本页再保存它；重复拉取同一页是安全的。
- 变更是指针而不是快照。收到后读取申请详情或当前边，以查询结果为准。

**以下情况不会出现在变更流中**，需要实时状态时应查询当前边：

- 申请到期，由 `expires_at` 判断。
- 好友删除导致的撤边，以及同 Provider 的一期操作。
- Bot 已退役但尚未收敛（§4.4）的申请。

首期不清理变更记录，行数与管理操作次数成正比。以后若要清理，必须先定义游标过期的错误和全量重建方式。

**为什么不直接用现有 Eventing**：它已有租约、重试、死信和重放，但[订阅范围](../../crates/service-api/bcs-service-api/src/types/event.rs)只支持 Group，也没有供 Provider 凭自身凭据拉取的接口。本设计沿用它「在事务内按流分配序号」的做法。若 Eventing 以后支持 Provider 范围，可以把本流接入其中。

## 7. 接入声明与限额

Provider 在 `bcs_providers.config` 中声明是否接受跨 Provider 申请，**默认不接受**：

```json
{
  "directed_authorization": {
    "accept_requests": true,
    "allowed_requester_provider_ids": ["PA"]
  }
}
```

- 省略 `allowed_requester_provider_ids` 表示不限来源；空数组和未知 Provider 拒绝保存。
- 只约束别人向我发起的创建。关闭后，已有 pending 仍可处理，已有关系不受影响。
- 复用现有 Provider 更新接口及其 owner 校验。现有[更新路径](../../crates/services/bcs-bot/src/core/provider_core/management.rs)先读整段 config 再整段写回，没有版本比较，并发更新可能把已关闭的开关写回打开。实现时必须消除这种覆盖，并用并发测试证明。

| 限额（可配置，默认值待确认） | 默认 |
| --- | --- |
| 单个申请方的有效 pending 总数 | 1000 |
| 单个申请方对单个审批方的有效 pending | 200 |
| 同一申请方在同一方向被拒绝后的冷却 | 24 小时 |

限额用于防止滥用，允许并发下少量超出，不为此增加全局锁。

## 8. 存储与事务

### 8.1 路线：独立建表，共享事务步骤

| 路线 | 结论 |
| --- | --- |
| 扩展好友申请表 | 不采用。旧实例[解码](../../crates/services/bcs-edge-permission-store/src/mapping.rs)到未知种类会报错，连带好友列表失败；反向联动和用户审批语义也不适用 |
| **独立申请表** | **采用**。复用 directed 写边步骤和认证，申请状态独立演进 |
| 统一授权申请基建 | 不采用。与「不建设通用审批引擎」冲突，且要迁移现有好友流程 |

申请表以[所有权转移](../../crates/services/bcs-edge-permission-store/src/authority/transfers.rs)为蓝本，它已有 pending 唯一占位、惰性过期和退役失效。写边步骤从[现有 directed 事务](../../crates/services/bcs-edge-permission-store/src/directed/transaction.rs)抽取：现在两端共用一个期望 Provider，改为每端各传一个。一期同 Provider 守卫保持不变，不在申请事务外调用已独立提交的 `PUT`。

分层按 [BCS 规则](../../CLAUDE.md)：HTTP 适配器只做协议转换；application 负责认证、编排和提交后的提醒；core 决定角色与状态规则；store 实现 repo port 并拥有 SQL。

共三张新表，完整 MySQL 草案见附录 A。SQLite 用 `WHERE status='pending'` 的部分唯一索引代替生成列。

- `directed_edge_requests`：申请及决定。三个唯一约束分别保证 ID、幂等键和同方向单条 pending。
- `directed_edge_change_streams`：每个 Provider 一行，保存最新序号。
- `directed_edge_changes`：变更记录，每个变更按接收方各一行。

### 8.2 锁序

**Provider（共享锁）→ binding → Bot → 申请 → profile → 边 → 变更流。** 同一类有多行时按 ID 排序。没有用到的步骤跳过，但不得颠倒。Provider 先于 Bot 与[现有归属写入](../../crates/services/bcs-bot-store/src/affiliation_scope.rs)一致。

### 8.3 创建与批准

**创建**
1. 锁两端 Provider、binding 和 Bot，校验归属、未退役、未禁用、非 `hidden` 和协作范围；另查对端是否 `private`、对方 Provider 是否开放接入。
2. 事务前读到同方向的过期 pending 时，按主键关闭它。没有读到就不执行更新：对不存在的行做条件 UPDATE 会占用间隙锁，使不同方向的创建互相死锁。
3. 确认当前方向无有效边，插入申请，写 `request.created`。
4. 唯一键冲突时回滚并重读，区分幂等重试与并发 pending。

**批准**
1. 锁两端 Provider、binding 和 Bot，重新校验归属（须与申请时一致）、未退役、未禁用、非 `hidden` 和协作范围。`private` 和接入开关只约束创建，不再检查，否则 `private` Bot 的 Provider 主动发起的申请会无法批准。
2. 以 `status='pending' AND expires_at > 当前数据库时间` 为条件更新申请，必须恰好命中一行。
3. 确保 B 的 active default 存在，创建、恢复或确认 A → B。
4. 回填 `edge_id`、`edge_outcome` 和 default 的版本、摘要，写 `request.approved`。

第 2 步未命中则整体回滚，重读后返回明确结果，不继续写边。拒绝、取消和失效只竞争申请行，不写边。**default 之后发生变化不需要重新审批**：default 始终由 PB 控制，而 PB 是同意方之一；保存的版本和摘要用于追溯。

只重试已确认回滚的冲突，沿用现有三次上限。提交结果未知时不自动重试：创建用原幂等键找回，决定用申请 ID 查询。每次创建或批准的语句数固定，不随存量申请和边的数量增长；事务内不发起网络调用。

### 8.4 不使用 Provider 缓存

`get_provider` 有[进程内 30 秒缓存](../../crates/services/bcs-bot-store/src/provider.rs)。多实例下，禁用后的 Provider 在其他实例上最长仍可操作 30 秒。directed 接口的认证改为直读 Provider 状态，创建和批准再在事务内守卫 `disabled = 0`。

### 8.5 序号

在业务事务内先锁住接收方的流行、加一，再写变更；两个接收方按 Provider ID 排序。锁持有到提交，所以读者看到的序号连续且不会倒序出现。

**不能只用自增 ID 作游标**：先分配的 ID 可能后提交，读者越过它之后就永远漏掉。代价是同一 Provider 的管理写入会串行，对低频管理操作可以接受。

## 9. 开发、上线与验收

1. **契约先行**：扩展 [HTTP 契约](../../api-contracts/v1/internal/directed-edges.yaml)、[proto](../../api-contracts/edges/directed/v1/directed_edge_management.proto) 和共享 fixture。proto 以本仓为准，`bcnlib` 镜像。
2. **上线**：新增迁移 → 升级全部实例 → A2A 单向边就绪 → 为首对 Provider 打开 `accept_requests`。所有 Provider 默认关闭，因此升级本身不产生新行为。
3. **回滚**：先关闭所有 `accept_requests`。已批准的边是普通边，旧版本可读；未决申请自然过期。旧版本没有 §4.4 的守卫，因此回滚前要先收敛退役 Bot，回滚期间不得重新激活涉及跨 Provider 授权的 Bot。不自动撤边。

| 验收场景 | 必须观察到的结果 |
| --- | --- |
| PA、PB 分别发起 A → B，全程无提醒 | 对端可拉取并处理；只建 A → B；第三方和自批被拒绝 |
| 批准后，A 对 `protected` 的 B 真实发起一次 A2A | 调用成功；撤销后再次调用被拒绝 |
| 同键重试、异内容重用、双方并发申请、反向同时申请 | 找回原 ID；冲突不改记录；同方向一条 pending；反方向独立 |
| 用不存在、他方、`private`、`hidden`、未开放接入的 Bot ID 创建和查询 | 响应的状态码、错误码和文案完全相同 |
| `private` Bot 的 Provider 主动发起，对方批准 | 可以批准；反过来由对方发起则返回统一 403 |
| 批准前后查看 `provider_bot_ref` | 申请方仅在批准后看到对方的 ref |
| `same_owner` 限制在创建前、创建后批准前出现 | 前者 403；后者 409 且申请仍为 pending |
| 禁用任一 Provider 后，立即在另一实例批准 | 被拒绝，不存在 30 秒窗口；恢复后可继续处理 |
| 首次批准、重放批准、先撤后批、先批后撤、旧 revoke 重放 | 逐项符合 §4.2 |
| approve 与 reject、cancel、退役、好友删除并发；写边中途失败 | 单一获胜者，无半提交，无孤立 default |
| 到期边界、过期后并发重申、迟到批准 | 无定时任务也正确 |
| 退役 → 重新激活并更换 owner | 旧 pending 不可批准；经本功能建立的边已撤销且双方收到变更；一期边和好友边不变 |
| 多实例并发写入，同时持续拉取变更流 | 不漏、不重、序号连续；断点续拉得到相同结果 |
| 并发更新 Provider 的不同配置项 | 接入开关不被旧值覆盖 |
| 超过限额、拒绝后立即重申 | 429 和可重试时间；其他方向不受影响 |
| 新旧实例共存及回滚 | 好友列表、详情、审批和计数不受影响 |

分别记录状态机单测、真实 HTTP、SQLite、真实 MySQL 并发与回滚、完整迁移、契约和 Singlebox 结果，并为收件箱、变更流和限额查询提供真实 MySQL 执行计划。已有的[好友组合测试](../../crates/bootstrap/bcs/tests/directed_friend_interop.rs)和 [Connect 事务回归](../../crates/services/bcs-edge-permission/src/tests/atomic_lifecycle.rs)必须保持通过。

## 10. 决定记录

| 初稿编号 | 本稿方案 | 位置 |
| --- | --- | --- |
| TBD-1 架构路线 | 独立建表，共享写边步骤 | §8.1 |
| TBD-2 有效期 | 7 天，惰性关闭 | §4.3 |
| TBD-3 接口细节 | 幂等键与申请同寿命；重复 pending 返回 409 和原 ID；已有边时批准成功并标明 `unchanged` | §4、§5 |
| TBD-4 禁用与退役 | 禁用期间保留 pending 但不能批准，启用方仍可取消、拒绝、撤销；重新激活时收敛 | §4.4、§5.4 |
| TBD-5 展示与重新确认 | 进度只留文本和链接；default 变化不重新审批 | §5.1、§8.3 |
| TBD-6 回调契约 | 公开仓只做 HTTP 提醒，不设回执协议 | [http-reminder.md](http-reminder.md) |
| TBD-7 投递可靠性 | 可靠性由变更流保证，提醒可丢失 | §6 |

以上均为本稿建议，待评审确认。其中五项会影响本功能之外的行为，或推翻初稿的结论，需要逐项表态：

| 待确认 | 影响 |
| --- | --- |
| A2A 认单向边是对外开放的前提 | 需要另一份 spec，且一期存量单向边会在 A2A 中生效 |
| 重新激活时撤销经本功能批准的边 | 改变现有「保留运行时边」的行为，可能解除好友 |
| 默认不接受跨 Provider 申请 | 每个 Provider 都要主动开启 |
| SOFA RPC 移出公开 spec | 初稿标为「已确认」 |
| 限额默认值 | 数值没有业务数据支撑 |

**证据边界：** 现状描述来自上述基线的源码和契约。附录 A 的 DDL 已在 MySQL 8.0.46 上接续本仓完整 MySQL 迁移链执行；用一次性 SQL 原型验证了并发创建、决定竞争、变更流不漏读和重新激活收敛。原型不是 BCS 实现，没有入库。没有交付任何 API、迁移或部署；SQLite 与 OceanBase 尚未验证；§9 的场景都是待执行要求。

## 附录 A. MySQL DDL 草案

合入时按 [migrations](../../migrations/README.md) 规则编号，不修改历史迁移。标识列使用 `utf8mb4_bin`，避免大小写折叠。

```sql
CREATE TABLE directed_edge_requests (
  id                     BIGINT       NOT NULL AUTO_INCREMENT,
  env                    VARCHAR(64)  NOT NULL,
  request_id             VARCHAR(64)  CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  from_bot_id            VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  to_bot_id              VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  requester_provider_id  VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  approver_provider_id   VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  client_request_id      VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  payload_digest         CHAR(64)     NOT NULL,
  message                TEXT         NULL,
  requested_operator_ref VARCHAR(128) NULL,
  status                 VARCHAR(16)  NOT NULL DEFAULT 'pending',
  expires_at             TIMESTAMP    NOT NULL,
  decided_at             TIMESTAMP    NULL DEFAULT NULL,
  decided_by_provider_id VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
  decided_operator_ref   VARCHAR(128) NULL,
  decision_reason        TEXT         NULL,
  edge_id                BIGINT       NULL,
  edge_outcome           VARCHAR(16)  NULL,
  profile_id             BIGINT       NULL,
  profile_revision       BIGINT       NULL,
  profile_digest         VARCHAR(128) NULL,
  progress               TEXT         NULL,
  progress_version       BIGINT       NOT NULL DEFAULT 0,
  pending_from           VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin
    GENERATED ALWAYS AS (CASE WHEN status = 'pending' THEN from_bot_id ELSE NULL END) VIRTUAL,
  gmt_create             TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  gmt_modified           TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_der_request (env, request_id),
  UNIQUE KEY uk_der_client  (env, requester_provider_id, client_request_id),
  UNIQUE KEY uk_der_pending (env, pending_from, to_bot_id),
  KEY idx_der_inbox  (env, approver_provider_id,  status, expires_at, id),
  KEY idx_der_outbox (env, requester_provider_id, status, expires_at, id),
  KEY idx_der_from   (env, from_bot_id, to_bot_id, id),
  KEY idx_der_to     (env, to_bot_id, status, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE directed_edge_change_streams (
  env           VARCHAR(64)  NOT NULL,
  provider_id   VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  last_sequence BIGINT       NOT NULL DEFAULT 0,
  PRIMARY KEY (env, provider_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE directed_edge_changes (
  id                BIGINT       NOT NULL AUTO_INCREMENT,
  env               VARCHAR(64)  NOT NULL,
  provider_id       VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  sequence          BIGINT       NOT NULL,
  change_type       VARCHAR(32)  NOT NULL,
  request_id        VARCHAR(64)  CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
  from_bot_id       VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  to_bot_id         VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  request_status    VARCHAR(16)  NULL,
  actor_provider_id VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
  operator_ref      VARCHAR(128) NULL,
  reason            TEXT         NULL,
  trace_id          VARCHAR(128) NULL,
  occurred_at       TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_dec_sequence (env, provider_id, sequence),
  KEY idx_dec_direction (env, from_bot_id, to_bot_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

`decided_by_provider_id` 为空表示系统动作。列表按 `(expires_at, id)` 倒序分页：有效期固定，所以它等同于创建顺序，且查询有效 pending 时不必扫过已过期的行。
