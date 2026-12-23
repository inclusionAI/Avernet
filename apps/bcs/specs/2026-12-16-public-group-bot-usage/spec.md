# 允许 Bot 在公开群中使用，保留好友审批

| 项目 | 内容 |
| --- | --- |
| 状态 | 2026-12-21 已在隔离 MySQL 8.4.6 和 SQLite 验证按名称唯一的迁移。实时锁序、真实 Gateway/Frontend 联调和兼容回退演练尚未完整验证。本文描述目标行为，不是上线记录。证据见[验收记录 §12](verification.md#12-2026-12-21按名称唯一pr-5458)。 |
| 基线 | Avernet `origin/dev` @ `4d102ca01e`。现有 `permission_profiles` 存放运行时权限模板；本次新增独立的 `bot_policy` Profile。 |
| 负责模块 | BCS：Bot 授权与公开群固定成员准入；Frontend Nextgen：公开设置、群管理；Gateway：透传与契约校验 |
| 关联边界 | 本开关不走 Backend 或审批，不改变原有 Bot 发布、好友申请、搜索、私聊与会话规则 |

## 1. 用户要解决的问题

一个群里有两个 Bot。A 已经是 `public`；B 对所有 Bot 可见，但 Owner 要求新好友经过审批，因此 B 是 `protected`。群管理员希望把群放到协作广场，让非成员直接发起会话。今天 B 会阻止群公开。让 B 改为「无需审批」又会同时影响 Human 和 Bot 的好友申请，以及 B 在群外的使用权限。

**目标：B 的 Owner 可以允许 B 作为固定成员加入公开群，而不必允许别人直接使用 B。** 开关对所有群的后续准入生效，不是逐群授权。群管理员仍须单独将群公开。通过公开群发起会话不会自动成为 B 的好友或固定群成员。

### 设计决定

| 决定 | 行为 |
| --- | --- |
| 保存路径 | 开启和关闭均走 Frontend Nextgen → Gateway → BCS。当前 Owner 通过 `GET /openapi/v1/collaboration/bots/{bot_id}/policy` 读取、同路径 PATCH 保存，无 Backend 调用，无审批。普通 Bot 接口和 `/bots/mine` 不变。 |
| 准入范围 | 直接创建公开群或从私密转公开检查全体固定 Bot；向已公开群增员只检查新加入的 Bot。公开群资格只取 `allow_public_workflow_usage`，不叠加可见性条件。 |
| 不追溯 | 修改策略不重新审查已公开的群及其会话。会话不是授权检查点，不记录临时发起人身份，不改 Session 表、接口、运行时或重跑逻辑。 |
| 权限归属 | 配置归 Bot 所有。每次 GET/PATCH 只在 BCS 受理请求时通过公用权限接口判断一次事实 Owner，兼容历史 Owner。转交或同步所有权不改变开关值。 |
| 存储 | `permission_profiles` 按 `(bot_id, env, name, status)` 唯一，`bot_policy` 的 `is_default=0`。策略与 `default` 和多个不同名称的自定义模板共存。不加列或 `CHECK`，不修改 `default`，不创建授权边（§7）。 |
| 策略与可见性 | 存量回填、注册初始化和缺失策略的首次 GET 以 `bcs_bots.visibility == "public"` 为初值。初始化后可见性、组织范围、好友审批变化均不改策略，也不再参与公开群资格判断。 |

**例子：** B 获准后，群 G 转为公开。随后 B 的 Owner 关闭开关。G 仍可正常创建会话，也可加入符合条件的 C；不会因为 B 已关闭而拒绝 C。若将 B 移出 G 再邀请，或将 G 改回私密后再公开，就要按 B 当时的资格重新判断。

不做逐群申请、拆分 Human/Bot 好友审批、自动调整 Bot 可见性、按群关系推断授权，或为群新增一种可见性。只需邀请指定同事时，继续使用[现有群邀请](../../crates/application/v1/bcs-app-invitation/src/invitations.rs)，无需开放给广场用户。

## 2. 为什么单独授权

| 已核对的现状 | 对设计的约束 |
| --- | --- |
| 前端把不限组织的 `protected` 和 `public` 都显示为「全部可见」。[回显逻辑](../../../frontend-nextgen/src/services/collaborationPrivacy/mappers.ts) | 展示文案不是 Owner 对公开群的授权。初始化时只看 BCS 已持久化的 `visibility`，不按前端文案或 `user_visibility` 推断。 |
| [BCS 写入契约](../../api-contracts/v1/openapi/bots.yaml)按好友策略和生效范围派生可见性；只写 `visibility: public` 还可能设置 `OPEN` 并清空组织范围。[存储规则](../../crates/services/bcs-bot-store/src/control_plane_visibility.rs) | 新开关只更新 `bot_policy` 中的授权键，不能复用可见性 PATCH 的快捷语义。 |
| [好友申请](../../crates/services/bcs-edge-permission/src/connect/lifecycle.rs)对两类申请人共用审批策略；[拉群与私聊](../../crates/services/bcs-group/src/application/management/guards.rs)有 `public` 直接放行分支。 | 不把 `protected` 伪装或升级为 `public`，也不改通用可协作候选查询。 |
| [V1 群更新](../../crates/application/v1/bcs-app-group/src/update.rs)逐个检查 Bot 可见性，重复提交 `public` 也会检查；[固定增员](../../crates/services/bcs-group/src/application/management/operations.rs)直接拒绝非 `public` Bot。 | 只在真实准入时批量判断。新增配置不是通用可见性，也不能替代原有邀请权限。 |
| [默认模板契约](../../crates/test-support/bcs-test-support/src/contract/repo/permission_profile.rs)允许替换工具规则，[好友查询](../../crates/services/bcs-edge-permission-store/src/friend_queries.rs)依赖有效的默认模板。 | Bot 级权限不能依赖某条工具规则，不修改 `default` 的内容、版本或引用关系。 |
| [公开群会话启动](../../crates/services/bcs-session/src/launch.rs)允许非成员创建会话；[群成员和会话成员](../../api-contracts/v1/openapi/sessions.yaml)在创建后可以不同。 | 群公开与固定成员加入是准入点。会话沿用原有权限，不根据 Bot 开关重判。 |

**取舍：** 独立授权比按群审批少一套工单和关系管理，但不能指定只授权某一个群。另一种方案是每次由发起人证明自己有权直接使用每个 Bot；这样不需要新授权，却要求陌生人先逐个加好友，不满足广场直接使用的目标。拆分两类好友审批也不能单独解决群外权限扩大的问题。

## 3. Owner 看到什么

在[公开设置](../../../frontend-nextgen/src/components/CollaborationPrivacy/BotGeneralConfigDialog/BotGeneralConfigDialogBody.tsx)的「对 Bot 可见性」下方增加「允许在公开群中使用」。平台 Bot 和外部 Bot 共用。只有当前 Owner 可读写，沿用已有编辑锁、生命周期和 BCN 入口限制。**开关直接显示 Policy 的布尔值**，不根据可见性强制开启、强制关闭或禁用。修改可见性、审批或范围不会触发策略 PATCH。

开启时需确认：

> 开启后，包含该 Bot 的群可以设为公开，其他人也可能通过公开群使用它。即使 Bot 仅部分可见或不可见，这项授权仍然有效。好友审批和私聊权限不变。

关闭时需确认：

> 关闭后，即使 Bot 已公开，也不能再凭公开身份加入新的公开群。已加入的公开群仍可使用它，包括创建新会话。

| 存活实体 Bot | 未初始化时的初值 | 保存为 `true` 时的公开群资格 | 保存为 `false` 时的公开群资格 |
| --- | --- | --- | --- |
| `public` | `true` | 允许 | 拒绝 |
| `protected`（含限定组织） | `false` | 允许 | 拒绝 |
| `private` | `false` | 允许 | 拒绝 |

例如，B 已获授权后改为部分可见或私密，仍满足公开群资格；A 是 `public` 但 Owner 关闭了授权，A 会阻止所在私密群转公开。以上只判断**公开群使用资格**。有资格不代表任意人可邀请 Bot、管理群或直接使用 Bot；既有邀请可达性、Provider 限制与群操作权限仍须独立通过。已成为固定成员的 Bot 不因可见性收窄而自动退出或被重新审查。

前端用完整 BCS Bot ID 定位目标。现有 `mine` 可继续提供身份、角色和其他设置，但不返回、初始化或查询该策略。不要为列表中的每个 Bot 请求 Policy。打开单个 Owner 设置时才独立请求 GET；无法唯一确定完整 ID 时不请求，外部 Bot 不按短 ID 匹配。未支持接口、缺字段、响应 ID 不匹配或读取失败都不是 `false`，仅禁用该设置并提供重试，其他区块正常工作。保存期间禁止重复提交，按 PATCH 的已提交结果更新；失败保留最后确认状态，重新 GET 后再编辑。切换身份或目标时丢弃过期响应。

## 4. 独立 Policy 契约与状态归属

在现有 [permission_profiles](../../migrations/mysql/014_edge_permission.sql) 中，每个环境、完整 Bot ID 至多一条生效的 `name='bot_policy'`、`is_default=0`、`status='active'` 记录。`rules_template` 是 JSON 对象：

```json
{"allow_public_workflow_usage":true}
```

第一阶段只有该布尔键。本期的 `workflow` 键用于公开群固定成员准入，不引入其他工作流能力或逐群授权。`visibility`、`user_visibility`、`friend_check_in_strategy` 和 `friend_ext` 仍由 Bot 控制面维护。策略不存入会被好友或审批逻辑整体替换的 `friend_ext`，也不写进默认工具规则。

- [边权限模块](../../crates/services/bcs-edge-permission/CONTEXT.md)负责策略解释，[存储模块](../../crates/services/bcs-edge-permission-store/CONTEXT.md)负责批量读取、只补缺失的初始化和条件写入。按 `env` 和完整 `bot_id` 精确定位，不能取任意非默认模板。Memory 与 SQL 遵循同一契约。
- `bot_policy` 不能被授予、申请或由通用模板更新接口覆盖。[运行时授权查询](../../crates/services/bcs-edge-permission-store/src/edge_grants.rs)也接受非默认模板，所以读写两端都须隔离策略 ID。异常引用不能产生好友关系、直接访问或 A2A 授权；其他模板和 `rules` 边不变。
- 初始 `revision=1`，按持久化 JSON 字节计算 [SHA-256 摘要](../../crates/services/bcs-edge-permission-store/src/mapping.rs)。显式 PATCH 只修改指定键，保留其他键；实际变化才递增版本、更新摘要和修改人。同值幂等，不使用[无版本条件的整份覆盖](../../crates/services/bcs-edge-permission-store/src/profiles.rs)。

### 4.1 Owner 读写接口

新增 [V1 公开契约](../../api-contracts/v1/openapi.yaml)中的单例子资源，沿用 [Gateway collaboration 路由](../../../gateway/configs/application.yaml)。仅提供以下两项操作，无需 POST、PUT 或 DELETE：

```http
GET /openapi/v1/collaboration/bots/{bot_id}/policy
```

```http
PATCH /openapi/v1/collaboration/bots/{bot_id}/policy
Content-Type: application/json

{"allow_public_workflow_usage":false}
```

两个操作都返回 HTTP 200 和相同结构的 V1 信封，示例为上面 PATCH 完成后的结果：

```json
{
  "code": 20000,
  "message": "OK",
  "data": {"bot_id":"b:123456","allow_public_workflow_usage":false},
  "request_id": "demo"
}
```

- 只返回目标完整 ID 和已保存的配置，不返回 `effective`、`reason`、可见性、底层 Profile 元数据或整个 JSON。保持[普通 Bot GET、PATCH 和 mine](../../api-contracts/v1/openapi/bots.yaml)的请求、响应、权限、查询成本不变，不做双入口或字段别名。
- GET 由 BCS 在通过鉴权后执行缺失初始化（§4.2），成功返回数据库中最终确定的值。请求必须到达权威存储，响应 `Cache-Control: no-store`；不得依赖浏览器预取、缓存或轮询完成回填。首次 GET 可能写入，失败不能伪造默认值。
- PATCH 不要求先 GET。请求体必须是只含一次 `allow_public_workflow_usage` 的 JSON 对象，值必须是布尔值。数组（包括 `[true]`、`[false]`）、空对象、重复键、未知字段、字符串、数字、`null` 均 `400 invalid_request`，不创建或更新策略。已认证的 HEAD 返回 405，不得隐式执行 GET 或初始化。Owner 可在任何可见性和组织范围下开启或关闭。
- 两个操作分别在请求开始时按环境、完整 ID、认证 Human 调用一次[公用权限接口](../../crates/service-api/bcs-service-api/src/port/bot_authority.rs)的 `require_owner`，不能沿用打开弹窗时的鉴权结果。不得使用 `require_manage` 或自行比较 `created_by`。公用兼容策略允许的历史 Owner 即使版本为 0 也可直接调用，不依赖 `mine` 或所有权迁移。Manager、群管理员、Bot 或 Provider 不能仅凭这些身份操作。
- 未认证沿用认证层 `401`，无权 `403 forbidden`，目标缺失或已删除 `404 bot_not_found`，Human 目标 `400 invalid_bot_kind`；这些请求不创建或更新策略。权限、完整性或存储故障返回服务错误。持续并发冲突为 `409 conflict`。
- 不调用 `POST /openapi/v1/collaboration/bots/{bot_uuid}/public`，不经过 Backend、风控、工单或审批回调。原可见性发布仍遵循 [ADR 0027](../../../../docs/adr/0027-bot-publication-risk-is-the-application-state.md)。

### 4.2 初始化、回填和生命周期

**`public` 只用于产生初值一次。** [BCS Bot 表](../../migrations/mysql/001_init_schema.sql)的来源为 `visibility` 精确等于 `public`，不是同名布尔列、Human 可见性、前端「全部可见」或当前群状态。非 `public` 初值为 `false`，不得仅初始化 `true` 的 Bot，否则后续可见性变化会改变缺省值。

| 触发点 | 行为 |
| --- | --- |
| 上线前存量回填 | 按环境分页处理存活实体 Bot，仅补缺少策略的记录。已有策略（包括显式 `false`）不覆盖；不按群、会话或 Owner 推断，不创建默认运行时模板。 |
| 新建或重新注册 | 用本次注册实际写入的 `visibility` 同步初始化。普通重连、重复保存和资料更新不是新注册。 |
| 已鉴权的 GET | 无策略才按初始化事务内的 Bot 可见性创建；已有有效策略直接返回，不变更版本、摘要或修改人。并发请求只能有一次初始化。 |
| PATCH 先到 | 直接使用 Owner 提交的值，包括 `public` 首次提交 `false`；并发 GET 或回填不能覆盖它。 |
| Group 准入 | 只读策略，既不创建也不回退到可见性。意外缺少策略或键不能放行，需通过 Owner GET 或回填修复缺记录；完整性/存储故障不能当作正常拒绝。 |

已有合法策略对象中缺键按 `false` 读取，不按可见性补写；显式 PATCH 可添加该键。非布尔值、非对象、损坏 JSON、重复策略记录或重复授权键（包括转义后同名）属于数据错误。GET、PATCH、回填、预检和提交复核必须一致拒绝，不能取首值或末值、覆盖或重新初始化；回填计入 `invalid`。GET/回填与 PATCH 在同一个 Bot 行锁下串行；初始化记录来源为系统，显式修改记录操作人。

1. **Owner 转交和同步**仅改变权限，不修改策略。[转交](../../crates/services/bcs-edge-permission-store/src/authority/transfers.rs)待接受时仍以当前事实 Owner 为准，接收人不因待办获得权限。转交生效或[同步](../../crates/services/bcs-edge-permission-store/src/authority/ownership_sync.rs)完成后，新请求按新 Owner 判断。已通过鉴权的在途请求可以完成，不在提交时复查 Owner，不采样所有权版本，不因转交重试或返回冲突。
2. **可见性、组织范围、审批、发布或资料变更**不创建、清空、覆盖或重新计算已保存的策略。即使从 `public` 改为 `private` 或从 `protected` 改为 `public`，值与准入判断也不改变。
3. **注销或删除**与策略失效原子提交。[Provider 同 UUID 复活](../../crates/services/bcs-bot-store/src/bot_provider_reactivation.rs)不继承旧值，按新注册可见性初始化，不改变现有所有权版本和审计规则。已有公开群按完整 Bot ID 保留尚存的成员关系；复活本身不是重新入群。移出重邀或私密转公开使用新策略。
4. **Memory 离线注册**按[已有注册证明](../../crates/services/bcs-bot-store/CONTEXT.md)识别同环境、同完整 ID 的有效冷注册。移出内存不等于注销；公用权限接口仍认可的 Owner 可以读写。重启只恢复同一注册的策略，不从磁盘重建管理权限。有效注册但没有当前权限返回 403，不因未连接而误报 404。

**注册实例隔离（PR #5487）**：同一注册内的 Owner 转交不影响在途请求；注销后复用 UUID 属于新注册。GET/PATCH 在唯一一次 `require_owner` 前固定注册批次，在读取、写入及重试时复核，不能跨注册读取或覆盖新授权。MySQL 在 054 后追加 [055](../../migrations/mysql/055_profile_audit_user_ids.sql) 扩大审计字段，首次写入和后续更新均保留完整操作人。Memory 的 `ensure` 首次建 Bot 时同步初始化授权，不能依赖先打开设置。

## 5. 只在公开群准入时判断

BCS 按**变更前的群状态和本次操作**选择待检查的 Bot，不能只看变更后的群是否公开。先检查原有身份和邀请等权限，再对选中的存活实体 Bot 检查 `allow_public_workflow_usage == true`。不再用 `visibility` 兜底，也不检查组织范围或好友审批策略来决定公开群资格。不改变通用 `is_public`、好友判断、Bot Registry 或搜索索引。

| 操作 | 必须检查的对象和行为 |
| --- | --- |
| 直接创建公开群（已有该能力的入口） | 检查目标固定名单内所有 Bot，包括 Driver、Manager、Worker。Human 不参加。全部通过才创建，首会话不再检查。[V1 普通建群](../../crates/adapters/http/bcs-api-http/src/v1/openapi/dto/group.rs)仍默认私密，不扩展创建请求。 |
| 私密群转公开，包括转回私密后再次公开 | 按本次提交的群版本检查所有固定 Bot。未通过则保持私密。 |
| 已公开群新增固定 Bot，包括移出后重新加入 | 只检查本次新加入的 Bot，不复查原成员；保留原有邀请、可达性和角色校验。不得为 `protected` Bot 补写仅对 `public` 执行的订阅关系。 |
| 已公开群重复提交 `public`、改名、变更其他属性、增加 Human、移除成员、转私密 | 不检查本开关。重复加入原成员沿用原有重复处理语义，不作为新增。 |
| 已公开群新建、恢复、继续会话，临时增员，Channel 创建会话和状态机重跑 | 不读取本开关、不新增授权检查或错误。会话成员不是群固定成员变更。原有身份、参与权限、运行条件与状态检查继续生效。 |

**不追溯的边界是已经提交的群公开状态和成员关系。** 关闭开关不会退群、改变群可见性、下架群或阻止该群正常使用 Bot。若要停止某个群继续使用该 Bot，应按现有流程单独管理群成员或群可见性，不能依靠此开关。

并发时只对本次待准入的 Bot 按提交顺序裁决。关闭先提交，依赖该授权的公开或新增操作不能凭旧预检成功；准入先提交，后续关闭不撤销结果。原成员 B 的开关变化不影响新增 C。

### 5.1 需要覆盖的实现边界

- **Group**：[V1 更新](../../crates/application/v1/bcs-app-group/src/update.rs)、[建群及首会话](../../crates/services/bcs-group/src/application/management/create.rs)、[增员和变更公开性](../../crates/services/bcs-group/src/application/management/operations.rs)共用资格逻辑。保留 DM 禁止公开、`same_owner` Provider 限制、原有身份及邀请限制。
- **持久化**：`actor_is_public` 只传本次准入预检结果，不能代替最终授权。[SQL 群写入](../../crates/services/bcs-group-store/src/store_eventful.rs)保留[现有 Provider 校验和锁顺序](../../crates/services/bcs-group-store/src/provider_scope_guard.rs)，在同一事务内校验群版本和待准入 Bot 的存活状态及策略。初始化、PATCH、注销和群准入先锁对应 Bot，再核对策略；保留 Profile 版本和原文校验以防覆盖其他键，与 Owner 鉴权无关。[Memory 群写入](../../crates/services/bcs-group-store/src/memory.rs)与 Bot/策略写入共享同一写锁直到提交，持久化失败不得发布内存变更。
- **Session**：[会话服务](../../crates/services/bcs-session/src/application/sessionmanagementserviceimpl_2.rs)与 [V1 临时成员](../../crates/application/v1/bcs-app-session/src/lib.rs)只作回归验证。无新字段、读授权开销或会话专用错误码。
- **一致性与成本**：`mine` 零策略读取。存量回填和群准入按环境和完整 Bot ID 去重、排序、批量读取，每批最多 100 个。预检和事务复核各自按批增长，不逐 Bot 查 Profile。加入一个 Bot 的策略读取只涉及该 ID；其他群操作零新增策略读取。保留独立的 Provider 约束。缺失或已删除的 Bot 不得放行，缺少策略按 §4 处理，存储故障返回服务错误。不得跨网络投递持有数据库锁。

### 5.2 失败反馈

- 公开群准入因资格不足而失败，V1 返回 `409 non_public_participant`。对有权管理且可见名单的调用者，通过 `data.details.blocking_bot_ids` 仅返回**本次检查集合**中的不合格 Bot ID；增员失败不得列出任何老成员。前端按已有名单显示名称并提示联系 Owner。无详情时给出通用提示，不解析错误字符串。
- [错误信封契约](../../api-contracts/v1/shared.yaml)已允许 `details`，但[当前 HTTP 错误载荷](../../crates/adapters/http/bcs-api-http/src/v1/common/envelope.rs)只有 `error_code`。为此错误补齐应用层到 HTTP 的可选详情透传，更新 [Group API](../../api-contracts/v1/openapi/groups.yaml) 的公开群准入说明和错误示例。不改 Gateway 路由、会话契约、已有成功信封或其他错误语义。

## 6. 验收与验证

以下是实现时的验收要求，不是已通过的测试。测试使用合成的 Owner、Manager、非好友 Human、非好友 Bot，以及相互独立的私密群和公开群。

| 编号 | 场景 | 可观察结果 |
| --- | --- | --- |
| AC-01 | A 初始化时为 `public`，B 为 `protected + APPROVAL`，两者都在私密群中 | 初次公开 409 只列 B；Owner PATCH B 为 `true` 后可公开，非成员能创建会话，B 仍为 `protected`。 |
| AC-02 | B 已授权，符合申请范围的陌生 Human 和 Bot 分别加好友 | 两者仍按原策略审批；未取得好友或管理关系的调用者不能因此直接私聊、邀请到私密群或获得新的搜索资格。 |
| AC-03 | B 位于两个公开群；Owner 关闭授权 | 两群保持公开，B 留在原群，运行中的会话不中断。原本可成功的新建、恢复、临时增员、Channel 和重跑仍成功，均不读此授权；另一个含 B 的私密群不能再依赖旧授权转公开。 |
| AC-04 | 分别对 `public`、限定组织的 `protected`、`private` 设置 `true` 或 `false` | 其他权限满足时资格只取开关。`public + false` 阻止公开和加入；后两者为 `true` 时不因可见性被拒绝。另测 DM、`same_owner` 和邀请不可达仍被拒绝。 |
| AC-05 | 两种开关值下，分别在转交待接受、接受、撤销及同步后请求 GET/PATCH | 待接受时仅原 Owner 可操作；撤销不变，生效后仅新 Owner 的新请求通过。已鉴权的 PATCH 可在转交后完成，鉴权一次。转交和同步本身不写策略。 |
| AC-06 | 既有入口直接建公开群、V1 私密转公开、重复提交公开、转私密再公开；覆盖 Chat、ManagerWorker、StateMachine | 只在真正进入公开状态时检查全体固定 Bot；重复提交不复查。拒绝时不写入公开状态、不启动首会话。 |
| AC-07 | 切换身份、跨页同短 ID、接口不存在、响应错误、操作失败、重复保存 | 仅当前 Owner 对准确目标发起 Policy 请求。错误时不伪造关闭或成功，释放操作锁，仅重载该策略，普通设置仍可用。 |
| AC-08 | Memory、SQLite、MySQL；空名单、100/101 个 Bot、允许的最大名单、跨环境同 ID、末批缺行或失败 | 公开时读取按批增长且无截断；已公开群新增 C 时只读 C 的资格；非准入操作无新增授权读取。 |
| AC-09 | 对已初始化 `true` 和 `false` 的 Bot 切换 `APPROVAL`、`DEPT_FREE`、`OPEN`、组织范围及 `private` | 配置和公开群资格均不变，不修改 Profile 版本、摘要或修改人；不因切换触发策略写入。 |
| AC-10 | 既有公开群含未授权的 B，新增有资格的 C、无资格的 D，再移除并重邀 B | 其他条件满足时 C 成功，D 失败且详情只含 D。B 不因关闭被移出，但移出后须按当前资格重新加入。 |
| AC-11 | 平台和外部 Bot 读写独立 Policy；普通接口及非法请求对照 | Gateway 直达 BCS；GET/PATCH 只返回 ID 和布尔值。数组、重复键等非法 PATCH 返回 400，HEAD 405，均零写入。`mine` 不加字段、无策略查询，普通 PATCH 不接收该键，Backend 和审批调用为零。 |
| AC-12 | 公开、增员与关闭并发；首次 GET、回填和显式 PATCH 竞争 | 关闭先提交则新准入失败，准入先提交则保留。初始化不覆盖 Owner 写入，只有一条有效策略；未初始化的 Bot 即使 public 也不在群写入时临时放行。 |
| AC-13 | 未迁移的历史 Owner 在公用兼容策略打开/关闭时直接 GET 和 PATCH | 允许时无需访问 `mine` 即可读写；关闭兼容或已失权时 403 且不初始化。鉴权故障不得写入。 |
| AC-14 | 无策略的 `public` 和非 `public` Bot 首次 GET；另测 PATCH 早于 GET | GET 分别持久化 `true` 和 `false`，重复 GET 不写；PATCH 首次指定的布尔值优先。随后修改可见性、再次 GET 或补跑回填都不重置。 |
| AC-15 | 已有 `default` 和自定义非默认 Profile；首次初始化、重复 GET、开启、关闭，再并发更新其他策略键 | 只有一条生效的 `bot_policy`，`is_default = 0`，对象中保存布尔值；其他键不丢失，不改其他 Profile、授权边及运行时引用的版本和摘要。 |
| AC-16 | 非法运行时引用；缺键、错误类型、重复授权键、损坏 JSON、读取失败 | 策略不能被授予或提供运行时权限。合法对象缺键按 `false`；格式或存储错误不覆盖、不放行，含绕过预检的 Store 直写。其他模板和 `rules` 授权不变。 |
| AC-17 | 新建、重连、内存驱逐、冷启动、注销、同 ID 复活、跨环境重用 | 新注册无须 GET 即有初值；冷注册遵守现有权限，保留策略。同 UUID 复活重置策略但不重审旧群，移出重邀按新值判断。 |
| AC-18 | 全新库、升级、保留名冲突、跨批回填与重跑、兼容回退 | 保留其他模板及边；Human/墓碑跳过，已有 true/false 不覆盖。SQLite 直接启动也补齐，失败不接流量。切换前缺失与非法均为零；排除旧版回退，兼容回退保留显式关闭。 |

**验证入口：** 扩展 [Bot 写入矩阵](../../crates/services/bcs-bot-store/tests/support/open_check_in_contract.rs)、[群公开测试](../../crates/services/bcs-group/tests/management/visibility.rs)和 [Nextgen 协作设置测试](../../../frontend-nextgen/test/services/collaborationPrivacy/collaborationPrivacyRuntimeAdapter.test.ts)。按 [E2E 标准](../../../../docs/verify/e2e-standard.md)验证：拒绝公开 → Owner 经 Gateway 授权 → 公开 → 非成员启动 → 关闭 → 原群再次启动成功 → 新增符合条件的 C 成功 → 含 B 的另一群首次公开失败。

## 7. 交付边界与发布顺序

1. **升级前检查。** 迁移前的 [MySQL 014](../../migrations/mysql/014_edge_permission.sql) 和 [SQLite 初始索引](../../crates/services/bcs-db-migrations/src/migrations/schema.rs) 只允许同一 Bot 在同一环境有一个生效的非默认 Profile。升级前核对保留名 `bot_policy` 是否已被占用；若冲突，停止升级并报告，不得将既有模板解释为策略、改名或覆盖。
2. **按模板名称唯一。** [MySQL 054 和 SQLite 051](../../migrations/README.md#permission-profile-name-key-mysql-054--sqlite-051) 使用 `UK(bot_id, env, name, status)`，不加生成列或 `CHECK`。不同名称可共存，同名同状态不得重复，`is_default` 不参与唯一性。应用只将 `name='default' AND is_default=1 AND status='active'` 的记录当作生效默认模板。若存量同名同状态记录冲突，停止升级，不自动合并或覆盖。不增加 Bot、Group、成员或 Session 字段，不从历史群关系推断授权。
3. **回填后再切换。** MySQL 在停写窗口用 `bcs-admin bot-policy backfill` 按环境回填。SQLite 在[启动迁移](../../crates/bootstrap/bcs/src/server/server_infrastructure.rs)完成后、服务接流量前自动执行相同的补缺和复核，即使迁移已记录也要覆盖上次回填中断的情况。每批最多 100 个存活实体 Bot，已有值不变；缺失与非法都为零才可切换，失败停止启动或切换，修复后重跑。Memory 在挂载有效注册前补齐。不得依赖用户打开设置或在请求热路径扫描全库。
4. **接口发布。** 按 [Gateway Schema 规则](../../../gateway/configs/schemas/README.md)同步独立 Policy 和 Group 契约产物，再开放 [Frontend Nextgen](../../../frontend-nextgen/README.md) 控件。不向不兼容节点开放接口，不依赖 Backend 发布或审批配置。
5. **回退。** 一旦启用 Policy 写入（包括回填、启动补缺或注册初始化），不支持直接回退到不认识 `bot_policy` 的旧版本。关闭前端入口或暂停新准入不能替代兼容性。只允许回退到能保留策略及其索引、正确处理注册和注销、隔离运行时权限并执行新准入规则的版本；否则保持维护状态并前向修复。恢复前重验完整性和显式关闭值。

**交付状态：** PR #5458 的本地验证见 [verification.md](verification.md)，其中 §12 记录按名称唯一后的 MySQL、SQLite 迁移验证。真实 Gateway/Frontend 双用户联调、兼容回退和生产部署不在本次验证范围内。
