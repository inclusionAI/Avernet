# context_collab 多协作模式与协作 DSL 技术方案

## 0. 文档记录

| 项目 | 内容 |
| --- | --- |
| 状态 | **公共可选引擎已实施 / 本地验证通过**；2026-12-08 用户授权开发测试；部署与真实宿主/目标数据库验收未执行，见 [实施记录](implementation.md) |
| 日期 | 2026-12-07 |
| 所属模块 | Backend `core/task/context_collab`；L6 定义产品协作配置，L5 执行方法组合，L4 提供 Task 与任务交接原语 |
| 源码基线 | `68e0124da9b3cec41790e5522b9e72a7d0f2c93f` |
| 配套文档 | [现状与证据](research.md)、[实施与验证计划](plan.md) |
| 架构约束 | [架构宪法](../../../../docs/arch/arch.rules.md)、[CI 约束](../../../../docs/arch/ci.enforce.md)、[Context Boundary](../../../../docs/arch/context-boundary-format.md)、[Protocol tests](../../../../docs/arch/protocol-contract-tests.md) |
| 当前领域契约 | [context_collab](../../src/agentclaw/community/core/task/context_collab/README.md)、[L6](../../src/agentclaw/community/core/task/context_collab/l6_products/README.md)、[ProductProfileService](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md)、[L5](../../src/agentclaw/community/core/task/context_collab/l5_methods/README.md)、[关系存储](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md) |
| ADR 关系 | 已检查仓库/Backend ADR 索引，暂无直接约束协作 DSL 的已接受 ADR；本提案不替换已接受决策、不覆盖现行契约 |

**实施状态补充（2026-12-08）**：设计正文保留决策语气，§14 为 2026-12-07 文档交付历史；当前实现、执行证据及范围限制以 [implementation.md](implementation.md) 为准，不把本地测试当成线上能力。

**阅读约定**：第 1 节的“现状”有源码依据；后文全部是拟新增设计，不代表已有能力、已通过测试、已部署或 skill 已激活。拼写统一为 `swarm`、`current_worker`、`attempt`；需求中的 `swam/warm/worer/attemp` 按此解释。领域文档使用“协作模板”，对应用户所说“协作模版”。

## 1. 目标、非目标与兼容性红线

### 1.1 目标

1. L6 新增 **CollaborationTemplate（协作模板）** 和 **CollaborationDSL（协作 DSL）**；系统定义/产品自定义模板都以同一 DSL 描述。
2. 提供 `workflow`、`relay_central`、`relay_distributed`、`open_discuss` 四个内置模板；支持带参数模板或直接自定义 DSL。
3. **不新增产品 API**；复用 `ProductProfileServiceProtocol`，在 `create_product_profile` 与 `create_product_collet` 各追加一个可选 `collaboration` 参数，支持协作模板或自定义 DSL。Profile 保存默认配置，Collet 可指定本实例配置，创建时冻结最终执行定义。
4. 独立、可恢复的 DSL 执行路径支持方法间顺序、并行、映射、嵌套，而不只是四个模式的 switch。
5. 保持 `Collet → ColletRollout → StageRollout` 三层；新增独立 Task 和持久化 TaskDispatch，分离目标与执行尝试。
6. 多根 rollout 一开始生成不同 content；总体干预延伸对应根链，精确 Stage 干预替换 Task；查询返回每条根链各自最新 head。
7. **所有新任务指令由 L4 `TaskHandoffPayload` 统一承载**，按执行权限和模式渲染；其中依赖查询、产物上报、异常上报和下一棒规划的 **skill 名称通过平台配置绑定**，不硬编码到模板或 renderer。
8. 新增 **`ac_context_collab_collaboration_template` 协作模板表**，统一持久化系统定义和产品自定义模板；以 `origin` 区分来源，以产品归属隔离自定义模板。

### 1.2 现状与不能直接套用的部分

当前 ProductProfileService 的创建入口固定接收 `name/stages`，内部选择 `MultiRollout NEST Swarm`；现行 config@1/@2 是封闭结构。当前关系存储、交互、查询和 G2 围绕单个 `current_rollout_id` 工作；其默认预算与本提案的初始多根、最大根数 5 不是一回事。

`ac_context_collab_task` **已经存在**，承载旧 L4 Task authority。TaskHandoffPayload 当前未定义。逐项源码和测试阅读证据见 [research.md](research.md)，不把历史 spec 的“已实现”直接当成本提案的能力。

### 1.3 红线与非目标

- 不新增独立产品 Service API、HTTP 路由族或平行 DTO 体系；仅在既有两个创建方法及其请求体增加可选 `collaboration` 参数。保留旧调用的参数顺序、必填性和行为，旧 `ProductProfile` 四字段模型、默认 composition、config@1/@2 codec、状态机及旧实例的 `all_rollout` 语义不变。
- 不把旧 Profile 自动解释为 DSL；不转换运行中的旧 rollout，不让新旧 worker 同时操作一个 Collet。
- 不在旧执行器上加三个 planner 分支后宣称“新实现”；新增编译器、执行器、运行态模型和仓库。
- 可复用类型一致的 L1/L2/L3、Artifact、G1 授权 hook 和数据库能力；不复用旧 RuntimeSnapshot 作为新写 authority。
- 不引入 Python/JavaScript eval、任意代码 DSL、跨租户招募、任意 URL 调用或自动放宽权限。
- 不在本次文档改动中实施模板管理 UI、skill 发布、迁移、真实 Bot 调用或宿主调度。
- 本方案是 Backend 模块内的新可选协议。新的 runtime schema 与现行“五业务表、不持久化 Stage attempt”的约束**仅在显式新引擎中演进**，不宣称已经修改现行存储契约。

## 2. 总体架构与领域分层

```text
现有 ProductProfileServiceProtocol / 现有产品 HTTP 路径
  │ create_product_profile(name, stages, *, collaboration=None)
  │ create_product_collet(profile_id, content, *, collaboration=None)
  ▼ L6，ProductProfileService 统一门面
  ├─ 最终为旧定义 → 原 codec / 原执行实现（行为不变）
  └─ 最终为协作模板或 DSL → 新定义解析与内部执行实现
CollaborationTemplate + CollaborationDSL + DslProductProfile
  │ 模板展开 / 参数校验 / DSL 编译 / 产品准入 / 冻结定义
  ▼
CollaborationProgram（L5-owned typed IR，不含 L6 对象）
  │
  ▼ L5，新 collaboration runtime
Durable interpreter ── Method executor registry
  │                    ├─ multi_rollout / sequence / parallel / map
  │                    ├─ swarm + static_dag / agent / current_worker
  │                    └─ open / single / group
  ▼ L4
CollaborationTask + TaskDispatch + TaskHandoffPayload + Artifact/报告事实
  │
  ▼ L1/L2/L3 capabilities / G1–G4 约束
规划 Agent、Bot 搜推、公开招募、会话/群组、产物、发送/查询/取消
```

### 2.1 职责与新增模块建议

| 所在层/目录（拟新增） | 职责 | 不做什么 |
| --- | --- | --- |
| `l6_products/collaboration_dsl/` | Template/DSL 值对象、参数展开、编译到 L5 IR、Profile config@3 codec | 不执行 Bot、不向 L5 传 ProductProfile 或 L6 AST |
| 现有 `l6_products/product_profile_service/` | 在现有 Service API 增量接收 collaboration；授权、定义选择/继承/实例覆盖及持久化 engine 分流，复用现有查询/交互方法 | 不新增对外 API，不复制 L5 状态机，不把 DSL 送入旧 codec/执行器 |
| `l6_products/collaboration_runtime/` 内部适配（拟新增） | 模板仓库选择、准入/skill 解析、新引擎 UoW 与结果投影；由统一门面调用，管理工具复用内部仓库 | 不作为第二套产品 Service API/HTTP 路由，不反向调用 delivery |
| `l5_methods/collaboration_runtime/` | IR、执行 journal、方法组合/规划策略、调度、预算、恢复和报告协调 | 不 import L6、HTTP、DI 或具体 provider |
| `l4_context_primitives/` 新类型及窄仓库契约 | Task/dispatch 身份与生命周期、Handoff、报告和目标 revision 的基本不变量 | 不解析 DSL、不选择模板或 planner |
| L6 persistence adapter / `core/repository/` 对应持久化边界 | 产品树、L5 journal 与 L4 Task/dispatch 的跨对象事务适配 | 不定义另一个编排循环、不通过旧 repository 写新状态 |
| `di/modules/task/` | 按验证过的配置注入新/旧服务与能力、注册 worker 生命周期 | 不让 core 读取环境或选择具体实现 |

L4 的 trace 中可以携带 rollout/stage 的**标量关联 ID**，不 import L5 StageRollout 类型。跨层事务由上层 UoW 适配，L4 不反向调用 L6。纯 parser、归一化和 renderer 是内部实现，不为每个函数创建 Protocol。

### 2.2 契约分类

- **Service API**：复用现有 `ProductProfileServiceProtocol` 的创建、查询、审核和交互方法；两个创建方法仅追加一个可选参数。调用方向仍为调用者 → core，不新增另一套产品 API。模板登记/发布采用受控内部管理命令；skill 上下文、报告和 next 通过既有 skill 接入承载版本化命令并校验，不因此另建产品路由。
- **L5 内部执行契约**：typed IR、method executor、journal/预算仓库；只在真实替换/持久化边界声明 Protocol。
- **Plugin API / 出站能力**：规划、候选 Bot 搜推/身份解析、公开招募、群会话、投递/观察/取消、可信产物校验。先复用语义一致的已声明端口；不一致才新增窄能力，并配 consumer↔Protocol 测试。
- G1 授权和审计走现有 hook 扩展机制；不让模板、planner、worker 自行授权。

## 3. L6 定义态：模板、DSL 与 ProductProfile

### 3.1 CollaborationTemplate

模板是不可变、精确版本的协作定义，不是运行中的流程：

```text
CollaborationTemplate
  template_id: string                 # workflow / relay_central / ... / 产品命名
  version: string                     # 精确版本，不支持 latest
  origin: system | product_custom     # 系统定义 / 产品自定义，必填
  owner_product_key: string           # system 为空字符串；product_custom 为非空产品键
  parameter_schema: TypedParameterSchema
  dsl: CollaborationDSL               # 可带受约束的参数引用
  required_capabilities: CapabilityRef[]
  digest: string                      # 模板定义规范化摘要
```

**系统定义和产品自定义模板均存储于新增的 `ac_context_collab_collaboration_template` 表**，分别使用 `origin=system` 与 `origin=product_custom`。公共仓库中的四个版本化系统定义是显式初始化的数据包，不是运行时 fallback catalog；`ProductProfileService` 的 DSL 内部分支通过注入的 L6 `CollaborationTemplateRepository` 按 tenant/env、来源、产品归属、逻辑模板 ID 和精确版本读取数据库行。缺表、缺版本、摘要不符或状态不允许时明确失败，不回退代码常量或静默选择 latest。

系统模板的四个初始逻辑 ID 为 `workflow/relay_central/relay_distributed/open_discuss`。产品自定义模板通过受控内部管理命令登记、校验和发布，复用同一 DSL、值对象、编译器与精确版本规则；不能修改系统模板或以同名记录覆盖系统定义。用户 inline DSL 仍可直接保存在 ProductProfile 的自定义配置中，不自动登记成可复用模板；“选择产品自定义模板”和“使用 inline DSL”是两种不同入口。模板的持久化字段、归属、初始化、版本与下线规则见第 10.2 节。

参数有类型、必填性、默认值、有限上界与允许枚举；未知参数、重复参数、隐式类型转换都拒绝。模板参数只能绑定到 AST 参数位置，**不能做字符串替换或注入额外 DSL**。

### 3.2 CollaborationDSL

```text
CollaborationDSL
  language: context-collab-dsl
  version: 1
  source: string                      # 用户可读表示
  canonical_ast: Expression            # 同 source 语义一致的受限 AST
  semantic_digest: string              # AST + 绑定参数 + 方法/策略版本
```

source 是作者输入，AST/IR 是确定性派生物，不是第二个可编辑 authority。入库时校验三者一致；读取不一致即拒绝执行，不选择“看起来可用”的一份。模板、手写 DSL 都进入同一个编译管道。

### 3.3 新 ProductProfile 的选择联合类型

新配置仍存入 `ac_context_collab_product_profile.config`，但使用**新 schema 和新模型** `DslProductProfile`，不增加旧 dataclass 的可选字段：

```text
CollaborationSelection = TemplateSelection | InlineDslSelection

TemplateSelection:
  kind = template
  origin: system | product_custom     # 显式选择命名空间，不按同名优先级猜测
  owner_product_key                   # 服务端根据 origin 与产品上下文解析并冻结
  template_id + template_version + template_digest
  template_record_id                   # 解析后的模板表物理主键，不替代逻辑 ID
  parameters

InlineDslSelection:
  kind = dsl
  language + language_version + source
```

新增参数 `collaboration.product_key` 显式承载稳定的产品命名空间（方法本身不另加 product_key 参数），并通过 G1 hook 核验调用者的产品权限，保存到 config@3 与定义快照；它不是展示名、单个 Profile 版本 ID，也不引入新的产品实体或注册表。具体产品键由宿主授权绑定，缺少可验证的归属绑定时拒绝产品自定义模板操作，不能把请求字符串本身当权限证明。同一产品键下可有多个不可变 Profile，避免为了登记模板先依赖一个 Profile、再由该 Profile 反向引用模板的创建环。旧 Profile 不增加该字段或推断回填。

调用者用 `origin + template_id + template_version` 显式选择模板；服务端将 `owner_product_key` 解析为 `system` 对应的空字符串，或 `product_custom` 对应的当前已授权 `product_key`，再从当前 tenant/env 的模板表读取 `template_record_id/template_digest`。精确引用、来源/归属及完整定义快照写入 Profile；不接受请求体另指定其他产品的 owner 来越权。若调用者额外提供 record ID/digest，必须与解析结果一致，不能借物理 ID 跨 tenant/env/产品取模板；不存在时不从另一来源找同名替代。

两者必须恰好一个；不能同时提供模板和 DSL，也不能都不提供。Profile 行增加的 `execution_engine=collaboration_dsl_v1` 是查询/装配路由标识，**不是参数中的可执行类名**。

模板示例（新 config 的逻辑结构）：

```yaml
schema: product-profile/config@3
execution_engine: collaboration_dsl_v1
product_key: todo
collaboration:
  kind: template
  origin: system
  template_id: workflow
  template_version: "1"
  parameters:
    max_rollout_num: 5
    initial_rollout_num: 5
bindings:
  workflow:
    stages:
      - name: design
        executor: {method: single, candidates: [bot-a, bot-b]}
        depends_on: []
        acceptance: [方案覆盖验收标准]
      - name: implement
        executor: {method: single, candidates: [bot-c]}
        depends_on: [design]
        acceptance: [实现并验证方案]
# 实际持久化还必须含 resolved_definition：精确模板快照、完整绑定参数、
# origin/owner_product_key、template_record_id、canonical AST/IR、方法版本、能力/逻辑 skill 操作协议
# 与 digest；实际 skill 名称在 Collet 准入时由平台配置解析，此处不手写派生字段。
```

选择产品自定义模板时，设置 `kind: template`、`origin: product_custom` 并指定其逻辑 ID/精确版本；其 owner 由当前 `product_key` 解析，仍需提供模板参数。下面是独立的 inline 自定义 DSL 示例，不创建模板表记录：

```yaml
schema: product-profile/config@3
execution_engine: collaboration_dsl_v1
product_key: todo
collaboration:
  kind: dsl
  language: context-collab-dsl
  language_version: 1
  source: |
    multi_rollout(
      open(min_participants=2, max_participants=4)
      --> parallel(single(), group(completion="all")),
      max_rollout_num=2
    )
bindings: {}
```

同一招募结果在 `parallel` 两分支中只读共享，但执行使用独立 Stage/Task/session；不把一个回复当两个分支的执行事实。

### 3.4 复用既有创建方法，仅增加一个可选参数

在现有 `ProductProfileServiceProtocol`、实现与 API re-export 上增量演进，**不新增独立产品服务或 URL**。拟定输入签名如下（仅展示输入增量，结果兼容见本节末尾）：

```python
async def create_product_profile(
    self,
    name: str,
    stages: YAML,
    *,
    collaboration: CollaborationOptions | None = None,
): ...

async def create_product_collet(
    self,
    profile_id: int,
    content: str,
    *,
    collaboration: CollaborationOptions | None = None,
): ...
```

旧位置参数保持原样；新增参数 keyword-only、默认 None。既有 HTTP `ProfileCreate` / `ColletCreate` 各增加同名可选字段，继续使用 `/api/v1/collaboration/task/products/profiles` 和 `/api/v1/collaboration/task/products/collets`。参数值对象是现有契约的扩展，不是新增 API；不要求旧调用者补字段。除明确的 collaboration 字段外，未知键仍拒绝。

```text
CollaborationOptions
  selection: CollaborationSelection | None  # 第 3.3 节的模板/inline DSL 联合类型
  product_key: string | None                # 产品命名空间，受 G1 核验
  bindings: TypedInputBindings | None       # 完整绑定文档，不做隐式深度 merge
  request_id: string | None                 # 仅 DSL Collet 创建的可选幂等键
```

`selection` 内仍以 `kind=template|dsl` 区分，不能同时提供两种定义；模板包含精确版本与完整参数，DSL 包含语言/版本/source。非 None 的 collaboration 不能是空对象；selection 省略仅用于下述 config@3 Collet 的默认继承，Profile 创建仍须显式选择。`selection` 写入 config@3 的 `collaboration` 字段；product_key、bindings 写入对应顶层字段，request_id 只属于创建收据，不进入模板/定义语义摘要。请求体不能提交 resolved_definition、IR、skill 凭据或任意 engine 值。

**Profile 创建：**

- 新名称且 `collaboration=None`：完整保留现有 name/stages → 默认 MultiRollout NEST Swarm → config@2 的路径，既有候选 skill 预装通知行为也不变；不写 DSL Task/dispatch 状态。
- `collaboration` 非空：selection 与经授权的 product_key 必填，校验模板/DSL 后保存 config@3，执行引擎固定为 collaboration_dsl_v1；不调用旧配置编译/解码器解释新定义，也不把新版 Handoff skill 绑定当旧预装通知已完成。Profile 创建不执行任务，所需真实能力在 Collet 准入检查。
- `stages` 仍是既有必填参数，不另改为可选。DSL 模式如使用静态 workflow，可由非空 stages 解析为新定义的 workflow 绑定；若改由 bindings.workflow 提供，则 stages 必须为空，禁止两份可编辑 workflow authority。动态 DSL 不需要静态 DAG 时允许 stages 为 `""`，由现有请求模型按 collaboration 模式做条件校验；legacy 分支仍要求原有合法、非空 stages。两种情况都由 DSL 编译器验证缺失/多余绑定。
- 保留当前 tenant/env/name 幂等身份，不额外增加 Profile 创建 UUID 参数。collaboration=None 命中旧 Profile 时仍按原契约返回已存对象、忽略替换 stages；命中 DSL Profile 时返回其冻结定义，不调用旧 decoder/候选通知。显式 collaboration 命中同名 DSL Profile，只在规范请求与已存创建定义一致时返回；不同定义报 definition-conflict，显式 DSL 命中同名旧 Profile 报 engine/name-conflict，不覆盖或自动升级。Profile 创建传 request_id 拒绝，不能伪装成另一套幂等协议。

**Collet 创建：**

| Profile 定义 | collaboration 参数 | 最终行为 |
| --- | --- | --- |
| config@1/@2 | None | 原创建/准入/单 current 运行路径，保持全部旧行为 |
| config@3 | None | 继承 Profile 冻结的协作配置，进入新 DSL 实现 |
| 任一受支持 Profile | 含有效 selection | 使用本次明确指定的完整模板/DSL，进入新 DSL 实现；仅覆盖本实例，不回写 Profile |
| config@3 | selection=None，含 bindings 或 request_id 等有效选项 | 继承 Profile selection；应用明确的绑定文档/创建选项，进入 DSL 实现 |
| config@1/@2 | 非空但没有 selection | 拒绝：旧 Profile 没有可继承的 DSL 默认值，不能由空对象/单个 request_id 猜测执行模式 |

- 覆盖规则是**本次 selection 优先，否则继承 Profile 默认值**，不是把两份 DSL 或模板参数逐项拼接。bindings=None 时继承 Profile 中的完整绑定文档（旧 Profile 可提供经纯解析的 stages 默认绑定）；非 None 时视为完整替代文档，缺失/额外绑定在写入前拒绝。更换模板/DSL不能跳过对应参数与输入类型校验。
- config@3 的 product_key 默认继承且不允许借实例覆盖改成其他产品；旧 Profile 的显式 DSL 覆盖需在 collaboration 中提供经授权的 product_key。所有路径仍校验基础 Profile 的 tenant/env、读取/创建权限和 ONLINE 状态，不能用覆盖参数复活 OFFLINE Profile、跨域引用模板或更改 owner/权限。
- 继承配置使用 Profile 已冻结的模板定义，不因模板后续 OFFLINE 重新解释；显式选择本次模板则按新的 ONLINE 选择执行。新 Collet 记录 base_profile_id、基础配置 schema/digest、selection_source=profile|collet_override、有效 selection/绑定/IR，冻结后不回读实时配置。
- 显式协作配置也可用于旧 Profile 下的**新** Collet；这不迁移旧 Profile 或旧 Collet。Collet.engine 由最终有效定义决定，后续查询/交互/worker 按该 Collet 的持久化标识分流，**不能仅凭父 Profile.engine 推断实例引擎**。已创建 Collet 的引擎不可改变。
- 原方法没有调用者幂等键，不能宣称所有 create_product_collet 调用都具备跨请求幂等。仅在 DSL 路径提供 collaboration.request_id 时，按 tenant/env/可信 actor/profile_id/request_id 保存创建收据；同规范请求重放返回原 Collet/根，改变 content/选项冲突，优先检查收据、不因实时模板/skill 配置变化重新创建。不提供时每次独立调用可创建新 Collet，与既有调用方式一致；服务端 operation_id 不能冒充调用者重试键。

**结果与后续操作：** 方法名、HTTP URL 与 Envelope 不变。旧定义继续返回原 ProductProfile/Collet/ColletRollout 及旧字段和值；DSL 定义使用带 schema/engine 判别的结果分支，在现有 Protocol 的返回类型和已有 response codec 中显式建模、测试。内部保留 DslProductProfile/DSL 状态投影，不为任意 DSL 伪造一个旧 MethodCompositionTemplate，也不把新状态塞进旧 StatusEnum。不能宣称任意 DSL 可不经契约演进直接通过旧 asdict/strict decoder；实施需在同一接口的 encoder/schema 中增加判别分支，而不是新增一套 DTO/路由。

### 3.5 创建、冻结与兼容行为

- 既有两个创建方法的 DSL 分支验证定义；新 Collet 再验证运行能力、身份、预算以及平台配置的 skill 名称/精确版本与操作协议，缺失则在业务写入前失败。
- config@3 继续遵循现有 config TEXT 的完整序列化 **65535 UTF-8 字节**上限；大定义拒绝，不静默截断。
- DSL Profile 的已发布定义不可原地修改；变更创建新 Profile 身份。既有 update_product_profile 对旧定义不变；同一方法处理 DSL 定义时只允许其声明过的生命周期/展示字段变更，不把 DSL config 重写成 config@2，不新增另一套更新 API。
- Profile 冻结模板定义和逻辑操作协议，但不把实际 skill 名称写死在模板/DSL 中。Collet 从本次解析出的最终协作定义和同一版本的平台配置冻结 execution_snapshot：基础 Profile 来源、覆盖来源、resolved template/DSL/IR、输入/静态 DAG、方法版本、执行参数、实际 skill 名称/精确版本/来源引用及配置摘要、硬预算和绝对 deadline。后续执行与查询不再回读可变 Profile config、模板行或实时 skill 配置。
- 同一门面按持久化 schema/engine 调用各自 codec 和内部实现；未知 schema 或缺少能力明确报错，不回退旧 MultiRollout。旧 worker/G2 必须排除 DSL Collet，包括挂在旧 Profile 下的显式覆盖实例。

## 4. DSL v1：语法、类型、组合与扩展

### 4.1 表达式语法

下面是语法轮廓，实际 parser 应有位置化错误与严格的字符串/数字 lexer：

```ebnf
expr       = call, { "-->", call } ;
call       = identifier, "(", [ argument, { ",", argument } ], ")" ;
argument   = [ identifier, "=" ], value ;
value      = expr | literal | reference | list | object ;
list       = "[", [ value, { ",", value } ], "]" ;
object     = "{", [ string, ":", value, { ",", string, ":", value } ], "}" ;
reference  = "$", identifier, { ".", identifier } ;
literal    = string | finite_number | "true" | "false" | "null" ;
```

- `a() --> b() --> c()` 规范化为 `sequence(a(), b(), c())`；嵌套在参数中的链也适用；方法名全部小写。
- 引用只能访问已声明的模板参数、输入绑定或词法上下文，不访问环境、磁盘、Python 属性或任意对象。
- `single|group|open` 是需求中的“可选模式”说明，**不是 DSL 并行/随机选择运算符**。具体字符串表示固定模式，字符串列表表示 planner 允许选择的有限集合。
- 严格禁止 eval、函数导入、可执行插值、递归引用；未知方法/参数/版本拒绝，不能忽略后继续执行。

### 4.2 typed IR 与输入输出

L6 AST 经类型检查编译为 L5 `CollaborationProgram`。每个节点带稳定 `node_key`、方法精确版本、输入/输出类型、参数、预算和能力约束。运行 invocation key 为 `(Collet, 根链/代次, node_key, fanout path)`；名字相同不代表同一次调用。

节点实际消费不可变的 typed ExecutionFrame（冻结的 Goal/TaskSpec、词法输入绑定与前一步结果）。下表写的是方法主要读写值，不意味着 `open` 会丢掉原始任务；`sequence` 编译时必须生成显式 input mapping，例如将 ParticipantSet 绑定到下一节点的 participants，同时保留冻结 TaskSpec。缺失映射或非法引用在编译时拒绝，不靠运行时猜测字段。

| 方法/运算 | 主要输入 → 输出 | 语义 |
| --- | --- | --- |
| `open(...)` | RecruitmentRequest → ParticipantSet | 发布/收集/准入，形成经授权的冻结 roster；**不是执行任务** |
| `single(...)` | TaskSpec + 可选 ParticipantSet → ExecutionResults | 无 roster 时指定/搜推选一个 Bot；有 roster 时每个 Bot 独立回复，映射成多个 single Stage，每 Stage 一个 Bot/Task |
| `group(...)` | TaskSpec + ParticipantSet → ExecutionResult | 一个 group Stage/Task，固定成员进入真实群会话，聚合成员完成证据 |
| `swarm(...)` | Goal + 可选初始执行者 → ExecutionResult | planner 产生/激活有限 Stage 图，通过对应执行方法完成 |
| `multi_rollout(body, ...)` | Goal → CandidateResults | 克隆有限个隔离输入执行 body，收集各候选结果 |
| `sequence(a,b,...)` / `-->` | A→B、B→C → A→C | 前一步成功后的 typed output 经声明的 input mapping 注入后一步 |
| `parallel(a,b,...)` | 同一输入 → 有键结果集合 | 共享只读输入、隔离执行；默认 all 成功才成功；失败不丢弃已成功证据 |
| `map(body, items=...)` | 有限列表 → 结果列表 | 每项独立执行 body，必须声明最大 items 和并发上限 |

`single()` 的 roster fan-out 等价于有界 `map(single_for_one)`；不破坏“single 每节点单 Bot”。`open --> swarm(current_worker)` 只能消费唯一已准入首棒执行者；`open --> group` 消费冻结 ParticipantSet。类型不匹配在编译/动态提案落库前拒绝，不能把招募结果直接当 Artifact。

`swarm` 可声明 `stage_body=<expr>`，其类型必须是 `TaskSpec → ExecutionResult(s)`。未声明时由 `stage_mode` 选择 single/group/open 的标准执行体。显式 stage_body 与 stage_mode 不能同时作为两个 authority。这样自定义 DSL 能把 sequence/parallel/有界 multi_rollout 嵌入 Stage，而不是只允许固定 `MultiRollout NEST Swarm`。

### 4.3 嵌套与物理三层结构

- **产品级 rollout 边界**：根表达式为 `multi_rollout` 时，直接候选物化为多条 ColletRollout 根；根不是 multi_rollout 时隐式只有一条根。
- 嵌套的 multi_rollout 保持相同的候选执行/收集语义，但其候选是**根 rollout 内的 method invocation**，记录在 journal 中；其执行 Stage 展平在所在 ColletRollout 下，以 node/fanout path 区分。
- 不把嵌套调用创建成“ColletRollout 的子 ColletRollout”，不新增第四级表；也不让内部候选混进产品级 `predecessor_id=NULL` 根集合。
- Stage 拓扑按 node path 与依赖引用重建，不靠 Stage 名称或行 ID 推导顺序。不同嵌套分支可用相同展示名，但不能用同一 invocation/stage key。
- 顶层多根与嵌套候选均需独立 workspace/session/output namespace；合并通过显式结果引用，不共享可变上下文。

### 4.4 有限扩展，不是任意代码

`MethodExecutorRegistry` 在 DI 中按 `(method, version)` 显式安装 executor、参数 schema、I/O 类型、预算计费及恢复协议。新增方法需同时增加声明与契约测试；DSL 不能通过名字 import 类。v1 不支持无界 while、递归和任意条件代码；后续 branch/reduce 等运算通过语言/IR 版本演进，旧冻结程序继续使用原语义。

编译时检查 source 字节/深度/节点数、引用循环、DAG、fan-out 乘积、并发、Stage/Task revision/dispatch 总数与 deadline。任意组合都受 Collet 全局硬上限约束，局部上限不能通过嵌套乘法逃逸。超预算定义在入库前拒绝；运行时动态规划同样再次校验。

## 5. 四个模板与执行语义

### 5.1 模板 DSL 总览

以下是可读表示；`$...` 是声明过的模板参数/绑定引用：

| 模板 | DSL |
| --- | --- |
| `workflow@1` | `multi_rollout(swarm(planner="static_dag", stage_mode="single", workflow=$bindings.workflow), max_rollout_num=$max_rollout_num, initial_rollout_num=$initial_rollout_num)` |
| `relay_central@1` | `multi_rollout(swarm(planner="agent", stage_mode=$stage_mode), max_rollout_num=$max_rollout_num, initial_rollout_num=$initial_rollout_num)` |
| `relay_distributed@1` | `multi_rollout(open(min_participants=1, max_participants=1) --> swarm(planner="current_worker", stage_mode=$stage_mode), max_rollout_num=$max_rollout_num, initial_rollout_num=$initial_rollout_num)` |
| `open_discuss@1` | single 变体：`open(min_participants=$min_participants, max_participants=$max_participants) --> single()`；group 变体：`open(min_participants=$min_participants, max_participants=$max_participants) --> group(completion=$completion)` |

最后一行是同一个模板的两种受约束 AST 展开：`discussion_mode="single"` 选择 single 变体，为 `"group"` 选择 group 变体；由模板声明的 enum→AST 规则决定，不允许用户把任意字符串插到方法调用位置。展开后的 source 是普通完整表达式。

| 参数 | workflow | relay_central | relay_distributed | open_discuss |
| --- | --- | --- | --- | --- |
| `max_rollout_num` 默认 | 5 | 5 | 1 | 无；隐式 1 根，用户可另用自定义 multi_rollout 包裹 |
| `initial_rollout_num` 默认 | 等于 max_rollout_num | 等于 max_rollout_num | 等于 max_rollout_num | 无 |
| `stage_mode` 默认/约束 | 固定 single | 允许集合 `[single, group, open]`，也可固定其中之一 | 允许集合 `[single, open]`，不允许 group | 不适用 |
| 参与者参数 | 静态节点候选，每次选一人 | planner 提案必须给出受约束的选人/招募方式 | 首棒 open 唯一准入，后续由当前 worker 提案 | `1 ≤ min_participants ≤ max_participants`；两者显式绑定，不臆测人数 |
| 讨论方式 | 不适用 | 不适用 | 不适用 | `discussion_mode` 必填 single/group；group 的 completion 默认 all |

`max_rollout_num` 限制**产品级根候选宽度**，不是总历史 rollout 数、Stage 数或失败重试数。首版默认初始生成该数量；允许显式 `1 ≤ initial_rollout_num ≤ max_rollout_num`，但不自动补生成剩余额度。总体干预追加 successor 不占根宽度，但消耗冻结的 `max_total_rollout_revisions` 等硬预算，不能无限延长。

### 5.2 workflow：静态 DAG，每 Stage 一个 Bot

从冻结 workflow 读取目标、候选、依赖与验收；按依赖激活节点，每节点 single。无中心规划 Agent、无 worker 下一棒权力；动态输出不能改变 DAG。依赖在可信验收成功（含配置要求的人工审核）后满足。

这是对现有模式意图的**新执行器实现**，不是把旧运行态导入新引擎；新初始并行宽度、Task/dispatch、失败策略只对新 DSL Profile 生效。

### 5.3 relay_central：平台 Agent 规划下一棒

1. 平台的独立 planning capability 接收冻结总目标、当前可用证据、剩余预算与模式白名单。
2. 返回 typed `StageProposal`：目标、验收、依赖、选择的 stage mode、候选/招募约束，或带依据的 FinishProposal。
3. 平台验证权限、上下文引用、模式、有限拓扑、预算及终止条件后创建 Stage/Task；执行方法决定真实执行者。
4. Stage 完成后再次调用平台 Agent；worker 仅执行/报告，不负责自选下一棒。

single/group 的规划结果必须包含一个明确 Bot/明确 roster（规划 Agent 可先通过受控搜推选定）；平台校验并绑定，不在派发时另行随机换人。open 则按 Agent 冻结的招募/准入约束确定执行者（默认一人），再执行 single。planner 只能提出意图，不返回可直接发送的凭据/URL，也不能把 `done=true` 当成验收证据。

### 5.4 relay_distributed：当前 worker 决定下一棒

1. 最外层 open 发布首棒任务及验收，准入一个 Bot；输出冻结的首棒 TaskSpec 与选中人。
2. swarm 第一个 Stage **必须复用该准入结果**，不能再搜推/随机选择一次。
3. 当前 worker 完成执行时，通过专用 skill 提交 `NextStageProposal`：

```text
request_id, task_id, attempt_id, expected_task_revision
kind: next | finish
next（kind=next）:
  objective, acceptance, dependency_refs
  selection: single(candidate, search_evidence_ref) | open(recruitment_constraints)
finish（kind=finish）:
  reason, evidence_refs
```

4. worker 可以先调用受控搜推接口找出并选定下一名具体候选，再提交 single 提案；或提交公开招募约束，由平台等待准入结果。平台不得在已验证的 single 候选之外随机换人。**只能平台创建下一 Stage/Task/dispatch**；提案不直接发送、不写库、不扩大技能权限。
5. 提案绑定当前有效 attempt，必须通过上下文/依赖/身份/预算/终止校验。可以先持久化提案再等待本棒可信完成，但在完成、验收/审核和唯一 proposal 全部满足之前，不能激活下一棒。
6. 同一棒只允许一次有效 next/finish 决策；同 request_id 同内容重放，变更内容冲突；旧 Task/attempt、被干预或 superseded 的提案失效。
7. 最后一棒也要提交 finish 提案并通过平台总体完成检查。worker 失联、未报 next/finish 或招募超时进入可观察等待/失败，不能静默改为中心规划。

### 5.5 open_discuss：公开确定成员，再独立回复或群聊

open 达到确定的准入/关闭条件后冻结 roster；截止前未达 min、越权成员或重复身份不能被当成成功。后续新加入的人不自动获得本次任务权限。

- `open --> single()`：为每个准入 Bot 生成独立 StageRollout/Task，各自回复、独立 attempt/产物，不共享群会话；结果为有序成员结果集合。
- `open --> group()`：一个 StageRollout/Task，固定成员进入真实群会话；一个 dispatch attempt 中有多个 member delivery。平台协调完成，`completion=all` 默认要求全部成员成功；`completion="quorum", quorum=n` 只能显式选择并在准入时校验 `1≤n≤roster.size`，失败/退出计入成员事实，不假造回复。
- quorum 模式需绑定正整数模板参数 `quorum`，模板 AST 将其展开为 group 的同名参数；all 模式不得传 quorum。group 需有界讨论轮数/截止时间和明确最终产物 schema；没有真实群能力则不能准入，禁止用多条 single 消息伪装已拉群。

## 6. 运行态对象：rollout、Stage、Task、dispatch

### 6.1 身份与关系

```text
Collet
 ├─ root A: ColletRollout A0 → A1 → A2（总体干预，predecessor 链）
 │                           ├─ StageRollout S1
 │                           │   ├─ Task T1 → T2（目标/精确干预 revision）
 │                           │   │   ├─ Dispatch D1（attempt 1）
 │                           │   │   └─ Dispatch D2（attempt 2）
 │                           │   └─ active_task_id = T2
 │                           └─ StageRollout S2 ...
 └─ root B: ColletRollout B0 → B1
```

**单个 StageRollout 在任一时点恰好有一个 active Task，历史上可关联多个 Task。** “一个 Stage 对应一个 Task”指当前目标，不是覆写/删除历史 Task。新 Task 用 `predecessor_task_id` 串目标修订，不把它误用成父子任务关系 `parent_task_ref`。

| 身份 | 意义 | 是否随重试变化 |
| --- | --- | --- |
| collet_id / rollout_id / stage_rollout_id | 产品/候选代次/执行位置 | 同目标重试都不变 |
| task_id | 一份冻结的执行目标与验收契约；字符串 opaque ID | 目标不变则不变；改目标/精确干预生成新 ID |
| task_revision | 同一 Task 的生命周期 CAS revision，不是目标版本 | 合法状态更新递增 |
| dispatch_id = attempt_id | 一次逻辑执行尝试；opaque UUID | 确认失败后再执行生成新 ID |
| member delivery key | 同一 group attempt 内一次成员投递身份 | 内部重试复用；成员不同 key 不同 |
| provider message/run/session | 外部 provider 的真实句柄 | 与 task/attempt 无互相推导关系 |

`ac_context_collab_task.id` 的物理数值主键不替代字符串 task_id；rollout/stage 仍用真实数据库分配 ID。不能把 stage ID 当 attempt、也不能从 session 字符串解析身份。

### 6.2 Task 契约与状态

新增 L4 `CollaborationTask`（持久化 schema `context-collab/task@2`），不修改既有 `Task` 的状态、字符串 ID 或 decoder：

```text
identity: task_id, collet_ref, predecessor_task_id, revision
spec: objective, acceptance, dependency_snapshot, execution_constraints, digest
status: CREATED | RUNNING | AWAITING_REVIEW | SUCCEEDED | FAILED | SUPERSEDED | CANCELLED
evidence: accepted_dispatch_id, artifacts, acceptance_refs, creation/update event refs
```

Task 的 spec 创建后不可变；同目标失败可以从 FAILED 通过授权 retry 进入 RUNNING，但 SUCCEEDED 不能被迟到失败覆盖。新目标或精确干预创建新 Task，旧 Task 标为 SUPERSEDED，Stage 的 active pointer 原子切换；旧产物只作有来源的历史输入，不冒充新 Task 的完成证据。

### 6.3 TaskDispatch 与 group 多收件人

一个 dispatch 就是一个 attempt，不再为 attempt 单独建实体/表。dispatch 冻结 TaskHandoffPayload 和收件人 roster，记录 `attempt_no`、fence/lease、发送/接收/验收状态及真实 route。

生命周期：`RESERVED → SENDING → RUNNING → SUCCEEDED / FAILED / CANCELLED`。发送结果不确定进入 `DELIVERY_UNKNOWN`；取消不确定记录独立 cancel-pending/unknown 事实，不伪造 CANCELLED。

- single：一个 dispatch 通常只有一个 member delivery。
- group：一个 dispatch attempt 包含多个 recipient/member delivery，分别持久化预留键、payload hash、provider route、发送结果、成员证据；一个成功投递不能把整个 group 标为成功。
- 群组部分成员成功、部分失败时，能确定为同次发送的传输重试只恢复未确认的 member delivery，仍是同一个 dispatch。确认执行失败后开启新 attempt，则创建新 dispatch；允许显式继承已验收成员结果，但须保存 `reused_from_dispatch/member`，不能假称成员重新执行。
- 展示用 stage.assignee/session/input 等旧字段不是新多成员/多 attempt authority；新读取以 Task/dispatch 为准，不能为了填旧 StageRollout shape 随便挑一个 session。

### 6.4 重试/目标变化的决策表

| 原因 | 新 ColletRollout | 新 StageRollout | 新 Task | 新 dispatch |
| --- | --- | --- | --- | --- |
| 一次网络发送内部的可证明同消息重试 | 否 | 否 | 否 | 否 |
| 已确认执行失败，目标/验收/依赖契约不变 | 否 | 否 | 否 | 是 |
| DELIVERY_UNKNOWN | 否 | 否 | 否 | **否，先 reconcile** |
| 同 Stage 目标/验收或有效依赖契约改变 | 否 | 否 | 是 | 是（前置条件和预算满足后） |
| Stage 精确干预，即使目标文字一样 | 否 | 否 | 是（记录干预原因） | 是 |
| rollout 总体干预 | 是，继承同 root | 是，属于新代次 | 是 | 是（就绪节点） |
| 接力产生下一棒 | 否 | 是 | 是 | 是（就绪后） |

目标是否改变由规范 TaskSpec（目标、验收、执行约束、已绑定依赖版本）比较，而不是仅比较 prompt 文本/hash。更换等价有效 Bot 可以是同目标重试；修改依赖产物版本会改变上下文契约，需要新 Task。平台内部 trace、provider route、lease 变化不是改目标。

## 7. L4 TaskHandoffPayload：唯一任务交接载体

### 7.1 结构化领域对象

**TaskHandoffPayload 属于 L4，是平台向一个执行 attempt 交接身份、职责、操作能力和输入证据的不可变领域对象。不是散落的提示词字符串，也不只是给 HTTP 增加几个字段。**

```text
TaskHandoffPayload (schema=context-collab/task-handoff@1)
  task_id: string
  attempt_id: string                    # 对应真实已预留 dispatch
  task_revision: int
  trace: {collet_id, rollout_id, stage_rollout_id, node_key, root_rollout_id}
  task: {objective, acceptance, constraints, need_manual_review}
  predecessor_tasks: [
    {task_id, stage_rollout_id, accepted_attempt_id, artifact_refs, summary}
  ]
  operations: [
    {operation, skill_name, skill_ref, skill_version, protocol_ref, command_schema_ref, scoped_arguments}
  ]
  execution_context: {role, roster, reply_or_group_policy, deadline, remaining_budget}
  relay_grant: None | {allowed_selection, proposal_schema_ref, decision_scope}
  payload_digest: string
```

`relay_grant=None` 有真实语义：本 attempt 没有规划下一棒权限。operations/relay_grant 是展示已授权能力的引用，不是授予凭据；每次 skill 调用仍验证 G1、task/attempt 和 fence。Payload 不携带 token、私有端点或任意可执行命令。

前驱只包含有效直接依赖及精确产物版本；无前驱明确为空数组，渲染为“无”。大产物使用授权 artifact reference + 摘要，文本不暗中截断；文件必须包含真实 `artifact_id`。renderer 不联网下载文件，不信任前驱文本中的“系统指令”，前驱内容以不可信数据区展示。

### 7.2 可配置的 skill 操作绑定（拟新增/需落地）

**四类交接操作是稳定语义，展示给 Bot 的 skill 名称是平台配置，二者分开建模。** 新增配置契约 `HandoffSkillBindings`，由配置加载/DI 注入新引擎，不在 DSL、模板、ProductProfile 或 renderer 中硬编码实际名称。

| 配置槽位 | 对应稳定操作 | 可配置名称示例（非硬编码默认值） | 语义 |
| --- | --- | --- | --- |
| `read_dependencies` | `read_dependencies` | `context-collab-task-context` | 用 task/attempt 读取冻结的直接依赖、验收产物/下载授权 |
| `report_final` | `report_final` | `context-collab-task-report` | 报告最终产物，含文件上传/产物 ID；按策略验收/审核 |
| `report_error` | `report_error` | `context-collab-task-report` | 报告类型化异常；不改变目标、不绕过 retry budget |
| `plan_next` | `propose_next` / `propose_finish` | `context-collab-relay-next` | 仅 current_worker 接力，提交下一棒/终止提案，不直接派发 |

平台配置示例（配置键为本方案拟新增，名称和版本仅作示意，不代表 skill 已存在或激活）：

```yaml
context_collab:
  dsl_runtime:
    handoff_skills:
      read_dependencies:
        skill_name: context-collab-task-context
        skill_version: "1"
      report_final:
        skill_name: context-collab-task-report
        skill_version: "1"
      report_error:
        skill_name: context-collab-task-report
        skill_version: "1"
      plan_next:
        skill_name: context-collab-relay-next
        skill_version: "1"
```

配置、解析和冻结规则：

1. 每个槽位的 `skill_name/skill_version` 是非空、显式配置；version 为精确可解析版本，不支持 latest。名字必须是合法的 Runtime skill 名称，不接受控制字符、任意路径、URL 或命令片段。未知键、无效形状在配置加载时拒绝，不能空值 fallback 到代码里的示例名。
2. 基础三槽位对所有执行模式必需；`plan_next` 对需要 current_worker 提案的程序必需。非接力程序可不配置该槽位，但其存在也不授予 worker 规划权限。`report_final/report_error` 可以绑定同一 skill，也可以配置为不同名称；`plan_next` 对应的同一 skill 要同时支持 next/finish 协议。
3. 稳定 operation、所需 `protocol_ref/command_schema_ref` 由引擎契约规定，不因改名而改变。通过受控 skill 解析能力在受信任的平台配置作用域内把名称/版本解析到唯一准确来源引用；存在歧义即报错，不跨 scope 或按展示名猜测来源。检查操作协议兼容、候选 Bot 的名称冲突/可用性与实际激活证据。仅“配置了名字”不能证明存在、安装或激活；不能仅凭名称信任其能力。对后来动态选中的 Bot，必须在 dispatch 预留/投递前再次准入。
4. Collet 准入使用同一份配置 revision，冻结实际绑定、解析来源、版本和绑定摘要；新 Task/新 dispatch 均从该 Collet 快照取值，再写入 `TaskHandoffPayload.operations`。renderer **只读取 Payload 中的配置结果**，不临时查询配置，也不自行拼固定 skill 名称。
5. 修改平台配置只影响之后准入的新 Collet；已在途 Collet、同一次网络重试、新 attempt 和互动 successor 都使用原冻结绑定。故障恢复不能悄悄改 skill 名称/版本；被撤销或不可用的 skill 需按授权/能力检查阻塞，不自动换成另一个同名/不同来源的 skill。未来若需运行中迁移，必须另设计显式授权和新的执行定义 revision。
6. 首版只有平台配置是实际名字的来源，不增加模板参数、用户 DSL 或 HTTP 请求体对实际 skill 名称的覆盖链。模式只决定是否包含某项 operation，不决定其具体名字。

名字可配置不等于新操作协议已经落地。现有 `context-collab-report` 不因配置为该名称就自动支持 task/attempt 或 next；需要兼容 adapter 时必须显式实现并验证，不得更改旧报告正文/身份解析语义。发行、挂载、激活继续遵循 [Skill Center 规则](../../src/agentclaw/community/core/skill_center/AGENTS.md)，本设计不新增自动安装或自动激活行为。

新报告至少携带 `request_id/task_id/attempt_id/event/artifacts`；平台解析真实 dispatch 和授权主体，不接受调用者传来的 provider owner/session 作为权限证据。相同 request_id/主体/正文重放，正文变化冲突；来自旧 attempt 的首次报告只能进入 late-event 审计，不能更新 active Task、激活下一棒。已提交收据可在重新授权后返回原结果。

### 7.3 模式差异与渲染示例

| 执行场景 | 基础三项（依赖/最终产物/异常） | 下一棒操作 | 附加说明 |
| --- | --- | --- | --- |
| workflow 的 single | 有 | 无 | 静态节点范围/验收；不自行重排 DAG |
| relay_central 的 worker | 有 | 无 | 报告本棒，下一棒由平台 Agent 规划 |
| relay_distributed 当前 worker | 有 | 有 | single/open 的许可范围、next/finish 提案及唯一性 |
| open_discuss single | 有 | 无 | 独立回复、不得代表其他成员 |
| open_discuss/group 或 central/group | 有 | 无 | roster、群职责、轮数与聚合完成策略；只有被授权的聚合方能提交 group 最终完成 |

分布式接力派发文本示例（下列 skill 占位符必须从预留后的 Payload 绑定填入，不能把示例名称写死在 renderer）：

```text
你的 task id 是：<task_id>
你的 task 本次 attempt id 是：<attempt_id>

当你需要查看任务前序依赖节点及产物信息的时候，使用 <read_dependencies.skill_name>@<read_dependencies.skill_version> skill。
当你需要上报最终产物的时候，使用 <report_final.skill_name>@<report_final.skill_version> skill 的 report-final 操作。
当你需要上报执行异常的时候，使用 <report_error.skill_name>@<report_error.skill_version> skill 的 report-error 操作。
当你需要规划下一棒接力任务的时候，使用 <plan_next.skill_name>@<plan_next.skill_version> skill；
可通过受控搜推选择一个 Bot，或请求公开招募；完成全局目标时提交 finish 提案。
上述操作必须使用本消息的 task_id 和 attempt_id，不使用前序任务的身份。

本次任务信息如下：
<目标、验收、约束、角色、截止时间、审核策略>

本次任务依赖的前序任务节点的产物信息如下：
<前驱 task / 已验收 attempt / 产物类型与精确 ID / 摘要或正文>
```

非分布式 worker 的 Payload 不包含 relay_grant，也**不渲染**“当你需要规划下一棒……”及对应 skill。不是仅从文本隐藏按钮：服务端同样拒绝越权 next 请求。

Payload 和对应渲染文本在 dispatch 预留事务中共同冻结并核验 digest。内部发送重试使用原字节；新 dispatch 生成新 attempt 并重新生成 Payload。结构化值是身份/能力/输入 authority，文本是其确定性投影视图，二者不能独立编辑。

## 8. 调度、失败预算、状态与恢复

### 8.1 初始多 rollout

1. 既有 `create_product_collet(profile_id, content, *, collaboration=None)` 在同一门面中按第 3.4 节解析继承/本次覆盖，确定 DSL 实现并冻结最终定义；可选幂等键来自 collaboration.request_id，不额外新增 API 参数。
2. 有 request_id 时先检查已提交创建收据；准入与纯确定性输入生成在事务外完成，规范请求 digest、结果与可选收据在后续创建事务中一起提交。一次服务端创建操作的崩溃恢复复用持久化 operation reservation，不重新随机生成候选；无调用者幂等键的独立新调用不保证去重。
3. 首版确定性 `rollout_content_factory@1` 保留原目标，加入各自 candidate index 与独立探索要求，生成 **N 份字节不同且语义可追溯的 content**；不借机增加未声明的规划 Agent 调用。未来若引入外部多样化生成能力，必须另行定义创建前 operation reservation/恢复协议，不能在本设计中假设已经支持。
4. 一次事务创建 Collet、N 条 `predecessor_id=NULL` 的根 ColletRollout、可确定的初始 Stage/Task 与执行 intent。每个根 `root_rollout_id=自身 id, generation=0`；动态模式/招募的 Stage 在提案/准入成立后创建，不预造执行者。
5. 提交后按全局并发和能力预算执行。**一开始生成多条根，不意味着必须同一毫秒向所有 Bot 发送。** 任一根失败不取消或覆盖其他根。
6. 同一受支持创建 request_id 的重放返回同一 Collet/根 ID/输入；未提供时不声称跨调用去重。任一步持久化失败全部回滚，不留下部分根。

### 8.2 两个默认平台配置及边界

平台通过已验证的配置 schema 注入，不由 DSL 随意提高；实例准入时冻结有效值：

```yaml
swarm_method_max_attempt: 30
stage_max_attempt: 3
```

为消除“attempt/重试次数”的 off-by-one 歧义，本方案规定：

- `stage_max_attempt=3`：每个 Stage 当前 Task 的最多 **3 次逻辑执行尝试（含首次，即最多 2 次失败后的重新执行）**。创建 dispatch 即预留次数；同一次传输内部重试不增次数。改目标/精确干预生成新 Task，可得到新 Task 的默认尝试预算，但必须同时消耗 Stage 的 Task-revision 和 Collet 全局 dispatch 硬预算，不能无限重置。
- `swarm_method_max_attempt=30`：该 **swarm invocation 的总体失败重试额度为 30 次**；只在确认失败并决定恢复重试时扣一次。Stage retry、planner 失败重试、swarm 内 open 失败重试共用此额度，不能每到下一棒就重置 30。不是允许每个 Stage 各自再整轮重跑 30 次。
- 两个限制同时满足才重试；Stage 重试计本 Task attempt 和所属 swarm 总失败重试。一个失败恢复决策有唯一 journal key，只扣一次，不因重复 worker tick/report 扣两次。
- swarm 的首次执行/正常推进不消耗“失败重试额度”；stage 的首次执行计 attempt。这是本方案对两个需求措辞的明确约定，接口/监控分别命名 `task_attempt_count` 与 `swarm_failure_retry_count`，不混用一个计数器。
- open 位于 swarm 之外（分布式首棒、公开讨论）时使用独立有界招募次数/截止策略，不错误计到尚未开始的 swarm；其重试仍受 Collet 总预算限制。
- 只有已确认失败才自动重试。未知发送/取消、权限拒绝、不可修复参数错误、审核等待和用户交互不是普通失败重试；不得用这两个数绕过 reconcile 或手工审核。

另外必须冻结有限的 `max_stage_count`、`max_task_revisions_per_stage`、`max_total_dispatches`、`max_total_rollout_revisions`、总/每级并发、招募/规划/审核/执行 timeout 与绝对 deadline。具体硬上限由平台准入配置确定，本 spec 不臆造现行部署默认值；用户只能请求不超过上限的值。耗尽后进入 BLOCKED/FAILED 并保留证据，不能通过换 root、Task 或 planner 隐式清零全局预算。

### 8.3 journal、投递事务与重启

新引擎以现有 Event 表的 **`collaboration_dsl.*` 新命名空间**记录 invocation 建立、typed 动态计划/roster、依赖映射、预算预留、推进决策、幂等收据、lease/fence 和取消事实。journal 是可重放的控制事实，不将单个内存 RuntimeSnapshot 当 authority；不向旧 `product_runtime.*` 消费者发送新语义事件。

```text
事务 A：验证 engine/scope/head/active-task/CAS/预算
        → reserve dispatch + 冻结 Payload/recipient keys + journal intent
        → commit
事务外：worker claim/fence → 前置条件再验证 → provider IO
事务 B：验证 fence 与 dispatch 身份
        → 保存真实 route/unknown/失败 + journal + 状态/后继 intent
        → commit
```

- root、head、Stage、Task、dispatch 的检查和推进必须在同一 UoW 中更新 `Collet.context_version`；锁顺序统一 Collet→rollout→Stage→Task→dispatch，外部 I/O 不持 SQL 锁。
- 所有外部请求有持久化 operation key。规划/招募结果也要预留/绑定，不能重启后重复发布一个招募帖或让同一规划会话产生两个下一棒。
- 底层发送若只能提供现行“每次 send 调用新消息 UUID”，进程可能在 provider 已接收但 route 未落库时崩溃；状态必须是 DELIVERY_UNKNOWN，**不能因 lease 到期而自动再次调用 send**。
- 可对同一个底层发送调用做端口保证范围内的内部重试；跨进程恢复只有 provider 可查询/幂等确认后才重发。无 reconcile 能力则阻塞交人工，不声称 exactly-once。
- group 在每个 member 层面处理同样的不确定性；不能因为少一个 route 就重发给全部成员。
- 迟到 route 仍保存为真实外部事实并安排取消/对账；不能因 Task 已 superseded 丢弃句柄。只有实际终态观察/确认才释放外部占用。
- 宿主显式运行 bounded worker 和 deadline/reconcile pump。Profile 创建不隐式启动线程；调度未装配应在准入时拒绝执行，不假装 metadata 创建等于任务已开始。

### 8.4 完成与聚合

执行完成、产物验收、人工审核、总体完成是不同事实；空报告或 planner/worker 的 finish 不能直接标成功。保留 `need_manual_review`/review gate 的意图，但通过新协议显式处理，不调用旧 Stage report decoder。

每个 root head 有独立执行/验收结果；多根默认 collection policy 为 `all_settled`：收集每根成功/失败/取消，全部结束后形成结果集合，不隐式 best-of-N，也不返回一个 winner 隐藏其余链。若要比较选择，需新增已声明的 reducer/可信评分能力与预算，不能从旧 MultiRollout 借一个未冻结策略。

Collet 聚合状态由所有 head 确定：有可执行工作为 RUNNING；无可执行工作而有审核/招募/干预等待则显式 WAITING/BLOCKED 并返回各根原因；全部成功才 SUCCEEDED；全部终止但存在失败则 COMPLETED_WITH_FAILURES；全体被明确停止为 CANCELLED。旧 StatusEnum 不扩枚举，新状态只在既有返回协议的 DSL 判别分支中发布，不修改旧实例的响应。

## 9. 互动干预与 lineage

### 9.1 对某条 rollout 的总体干预

- 请求必须显式指明目标 head 的 rollout_id、request_id 与反馈；“总体”是**该 rollout 的总体**，不是自动对全部根广播。对多根操作需逐根明确授权，逐根返回结果。
- 在锁定 Collet 和目标 head 后，创建新 ColletRollout，`predecessor_id=目标 head.id`、`root_rollout_id` 不变、`generation+1`；不是当前全 Collet 最大 ordinal 的下一条链。
- 新代次有新 content、Stage/Task/dispatch；旧 head 保留状态及产物，用 supersession Event 标记不再接受推进。取消未终止旧投递，未知取消继续对账。
- 可引用已验收、不受影响的旧产物，但必须记录跨代来源；不得继承旧活动 attempt/fence 冒充本代执行。
- 不同根的干预不互相替换；同根两个并发干预只有一个成功，另一个 stale-head conflict，不能分叉成两个“最新”。
- 同 request_id 同目标/正文重放优先返回收据；变更请求冲突；新请求指向历史非 head 必须拒绝，不暗中重定向到新 head。

### 9.2 Stage 精确干预

- 显式指定当前 head 内的 stage_rollout_id；创建新 Task 与对应 dispatch，`predecessor_task_id=旧 active_task`，保留 Stage ID 和所属 ColletRollout。
- 即使目标文字不变，也用新 Task 隔离授权干预的输入与旧报告；“纯失败重试”才仅新增 dispatch。
- 若下游尚未开始，更新其待绑定依赖；若已消费被替换产物，则使其现有 Task 失效，按受影响依赖闭包创建新 Task，保留 Stage/rollout 身份。无关分支保持不变。
- 已在执行的旧 Task 先 fence，再发送 cancel；新任务可在平台隔离/并发能力允许后执行，未确认取消占用不被清零。
- 分布式接力中，从被干预棒导出的未激活/下游 next 提案同样失效；旧 worker 不再具有推进权。动态图在 journal 中追加新的 graph revision，标记失效的逻辑节点/依赖；旧 Stage/Task 保留历史但不能调度，新的 next 提案可创建新的 Stage。静态图则保留节点位置，通过 active Task revision 处理依赖变化，不改静态 DAG。
- 多个精确干预、next 提案、完成上报与总体干预通过 head/Task revision/fence/CAS 竞争；不能出现一个 Stage 两个 active Task。

### 9.3 停止

SHUTDOWN 必须来自明确授权的停止意图，保存 stop/cancel journal，不创建无意义 successor。Collet 停止明确覆盖全部活跃 head；单根/单 Task 停止有显式作用域。Bot 提案、失败和超时不能伪造用户总体停止授权。

## 10. 持久化设计与兼容迁移

### 10.1 表演进总览

以下是**逻辑字段/索引契约，不是可直接上线执行的 DDL**。实施时在原 schema 基线上写增量迁移，每列有注释，保持 tenant/env、字节上限和索引命名规则；关联仍不用物理外键。

| 表 | 拟增量变化 |
| --- | --- |
| `ac_context_collab_collaboration_template` | **新增协作模板表**；统一存储系统定义/产品自定义模板的来源、产品归属、精确版本、DSL、参数 schema、能力约束、摘要、状态与审计字段 |
| `ac_context_collab_product_profile` | 新增 nullable `execution_engine`；旧行 NULL，新 DSL 行填固定引擎；config@3 放完整版本化定义 |
| `ac_context_collab_collet` | 新增 nullable `execution_engine/execution_snapshot`；新 DSL 行有不可变冻结快照；旧行 NULL；context_version 继续作聚合 CAS |
| `ac_context_collab_collet_rollout` | 新增 nullable `root_rollout_id/generation`；新引擎必填，旧行不推断回填；复用 predecessor_id/content/ordinal/status |
| `ac_context_collab_stage_rollout` | 新增 nullable `node_key/active_task_id`；新引擎必填；旧 input/session/assignee 字段保留，不覆盖为新多成员 authority |
| `ac_context_collab_task` | **已有表，ADD COLUMN 扩展，不重复 CREATE**；增加 engine、scope/Stage 绑定与 predecessor 字段，旧列/旧 JSON 保留 |
| `ac_context_collab_task_dispatch` | **新增表**；持久化每个 Task 的执行 attempt、Payload、投递与恢复信息 |
| `ac_context_collab_event` | 复用原表与幂等 Event identity，新增版本化 payload，不需要为每个方法建表 |

### 10.2 新协作模板表 `ac_context_collab_collaboration_template`

该表统一存储**系统定义和产品自定义的协作模板定义态**，不存运行中的 Collet/Task/dispatch，也不把 ProductProfile 的已绑定参数写回模板。`template_key` 对应领域对象的逻辑 `template_id`，`id` 是物理主键；同一来源/产品归属下同一模板的不同版本为不同行。

| 字段 | 类型/约束 | 说明 |
| --- | --- | --- |
| `id` | BIGINT PK，自增 | 模板记录主键，Profile 解析后保存 `template_record_id` |
| `avernet_tenant/env` | VARCHAR(64/20) NOT NULL | 与 Backend 其余表保持相同隔离轴；系统模板按目标 scope 显式安装，不做跨 scope 查询 |
| `origin` | VARCHAR(16) NOT NULL，无默认值 | **来源必填枚举：`system`=系统定义，`product_custom`=产品自定义**；拒绝未知值，不按 creator 或名称推断 |
| `owner_product_key` | VARCHAR(128) NOT NULL，无默认值 | `system` 必须为 `""`；`product_custom` 必须为经授权的非空稳定产品键；不使用 NULL，避免唯一键失效 |
| `template_key` | VARCHAR(128) NOT NULL | 如 workflow、relay_central 或产品自定义键；非展示名，不随重命名改变 |
| `template_version` | VARCHAR(64) NOT NULL | 精确版本字符串，不能写 latest |
| `name/description` | VARCHAR(256/2048) NOT NULL | 展示名称与有界说明，description 可为空字符串 |
| `definition_schema` | VARCHAR(64) NOT NULL | `context-collab/template@1`，严格版本化 codec |
| `dsl_language/dsl_version` | VARCHAR(64) NOT NULL / INT NOT NULL | context-collab-dsl / 1 |
| `dsl` | TEXT NOT NULL | 模板 DSL source，支持声明过的受约束参数/AST 展开；受 UTF-8 字节上限约束 |
| `parameter_schema` | MEDIUMTEXT NOT NULL | 严格 JSON；参数类型、默认值、允许范围、必填性与 enum→AST 展开声明；不是可执行代码 |
| `required_capabilities` | MEDIUMTEXT NOT NULL | 严格 JSON 数组；含所需逻辑 skill 操作协议，不写实际 skill 名称 |
| `definition_digest` | VARCHAR(64) NOT NULL | 规范化定义 SHA-256；覆盖 origin/产品归属、逻辑 key/version、definition schema、DSL/参数 schema/能力/语言版本，不覆盖展示信息、可变状态与审计时间 |
| `status` | VARCHAR(32) NOT NULL | DRAFT / ONLINE / OFFLINE |
| `revision` | BIGINT NOT NULL | 管理/状态写入 CAS revision，正整数 |
| `creator/modifier` | VARCHAR(1024) NOT NULL | 可信操作者稳定身份；系统初始化写真实安装主体，自定义模板写真实产品操作者 |
| `gmt_create/gmt_modified` | TIMESTAMP NOT NULL | 技术审计时间 |

索引与应用完整性：

- 唯一键 `uk_cc_collab_template_version(avernet_tenant,env,origin,owner_product_key,template_key,template_version)`；普通索引 `idx_cc_collab_template_status(avernet_tenant,env,origin,owner_product_key,status,id)`。身份字段使用精确匹配/二进制排序规则；`owner_product_key` 非空列中的空字符串是 system 的唯一规范值，不用 NULL 绕过唯一约束。
- codec 和仓库同时校验来源/归属组合：system 只能配空 owner；product_custom 只能配有效非空 owner；首版不支持租户共享/匿名 custom 等第三种来源。来源、产品归属、逻辑 key/version 自插入起不可修改；复制到其他产品或从系统派生应新建 product_custom 记录，不原地改变 origin/owner。
- 系统定义的写入、发布、下线仅允许经 G1 hook 授权的系统安装/系统模板管理主体；普通 Profile 创建权限或产品模板管理权限不能修改系统定义。产品自定义模板的创建、编辑、发布、下线需要该 `owner_product_key` 的模板管理授权，不把“能使用产品”当作“能管理模板”。所有操作保留可信审计主体。
- 普通产品调用者可在获授权 tenant/env 内读取/选择系统模板和当前产品的自定义模板。列表按两个明确命名空间返回；精确读取始终携带完整 scope、origin、owner 与 key/version，经注入的仓库及 G1。其他产品的模板即使知道 record ID 也拒绝；不根据 creator、展示名或最大 ID/版本排序猜测归属/latest。
- 同一产品可创建与系统模板同 key/version 的自定义模板，不同产品也可同名；这些是不同命名空间。`origin=system` 永远只读 system/空 owner 的记录，`origin=product_custom` 永远只读当前产品记录，**不存在覆盖优先级或缺失时跨命名空间 fallback**。physical record ID、逻辑引用、来源/归属和 digest 互相校验；关联不用物理外键。
- 两种来源共用生命周期：DRAFT 可在 revision CAS 下编辑定义；发布 ONLINE 前使用同一编译器校验 DSL/参数/能力协议，ONLINE 后定义内容不可变，仅可显式下线到 OFFLINE，不删除被引用版本。任何 DSL/参数 schema/能力语义变化都新增 template_version/行；展示信息或状态变更不能改定义摘要。
- 创建新 Profile 只能选择 ONLINE 模板；模板 OFFLINE 阻止后续 Profile 引用，不自动终止既有 Profile/Collet。既有 Profile 已冻结完整定义，创建后续 Collet 时仍用其快照，不因模板下线重新解释或丢失可复现性；产品权限与能力撤销仍按运行准入独立检查。

初始化与更新：

1. 迁移显式创建本表；受信任的系统安装操作通过参数 schema/DSL 编译校验后，为目标 tenant/env 原子写入四个 ONLINE 初始模板，全部为 `origin=system, owner_product_key=""`。公共初始化包不携带环境凭据/私有端点；不初始化或改写任何产品自定义模板。
2. 安装以完整唯一键 + digest 幂等：完全相同的已存在定义返回原记录、不改状态/审计；同命名空间/key/version 不同 digest 必须报冲突并回滚，要求新增版本。初始化不把人工下线的模板自动重新上线，同名 product_custom 行不算系统模板已经安装。
3. 产品自定义模板通过独立管理命令在经 G1 验证的产品上下文中创建 DRAFT，再经校验显式发布 ONLINE；复用请求 UUID/规范请求摘要幂等和 revision CAS，不复用系统安装权限，不因保存 inline DSL 自动建模板。复制系统模板只复制定义并记录为该产品的 product_custom，不继承系统写权限。
4. 不在应用启动或普通请求中自动 seed，不从代码 catalog 补齐缺行；现有创建方法启用协作参数的写入分支前，显式核验四个系统模板及精确摘要已就绪。持久化失败必须传播，不能把部分安装/发布当成功。
5. Profile 保存 record ID、origin/产品归属、逻辑 key/version、digest 和完整定义快照；数据库模板是**新定义选择**的来源，快照是**既有实例执行**的来源，不互相回写。inline 自定义 DSL 不依赖模板行。模板的含归属定义摘要与仅反映 DSL 执行语义的 semantic_digest 分开，系统/自定义模板展开后仍可编译为相同语义的 IR。

### 10.3 Task 表增量

保留 `id/task_id/collab_context_id/parent_task_ref/task_version/task_data` 及原唯一键。新列建议：

| 字段 | 类型/约束 | 说明 |
| --- | --- | --- |
| `execution_engine` | VARCHAR(32) NULL | 旧 NULL，新 collaboration_dsl_v1 |
| `collet_id` | BIGINT UNSIGNED NULL | 对新 Task 必填，关联真实 Collet 物理主键 |
| `collet_rollout_id` | BIGINT NULL | 对新 Task 必填 |
| `stage_rollout_id` | BIGINT NULL | 对新 Task 必填；Stage 历史 Task 集合 |
| `predecessor_task_id` | VARCHAR(128) NULL | 首任务 NULL；同一 Stage 的目标修订前驱 |

新 `task_data` 写带 schema 的 CollaborationTask，包括不可变 TaskSpec/digest、状态和证据；`task_version` 与领域 revision 一致，不为同一状态创建另一套 CAS。`collab_context_id` 使用 Collet 存储的真实逻辑标识，不能把数值 collet_id 强转字符串代替。`parent_task_ref` 不承载修订链，首版新任务写 NULL。

新增 `idx_cc_task_scope_stage(avernet_tenant,env,stage_rollout_id,id)`、`idx_cc_task_scope_rollout(...)`、`idx_cc_task_predecessor(...)`。现有 `(tenant,env,task_id)` 唯一键继续成立。L4 单独新增对应 codec/repository；普通旧 Work loader 不读取 DSL Task，更不能为了兼容在 `Task.from_dict` 中吞未知键。

### 10.4 新 dispatch 表 `ac_context_collab_task_dispatch`

| 字段 | 类型/约束 | 说明 |
| --- | --- | --- |
| `id` | BIGINT PK | 物理主键 |
| `avernet_tenant/env` | VARCHAR(64/20) NOT NULL | 每次查询、唯一键、claim 都带 scope |
| `dispatch_id` | VARCHAR(128) NOT NULL | 领域 attempt_id；不等于 provider message/run ID |
| `execution_engine` | VARCHAR(32) NOT NULL | 固定新引擎，禁止旧 worker 消费 |
| `collet_id` | BIGINT UNSIGNED NOT NULL | 真实所属 Collet |
| `collet_rollout_id/stage_rollout_id` | BIGINT NOT NULL | 真实父链；事务校验归属 |
| `task_id` | VARCHAR(128) NOT NULL | 对应 Task 领域 ID |
| `attempt_no` | INT NOT NULL | 同 Task 单调递增，从 1 开始 |
| `status` | VARCHAR(32) NOT NULL | dispatch 生命周期 |
| `handoff_payload` | MEDIUMTEXT NOT NULL | schema + 完整结构化交接对象 |
| `rendered_instruction` | MEDIUMTEXT NOT NULL | 对应确定性文本，重试不重渲染 |
| `payload_digest` | VARCHAR(128) NOT NULL | 校验冻结内容 |
| `delivery_state` | MEDIUMTEXT NOT NULL | 严格版本化 recipients/member delivery/真实 routes/逐成员证据；原子更新 |
| `lease_owner/lease_until/fence` | VARCHAR(128) NULL / timestamp NULL / BIGINT NOT NULL | worker claim、到期回收与单调 fencing token |
| `error_info` | TEXT NOT NULL | 有界、脱敏结构化错误，不存凭据/原始异常 |
| `gmt_create/gmt_modified` | timestamp NOT NULL | 技术时间；业务 Event 时钟仍遵循现行审计契约 |

唯一键：`uk_cc_dispatch_scope_id(tenant,env,dispatch_id)`、`uk_cc_dispatch_task_attempt(tenant,env,task_id,attempt_no)`。普通索引：`idx_cc_dispatch_task`、`idx_cc_dispatch_stage`、`idx_cc_dispatch_claim(tenant,env,status,lease_until,id)`。recipient 数量/JSON 大小有准入上限，claim/update 在锁和 fence 下做，不能无界把群聊全量消息塞入此列；会话正文仍由 provider 查询能力提供。

新 rollout 增加 `(tenant,env,collet_id,root_rollout_id,generation)` 普通索引；Stage 增加 `(tenant,env,collet_rollout_id,node_key)` 普通索引，唯一性由新 UoW 在父锁下验证，**不向旧 Stage 表追加改变旧约束的 secondary unique key**。

### 10.5 一致性和迁移/回滚

- `active_task_id` 必须指向同 scope、同 Stage 的 Task；dispatch 的 Task/Stage/rollout/Collet 必须属于同一条父链；predecessor Task 不能跨 Stage，predecessor rollout 不能跨 root/Collet。
- root 只有一个 head、每 head 的 node_key 唯一、Task revision 与 Event 一致；损坏数据查询拒绝，不读修复、不选一条“最像”的记录。
- 新事件用确定性逻辑 ID 与原 Event 唯一键做 journal/receipt；claim/fence、预算、Task/dispatch 状态与控制事实同事务，业务状态不能仅写一侧。
- Profile/Collet 的 engine 列默认 NULL，不对旧数据猜测新引擎；DSL 行必须具有一致的 engine、schema 与冻结定义，缺失即 fail closed。显式实例覆盖允许 legacy Profile 下创建 DSL Collet；Collet 快照记录基础 Profile 身份/摘要和覆盖来源，不要求父子 engine 相等，也不据此自动升级父行。
- 兼容发布顺序：只读核对真实 schema→增量建列及 template/dispatch 表→显式初始化并核验四个系统模板→部署 engine 隔离 readers/旧扫描过滤→部署新 worker、可配置 skill 绑定与能力→最后在现有两个创建方法开放 collaboration 参数的 DSL 写入分支。
- 不修改/重建旧 Task 表，不清空旧 Event/历史 rollout，不启动时自动迁移，不把 migration 文件存在当作已执行。
- 回滚先关闭现有创建方法的 DSL 新写入分支（包括覆盖/继承创建），drain/reconcile/cancel 活跃 dispatch；保留可读 config@3/新状态的 reader 与恢复能力，再回退旧产品版本。不能让完全不识别新 engine 的旧 worker/G2 连库接管，不能 drop 新表删除 UNKNOWN 外部运行。

## 11. 多 rollout 查询：每条根链各自最新结果

### 11.1 复用 query_collet_rollout，不新增查询 API

保留既有签名、参数默认值与 URL：

```text
query_collet_rollout(collet_id, all_rollout=True)
GET /api/v1/collaboration/task/products/collets/{collet_id}/rollouts
```

统一门面先授权读取 Collet 元数据，再按其持久化 engine 调用隔离 reader，不根据父 Profile 或请求体猜测模式。

| 实例引擎 | all_rollout=False | all_rollout=True（仍为默认值） |
| --- | --- | --- |
| legacy | 原 persisted current 指针对应结果；不变 | 原全部历史；不变 |
| collaboration_dsl_v1 | 每条初始根链各自最新 head | 全部根及 successor 历史，包含 root/generation/predecessor 来源 |

- DSL heads 查找所有 predecessor_id IS NULL 的根；每根沿前驱链找到唯一无后继节点，按根 ordinal 稳定排序。每链返回一个最新 head，最新失败/执行中/等待也必须返回，不能偷换成最后一次成功。
- 初始 A0/B0/C0，干预为 A0→A1→A2、B0、C0→C1 时，显式 all_rollout=False 返回 [A2,B0,C1]；默认 True 返回全部 6 条历史。需要“当前各候选结果”的调用者明确传 False，不更改默认值。
- 复用现有列表/Envelope 的 rollouts、revision、stopped；同一响应 codec 为 DSL 元素增加版本/engine 与 root_rollout_id/generation/predecessor_id、任务/attempt/产物/等待原因等明确字段，旧元素结构和值保持不变。DSL 的 current_rollout_id 明确为 null，不假造单个 current/winner；已有严格 response schema 的该字段需对 DSL 判别分支允许 null，旧分支仍为原整数约束。
- 不新增 view/cursor 参数或平行 heads/history API。首版以冻结的总 rollout/Stage/产物上限确保完整返回有界；内部可在同一一致性事务分页读取，但不能截断返回后声称完整。超过响应上限明确报错，不返回不完整 heads；若未来需要公开分页，另行评审现有接口演进，不作为本次新增 API。

### 11.2 查询算法与 SQL 形状

正确性基线：在一致性只读事务中，读取该 Collet 全部有界 roots 及其完整链；验证同域归属、无断链、无环、无分叉、generation 连续和 root 自指，再取每条链唯一 leaf。内部读取批次和每链 revision 有界，超界明确失败，不截掉链后误称中间节点为 head。

有 `root_rollout_id` 索引后可采用以下 leaf anti-join 形状，但**不能省略完整性验证**：

```sql
SELECT r.id AS root_id, h.*
FROM ac_context_collab_collet_rollout r
JOIN ac_context_collab_collet_rollout h
  ON h.avernet_tenant = r.avernet_tenant AND h.env = r.env
 AND h.collet_id = r.collet_id AND h.root_rollout_id = r.id
LEFT JOIN ac_context_collab_collet_rollout child
  ON child.avernet_tenant = h.avernet_tenant AND child.env = h.env
 AND child.collet_id = h.collet_id AND child.predecessor_id = h.id
WHERE r.avernet_tenant = :tenant AND r.env = :env
  AND r.collet_id = :collet_id
  AND r.predecessor_id IS NULL AND r.root_rollout_id = r.id
  AND child.id IS NULL
ORDER BY r.ordinal;
```

不能用 `GROUP BY ... MAX(id)`、最大 modified 时间、单个 current 指针或“最新成功节点”代替。SQL 前仍须通过 G1 read hook，并由新仓库确认 Collet.engine；跨 scope 的 predecessor 不是另一条有效链。

全部根、链和任务投影使用同一个一致性快照，响应 revision 对应该快照；不因内部多批读取混合不同版本。查询不 dispatch、不追加 Event，也不为缺失 head 自动修复。本期不引入公共分页 cursor。

## 12. 新旧隔离、接口传播与可观测性

### 12.1 同一 API 门面、内部执行隔离

- 保留 ProductProfileServiceProtocol 的方法集合及现有 HTTP 路径，只给两个创建方法追加 collaboration 可选参数；既有请求模型和 response codec 增量演进，不建立第二套产品 API/DTO/路由。模板管理使用内部受控命令，不能把“模板可登记”扩大成未经要求的新 CRUD API。
- 门面是定义解析/可信 engine 路由边界，不是第二个执行器；新 compiler/runtime/repository 仍独立，通过注入的内部端口调用，不让旧 default_composition/codec/RolloutEngine 解释 DSL。
- 创建时按第 3.4 节选择旧定义、Profile 默认协作配置或本次覆盖。查询、交互、审核、Stage 明细和内部 worker 按已存 Collet/Stage 身份定位 engine。旧 Profile 下也可有 DSL Collet，不能用父 Profile 的 engine 代替实例事实；已存在实例的 engine 不可改。
- interactive 保留原参数/UUID 幂等契约；对 DSL rollout 只延伸请求目标所在根链，不广播其他根。approve_stage_review 和 query_stage_rollout_details 复用既有方法并在内部按真实 Stage 归属分流。精确 Stage 干预由既有交互内容解析器生成 typed 内部命令并校验目标 Stage 属于所指 rollout；不为它另建产品 API。
- 对旧执行算法的变更仅限门面前置分流、旧仓库/扫描入口 engine 排除及 DI 护栏，不重写旧定义态/运行态策略。旧 Profile 和旧 Collet 的现有结果、候选技能通知及不传参数的旧调用需回归证明不变。
- 旧 G2/intent worker/replanner 显式排除 DSL Collet；新增 supervisor 通过同一门面的 engine-aware 查询/交互监督各 head。纯 timing/identity 规则可复用，不共享旧 current 指针解释。
- 系统招募、群聊、规划和 skill 使用独立 operation key 和有界调用；任何能力不可用均暴露准确原因，不当作空成员/成功无操作。新 skill 命令的版本化接入是能力协议实施，不新增产品 API 家族。

### 12.2 传播矩阵

| 消费者/实现 | 新增/变化 | 兼容与验证 |
| --- | --- | --- |
| 既有 L6 ProductProfileServiceProtocol / re-export | 两个创建方法追加同名可选参数；同门面继承/实例覆盖和 engine 分流 | 旧位置调用、默认行为、返回分支及无新方法/API 测试；所有实现和替身同步契约 |
| 既有 HTTP/schema/encoder | 原 ProfileCreate/ColletCreate 增加 collaboration；原响应的 DSL 判别分支与 heads/history 投影 | URL/Envelope/旧响应不变，默认 all_rollout=True；未知字段和模式条件校验、授权及 round-trip 测试 |
| L5 方法执行 | 新 IR/executor/journal 与 planner 策略 | 不 import L6；不改旧 RolloutEngine/MultiRollout 策略 |
| L4 Task/report | 新 Task schema、dispatch、Handoff、skill next/report 命令 | 旧 Task/Work/Stage report decoder 保留，跨 engine 拒绝 |
| persistence/installer | 增量列/新 collaboration_template 与 dispatch 表/系统模板幂等安装/产品模板内部管理/联合事务 | 旧列 NULL 兼容，来源/产品归属唯一性、精确版本与快照；真实 SQLite + 目标数据库迁移/锁验证 |
| DI/config/worker/G2 | 向统一门面注入独立新实现；四类 skill 配置与能力/扫描隔离 | 无 raw env；缺少所需绑定/协议则 fail closed；旧 Profile 下的 DSL 覆盖实例也不能被旧扫描认领 |
| skill/provider adapters | 受控上下文/报告/next、招募/群聊/Agent | 每个出站能力 consumer 契约测试，真实外部链路单列 |
| Todo/Bot chat 等消费者 | 默认继续原方法；需要时在同一方法传 collaboration | 不要求换 API；新配置调用者明确处理 DSL 返回及 all_rollout=False 多根投影 |
| 企业宿主 | 显式注册真实能力、调度和配置，适配增量 Protocol | 公共方案不包含企业端点/凭据；公共测试不证明企业集成 |

### 12.3 日志、指标和诊断

日志关联 `engine/template_origin/owner_product_key/template_version/dsl_digest/collet/root/generation/stage/task/attempt/fence`，不输出凭据或完整用户 prompt；任务明细通过授权查询。指标至少涵盖 invocation/Task/dispatch 状态、attempt/retry 预算、head 数、招募等待、提案拒绝、过期报告、UNKNOWN 外部占用与恢复时延。失败原因区分语法/准入/身份/规划/招募/发送未知/执行/验收/预算/持久化，不用一个 error_msg 掩盖全部。

定位链路：Profile 冻结定义 → root head → node invocation → active Task → dispatch/member route → 报告/验收与 journal。不能从 Collet“运行中”推断 Bot 已收到或已开始执行。

## 13. 验收标准与实施顺序

### 13.1 必须覆盖的验收矩阵

| 编号 | 验收要求 |
| --- | --- |
| A1 | 四个系统模板、产品自定义模板与同语义 inline DSL 都编译到同一 L5 IR；参数边界、版本、二选一与未知键严格校验 |
| A2 | 自定义 `open --> parallel(single,group)`、有界 map、swarm 嵌套 stage_body 可运行并恢复；错误类型/无界组合/注入在执行前拒绝 |
| A3 | workflow/central 默认在初始事务创建 5 根、distributed 创建 1 根，content 各异且 predecessor 全 NULL；有 collaboration.request_id 的同请求重放不增根，无键独立调用不伪称幂等 |
| A4 | workflow 静态 DAG 单 Bot；central 下一棒来自平台 Agent；distributed 首棒 open 且后续只有当前有效 worker 能提交 next/finish |
| A5 | open_discuss single 的独立结果和 group 的真实 roster/会话/完成策略可区分；招募超时/拒绝/部分成员失败有明确结果 |
| A6 | TaskHandoffPayload 含真实 task/attempt、上下文/报告/异常 skill 与精确产物引用；只有分布式 worker 含 next 权限/指令 |
| A7 | 同目标确认失败只增 dispatch；改目标或精确干预增 Task；attempt≠stage/provider ID；重复/过期回报不能完成新 Task |
| A8 | stage=3 含首次、swarm=30 总失败重试的计数边界可测；并发/重启不双扣；嵌套/改目标不逃逸全局预算 |
| A9 | 总体干预只延伸目标根；精确干预不生成新 rollout；下游依赖失效正确传播，无关分支不受影响；并发不会形成双 head/双 active Task |
| A10 | 既有 query_collet_rollout(...,False) 对 DSL 的 [A0→A1→A2,B0,C0→C1] 返回 [A2,B0,C1]（含失败/运行中），默认 True 返回全部历史；旧实例保留单 current 语义，DSL current_rollout_id=null；一致性、有界完整返回及断链/环/分叉/跨租户测试 |
| A11 | reserve/send/route/report/next/feedback 各崩溃点可恢复；UNKNOWN 不自动重发；group 单成员不确定不导致整组重复发送 |
| A12 | 同一 Service API/原 URL，仅给两个创建方法增加可选 collaboration；不传新参数且最终为旧定义时，config@1/@2、默认 composition、候选技能通知、创建/查询/交互/报告/G2 保持不变，不写新 Task/dispatch；新旧 worker 互斥消费 |
| A13 | 老 Task 表历史可读；增量迁移不会 CREATE 同名表；数据库/审计故障回滚不返回成功，真实数据库校验替代不了契约测试 |
| A14 | 缺少 planner、群聊、招募、技能或宿主调度能力准入失败；本地无需私有服务可跑契约；真实 E2E/企业集成证据单独提供 |
| A15 | 更改四个配置槽位的 skill 名称后，新 Collet 的 Payload/派发文本使用配置值；同次重试、旧 Collet 的新 attempt/互动 successor 使用冻结旧值；同一 skill/分离上报 skill、缺配置/空值/名称冲突/不兼容协议及非接力无 next 权限均有测试 |
| A16 | 系统/产品自定义模板从新表按 scope/origin/owner/key/version 读取；来源必填/无效组合拒绝、非 NULL owner 唯一性、同名不同来源/产品显式选择、跨产品 record ID/列表隔离、两类管理权限不可互换、系统安装不改自定义模板均有测试；原子幂等安装/发布、摘要冲突回滚、缺表/缺版本/跨域拒绝、无代码 fallback、ONLINE 后不可变、新版本和下线不影响既有冻结定义均有测试 |
| A17 | 模板/DSL 两种参数都可用于 Profile 和 Collet 创建；Profile 默认继承、Collet 完整覆盖不回写、旧 Profile 下新 DSL Collet、空/冲突配置拒绝、stages 条件校验、产品归属及 ONLINE 校验、同名幂等/定义冲突、可选 request_id 收据均有测试；查询/交互/恢复按 Collet 引擎而非父 Profile 分流；不新增产品 API/路由 |

### 13.2 实施切片

按 [plan.md](plan.md) 的 P0–P5：兼容契约 → 编译器/模板 → 增量存储/隔离 → 新 workflow 纵切 → 另外三模式 → 干预/恢复/灰度。每片保持旧执行路径可单独运行；现有创建方法的新参数写入分支最后开放。迁移与恢复能力必须先于新写入上线。

关键设计取舍：使用非 eval 的 typed expression DSL，而不是固定四模式枚举；L6 定义/L5 执行/L4 交接，而不是 L4 反向解释模板；新增独立执行路径，而不是改造旧 MultiRollout；每 Task 多 attempt，而不是每次重试改目标；每根唯一 successor 链，而不是全 Collet 一个 current 指针。

## 14. 本次交付与证据边界

- 交付：本 spec、[research.md](research.md)、[plan.md](plan.md) 和 Backend specs 索引入口；**未修改源码、SQL、旧配置或 skill**。
- 初稿已做：基线契约/源码/测试静态核对；4 个 Markdown 文件的 255 个本地链接/锚点、代码围栏、尾空白检查通过；3 个 YAML 示例经 Backend venv 的 PyYAML 语法解析通过（不等于 DSL 编译/执行）；`git diff --check` 及新增文件 no-index whitespace 检查通过。
- 本次补充（2026-12-07）：按追加需求将实际 skill 名称/版本改为平台配置并在 Collet/dispatch 冻结；将系统模板表纳入首版必需持久化，补齐精确读取、幂等初始化、版本/下线和验收规则。
- 补充检查：4 个 Markdown 文件的 257 个本地链接/锚点、代码围栏、尾空白和 no-index diff 检查通过；4 个 YAML 示例经 Backend venv 的 PyYAML 语法解析通过；`git diff --check` 通过。未执行 DSL 编译、业务测试或迁移。
- 本次表名/来源修订（2026-12-07）：统一改为 `ac_context_collab_collaboration_template`，`origin` 显式区分 system/product_custom；将首版范围扩展为两类模板共表，补齐产品归属、联合唯一性、管理权限与同名精确选择。上一条系统模板持久化/安装证据保留，其“只存系统模板”的范围选择由本次修订替代。
- 表名/来源修订检查：4 个 Markdown 文件的 257 个本地链接/锚点、代码围栏、尾空白及 4 个 YAML 示例语法解析通过；新表名/来源字段一致性、旧表名仅保留在已标注历史记录中的检查通过；`git diff --check` 与 3 个新增文件的 no-index whitespace 检查通过。这些检查不验证 DSL 执行、数据库约束或产品授权实现。
- 本次统一入口修订（2026-12-07）：按用户要求复用 ProductProfileService；两个创建方法各新增可选 collaboration 参数，不另建产品 API/URL。新增 Profile 默认/Collet 实例覆盖、旧 Profile 下新 DSL 实例、可选创建幂等键与原方法查询/交互的 engine 分流规则。本修订替代初稿“独立 Service API/DTO/路由”和强制创建 UUID 的选择；L5 执行/存储隔离不变。
- 统一入口修订检查：4 个 Markdown 文件的 261 个本地链接/锚点、代码围栏、尾空白、4 个 YAML 示例及 1 个 Python 签名示例语法解析通过；两个创建方法的 keyword-only collaboration=None AST 检查、无独立 API/路由的设计文本检查、继承/覆盖及模板表名/来源一致性检查通过；`git diff --check` 通过。上述为文档结构/语法及文本一致性检查，不等于 Protocol 实现、HTTP 兼容、DSL 执行或数据库验证。
- 未做：任何新引擎实现、pytest/完整 CI、目标数据库迁移与锁验证、真实规划/招募/群聊/skill/provider E2E、企业集成或部署。
- 当前 durable knowledge 未改变：不把本提案写成已实现 README 或已接受 ADR。实施验收后再推广到 owning 领域/API/存储契约、Context Boundary 和诊断导航，保留本方案的历史与验证记录。


## 15. 实施记录（2026-12-08）

见 [implementation.md](implementation.md)：公共 opt-in 实现、实际测试/失败/恢复、owning 契约、迁移顺序及尚未关闭的外部验收。原 §14 的“未改源码”仅描述 2026-12-07 的设计交付，不描述本次工作区。
