# Backend Bot 资料同步生成 AgentCard、Fuse v2 与历史回刷

## 1. Record

- 状态：**需求已确认，实施及验证进行中；未运行真实回刷**。
- 日期：2026-12-15；实施记录更新于 2026-12-16。
- 代码分析基线：`98cc1a44684a5047c1a2879a0f02f4d2d6f30a5e`，取自本轮核查的 `origin/dev`；不是线上版本证明。
- 范围：BCS onboarding / Provider 请求兼容扩展、Card 存储、AgentCard 管理回刷、BCS → Fuse 客户端及宿主装配。Backend 能力判断与客户端接线由另一会话实施，不属于本次代码任务。
- 主文档：[spec](spec.md)；实施拆分：[plan](plan.md)；验收：[tasks](tasks.md)；事实依据：[research](research.md)。
- 本地附件 `deployment.local.md` 单独保留实际部署 URL 与数据证据，不提交公共仓库；公共 spec 通过注入参数描述这些环境值。
- 本文记录已确认约束及实施协议。第 12 节记录已确认的 revision／时间戳及全量覆盖决策，不再作为实施阻塞项。
- 约束来源：[架构规则](../../arch/arch.rules.md)、[知识布局](../../agents/knowledge-standard.md)、[BCS 分层](../../../apps/bcs/CLAUDE.md)。

## 2. 问题与目标

Backend 当前创建／修改 Bot 资料向 BCS 传 `summary`，普通 Bot 将简介存于 `bcs_bots.bot_info.summary`，不自动得到本需求的 A2A Card 模板。已有 Card 的全量提交还会投影更新 name、bot_info 等字段，不能直接作为“仅回刷 agent_card”的实现。

本次目标：

1. Backend 在创建／修改 Bot 业务资料时可传 `is_support_a2a`；未提供显式 Card 来源且为 true 时，BCS 确保 AgentCard 存在且随资料更新；提供 agent_card／agent_card_url 时优先沿用显式 Card 流程，忽略该开关。
2. 缺省 false；只有明确支持 A2A 的调用才执行新增模板维护。Backend 不生成 Card、不传 catalog_labels。
3. BCS 自行构造 Card；catalog_labels 本次不写，已有值保留，SQL NULL 读成 JSON 对象 `{}`。
4. BCS 与 Fuse 沿用部署级版本选择，但本次目标部署只使用 v2；完整 Card 发布完整内容，普通 Bot 发布基础目录信息。
5. `visibility`、`user_visibility`、`status` 单独变化也异步同步 Fuse。
6. 新增 Provider token 鉴权的指定 Bot 列表回刷：仅改 agent_card 业务字段，串行、有界节流，返回 DB 结果。
7. bot_info 的两种既有存储形态是合法历史兼容输入：**只兼容读取，不重写、不格式化、不顺手修复**。

非目标：新增引擎能力注册中心、按 Bot 混用 Fuse v1/v2、修改 Bot 身份或连接模式、批量扫描全表、回刷其他业务字段、分布式限流、任务平台、outbox、等待 Fuse 索引完成、改造 GroupCard 业务语义。

## 3. 术语与字段权属

| 名称 | 本文含义 / 权属 |
| --- | --- |
| Backend bot_id | Backend 业务 Bot 标识，不能直接假定为 BCS 标识 |
| BCS bot_uuid | bcs_bots 的逻辑标识；回刷输入必须使用它，不是表主键 id |
| Backend bot_desc | 业务简介来源 |
| 请求 summary | Backend → BCS 创建／修改资料接口的简介字段；不改名为 description |
| bot_info.summary | BCS 普通 Bot 的持久化简介来源 |
| agent_card.description | 从业务简介生成的 Card 标准字段 |
| is_support_a2a | 本次资料请求是否执行模板生成；不是持久化授权、状态、连接模式或删除指令 |
| catalog_labels | BCS 所有的独立目录元数据；本次不赋值或清空 |
| DB 成功 | 单条 Card 写入事务提交；不等于 Fuse 发布／索引／A2A 调用成功 |

字段链路：`Backend bot_desc → HTTP summary → BCS bot_info.summary → AgentCard.description`。

已有原生 AgentCard 可以有非空 description 而 bot_info.summary 为 null。本次不能把二者恒等当作全库事实，也不能将 Card 反向投影至 bot_info 作为回刷副作用。

## 4. 创建／修改接口扩展

### 4.1 既有入口与实现边界

当前 Backend 调用清单（静态基线，非线上流量证明）：

| HTTP 接口 | Backend 方法与用途 | 字段／鉴权 | 本次范围 |
| --- | --- | --- | --- |
| `POST /providers/{provider_id}/bots` | `BcnService.register_provider_bot`，创建／Provider 注册 | name、summary、owners、provider_bot_ref 等；Provider admin Bearer | BCS 接收可选 is_support_a2a |
| `POST /admin/bots/onboard` | `BcnService.onboard_bot`，由 `_sync_bot_to_bcn` 同步名称、简介和头像 | bot_id、name、summary、avatar_url；透传原 Cookie／Authorization | BCS 接收可选 is_support_a2a |
| `POST /providers/{provider_id}/delivery/switch-bot` | `BcnService.switch_bot`，个人 Bot 升服务 Bot／切换绑定 | bot_id、provider_bot_ref、name、summary；Provider admin Bearer | 本次不覆盖，保持现有行为，见 §12 D4 |
| `PATCH /providers/{provider_id}/bots/{bot_uuid}/attributes` | `BcnService.patch_attributes`，协作属性修改 | user_visibility、friend_ext、friend_check_in_strategy；Provider admin Bearer | 不新增模板开关；状态同步 Fuse 要保留 |
| `PATCH /providers/{provider_id}/bots/{provider_bot_ref}/caller` | `BcnService.sync_bot_caller_config`，调用方隔离配置 | snapshot.source_revision／caller_identity；Provider admin Bearer | 非 name／summary 资料入口，不扩展模板逻辑 |

- `/admin/bots/onboard` 在 BCS 当前实现中是 **existing-only**：不存在返回 onboarded=false，不创建／复活行。Backend 方法旧注释“没有则创建”不能作为契约，本次保持实际语义。
- `switch-bot` 不是通常的资料编辑接口，但确实携带 name／summary，且 `ensure_provider_switch_bot_onboarded` 在尚未入网时补注册；已入网则不通过该 helper 更新简介。用户已确认本次不覆盖该入口，包括其补注册分支；保留此清单仅用于说明范围，不扩展参数或模板生成职责。
- 本次只修改 BCS 请求 DTO、inbound application command、core 及对应测试；Backend 的能力来源、参数构造、调用点改动及 Backend 自身测试由另一会话负责。
- Backend 对接契约保留在此作为交接资料；本次 BCS 用旧／新请求样本验证兼容，不依赖另一会话先完成能力判断。不新建 Backend 直连 Fuse 链路。
- 既有鉴权、所有权、Provider 隔离、Bot 存在性、重放／幂等语义不因新增参数而降低。

示例（JSON 中的标识为占位值）：

```json
{
  "bot_id": "example_bot:example_owner",
  "name": "Example Bot",
  "summary": "",
  "is_support_a2a": true
}
```

创建请求在既有 name、summary、owners、provider_bot_ref 等字段之外增加相同的 `is_support_a2a`。

### 4.2 来源优先级与布尔值语义

**先选择本次请求的 Card 来源，再决定是否执行模板生成：**

| 本次请求来源 | is_support_a2a | 处理 |
| --- | --- | --- |
| 提供 agent_card | true／false／省略 | 忽略开关，使用传入 Card，沿用现有校验与管理流程；不生成模板 |
| 提供 agent_card_url | true／false／省略 | 忽略开关，沿用现有 URL 获取、校验与管理流程；不生成模板 |
| 未提供上述来源 | true | 从当前业务资料生成模板并写入 |
| 未提供上述来源 | false／省略 | 不执行新增模板逻辑 |

“提供来源”沿用现有请求解析与合法性规则，不以 JSON truthiness 自创判断。两个来源同时提供、来源类型／内容非法或 URL 获取失败，按既有显式 Card 契约返回错误，**不得回退生成模板**。忽略开关指不以它决定 Card 来源，不取消请求 DTO 既有的类型校验。

以上只检查**本次请求字段**，不是检查数据库已有 Card／URL。历史存储内容不改变模板生成与回刷的 D2 规则；显式回刷本身不接收 Card 来源字段。

以下布尔值表适用于**请求未提供显式 Card 来源**时：

| 输入 | 新增模板逻辑 |
| --- | --- |
| 字段缺省 | false；不执行 |
| false | 不执行；不删除、不清空已存在 Card |
| true | 确保 Card 存在并更新模板资料 |
| null、字符串、数字、对象 | 请求类型错误，不做真假值转换 |

不新增数据库 is_support_a2a 列；不把参数省略解释成“沿用上次 true”。调用方必须在每次需要维护模板的资料请求中明确传 true。已有 Card 原生管理入口仍遵守其既有契约，缺省 false 只关闭本次新增逻辑。

Backend 接线由另一会话负责，须使用明确的引擎能力来源／调用方判断；不得根据 Bot 名称、是否有 summary、是否曾生成 Card 或 connection_mode 猜测支持性。不在本 spec 中杜撰支持引擎白名单。

### 4.3 写入与一致性

以下 true 的模板写入要求以 §4.2 未选择显式 Card 来源为前提；显式来源路径保持原生 Card 处理契约，不叠加模板写入。

- true 的正常资料写入由同一用例协调 Bot 资料与 Card，不允许返回“资料及 Card 均成功”但实际只提交了一半。
- 创建沿用既有 Bot／绑定／所有权事务边界，组合 Card 初始化；修改需组合资料和 Card 的一致提交。不要先调用既有 REST 创建、再由另一段 HTTP 请求补 Card。
- 生成失败、数据库写入失败必须作为 BCS 用例失败传播。Backend 已有上层异步／尽力同步策略单独保留，不伪造 BCS 成功或宣称跨服务事务。
- true 的资料修改必须确实更新 Card.name 和 Card.description。现存 profile SQL 对已有 Card 保留 name 的保护不能导致本次“修改成功但 Card/name 仍旧”。
- false／缺省与仅状态修改，不执行模板重建；普通资料字段仍遵守既有路径。
- 正常资料修改允许更新本次请求已有的业务资料字段；第 8 节的“只写 Card”限制针对新增回刷路径，不是禁止正常资料更新。
- 新增逻辑不得借解析 bot_info 将整个 blob 解包后重新序列化落库；资料写入应保持已有局部字段权属，禁止附带数据形态迁移。

## 5. 模板与 description 兼容

### 5.1 基础 Card

```json
{
  "name": "<当前 Bot 名称>",
  "description": "<当前简介；缺失或 null 时为空字符串>",
  "version": "1.0.0",
  "supportedInterfaces": [
    {
      "url": "<部署配置解析得到的 A2A RPC URL>",
      "protocolBinding": "JSONRPC",
      "protocolVersion": "1.0",
      "tenant": "<bcs_bots.bot_uuid 原值>"
    }
  ],
  "capabilities": {
    "streaming": true
  },
  "defaultInputModes": ["text/plain"],
  "defaultOutputModes": ["text/plain"],
  "skills": []
}
```

- version 是固定 Agent 软件版本 `1.0.0`；protocolVersion 是 `1.0`，两者不得混淆。
- `defaultInputModes`、`defaultOutputModes`、`skills` 是当前管理契约需要的模板补全，不是从 bot_info 推断引擎能力。
- name 取本次有效资料／已保存行的名称，继续遵守既有名称校验；不得为绕过错误而伪造名称。
- 统一复用现有 BCS interface normalization 策略；如部署启用 BCS 自身接口注入，最终 Card 可包含该策略管理的接口，不另造一套归一化规则。必须保留本需求要求的 RPC 接口语义。
- 每次未提供显式 Card 来源且 true 的资料更新，或显式回刷，都由模板重新生成完整 Card 并写入。不解析、合并或保留旧 Card 内容，不把旧 Card 当成简介回退源；旧 Card 的来源、扩展字段、格式或是否与新值相同都不构成跳过／拒绝条件。详情见第 12 节。

### 5.2 环境与 tenant

环境解析在配置／bootstrap 层完成，以不可变配置注入模板 builder，core 不读原始环境变量。

- PRE 选择预发 A2A RPC URL。
- PROD 以及其他环境默认选择生产 A2A RPC URL。
- 两个真实部署 URL 由内部宿主配置维护，见本轮需求；公共源码／默认配置不硬编码私有地址。本地测试注入假地址且不得访问生产。
- 不以调用请求里的任意 env 覆盖服务环境，禁止跨环境写入。

tenant 直接取 BCS bot_uuid 原值，不追加工号，不截断后缀，不重算 owner。Backend 修改请求中的字段名虽然是 bot_id，BCS 已将其映射为 bot_uuid；TeamClaw 允许保留外部标识的 Provider 创建时，provider_bot_ref 同样作为 bot_uuid。该相等关系不推广为任意 Provider 的通用身份契约。

### 5.3 空简介兼容契约

实库证明空简介是现实输入，本方案将 Card.description 校验调整为：**必填字符串，允许空字符串／全空白；仍拒绝 Card 字段缺失、null 和其他类型**。

- 普通 Bot 简介缺失或 JSON null，生成 `description: ""`。
- 普通 Bot 简介是字符串，按原值写入；不补占位文本、不擅自 trim 正文。
- 普通 Bot 简介类型错误、JSON 损坏，不静默归一为缺省，按单条失败处理。
- 联动管理校验、共享 Card capability projection 及相关读取／发布校验；不能只放开 REST 校验而让 Fuse worker 随后拒绝。
- 不放宽其他字段（name、version、interface 等）的校验，不把空 Card description 的规则自动推广到 skill.description。
- 此调整也会影响复用校验的既有 Card 管理入口，必须有兼容测试并更新其契约文档。

## 6. bot_info 只读兼容

两种已确认合法输入：

```json
{"summary":"示例简介","domains":[],"skills":[]}
```

```json
"{\"summary\":\"示例简介\",\"domains\":[],\"skills\":[]}"
```

结构化解析规则：

1. SQL NULL 或外层 JSON null：视为没有可用简介，生成空 description；不将此规则扩展到损坏文本。
2. 外层是对象：直接从对象读取 summary。
3. 外层是字符串：将其内容再解析一次，必须得到对象；读取其中 summary。
4. 不无限递归解包。二次解析失败、解包后仍是字符串／数组／标量均返回可定位的数据错误。
5. summary 缺失／JSON null → 空字符串；字符串 → 原值；其他类型 → 数据错误。
6. 禁止手工 trim 引号、字符串替换、拼接 JSON；复用一个纯读取解析函数，测试两种形态得到相同结果。
7. **解析不得执行 UPDATE；回刷前后 bot_info 必须字节级相同**，包括转义、空白及未识别的其他键。不要调用有 bot_info 投影副作用的 Card 提交方法。

不读取 `bot_info.description` 代替 summary，不读取／记录凭证字段；解析对象中即便存在未知字段也只提取本次所需信息，不输出整个对象到日志。

## 7. catalog_labels 与 Fuse v2

### 7.1 catalog_labels

- 本次创建／修改的新增模板路径、回刷路径都不 SET catalog_labels，也不要求 Backend 传入。
- 已有列值保留；SQL NULL 在读取边界通过既有 `CatalogLabels::from_storage` 成为空 map `{}`，不回写。
- SQL NULL 与 JSON 字面量 null、损坏／非法非空标签不是同一回事；后者不能静默抹成空对象。
- 读取已有合法标签并按既有 Fuse 合并规则发布；status、visibility、user_visibility 等系统标签仍来自当前控制面，不通过写 catalog_labels 来同步。
- 本约束不取消已有独立 AgentCard／标签 REST 接口主动管理标签的能力。

### 7.2 发布链路

```text
BCS 单条事务提交
  → 缓存失效／更新
  → CatalogChangePort.agent_changed(bot_uuid)
  → 既有异步队列
  → 重读当前 Bot 控制面 + 当前已提交 Card + labels
  → Fuse v2
```

- 有完整 Card：发布完整内容，保留 supportedInterfaces、version、capabilities 等；继续遵守现有控制面显示名称优先规则。
- 无 Card：发布基础目录信息，不因 is_support_a2a=false 而退出目录同步。
- 状态单独修改：重新发布最新控制面状态／标签，不生成 Card、不重建模板。
- 更新用 `PUT /api/v2/agent-cards/{id}`。
- 既有删除／移除目录资格路径仍可调用 `DELETE /api/v2/agent-cards/{id}`；本次资料生成与回刷不主动删除。不要把 private/hidden 或 false 一概映射成 DELETE。
- DB 失败不通知；DB 成功后通知一次，不在 adapter 和 core 重复通知。相同内容的合法回刷也重新生成、执行写入并递增 revision，提交后同样通知，以便重试先前未送达的发布。
- HTTP 返回不等待 Fuse；异步重试、失败日志沿用既有机制。当前进程内队列不提供重启后必达，本次不扩展 durable outbox。

### 7.3 v2-only 范围

- 启用 Fuse 的目标部署统一走 v2，不按 Bot、is_support_a2a 或是否有 Card 切换版本。
- 默认值、显式配置、worker 装配、旧 visibility/offline 路径、发现／推荐客户端版本选择须一起审计，不能只改 PUT 路径。
- 采用：省略版本选择默认 v2；显式配置 v1 时在启用集成前清楚报配置错误，不静默回退。保持 `enabled=false` 的隔离能力。
- v2 失败不得 fallback v1；不做双写。不要为了本次需求修改 Fuse v1 服务对其他消费者的支持。
- 原 GroupCard 路径保留并回归；生产地址选择不等于本地／CI 允许真实联网。

## 8. AgentCard 管理链路的 Provider 批量回刷 REST 契约

### 8.1 请求

```http
POST /api/v1/collaboration/a2a/agents/agent-card:backfill
Authorization: Bearer <provider_admin_token>
Content-Type: application/json
```

```json
{
  "bot_ids": ["example_bot:example_owner", "another_bot:another_owner"]
}
```

- 新 REST 属于现有 AgentCard 注册／管理路由族，使用其 V1 HTTP envelope、Bearer 提取、请求边界与错误映射，不挂在 `/providers/{provider_id}/bots` 下，也不新增 SOFA RPC。
- **Provider 范围只从 Provider admin token 推导**，不接受路径／body 的 provider_id；Bot runtime token、下行 token、用户 Cookie 不能替代管理凭据。Provider 禁用／凭据失效按既有规则拒绝。
- 复用 `authenticate_provider_admin` 的 credential kind 验证，并检查 Provider 可用性。该认证本身不要求 StaticBearer；新回刷不照搬原生 Card 注册的 StaticBearer-only／default_owner／slug 准入，也不要求 Bot 已有有效 Card。身份感知 Provider 同样可使用自己的有效 admin token 管理所属 Bot。
- 新用例只做 Card 维护，不改变 Provider auth_mode、Bot connection_mode、所有权或运行时准入。不得直接复用先读现有 Card 的 public_record_by_id，也不得先注册新 Bot 以绕开查询限制。
- 不新增 legacy `/a2a/agents/...` 别名；规范管理路径足够。这里的 `/api/v1/collaboration` 是 BCS 对外管理 API 版本，与 BCS 下游只调用 **Fuse v2** 不冲突。
- bot_ids 中每项都是完整 BCS bot_uuid；不是 Backend 裸 ID，也不是表主键 id。
- 数组长度 1..=1000，非空字符串。结构／超限错误在任何 Bot 写入之前拒绝；不得截断前 1000 条后假装成功。
- 不接受跨环境参数、外部 Card JSON、catalog_labels、其他字段修复指令。
- 回刷名单由调用方选择支持 A2A 的 Bot；该操作本身就是显式模板生成请求，不要求历史记录已有 is_support_a2a 标记。
- Gateway 模式、Provider 归属、是否有 Card 均不能独立证明支持 A2A；不能把连接模式自动改成 gateway。模式与既有管理路径的兼容见第 10 节。

### 8.2 顺序、节流与事务

1. 整批鉴权和结构验证成功后按输入顺序逐条处理。
2. 逐条在服务环境内读取目标，校验未删除、actor_kind=bot、provider_id 归属。沿用 Bot Provider metadata 的归属语义：Plugin 不要求 Gateway 兼容绑定行；Gateway 要求有效且匹配的绑定。不把 Plugin 自动转换成 Gateway，不接受未知模式。写入条件／事务须复核归属、模式和删除状态，不能只信第一轮读取。
3. 从当前行的 name、bot_uuid、只读兼容解析的 bot_info.summary 生成并校验模板。
4. 单条短事务持久化 agent_card；不跨条目持有事务，不在事务内等待 Fuse 或 sleep。
5. 提交成功后维护缓存、通知异步 Fuse 队列，记录该条 DB 结果。
6. 该条失败记录错误并继续后续条目；不能因为生成失败而清空原 Card。
7. 每处理完 10 个输入项 `sleep(500ms)`，包含失败、相同内容和重复 ID 项；没有不足 10 条的额外尾部暂停。1000 项共 100 次暂停。
8. 无并发 fan-out，无多副本锁／分布式限流。重复 ID 按原序处理并各返一项，受相同批量上限和暂停计数约束。

1000 项暂停时间本身为 50 秒，另加数据库工作时间。客户端／网关超时需覆盖；不能把连接断开解释为整批回滚，也不引入后台任务框架解决超时。

单请求平均节流约束不代表每秒严格限速：存在连续 10 条小突发，多请求／多副本及独立 Fuse worker 的总体 QPS 不受该计数器统一限制。

### 8.3 允许写入范围

业务字段白名单只有 `agent_card`。

严禁回刷修改：name、bot_info（包括任何子键与形态）、catalog_labels、agent_card_url、provider_id、provider_bot_ref、connection_mode、visibility、user_visibility、status、agent_code、凭据、所有权、绑定或关系。

- 不直接复用现有全量 Card commit / configure / projection 写入，因为它们会同步多个业务字段。
- 不从页面快照写回任何状态或标签，避免覆盖并发修改。
- 用户已允许技术元数据例外：按既有 CAS 协议维护 agent_card_revision，允许数据库自动更新 gmt_modified／updated_at；其他业务字段保持不变，见第 12 节 D1。
- 即使生成内容与旧值相同，也执行 Card 写入并递增 revision，不做内容比较后跳过写入。正确维护 revision 的匹配更新应产生变更行；零影响行必须按受保护条件检查缺失、归属变化、并发冲突或版本耗尽，不直接返回成功。

### 8.4 返回

整批参数／鉴权无误且完成逐条处理时返回 HTTP 200；沿用 AgentCard 管理 V1 Envelope（code、message、data、request_id，traceId 按既有规则可选）。data.items 保持输入顺序。部分失败不回滚已成功的其他项。

```json
{
  "code": 20000,
  "message": "OK",
  "data": {
    "total": 2,
    "succeeded": 1,
    "failed": 1,
    "items": [
      {
        "bot_id": "example_bot:example_owner",
        "success": true
      },
      {
        "bot_id": "another_bot:another_owner",
        "success": false,
        "code": "BOT_NOT_ACCESSIBLE"
      }
    ]
  },
  "request_id": "<request-id>"
}
```

- success=true 仅表示该条重新生成的 Card 已写入并提交；无 fuse_synced、indexed 等状态。
- 不存在、其他 Provider 或其他环境的 Bot 对调用方采用统一不可访问错误，不泄露外部 Provider 数据；内部可记录安全诊断分类。
- 单条错误码为 `BOT_NOT_ACCESSIBLE`、`INVALID_BOT_INFO`、`INVALID_CARD`、`CONCURRENT_MODIFICATION`、`STORAGE_ERROR`；不得返回原始 SQL、token 或完整 bot_info。
- 批次级结构错误／鉴权错误沿用既有 AgentCard 管理 V1 错误 envelope，无任何写入；不要返回 Provider legacy 路由的另一套错误结构。
- 整个服务不可用／请求取消可能只完成前缀；不伪造未执行条目的成功。重试依靠当前 DB 状态幂等处理，不承诺 exactly-once。

## 9. 架构与职责

| 组件 | 责任 | 禁止 |
| --- | --- | --- |
| Backend（另一会话） | 判断并透传能力布尔值及既有 name/summary/身份 | 生成 Card、拼 tenant 第二次、直连 Fuse |
| BCS HTTP adapter | DTO／认证上下文／错误映射 | 解析历史 JSON 的业务策略、直接 SQL、逐条业务循环 |
| BCS application/core | 模板生成用例、回刷编排、权限与写入前提协调、提交后通知 | HTTP 框架依赖、环境变量读取、绕开已有授权规则 |
| Store / outbound repo port | 兼容读取、受保护的窄字段更新、单条事务、缓存一致性 | 借全量 Card 更新重写 bot_info 或 labels |
| Bootstrap/config | URL 环境选择、v2 配置验证、同一队列和策略注入 | 不同入口各自构造独立不可消费队列 |
| Fuse worker/client | 当前已提交状态重读、v2 PUT/DELETE、既有重试 | 决定引擎支持性、替回刷等待索引完成 |

JSON 解包／模板构造保持纯函数；新增回刷用例通过 Service API 暴露，在既有 application → core → outbound port 分层落地。不为了本次任务引入新的跨服务架构。

## 10. 相邻行为与风险控制

- 既有 Card 管理使用 revision CAS；不允许以“仅改一个字段”为由绕过并发协议，见 D1。
- 普通 Card 管理部分路径限定 Gateway。新模板逻辑不得调用带此限制的旧 helper 后悄悄修改 connection_mode，也不得为了插入模板删除旧 API 的准入条件。需要测试 Provider 绑定的不同模式与 is_support_a2a 组合，明确新路径只维护文档而不扩张原有执行权限。
- 若已有 agent_card_url，本次仍直接生成并覆盖 Card，不清空 URL、不增加来源冲突检查。后台 URL refresh 仍按既有机制工作，之后可能再次更新 Card；本次不引入持久模板所有权或停用刷新机制，见第 12 节 D2。
- 既有接口归一化、Card REST 更新、目录搜索和 generic capability 投影均应读取到一致的已提交 Card；空 description 必须在这些消费边界可接受。
- 把 Card.name 生成正确还不够：Fuse 当前会优先采用控制面 name，正常资料更新必须同步维护该来源。
- 本次允许空 description 不意味着任意损坏 bot_info 可归一为空对象，也不授权历史数据清洗。
- 无条件模板覆盖只指不依赖旧 Card 内容，不取消错误传播、Provider 隔离、软删除保护、revision CAS、缓存更新和新 Card schema 验证。

## 11. 验收标准

详见 [tasks](tasks.md)，最低通过条件：

1. 创建和修改均有缺省／false／true 请求测试；true 正确更新名称和空／非空简介。
2. 两种 bot_info 输入生成等价 Card，回刷后原始 bot_info 字节不变。
3. labels SQL NULL 读取 `{}`；非空标签原样保留；回刷不写任何禁止业务字段。
4. 空 description 从校验、DB、读取一直走到 Fuse v2 发布成功，不只验证 REST 200。
5. tenant 原值保持；环境选择 PRE 与其他环境有测试，CI 无真实生产网络调用。
6. 状态单独变更仍同步；普通无 Card Bot 发基础目录；完整 Card 发完整内容；旧 v1 零调用。
7. Provider token 及逐条归属、删除／转移并发保护、失败传播、重复请求重新生成写入均验证；内容相同不等于 revision 不变。
8. 1000 个输入可接受、1001 在写入前拒绝；每 10 项含失败 sleep 500ms；最大同时处理数为 1。
9. DB 成功而 Fuse 不可达时接口仍按 DB 成功返回，失败可由既有异步日志观测。
10. 第 12 节已确认决策有对应回归；发布顺序和执行回刷授权单独确认。

## 12. 已确认决策（2026-12-15 补充）

本节替代初稿 D1/D2 的待决建议。用户明确确认：允许 revision 自增和数据库自动更新时间戳；每次更新都直接生成 agentcard 并写入，不考虑相关字段已有内容。

### D1：允许技术元数据变化，业务写入范围不扩大

- 回刷业务字段仍只改 agent_card，同时按既有 CAS 协议维护 agent_card_revision。
- 允许数据库自动更新 gmt_modified、updated_at；不为保持旧时间而增加反向恢复时间戳的写入。
- 初次写入与后续更新遵守既有 Card revision 初始化／递增规则；每次成功写入都产生新 revision，包括内容相同的重复生成。
- 保留并发版本冲突和版本溢出保护；不是“忽略旧内容”就能忽略 revision 或 Provider／环境／删除状态。

### D2：每次直接生成并覆盖整个 agent_card

- 适用于请求未提供显式 Card 来源且 is_support_a2a=true 的创建／资料修改，以及显式回刷；不改变 false／省略和纯状态修改不生成模板的既有约束。
- 不区分没有 Card、旧模板 Card、非模板 Card、URL 来源 Card、损坏旧 Card或内容相同的 Card；均从当前业务资料和模板生成并写入。
- 不需要解析旧 Card 才能覆盖，不做模板归属识别、旧内容合并、旧扩展字段保留、来源冲突拒绝或“内容相同就跳过”。
- 旧 Card 中不属于新模板及既有 interface normalization 输出的内容将被替换；这是明确的整文档覆盖，不是 JSON patch。
- 仅忽略旧 Card 内容对本次生成的影响。当前 name、bot_uuid、bot_info.summary 仍是生成来源；bot_info 两种形态仍须正确解析且不重写，非法来源数据仍报错。
- 回刷不修改 agent_card_url、catalog_labels 等其他业务字段。非空 agent_card_url 不阻止覆盖，也不被清空；后续 URL refresh 若提交成功，仍可按既有 revision 协议更新 Card，本次不改变其生命周期。
- Provider 认证、权限／归属、服务环境、未删除检查、新 Card 校验、CAS、提交后缓存和 Fuse 通知仍必须执行。

### D3：本次 BCS 范围与宿主入口（已确认方向）

- Backend 由另一会话负责；BCS 对旧请求保持默认 false，新增 true 行为不改变原有请求的必填字段和响应结构。
- 回刷放在 AgentCard 注册管理链路，使用 §8 的集合操作路径与 token 推导的 Provider 范围。
- TeamClaw 内部宿主应通过同一公共 REST 链路提供接口，不限定 standalone。宿主引入包含实现的公共依赖版本并发布后，Provider admin token 可处理本环境所属的存量 Bot；无绑定／跨 Provider 不在授权范围。
- 必须有宿主集成验证：真实 V1 router + token 认证 + 历史无 Card 读取 + 窄写入 + 同一消费队列；仅编译公共库或 mock facade 不算宿主验收。
- 当前静态宿主装配复用公共运行时；目标环境部署 SHA、路由网关暴露、有效凭据、URL／Fuse 配置、请求超时尚未在线验证，不宣称当前已可调用。

### D4：switch-bot 本次不覆盖（用户已确认）

- `POST /providers/{provider_id}/delivery/switch-bot` 本次不增加 is_support_a2a，也不增加模板生成逻辑，其补注册分支同样不覆盖。
- 本次新增可选参数的资料入口仅为 `POST /providers/{provider_id}/bots` 和 `POST /admin/bots/onboard`。
- 保留 switch-bot 既有绑定、补注册及已有同步行为；共享组件改造不得使该路径隐式进入模板生成。
- 此决议替代此前建议纳入补注册场景的提议，不作为实施阻塞项；符合回刷授权条件的 Bot 仍可通过独立批量回刷接口处理。
### D5：显式 Card 来源优先（用户已确认）

- Provider 注册请求提供 agent_card 或 agent_card_url 时，忽略 is_support_a2a，直接使用显式来源，不主动拼装模板。
- agent_card_url 仍按现有 URL 流程取得并校验 Card，不将 URL 字符串当作 Card 内容；显式来源失败不 fallback 模板。
- 不因“显式来源 + true”组合本身拒绝请求；来源互斥、合法性、权限及存储规则继续沿用现有契约。
- 本决议替代上一版“拒绝歧义请求”的建议；不改变数据库已有 Card／URL 的 D2 覆盖规则，也不改变回刷仅写 Card 的范围。

§8 路径与逐条响应是本轮提出的具体协议方案；不再把 Backend 能力白名单作为本次实施待决项。

## 13. 交付状态

本文及配套文档只是改造提案，不代表代码实现、测试通过、CI、合并、部署、配置生效或回刷完成。没有新增 schema migration 的既定需求；is_support_a2a 为请求参数。发布／回刷操作必须在后续明确授权后执行。
