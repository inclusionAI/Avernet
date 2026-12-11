# AgentCard 注册时自动加入 BCS 自身的 A2A 地址

- 状态：已实施（公开仓库，2026-12-11）；宿主侧验证（T8）未做。启用配置依赖后续单独实现的"BCS 作为客户端时跳过自身地址"（§7.4）。
- 日期：2026-12-10。
- 归属：`apps/bcs`。涉及 `bcs-domain`、`bcs-service-api`、`bcs-bot`、`bcs-bot-store`、`bcs-app-a2a-bot`、`bcs-http` 和 `bootstrap/bcs`；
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
3. 地址按应用、按环境配置；以后 Gateway 支持 gRPC 等其他协议时，只需改配置。
4. 提供可重复执行、可断点续跑的存量处理，用于首次启用、改地址和关闭功能。

非目标：

- 不改 BCS 作为 A2A 客户端向业务投递时的地址选择。跳过 BCS 自身地址的逻辑由后续单独实现，它是启用本功能的前提（§7.4）。
- 不新增 `published_agent_card` 之类的发布视图列。AgentCard 的版本化以及草稿 / 预发 / 正式等多版本管理留给后续单独设计（§12）。
- 不在读接口上做运行时投影；BCS 读接口和 BCSFuse 都直接返回库里的 `agent_card`。
- 不改 Gateway 自身的 `/.well-known/agent-card.json`，也不改 Gateway 路由。
- 不处理 Group Card（`local://groups/...` 模板）。
- 不按 Provider 或按 Bot 配置不同地址。
- 不改同步到 BCSFuse 的投影和字段集合，包括 `securitySchemes`（§8.1）。

## 3. 已确定的决策

| 编号 | 决策 | 理由 |
| --- | --- | --- |
| D1 | BCS 地址写入 `bcs_bots.agent_card`，不另加列 | 所有读取方（BCS 接口、BCSFuse 同步、宿主实例、直接查库）读到同一份数据。 |
| D2 | 判断"哪些接口是 BCS 加的"只比较 `url` 值是否等于配置里的值，不解析 URL 路径 | 不绑定 `/a2a/agents/` 路径；gRPC 等共享地址也适用。 |
| D3 | 按环境使用不同的配置文件（`bcs-config-{env}.toml`），不在一份配置里按环境分节 | 复用现有配置加载器，见 [`config_loader.rs`](../../crates/bootstrap/bcs/src/config_loader.rs)。 |
| D4 | BCS 接口固定放在 `supportedInterfaces` 最前面，不提供 `mode` 配置 | A2A 1.0 的接口列表是有序的，第一项为首选，调用方默认经由 BCS。以后需要时再加配置项，只加不改。 |
| D5 | 不改 BCSFuse 同步，库里的 `supportedInterfaces` 由现有同步原样带过去 | 现有同步已包含该字段（评审确认，§8.1）。BCS 地址写进库后自然同步过去，两边一致。 |
| D6 | BCS 作为客户端时跳过自身地址不在本提案范围；它上线之前，任何环境都不配置 `active` | BCS 接口排在第一位，现有路由会选中它，请求会回到 BCS 自己（§7.4）。本提案提供 `is_bcs_url` 供后续逻辑使用。 |
| D7 | 保留旧地址列表 `previous` | 用 URL 注册的 Card 刷新时会从业务 URL 重新拉取，自行更新；直接提交的 Card 在库里只有合并后的结果，要靠它认出旧地址并剥离。否则改地址后旧地址会被当成业务地址保留，关闭功能对这些 Card 也不生效（§8.3）。未采用的做法：按位置识别（条数会变，未规范化的 Card 第一项是业务地址）；旧地址作为对账参数传入（对账后业务把旧 Card 原样提交会带回旧地址）；在库里记录 BCS 已添加的地址（要多存一份数据）。 |
| D8 | 存量对账由运维手动触发，不做定时 | 只在启用、改地址、关闭这三种少见的配置变更后才需要。定时执行会让每个实例每轮读一遍全部直接提交的 Card，灰度期间还会把同一批 Card 反复改写并推送 BCSFuse；何时删除旧地址仍要运维判断（§8.2、§8.3）。 |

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

### 4.1 业务提交时的处理

业务不需要知道 BCS 地址，更新时也不需要保留它。每次写入都由 BCS 先剥离已识别的 BCS 地址，再把 `active` 加到最前面（§6）。以下以 `active` 为 `BCS`、`previous` 为 `OLD` 为例：

| 业务提交的内容 | 入库并同步到 BCSFuse 的 `supportedInterfaces` |
| --- | --- |
| 不含 BCS 地址的新 Card：`[业务2]` | `[BCS, 业务2]` |
| 从 BCS 或 BCSFuse 读到后修改再提交：`[BCS, 业务2]` | `[BCS, 业务2]`，不会重复 |
| 含已下线的 BCS 地址：`[OLD, 业务2]` | `[BCS, 业务2]` |
| 只有 BCS 地址：`[BCS]` | 拒绝，原因 `BUSINESS_INTERFACE_REQUIRED` |
| 带 `signatures` 的已签名 Card，且需要改动接口列表 | 拒绝，原因 `SIGNED_CARD_REWRITE_UNSUPPORTED`；已经是规范化形态的已签名 Card 原样接受 |
| URL 注册，业务修改了 URL 上的 Card | 下一轮刷新写入 `[BCS, 业务的新地址]`；URL 上的 Card 没变则不写库（§7.2） |

- 业务提交的 Card 先按现有规则校验（包括大小上限），通过后再规范化入库。
- 准入选择投递接口时跳过任何 bot 的 BCS 地址（`active` 或 `previous` 模板，`{bot_id}` 匹配一个非空路径段）。否则一个仍可访问的旧 BCS 地址就能让 Card 通过准入，剥离后却没有可投递的业务接口。注册时 `bot_uuid` 尚未生成，所以按模板匹配。
- A2A 的签名覆盖 `supportedInterfaces`，BCS 不能重新签名。改动已签名 Card 会让原签名失效，所以只要接口列表需要变化就拒绝，对账时计入 `failed` 并保留原卡。
- 业务接口原样保留，包括它的 `tenant`。调用方经 BCS 地址调用时，BCS 转发给业务仍按业务接口的 `tenant` 发请求。
- 更新接口的响应、BCS 读接口和 BCSFuse 返回的都是入库后的 Card，带 BCS 地址。
- 现有更新接口每次提交都会让 revision 加一（[`lib.rs`](../../crates/application/bcs-app-a2a-bot/src/lib.rs) `:205` 以 `skip_unchanged=false` 调用 `commit`）。
  业务重复提交同样的 Card 时，入库内容不变，revision 照常加一，这一点不受本提案影响。

## 5. 配置

### 5.1 形态

新增根配置字段 `a2a_card_bcs_interfaces`（`#[serde(default, deny_unknown_fields)]`），只写在各环境的配置文件里。

`bcs-config-prod.toml`：

```toml
# 当前的 BCS 地址：按顺序加到每张 AgentCard 的 supportedInterfaces 最前面
[[a2a_card_bcs_interfaces.active]]
url = "https://bcs.example.com/bcs/a2a/agents/{bot_id}"
protocol_binding = "JSONRPC"
protocol_version = "1.0"

# 已下线的 BCS 地址：不再添加，并从已有 Card 中删除。格式与 active 相同。
# [[a2a_card_bcs_interfaces.previous]]
# url = "https://bcs-old.example.com/bcs/a2a/agents/{bot_id}"
# protocol_binding = "JSONRPC"
# protocol_version = "1.0"

# Gateway 将来支持 gRPC 时，在 active 中增加一条（tenant 的用法以届时 Gateway 的设计为准）：
# [[a2a_card_bcs_interfaces.active]]
# url = "https://bcs-grpc.example.com:443"
# protocol_binding = "GRPC"
# protocol_version = "1.0"
# tenant = "{bot_id}"
```

`previous` 的条目格式与 `active` 完全相同：改地址时把整条从 `active` 挪到 `previous`，只改表头。识别旧地址只看 `url`，其余字段只做格式校验。

**`tenant` 的取值**：可选。当前 JSONRPC Gateway 的条目不填。

- A2A 1.0 中接口的 `tenant` 表示调用方发请求时要带上的租户标识，用于多个 Agent 共用同一个 URL 的场景。
- 当前 Gateway 按 URL 路径 `/a2a/agents/{target}` 识别目标 bot，不读请求里的 `tenant`。
  Gateway 内部的 `GatewayCaller.tenant` 由宿主鉴权层根据调用方身份设置，表示调用方的租户，和接口上的 `tenant` 不是一回事。
- Gateway 自己的 AgentCard 也不带 `tenant`
  （[`card.rs`](../../crates/adapters/http/bcs-dist-gateway-http/src/card.rs) 中的 `AgentInterface::new(url, "JSONRPC")`）。
- 换成其他形态的入口时（例如 gRPC，或者所有 bot 共用一个 HTTP 地址），在对应条目里配置 `tenant`。它的值必须和该入口识别目标 bot 的方式一致：
  - 按 bot 区分：`tenant = "{bot_id}"`，或带固定前缀，如 `tenant = "prod:{bot_id}"`；
  - 固定值：`tenant = "bcs-prod"`，目标 bot 仍由 URL 区分。
  BCS 自己的 gRPC 客户端会把接口的 `tenant` 写进请求体（[`grpc_client.rs`](../../crates/external-clients/bcs-a2a-http/src/grpc_client.rs)），调用方按 A2A 1.0 也是这样带上它。
  入口读取 `tenant` 的逻辑属于 Gateway，不在本提案范围。
- `{bot_id}` 在 `tenant` 中原样替换，不做编码。如果某种 binding 把 `tenant` 放进 URL 路径，编码由发请求的一方负责。
- 识别 BCS 地址只看 `url`（§6），所以只改 `tenant`、不改 `url` 时不需要往 `previous` 里放旧条目，下次重写时就会换成新的 `tenant`。

`bcs-config-pre.toml` 结构相同，填写预发环境自己的地址。

| 配置状态 | 行为 |
| --- | --- |
| 没有这一节，或 `active` 和 `previous` 都为空 | 功能关闭：不添加，不剥离。 |
| 只有 `previous` | 只剥离，不添加。用于关闭功能。 |
| 有 `active` | 剥离已识别的地址（`active` 和 `previous` 中的），再按配置顺序把 `active` 加到最前面。 |

### 5.2 与多文件合并的关系

加载器先读 `bcs-config.toml`，再叠加 `bcs-config-{env}.toml`。合并时对象按字段逐层合并，数组整体替换（`config_loader.rs` 中的 `deep_merge`）。

**规定：`a2a_card_bcs_interfaces` 只写在环境文件里，不写进基础配置。** 否则环境文件只写了 `active` 时，会把基础配置里的 `previous` 继承下来，等于拿别的环境的地址去剥离。现有的 `${VAR}` 展开仍然可用。

### 5.3 启动时校验（不通过就拒绝启动）

- 占位符只支持 `{bot_id}`：在 `url` 中最多出现一次，且只能出现在路径部分；在 `tenant` 中最多出现一次。
  出现其他 `{...}` 写法即报错。`previous` 遵守同样的规则。
- `protocol_binding` 只允许 `JSONRPC`、`HTTP+JSON`、`GRPC`；`protocol_version` 只允许 `1.0`。
  路由只会选用 1.0 版本的接口（[`a2a.rs`](../../crates/contracts/bcs-domain/src/a2a.rs) 中的 `select_a2a_interface`）。
- 每条接口用示例 bot_id 展开后，必须通过注册时同一套接口校验
  （[`a2a_management.rs`](../../crates/contracts/bcs-domain/src/a2a_management.rs) 中的 `validate_management_card` 对接口的检查）。
  此外不允许带查询参数（query）。
- 同一份配置里，规范化后的 URL 加 `protocol_binding` 不能重复。同一个 URL 可以配多种 binding，例如 JSONRPC 和 HTTP+JSON 共用一个入口。
  同一个 URL 不能同时出现在 `active` 和 `previous` 里。
- 上限：`active` 最多 8 条，`previous` 最多 16 条，单个 URL 最长 1024 字节。

## 6. 规则（纯函数）

新增 `bcs-domain::a2a_card_bcs_interfaces`，经 `bcs_service_api::types::a2a_bot` 导出。函数内部不读环境变量，不做网络访问。

```rust
pub struct BcsInterfacePolicy { /* 校验后的 active 与 previous */ }

impl BcsInterfacePolicy {
    pub fn disabled() -> Self;
    pub fn new(active: Vec<BcsInterface>, previous: Vec<BcsInterface>) -> Result<Self, String>;
    /// 展开后的 url 是否等于本配置中某一条的 url（active 或 previous）；
    /// 也供后续"客户端跳过自身地址"的逻辑使用（§7.4）
    pub fn is_bcs_url(&self, bot_id: &str, url: &str) -> bool;
    /// 剥离已识别的接口，再把 active 按配置顺序加到最前面；不修改其他字段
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
3. 如果剩下的项为空，并且配置了 `active` 或者本次剥离了 BCS 地址（只配置 `previous` 时也一样），返回 `InvalidCard`，字段 `agent_card.supportedInterfaces`，原因 `BUSINESS_INTERFACE_REQUIRED`。
4. 按配置顺序，把展开后的 `active` 插到最前面。
5. 功能关闭时（两项都为空）原样返回。

**性质**：`normalize(normalize(x)) == normalize(x)`，即重复执行结果不变；业务把读到的 Card 原样提交回来，入库结果也不变。

## 7. 写入、读取和投递

### 7.1 写入：在 Core 的提交点统一调用 `normalize`

同一个 `Arc<BcsInterfacePolicy>` 通过 `with_bcs_interfaces(...)` 注入，注入方式和 `with_catalog_changes` 一致：

| 提交点 | 位置 | 改动 |
| --- | --- | --- |
| 注册 | [`a2a_provider_registration.rs`](../../crates/services/bcs-bot/src/core/a2a_provider_registration.rs)：`:100` 已生成 `bot_uuid`，`:116` 构造记录 | 构造记录前，用 `bot_uuid` 对 Card 调用 `normalize`。 |
| `replace_card` | [`a2a_bot.rs`](../../crates/services/bcs-bot/src/core/a2a_bot.rs) `:70` | 调用 repo 之前对 `record.agent_card` 调用 `normalize`。 |
| `commit_card_with_metadata` | `a2a_bot.rs:86` | 同上。 |
| `commit_card` | `a2a_bot.rs:95` | 同上。 |
| V1 注册 | [`provider_registration.rs`](../../crates/services/bcs-bot/src/core/provider_registration.rs) `register_a2a_with_ownership` | 生成 `bot_uuid` 后、构造记录时调用 `normalize`，仍在创建 bot 的同一个事务里写入。 |

`normalize` 只在内存里计算，不查库。每个提交点仍然只有原来那一次写入：注册是创建 bot 的同一个事务，更新是一次 CAS `UPDATE`。
写入后也只通知一次 BCSFuse。不会先写业务的 Card 再补写 BCS 地址。

注册、更新、刷新、`configure`，包括 V1、旧版 REST 和 Provider 注册入口，最终都经过这五个提交点。存储层（[`bcs-bot-store/src/a2a.rs`](../../crates/services/bcs-bot-store/src/a2a.rs)）不改，它写入的就是 Core 交给它的 Card。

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

### 7.4 BCS 作为客户端投递（不在本提案范围，是启用前提）

本提案不改 [`bot_delivery.rs`](../../crates/services/bcs-bot/src/core/bot_delivery.rs)。BCS 作为 A2A 客户端向业务投递时跳过自身地址，由后续单独实现。

它是启用本功能的前提：

- 现有 `select_a2a_route`（`:349`）选第一个通过部署策略的接口，而 BCS 接口排在第一位。
- 如果在跳过逻辑上线前配置了 `active`，投递目标（`:96`）和可用性判断（`:365`）都会选中 BCS 自己的地址，请求经 Gateway 又回到 BCS。

因此：

- 本提案的代码可以先合入。没有配置时 `normalize` 原样返回，行为不变。
- 任何环境配置 `active`，都要等跳过逻辑上线之后。这一条写进发布检查。
- 后续逻辑建议直接使用 `BcsInterfacePolicy::is_bcs_url`，并同样跳过 `previous` 中的旧地址，保证"写入时加的"和"投递时跳过的"是同一组地址。

## 8. BCSFuse 同步

### 8.1 同步内容

评审确认：现有部署中同步到 BCSFuse 的 Agent Card 已包含 `supportedInterfaces`。BCS 地址写进 `agent_card` 后，由 Core 现有的提交通知和同步带到 BCSFuse，本提案不改同步投影。

- 公开代码中 [`card_sync.rs`](../../crates/services/bcs-fusion/src/core/card_sync.rs) `:81` 的 `agent_card()` 只发送 `name / description / skills / domains / scopes`，
  所以同步 `supportedInterfaces` 的是宿主自己的投影。BCSFuse 侧的验证放在宿主上做（T8）。
- BCSFuse 对对象递归合并、对数组整体替换
  （[`card_management.py`](../../../bcsfuse/packages/search-core/src/search_core/core/card_management.py) 中的 `merge_fields`）。
  宿主投影每次发送完整数组，就不会残留旧地址。
- BCSFuse 的默认转换器不把接口 URL 写进检索文本
  （[`test_default_conversion.py`](../../../bcsfuse/packages/search-core/tests/test_default_conversion.py)），搜索效果不变。

### 8.2 存量处理与对账接口

已有的 Card 只在下一次变更时才会更新。用 URL 注册的 Card 由现有的定时刷新自行更新；直接提交的 Card 没有刷新，需要对账。
对账由运维在配置全量发布后手动触发，不做定时（D8）。

```text
POST /admin/a2a/card-bcs-interfaces:reconcile
{"after": null, "limit": 100}
→ {"processed": 100, "rewritten": 37, "unchanged": 60, "conflicts": 1, "failed": ["bot-x", ...], "next_after": "bot-..."}
```

- **契约**：
  - 应用层 `A2aBotManagementService::reconcile_card_bcs_interfaces(after, limit)`。
  - Core `A2aBotCoreService::card_page(after, limit)` 读一页；`A2aBotCoreService::reconcile_bcs_interfaces(record)` 处理这一页里的一条记录，直接使用页里读到的记录，不再重读。返回 Rewritten / Unchanged / Conflict / Failed 之一。
  - Repo `A2aBotRepoPort::cards_page(after, limit)`：与 `refreshable` 相同，只是不要求 `agent_card_url` 非空；逐行解码，每行返回 `bot_uuid` 和解码结果。
  - Repo `A2aBotRepoPort::rewrite_card_document(record, expected)`：对账专用的窄写入。
- **单条处理**：
  - 规范化结果与库里不同：一条 `UPDATE` 只写 `agent_card`、revision 加一和修改时间，`WHERE` 里同时校验 Provider 绑定和预期 revision。
    不用 `commit_card`：它会把分页快照里的 `visibility`、`status`、标签一起写回，而所有者改可见性不会让 revision 加一，会被快照覆盖。成功后由 Core 通知 BCSFuse。
  - 相同：不写库，不推送。
  - 绑定或 revision 已变：计入 `conflicts`，不覆盖。
  - `normalize` 报错（例如历史数据里只有 BCS 地址，或已签名的 Card）：计入 `failed`，不写库。
  - 无法解码的存量行：计入 `failed`，这一页其余的行照常处理，`next_after` 照常返回。
- **执行方式**：每次请求处理一页（`limit` 不超过 100），同步返回结果；运维按 `next_after` 循环，直到它为 `null`。可重复执行，可断点续跑，不需要后台任务状态。
- **鉴权**：沿用 [`delivery_policy.rs`](../../crates/adapters/http/bcs-http/src/routes/delivery_policy.rs) 的人类管理员边界，只允许管理员本人调用。
- **成本**：每页 1 次分页查询（≤100 行），每个需要改写的行 1 次 CAS `UPDATE`，不查绑定，不回读。BCSFuse 写入由现有队列串行执行。不跨行开事务，不在事务里做网络调用。
- **BCSFuse 推送**：改写成功的行由 Core 现有的提交通知推送到 BCSFuse，异步执行。接口返回只表示库已写好。
  可靠性与现有同步相同：失败最多重试 10 次，队列在内存里。
- **已知限制**：库已改写、但 BCSFuse 推送失败或实例重启前没推出去的直接提交 Card，再跑一次对账也不会补推（第二轮视为没有变化），要等这个 bot 下一次变更。
  本期不提供补推参数。用 URL 注册的 Card 不受影响：后台刷新遇到没变化的 Card 会重新通知 BCSFuse。

### 8.3 配置变更流程

下表中每一步都是一次配置发布，对账都在全量发布完成之后执行。以 A 为当前地址、B 为新地址：

| 场景 | 步骤 |
| --- | --- |
| 首次启用 | 前提：客户端跳过逻辑已上线（§7.4），所有实例已升级到包含本功能的代码。① `active` 写入 A，全量发布后执行对账。 |
| 改地址 | ① 把 A 的条目从 `active` 挪到 `previous`，`active` 写入 B，全量发布后执行对账；② 第二轮对账 `rewritten == 0` 后，在下次发布中删掉 `previous` 里的 A。 |
| 关闭 | ① 把 `active` 的条目全部挪到 `previous`，全量发布后执行对账；② 第二轮对账 `rewritten == 0` 后删除这一节。 |

**发布期间的中间状态**：灰度发布时各实例的配置不同，每个实例按自己的配置写入。

- 同一张 Card 可能在新旧状态之间来回变化，包括 URL 注册的 Card 的后台刷新。每次变化都会让 revision 加一，并推送一次 BCSFuse。
- 以改地址为例：用旧配置的实例不认识 B，会把业务读到后提交回来的 B 当成业务地址保留，得到 `[A, B, 业务]`。
- 全量发布后，新配置同时识别 A 和 B，对账会把这些 Card 收敛到 `[B, 业务]`。
- A 必须留在 `previous` 里，直到第二轮对账确认没有残留；提前删掉的话，库里剩下的 A 会被永久当成业务地址。

## 9. 组装

- bootstrap 从校验后的配置构造一个 `Arc<BcsInterfacePolicy>`，在
  [`a2a_wiring.rs`](../../crates/bootstrap/bcs/src/server/a2a_wiring.rs) 的 `build_card_management` 中注入两处：注册 Core 和 `A2aBotCore`（`:25-27`）。
- 测试支持 [`a2a_catalog_stack.rs`](../../crates/test-support/bcs-test-support/src/contract/a2a_catalog_stack.rs) 增加相同的注入。
- 自行组装 A2A Core 的宿主，必须和注入 catalog 端口一样，在这两处注入同一个策略。
  否则同一张 Card 经不同入口写入时，有的带 BCS 地址、有的不带。
  按根目录 [`CLAUDE.md`](../../../../CLAUDE.md) 的要求，要在宿主记录的公开版本上实际执行它的组装入口来验证。
- 宿主组装 Gateway 时，由运维保证 `GatewayHttpConfig.public_url` 与本配置描述的是同一组可达地址；本提案不改 Gateway 代码。

## 10. 兼容性、契约和成本

- **数据库**：不改表结构，不加迁移。`agent_card` 的内容多出 BCS 接口；`bot_info` 投影只从 name / description / skills 等字段派生，不受影响。
- **service-api**：`bcs-service-api` 从 `10.0.0` 升到 `10.1.0`，全部为新增，新增的 trait 方法都带默认实现：
  - `A2aBotRepoPort::{cards_page, rewrite_card_document}`，以及 `A2aCardPageEntry`；
  - `A2aBotCoreService::{normalize_card, card_page, reconcile_bcs_interfaces}`；
  - `A2aBotManagementService::reconcile_card_bcs_interfaces`；
  - 以及对应的结果类型。
- **对外可见的变化**：
  - 在已启用的环境里，`agent_card.supportedInterfaces` 第一项是 BCS 接口。涉及管理接口、Bot 读接口和 BCSFuse。
  - 新增一个管理员接口。
  - 响应结构不变。
- **业务的并发校验**：对账会让 revision 加一，自己指定 expected revision 的旧版调用方可能遇到一次冲突；需要写进发布说明。
- **Card 大小**：大小上限（`MAX_CARD_BYTES` = 1 MiB）校验的是业务提交的 Card。入库后最多多出配置里那几条接口（不超过约 8 KB）。
  已知限制：大小紧贴上限的 Card，在"读出来原样提交"时可能被拒绝。
- **访问成本**：常规写入和刷新只增加内存计算，不增加查询；只有对账是按页批量写入。

## 11. 安全与失败模式

| 场景 | 处理 |
| --- | --- |
| 业务提交的 Card 中包含本环境的 BCS 地址 | 入库前剥离；如果剥离后没有业务接口，拒绝提交。 |
| 客户端跳过逻辑上线前就配置了 `active` | 投递会选中 BCS 自己的地址，请求回到 BCS。作为启用前提写进发布检查（§7.4）。 |
| 配置灰度期间各实例配置不同 | Card 可能来回变化；全量发布后对账收敛，旧地址保留到第二轮对账（§8.3）。 |
| 某个宿主实例没有注入策略 | 由 §9 的宿主组装验收覆盖。 |
| 历史数据里只有 BCS 地址 | 对账将其列入 `failed`，不写库，需要人工处理。 |
| 已签名的 Card 需要改动接口列表 | 写入拒绝（`SIGNED_CARD_REWRITE_UNSUPPORTED`）；对账列入 `failed` 并保留原卡。业务需要自己签出带 BCS 接口的 Card。 |
| Card 只能经旧 BCS 地址投递 | 准入时 BCS 地址不算业务路由，拒绝注册或更新。 |
| 对账期间所有者改了可见性或状态 | 对账只写 Card 文档和 revision，不覆盖可见性、状态和标签。 |
| 对账的权限边界 | 目前任何已登录的 Human 都能调用（与 `delivery_policy.rs` 相同）；环境管理员权限待定。 |
| A2A `securitySchemes` 是整张 Card 共用的 | Card 上声明的是业务的鉴权方式，经 BCS 调用时的鉴权可能不同。不在本提案范围（§2）。 |

## 12. 与后续版本化的关系

添加和剥离 BCS 接口只发生在 `normalize` 这一处。以后做 AgentCard 版本化以及草稿 / 预发 / 正式管理时，把这一步挪到"发布"环节即可。已经存进库的 BCS 接口可以用当时的配置（`active` 加 `previous`）精确识别并剥离。

## 13. 评审问题（均已决定）

1. **Q1 — 已决定**：现有同步已包含 `supportedInterfaces`，本提案不改同步投影（§8.1）。
2. **Q2 — 已决定**：同步到 BCSFuse 的字段集合不在本提案范围。
3. **Q3 — 已决定**：手动触发，使用 §8.2 的管理员 HTTP 接口，鉴权沿用 `delivery_policy.rs` 的人类管理员边界。
4. **Q4 — 已决定**：配置节 `a2a_card_bcs_interfaces`，当前地址 `active`，已下线地址 `previous`，两者条目格式相同。

## 14. 实施顺序

| 编号 | 内容 | 验证 |
| --- | --- | --- |
| T1 | `bcs-domain::a2a_card_bcs_interfaces`：展开、规范化、识别、`normalize` | 单元测试：编码（`bot/opaque` 编码为 `bot%2Fopaque`）、`tenant` 占位符、规范化比较、重复执行结果不变、`BUSINESS_INTERFACE_REQUIRED`、关闭时原样返回、只识别不添加、共享 gRPC 地址、只改 `tenant` 时重写为新值 |
| T2 | 配置结构、启动校验、示例配置 | 配置测试：一节缺失、`previous` 条目与 `active` 同格式且同样校验、未知字段、错误占位符、query / fragment / 用户信息、非标准 binding、版本号、同 URL 同 binding 重复被拒绝而同 URL 不同 binding 允许、上限；基础文件加环境文件合并时数组被替换 |
| T3 | Core 的五个提交点（含 V1 注册）注入策略；`normalize_card`；service-api 升版本 | bcs-bot 测试：各提交点入库的都是规范化后的 Card，且各通知一次；注册使用新生成的 `bot_uuid` |
| T4 | 应用层刷新判断与错误白名单 | URL 上的 Card 没变时不写库、不推送；读出后原样提交，结果不变 |
| T5 | 对账：repo 分页、Core 单条处理、应用层、管理员路由 | 只改写有变化的行；冲突时不覆盖；未变化的不写库、不推送；失败项列出；改地址后 `[A, B, 业务]` 收敛为 `[B, 业务]`；第二轮 `rewritten == 0` |
| T6 | 组装、`a2a_catalog_stack`、端到端 | V1 注册后，`GET /bots/{id}/agent-card` 的 `supportedInterfaces` 中 BCS 接口在第一位，并发出一次目录变更通知；未配置时与改动前完全一致 |
| T7 | 文档 | `bcs-app-a2a-bot/CONTEXT.md`、`configs/bcs-config-example.toml`（注明启用前提）、service-api CONTEXT 的版本说明、`bot_agent_card.rs` 注释 |
| T8 | 宿主验证 | 在宿主记录的公开版本上执行其组装入口，确认两处注入一致；BCSFuse 返回的 `supportedInterfaces` 与 BCS 读接口一致 |

推送前检查：对涉及的 crate 运行 `cargo test -p <crate>`，执行 `scripts/ci/arch-check.sh`，以及仓库根目录的 `python3 scripts/check_agent_docs.py`。按 BCS 规则不运行 `cargo fmt`，单文件不超过 1,000 行。
