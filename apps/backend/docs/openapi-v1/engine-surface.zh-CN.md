# Track C —— Engine（运行时）面：`/openapi/v1` 包哪些、不包哪些

[English](engine-surface.md) | **简体中文**

_[`README.zh-CN.md`](README.zh-CN.md) 的参考配套文档。README 是活的状态看板；
本文件是稳定的裁定表：**每一个 engine 端点，以及公共 API 是否包装它。**
谁负责什么、整体进展到哪一步，请先看 README。_

---

## Track C 为什么存在

Track A 和 Track B 都假设公共 API 的数据在**后端库表**里。Bot 的**运行时**不在。
会话、对话、审批、模型 —— 这些都在 Bot 的设备上，由 **engine adapter**
（`src/engine`，端口 `20003`）提供，而今天客户端是**直连**它们的：

1. 前端调 `GET /api/v1/devices/bots/{bot_id}/connection`
   （`adapters/http/devices/router.py:476`）→ `{type, target, token, engine_type,
   url, available}`。
2. 前端把命中前缀的请求重写成 `/proxypass/{target}{path}` 并带上
   `X-PROXYPASS-TOKEN` 头，本地模式则是 `http://{target}{path}`
   （`apps/frontend/src/requestConfig.ts:150-260`）。

这对内部 TeamClaw 前端没问题，对外部租户则是错的。它把 proxypass 拓扑和裸设备
token 暴露了出去，并且让**从未被设计成公共契约的 engine** 成为集成方直接编程的对象。

**Track C 把 engine 面向客户端的 HTTP 包装到 `/openapi/v1/bots/{bot_id}/<component>/…` 之下，
并用一个净化过的 socket 信息端点取代连接信息的移交。**

有两点让它比 Track A/B 更省力：

- **不需要 Track A 阶段，不需要 DDL。** 每一次 engine 调用都以 `bot_id` 为键，而
  bots 已经完成租户隔离（Stage 1，PR #456）。Track C 继承它的方式与 `identity`
  完全相同。**不新增任何表。**
- **传输层已经存在。** `DeviceContextResolver`（全仓唯一 provider 解析点）→
  `DeviceAdapterTransport.invoke()` / `.stream()`
  （`plugin_api/device_adapter_transport.py`）。`CronRelayService` 早在本轮工作开始
  之前就已在生产上跑这条链路服务 `/api/cron`，而
  `openapi_v1/routines/router.py:29` 已经 import 了 `CronRelayServiceProtocol`。
  **routines 就是 Track C 的样板** —— 动手写 handler 前先读它。

---

## 范围规则（这就是全部的决策）

engine 提供 **89 个 HTTP 路由 + 6 个 WebSocket 端点，分布在 25 个 router 中**。
Track C 并不包装其中的大多数。四条规则逐个裁定：

| # | 规则 | 后果 |
|---|---|---|
| **C1** | **前端 → engine 直连（HTTP）** → **包装。** | 这些端点今天在后端没有对应表示。公共调用方没有别的路径可走，所以公共 API 必须提供一条。 |
| **C2** | **前端 → 后端 → engine** → **不在范围内。** | 后端已经为它们提供了对外契约；再包一层 engine 路由会造出第二条、并且会漂移的路径。`/api/cron` 是最清楚的例子 —— 它已经就是 `routines` 类别。 |
| **C3** | **WebSocket** → **不包装。** | 公共 API 返回一条完整的 socket URL（凭据在其中），由调用方自己建连。转发帧等于把 engine 内部帧格式发布成公共契约。 |
| **C4** | **仅 AICoding** → **不在范围内。** | 产品专有面，不属于租户契约。 |

C4 排除的是把 AICoding Engine/Relay 的内部路径原样透传成租户契约；它**不**禁止
OCB 在产品需要时发布自己拥有的 AICoding 产品 API。此类 API 有独立合同，规范见
`aicoding-openapi-guidelines.zh-CN.md`。

C1 的权威清单是 `apps/frontend/src/requestConfig.ts:189-205` 里的 proxypass 前缀
数组 —— 前端会重写到 engine 的那一组路径前缀，就是它。

---

## 公共面 —— 21 个端点

全部按 bot 收敛在 `/openapi/v1/bots/{bot_id}/<component>/…` 之下，全部返回
`openapi_v1/contracts.py` 的 `Envelope[T]` / `Page[T]` 形状。

> **每条路径都以字面量前缀 `/openapi/v1/bots/` 开头。** 下表中的 `…` 只是为了
> 表格宽度而做的缩写。这是硬性约束，不是风格问题：它让 Track C 与既有类别
> 保持一致，而且**网关正是按这个前缀转发到 agentclaw 的**，所以挂在别处的路由
> 在生产上根本不可达。有测试对此做断言。
>
> **`{bot_id}` 在组件名之前。** 最初的五个组就是这样上线的，2026-08-03 被规范化
> 为组件在前，2026-08-15 随整个面的规则反转又改回 Agent 在前 —— 见
> [`README.zh-CN.md`](README.zh-CN.md) 的**寻址规则**。下表用的是当前地址；组件在
> 前的旧地址仍会应答、标记为 `deprecated`，直至日落（见 `README.zh-CN.md` 的
> **待退役地址**）。

### sessions（10）—— engine `/api/sessions` + `/api/session-favorites`

> **一个运维台，整设备可见是明文契约。** _2026-08-09 修订
> （`specs/2026-08-09-openapi-v1-access-expansion/`）；2026-07-30 的原始裁定仅服务
> personal bot，PR #880 增加了 service 草稿。_ 十条路由服务所指 Bot 的**运维者** ——
> 拥有者与 member 级及以上协作者，在任何设备调用之前裁定；其他调用者得到掩蔽
> 404 —— 指向请求指定的阶段（`?stage=`，默认 draft；verify/online 存活时可用）。
> engine 接受 `user_id`、记了日志、然后**丢弃**它 —— `sessions_list()` 根本没有
> `user_id` 参数（`plugins/openclaw/_session.py:125-132`）—— 因此设备返回它持有的
> 全部会话，被准入的运维者会看到所有会话，包括终端用户对话；公开文档明说了这一点。
> 按 session key 里 `user:<id>` 后缀做按调用者过滤属于 **engine**（在未过滤的设备
> 响应之上由后端过滤可被绕过），且已作为扩展目标被否决，而非延后。注意：多实例
> provider 可能把一个已发布阶段扇出到多个设备实例；按阶段寻址的应答描述所指
> binding 的当前实例，不是整个集群。_

| 方法 | 公共路径 | engine 路由 | 说明 |
|---|---|---|---|
| GET | `…/{bot_id}/sessions` | `GET /api/sessions` | `agent_id`、`session_key`、分页 → `Envelope[SessionPage]` |
| POST | `…/{bot_id}/sessions` | `POST /api/sessions` | 请求体为 `title`/`model`/`cwd`，见下 → `201 Envelope[Session]` |
| GET | `…/{bot_id}/sessions/{session_id}` | `GET /api/sessions/{session_id}` | `Envelope[Session]` |
| DELETE | `…/{bot_id}/sessions/{session_id}` | `DELETE /api/sessions/{session_id}` | `Envelope[Deleted]` |
| GET | `…/{bot_id}/sessions/{session_id}/messages` | `GET …/messages` | 分页 → `Envelope[MessagePage]` |
| DELETE | `…/{bot_id}/sessions/{session_id}/messages` | `DELETE …/messages` | 清空历史 → `Envelope[Deleted]` |
| PATCH | `…/{bot_id}/sessions/{session_id}` | `POST …/{session_id}/update` | **差异：** 公共面上部分更新是资源上的 `PATCH`，不是 `/update` 子路径。请求体只有 `title`/`model`，见下 |
| GET | `…/{bot_id}/sessions/favorites` | `GET /api/session-favorites` | 当前用户的收藏会话，分页 → `Envelope[SessionPage]` |
| PUT | `…/{bot_id}/sessions/{session_id}/favorite` | `PUT /api/session-favorites/{encoded_session_id}` | 幂等收藏 → `Envelope[SessionFavorite]` |
| DELETE | `…/{bot_id}/sessions/{session_id}/favorite` | `DELETE /api/session-favorites/{encoded_session_id}` | 幂等取消收藏 → `Envelope[SessionFavorite]` |

**实例选择。** 这些运维路由还接受可选 `device_uuid` 查询选择器。发布态服务 Bot 应使用 `GET …/containers` 的 `data.instances[].id`，并同时传 `stage=online`；后续 session 和 message 调用应继续携带同一选择器。协作者操作他人 Bot 时还需传 `entity_id={owner-id}`，`user_id` 保持为调用者。详见 [OpenAPI 实例选择](../../../../docs/openapi-instance-routing.md)。

`/sessions/{session_id}/files` 及其子操作不暴露 `device_uuid`；创建 Session 时选择的实例不自动保证这些文件操作仍落在同一实例。

### 好友会话文件

好友会话读取（列表、收藏列表、详情、消息、文件列表）区分认证操作者 `user_id`
与会话归属人 `f_user_id`。Bot owner 可在好友鉴权通过后读取该好友的会话；
共享实例使用认证 owner 获取设备连接，但仍按好友筛选后端会话索引。
普通好友不会自动提升为 owner；Caller 模式仍选择好友的独立实例，不切换为
owner 实例。好友文件操作只作用于经过归属校验的该好友会话，不授予 Bot 管理权限。

`GET /openapi/v1/bots/{bot_id}/sessions/{session_id}/files` 支持可选
`f_user_id`：好友对话传当前好友用户 ID，`user_id` 仍为认证调用者，
`owner_id` 仍为 Bot 所有者。省略 `f_user_id` 时保持 owner／MEMBER 协作者鉴权。

好友模式必须同时满足：调用者是该好友或
Bot owner、BCN 确认好友关系有效、ExpertChat 的后端会话索引确认会话属于该好友。
不依据 session key 的用户后缀推断归属；未通过鉴权返回隐藏资源存在性的 404，
好友关系源不可用时返回服务不可用错误，不回退放行。

非 TeClaw 好友 Bot 支持与 owner／显式 MEMBER 协作者一致的会话文件生命周期：
申请上传凭证、完成上传、查询物化状态、列表、内容读取和删除。好友上传与删除必须
显式选择 `caller_runtime_target=caller_instance`；上传接口兼容不携带 `f_user_id`
的现有前端请求，但仍先尝试 operator 权限，只有失败后才按认证用户执行上述好友及
会话归属校验。TeClaw 好友 Bot 不进入这条文件写入路径。

响应结构不变，仍只返回指定 owner／Bot／本人会话下的资源记录。新版前端文件列表、
内容与删除请求应继续显式传 `f_user_id`；owner／协作者调用无需迁移。

这一组有两点不是读者会默认的形状：

- **`total` 是下界，不是计数。** 三条分页路由返回 `SessionPage` / `MessagePage`
  —— `Page` 的子类，其 `total` 语义是*至少有这么多*，当你翻到短于 `page_size`
  的那一页时才是精确值。engine 对这两个集合都不报计数，而唯一能算出计数的办法
  是读完每一条记录：对 sessions 而言那意味着每个 session 一次 `chat.history`
  调用。一个诚实地承认自己是下界的数字，胜过一个错的数字。这也是本 API 上仅有
  的两个不报精确 total 的列表端点；其余类别读的都是我们自己的库。
- **两条分页路由的 `limit` 语义不同。** session 列表是在已物化的列表上分页，
  `limit` 就是页大小；而消息历史先用 `limit` 限定**拉取量**、之后才跳过
  `offset`，所以它的 limit 必须覆盖 offset —— 在那里用页大小的 limit 会从一段
  短到装不下该页的前缀里切片，导致除第一页外全为空。
- **`PATCH` 只接受 `title` 和 `model`。** 工作目录曾被提供又被撤回：两个内置引擎
  中一个会应用它、另一个不声不响地丢弃，那会让同一个请求"成功但什么也没做"，
  取决于该 bot 跑的是哪个引擎。仍然发送它的调用方会拿到 422，而不是一个静默的
  空操作。_2026-07-30 决定。_
- **`POST` 接受 `cwd`，`PATCH` 仍然不接受。** engine 的 session API 在创建请求上
  接收工作目录，并在任何一轮对话开始前把会话绑定到它，因此公共创建路由会转发该
  字段 —— 调用方没填时整个键都不发送，这正是"请引擎用自己的默认值"的表达方式。
  这不是对上一条裁定的翻案：那条裁定否决的是"成功但什么也没做"的工作目录，而在
  创建路径上，返回的会话会报出实际生效的 `cwd`（不建模工作目录的引擎报空），
  所以应答说得清到底发生了哪一种。真正会被静默丢弃的是给*已建立*的会话改绑目录，
  那仍然是 422。_2026-09-03 决定。_
- **会话主体按引擎策略寻址，不按引擎名称写分支。** online Caller 模式服务 Bot
  携带 `f_user_id` 时，注册策略要求独立 Caller 运行时的引擎（OpenClaw、Hermes
  与默认策略）路由到该 Human 的独立实例；在已发布服务运行时内部隔离调用者的
  TeClaw 保持按 stage 绑定寻址，并使用其注册的 session-key codec。创建、列表、
  详情、消息、模型和文件等会话操作共用同一能力投影，避免各接口路由规则漂移。
- **第一次创建独立 Caller 运行时可能仍在置备。** 此时
  `POST …/{bot_id}/sessions` 返回 HTTP `409`、业务码 `409113`、消息
  `Caller runtime is preparing`，并携带 `Retry-After: 3`。该次请求尚未创建会话，
  可以安全重试；客户端应做有界轮询。普通设备未就绪仍保持原有 `409000` 契约，
  不应被当作这一状态转换自动重试。
- **`cwd` 由设备侧把关，不由 Backend 把关。** 会话目录就是 agent 的运行目录，而
  `claude_code` 引擎下的 agent 以 bypassPermissions 运行——因此该值会被约束到设备
  自己配置的工作区根（`AICODING_CWD_ALLOW_ROOTS` / `CONTAINER_WORKSPACE_BASE`），
  且先做规范化，`..` 无法越界。这道闸放在 engine 侧：允许根属于设备配置而非
  Backend 配置，Backend 再存一份就成了 `AGENTS.md` 明令禁止的"把引擎文件系统路径
  写进 Backend"。目前被拒绝的目录在公共面上表现为该组通用的 `502` 而不是 `400`
  —— relay 把除 404/501 之外的 engine 4xx 一律映射为 `EngineUpstreamError`；请求
  被安全拒绝，但状态码描述不足。收窄该映射属于另一个改动。_2026-09-03 决定。_

### engine（4）—— engine `/api/engine`

| 方法 | 公共路径 | engine 路由 | 说明 |
|---|---|---|---|
| GET | `…/{bot_id}/engine/status` | `GET /api/engine/status` | 进程 / 切换阶段 / 连接数 |
| GET | `…/{bot_id}/engine/capabilities` | `GET /api/engine/capabilities` | **Track C 里最重要的端点** —— 见下文《能力》 |
| GET | `…/{bot_id}/engine/available` | `GET /api/engine/list` | **差异：** `list` 是动词路径，公共面改用名词。已注册引擎 + active 标记 + 版本 |
| POST | `…/{bot_id}/engine/restart` | `POST /api/engine/restart` | 只重启 engine 进程；不同于会重新置备容器的 Bot 级 restart |

> **`POST /api/engine/switch` 仍刻意不包装。** PR #494 已经让 `engine` 在
> `PUT /openapi/v1/bots/{bot_id}` 上不可变
> （`extra="forbid"` → 422）；包装 `switch` 等于给那条裁定开后门。而
> engine 进程重启已于 2026-08-17 用带组件名的独立路径加入，避免与 Bot 级重启混淆。

### models（2）—— engine `/api/models`

| 方法 | 公共路径 | engine 路由 | 说明 |
|---|---|---|---|
| GET | `…/{bot_id}/models` | `GET /api/models` | `Envelope[Page[Model]]` |
| GET | `…/{bot_id}/models/{model_id}` | `GET /api/models/{model_id:path}` | **模型 id 里带斜杠**（`openai/gpt-5.3`）。engine 用 `:path` 转换器；公共路由必须在「URL 编码」与「`:path` 转换器」之间定下来并写进文档 |

### nodes（1）—— engine `/api/nodes`

| 方法 | 公共路径 | engine 路由 | 说明 |
|---|---|---|---|
| GET | `…/{bot_id}/nodes` | `GET /api/nodes` | 对齐当前前端使用的只读清单；转发 `status`、`platform`、`limit`、`offset`，返回 `Envelope[list[Node]]` |

只发布列表能力。前端与 Engine HTTP 当前都没有节点注册、解绑或状态写入流程，因此
Track C 不虚构这些写操作。公共投影保留前端稳定字段并改用 snake_case，同时丢弃
Engine 内部 `metadata` / provider raw payload。_2026-08-19 新增。_

### approvals（3）—— engine `/api/approvals`

| 方法 | 公共路径 | engine 路由 | 说明 |
|---|---|---|---|
| GET | `…/{bot_id}/approvals/mode` | `POST /api/approvals/mode/get` | **差异：** 读操作用 `GET` + `session_key` query，不用 `POST` |
| PUT | `…/{bot_id}/approvals/mode` | `POST /api/approvals/mode/set` | `?session_key=` 加上只含 `{mode}` 的 body，与该地址上的读取一致；待退役的 `…/approvals/{bot_id}/mode` 仍保留旧的 `{session_key, mode}` body |
| GET | `…/{bot_id}/approvals/modes` | `GET /api/approvals/modes` | 静态枚举；注意这是 engine 侧唯一**没有**能力门禁的路由 |

### connection（1）—— 新增，engine 无对应物

`GET /openapi/v1/bots/{bot_id}/connection` → `Envelope[Connection]`

`get_device_connection` 的公共替代品。返回可直接使用的 socket，不返回 proxypass 拓扑：

```jsonc
{
  "engine": "openclaw",
  "expires_at": "2026-07-30T12:34:56Z",
  "sockets": [
    {
      "kind": "chat",
      "url": "wss://<gateway>/openapi/v1/bots/messages/ws/<target>/api/openclaw/ws?x-proxypass-token=<scoped token>"
    }
  ]
}
```

`sockets` 是一个**以 `kind` 枚举为字段的列表**（v1 只有 `chat`），不是以
kind 为键的对象。以枚举为键的对象会生成成 `additionalProperties` +
`propertyNames`，而多数客户端生成器会直接丢弃它或摊平成无类型 map —— 那样枚举
就只剩文档意义。列表形式在所有生成器里都能产出真正的类型化枚举，将来加第三个
socket 也是干净的。

这个端点必须守住的规则：

- **v1 只有 `chat` 一个 socket。** 它依当前引擎解析为 `/api/openclaw/ws` 或
  `/api/claude_code/ws`，并回退到通用的 `/api/{engine}/ws`（`api/app.py:310`），
  这样新增引擎也依然可达。**没有 `terminal` socket** —— 它曾被实现又被移除：
  `spec.md` 把"在租户设备上执行任意命令与交互式 shell……在任何范围内"都排除在
  v1 之外，而本参考文档此前与之矛盾。
  `SocketKind` 仍保持为列表上的枚举，将来加第二个 socket 是增量的。
  _2026-07-30 更正。_
- **URL 不透明、完整，且凭据就在其中。** 调用方不拼接任何东西。`target`、`type`
  和裸 `token` **不是**字段 —— 把拼地址的零件交出去，正是本端点要终止的事。凭据
  放在 URL 的 query 而不是配套的 header 里，是因为消费者是浏览器：
  `new WebSocket(url, protocols)` 不接受 header，URL 是它唯一能承载凭据的位置。
  内部 console 打开同一条 socket 用的就是同样的方式。_2026-07-31 更正。_
- **地址是网关的，不是它背后那一跳的。** 对外发布的 origin 取自 `gateway` 配置块
  （`base_url`，由部署 overlay 给定），前缀是
  `/openapi/v1/bots/messages/ws/{target}{path}`，由网关改写到那一跳上。前面没有网关的部署
  —— 也就是 community 构建的常态 —— 是一个有名字的 upstream 错误，不是 500，
  也不是发布一个没人服务的地址。该前缀位于对外发布的 API 命名空间之内，而不是
  主机根路径；并且位于 `bots` 作用域**之内**，而不是与之并列：网关按 path pattern
  解析 domain，因此这个前缀由 engine proxy 服务，而 `/openapi/v1/bots/**` 下的其余
  地址由本服务服务。首段标识这张表面的**归属方**，而不是背后的进程 —— 管理面与运行时
  在这里属于同一个归属方。该占用只在 socket 平面成立，因此发往同一地址的 HTTP 请求
  仍会到达本服务。_2026-08-03 迁移；此前为 `/openapi/v1/engine`。_
- **provider 给的 URL 是被改写地址，不是被重新拼装。** 获取设备连接时仍然请求
  **`ws_conn_mode="relay"`**，provider 也仍然围绕我们给它的引擎 path 拼出一条完整
  URL —— 正是这个 path 透传，才让 `claude_code` bot 不会拿到 openclaw 的默认路径、
  在连接时被 4001 拒掉。之后只改两处：origin 换成网关的，`/proxypass/` 前缀换成
  `/openapi/v1/bots/messages/ws/`。该前缀之后的一切 —— target、引擎 path、provider 自己带的 query ——
  原封不动透传，因此本端点对一套并不属于它的 URL 语法不持任何假设，也不会悄悄丢掉
  没预料到的部分。若 provider 给回的形状是 `/openapi/v1/bots/messages/ws` 前缀无法表达的 —— BaaS 的
  LOCAL 平台返回 `/wsrelay/{session_id}` —— 则直接拒绝而不是发布，这样错误的假设会在
  服务端暴露，而不是变成一条连不上的 socket。_2026-07-31 更正。_
- **`expires_at` 必填**，让调用方知道该重新获取，而不是在 token 过期后静默失败。
  只要签发方给出了过期时间，就以**签发方自己的值**为准：BaaS 链路明确文档化了
  它**忽略**传入的 TTL、由服务端决定，所以在那条链路上本地算出来的过期时间描述的
  是一个并不存在的 token。`DeviceConnectionInfo.expires_at` 承载签发方声明的值，
  且只在该值确实描述本次返回的那个 token 时才填 —— local 链路正常返回的是 BaaS
  未声明过期时间的 HTTP token，只有回落到 WS token 时才填。签发方没给时才回落到
  请求的 TTL（120 分钟，对齐 `core/grt_chat/services/grt_chat_service.py:25`）：
  一个量级正确的上界胜过让必填字段缺失。签发方的值会归一化为 UTC ISO 8601，
  保证两条分支产出同一种格式。_2026-07-30 更正。_
- socket 集合是**由能力推导出来的**，因此本端点与 `…/{bot_id}/engine/capabilities`
  永远不允许互相矛盾。

---

## 完整 engine 清单与逐项裁定

| engine router | 前缀 | HTTP | WS | 裁定 | 理由 |
|---|---|---|---|---|---|
| `api/session` | `/api/sessions` | 7 | — | ✅ **C1 —— 包装** | 在前端 proxypass 列表中 |
| `api/engine` | `/api/engine` | 5 | — | ✅ **C1 —— 5 取 4** | `switch` 排除；进程重启使用组件限定路径，见上文 |
| `api/models` | `/api/models` | 2 | — | ✅ **C1 —— 包装** | 在 proxypass 列表中 |
| `api/approvals` | `/api/approvals` | 3 | — | ✅ **C1 —— 包装** | 在 proxypass 列表中 |
| `api/node` | `/api/nodes` | 1 | — | ✅ **C1 —— 2026-08-19 已包装** | 工坊现在需要与前端一致的只读节点清单；没有增加推测性的写操作 |
| `api/cron` | `/api/cron` | 10 | — | ⛔ **C2** | **已经是 `routines` 类别** —— 后端 `/api/cron` → `CronRelayService` → engine。在前端 proxypass 列表里被显式注释掉（`requestConfig.ts:195`） |
| `api/file` | `/api/file` | 5 | — | ⛔ **C2** | 后端在服务端调用 `/api/file/{read,upload,list,remove,rmtree}`；前端从不 proxypass 它 |
| `api/skills` | `/api/skills` | 10 | — | ⛔ **C2** | 后端 `skills_pool` / `skill_center` 驱动 layout、symlink、bindpath；属内部文件系统机制，没有面向租户的契约 |
| `api/mcp` | `/api/mcp` | 10 | — | ⛔ **C2** | 后端把 MCP 配置推送到设备；公共 `mcp` 类别（市场 + 调用方配置）才是租户契约 |
| `api/resource_materialization` | `/api/resource-materializations` | 2 | — | ⛔ **C2** | 后端 `session_resources` 在服务端调用 |
| `api/bot` | `/api/bot` | 1 | — | ⛔ **C2** | `POST /config` —— 后端 `bot_public` 同步路径 |
| `api/bash` | `/api/bash` | 1 | — | ⛔ **C2** | 后端已有 `POST /api/v1/devices/exec_shell`；无论如何，在租户设备上执行任意 shell 都不该是 v1 的公共契约 |
| `api/work_item` | `/api/work-items` | 3 | — | ⛔ **C2** | 经由后端 |
| `api/session_favorites` | `/api/session-favorites` | 3 | — | ✅ **包装** | 作为 sessions 子资源公开；公共调用方使用 sessions 列表返回的原始 `session_id`，Backend 负责上游路径编码。_2026-08-18 加入。_ |
| `api/routers/openclaw_http` | `/api/openclaw` | 3 | — | 🟡 **延后** | `test-connection` / `disconnect` / `config`。它在 proxypass 数组里写作 `'api/openclaw'` —— **没有前导斜杠**，因此 `url.startsWith()` 永远匹配不到 `/api/openclaw/...`，该条目按现状是死的（`requestConfig.ts:191`）。而且是 openclaw 专有的网关调试工具 |
| `api/default_config` | `/api/openclaw` | 1 | — | 🟡 **延后** | 同一个失效前缀条目 |
| `api/zero_check` | `/api/openclaw/zero-check` | 2 | — | 🟡 **延后** | 同一个失效前缀条目 |
| `api/web_shell` | — | 2 | 1 | ⛔ **C3 / 非 v1** | `GET /terminal`、`/terminal/health`、`WS /ws/terminal`。也**不能**经 `…/{bot_id}/connection` 触达 —— 终端 socket 曾经实现过又被移除（见上文 connection 条目）；那两个 HTTP 路由是 shell 自身的引导 |
| `api/routers/ws` | — | — | 1 | 🔌 **C3 —— 连接信息** | `/api/openclaw/ws` |
| `api/routers/claude_code_ws` | `/api/claude_code` | — | 1 | 🔌 **C3 —— 连接信息** | `/api/claude_code/ws` |
| `openclaw/router` | `/api/openclaw` | — | 1 | 🔌 **C3** | `/client` —— 网关侧 socket，不是租户 socket |
| `api/app`（模块级） | — | 6 | 2 | ⛔ / 🔌 | `/health`、`/readiness`、`/config`、`/test-connection`、`/disconnect`、`/api/evaluation/report` 属运维面。`WS /ws` 与 `WS /api/{engine}/ws` 是通用对话 socket → `…/{bot_id}/connection` |
| `api/aicoding_sessions` | `/api/aicoding/sessions` | 10 | — | ⛔ **C4** | 仅 aicoding |
| `api/aicoding/skill_router` | `/api/aicoding` | 1 | — | ⛔ **C4** | 仅 aicoding |
| `api/aicoding/data_proxy_router` | `/data` | 1 | — | ⛔ **C4** | harness-data 反向代理 |

前端 proxypass 列表里还有两个前缀 —— **`/api/teclaw`** 与 **`/api/notify`** ——
在 OSS engine 中**没有对应 router**，它们属于 corp/teclaw 构建。没有东西可包；
若将来它们进入本仓库，则属于 C1 候选，届时必须重审本表。

---

## 每个 Track C handler 都会继承的契约机制

Track C 复用 Track B 的基建（`responses.py`、`contracts.py`、`principal.py`、
`errors.py` —— 见 README 的《Track B —— 可复用的公共 API 基建》）。下面这五项是
**Track C 新增的**，应当只建一次，而不是每组重复。

### 1. 两套信封必须合成一套

engine 返回 `ApiResponse{success, data, message, warning, total}`
（`src/engine/.../api/response.py`）；公共 API 返回 `Envelope[T]` / `Page[T]`。
一个映射 helper，不是七个：

- `data` → `Envelope.data`，配合每组各自的形状映射。
- `total` → `Page.total`。
- `success: false` → 抛异常，不要透传 —— 带着 `success: false` 的 `200`
  绝不能到达公共调用方。
- **engine 的 `warning` 被刻意丢弃。** 它是能力*受限*信号，但那些字符串是内部
  工程文案且不总是英文；而且规则 C2 把除一个以外的全部 limited 能力都挡在本面之外
  —— 只有 `claude_code` 的 `SESSION_CREATE` 能触达，而那条说明讲的是 session key
  如何建立，并非结果不完整。它只**记录在服务端日志**，不再往外传。`Envelope`
  保持不变；`…/{bot_id}/engine/capabilities` 才是调用方发现限制的地方。_2026-07-30 决定。_

### 2. 能力是公共契约的逃生舱

engine 的每个 handler 都会调用 `check_capability()`
（`src/engine/.../api/caps.py`）：不支持 → **501**（携带引擎声明的 `fallback`
文案），受限 → body 里带 `warning`。支持集合因引擎而异（`openclaw`、
`claude_code`、`aicoding`、`teclaw`、`hermes`），因此**同一个公共路径，对同一租户
名下的两个 bot 会给出不同答案。**

- `CapabilityNotSupportedError` / 传输层的 501 需要一条 `ENVELOPE_ERRORS` 条目，
  配固定公共文案，并指引调用方去看 `…/{bot_id}/engine/capabilities`。
- 这正是 `…/{bot_id}/engine/capabilities` 进入 v1 而非延后的原因：它是调用方在事前判断
  另外 17 个端点里哪些会被自己的 bot 真正应答的唯一方式。

### 3. `user_id` 必须来自 principal，绝不来自调用方

若干 engine 路由把 `user_id` 作为 **query 参数**（`GET /api/sessions`、
`POST /api/approvals/mode/get`、`/api/session-favorites`）。在公共面上，它们由请求
的**已验证调用者**填充（显式 user-id 变更要求的 `?user_id=`，必须等于 principal），
并在请求 body 中出现时**予以拒绝**（body 上 `extra="forbid"`，query 模型里显式
不收）。原样转发未经验证的值就是同一租户内的跨调用方冒充 —— 隔离守卫抓不到它，
因为 engine 根本没有租户维度。_2026-08-09 修订：共享 Bot 上实际操作者可能是协作者，
因此写入的是操作者本人的 id，不必然是拥有者的。_

`/api/sessions` 与 `/api/models` 上的 `engine=` 覆盖参数同理：**bot 的当前引擎
才是权威**，不要暴露它。

### 4. 设备就绪是公共错误，不是 500

冷启动、休眠或正在重启的设备会让每一次 engine 调用在传输层失败。请复用
`core/bot_management/readiness.py`（#494 抽出的），而不是另造一套策略，并为全部
18 个端点定下**同一种**行为：掩码 `409 device not ready`，还是自动唤醒后重试。
无论选哪种，`GET /openapi/v1/bots/{bot_id}/status` 仍然是告诉调用方*原因*的端点。

### 5. 封闭值集合用枚举，开放的保持字符串

这是一份对外的、会被生成工具消费的契约，所以真正封闭的值集合应当以真枚举而不是
裸 `str` 抵达客户端生成器。有四个符合条件 —— `SocketKind`（v1 只有 `chat`，
我们自己定义）、`ApprovalMode`（`approve` | `on-miss` | `never`）、`MessageRole`
（`src/engine/.../core/session/models.py:46` 处真实的 `Literal`），以及
`EngineName`（复用 bots 类别已有的，不要另立一份）。

同样重要的是，下面这些**保持字符串**，因为来源本身是开放的，硬造枚举会在出现第
一个新值时炸掉：`Session.permission_mode` /
`.runtime` / `.model`、engine status 里的 `process` 与 `transition` 字典，以及
**能力名**（engine 的 `Capability` 枚举虽然封闭，但明确声明"新增条目是安全的"，
因此在*响应*字段上用严格枚举，会把一次本应向后兼容的 engine 发布变成对外 500）。

动手写枚举前值得知道的两个坑：

- **审批模式不是一套词表，而是两套，并且哪套都没有被强制。**
  `core/approval/models.py:15-19` 把规范三元组写作 **`always` / `on-miss` /
  `never`**，紧接着又声明了一个六值 `Literal`，多出来的三个是别名
  （`approve`≈`always`、`on_miss`≈`on-miss`、`off`≈`never`）。而
  `GET /api/approvals/modes` 公布的是*第三种*组合 ——
  **`approve` / `on-miss` / `never`**（`approvals/router.py:104-125`）。
  没有任何地方做归一化：`plugins/openclaw/_approval.py:57` 把字符串原样转发给
  上游，`core/adapters/openclaw/approval.py:76` 回显的是**请求里的** mode 而不是
  真正提交的值 —— 与它自己的 docstring 相矛盾。本地 stub 返回 `"auto"`
  （`local/openclaw/plugin_impl.py:93`），是 `Literal` 之外的第七个值。后端还
  各自保留了两份同样的列表（`adapters/http/approvals/router.py:117,175-185`）。
  **所以：请求上用枚举**（公布的那三个 —— 只发布一种拼写），
  **响应上用 `str`**（响应端用严格枚举会在 local / singlebox stub 上直接 500）。
- **枚举没有逐成员说明就没什么价值。** OpenAPI 没有原生的成员说明位，所以用
  `json_schema_extra={"x-enum-descriptions": {...}}` 再加字段描述里的散文说明，
  并让枚举继承 `str, Enum`，这样 schema 才会输出 `type: string` + `enum`。

**被包装分组的能力矩阵**，来自 `engines/openclaw/engine.py:55-134` 与
`engines/claude_code/engine.py:45-105`：

| 组 | openclaw | claude_code |
|---|---|---|
| sessions（list/get/delete/messages/update） | ✅ | ✅ |
| sessions **create** | ✅ | ⚠️ limited —— 会返回真实的 warning 文案 |
| approvals get/set | ✅ | ❌ 501，且未声明 `fallback` |
| models | ✅ | ✅ |
| engine status/capabilities/available | ✅ 无门禁 | ✅ 无门禁 |

`claude_code` 的 **limited** `SESSION_CREATE` 是本面唯一能触达的 limited 能力
—— 另外四个（`MCP_START`、`MCP_STOP`、`MCP_TOOLS_CALL`、`SKILLS_EXECUTE`）都落在
规则 C2 排除掉的路由上。这也正是那条说明只记日志、不放进响应的原因。

一处刻意的背离：`GET /api/approvals/modes` 是 engine 侧唯一**没有**能力门禁的
路由（`approvals/router.py:104`），所以在 `claude_code` bot 上它照样公布三个模式，
而 get 与 set 都返回 501。公共侧的 `…/{bot_id}/approvals/modes` 以 `APPROVAL_SET` 为门禁，
使它列出的每个模式都是写入端点真正接受的值。之所以取写能力而非读能力：engine
把 `APPROVAL_GET` 与 `APPROVAL_SET` 定义为两个独立能力，并分别为两条路由各设一
道门禁，因此引擎可能只声明读而不声明写；此时若以读为门禁，就会公布三个"可选"
模式，而每一个 `PUT` 都返回 501。（`Capability.APPROVAL_LIST` 定义在
`core/engine/capability.py:84`，但**没有任何引擎声明它、也没有任何路由检查它**
—— 是死代码。）

### 6. 传输层抛出的错误

`DeviceAdapterTransport` 会抛 `DeviceAdapterEndpointNotFoundError`（设备返回 404
—— 该运行时不提供此端点）、`DeviceAdapterHTTPStatusError`（其它非 2xx）和
`DeviceAdapterTimeoutError`。三者都需要 `ENVELOPE_ERRORS` 条目。按 README 里
Track B 的坑：**基类放最后** —— `ENVELOPE_ERRORS` 按插入顺序第一个
`isinstance` 命中即返回。

---

## 隔离：Track C 需要什么、不需要什么

- **不需要 Track A 阶段。** 没有新表，没有需要加 `avernet_tenant` 的对象。
- **不需要 DDL。** README 的带外库表变更小节不新增内容。
- **隔离完全来自 `bot_id` 查询。** 每个 handler 在触达设备**之前**，都要先用
  `caller_owner_id(principal)` 收敛地经 bot service 解析该 bot。外部或跨租户的
  `bot_id` 必须是**掩码 404**，与"无此 bot"逐字节一致 —— `BotModel` 上的
  Track A 守卫免费提供这一点，方式与 `identity` 完全相同。
- **只能通过已解析的 bot 触达设备。** 任何 handler 都不得接受调用方传入的
  `binding_id`、`device_uuid` 或 `target`。

---

## 路由注意事项

这些组位于 `/openapi/v1/bots/{bot_id}/{sessions,engine,models,approvals,connection}`
—— 各自处在 Agent 之后、在再下一段上分叉，因此彼此之间不可能互相遮蔽，相互顺序是自由的。
但它们仍必须注册在 bots 组之前，与待退役的组件在前的旧地址、以及账户级字面量
（`check-name`、`ceiling`、`authorized`、`mcp`、`logs`、`loadtest`）一起 —— 真正依赖
先于 `/openapi/v1/bots/{bot_id}` 命中的正是后面这些。

_沿革：这些组最初就比 `{bot_id}` 通配符深一段，2026-08-03 被移到它之上，2026-08-15 又
移了回来 —— 整个面现在都是 Agent 在前，它们顺序自由的理由回到了最初那个。本节原先提示
的那处近似冲突两种形态下都不存在：按 bot 收敛的 MCP 是
`/openapi/v1/bots/mcp/{bot_id}/...`，嵌套在市场组自己的字面量**之下**而不是从另一侧与
之竞争，因为 `mcp` 正是那些不指向单一 Agent 的组之一。Track C 不新增它（规则 C2）。_

---

## 已定的决策

- **2026-08-19 —— 增量恢复只读 nodes。** 当前前端只 proxypass
  `GET /api/nodes`，Engine 也只提供这一条 HTTP 操作，因此公共面只增加
  `GET /openapi/v1/bots/{bot_id}/nodes`。它继承运行时 owner/editor、Bot grant 与
  stage 门禁；节点注册、删除和状态写入仍不纳入。
- **2026-07-30 —— 采纳范围规则（C1–C4）。** 包装前端直连的 engine HTTP；经由后端
  的 engine 调用交给已经在其之上的后端契约；socket 返回连接信息而不是转发；排除
  aicoding。
- **2026-07-30 —— v1 面定为 16 个端点**：sessions 7、engine 3、models 2、
  approvals 3、connection 1。**移除 nodes** —— 前端确实 proxypass 了
  `/api/nodes`，按规则 C1 本应包装，但产品并不需要在公共面上暴露节点清单。
  以后可增量加回。
- **2026-07-30 —— 排除 `engine/switch` 与 `engine/restart`**，以保住 #494 的引擎
  不可变裁定，并避免出现两个重启动词。
- **2026-07-30 —— `session-favorites` 与 `/api/openclaw` HTTP 三件套
  （外加 default-config、zero-check）延后**，不是取消。两者都是增量的：以后再加
  不会破坏任何已发布的契约。
- **2026-07-30 —— sessions 组与 connection 端点仅服务 `personal` bot**；
  `service` 返回 `501`。`BotType` 是 `Literal["personal", "service"]`，而 PR #494
  已经允许外部租户创建两者之一，所以这是真实存在的情况，不是假设。其余三个组两种
  类型都服务。_已两次被取代：PR #880（2026-08-07）让全部五个组服务 service bot 的
  未共享草稿；2026-08-09 的访问扩展
  （`specs/2026-08-09-openapi-v1-access-expansion/`）用运维者裁定取代共享 Bot 拒绝，
  并使 verify/online 阶段可寻址（`?owner_id=`、`?stage=`）。_

  connection 是在评审过程中被纳入这条裁定的，理由来自 sessions 组，而非它自身。
  它发布的 socket 不论标成什么，作用域都不止于对话：引擎的 WebSocket 服务端在
  `hello` 中通告 `sessions.list`、`sessions.patch`、`sessions.delete`、
  `sessions.reset` 以及 `exec.approvals` 系列方法，授予 `operator.admin`，并把
  未处理的方法转发给当前引擎的 relay 插件。在 `service` bot 上发布它，等于通过
  socket 交回 sessions 组正用 `501` 拦下的那批数据 —— 前门锁了，窗户还开着。
  给 token 本身收窄作用域需要引擎侧改动；这个门禁才是本面负责的部分。
- **2026-07-30 —— 对话仍然是 WebSocket。** 不做 `POST /chat`，不做 SSE。公共 API
  交还 URL 与 headers，socket 由调用方自己持有。
- **2026-07-31 —— `service` bot 走其**发布态**运行绑定解析**，而不是
  `ac_bots.binding_id`。这是评审针对上面那三个两种类型都服务的组提出的。该字段存的
  是发布前的 draft binding —— 在 BaaS 链路上就是 owner 自己的个人设备，而发布产生的
  binding 根本不在这一列上（`BaasConnInfoBuilder._resolve_bot` 记录了同一处分裂）——
  所以 by-bot 入口会把已发布 bot 的 engine / models / approvals 调用发到错误的设备
  上；或者在 draft binding 被释放后，明明发布态 bot 是健康的，却报“设备未就绪”。真正
  在跑的 binding 是发布单的 `ext.binding.online`，用公共的 `select_stage_bind_id`
  选取，再经 `resolve_for_binding_invoke` 解析。**不回落到 draft**：没有发布态运行
  绑定的 bot 一律按“设备未就绪”处理，跟未开通的 personal bot 同一个答案，因为回落到
  draft 正是这里要修掉的缺陷。

  **该查询以 `ac_bots` 主键为键，而不是 `bot_id`。** 这是紧接上一轮的评审发现的，也是
  这条裁定中更关键的一半。`bot_id` 在不同 owner 之间**并不唯一** —— 该列没有唯一约束，
  且 `create_bot_for_others` 会给每个用户建一个叫 `default` 的 bot —— 所以按
  `(bot_id, env)` 查会选中“环境内最近一次发布成功”的那条记录，可能把这个调用方的请求
  转发到**另一个 owner 正在运行的设备**上。先按 owner 作用域解析 bot，并不能约束一条
  根本没提到那一行的后续查询，因此把那一行的主键通过 `BotFacts` 透传下来作为查询键。
  改成按 `owner_id` 过滤同样能堵住这个洞，但会重新引入
  `get_latest_success_by_source_bot_id` 记录的那个漏查问题 —— 组织 bot 的发布单可能
  是在另一个工号下创建的。用主键则两个问题都没有。
- **2026-07-31 —— 设备解析绝不在事件循环上执行。** 它是同步的，且 provider 那一段是
  阻塞式网络 I/O —— BaaS 链路的 bot 要经 `BaasService.get_ws_info`，那是一个超时 30
  秒的同步 `httpx` 调用 —— 所以一次慢查询就会占住 worker 的事件循环，拖垮该 worker 上
  所有不相干的请求。relay 与 connection 端点都把它放进工作线程执行，与
  `CronRelayService` 已有的做法一致。

## 留给 SDD 的开放问题

1. **`Envelope` 上的 `warning`** —— 增加可选字段（推荐）、走响应头，还是丢弃该
   信号？涉及共享的 Track B 契约。
2. **就绪行为** —— 掩码 `409` 还是自动唤醒后重试，18 个端点统一。
3. **带斜杠的 `model_id`** —— `:path` 转换器还是强制 URL 编码。
4. **分页** —— engine 收 `limit`/`offset`；公共 `Page` 形状必须干净映射，包括
   `/api/models` 这个返回扁平列表、没有 `total` 的路由。
5. **超时** —— `DeviceAdapterTransport.invoke()` 支持逐调用超时；公共面需要为每组
   定一个写进文档的截止时间。

## Routines 运行目标

七个 `/openapi/v1/bots/{bot_id}/routines` 方法复用现有 Cron relay。
`runtime_stage` 取 draft/verify/online，代表 Bot 运行态。创建的三个目标字段
`runtime_stage`、`device_uuid`、`operator_id` 放 JSON body，其余六方法放 query；
`user_id`、`entity_id`（旧别名 `owner_id`）继续放 query，正式认证、grant、角色及编辑锁保持原规则。

引擎报告例程不存在时，详情接口返回 HTTP 404。引擎路由不可用或上游故障时返回 HTTP 502，读取超时返回 HTTP 504。
手动触发响应的 `status="completed"` 表示触发已分发或入队，实际执行结果从例程运行历史查询。

```json
{"name":"每日汇总","trigger":{"type":"schedule","cron":"0 9 * * *"},"command":"汇总昨日工作","runtime_stage":"online","device_uuid":"existing-device-uuid","operator_id":"authorized-caller"}
```

后续详情、编辑、删除、立即执行及历史查询通过 query 携带同一目标三元组，例如：
`GET /openapi/v1/bots/<bot-id>/routines/<routine-id>?user_id=<acting-user>&entity_id=<owner>&runtime_stage=online&device_uuid=<device-uuid>&operator_id=<caller>`。
PATCH body 仍为原内容字段，例如 `{"enabled":false}`；路由字段不会进入引擎任务 body。

| 方法 | 省略 stage | 目标与发布态行为 |
| --- | --- | --- |
| 列表 | 聚合可用 stage，以及当前获授权用户已有 online Caller 实例 | 显式 draft 恢复原草稿范围；指定实例/Caller 必须显式 stage |
| 创建 | 原草稿创建 | 显式 stage 选择一个已有运行目标，多副本需 UUID |
| 详情/PATCH/DELETE/run | draft | UUID/Caller 定向一个容器；仅 stage 的发布态 PATCH 只允许 enabled 且可能广播，run 可能广播，DELETE 仍禁止 |
| runs | 先校验目标组合，再采用 draft | 只有 operator 进入 Caller 定向；仅 UUID 的发布态保留设备筛选；draft+UUID 无 operator 仍拒绝 |

operator 仅选择 Caller，不授予权限。选择他人 Caller 额外要求 Bot ADMIN；真实 human principal
与 owner/acting user/operator 分开，app-only 沿现有 grant 的 acting user 语义。Caller 不存在时不自动创建、
不回退父服务。POST 类型/枚举/长度 schema 错误保持422；query、跨字段和领域目标错误分别沿用400/403/404/409/504。

Routine/Run 回包保留可信 stage/device/operator 元数据；旧路径未报告时为 null。
按 `(owner_id,bot_id,runtime_stage,device_uuid,operator_id,routine_id)` 定位一行，同 ID 不同实例保留多行。
列表/历史页增加 `failed_targets`；历史稳定按时间倒序，total 只代表本次已取回记录数。
弃用地址保持原契约，不增加目标能力。

stage-only PATCH/run 的广播成功响应新增局部 `RoutineOperationBatch` 分支，含 results/succeeded/failed/failed_targets。
run 的 completed 表示触发已确认，时间戳仍为 null，实际执行结果查 runs。relay 明确失败时使用标准错误
Envelope（data=null），部分已执行也不自动重试。读取 success=true 且空 data、failed_targets 非空时，
保留成功 HTTP 状态及失败元数据，不能伪装为完全无任务。
