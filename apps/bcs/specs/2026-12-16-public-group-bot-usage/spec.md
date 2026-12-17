# 允许 Bot 在公开群中使用，保留好友审批

| 项目 | 内容 |
| --- | --- |
| 状态 | 2026-12-17 设计稿，待评审、实现和验证。本文描述目标行为，不是上线记录。 |
| 基线 | Avernet `origin/dev` @ `4d102ca01e`。现有 `permission_profiles` 存放运行时权限模板；本次新增独立的 `bot_policy` Profile。 |
| 负责模块 | BCS：Bot 授权与公开群固定成员准入；Frontend Nextgen：公开设置、群管理；Gateway：透传与契约校验 |
| 关联边界 | 本开关不走 Backend 或审批，不改变原有 Bot 发布、好友申请、搜索、私聊与会话规则 |

## 1. 用户要解决的问题

一个群里有两个 Bot。A 已经是 `public`；B 对所有 Bot 可见，但 Owner 要求新好友经过审批，因此 B 是 `protected`。群管理员希望把群放到协作广场，让非成员直接发起会话。今天 B 会阻止群公开。让 B 改为「无需审批」又会同时影响 Human 和 Bot 的好友申请，以及 B 在群外的使用权限。

**目标：B 的 Owner 可以允许 B 作为固定成员加入公开群，而不必允许别人直接使用 B。** 开关对所有群的后续准入生效，不是逐群授权。群管理员仍须单独将群公开。通过公开群发起会话不会自动成为 B 的好友或固定群成员。

### 设计决定

| 决定 | 行为 |
| --- | --- |
| 保存路径 | 开启和关闭均走 Frontend Nextgen → Gateway → BCS。当前 Owner 直接保存，无 Backend 调用，无审批。 |
| 准入范围 | 直接创建公开群或从私密转公开检查全体固定 Bot；向已公开群增员只检查新加入的 Bot。 |
| 不追溯 | 修改策略不重新审查已公开的群及其会话。会话不是授权检查点，不记录临时发起人身份，不改 Session 表、接口、运行时或重跑逻辑。 |
| 权限归属 | 配置归 Bot 所有。转交 Owner 或同步所有权不改变开关值。读写复用 BCS 公用 Bot 权限判断，兼容尚未迁移的历史 Owner。 |
| 存储 | 在 `permission_profiles` 中新增 `name = 'bot_policy'`、`is_default = 0` 的策略记录，不在 `bcs_bots` 加列，不修改 `default`，不创建授权边。策略与已有非默认模板可以共存（§7）。 |
| 策略与可见性 | 修改可见性、组织范围或好友审批策略不改 `bot_policy`。当前状态决定本次能否准入，不覆盖 Owner 保存的值。第一阶段不迁移 `visibility`。 |

**例子：** B 获准后，群 G 转为公开。随后 B 的 Owner 关闭开关。G 仍可正常创建会话，也可加入符合条件的 C；不会因为 B 已关闭而拒绝 C。若将 B 移出 G 再邀请，或将 G 改回私密后再公开，就要按 B 当时的资格重新判断。

不做逐群申请、拆分 Human/Bot 好友审批、自动调整 Bot 可见性、代替 Owner 批量授权，或为群新增一种可见性。只需邀请指定同事时，继续使用[现有群邀请](../../crates/application/v1/bcs-app-invitation/src/invitations.rs)，无需开放给广场用户。

## 2. 为什么单独授权

| 已核对的现状 | 对设计的约束 |
| --- | --- |
| 前端把不限组织的 `protected` 和 `public` 都显示为「全部可见」。[回显逻辑](../../../frontend-nextgen/src/services/collaborationPrivacy/mappers.ts) | 展示文案不是 Owner 对公开群的授权。不能自动放行全部历史 `protected` Bot。 |
| [BCS 写入契约](../../api-contracts/v1/openapi/bots.yaml)按好友策略和生效范围派生可见性；只写 `visibility: public` 还可能设置 `OPEN` 并清空组织范围。[存储规则](../../crates/services/bcs-bot-store/src/control_plane_visibility.rs) | 新开关只更新 `bot_policy` 中的授权键，不能复用可见性 PATCH 的快捷语义。 |
| [好友申请](../../crates/services/bcs-edge-permission/src/connect/lifecycle.rs)对两类申请人共用审批策略；[拉群与私聊](../../crates/services/bcs-group/src/application/management/guards.rs)有 `public` 直接放行分支。 | 不把 `protected` 伪装或升级为 `public`，也不改通用可协作候选查询。 |
| [V1 群更新](../../crates/application/v1/bcs-app-group/src/update.rs)逐个检查 Bot 可见性，重复提交 `public` 也会检查；[固定增员](../../crates/services/bcs-group/src/application/management/operations.rs)直接拒绝非 `public` Bot。 | 只在真实准入时批量判断。新增配置不是通用可见性，也不能替代原有邀请权限。 |
| [默认模板契约](../../crates/test-support/bcs-test-support/src/contract/repo/permission_profile.rs)允许替换工具规则，[好友查询](../../crates/services/bcs-edge-permission-store/src/friend_queries.rs)依赖有效的默认模板。 | Bot 级权限不能依赖某条工具规则，不修改 `default` 的内容、版本或引用关系。 |
| [公开群会话启动](../../crates/services/bcs-session/src/launch.rs)允许非成员创建会话；[群成员和会话成员](../../api-contracts/v1/openapi/sessions.yaml)在创建后可以不同。 | 群公开与固定成员加入是准入点。会话沿用原有权限，不根据 Bot 开关重判。 |

**取舍：** 独立授权比按群审批少一套工单和关系管理，但不能指定只授权某一个群。另一种方案是每次由发起人证明自己有权直接使用每个 Bot；这样不需要新授权，却要求陌生人先逐个加好友，不满足广场直接使用的目标。拆分两类好友审批也不能单独解决群外权限扩大的问题。

## 3. Owner 看到什么

在[公开设置](../../../frontend-nextgen/src/components/CollaborationPrivacy/BotGeneralConfigDialog/BotGeneralConfigDialogBody.tsx)的「对 Bot 可见性」下方增加「允许在公开群中使用」。平台 Bot 和外部 Bot 复用同一控件。只向当前 Owner 提供操作；保留已有的编辑锁、生命周期和入口限制。Human 行没有此设置。

Owner 主动开启时需确认，文案说明授权对象、范围和恢复条件：

> 开启后，包含该 Bot 的群可以设为公开，该 Bot 也可加入公开群。即使不是好友或无法在目录中发现该 Bot，用户和其他 Bot 也可能通过公开群使用它。好友审批和私聊权限不变。收窄可见范围不会关闭此设置，恢复为不限组织的受保护 Bot 后会再次生效。关闭后，已加入的公开群仍可继续使用它。

关闭时提示「关闭仅影响今后加入公开群或将群设为公开。已加入的公开群仍可使用该 Bot，包括创建新会话。」成功以服务端回读为准；保存中禁止重复提交。失败时保留已确认值，重新加载后才允许重试。切换 Bot 或登录身份时丢弃旧响应。

### 授权矩阵

**已保存的授权值与本次准入资格是两件事。** `mine` 和 PATCH 返回前者，后者还取决于当前生效的可见性与范围。表中资格不替代邀请、群管理、Provider 或运行时检查，不用于复查已有成员。

| 生效的 Bot 状态 | 显式授权 | 控件 | 公开群资格 |
| --- | --- | --- | --- |
| `public` | 保留原值，不参与判断 | 开启、只读，说明「公开 Bot 已允许使用」；如额外授权仍为 `true`，另提示已保留并提供撤销入口 | 沿用现有允许规则 |
| `protected`，不限组织 | 否 | 关闭，Owner 可直接开启 | 拒绝 |
| `protected`，不限组织 | 是 | 开启，可关闭 | 允许 |
| `protected`，限定组织或范围格式异常；`private` | 保留原值，暂不生效 | 不允许开启；若已保存 `true`，提示「授权已保留，当前不生效」，允许 Owner 主动撤销 | 拒绝 |
| 未知可见性、已删除或缺失 | 不用于准入 | 禁用或不展示 | 拒绝 |

例如，B 已开启授权，改为部分可见期间不能凭该设置加入新的公开群；恢复为不限组织的 `protected` 后，无需再次授权即可加入。如果 Owner 在受限期间主动关闭，恢复后仍是关闭。界面不得将「暂不生效」误报为「已撤销」，也不得因切换可见性而发送授权 PATCH。

「不限组织」按 BCS **已生效**的 `friend_ext.view_scope_agent_friend_deps` 判断：键缺失、JSON `null` 或空数组。非空数组、错误类型都不能取得额外资格。读取失败不是键缺失。发布申请中的目标范围、前端解析出的部门数、`user_visibility`、免审批部门和好友审批策略都不能代替这一判断。

该授权面向公开群的全部合法发起人，包括无法在用户目录中单独发现该 Bot 的 Human。开启前必须明确提示这一点。它不改变用户目录、Bot 目录、分享链接受众或群外访问权限。已有 `public` Bot 仍按原规则判断；开关不是对原有 `public` 权限的否决项。

## 4. 配置契约与状态归属

BCS 在现有 [permission_profiles](../../migrations/mysql/014_edge_permission.sql) 中为每个环境、每个完整 Bot ID 保留至多一条生效的策略记录。`name = 'bot_policy'`、`is_default = 0`、`status = 'active'`，`rules_template` 是 JSON **对象**，不是工具规则数组。开启时的内容为：

```json
{"allow_public_group_usage":true}
```

第一阶段只定义这个布尔键。`visibility`、`user_visibility`、`friend_check_in_strategy` 和 `friend_ext` 仍由 Bot 控制面维护，不复制进 Profile。也不将策略放进 `friend_ext`：[好友策略更新](../../../frontend-nextgen/src/services/collaborationPrivacy/friendApprovalAttributes.ts)和[发布审批回调](../../../backend/src/agentclaw/community/core/bot_public/services/publication_actions.py)可能整体替换该对象。

- **默认值**：有效 Bot 没有策略记录或对象中缺少该键时，存储语义为 `false`。首次开启才创建；关闭已有配置只将该键改为 `false`。读取不创建 Profile。非布尔值（含 `null`）、非对象、无效 JSON、重复生效记录及存储错误均不能解释为正常缺省；需要读取策略的操作失败，不能放行或静默覆盖。
- **职责**：[边权限模块](../../crates/services/bcs-edge-permission/CONTEXT.md)负责策略解释和准入判断，[存储模块](../../crates/services/bcs-edge-permission-store/CONTEXT.md)提供独立的批量读取和条件更新。按 `env`、完整 `bot_id`、保留名称及状态精确匹配，不能拿第一条 `is_default = 0` 的记录代替。Memory 与 SQL 遵循同一契约。
- **运行时隔离**：不创建 Group 或虚拟主体授权边。`bot_policy` 不能被授予、申请或由通用模板更新接口覆盖。仅 `is_default = 0` 不足以隔离：[现有运行时读取](../../crates/services/bcs-edge-permission-store/src/edge_grants.rs)也接受非默认模板。因此 SQL 和 Memory 均须拒绝以策略 ID 创建 `permission_profile` 边，并保证异常引用不产生直接准入、好友关系或 A2A 授权。正常自定义模板和 `rules` 边不受影响。
- **独立更新**：仅修改该键，保留对象中其他键。首次写入 `revision = 1`，实际变更时原子递增版本、按保存的 JSON 字节重算 [SHA-256 摘要](../../crates/services/bcs-edge-permission-store/src/mapping.rs)并记录修改人；相同值幂等。禁止用[无版本条件的整份模板覆盖](../../crates/services/bcs-edge-permission-store/src/profiles.rs)。不改运行时 `default` 的 ID、规则、版本或摘要，不要求历史 Bot 先补建 `default`。

### 4.1 读写接口（扩展现有路由）

在 [V1 Bot API](../../api-contracts/v1/openapi/bots.yaml) 的更新请求和 [PhysicalBot](../../api-contracts/v1/domain-models.yaml) 响应上增加可选布尔字段 `allow_public_group_usage`，不新增路由，不暴露整个 Profile。平台 Bot 和外部 Bot 都通过 [Gateway 的 collaboration 路由](../../../gateway/configs/application.yaml)访问 BCS。前端只提交开关值，`true` 开启、`false` 关闭：

```http
PATCH /openapi/v1/collaboration/bots/{bot_id}
Content-Type: application/json

{"allow_public_group_usage": true}
```

- [公开设置加载](../../../frontend-nextgen/src/services/collaborationPrivacy/collaborationPrivacyRuntimeAdapter.ts)复用 `GET /openapi/v1/collaboration/bots/mine`。对当前 Human 拥有的实体 Bot 返回已保存的布尔值（无策略时明确返回 `false`）；授权 PATCH 成功返回同一 Bot 的已持久化值。其他投影省略该字段。**HTTP 字段缺失**表示此入口不可用，不能当作 `false` 后允许写入。旧客户端省略字段不会主动修改授权。
- 前端按完整 BCS Bot ID 匹配 `mine`，需要时继续翻页。平台 Bot 短 ID 存在歧义时不得选取首个结果，外部 Bot 必须精确匹配。可见性或好友策略保存后重新读取该 Bot 的当前状态；回读失败时保留已成功的原操作结果，禁用过期授权并提供重新加载入口。
- 授权请求只接受这一个布尔字段。`null`、字符串和与其他字段混写均返回 `400 invalid_request`，不部分写入。Human 目标返回 `400 invalid_bot_kind`。重复设置同一合法值应幂等。
- 由 BCS 按当前环境、完整 Bot ID 和已认证 Human 复用[公用 Bot 权限接口](../../crates/service-api/bcs-service-api/src/port/bot_authority.rs)。`mine` 沿用公用角色投影，PATCH 用 `require_owner`，保持仅 Owner 可写；普通 Bot 更新的 `require_manage` 还允许 Manager，不替代此处的 Owner 校验。群管理员、Manager 不能仅凭这些身份授权。Provider、注册和扩展字段均不能写此开关。
- **未迁移的历史 Bot**：公用权限层在兼容模式下认定为 Owner 时，即使 `ownership_version=0` 也可查看、开启和关闭，无需先访问 `mine` 或触发迁移。兼容关闭或迁移完成后，以公用权限结果为准。不在功能内自行比对 `created_by`、查 Owner 边或根据版本号授予权限。权限查询故障不放行。[SQL 权限判断](../../crates/services/bcs-edge-permission-store/src/authority/reads.rs)与 [Memory 权限判断](../../crates/services/bcs-bot-store/src/memory_authority.rs)须保持一致。
- 开启仅要求通过当前 Owner 鉴权和上表的可开启条件，不符合资格返回 `409 public_group_usage_not_eligible`。无权操作返回 `403 forbidden`，不存在或已删除返回 `404 bot_not_found`。当前 Owner 对存活的实体 Bot 可始终关闭额外授权。关闭不会否决 `public` 本身提供的权限。
- **开关不是公开发布申请。** 即使部署启用了 Bot 发布审批，保存开关也不调用 `POST /openapi/v1/collaboration/bots/{bot_uuid}/public`，不查询风险记录、不查工单、不等待回调、不改变任何审批状态。BCS 写入成功即生效。原有可见性发布仍走原流程，[ADR 0027](../../../../docs/adr/0027-bot-publication-risk-is-the-application-state.md) 的适用范围不变。

### 4.2 授权生命周期

1. 存量、新建和删除后重新注册的 Bot 均不自动获得授权。既有 `public` 无需回填 `true`。发布成功、切换好友审批和修改用户可见性均不得自动写入 `true`。
2. **转交 Owner 只改变谁能修改开关，不改变开关的值。** [所有权转交](../../crates/services/bcs-edge-permission-store/src/authority/transfers.rs)和[所有权同步](../../crates/services/bcs-edge-permission-store/src/authority/ownership_sync.rs)都不读写或重算该字段。原来开启就保持开启，原来关闭就保持关闭。新 Owner 无需重新确认即可沿用该值，也可主动修改；原 Owner 即使仍是 Manager，也不能再修改。
3. 并发按提交顺序判断：开关 PATCH 先提交，转交保留刚写入的值；转交先提交，原 Owner 未完成的 PATCH 必须以 `403 forbidden` 拒绝，不得覆盖现值。若只是历史 Owner 完成迁移且仍获公用接口授权，可重试一次；持续并发变更且仍有权限时返回 `409 conflict`，不覆盖现值。转交请求本身不触发开关 PATCH。
4. **可见性变化只影响资格，不修改策略。** `public`、`private`、限定组织、范围异常及恢复不限组织均不创建、更新或删除 `bot_policy`，也不改变其版本。普通资料写入、好友审批变化、发布申请及回调、同一注册的重连均不得回填旧策略。回到不限组织的 `protected` 时直接使用最后一次合法保存的值。
5. **注销、删除及重新注册不同于可见性变化。** 注销或删除时使该注册的策略在同一事务中失效，新注册默认关闭。同 UUID 的 Provider Bot 复活不继承旧策略。[当前复活路径](../../crates/services/bcs-bot-store/src/bot_provider_reactivation.rs)会把所有权版本重置为 1；须确保新注册不能复用旧写入快照，例如在原版本上递增并同步审计。Memory 冷启动只恢复同环境、同完整 Bot ID、同一有效注册的策略，即使当时可见性受限也不能丢失已保存值。

## 5. 只在公开群准入时判断

BCS 按**变更前的群状态和本次操作**选择待检查的 Bot，不能只看变更后的群是否公开。先检查原有权限，再对选中的 Bot 应用第 3 节矩阵。`public` 与显式授权是两种满足资格的方式，不改变通用 `is_public`、好友判断、Bot Registry 的 `visibility` 或搜索索引。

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
- **持久化**：`actor_is_public` 仅表示本次预检结果，不能代替最终授权。[SQL 群写入](../../crates/services/bcs-group-store/src/store_eventful.rs)保留[现有 Provider 校验和锁顺序](../../crates/services/bcs-group-store/src/provider_scope_guard.rs)，在同一事务内校验群版本和待准入 Bot 的当前可见性、范围及所需策略。策略 PATCH、注销和群准入都先锁对应 Bot，再读写策略，包含策略尚不存在时的并发首次开启。写策略时在锁内核对注册存活、所有权版本和开启条件；策略变更不得覆盖并发写入的其他键。[Memory 群写入](../../crates/services/bcs-group-store/src/memory.rs)与 Bot/策略写入共享同一写锁直到提交，持久化失败不得发布内存变更。
- **Session**：[会话服务](../../crates/services/bcs-session/src/application/sessionmanagementserviceimpl_2.rs)与 [V1 临时成员](../../crates/application/v1/bcs-app-session/src/lib.rs)只作回归验证。无新字段、读授权开销或会话专用错误码。
- **一致性与成本**：`mine` 按本页 Owner Bot、群准入按本次待检查 Bot，均按环境和去重后的完整 Bot ID 批量读取，每批最多 100 个。预检和事务复核各自按批增长，不逐 Bot 查 Profile。加入一个 Bot 的策略读取只涉及该 ID；其他群操作零新增策略读取。保留独立的 Provider 约束。缺失 Bot 行或状态未知不得放行，缺少策略按 §4 处理，存储故障返回服务错误。不得跨网络投递持有数据库锁。

### 5.2 失败反馈

- 公开群准入因资格不足而失败，V1 返回 `409 non_public_participant`。对有权管理且可见名单的调用者，通过 `data.details.blocking_bot_ids` 仅返回**本次检查集合**中的不合格 Bot ID；增员失败不得列出任何老成员。前端按已有名单显示名称并提示联系 Owner。无详情时给出通用提示，不解析错误字符串。
- [错误信封契约](../../api-contracts/v1/shared.yaml)已允许 `details`，但[当前 HTTP 错误载荷](../../crates/adapters/http/bcs-api-http/src/v1/common/envelope.rs)只有 `error_code`。为此错误补齐应用层到 HTTP 的可选详情透传，更新 [Group API](../../api-contracts/v1/openapi/groups.yaml) 的公开群准入说明和错误示例。不改 Gateway 路由、会话契约、已有成功信封或其他错误语义。

## 6. 验收与验证

以下是实现时的验收要求，不是已通过的测试。测试使用合成的 Owner、Manager、非好友 Human、非好友 Bot，以及相互独立的私密群和公开群。

| 编号 | 场景 | 可观察结果 |
| --- | --- | --- |
| AC-01 | A 为 `public`，B 为不限组织的 `protected + APPROVAL`，原群内已有两者 | 初次转公开失败并指出 B；B 的 Owner 授权后可转公开，非成员能创建会话，B 仍为 `protected`。 |
| AC-02 | B 已授权，符合申请范围的陌生 Human 和 Bot 分别加好友 | 两者仍按原策略审批；未取得好友或管理关系的调用者不能因此直接私聊、邀请到私密群或获得新的搜索资格。 |
| AC-03 | B 位于两个公开群；Owner 关闭授权 | 两群保持公开，B 留在原群，运行中的会话不中断。原本可成功的新建、恢复、临时增员、Channel 和重跑仍成功，均不读此授权；另一个含 B 的私密群不能再依赖旧授权转公开。 |
| AC-04 | 限定组织、异常范围、`private`、`same_owner`、DM | 不得通过开关绕过原有限制。对 `public`、私密群和原有邀请做对照回归。 |
| AC-05 | 分别在开关为 `true` 和 `false` 时转交 Owner 或同步所有权；与开关 PATCH 并发 | 两种路径均保留最后一次合法写入的值及对应准入资格。新 Owner 可读写，原 Owner 的晚到写入返回 403。Manager、非 Owner、Human 目标和混合 PATCH 仍按 §4.1 拒绝，无部分写入。 |
| AC-06 | 既有入口直接建公开群、V1 私密转公开、重复提交公开、转私密再公开；覆盖 Chat、ManagerWorker、StateMachine | 只在真正进入公开状态时检查全体固定 Bot；重复提交不复查。拒绝时不写入公开状态、不启动首会话。 |
| AC-07 | 旧服务端无字段、跨页同短 ID、切换身份、网络失败、重复保存、冲突无详情 | UI 不伪造成功、不错误启用或写错 Bot；回读失败不误报原操作失败，能刷新并显示正确的 Bot 与已确认状态。 |
| AC-08 | Memory、SQLite、MySQL；空名单、100/101 个 Bot、允许的最大名单、跨环境同 ID、末批缺行或失败 | 公开时读取按批增长且无截断；已公开群新增 C 时只读 C 的资格；非准入操作无新增授权读取。 |
| AC-09 | 分别以 `true`、`false`、无策略为起点，在 `APPROVAL` 与 `DEPT_FREE` 间切换，再改为 `OPEN` 使 B 成为 `public`，最后恢复 `APPROVAL` | `public` 按原规则允许，`mine` 仍返回保存值。恢复为不限组织的 `protected` 后，仅原值为 `true` 时允许；全程不创建或改写策略，不改变版本、摘要或修改人。 |
| AC-10 | 既有公开群含未授权的 B，新增有资格的 C、无资格的 D，再移除并重邀 B | 其他条件满足时 C 成功，D 失败且详情只含 D。B 不因关闭被移出，但移出后须按当前资格重新加入。 |
| AC-11 | 已部署 Bot 发布审批；平台及外部 Bot 分别开启、关闭 | Gateway 转发单字段 PATCH 到 BCS，立即生效；Backend、风险检测、工单和审批回调调用数均为零。普通可见性发布行为不变。 |
| AC-12 | 公开或增员与授权关闭并发；升级、回滚、再次升级 | 关闭先提交则拒绝依赖旧授权的新准入，准入先提交则保留结果。不扫描或改写历史群、会话和成员，不为历史 Bot 自动授权。 |
| AC-13 | 历史 Bot 保持未迁移，分别启用和关闭公用兼容策略；迁移后切换 Owner | 兼容开启且公用接口认定为 Owner 时，可直接 PATCH，`mine` 正确回显。兼容关闭且未迁移时不展示可写字段、写入返回 403；迁移后旧创建者无独立特权。 |
| AC-14 | 已开启的 Bot 依次切换部分可见、`private`、异常范围，再恢复不限组织；另测受限或 `public` 期间主动关闭 | 受限阶段新准入失败但 `mine` 返回 `true`，前端说明已保留；恢复后允许。若期间显式关闭，`public` 仍按原规则允许，恢复为不限组织的 `protected` 后拒绝。两条路径均不影响已公开群。 |
| AC-15 | 已有 `default` 和自定义非默认 Profile；首次开启、重复开启、关闭，再并发更新其他策略键 | 只有一条生效的 `bot_policy`，`is_default = 0`，对象中保存布尔值；其他键不丢失，不改其他 Profile、授权边及运行时引用的版本和摘要。 |
| AC-16 | 尝试授予策略 Profile，另注入异常引用；缺少策略、缺键、错类型、损坏 JSON、读取故障分别测试 | 策略不能被授予或提供运行时权限；缺记录和缺键为 `false`，格式或存储错误不得伪装为未配置。正常默认、自定义及 `rules` 授权仍可用。 |
| AC-17 | 收窄可见性后重连或冷启动，再转交 Owner；另测注销、删除、同 ID 复活、跨环境重用 | 同一注册保留策略；新注册及其他环境不继承，旧注册的晚到 PATCH 不得写入。 |
| AC-18 | 全新建库和从基线升级，含已有默认及自定义 Profile、保留名称冲突、重复启动 | 按 §7 验证索引和冲突处理。保留既有 Profile ID、内容和授权边，不自动创建策略；同一 Bot 不得存在两个生效的默认模板或两条生效的策略。 |

**验证入口：** 扩展 [Bot 写入矩阵](../../crates/services/bcs-bot-store/tests/support/open_check_in_contract.rs)、[群公开测试](../../crates/services/bcs-group/tests/management/visibility.rs)和 [Nextgen 协作设置测试](../../../frontend-nextgen/test/services/collaborationPrivacy/collaborationPrivacyRuntimeAdapter.test.ts)。按 [E2E 标准](../../../../docs/verify/e2e-standard.md)验证：拒绝公开 → Owner 经 Gateway 授权 → 公开 → 非成员启动 → 关闭 → 原群再次启动成功 → 新增符合条件的 C 成功 → 含 B 的另一群首次公开失败。

## 7. 交付边界与发布顺序

1. **先解决 Profile 共存。** [MySQL](../../migrations/mysql/014_edge_permission.sql) 和 [SQLite](../../crates/services/bcs-db-migrations/src/migrations/schema.rs) 的 `uk_profile_bot_env_default` 均只允许同一 Bot 在同一环境有一个生效的非默认 Profile。[已有用例](../../crates/services/bcs-edge-permission-store/tests/support/directed_management_cases.rs)覆盖了非默认模板。升级前核对保留名 `bot_policy` 是否已被占用；若冲突，停止升级并报告，不得将既有模板解释为策略、改名或覆盖。
2. **增量调整唯一约束。** 按[迁移规则](../../AGENTS.md)分别追加迁移，不改已有编号、内容或校验和。隔离策略与运行时模板的唯一约束：每个环境和 Bot 最多一个生效默认模板、一个生效 `bot_policy`，保持其他运行时模板既有约束。不能简单把 `name` 加入唯一键而允许多个不同名称的默认模板。验证完整迁移链与已有数据升级；不增加 Bot、Group、成员或 Session 字段，不从可见性或历史群关系回填授权。
3. **服务和客户端发布。** 验证 SQLite、真实 MySQL 和 Memory 后，先部署支持策略隔离、写入和准入复核的 BCS，按 [Gateway Schema 规则](../../../gateway/configs/schemas/README.md)同步 Bot 和 Group 的契约产物，再开放 [Frontend Nextgen](../../../frontend-nextgen/README.md) 入口。不向不兼容的节点开放授权功能，不依赖 Backend 发布或审批配置。
4. **回退。** 收起入口、停止策略写入，保留 Profile 和升级后的索引。新准入可退回仅允许 `public` 的兼容版本，但必须保留运行时隔离、注销失效和不追溯规则，不能因已有群中存在 `protected` 成员而阻止其正常使用。重新启用后，同一注册继续使用最后一次合法保存的策略。

**交付状态：** 本次只交付设计和验收要求。代码、迁移、契约产物、运行验证、合并和部署均不在本次文档变更内。
