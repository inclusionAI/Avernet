# AgentCard 注册时自动加入 BCS 自身的 A2A 地址

- 状态：提案，待评审；未实施。
- 日期：2026-12-10。
- 归属：`apps/bcs`。涉及 `bcs-domain`、`bcs-service-api`、`bcs-bot`、`bcs-bot-store`、`bcs-app-a2a-bot`、`bcs-fusion`、`bcs-http` 和 `bootstrap/bcs`；
  需要独立组装 A2A Core 的宿主同步注入（见 §9）。
- 源码基线：Avernet `16646529`（下文行号均指该基线）。
- 相关记录：[AgentCard → Fuse 同步](../2026-11-13-agentcard-fuse-sync/spec.md)、
  [Gateway 入站 A2A](../2026-11-17-gateway-a2a-inbound/spec.md)、[BCSFuse 目录契约](../../docs/bcsfuse-catalog.md)。
  本提案不替代任何 ADR。

## 1. 背景和问题

BCS 的分布式 Gateway 可以作为统一的 A2A Server 对外提供服务：`POST /a2a/agents/{target}` 中的 `target` 是 BCS 的
`bot_id`，由 [`RegisteredAgentResolver`](../../crates/bootstrap/bcs/src/dist_agent_registry.rs) 解析到业务注册的 A2A 地址。

业务注册 AgentCard 时，`supportedInterfaces` 里只有业务自己的地址。业务方查询 AgentCard 一般经过 BCSFuse，
因此对外发布的 Card 里没有 BCS 的地址，调用方无法经由 BCS 调用。

BCS 会部署在不同的应用里，每个应用、每个环境对外的 BCS A2A 地址都不同，所以这个地址必须来自配置。

## 2. 目标与非目标

目标：

1. 注册、更新、刷新 AgentCard 时，BCS 按当前环境的配置，把自己的 A2A 接口自动写进 `agent_card.supportedInterfaces`。
2. BCS 自己的读接口与 BCSFuse 返回同一份 Card，不出现两边数据不一致。
3. BCS 地址只对外发布，不参与 BCS 自己往业务投递时的路由，避免请求转回 BCS 自己。
4. 地址按应用、按环境配置；以后 Gateway 支持 gRPC 等其他协议时，只需改配置。
5. 提供可重复执行、可断点续跑的存量处理，用于首次启用、改地址和关闭功能。

非目标：

- 不新增 `published_agent_card` 之类的发布视图列。AgentCard 的版本化以及草稿 / 预发 / 正式等多版本管理留给后续单独设计（§12）。
- 不在读接口上做运行时投影；BCS 读接口和 BCSFuse 都直接返回库里的 `agent_card`。
- 不改 Gateway 自身的 `/.well-known/agent-card.json`，也不改 Gateway 路由。
- 不处理 Group Card（`local://groups/...` 模板）。
- 不按 Provider 或按 Bot 配置不同地址。

## 3. 已确定的决策

| 编号 | 决策 | 理由 |
| --- | --- | --- |
| D1 | BCS 地址写入 `bcs_bots.agent_card`，不另加列 | 所有读取方（BCS 接口、BCSFuse 同步、宿主实例、直接查库）读到同一份数据。 |
| D2 | 判断"哪些接口是 BCS 加的"只比较 `url` 值是否等于配置里的值，不解析 URL 路径 | 不绑定 `/a2a/agents/` 路径；gRPC 等共享地址也适用。 |
| D3 | 按环境使用不同的配置文件（`bcs-config-{env}.toml`），不在一份配置里按环境分节 | 复用现有配置加载器，见 [`config_loader.rs`](../../crates/bootstrap/bcs/src/config_loader.rs)。 |
| D4 | BCS 接口固定放在 `supportedInterfaces` 最前面，不提供 `mode` 配置 | A2A 1.0 的接口列表是有序的，第一项为首选，调用方默认经由 BCS。以后需要时再加配置项，只加不改。 |
| D5 | BCSFuse 原样同步库里的 `supportedInterfaces` | 不在同步时再加工，保证 BCS 与 BCSFuse 一致。 |
| D6 | BCS 地址在 BCS 自己的路由选择和可用性判断中一律跳过 | 业务地址始终是投递目标，防止请求转回 BCS 自己。 |
| D7 | 讨论中的 `previous_urls` 更名为 `recognized_urls` | 它除了容纳旧地址，也用来预先声明即将启用的新地址（§8.2），旧名不准确。 |

## 4. 对外效果

业务注册的 Card：

```json
"supportedInterfaces": [
  {"url": "https://biz.example.com/a2a", "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0"}
]
```

在配置了 BCS 接口的环境中，入库后以及 BCS 读接口和 BCSFuse 返回的 Card：

```json
"supportedInterfaces": [
  {"url": "https://bcs.example.com/bcs/a2a/agents/bot-123", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"},
  {"url": "https://biz.example.com/a2a", "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0"}
]
```

Card 的其他字段保持业务提交的原样。

## 5. 配置

### 5.1 形态

新增根配置字段 `a2a_publication`（`#[serde(default, deny_unknown_fields)]`），只写在各环境的配置文件里。

`bcs-config-prod.toml`：

```toml
[a2a_publication]
# 视为 BCS 地址、只剥离不添加的 URL：旧地址，或即将启用的新地址（§8.2）
recognized_urls = []

[[a2a_publication.interfaces]]
url = "https://bcs.example.com/bcs/a2a/agents/{bot_id}"
protocol_binding = "JSONRPC"
protocol_version = "1.0"

# Gateway 将来支持 gRPC 时，只需增加一条：
# [[a2a_publication.interfaces]]
# url = "https://bcs-grpc.example.com:443"
# protocol_binding = "GRPC"
# protocol_version = "1.0"
# tenant = "{bot_id}"
```

`bcs-config-pre.toml` 结构相同，填写预发环境自己的地址。

| 配置状态 | 行为 |
| --- | --- |
| 没有 `[a2a_publication]` 一节，或两项都为空 | 功能关闭：不添加，不剥离，路由不跳过任何地址。 |
| 只有 `recognized_urls` | 只剥离、只在路由中跳过，不添加。用于预先声明地址或关闭功能。 |
| 有 `interfaces` | 剥离已识别的地址，并按配置顺序把 `interfaces` 加到最前面。 |

### 5.2 与多文件合并的关系

加载器先读 `bcs-config.toml`，再叠加 `bcs-config-{env}.toml`。合并时对象按字段逐层合并，数组整体替换（`config_loader.rs` 中的 `deep_merge`）。

**规定：`a2a_publication` 只写在环境文件里，不写进基础配置。** 否则环境文件只写了 `interfaces` 时，会把基础配置里的 `recognized_urls` 继承下来，等于拿别的环境的地址去剥离和跳过。现有的 `${VAR}` 展开仍然可用。

### 5.3 启动时校验（不通过就拒绝启动）

- 占位符只支持 `{bot_id}`：在 `url` 中最多出现一次，且只能出现在路径部分；在 `tenant` 中最多出现一次。
  出现其他 `{...}` 写法即报错。`recognized_urls` 遵守同样的规则。
- `protocol_binding` 只允许 `JSONRPC`、`HTTP+JSON`、`GRPC`；`protocol_version` 只允许 `1.0`。
  路由只会选用 1.0 版本的接口（[`a2a.rs`](../../crates/contracts/bcs-domain/src/a2a.rs) 中的 `select_a2a_interface`）。
- 每条接口用示例 bot_id 展开后，必须通过注册时同一套接口校验
  （[`a2a_management.rs`](../../crates/contracts/bcs-domain/src/a2a_management.rs) 中的 `validate_management_card` 对接口的检查）。
  此外不允许带查询参数（query）。
- 同一份配置里，规范化后的 URL 不能重复，`interfaces` 中的 URL 不能同时出现在 `recognized_urls` 里。
- 上限：`interfaces` 最多 8 条，`recognized_urls` 最多 16 条，单个 URL 最长 1024 字节。

## 6. 规则（纯函数）

新增 `bcs-domain::a2a_publication`，经 `bcs_service_api::types::a2a_bot` 导出。函数内部不读环境变量，不做网络访问。

```rust
pub struct A2aPublicationPolicy { /* 校验后的 interfaces 与 recognized_urls */ }

impl A2aPublicationPolicy {
    pub fn disabled() -> Self;
    pub fn new(interfaces: Vec<PublishedInterface>, recognized_urls: Vec<String>) -> Result<Self, String>;
    /// 展开后的 url 是否等于本配置中的某个值（interfaces 或 recognized_urls）
    pub fn is_bcs_url(&self, bot_id: &str, url: &str) -> bool;
    /// 剥离已识别的接口，再把 interfaces 按配置顺序加到最前面；不修改其他字段
    pub fn normalize(&self, bot_id: &str, card: &Value) -> Result<Value, ManagementError>;
}
```

**展开规则**

- `url` 中的 `{bot_id}` 按单个路径段做百分号编码，与 Group Card 模板的 `path_segment` 规则一致：
  只保留字母、数字以及 `-`、`_`、`~`，其他字符（包括 `.`）都编码。
- `tenant` 中的 `{bot_id}` 原样替换。

**识别规则（D2）**

- 只比较 `url` 值，不比较 binding 或 tenant，也不解析路径的含义。
- 比较前双方都先规范化：协议和域名转小写，去掉默认端口，去掉路径末尾的 `/`，百分号编码统一转大写。无法解析的 URL 一律视为业务地址。
- 不带占位符的共享地址（例如 gRPC）：凡是 `url` 等于它的接口都视为 BCS 的，不管 `tenant` 是什么。
- 同一个 BCS 上其他 bot 的地址，以及其他应用的 BCS 地址，都视为业务地址，不剥离。

**`normalize` 的步骤**

1. 读取 `supportedInterfaces`。它缺失或不是数组时返回 `InvalidCard`；注册校验已经保证它是非空数组。
2. 删除 `is_bcs_url` 为真的项。
3. 如果配置了 `interfaces` 而剩下的项为空，返回 `InvalidCard`，字段 `agent_card.supportedInterfaces`，原因 `BUSINESS_INTERFACE_REQUIRED`。
4. 按配置顺序，把展开后的 `interfaces` 插到最前面。
5. 功能关闭时（两项都为空）原样返回。

**性质**：`normalize(normalize(x)) == normalize(x)`，即重复执行结果不变；业务把读到的 Card 原样提交回来，入库结果也不变。

## 7. 写入、读取和路由

### 7.1 写入：在 Core 的提交点统一调用 `normalize`

同一个 `Arc<A2aPublicationPolicy>` 通过 `with_a2a_publication(...)` 注入，注入方式和 `with_catalog_changes` 一致：

| 提交点 | 位置 | 改动 |
| --- | --- | --- |
| 注册 | [`a2a_provider_registration.rs`](../../crates/services/bcs-bot/src/core/a2a_provider_registration.rs)：`:100` 已生成 `bot_uuid`，`:116` 构造记录 | 构造记录前，用 `bot_uuid` 对 Card 调用 `normalize`。 |
| `replace_card` | [`a2a_bot.rs`](../../crates/services/bcs-bot/src/core/a2a_bot.rs) `:70` | 调用 repo 之前对 `record.agent_card` 调用 `normalize`。 |
| `commit_card_with_metadata` | `a2a_bot.rs:86` | 同上。 |
| `commit_card` | `a2a_bot.rs:95` | 同上。 |

注册、更新、刷新、`configure`，包括 V1、旧版 REST 和 Provider 注册入口，最终都经过这四个提交点。存储层（[`bcs-bot-store/src/a2a.rs`](../../crates/services/bcs-bot-store/src/a2a.rs)）不改，它写入的就是 Core 交给它的 Card。

`A2aBotCoreService` 新增 `normalize_card(bot_uuid, card)`，默认实现原样返回。应用层通过它拿到与 Core 一致的规范化结果，不需要再单独注入一次策略。

### 7.2 刷新时的变化判断

[`bcs-app-a2a-bot/src/lib.rs`](../../crates/application/bcs-app-a2a-bot/src/lib.rs) `:62` 的判断从
`current.agent_card == card.raw` 改为 `current.agent_card == core.normalize_card(bot_uuid, card.raw)?`。

- 业务 URL 上的 Card 没变时，不写库，也不推送 BCSFuse。
- 改地址后，URL 注册的 Card 会在下一轮后台刷新（约 5 分钟）时自动换成新地址。
- `normalize` 返回错误时按刷新失败处理，保留上一次的快照。这与现有失败语义一致。

[`v1/error_message.rs`](../../crates/application/bcs-app-a2a-bot/src/v1/error_message.rs) 的原因码白名单要加入 `BUSINESS_INTERFACE_REQUIRED`，让调用方能看到可读的错误说明。

### 7.3 读取

BCS 读接口一律不做加工，直接返回库里的 `agent_card`：V1 / 旧版管理接口的 `view()`、`/bots/{id}/agent-card`、Bot 详情、搜索和发现。

[`bot_agent_card.rs`](../../crates/adapters/http/bcs-http/src/routes/bot_agent_card.rs) 头部注释里"返回注册时原始 Card"的说法要同步更新。

发现接口的 SQL 文本搜索只匹配 `name`、`description` 和 `skills`（[`a2a_search.rs`](../../crates/services/bcs-bot-store/src/a2a_search.rs)），不受 URL 影响。

### 7.4 路由与可用性（D6）

[`bot_delivery.rs`](../../crates/services/bcs-bot/src/core/bot_delivery.rs)：

- `:349` 的 `select_a2a_route(card)` 改为 `select_a2a_route(bot_uuid, card)`，先排除 `is_bcs_url` 为真的接口，再执行现有的投影和选择。
- 调用点 `:96`（投递目标）和 `:365`（可用性判断）手里都有 `bot_uuid`。
- 只剩 BCS 地址的 Card 视为没有可用接口，与现有的"没有接口通过部署策略"相同。
- BotCore 在 [`a2a_wiring.rs`](../../crates/bootstrap/bcs/src/server/a2a_wiring.rs) 的 `build_bot_core` 中注入同一个策略。

## 8. BCSFuse 同步

### 8.1 投影字段

[`card_sync.rs`](../../crates/services/bcs-fusion/src/core/card_sync.rs) `:81` 的 `agent_card()` 目前只发送 `name / description / skills / domains / scopes`。

改为：bot 有 A2A 注册记录时，**原样带上库里的 `supportedInterfaces`**；其余 A2A 字段见 Q2。没有 A2A 记录的 bot 不变。

- 每次都发送完整数组。BCSFuse 对对象递归合并、对数组整体替换
  （[`card_management.py`](../../../bcsfuse/packages/search-core/src/search_core/core/card_management.py) 中的 `merge_fields`），所以不会残留旧地址。
- BCSFuse 的默认转换器不把接口 URL 写进检索文本
  （[`test_default_conversion.py`](../../../bcsfuse/packages/search-core/tests/test_default_conversion.py)），搜索效果不变。
- 落地时同步更新 [`bcsfuse-catalog.md`](../../docs/bcsfuse-catalog.md) 的 "Published data" 一节。
  那里原本写着"不把发现投影扩展为完整 A2A Card"，本提案是对它的有意变更。

### 8.2 存量处理与对账接口

已有的 Card 只在下一次变更时才会更新，所以需要一个显式触发的对账。

```text
POST /admin/a2a/published-interfaces:reconcile
{"after": null, "limit": 100}
→ {"processed": 100, "rewritten": 37, "unchanged": 60, "conflicts": 1, "failed": ["bot-x", ...], "next_after": "bot-..."}
```

- **契约**：
  - 应用层 `A2aBotManagementService::reconcile_published_interfaces(after, limit)`。
  - Core `A2aBotCoreService::reconcile_published_card(bot_uuid)`，返回 Rewritten / Unchanged / Conflict / Failed 之一。
  - Repo `A2aBotRepoPort::cards_page(after, limit)`：与 `refreshable` 相同，只是不要求 `agent_card_url` 非空。
- **单条处理**：
  - 规范化结果与库里不同：调用 `commit_card(record, revision)`。revision 加一，由 Core 现有的提交通知推送 BCSFuse。
  - 相同：只通知 BCSFuse 重新同步，以便带上 §8.1 新增的字段。
  - CAS 冲突：计入 `conflicts`，不覆盖。
  - `normalize` 报错（例如历史数据里只有 BCS 地址）：计入 `failed`，不写库。
- **执行方式**：每次请求处理一页（`limit` 不超过 100），同步返回结果；运维按 `next_after` 循环，直到它为 `null`。可重复执行，可断点续跑，不需要后台任务状态。
- **鉴权**：沿用 [`delivery_policy.rs`](../../crates/adapters/http/bcs-http/src/routes/delivery_policy.rs) 的人类管理员边界，见 Q3。
- **成本**：每页 1 次分页查询（≤100 行），每个需要改写的行 1 次 CAS `UPDATE`。BCSFuse 写入由现有队列串行执行。不跨行开事务，不在事务里做网络调用。

### 8.3 配置变更流程

识别依赖配置，所以一个地址必须先被所有实例识别，才能开始写入库中。否则配置尚未更新的实例会把新地址当成业务地址，而且新地址排在第一位，可能被它选为投递目标。

| 场景 | 步骤（每一步都是一次配置发布） |
| --- | --- |
| 首次启用 | ① 把即将启用的 URL 写进 `recognized_urls`，全量发布；② 把它移到 `interfaces`，全量发布后执行对账。 |
| 改地址 | ① 把新 URL 加进 `recognized_urls`；② 新 URL 移到 `interfaces`，旧 URL 移到 `recognized_urls`，然后执行对账；③ 第二轮对账 `rewritten == 0` 后，在下次发布中删掉旧 URL。 |
| 关闭 | ① 把 `interfaces` 中的 URL 移到 `recognized_urls`，然后执行对账；② 确认 `rewritten == 0` 后删除这一节。 |

同理，任何一个版本第一次启用本功能时，都要等所有实例升级到包含本功能的代码之后，才能进入第 ② 步。

## 9. 组装

- bootstrap 从校验后的配置构造一个 `Arc<A2aPublicationPolicy>`，传给：
  - `build_card_management`：注册 Core 和 `A2aBotCore`（`a2a_wiring.rs:25-27`）；
  - `build_bot_core`：路由（`a2a_wiring.rs:97-110`）。
- 测试支持 [`a2a_catalog_stack.rs`](../../crates/test-support/bcs-test-support/src/contract/a2a_catalog_stack.rs) 增加相同的注入。
- 自行组装 A2A Core 或 BotCore 的宿主，必须和注入 catalog 端口一样注入同一个策略，否则会出现"有的实例写入 BCS 地址、有的实例不跳过它"。
  按根目录 [`CLAUDE.md`](../../../../CLAUDE.md) 的要求，要在宿主记录的公开版本上实际执行它的组装入口来验证。
- 宿主组装 Gateway 时，由运维保证 `GatewayHttpConfig.public_url` 与本配置描述的是同一组可达地址；本提案不改 Gateway 代码。

## 10. 兼容性、契约和成本

- **数据库**：不改表结构，不加迁移。`agent_card` 的内容多出 BCS 接口；`bot_info` 投影只从 name / description / skills 等字段派生，不受影响。
- **service-api**：`bcs-service-api` 从 `10.0.0` 升到 `10.1.0`，全部为新增，新增的 trait 方法都带默认实现：
  - `A2aBotRepoPort::cards_page`；
  - `A2aBotCoreService::{normalize_card, reconcile_published_card}`；
  - `A2aBotManagementService::reconcile_published_interfaces`；
  - 以及对应的结果类型。
- **对外可见的变化**：
  - 在已启用的环境里，`agent_card.supportedInterfaces` 第一项是 BCS 接口。涉及管理接口、Bot 读接口和 BCSFuse。
  - 新增一个管理员接口。
  - 响应结构不变。
- **业务的并发校验**：对账会让 revision 加一，自己指定 expected revision 的旧版调用方可能遇到一次冲突；需要写进发布说明。
- **Card 大小**：大小上限（`MAX_CARD_BYTES` = 1 MiB）校验的是业务提交的 Card。入库后最多多出配置里那几条接口（不超过约 8 KB）。
  已知限制：大小紧贴上限的 Card，在"读出来原样提交"时可能被拒绝。
- **访问成本**：常规写入和刷新只增加内存计算；路由不增加查询；只有对账是按页批量写入。

## 11. 安全与失败模式

| 场景 | 处理 |
| --- | --- |
| 业务提交的 Card 中包含本环境的 BCS 地址 | 入库前剥离；如果剥离后没有业务接口，拒绝提交。 |
| 配置漏声明，导致某个实例不认识新地址 | 按 §8.3 的步骤预先声明来避免。可选的二期措施见 Q4。 |
| 某个宿主实例没有注入策略 | 由 §9 的宿主组装验收覆盖。 |
| 历史数据里只有 BCS 地址 | 路由视为没有可用接口；对账将其列入 `failed`，需要人工处理。 |
| A2A `securitySchemes` 是整张 Card 共用的 | Card 上声明的是业务的鉴权方式，经 BCS 调用时的鉴权可能不同，见 Q2。 |

## 12. 与后续版本化的关系

添加和剥离 BCS 接口只发生在 `normalize` 这一处。以后做 AgentCard 版本化以及草稿 / 预发 / 正式管理时，把这一步挪到"发布"环节即可。已经存进库的 BCS 接口可以用当时的配置（`interfaces` 加 `recognized_urls`）精确识别并剥离。

## 13. 待评审问题

1. **Q1 — BCSFuse 投影在哪里改？** 按公开代码，同步到 BCSFuse 的 Agent Card 不含 `supportedInterfaces`。
   如果业务现在从 BCSFuse 拿到的 Card 里有地址，说明宿主有自己的同步投影，§8.1 的改动应该落在宿主那边。
2. **Q2 — BCSFuse 的 Card 里还要带哪些 A2A 字段？** 建议至少带
   `version / capabilities / defaultInputModes / defaultOutputModes`，让调用方可以直接用它发起 A2A 调用。
   `securitySchemes / securityRequirements` 要不要同步，以及经由 BCS 调用时的鉴权方式如何声明，需要决定。
3. **Q3 — 对账入口放在哪里？** 建议用 §8.2 的管理员 HTTP 接口。备选：leader 在启动时自动执行，或者 `bcs-admin` 命令；
   但 `bcs-admin` 进程里没有 BCSFuse 同步队列，无法推送。管理员鉴权边界是否沿用 `delivery_policy.rs`，也需要确认。
4. **Q4 — 是否在二期加一层不依赖配置的防回环？** 做法：Connector 发出的 A2A 请求带一个"BCS 已转发"标记，Gateway 拒绝带这个标记、且目标指向本 BCS 的请求。
5. **Q5 — 命名**：`a2a_publication`、`interfaces`、`recognized_urls` 是否接受。

## 14. 实施顺序

| 编号 | 内容 | 验证 |
| --- | --- | --- |
| T1 | `bcs-domain::a2a_publication`：展开、规范化、识别、`normalize` | 单元测试：编码（`bot/opaque` 编码为 `bot%2Fopaque`）、`tenant` 占位符、规范化比较、重复执行结果不变、`BUSINESS_INTERFACE_REQUIRED`、关闭时原样返回、只识别不添加、共享 gRPC 地址 |
| T2 | 配置结构、启动校验、示例配置 | 配置测试：一节缺失、未知字段、错误占位符、query / fragment / 用户信息、非标准 binding、版本号、URL 重复、上限；基础文件加环境文件合并时数组被替换 |
| T3 | Core 的四个提交点注入策略；`normalize_card`；service-api 升版本 | bcs-bot 测试：四个提交点入库的都是规范化后的 Card，且各通知一次；注册使用新生成的 `bot_uuid` |
| T4 | BotCore 路由跳过 BCS 地址 | 对 `[BCS, 业务]` 选中业务地址；`recognized_urls` 中的地址同样跳过；只有 BCS 地址时可用性为不可用 |
| T5 | 应用层刷新判断与错误白名单 | URL 上的 Card 没变时不写库、不推送；读出后原样提交，结果不变 |
| T6 | `card_sync.rs` 投影与文档 | 带上完整的 `supportedInterfaces`；没有 A2A 记录的 bot 不变 |
| T7 | 对账：repo 分页、Core 单条处理、应用层、管理员路由 | 只改写有变化的行；冲突时不覆盖；未变化的也重新推送；失败项列出；第二轮 `rewritten == 0` |
| T8 | 组装、`a2a_catalog_stack`、端到端 | V1 注册后，`GET /bots/{id}/agent-card` 与 stub BCSFuse 收到的 PUT 中 `supportedInterfaces` 一致，BCS 接口在第一位 |
| T9 | 文档 | `bcs-app-a2a-bot/CONTEXT.md`、`bcsfuse-catalog.md`、`configs/bcs-config-example.toml`、service-api CONTEXT 的版本说明、`bot_agent_card.rs` 注释 |
| T10 | 宿主验证 | 在宿主记录的公开版本上执行其组装入口，确认三处注入一致 |

推送前检查：对涉及的 crate 运行 `cargo test -p <crate>`，执行 `scripts/ci/arch-check.sh`，以及仓库根目录的 `python3 scripts/check_agent_docs.py`。按 BCS 规则不运行 `cargo fmt`，单文件不超过 1,000 行。
