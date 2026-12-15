# 源码与数据核查依据

## 1. 证据边界

- 源码基线：`98cc1a44684a5047c1a2879a0f02f4d2d6f30a5e`。
- 该基线用于本轮已完成的静态链路核查，不证明线上实例运行此版本。
- 数据库目标已更正为 `agentclawdb.bcs_bots`。上一轮误用 `teamclawdb` 的统计不作为本 spec 的数据依据。
- 正确库的只读核查时间为 2026-12-15 21:40—21:41（Asia/Shanghai）；近期口径为 2026-12-08 00:00:00 起至查询时刻，且 actor_kind=bot、is_deleted=0，PRE/PROD 分开。
- 实库存在空字符串和 JSON null 简介，包括有 Provider 绑定的 Gateway Bot，不能假定回刷对象都有非空 description 来源。
- bot_info 有对象文本、JSON 字符串包裹对象文本两种真实形态；不能用直接 JSON_EXTRACT 结果缺失就认定没有简介。
- 查询原文、聚合结果、样本主键、traceId 及内部部署地址保留于本次会话的本地证据附件，不复制进公共源码。未查询凭证字段，未写数据库。
- 本轮仅生成文档，没有实现、运行回刷、调用 Fuse、验证部署版本或执行代码测试。

## 2. 已核实源码链路

### Backend 发的是 summary

- [BcnService](../../../apps/backend/src/agentclaw/community/core/bot_management/services/bcn_service.py)：onboard_bot 将 summary 写入 `/admin/bots/onboard` payload；register_provider_bot 将 summary 写入 `/providers/{provider_id}/bots` payload。
- [BotService](../../../apps/backend/src/agentclaw/community/core/bot_management/services/bot_service.py)：`_sync_bot_to_bcn` 从 bot_desc 选择最终简介，传入 summary；注册封装同样传 summary。
- [BCS onboard DTO](../../../apps/bcs/crates/contracts/bcs-protocol/src/http/onboard.rs) 和 [Provider DTO](../../../apps/bcs/crates/contracts/bcs-protocol/src/http/provider.rs) 都定义 summary；本需求不是新增 description 请求字段。

### BCS tenant 不再拼接

- [Backend bcn_identity](../../../apps/backend/src/agentclaw/community/core/bot_management/bcn_identity.py)：默认／历史 Bot 的 owner 后缀、稳定 entity 后缀及保留的 provider reference 有不同分支，不能统一以当前工号重建。
- [BCS onboard adapter](../../../apps/bcs/crates/adapters/http/bcs-http/src/routes/onboard.rs)：`AdminBotOnboardCommand.bot_uuid = req.bot_id`。
- [Provider registration adapter](../../../apps/bcs/crates/adapters/http/bcs-http/src/routes/providers/registration.rs)：allowlisted Provider 可以以 provider_bot_ref 作为 bot_uuid；不能将该规则推广为任意 Provider。

### 普通资料写入与 Card 管理并非同一路径

- [Bot store / BotInfo](../../../apps/bcs/crates/services/bcs-bot-store/src/lib.rs)：简介字段为 summary；已有 MySQL JSON helper 注释区分对象文本与历史字符串包裹对象。
- [Registry storage](../../../apps/bcs/crates/services/bcs-bot-store/src/persistent_repo/registry_storage.rs)：普通 capabilities 写入 bot_info.summary 等业务键。
- [Profile storage](../../../apps/bcs/crates/services/bcs-bot-store/src/persistent_repo/profile.rs)：已有 Card 时 name 的保护分支需要纳入本次正常资料更新设计；不能把调用返回成功当作 name 一定更新。
- [A2A store](../../../apps/bcs/crates/services/bcs-bot-store/src/a2a.rs)：全量提交有 name/bot_info/labels 等多字段副作用；rewrite_card_document 虽更窄，仍修改 agent_card_revision 与 gmt_modified。
- [A2A core](../../../apps/bcs/crates/services/bcs-bot/src/core/a2a_bot.rs)：使用 revision CAS、Provider binding 检查、接口 normalization 和提交后通知。Gateway 限制不能在新逻辑中被无意扩张或规避。

### 空 description 的两个已确认拦截点

- [管理校验](../../../apps/bcs/crates/contracts/bcs-domain/src/a2a_management.rs)：`validate_management_card` 对 description 调用非空字符串校验。
- [共享投影](../../../apps/bcs/crates/service-api/bcs-service-api/src/types/a2a_card_projection.rs)：存在的 description 也经 nonempty_string 校验，存储和 Fusion 都有消费者。
- 因而“新接口能落库”不够，必须覆盖投影及异步发布，否则会把错误延后到 worker。

### labels 和 Fuse 既有能力

- [CatalogLabels](../../../apps/bcs/crates/service-api/bcs-service-api/src/types/catalog_labels.rs)：SQL NULL 已可转为空 map；JSON null／非法非空内容与 SQL NULL 不等价。
- [Card sync](../../../apps/bcs/crates/services/bcs-fusion/src/core/card_sync.rs)：队列重读当前 Bot 和 Card；有 Card 完整发布，无 Card 基础投影；按当前资格决定 PUT/DELETE；既有重试不是 durable outbox。
- [Control-plane core](../../../apps/bcs/crates/services/bcs-bot/src/core/bot_control_plane_core.rs)：状态提交与目录通知应保留，不因新增支持开关而跳过。
- [Fuse client](../../../apps/bcs/crates/external-clients/bcs-fuse-client/src/cards.rs)：v2 Card PUT／DELETE 客户端已存在，本次不新造 HTTP 协议。
- [Fuse config](../../../apps/bcs/crates/service-api/bcs-config-api/src/bcsfuse.rs)：分析基线仍包含 V1 默认，不能把“部署选 v2”描述成源码已 v2-only。
- [Catalog wiring](../../../apps/bcs/crates/bootstrap/bcs/src/server/catalog_wiring.rs)、[lifecycle wiring](../../../apps/bcs/crates/bootstrap/bcs/src/server/lifecycle_wiring.rs)、[HTTP adapter](../../../apps/bcs/crates/bootstrap/bcs/src/http_adapter.rs)：版本装配和旧路径都属于审计范围。

## 3. 不从证据推导的结论

- 有 Provider、Gateway 模式、非空简介或已有 Card，不证明引擎支持本需求的 A2A RPC。
- SQL 表中 Card 存在不证明 Fuse 已同步，也不证明 A2A 已可调用。
- 最近修改时间不一定代表最近人工修改了简介；它可能来自其他业务更新。
- PRE 的数据／配置／验证不代表 PROD 的版本或状态。
- 非空 Card.description 与 null bot_info.summary 并存，不能据此自动选择“修复”哪个字段；回刷不获准写其他业务字段。
- JSON 读取兼容不是数据清洗授权。用户后续已确认允许 revision 自增／自动时间戳，且不依赖旧 Card 内容、每次直接生成覆盖；该决策来自明确需求，不是从存储数据推导。

## 4. 被排除的实现方案

| 方案 | 排除原因 |
| --- | --- |
| Backend 拼完整 Card 并直连 Fuse | Card 构造和发布责任归 BCS，造成双实现 |
| 再次给 bot_uuid 追加 owner 工号 | 标识已完整，稳定 entity／原绑定后缀可能被破坏 |
| 解包历史 bot_info 后 UPDATE 为对象文本 | 用户明确要求只兼容、不重写 |
| 为 NULL labels SET '{}' | 用户要求不写该列；已有读取兼容足够 |
| 只放开 REST description 校验 | 共享投影仍会拒绝，异步 Fuse 发布失败 |
| 复用全量 Card update 完成回刷 | 会修改 name/bot_info/labels 等禁止字段 |
| true 走 v2、false 走 v1 | 用户明确选择部署级 v2-only |
| 回刷返回等待 Fuse 发布／索引确认 | 超出仅返回 DB 结果的边界 |
| 全表自动回刷／多副本锁／通用任务平台 | 超出指定列表、串行节流的已确认范围 |
| 不增 revision 就直接 UPDATE Card | 未解决与现有 CAS writer 的并发协作，不能默认安全 |

## 5. 本轮接口／宿主澄清

- Backend 的生产源码中常规创建／资料更新调用集中在 BcnService；详见 spec §4.1 清单。`switch_bot` 由 [BotPublishService](../../../apps/backend/src/agentclaw/community/core/service_bot/services/bot_publish_service.py) 的个人转服务流程调用，传入 name／summary，不能因方法名是 switch 就忽略其补注册分支。
- [Bot onboarding application](../../../apps/bcs/crates/services/bcs-bot/src/application/onboarding.rs) 的 admin_onboard_bot 实际是 existing-only；不存在返回 onboarded=false。Backend 的旧注释不代表服务端会新建行。
- [Bot application](../../../apps/bcs/crates/services/bcs-bot/src/application/bot.rs) 的 ensure_provider_switch_bot_onboarded 对已入网直接返回，否则用 name／summary 注册；用户已明确本次不扩展该路径及补注册分支，决议见 D4；保持现有行为。
- [AgentCard V1 router](../../../apps/bcs/crates/adapters/http/bcs-api-http/src/v1/a2a/mod.rs)、[transport](../../../apps/bcs/crates/adapters/http/bcs-api-http/src/v1/a2a/transport.rs) 和 [envelope](../../../apps/bcs/crates/adapters/http/bcs-api-http/src/v1/common/envelope.rs) 定义新批次应复用的协议边界。
- [Provider admin authentication](../../../apps/bcs/crates/services/bcs-bot/src/core/provider_core/management.rs) 根据 provider_admin credential 查询 Provider，不以 Provider auth_mode=StaticBearer 作为认证条件；禁用 Provider 需管理用例显式检查。
- [A2A management](../../../apps/bcs/crates/application/bcs-app-a2a-bot/src/management.rs) 的 public_register 另有 StaticBearer／owner 准入；public_record_by_id 先读 Card；authenticated_public_provider 还要求 slug。它们不能未经拆分用于历史回刷。
- 内部宿主已静态核查：内部 binary 调用公共 run_with_resolved_config_and_extensions；公共 server_run 挂载 V1 router 和 A2aApiService；a2a_wiring 使用 DbA2aBotStore 并接入 CatalogChangePort。不是另建 SOFA RPC 的场景。内部版本、绝对证据路径和线上未验证项见本地附件；不要依据旧宿主 spec 中已经不存在的 wrapper 名推导当前实现。
- 用户本轮明确 Backend 另会话实施、回刷归 AgentCard 管理链路；此事实替代初稿中的 Backend 实施任务与 Provider Bot 回刷路由。

- 后续用户明确：Provider 注册请求提供 agent_card／agent_card_url 时忽略 is_support_a2a，显式来源优先，不主动生成模板。spec §4.2／D5 与验收矩阵已更新；此前拒绝组合请求的建议作废。这是需求决策，不代表已实现。
