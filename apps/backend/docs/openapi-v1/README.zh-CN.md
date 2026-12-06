# `/openapi/v1` 公共 API + 租户隔离 —— 团队交接文档

Bot 公开风险接口以完整的 `bot_id:entity_id` 路径身份寻址，复用声明式的显式 ADMIN
权限检查和现有 Bot 应用授权。应用单独调用时指定被委托的 `user_id`，请求同时校验
应用的有效 Bot 授权和该用户当前的协作权限。风险申请的操作者及审批申请人仍为被委托
用户。鉴权与 handler 复用同一份请求级 Bot 上下文；发布前和审批回调时仍重新核对输入
与用户权限。

[English](README.md) | **简体中文**

_这是一份"活文档"，用于协调跨多个会话交付公共 `/openapi/v1` API 的工作。它是我们
共享的地图：什么已完成、什么还没做、谁在做什么，以及各部分如何拼在一起。_

> **📌 请持续更新本文件 —— 这正是它存在的意义。**
> 只要有一项工作落地（隔离了某个阶段、接通了某个类别、做出了某个决定），**就在完成该工作
> 的同一个 PR 里，同步更新状态看板以及受影响的章节。** 我们每个人都靠读这份文档来把握
> *全局*，而不必去逐一翻看其他分支。一份过时的看板比没有还糟 —— 它会让人重复劳动或产生冲突。
> 经验法则：_如果你的改动挪动了某个复选框，就把这里也挪一下。_
>
> 如何更新：翻转 `State`（状态）单元格（`⬜ TODO` → `🔧 IN PROGRESS <名字>` →
> `✅ DONE — PR #___`），在底部的 **Changelog（变更记录）** 里追加一条带日期的记录，
> 并修正任何已经过时的描述。小步更新，勤更新。

请结合更深入的工程交接文档，以及 `apps/backend/specs/` 下的 SDD 文档一起阅读 ——
`2026-07-26-tenant-isolation-foundation/`（Track A Stage 1，已随 PR #456 合并）
与 `2026-07-27-openapi-v1-bots-track-b/`（Track B bots，已随 PR #494 合并）。
两者各自都带有 `spec.md`、`plan.md`、`tasks.md`。

**Track C**（包装 Bot 的 *engine* 运行时）的逐端点裁定放在配套参考文档：
**[`engine-surface.zh-CN.md`](engine-surface.zh-CN.md)**
（[English](engine-surface.md)）。本 README 仍是唯一的状态看板；清单在那个文件里。

前端接入会话收藏能力时，请参考
**[`session-favorites.zh-CN.md`](session-favorites.zh-CN.md)**。

AICoding 专属公共产品接口请参考
**[`aicoding-openapi-guidelines.zh-CN.md`](aicoding-openapi-guidelines.zh-CN.md)**。
它们是 OCB 自己定义的产品契约，不是 Track C 的 Engine 透传。

---

## 全局视角（请先读这一节）

**目标：** 实现公共 `/openapi/v1` API，其调用方是**外部注册租户**。它位于
`apps/backend/src/agentclaw/community/adapters/http/openapi_v1/*`。其中 **bots**、
**mcp**、**channels** 与 **skills** 类别已有实现 handler；其余类别保留各自在下方看板中的 readiness 状态。

> 🔒 **这套界面端到端仍不可被真正调用，但原因已不再是"桩"。**
> `require_principal` 现在会真正校验网关签发的 `X-Avernet-Principal` 令牌，
> `resolve_avernet_tenant` 也会真正从中读出租户（见下文**认证接缝**一节）。上游还有
> 网关的签发 PR（[#599](https://github.com/inclusionAI/Avernet/pull/599)）**已合并**，
> 因此 `dev` 上确实会转发这个头 —— `user` 调用方现已端到端跑通（2026-08-02 对着真实
> 签名器验证过）。仍挡在**外部租户**与 `200` 之间的是"谁可以调用"：网关的
> `route_security` 要求由 Google 链解析出的 `user` 身份，而持访问密钥（access key）的
> 租户满足不了它；且自 2026-08-02 起后端会独立拒绝任何不指向终端用户的身份集合。
> 放宽它属于委托工作线，不是改一行配置。
> "bots 做完了"的含义不变：处理器、契约和测试做完了。

关键难点：内部的 `/api/...` 界面与公共的 `/openapi/v1` 界面**共享同一批表、仓储
（repositories）和服务（services）**。因此，一个会返回真实数据的公共端点，如果没有隔离，
就会读到*内部*租户的数据。防止这一点，正是这项工作存在的原因。

因此，工作被拆分为**三条主线（Track）**：

- **Track A —— 租户隔离基础设施。** 在接通任何公共端点之前，先让*两套 API 界面之下的*
  每一类数据都做到按租户隔离。**Track A 按设计不实现任何端点** —— 它是底层管道。
- **Track B —— 公共 API 实现。** 把七个 `/openapi/v1` 类别处理器接到已有的服务上。
  **这才是真正落地端点/API 代码的地方。** 每个类别都依赖于其数据已先经过 Track A 的
  隔离。Skills 的 implementation/CI 已完成，但 schema 和 pre-production 发布闸口仍待完成；
  详见其看板行。
- **Track C —— Engine（运行时）面。** _2026-07-30 新增。_ 把 engine adapter 面向
  客户端的 HTTP 包装到 `/openapi/v1/bots/<component>/{bot_id}/…` 之下，并用一个净化过的
  socket 信息端点取代 `get_device_connection` 的移交。**当前六组共 18 个端点，均已实现**
  （PR #630 为基线，后续增加 engine restart 与只读 nodes）。

> ⚠️ **唯一需要避免的误解：** "隔离 Stage N 已完成"**并不**意味着任何 API 端点被实现了。
> Track A 的每个阶段都只是底层管道（可复用机制 + 该类别的记录）。API 端点落在
> Track B —— 每个类别状态以看板为准；实现完成本身不代表类别已经 release-complete。
>
> ⚠️ **Track C 没有对应的 Track A 阶段，这是对的。** Track A 与 Track B 是成对的
> （先隔离一个类别，再接通它的端点）；Track C 不是。它的数据在 Bot 的设备上，
> 不在后端表里，因此没有任何对象需要加 `avernet_tenant`，**也没有 DDL**。隔离
> 完全来自"触达设备之前先经 bots 守卫（Stage 1 ✅）解析 `bot_id`" —— 与
> `identity` 没有自己的阶段是同一个道理。别去找一个并不存在的 Track A 阶段。

---

## 谁在做什么

我们按**纵向切片（vertical slice）**分工：每个人端到端地负责若干数据类别 —— 既包括它的
**Track A** 隔离阶段，也包括它的 **Track B** 端点。这样一来，一个 Track B 类别就绝不会被
*另一个人*负责的 Track A 阶段卡住。（你举的 `mcp` 例子：`mcp` 的 Track B 依赖 `mcp` 的
Track A，所以两者都归同一个人。）

| 成员 | 负责（纵向切片） | Track A 阶段 | Track B 端点组 |
|---|---|---|---|
| **totalfrank** | bots、mcp、**skills**（共担） | 1（bots ✅）、5（mcp）、4（skills，共担） | bots、mcp、skills（共担） |
| **lucas-xzp** | resources、routines、identity、**skills**（共担） | 2（resources）、6（routines）、4（skills，共担） | resources、routines、identity、skills（共担） |

- **totalfrank** 同时负责**可复用的 Track A 机制**（在 Stage 1 / PR #456 中构建）—— 其余
  阶段都复制这套模式。
- **skills 由两人共担**（第三优先级，但也是最棘手的 —— 见其端点表里的说明）。把它的 Track A
  阶段和端点在两人之间分好，动手前先商定一份共同的子计划。
- **identity**（仅 Track B）没有自己独立的 Track A 阶段：它的数据是 bot 的子资源，因此已由
  **bots 隔离（Stage 1 ✅）** 覆盖。为均衡工作量分给 **lucas-xzp**；它唯一的依赖已经满足，
  因此不构成跨人阻塞。

### 优先级分层（先做哪些）

| 层级 | 类别 | 负责人 |
|---|---|---|
| **P1 —— 第一优先** | bots、mcp、resources、routines | bots + mcp → totalfrank；resources + routines → lucas-xzp |
| **P2 —— 第二优先** | identity | identity → lucas-xzp |
| **P3 —— 第三优先** | skills | **共担**（totalfrank + lucas-xzp）—— 最复杂的类别 |

在各自的分工里，先做 **P1** 切片，再做 P2，最后做 P3。skills（P3）是共担且最复杂的那个 ——
等 P1/P2 的工作跑起来后两人一起攻。

> **共同的闸口 —— 已解除（2026-07-27）。** 任何触及 bots 的工作原本都要等 **PR #456**
> 合并；它已经合并，这个一次性闸口不复存在。两位负责人现在可以各自并行推进自己的切片。

_具体每个切片要实现哪些端点，见下方的 **各组件端点清单**。_

---

## 状态看板（工作落地时请更新）

### Track A —— 租户隔离基础设施
| 阶段 | 范围（数据） | 负责人 | 优先级 | 状态 | 完成判据 |
|---|---|---|---|---|---|
| 1 | 机器人记录（`ac_bots` / `BotModel`） | totalfrank | P1 | ✅ **DONE —— PR #456 已于 2026-07-27 合并** | —— |
| 2 | 资源（`ac_resource`） | lucas-xzp | P1 | ✅ DONE —— Phase 0（分支 `rongzhi_0727`） | 列 + 守卫 + 测试通过；内部 API 不变 — 已验：to_dict 不含 tenant、guard 直接表达式非 lambda、Changelog 见下 |
| 3 | 渠道（`ac_channel_config`） | Bot 工坊 | P1 | ✅ **2026-08-19 已实现；DDL 待执行** | tenant 列 + tenant 前导索引 + 守卫 + 隔离测试；DDL 必须先于代码部署 |
| 4 | 技能（skill 相关表） | totalfrank + lucas-xzp | P3 | ⬜ TODO | 同上 |
| 5 | MCP 配置（`ac_user_mcp_config` + `ac_bot_mcp_call_config`） | totalfrank | P1 | ✅ DONE —— **PR #564** | PR #564 合并后 |
| 6 | 例程（Routines） | lucas-xzp | P1 | ⬜ TODO | 同上 |

> Stage 1 同时构建了后续每个阶段都会复制的**可复用机制**（见下文）。它是地基，
> 不只是"机器人"。

### Track B —— 公共 API 实现（端点真正落地之处）
_按优先级分层排序。_
| 类别 | 负责人 | 优先级 | 路由 | 状态 | 依赖 |
|---|---|---|---|---|---|
| bots | totalfrank | P1 | `openapi_v1/bots/router.py` | ✅ **DONE —— PR #494 已于 2026-07-29 合并**（13/13 端点） | ~~Track A 阶段 1~~ ✅ |
| token / caller identity | liaoxianhao | P1 | `openapi_v1/token/router.py` | 🔧 IN PROGRESS —— 两种能力已迁移，待 OCB Gateway SOFA 配置同步 | 用户 Principal + 浏览器 HttpOnly `IAM_TOKEN` Cookie |
| mcp | totalfrank | P1 | `openapi_v1/mcp/router.py` | ✅ **DONE —— PR #610**（6/6 端点） | ~~Track A 阶段 5~~ ✅（PR #564） |
| resources | lucas-xzp | P1 | `openapi_v1/resources/router.py` | 🔧 IN PROGRESS（PARTIAL）— 7 handler 全接通但 DEFINITION-ONLY / NOT PUBLIC-READY | Track A resources ✅(Phase 0)，Track B 全 7 端点接通 stub→service，仅文件、按路径寻址；待 auth workstream(gateway principal seam) 落地 + DDL 部署后才可对外 |
| routines | lucas-xzp | P1 | `openapi_v1/routines/router.py` | 🔧 IN PROGRESS（PARTIAL）— 7 handler 全接通但 NOT PUBLIC-READY | Track A routines 无表靠 ac_bots 间接隔离；Track B 7 端点接通；待 gateway principal seam + tenant resolver 落地后才可对外 |
| channels | Bot 工坊 | P1 | `openapi_v1/channels/router.py` | ✅ **2026-08-19 已实现**——6/6 个 draft 钉钉渠道操作 | Track A 阶段 3 代码 ✅；须先执行下方 DDL；OCB/Sofapy schema 副本独立同步 |
| identity | lucas-xzp | P2 | `openapi_v1/identity/router.py` | 🔧 IN PROGRESS（PARTIAL）— 3 handler 全接通但 NOT PUBLIC-READY | bots 隔离（Stage 1 ✅）；Track B 3 端点接通；待 gateway principal seam + tenant resolver 落地后才可对外 |
| skills | totalfrank + lucas-xzp | P3 | `openapi_v1/skills/router.py` | 🔧 **实现 + CI 完成；发布待定**——六个已定案 Local Skill 操作 | #725 cleanup-work DDL 必须先于代码部署；[预发验收 runbook](skills-track-b-preprod-acceptance.md) 仍为 **PRE-PROD PENDING** |

### Track C —— Engine（运行时）面（6 组已全部实现）
_所有组只依赖 **bots 隔离（Stage 1 ✅）** —— 没有 Track A 阶段，没有 DDL。
完整裁定与逐端点映射见
**[`engine-surface.zh-CN.md`](engine-surface.zh-CN.md)**。_

| 组 | 端点数 | 负责人 | 优先级 | 路由 | 状态 |
|---|---|---|---|---|---|
| sessions | 7 | ⬜ 未分配 | P1 | `openapi_v1/engine_runtime/sessions/` | ✅ **已实现 —— PR #630**；运维者 + 阶段 2026-08-09 |
| engine（读写） | 4 | ⬜ 未分配 | P1 | `openapi_v1/engine_runtime/engine/` | ✅ **已实现 —— PR #630**；2026-08-17 新增进程级重启 |
| connection | 1 | ⬜ 未分配 | P1 | `openapi_v1/engine_runtime/connection/` | ✅ **已实现 —— PR #630** |
| approvals | 3 | ⬜ 未分配 | P2 | `openapi_v1/engine_runtime/approvals/` | ✅ **已实现 —— PR #630** |
| models | 2 | ⬜ 未分配 | P2 | `openapi_v1/engine_runtime/models/` | ✅ **已实现 —— PR #630** |
| nodes | 1 | joseph | P2 | `openapi_v1/engine_runtime/nodes/` | ✅ **已实现 —— 2026-08-19**；只读列表，与当前前端保持一致 |

> **范围规则（为什么只有这些）。** 只包装前端经 proxypass **直连**的 engine HTTP
> （`apps/frontend/src/requestConfig.ts:189-205`）。前端**经由后端**触达的 engine
> 路由 —— `/api/cron`（已经是 `routines` 类别）、`/api/file`、`/api/skills`、
> `/api/mcp`、`/api/resource-materializations`、`/api/bash`、`/api/bot/config`、
> `/api/work-items` —— 已经有后端契约在其之上，不纳入。仅 aicoding 的路由不纳入。
> 当前前端直连的只读 `/api/nodes` 清单纳入；前端与 Engine HTTP 目前都没有节点写操作，
> 因此不扩展注册、解绑或状态写入。
> **WebSocket 不包装**：新的 `…/connection` 端点返回一条完整的 socket URL（凭据在其中），
> 由调用方自己建连。
>
> `engine/switch` 仍刻意排除：包装它等于给 #494 在
> `PUT /openapi/v1/bots/{bot_id}` 上的 `engine` 不可变裁定开后门。进程级重启现在通过
> `POST /openapi/v1/bots/{bot_id}/engine/restart` 暴露，它转发 engine daemon 的重启，
> 与重新制备整个容器的 Bot 级 `/restart` 语义不同。该操作在 bot-first 寻址之后才新增，
> 因而没有 component-first 的退役别名。`session-favorites` 与 `/api/openclaw` HTTP
> 三件套仍是**延后，不是取消**。
>
> **routines 是 Track C 的样板，而不是 Track B 的。** 后端 `/api/cron` →
> `CronRelayService` → `DeviceAdapterTransport` → engine 一直就是生产上的形状，
> 而 `openapi_v1/routines/router.py:29` 已经 import 了 `CronRelayServiceProtocol`。
> 动手写 handler 前先读它。

### 横切事项（非按阶段划分）
| 事项 | 状态 | 备注 |
|---|---|---|
| 真实的调用方身份验证器（认证工作线） | ✅ **两半均已完成** —— 后端 PR [#634](https://github.com/inclusionAI/Avernet/pull/634)、网关 PR [#599](https://github.com/inclusionAI/Avernet/pull/599) **已合并** | `require_principal` 与 `resolve_avernet_tenant` 会校验网关签发的 `X-Avernet-Principal`（HS256、`aud=backend`），并从中读出租户与 owner。线上契约已通过把**真实**网关签名器接进**真实**后端验证器做往返验证（2026-08-02）：user/bot/app/access_key 四种形状、机密不外投、`aud`/`iss` 不符即拒。**`user` 调用方已可端到端跑通。** 剩下的是*哪些*调用方被接纳 —— 见下一行 |
| **身份接纳：`user`，以及持有授权的 `app`** | ✅ **2026-08-10 完成** | 已从仅 user 放宽。应用以自己的凭证调用时，只能访问授权用户明确委托给它的 Bot，并在每次请求重新判定授权；`bot` / `access_key` 调用方仍被拒绝。未进入 `adapters/http/openapi_v1/admission.py` 分组的 operation 默认拒绝机器调用方。SDD：`specs/2026-08-10-openapi-v1-app-only-caller/`（前置设计：`specs/2026-08-02-public-api-user-only-principal/`）。 |
| **没有跨仓测试钉住 principal 线上形状** | ⬜ TODO | 两侧各自对着自己手写的 payload 认知做测试（`test_verifier.py` 拼 dict；网关测自己的 model）。任一侧改个字段名，两边测试都还是绿的，线上却全 401 |
| 租户前导索引（F2，**强制**策略） | ⬜ TODO | 多租户上线前必须完成 |
| 后台/定时任务的复查 | ⬜ TODO | 在第二个租户持有真实数据之前完成 |
| **Agent 身份标识在租户之间会撞车**（[#556](https://github.com/inclusionAI/Avernet/issues/556)） | ⬜ TODO（totalfrank） | Passport、授权关系、BCN、策略行都只用 `bot_id`/`owner_id` 作键，没有租户维度，而每个 owner 的第一个 bot 的 id 就是字符串 `"default"`。**应当成为开启多租户的前置闸口。** #494 里以公共更新路径上的 `sync_to_bcn=False` 做了临时止血 |
| 异步创建出的 bot 可能不是被授权的那个（[#559](https://github.com/inclusionAI/Avernet/issues/559)） | ⬜ TODO（totalfrank） | pending 状态的创建规格从未被持久化，完成时是用轮询请求重建的。`dev` 上既有问题；当前潜伏（社区版 Passport 总是直接签发） |
| 外部身份写入失败被吞掉（[#560](https://github.com/inclusionAI/Avernet/issues/560)） | 🔧 部分完成 | 云端 Bot 创建/授权完成和 Local Bot 授权完成的 owner 授权写入均已改为失败传播，Passport 已签发但缺少 `agent_code` 时也会 fail-closed；公开 OpenAPI 更新 Bot 时的 Passport 元数据同步失败会规范化为 502 Envelope，不再返回成功。遗留内部更新路由仍会记日志后继续，且尚无持久化的跨系统 repair/reconciliation 工作流。 |
| resources/routines/identity principal/tenant 真正接入 | ⬜ TODO | 三组 handler 已接通但仍依赖 gateway principal verifier 与 `resolve_avernet_tenant` 真正落地；对外开放前必须统一从 `require_principal`/`caller_owner_id` 消费调用者身份 |
| 资源所有权/权限边界 403/404 | ⬜ TODO | 当前跨租户靠 ORM guard（Phase 0） + bot_id 必填；ownership/permission mismatch 显式 403/404 待对外开放前补 |
| 上游/storage/provider 错误统一映射 | ⬜ TODO | handler 现按点抛 HTTPException（400/404/409/500）；对外开放前统一错误码映射 |
| public contract docs + conformance tests | ⬜ TODO | served OpenAPI 已有；契约 conformance 测试（参数/响应/错误码/兼容性）待对外开放前补 |

> 上面 #556/#559/#560 三条来自 #494 的评审，都是 `dev` 上的**既有问题**而非本次引入的回归 —— 记在这里
> 是因为它们是整个工作都要继承的决策，而不是 bots 独有的 bug。其中 #556 尤其必须在
> 第二个租户持有真实数据之前定下来。
| **阶段 5 对 `ac_user_mcp_config` 的唯一键替换** | ⬜ TODO（DDL 见下文） | **在第二个租户写入 MCP 配置之前**完成 —— 不必赶在发布之前 |

> **✅ 渠道已于 2026-08-19 恢复。** 2026-08-03 的删除记录仍保留在 Changelog 中作为
> 历史背景：当时删除会返回 500 的已发布桩是正确的。现在恢复的是完整实现的 Bot-first API，
> 包含租户隔离持久化、显式应用授权判定、机密安全投影与测试。阶段 3 DDL 未执行前不得部署；
> OCB/Sofapy Gateway 的 schema 是独立副本，也必须另行同步。

---

## 带外执行的库表变更（仓库内不放 migration 文件）

按既定决策，租户隔离相关的库表变更一律在平台侧带外执行，因此**下列语句就是权威记录**。
请把它们连同顺序约束一并交给执行 DDL 的同学。

**阶段 1 —— `ac_bots`**（租户列已执行；Bot 工坊空间列待平台执行）：

```sql
ALTER TABLE ac_bots
  ADD COLUMN avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw'
    COMMENT 'data-isolation tenant; existing rows are the internal teamclaw tenant';

-- Bot 工坊 Business Space 归属。必须在包含 BotModel.space_id 的代码发布前执行：
-- ORM 的 SELECT 会读取该列，缺列会让 Bot 查询和创建整体失败。
-- NULL 表示历史记录尚未显式归属空间；公开 Inventory 按 personal:{owner_id}
-- 解释该状态，因此无需一次性回填历史行。回滚代码前可保留此兼容列；确认没有
-- 旧版本/新版本代码再使用后，才可由平台单独评估 DROP COLUMN。
ALTER TABLE ac_bots
  ADD COLUMN space_id BIGINT UNSIGNED NULL
    COMMENT 'Bot owning space id, references ac_space.id; NULL uses the owner personal-space fallback';
```

`space_id` 的平台执行记录必须随交付补充环境、变更单/版本、执行时间和回滚负责人；
在这些证据齐全之前，团队空间能力不得标记为可上线。

**阶段 3 —— 渠道（`ac_channel_config`）**。以下变更必须在 Channels 代码发布
**之前**执行：ORM 查询会读取 `avernet_tenant`，因此先发代码会让全部渠道读取因缺列失败。
默认值会把历史行回填到内部 `teamclaw` 租户。替换后的索引以 ORM 守卫使用的同一 tenant
维度开头，避免不同租户中相同 owner/Bot 的记录共用无租户范围的查询路径。

```sql
ALTER TABLE ac_channel_config
  ADD COLUMN avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw'
    COMMENT 'data-isolation tenant; existing rows are the internal teamclaw tenant';

ALTER TABLE ac_channel_config
  DROP INDEX idx_type_id_d_bbi,
  ADD INDEX idx_tenant_env_type_id_d_bbi
    (avernet_tenant, env, type, identity_id, deleted, bind_bot_id);
```

若平台按单条语句执行，应先加列，再替换索引。代码回滚时可以保留这个新增列，但绝不能在列
尚不存在时部署会读取它的代码。执行记录需包含环境、变更单/版本、执行时间、结果和回滚负责人。

**阶段 5 —— MCP 配置**（PR #564）。三条语句，**两个不同的时间点**：

```sql
-- 1. 加列。必须在代码发布之前执行：SELECT 一个不存在的列会直接报错，
--    因此"先发代码"会让 MCP 配置的读取整体不可用。NOT NULL DEFAULT 会就地
--    回填已有行，且对当前已部署的代码是惰性的，所以"先执行 DDL"是安全的。
ALTER TABLE ac_user_mcp_config
  ADD COLUMN avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw'
    COMMENT 'data-isolation tenant; existing rows are the internal teamclaw tenant';

ALTER TABLE ac_bot_mcp_call_config
  ADD COLUMN avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw'
    COMMENT 'data-isolation tenant; existing rows are the internal teamclaw tenant';

-- 2. 唯一键替换。并不需要赶在代码发布之前：只有一个租户时，新旧两个键接受的
--    行集合完全相同。它真正开始起作用，是在**第二个租户写入 MCP 配置**的那一刻 ——
--    因为 (user_id, server_code, env) 会拒绝第二个租户为同一个用户工号写入的行，
--    报的是一个针对它根本看不见的行的重复键错误。
--    先建后删，确保唯一性约束不出现空窗。给唯一键前置一列只会放宽约束，
--    因此所有已有行都仍然合法。
ALTER TABLE ac_user_mcp_config
  ADD UNIQUE KEY uix_user_mcp_config_tenant
    (avernet_tenant, user_id, server_code, env) GLOBAL;
ALTER TABLE ac_user_mcp_config
  DROP INDEX uix_user_mcp_config;
```

`ac_bot_mcp_call_config` **不需要**改键：它的
`(bot_pk, server_code, engine_type, env)` 以 `ac_bots.id` 这个全局主键打头，
租户已由它函数式决定，上面那种冲突在这张表上根本无法表达。

本地与 singlebox 运行时无需执行 DDL —— `Base.metadata.create_all` 会直接依据模型
建表。
>
> ⚠️ **NOT PUBLIC-READY 总标记**：resources/routines/identity 三组 handler 已全接通并绿，**但当前判断为 NOT PUBLIC-READY** —— gateway principal verifier 与 `resolve_avernet_tenant` 仍未真正落地。**可阶段性合入 dev/分支**，但**不可对外开放**，需先完成上表 principal/tenant 接入等横切项后才能转 PUBLIC-READY。

> **排序决定 —— 已定（2026-07-27）：** 采用按类别的**纵向切片**。每位负责人先隔离一个类别
> （Track A），紧接着就实现它的端点（Track B），而不是先把整个 Track A 全部做完再做
> Track B。这正是让我们两人彼此不阻塞的做法。

---

## Track A —— 可复用机制（在 Stage 1 / PR #456 中构建）

与具体类别无关；可原样复用。以下文件**已在 `dev` 上**（PR #456）：

- `utils/avernet_tenant.py` —— 每请求（per-request）的租户载体。
  `DEFAULT_AVERNET_TENANT = "teamclaw"`（内部租户；拥有当前的全部数据；**绝不能把它交给
  外部租户**）。`get_current_avernet_tenant()`（total），`avernet_tenant_scope()`
  （设置 + 保证重置），`bind_current_avernet_tenant(fn)`（把租户带入裸的
  `threading.Thread`/`ThreadPoolExecutor` 目标 —— `asyncio.to_thread`/`create_task`
  已会复制上下文，因此无需处理）。
- `utils/avernet_tenant_guard.py` —— **守卫模式（guard pattern）**，自阶段 5 起
  与具体模型解耦。模型在类定义之后紧跟一行 `register_avernet_tenant_guard(Model)`
  即可接入；该模型必须声明
  `avernet_tenant = Column(String(64), nullable=False, server_default="teamclaw")`。
  - 在 `Session` 类上的 `do_orm_execute` **读守卫**（只安装一次）→ 为**每个已注册
    模型**追加一个 `with_loader_criteria(Model, avernet_tenant ==
    get_current_avernet_tenant(), include_aliases=True)`；会跳过列/关系加载，并提供
    一个 `skip_avernet_tenant_guard` 选项。同时也约束
    `Query.update()`/`Query.delete()`，因此写操作无需再加过滤。若某个选项指向的模型
    并未出现在该语句中，它就是空操作 —— 这正是"一个监听器服务 N 个模型"成立的前提。
  - 每个模型各自的 `before_insert` **插入守卫** → 未设置时打上标记，遇到显式冲突的
    租户时抛出 `CrossTenantInsertError`。
  - `register_avernet_tenant_guard` 校验的是 **mapper 的列**，而不是 `hasattr`：
    否则一个把 `avernet_tenant` 声明成普通值的模型也能注册成功，而守卫会生成
    `WHERE 1 = 1` —— 一次静默且彻底的隔离失效。
  - 每个模型的注册是幂等的；`guarded_models()` 把注册表暴露给测试与诊断使用。
  - 阶段 1 时这套守卫是焊死在 `plugin_api/models.py` 里的 `BotModel` 上的；阶段 5
    将其抽出，使 `core/` 下的模型无需让 `plugin_api` 反向导入它们即可注册。
    `plugin_api/models.py` 仍会重新导出 `CrossTenantInsertError`。
- `adapters/http/middleware.py` —— `AvernetTenantMiddleware`，一个**纯 ASGI**
  中间件（**不是** `BaseHTTPMiddleware` —— 出于 ContextVar 的健壮性考虑）。它为每个请求
  设置租户。**已覆盖所有请求；Track A 阶段 2 及以后无需改动它。**
- `adapters/http/openapi_v1/dependencies.py` —— `resolve_avernet_tenant(request)`：
  唯一的接缝（seam）。与具体类别无关。**已不再是桩** —— 它和 `require_principal` 都读取
  校验过的网关 principal，见下文**认证接缝**一节。建立在后者之上的 owner 侧接缝是
  `openapi_v1/principal.py::caller_owner_id`。

以上所有路径都位于
`apps/backend/src/agentclaw/community/` 之下。

---

## 认证接缝 —— 一个调用方如何变成"租户 + owner"

两处公共接缝读的是**同一个**头，且每个请求只校验**一次**。
SDD：`apps/backend/specs/2026-07-30-gateway-principal-verifier/`。

```
网关                校验凭证 → 解析出身份集合 → 签名
  │                 （HS256、aud = 上游服务名、TTL 60s、principals[]）
  ▼  X-Avernet-Principal
AvernetTenantMiddleware → resolve_avernet_tenant(request)  ─┐
                                                            ├─ 只校验一次，
路由依赖                → require_principal(request)       ─┘  结果缓存在 scope 上
                             │
                             └→ caller_owner_id(principal) → owner 作用域的服务调用
```

- `core/gateway_principal/` —— 验证器与**我们自己**的线上格式 DTO。后端从不 import
  网关类型（Rule 7 / §9），而是做投影（project）。
- `utils/gateway_principal_config.py` —— 通过 `SecretResolver` 按
  `SecretNamesConfig.gateway_principal_signing_key` 解析共享密钥。该密钥名**自带默认
  值**，因此部署只需配置「值」：公司密钥库（corp，overlay 同时覆盖密钥名）、
  `AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE`（community）。**后端自身在单盒里
  不解析任何值** —— 既没有密钥库，也不提供本地替代品，后端配置里也没有任何开关能改变这一点。
  那次「刻意的改动」发生在启动器里：`scripts/modules/backend.sh` 会用与网关签名侧
  （`scripts/modules/gateway.sh`）、BCS 验证侧（`scripts/modules/bcs.sh`）相同的
  NOT-FOR-PROD dev 密钥填入该 community 环境变量，使本地经网关转发的 `/openapi/v1`
  请求得以验签而非一律 401；自行导出该变量（例如写入 `.env.local`）即可覆盖。
  应用本身依旧故意**不带** dev 兜底密钥（提交进仓库的共享密钥就是提交进仓库的凭据），
  启动器默认值在开发机之外不为任何身份背书。密钥只在启动时解析一次，因此轮换密钥需要两侧都重启。

  **拿不到密钥时的行为按环境区分**，这个区别正是要点：

  | 环境 | 拿不到可用密钥时 |
  | --- | --- |
  | `pre` / `prod` | **进程拒绝启动** —— `init_principal_verifier_config` 抛错，让发布明确失败，而不是让一个「看起来健康、实际全 401」的服务上线 |
  | local / dev / 单盒 | **每个 `/openapi/v1` 请求返回 401** —— 这些环境本就没有密钥，因此保持可启动、只拒绝请求 |

  两种情况的触发条件相同：密钥不存在、值为空，或解析器抛错。

- `aud` 与 `iss` 在后端固定写在代码里，不做成配置项 —— 一份线上契约只保留一种写法。但
  签名侧并不对称：
  - `aud` 在网关那侧同样不可配（网关用上游 server 自己的名字签发），所以只在验证侧加开关
    无法改变契约，只会把它弄坏。
  - `iss` 在网关那侧**是可配的** —— 自 gateway #673 起为
    `user_config.principal_signer.issuer`，默认值 `gateway` 正好与这里的常量一致，因此
    出厂状态契约成立。**一旦改动网关的 `issuer`，必须在同一个版本里同步改后端常量**，
    否则所有请求都会 401。这与 `aud` ↔ `servers:` 名字之间的耦合一样，没有任何机制强制
    校验。
- 会被拒绝的情形，全部返回**完全一致**的 `401`：签名错误、`alg: none`、`aud` 指向别的
  上游、`iss` 不对、已过期、缺少必需 claim、未知的 `type` tag、契约字段被改名、身份集合
  内部租户不一致、**声称自己是 `teamclaw` 的租户**（后者会把全部内部数据交给外部
  调用方），以及**没有指向任何终端用户的身份集合**（见下）。
- 网关的租户 id **就是** `avernet_tenant` 的值 —— 没有映射表。因此真实外部租户在拥有
  自己的数据之前读到的是空集；这是隔离在正常工作，不是 bug。

**如果你负责某个 Track B 类别，有两件事会传导到你：**

1. **只接纳 `user` 调用方 —— `bot` / `app` / `access_key` 在校验阶段即被拒绝。**
   _2026-08-02 定案。_ owner id 只从 `user` principal 推导。网关的 `app.owners` 是
   自由文本的组织归属，其访问密钥注册表根本没有 owner 列，两者都指不出一个可用于作用域
   的人；`bot` 虽然带 `owner_id`，但让一个 bot 在整个公共契约上以其 owner 的身份行事，
   是没有人做过的授权。**拒绝发生在 `verify_principal_token`，而不是
   `caller_owner_id`** —— 这才是关键：放在 handler 里的拒绝只覆盖会去取 owner 的
   handler，而 `resources/router.py` 里有四个并不取；拒绝整个身份集合，意味着无法作用域
   的调用方**任何**路由都进不来（包括以后新增的）。`app` / `access_key` 究竟该拥有什么
   仍未定（认证设计 §14 Q4）；委托（§15）才是放宽它的设计路径。SDD：
   `apps/backend/specs/2026-08-02-public-api-user-only-principal/`。
2. **依赖（dependency）里抛出的已映射错误现在也会被套上信封。** `@envelope_errors`
   只包裹 handler，所以接缝的 401（在依赖里抛出）会绕过它；现在查表逻辑落在
   `responses.py::mapped_error_response`，应用的 catch-all 查的是同一张表。你新增的依赖
   若抛出领域错误，已经会以信封格式作答。

---

## 操作手册（Recipe）—— 把 Track A 扩展到一个新的数据类别（以 resources 为例）

1. 找到相关的模型/表（如 `ResourceModel`、`ac_resource`）以及所有查询它们的模块
   （grep 该模型类）—— `Session` 类上的读守卫其实已经覆盖了它们全部。
2. 给每个模型加上 `avernet_tenant = Column(String(64), nullable=False,
   server_default="teamclaw")`；把它**排除在 `to_dict()` 之外**。
3. 仿照 `plugin_api/models.py` 中的 `BotModel` 代码块，为该模型注册两个守卫。多个模型 →
   在同一个 `do_orm_execute` 监听器上增加更多 `with_loader_criteria` 选项，并为每个被映射
   的类各加一个 `before_insert`（不要新增 N 个 Session 监听器）。
4. DDL（带外执行，无迁移文件）：`ALTER TABLE <table> ADD COLUMN
   avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw';` —— **不建索引**（F2）。
   `NOT NULL DEFAULT 'teamclaw'` 会为已有行回填。**必须在读取该数据的代码部署之前先执行
   DDL。**
5. 请求内线程审计：grep 该类别的服务，找出裸的
   `threading.Thread`/`ThreadPoolExecutor`/裸 `run_in_executor` 且其函数体触及该模型的
   地方；用 `bind_current_avernet_tenant` 包裹目标函数。
6. 测试（复制 Stage-1 的形态）：跨租户隔离的 red→green，覆盖各读方法；跨租户
   update/delete 变为 no-op；裸 `session.query(Model).all()` 被过滤；插入会打上租户标记
   且冲突插入会抛错；`to_dict()` 的键集合保持不变；已有内部测试套件**原样通过（不作修改）**。
7. 架构边界：任何新的跨模块导入（如把 `utils.avernet_tenant` 引入一个原本没有它的模块）
   都必须加入该模块 `README.md` 的 `## Context Boundary`；然后运行
   `tests/community/architecture/`。

**阶段完成判据：** 第 6 步的复选框全绿，内部套件未改动且全绿，CI 全绿。然后**更新上面的
状态看板。**

---

## Track B —— 可复用的公共 API 基建（随 bots 一起构建，PR #494）

**动手做任何一个类别之前，先读这一节。** bots 切片已经把公共 API 的共享层做了一遍；
其余六个类别应当**复用**它，而不是重造。以下内容都与具体类别无关，位于
`adapters/http/openapi_v1/`：

- **`responses.py`** —— 信封构造器（`envelope`、`page`、`created`、`accepted`、
  `deleted`）以及 `@envelope_errors` 装饰器。装饰器通过 `ENVELOPE_ERRORS` 这个
  `{异常类型: (HTTP 状态码, 固定文案)}` 字典把领域错误映射成信封响应。它强制的规则，
  你的类别都会继承：
  - **文案是固定的，绝不用 `str(exc)`** —— 内部标识符和内部语言的文本不能流到外部调用方。
  - **两条 404 路径逐字节相同**（"不存在" vs "存在但不属于你/属于其他租户"），
    这样调用方无法借此探测某个对象是否存在。
  - 顺序有意义：**具体的叶子错误必须列在其基类之前**；查找会按插入顺序在第一个
    `isinstance` 命中时返回。
  - 把*你自己*类别的错误加进 `ENVELOPE_ERRORS`。没有映射的异常会逃逸到应用级 500
    处理器 —— 那里现在也会套信封，但只能给出泛化文案。
- **`contracts.py`** —— `Envelope[T]` / `Page[T]` / `Deleted` / `NameCheck`，
  外加 `ErrorEnvelope` 与 `ERROR_RESPONSES`。`ERROR_RESPONSES` 在
  `openapi_v1/__init__.py::build_public_router()` 里**统一挂一次**，因此每个组的
  每条路由都会在生成的 schema 里描述真实的失败结构。这是白拿的；不要再逐个处理器声明。
- **`principal.py::caller_owner_id(principal)`** —— 把 `require_principal` 的返回值
  转成调用方 owner id 的唯一接缝。**每一次服务调用都要用它来限定范围。** 租户把数据
  限定在租户内，owner id 把数据限定在调用者自己 —— 两者缺一不可。
- **`clusters.py`** —— 公共 `cluster_name` 枚举（`ACRA` / `ANDC`），与引擎严格一一对应
  （`ANDC` ⟺ `teclaw`，`ACRA` ⟺ 其余全部）：读取时推导，创建时校验。如果你的类别也要
  暴露 cluster，请复用它，不要另造一套映射。
- **`errors.py`** —— 不带重依赖的公共错误类型（`MissingPrincipalError`、
  `ClusterMismatchError`、`UnsupportedEngineError`），让 schema / cluster 这些轻量模块
  可以直接抛错而不必导入服务层。
- **`PUBLIC_API_PREFIX`** 以及 `adapters/http/app.py` 里的应用级处理器 ——
  `RequestValidationError`、`DomainError`、`StarletteHTTPException` 和兜底的
  `Exception` 都按路径限定在公共前缀上，因此即使失败发生在处理器*之前*或*之外*
  （未知路径、方法不对、请求体校验失败），响应也仍然是信封。内部 `/api` 路由保持
  FastAPI 原本的 `{"detail": ...}`。**这是从结构上封死的 —— 每个类别都不需要再做一遍。**

### 操作手册（Recipe）—— 实现一个类别的端点

1. 先让该类别的 **Track A 阶段落地**（见上面的 Track A 手册）。没有它，即使处理器写得
   完全正确，读到的仍然是内部租户的数据。
2. 把 `openapi_v1/<category>/router.py` 里的桩处理器换成真正的实现，去调用已有的服务。
   依赖 `require_principal`，参数里带上 `request: Request`（`@envelope_errors`
   需要它来取 `request_id`），并且每一次调用都用 `caller_owner_id(principal)` 限定范围。
3. 用 `responses.py` 的构造器返回 `Envelope`/`Page`。二进制流（如资源下载）不走信封 ——
   这是唯一的例外。
4. 把你的领域错误加进 `ENVELOPE_ERRORS`，配上固定的对外文案。
5. 公共请求模型加 `extra="forbid"`。未知字段或不可变字段应当是 422，而不是被悄悄忽略 ——
   bot 更新时的 `engine` 就是这样被拒绝的。
6. **如果某个行为与内部 `/api` 界面共享，就把它抽到 `core/` 里让两边都调用**，不要复制。
   #494 对创建 + Passport 编排（`core/bot_management/create_flow.py`）和就绪判定
   （`core/bot_management/readiness.py`）就是这么做的 —— 否则两套界面会在一个版本之内
   就对同一个问题给出不同答案。
7. 测试：单元测试（响应构造器/错误映射）、端点测试（所有处理器，成功路径 + 每一条被映射的
   错误），以及**针对真实 Track A 守卫的跨租户隔离测试**（别的租户的 `{id}` 必须是被掩盖
   的 404）。内部测试套件保持不修改且全绿。
8. 每个类别有自己的 SDD（`spec.md`/`plan.md`/`tasks.md`）和自己的 PR。可以把
   `apps/backend/specs/2026-07-27-openapi-v1-bots-track-b/` +
   `openapi_v1/bots/router.py` 当作已经做过一遍的参考样板；第二个样板是
   `apps/backend/specs/2026-07-30-openapi-v1-mcp-track-b/` + `openapi_v1/mcp/router.py`
   —— 它示范了当一个类别需要**从仍在运行的内部路由里抽取共享逻辑**（配方第 6 步）到
   `core/mcp/` 时的做法，并通过让内部测试套件保持不修改来证明抽取是行为保持的。

> **架构门禁：** `tests/community/architecture/` 现在还会跑
> `test_service_api_conformance.py` —— 这就是 `api/README.md` 在两处承诺过、但一直没有
> 写出来的 Service API 门禁。如果你给 `api/` 里的某个 Protocol 补上了真实签名，记得把它的
> `(Protocol, ConcreteService)` 组合注册进去。

---

## 各组件端点清单（每个切片需要实现哪些端点）

下面的表格就是 Track B 的**各组件端点清单** —— 谁负责、以及具体要落地哪些端点。**权威来源是
已服务的路由**（`openapi_v1/<category>/router.py` —— bots 已实现，其余仍是带着路由定义的
桩）；描述则与
**PR #363**（`docs/api-endpoints.zh-CN.md`，totalfrank 写的中文端点参考 —— 截至
2026-07-29 仍是 open/draft；此处作为参考保留）中的 v1 契约总览做了交叉核对。

## 显式指定终端用户（`?user_id=`）

**每一个按用户作用域的操作，都带一个必填的 `user_id` query 参数。** 不是 body 字段，
也不是路径段 —— 就放 query string，无论什么方法、无论有没有 body。

```text
GET    /openapi/v1/bots/b-1?user_id=u-42
PUT    /openapi/v1/bots/b-1?user_id=u-42        {"bot_name": "Ada"}
DELETE /openapi/v1/bots/b-1?user_id=u-42
POST   /openapi/v1/bots/b-1/skills?user_id=u-42                  <raw zip>
```

**为什么只有一种位置。** `user_id` 不是这个面上任何资源的属性，它表示*这次调用是为谁
发起的*：在每个操作上都是同一个值，在读和写上含义完全一致。请求 body 描述的是被操作
的资源，把它放进去就会读成资源的一个属性（在 `PUT …/bots/{bot_id}` 的 body 里挨着
`bot_name`，看起来就像在给 Agent 设置这个字段）。路径段*命名*资源，所以
`/bots/{bot_id}/users/{user_id}` 会声称在寻址「Agent 名下的某个用户」—— 归属关系反了，
而且描述的不是该操作实际返回的东西。

三种替代方案已评估并否决，记录在此以免同一个问题被从头再讨论一遍
（`specs/2026-08-08-openapi-v1-explicit-user-id/plan.md`）：

| 已否决 | 原因 |
| --- | --- |
| 放进 11 个 JSON body 写操作的 body | 对于 body 不由本 API 定义的写操作需要一张三行例外表 —— 两个裸字节上传，以及自由格式的 `PUT …/engine/config` —— 并且会让同一个资源上的同一个概念分裂成两种位置 |
| 放进路径 | 如上，归属关系反了；用户在前的 `/openapi/v1/users/{user_id}/…` 形式本身自洽，但此处走不通：`/openapi/v1` 之后的第一段是网关的**域选择器** |
| `X-Avernet-User-Id` header | 统一，且与网关的委托草案一致（auth design §15），但会让用户变成传输层元数据，而不是操作的一个参数 |

**`bot_id` 不动。** 它在寻址 Agent 的地方留在路径里，作为参数的地方留在 query 里。
本次改动没有挪动任何一个。

**没有改变的是什么。** 被指定的用户仍然必须是已验证的调用方本人。指定其他人一律
`403` + 固定的 `"Forbidden"` —— 响应体不透露被指定的用户是谁，两个不同的被拒 id 得到
逐字节相同的响应。没有已验证 principal 的请求依旧是 `401`，与之前完全一致。这件事的
全部意义在于：在「App 代表用户调用」这个调用方出现*之前*，先把契约准备好；真正放行它
是委托工作流（auth design §15），而它要放宽的那一行，就是
`openapi_v1/principal.py::require_user_id` 里的相等性判断。

**有四个操作不带 `user_id`**，因为它们根本没有可按用户切分的维度。它们仍然要求已认证
的调用方 —— 那是 `require_principal` 的职责 —— 只是给不出按用户区分的答案：

| 操作 | 为什么不带 |
| --- | --- |
| `GET /openapi/v1/bots/check-name` | 重名是在整个租户范围内判断的；`check_bot_name_exists` 只接受名字 |
| `GET /openapi/v1/bots/mcp/servers` | 市场目录 —— 对租户内每个调用方都相同 |
| `GET /openapi/v1/bots/mcp/servers/{server_code}` | 同上 |
| `GET /openapi/v1/bots/mcp/tenants` | 同上 |

注意*不在*这张表里的：`list_resources`、`create_resource`、`get_resource`、
`update_resource` 同样没有用到这个值，但它们仍然带。它们在原则上是按用户作用域的，只是
今天还没有真正校验 —— 它们按调用方传入的 `bot_id` 作用域，却不检查调用方是否拥有该
Agent，也就是 `specs/2026-08-02-public-api-user-only-principal/` 记录的那个缺口。以后
补上它应该是改这几个 handler，而不是给四个公共操作新增一个必填参数。

**Bot Logs 属于另一种排除，也是这里最需要留意的一点。**
`GET /openapi/v1/bots/logs/traces` 从 #692 起就带一个必填的 `user_id` —— 但在那里它的
含义是*要读谁的 trace*，是一个过滤条件，同时持有 User 与 App 身份的调用方可以把它指向
别人。在这里它的含义是*这次调用是为谁发起的*，指向别人就是 403。**同一个拼写，相反的
契约**，而且发布出去的文档里两者都在。不要在没有先决定「这个地址上它该是哪个含义」之前
就去「统一」它们。

`tests/…/openapi_v1/test_explicit_user_id.py` 针对生成的文档断言了以上全部 —— 带它的
56 个、不带它的 4 个、`user_id` 从不作为 body 字段或路径段出现、以及 `bot_id` 的位置
没有变化 —— 所以破坏该规则的路由会在那里失败，而不是等到 review。

**AICoding work-items 是另一类例外。** 它有用户维度，但该维度是签名 human 本人：
它没有调用方可选的 `user_id`，app-only 调用方会被 `401` 拒绝，也永远返回不了本规则中的
owner-mismatch `403`。因此生成契约使用基础错误表，而不是
`USER_SCOPED_ERROR_RESPONSES`；`test_explicit_user_id.py` 把它登记在
`_AUTHENTICATED_SELF`，同时从 403 断言中排除。

---

## 操作共享 Bot 与已发布阶段（`?entity_id=`、`?stage=`）

**engine-runtime 各组是一个运维台（operator console），谁可以持有它只有一条规则：**
Bot 的**拥有者**，或 **member 级及以上的协作者** —— 与内部设备连接采用同一门槛
（`core/engine_runtime/gate.py` 的 `OPERATOR_LEVEL`）。公开（public）可见性不授予任何
人操作权：公开 Bot 的受众通过 messages 通道与它对话，操作权仍属于它的团队。其他任何
调用者得到的应答**与 Bot 不存在时逐字节一致**（掩蔽 404）—— 不是 403，403 保持其
`user_id` 不匹配的唯一含义。协作者查询失败时拒绝（fail closed）。拒绝点会把两个 id
写入日志；响应不携带任何一个。

**sessions** 组额外允许与目标 Bot 在 BCN 中存在已接受好友关系的人类调用者访问。这是
聊天通道，不授予运维权限：仅支持 draft，只能看到该用户在 Backend Expert Chat 中拥有
的会话，并继续复用 Expert Chat 现有的 Session、消息、连接和 Runtime 适配器。每次请求
都以 BCN 为好友关系权威来源；BCN 查询失败时关闭访问，Backend 旧聊天列表记录仅作为兼容
投影。其他 engine-runtime 分组仍只允许拥有者/协作者。由于 BCN 尚无按 Bot 精确查询并
解析 `{bot_id}:{owner_id}` 的接口，好友调用者目前必须显式传 `entity_id`。

两个可选的 query 参数指定目标，遵循与 `user_id` 相同的放置规则（query string，从不
放在 body 或路径段）：

```text
GET /openapi/v1/bots/b-1/sessions?user_id=u-collab&entity_id=u-owner           协作者，团队 Bot
GET /openapi/v1/bots/b-1/engine/status?user_id=u-owner&stage=online            拥有者，线上运行态
GET /openapi/v1/bots/b-1/connection?user_id=u-collab&entity_id=u-owner&stage=verify
```

- **`entity_id`** —— 请求所指向 Bot 的拥有者。默认是调用者本人，因此操作自己的 Bot
  无需额外指定，**此前有效的每个请求行为逐字节不变**。
- **`owner_id`** —— **已废弃**：`entity_id` 的旧名字，在文档中标记为 deprecated，仅在
  未传 `entity_id` 时才被读取。迁移期间允许两者同时传，但必须一致；两个值不同时在任何
  授权/协作者查询之前就以 `422` 拒绝。本面上所有读取点 —— handler 之前运行的授权检查
  与 handler 自己的参数 —— 都经由同一个函数 `principal.addressed_owner` 解析，因此不可能
  各自偏好不同的拼写。所有调用方迁移完成后该别名将被移除。
- **`stage`** —— 请求指向哪个运行态：`draft`（默认 —— Bot 自己的工作区，也是 personal
  bot 唯一的运行态）、`verify` 或 `online`。已发布阶段是否存活由
  `core/engine_runtime/stage.py` 的规则决定，与 cron 的运行态选取一致：`online` 在最新
  发布单为 `SUCCESS` 时存活；`verify` 在有发布单验证中时存活，或在晋级后保留的 verify
  binding 仍为 ACTIVE 时存活。没有存活运行态的阶段 —— 包括对 personal bot 指定已发布
  阶段 —— 返回 `409` `"No live runtime at the requested stage"`，从不回退到另一阶段的
  binding。（`eval` 没有长期运行态，不可寻址。）

**运维者看到的是整个设备的状态，这是明文契约。** 引擎的会话集合不按调用者划分 ——
引擎端口会丢弃 `user_id` 过滤 —— 因此被准入的运维者会看到所指运行态上的所有会话，
包括终端用户对话创建的会话，与内部工作台向拥有者展示的完全一致。经由本面创建的会话
会记录实际操作者，保持可归因。一个注意点：多实例 provider 可能把一个已发布阶段扇出
到多个设备实例；按阶段寻址的应答描述的是所指 binding 的当前实例，不是整个集群
（cron 的扇出仍在内部）。

被否决的替代方案（记录在 `specs/2026-08-09-openapi-v1-access-expansion/plan.md`，
避免重新展开讨论）：按调用者划分会话（引擎会忽略按用户过滤，而后端自建
调用者→会话索引等于在运维台里重造聊天产品）；把公开 Bot 的任意调用者当作运维者
（内部可达不等于公开授权）；`stage` 作为路径段；必填的 `owner_id`。

延后但未丢失 —— 已建 issue：数据类目的协作者访问（#906、#907）、routines 的阶段
钉死（#908）、发布生命周期（#909）、可见性/协作者管理（#910）、delegation（#911）。
skills 组的 `owner_entity_id` 定位参数早于 `owner_id`；已于 2026-08-15 随 Agent 在前的
寻址统一为 `owner_id`，待退役的 skills 旧地址仍发布旧参数名（spec 未决问题 1，已关闭）。

`tests/…/openapi_v1/engine_runtime/test_operator_access.py` 对共享扫描覆盖的运行时操作扫掠
运维者矩阵；`…/test_stage_addressing.py` 钉住阶段行为并断言两个参数恰好出现在所有
运行时操作上、可选、位于 query；`tests/community/core/engine_runtime/test_stage.py`
钉住存活规则。

---

## 寻址规则

**每个带 Agent 作用域的操作，地址都是 `/openapi/v1/bots/{bot_id}/<component>/…`。**
Agent 在前，组件的字面名称挂在它下面。

```text
/openapi/v1/bots                        # 账户级集合
/openapi/v1/bots/{bot_id}               # 某一个 Agent
/openapi/v1/bots/{bot_id}/<component>   # …该 Agent 的某个组件
```

Agent 是这套 API 所讨论的那个名词，所以地址先说是哪个 Agent，再说关于它的什么；同一个
Agent 上的所有操作共享同一个前缀。bots 组件自己的子资源（`/status`、`/passport`、
`/restart`、`/auth-status`、`/engine/config`、`/startup-script`、`/config-manifest`）就落在第三段的同一个
位置上，与 `sessions`、`skills` 等并列 —— Agent 的属性与 Agent 的组件在寻址上不再有
区别。

**`bot_id` 永远在路径上。** 不在查询串里，也不在请求体里。一个操作作用于哪个 Agent 是
它的**地址**，而不是调用的参数；要求客户端把同一个 id 填两遍，等于把地址告诉了它两次。
这正是本规则修掉的那个具体缺陷：九个操作在查询串里取 `bot_id`、一个在请求体里取，而它们
的路径上本来就有位置可放。

**为什么值得做这次迁移。** 有两件事是组件在前的形态给不了的。

*鉴权收敛成一套机制。* `require_granted_bot` 对整个面上的每一个操作，都以同样的方式从
路径上读出被寻址的 Agent。旧形态下有七个操作把 Agent 放在该依赖看不到的地方，只能在各自
的 handler 里自查授权 —— 一件事两套机制，并且已经因此产生过一个真实缺陷。那就是
`TODO(#960)`，Agent 在前的寻址把它从七个操作收窄到四个。剩下的四个是
`{skill_id}` 系列 skills 操作：它们按 `(skill, actor)` 解析，被寻址 Bot 的
*owner* 是随记录返回的、而不是来自请求 —— 协作者访问他人 Bot 上的技能是常态 ——
因此在读到记录之前，共享依赖没有可供查询授权的对象。它们记录在
`admission.SKILL_SCOPED_OPERATIONS` 中，并在各自 handler 里检查授权。
**不要以为共享依赖覆盖了它们而删除这些检查；它并没有。**

*保留名清单缩到真正需要它的那些操作。* 因为 `{bot_id}` 是单段通配，凡是占据该段的字面量
都是 Agent 不能取的名字。组件在前把**每一个**组件名都放进了那一段；Agent 在前则把它们整体
下移一段，在那里不与任何东西相撞。

仍然在该段保留字面量的，是那些没有单一 Agent 可指的操作：创建 Agent、列出 Agent、
`check-name`、`ceiling`、`authorized` 两组、租户级的 `mcp` 目录、`logs`（跨 Agent 的
trace 查询）以及 `loadtest`。只有它们。

规格见 `specs/2026-08-15-openapi-v1-bot-first-addressing`；测试
（`tests/…/openapi_v1/test_path_convention.py`）直接针对生成的文档断言该规则，因此违反
它的路由会在测试里失败，而不是留给评审去发现。

**保留名。** 由于 `bots` 组件保留了裸的 `/openapi/v1/bots/{bot_id}`，如果某个 Agent 的
id 恰好等于该段上的某个字面量，它在该地址上就不可达。同一个测试会断言下面这份清单仍然等于
路由实际发布的字面量（英文版 `README.md` 中的同名清单是被解析的那一份）：

<!-- reserved-component-names -->
```text
all  approvals  authorized  catalog  ceiling  check-name  connection  engine  identity
loadtest  local  logs  market  metadata  mcp  models  resources  routines  sessions  skills  spaces
work-order-notifications  work-orders
```

其中八个 —— `approvals`、`connection`、`engine`、`identity`、`models`、`resources`、
`routines`、`sessions` —— **只被待退役的旧地址占着**。Agent 在前的寻址已把每个
带 Agent 作用域的组件移出了那一段；租户级 Skill Workbench 状态接口仍占用 `skills`，
因此旧地址删除之后，清单只剩下十五个：

```text
all  authorized  catalog  ceiling  check-name  loadtest  local  logs  market  metadata  mcp  skills  spaces
work-order-notifications  work-orders
```

在旧地址还在应答的这段时间里，上面那份长清单才是准确的：id 为 `sessions` 的 Agent 在
`/openapi/v1/bots/sessions` 上依然不可达。

**先于路由保留的名字。** 另有一份独立清单 —— 在任何路由发布它们之前就已在此占位的名字。
它们的保留理由与上面那份**不同**：没有任何路由提供它们，因此当前也不存在"某个地址不可达"
的问题。保留是因为该地址已被别处占用，且我们确实打算在那里放一个组件，所以在此期间不能让
某个 Agent id 把它占走。

<!-- reserved-component-names-unrouted -->
```text
messages
```

- `messages` —— 网关在 `/openapi/v1/bots/messages/ws/**` 上提供 Agent 的聊天 WebSocket，
  并中继到 engine proxy（`apps/gateway/configs/application.yaml`）。该占用**只在 socket
  平面**上成立，因此发往该地址的 HTTP 请求仍会到达本服务；这个名字是为将来要放在那里的
  HTTP 端点保留的。参见
  `apps/gateway/specs/2026-08-03-gateway-path-specific-domain-routing/`。

一旦有路由发布了这份清单里的某个名字，就必须把它移到上面那份已路由的清单里 —— 约定测试会
断言两份清单互不相交，因此"加了路由却没搬名字"会在测试里失败，而不是留给评审去发现。

> **挂载顺序是有承重作用的。** `build_public_router()` 会先挂字面量子组，再挂 bots 组，
> 这样 `/openapi/v1/bots/check-name` 才能排在通配的 `/openapi/v1/bots/{bot_id}` 前面被
> 解析。在 Agent 在前的寻址下，真正依赖它的只剩下那些确实在该段保留字面量的组 —— 上面
> 列出的账户级操作，以及按定义就是组件在前的待退役地址。当前带 Agent 作用域的各组都以
> `{bot_id}` 开头，挂载顺序对它们已无所谓。新增的组仍应放在 bots 路由之前，而不是每次都
> 去重新推演这个例外。

## 待退役地址（迁移窗口）

**没有删除任何东西。** Agent 在前的寻址之前这套面上应答的每一个地址，现在仍然应答 ——
形态不变、参数不变、位置不变，包括本规则要消除的那个查询串里的 `bot_id` 和那个请求体里的
`bot_id`。共四十二个操作，由 `openapi_v1/deprecated/` 提供 —— Agent 在前寻址搬迁的四十
一个，外加一个退役的是**方法**而非地址：auth-status 轮询在同一路径上改为 POST（ISSUED
时它实际创建 Bot，本来就不是读操作），带查询串参数的 GET 拼法以同样的方式保留。

它们不是别名。待退役地址仍以**旧的**参数名、在**旧的**位置上发布参数，然后自行转译，因此
尚未迁移的客户端可以原样继续工作。`tests/…/openapi_v1/test_legacy_parity.py` 会把每个待退
役地址和它的替代地址送进同一个应用，断言两者作出相同的决定；这条断言就是全部的兼容承诺。

调用方从两个渠道得知：

| 渠道 | 内容 |
|---|---|
| 发布的文档 | 每个待退役操作上都有 `deprecated: true`，据此生成的客户端可以打上标注 |
| 响应头 | `Deprecation: @1786752000` 与 `Sunset: Sun, 15 Aug 2027 00:00:00 GMT`，在该地址的**每一个**响应上，包括失败响应。两者拼写不同是刻意的：`Deprecation` 是 RFC 9745 的结构化字段日期（`@` 加自纪元起的秒数），`Sunset` 是 RFC 8594 的 HTTP 日期。 |

**窗口为 2026-08-15 → 2027-08-15。** 真正决定何时删除的是流量而不是日期：公共访问日志会
告诉我们某个地址已经没有调用方，那才是删除它的时刻。这个日期是客户端可以据以规划的外沿，
不是倒计时。

**迁移是机械的。** 把 `bot_id` 从查询串（`POST …/routines` 是从请求体）挪到路径上，组件名
放到它后面：

```text
GET  /openapi/v1/bots/sessions/{bot_id}          →  GET  /openapi/v1/bots/{bot_id}/sessions
GET  /openapi/v1/bots/resources?bot_id=b-1       →  GET  /openapi/v1/bots/b-1/resources
POST /openapi/v1/bots/skills/upload?bot_id=b-1   →  POST /openapi/v1/bots/b-1/skills
```

随之而来的只有两处改名，也是本次迁移里仅有的参数变化：`skills` 的 owner 定位参数改为与整
个面一致的 `owner_id`（原为 `owner_entity_id`），以及 `PUT …/approvals/mode` 不再接收它从
未读取过的 `session_key`。

除注明外，所有响应都使用 `openapi_v1/contracts.py` 里的 `Envelope[T]` / `Page[T]` 结构
（二进制流不走信封）。

### ✅ totalfrank · P1 —— bots· `openapi_v1/bots/router.py` —— **已实现（PR #494）**
Bot 核心路由已接到内部服务上。这里保留下来，是作为其余六个类别的参照形态：
一个类别"做完了"长什么样。

| 方法 | 路径 | 用途 | 成功响应 |
|---|---|---|---|
| POST | `/openapi/v1/bots` | 创建 Agent；可能需要 Passport 授权 | `201 Envelope[Bot]` 或 `202 Envelope[BotAuthPending]` |
| GET | `/openapi/v1/bots` | 列出调用者的 Agent（`keyword`、`engine`、`status`、分页） | `Envelope[Page[Bot]]` |
| GET | `/openapi/v1/bots/check-name` | 重名检查（`name`） | `Envelope[NameCheck]` |
| GET | `/openapi/v1/bots/ceiling` | 当前空间的 Bot 上限 | `Envelope[Ceiling]` |
| GET | `/openapi/v1/bots/{bot_id}` | 获取详情 | `Envelope[Bot]` |
| PUT | `/openapi/v1/bots/{bot_id}` | 更新（`engine` 不可改） | `Envelope[Bot]` |
| PUT | `/openapi/v1/bots/{bot_id}/space` | 变更 Bot 的归属业务空间 | `Envelope[BotSpaceAssignment]` |
| DELETE | `/openapi/v1/bots/{bot_id}` | 删除 | `Envelope[Deleted]` |
| POST | `/openapi/v1/bots/{bot_id}/restart` | 重启（重新置备设备） | `Envelope[Bot]` |
| POST | `/openapi/v1/bots/{bot_id}/auth-status` | 轮询 Passport 授权（创建属性放在请求体里回传）；ISSUED 时完成创建 —— 是写操作，因此用 POST | `Envelope[BotAuthStatus]` |
| GET | `/openapi/v1/bots/{bot_id}/auth-status` | 轮询的旧拼法（属性在查询串里）；已弃用，请改用 POST | `Envelope[BotAuthStatus]` |
| GET | `/openapi/v1/bots/{bot_id}/status` | 运行时/设备就绪状态 | `Envelope[BotStatus]` |
| GET | `/openapi/v1/bots/{bot_id}/passport` | 获取 Agent Passport | `Envelope[Passport]` |
| GET | `/openapi/v1/bots/{bot_id}/engine/config` | 读取引擎配置（自由格式 JSON） | `Envelope[dict]` |
| PUT | `/openapi/v1/bots/{bot_id}/engine/config` | 写入引擎配置（自由格式 JSON） | `Envelope[dict]` |

#### 按空间计算的 Bot 上限

云端 Bot 创建会占用当前业务空间的额度。Personal Space 沿用 owner 现有的个人
`bots_ceiling` 策略，计数同时包含数值型个人空间记录和历史 `space_id IS NULL` 记录；
Team Space 按该空间下所有 owner 的未删除云端 Bot 统一计数，默认上限为 20。Operator 可通过
`PUT /api/v1/access/spaces/{space_id}/bots-ceiling` 单独覆盖团队空间上限，通过 `DELETE`
删除覆盖并恢复默认值 20。桌面 Bot 不占用这两类额度。

公开创建、授权完成、manifest 创建及迁入空间链路均校验目标空间额度。最终计数与数据库写入由
短时的空间级分布式锁串行化，避免并发请求同时占用最后一个名额。已经超限的空间仍可读取和进行
既有操作，只拒绝继续创建或迁入。额度不足返回 409，`data` 会提供 `space_id`、
`space_name`、`space_type`、`ceiling` 和 `used`；配额协调设施不可用时按失败关闭
返回 503。旧 `/api` 创建链路不变，继续使用原有 owner/device 上限校验。

#### 创建 Application Coding Bot

Application Coding 使用 `engine=claude_code`，模板专属参数统一收在 `engine_properties.template` 下，不平铺到 Bot 创建请求顶层：

```json
{
  "bot_name": "my-app-coding-bot",
  "bot_desc": "application coding bot",
  "engine": "claude_code",
  "cluster_name": "ACRA",
  "bot_type": "personal",
  "engine_properties": {
    "template": {
      "devflow_workflow": "app-flow",
      "yuque_kb_repos": [],
      "code_repos": [],
      "bot_template_config": {
        "preset_capabilities": {},
        "ext_config": {"thetaKey": "value"}
      }
    }
  }
}
```

若创建返回 202，POST `/{bot_id}/auth-status` 时必须原样回传同一个 `engine_properties` 对象。旧的顶层 `template_type` / `template_config` 不属于公共契约，会返回 422。HTTP adapter 会把 `engine_properties.template` 转换为内部创建契约；它不会与服务端派生的运行时 `extra_properties` 混用。

#### 变更归属业务空间

`PUT /openapi/v1/bots/{bot_id}/space` 显式要求查询参数 `user_id`，请求体必须包含
数值型 `space_id >= 1`。目标 ID 从 `GET /openapi/v1/spaces` 获取；迁回个人空间时也必须
传该用户 PERSONAL Space 的数值 ID，不接受 `null` 或隐式哨兵值。只有 Bot owner 可以变更，
owner 必须仍是目标空间成员，PERSONAL 目标还必须确实属于该 owner。应用调用按
`GRANT_CHECKED_OWN_BOT` 接纳，因此应用必须持有该用户针对其自有 Bot 的实时授权。桌面/本地
Bot 不允许迁入 TEAM Space，返回 409。重复设置当前空间是成功的幂等空操作，返回
`changed=false`；真实持久化失败会向上抛出，不会伪装成成功。

生产 composition root 现在已将 `BusinessSpaceContextProtocol` 绑定到基于 Spaces
Service API 的 adapter。Bot 创建与 `/openapi/v1/bots/all` 会通过同一套成员校验契约解析数值型
PERSONAL/TEAM Space ID；尚未初始化 PERSONAL Space 的账户仍保留 `personal:<user_id>` 只读
fallback，GET 不会产生创建空间的副作用。

该接口刻意只是**窄范围归属字段更新**，不是 Bot 工坊集成方案中定义的完整跨空间迁移。它不负责
清理/调整协作者和编辑者，也没有跨领域事务与补偿流程。因此不能把“Bot migrate”标记为完成，
也不能在目标空间成员关系必须取代旧协作者授权的场景直接使用；完整能力仍需 B 线与 Business
Space/协作团队共同建设 Migration Application Service。需重新生成
`apps/gateway/configs/schemas/bots.openapi.json`，并把 schema 与匹配的路由/鉴权配置同步到独立
维护的 OCB/Sofapy Gateway；Avernet 现有宽泛的 `/openapi/v1/bots/**` 规则已覆盖该路径。

_bots 上**刻意不暴露**的字段：创建时的顶层 `template_type`/`template_config` 和 `engine_options`（下游目前没有任何代码会读
`BotCreateSpec.extra_properties`，暴露它等于承诺一个服务端其实会忽略的东西），以及更新时的
`cluster_name`/`engine_options`。有了 `extra="forbid"`，这些字段现在会得到 422，而不是被
悄悄丢弃。_

_内部 `/api/bots` 也有变化，全部是有意为之，并由 #494 覆盖：创建前置检查现在也会拒绝已被
占用的 bot 名字（于是重名会在申请外部 Passport **之前**就失败）；创建时持久化的是配置化的
引擎注册表，并且会补上该 bot 自己的 active engine；更新时的重名检查会把 owner **和**
`bot_id` 一起比较；删除默认 bot 会抛 `BotOperationNotAllowedError`（内部响应结构不变，
公共界面映射为 409）。_

### ✅ Bot 工坊 · P1 —— channels（6 个端点）· `openapi_v1/channels/router.py` —— **已实现（2026-08-19）**
Bot 范围的 draft 钉钉渠道配置。每个操作都显式要求 `user_id`；`owner_id` 可选，用于寻址
调用者有权限操作的共享 Bot。用户和应用调用方统一通过
`GRANT_CHECKED_ADDRESSED_BOT` 接纳，因此应用必须持有被寻址 `(owner_id, bot_id)` 的有效
授权。读取允许 owner 或可操作的协作者；写入还要求 `ADMIN` 协作者权限。若 Bot 已存在
协作者，调用方还必须持有该 Bot 的编辑锁，否则统一返回 `423 Edit lock required` 信封。

公共面只支持 `dingding` 和 `draft` 阶段；`verify`、`online` 仍是发布流程的产物。创建时默认
`inactive`；状态变更会同步运行时，删除活动渠道前会先停用。`client_secret` 仅写入，读取只返回
`has_client_secret`；内部 `aix_preview_url` 永不返回。列表按当前产品契约有意保持不分页，
返回 `Envelope[list[Channel]]`，因为它管理的是单个 Bot 的少量已配置渠道，而不是租户级清单。

| 方法 | 路径 | 用途 | 成功响应 |
|---|---|---|---|
| GET | `/openapi/v1/bots/{bot_id}/channels` | 列出 draft 钉钉渠道 | `Envelope[list[Channel]]` |
| POST | `/openapi/v1/bots/{bot_id}/channels` | 创建 inactive 渠道 | `201 Envelope[Channel]` |
| GET | `/openapi/v1/bots/{bot_id}/channels/{channel_id}` | 读取单个渠道 | `Envelope[Channel]` |
| PATCH | `/openapi/v1/bots/{bot_id}/channels/{channel_id}` | 部分更新配置 | `Envelope[Channel]` |
| DELETE | `/openapi/v1/bots/{bot_id}/channels/{channel_id}` | 停用并删除 | `Envelope[Deleted]` |
| PUT | `/openapi/v1/bots/{bot_id}/channels/{channel_id}/status` | 启用或停用 | `Envelope[Channel]` |

**发布闸口：** Backend 代码前先执行阶段 3 DDL；再把重新生成的 `bots.openapi.json` 与匹配
的路由/鉴权配置同步到独立维护的 OCB/Sofapy Gateway。Avernet 现有宽泛
`/openapi/v1/bots/**` 转发与鉴权规则已经覆盖这些路径。

### ✅ totalfrank · P1 —— mcp（8 个端点）· `openapi_v1/mcp/router.py` —— **已实现**
市场 + 租户 + 调用者的统一 per-server 配置。6 个端点全部接到内部 MCP 服务，经由从内部
路由抽取出来的共享 `core/mcp/` 流程（抽取后两套界面回答一致）；用 `caller_owner_id`
做 owner 作用域，由 Stage 5 守卫做租户作用域。
| 方法 | 路径 | 用途 | 成功响应 |
|---|---|---|---|
| GET | `/openapi/v1/bots/mcp/servers` | 列出市场 MCP 服务器（`keyword`、分页） | `Envelope[Page[McpServer]]` |
| GET | `/openapi/v1/bots/mcp/tenants` | 列出 MCP 租户 | `Envelope[list[McpTenant]]` |
| GET | `/openapi/v1/bots/mcp/servers/{server_code}` | 服务器详情 | `Envelope[McpServerDetail]` |
| GET | `/openapi/v1/bots/mcp/servers/{server_code}/permissions` | 查询调用者对该服务器的权限 | `Envelope[McpPermission]` |
| GET | `/openapi/v1/bots/mcp/servers/{server_code}/config` | 读取调用者的统一服务器配置 | `Envelope[McpConfig]` |
| PUT | `/openapi/v1/bots/mcp/servers/{server_code}/config` | 写入配置（下发到设备） | `Envelope[McpConfig]` |
| GET | `/openapi/v1/bots/mcp/servers/{server_code}/config-groups` | 读取 user 默认与本人 Bot 的显式 Header 配置组 | `Envelope[McpScopedConfig]` |
| PUT | `/openapi/v1/bots/mcp/servers/{server_code}/config-groups` | 原子替换完整 Header 配置组，随后 best-effort 投影 | `Envelope[McpScopedConfig]` |

`config-groups` 写入必须包含 `endpoint_env`（`PROD`/`PRE`）、可为 null 的
`transport_protocol`（null 表示清除用户协议偏好）及完整的
`params: [{key, value, bots}]`。`bots: []` 是 user default；指定 Bot 必须归调用者
所有，未安装该 MCP 也可预存配置。`params: []` 清空 user/Bot 显式 Header，不清除
API key、Bot URL 或 Bot 自身环境/协议。普通 Center 端点按 Header 名称大小写不敏感地
合并 user 与 Bot 值，同名 Bot 优先；自定义 Bot URL 不继承 user 凭据。原有
`/config` 端点保持 user-only 合同。

统一市场搜索还提供 `POST /openapi/v1/bots/market/mcp-servers`。JSON 请求支持老市场
列表的完整筛选集合：`keyword`、`page_num`、`page_size`、`server_codes`、
`platform_server_codes`、`run_modes`、`statuses`、`transport_protocols`、
`host_platforms`、`owners`、`network_types`、`categories`、`tenants` 和 `tags`。
请求的网络类型会与公共允许范围（`INTERNET`、`OFFICE`）取交集；如果只请求不可见网络，
直接返回空页。每个 `McpMarketItem` 都是老接口 `GET /api/mcp/market/list` 对应条目的
无损 snake_case 等价数据，标签和未来市场扩展字段均保留，同时继续执行相同的 `extInfo`
删除规则。

`McpServerDetail` 是老接口 `GET /api/mcp/market/detail` 业务数据的 snake_case
等价响应。除轻量列表字段和 `tools` 外，显式契约覆盖老市场详情的 `source`、`icon`、
`docs`、`endpoints`、`vendor`、`status`、`run_mode`、`host_platform`、
`platform_server_code`、`host_app_name`、`category`、`site`、市场 `tenant`、
`access_level`、`stdio_configs`、业务/架构编码、负责人、标签、代码仓库和启动渠道等字段。

兼容要求是不丢业务内容：endpoint `headers`、人员 `user_id`、可见 MCP 中的所有 endpoint、
历史异常值以及未来市场扩展字段都会保留。已知市场对象字段从 camelCase 转为 snake_case；
endpoint header 名、环境变量名和 tool 声明等不透明映射保持原始 key。与老接口一致，tool
input schema 中的 `extInfo` 仍会删除；如果 MCP 声明的所有网络类型均不在允许范围内，详情
仍按不存在处理。permissions 操作仍是调用者权限判断的权威接口，但为保持老详情数据兼容，
市场记录中的 `access_level` 也会在详情中保留。

_已定案的决策（PR #610）：路径保持嵌套（`/openapi/v1/bots/mcp/...`）；写入体去掉了
`sync_mode`（不存在单设备下发路径 —— `extra="forbid"` 让它变成 422）；下发设备失败会回滚
写入并返回 502（与内部界面一致）；`endpoint_env`/`transport_protocol` 为严格枚举
（`PROD`/`PRE`、`SSE`/`STREAMABLE_HTTP`）。**保留 fail-open：** 市场调用异常时仍报告
调用者"有权限"（该端点仅供参考，真正的强制点是 MCP 服务器本身）—— 已用测试钉住，使其读起来
是一个决策而非 bug。_

### ✅ CLI 目录与 Bot 运行时操作· `openapi_v1/bots/acli_clis.py` —— **已实现（2026-10-15，操作化 2026-10-21）**
管理 bot 运行时从内部 acli 市场安装的命令行工具。**运行时的容器是已安装工具的记录**；
**acli 市场是唯一的目录**（平台不维护清单，新发布的工具无需发版即可添加）。
Spec：`apps/backend/specs/2026-10-15-openapi-v1-acli-clis/` 与 `apps/backend/specs/2026-10-21-acli-cli-operations/spec.md`。

| 方法 | 路径 | 权限 | 用途 |
|---|---|---|---|
| GET | `/openapi/v1/bots/{bot_id}/clis?stage=` | MEMBER | 运行时容器中已安装的 CLI，加上 bot 的默认 CLI：`cli_code`、`cli_name`、`cli_desc`、`identity_mode`、`default` |
| GET | `/openapi/v1/bots/market/clis` | 已认证调用方 | 列出公开且已发布的 CLI，支持 `keyword`、`page_no`、`page_size`、`category` 和 `sort_by`。列表项包含 `cli_code`、`package_name`、`name`、`command`、`description`、`version`、`category`、`author` 和 `is_public`。 |
| GET | `/openapi/v1/bots/market/clis/{cli_code}` | 已认证调用方 | 用裸包名查询 CLI 详情，在列表字段之外返回 `readme` 和 `released_at`。条目不存在或未发布时返回 `404`，标识格式非法时返回 `422`。 |
| POST | `/openapi/v1/bots/{bot_id}/clis?stage=&async=` | OWNER + 编辑锁 | `{cli_code}`（**市场名**，如 `deepinsight-cli`，而不是 `di`）：先授权，再安装 |
| DELETE | `/openapi/v1/bots/{bot_id}/clis/{cli_code}?stage=&async=` | OWNER + 编辑锁 | 卸载；授权保留 |
| POST | `/openapi/v1/bots/{bot_id}/clis/{cli_code}/install/cancel?stage=&async=` | OWNER + 编辑锁 | 取消正在进行的添加，已装上的会被卸载 |
| POST | `/openapi/v1/bots/{bot_id}/clis/{cli_code}/uninstall/cancel?stage=&async=` | OWNER + 编辑锁 | 取消正在进行的删除，已卸掉的会重新安装 |
| GET | `/openapi/v1/bots/{bot_id}/cli-operations?stage=` | MEMBER | 运行时正在进行的添加或删除（最多一个），没有则为 `null`；取消进行中时其 `step` 为 `cancelling` |
| GET | `/openapi/v1/bots/{bot_id}/cli-operations/{operation_id}` | MEMBER | 单个操作，进行中或已结束 |
| PATCH | `/openapi/v1/bots/{bot_id}/clis/{cli_code}/call-type` | OWNER + 编辑锁 | 不变：切换 `owner`/`caller` |

目录查询无需 Bot 或容器。空目录返回空列表、`total: 0` 和 `has_more: false`，
上游不可用返回 `502`。用 `cli_code` 定位条目，`package_name` 保留完整包名及其作用域。
Community 目录支持 `sort_by=name`（按名称升序）和 `sort_by=released_at`
（ISO 8601 UTC 时间由新到旧）。缺省的可选元数据返回空字符串。

**运行时。** 服务型 bot 的 `stage` 为 `draft`（默认）、`verify` 或 `online`；其他 bot 只有一个运行时，
不能传 `stage`（`422`）。该阶段没有运行中的容器时返回 `409`，`code` 为 `not_running`。

**操作。** 每次添加、删除、取消都是一个操作，由 backend 的持久任务执行，与调用方是否等待无关。
不带 `async` 时最多等待 30 秒：期间结束则照常返回（`200` 带 `{cli_code, command, version}` / `deleted`，
或对应错误）；仍在进行则返回 `202` 和操作。`async=true` 时立即返回 `202`。结果请按
`…/cli-operations/{operation_id}` 查询，不要靠重新提交来查结果——重新提交是一个新请求。
操作为 `{operation_id, kind, action, cli_code, stage, status, step, error_code, error_message}`，
`status` 为 `running` / `succeeded` / `failed` / `cancelled`，进行中时 `step` 为
`granting` / `installing` / `uninstalling` / `cancelling`。

**同一运行时同时只有一个添加或删除。** 进行中再提交返回 `409`「Another CLI operation is in progress;
try again later」，`data.operation` 为正在进行的操作。操作进行中可以取消；同一操作的第二次取消返回第一次的取消操作。

**从不撤销授权。** 添加在安装前先授权（并回读确认）；删除只卸载。因此任一阶段已安装的工具都已授权。

| 状态码 | 场景 | `data` |
|---|---|---|
| 202 | 仍在进行（`async`，或超过 30 秒等待） | 操作 |
| 404 | 该 bot 没有这个操作 id | — |
| 409 | 运行时有其他操作正在进行 | `{operation}` |
| 409 | 删除默认 CLI；没有可取消的对应操作；操作已被取消（`cancelled`）；bot 不是 `ACTIVE` 或运行时没有运行中的容器（`not_running`）；引擎没有提供这些端点——版本较旧，或引擎未实现它们（`engine_outdated`；安装、卸载、取消或列表请求收到的任何 `404`，不重试） | 容器场景为 `{code, reason}` |
| 422 | 传入别名（`di`） | `{market_name}` |
| 422 | 非服务型 bot 传了 `stage` | — |
| 422 | acli 拒绝请求（通常是名称不存在；`install_failed`、`name_mismatch`） | `{code, reason}` |
| 423 | 未持有编辑锁 | — |
| 501 | bot 的引擎类型不支持 acli（仅 openclaw 与 claude_code 支持），或引擎返回 `501` | — |
| 502 | acli 或容器调用失败；Passport 授权未生效（`grant_failed`） | `{code, reason}` |

安装目录由引擎决定（两种引擎均为 `/home/admin/.agentclaw/bin`），位于持久化存储且在引擎 `PATH` 上，
因此重启后仍在、也无需重启即可使用；平台只给出工具名。删除 CLI 时保留其 caller/owner 选择，再次添加会恢复
owner 上次设定的身份。默认 CLI 每次启动都会重新授权，不能删除。开源镜像不带 acli：添加或删除会以
`code: acli_unavailable` 失败。

### 🟩 lucas-xzp · P1 —— resources（7 个端点）· `openapi_v1/resources/router.py`
Bot 工作区的文件与目录；存储位置从不暴露。所有操作都以工作区相对路径 `path`
查询参数寻址，七个端点均要求 `bot_id` 与 `user_id`。
| 方法 | 路径 | 用途 | 成功响应 |
|---|---|---|---|
| GET | `/openapi/v1/bots/{bot_id}/resources` | 列目录（`path`、`type`、分页） | `Envelope[Page[FileEntry]]` |
| GET | `/openapi/v1/bots/{bot_id}/resources/stat` | 单个条目的元数据（`path`） | `Envelope[FileEntry]` |
| POST | `/openapi/v1/bots/{bot_id}/resources/upload` | 上传原始字节（`application/octet-stream`、`overwrite`） | `201 Envelope[FileEntry]` |
| GET | `/openapi/v1/bots/{bot_id}/resources/download` | 下载字节（**原始，不走信封**） | `application/octet-stream` |
| GET | `/openapi/v1/bots/{bot_id}/resources/preview` | 文本预览（1 MB 上限 → 413） | `Envelope[Preview]` |
| POST | `/openapi/v1/bots/{bot_id}/resources/mkdir` | 创建目录 | `201 Envelope[FileEntry]` |
| DELETE | `/openapi/v1/bots/{bot_id}/resources` | 删除文件或目录 | `Envelope[Deleted]` |

_注：upload 已定稿为原始 `application/octet-stream` body（非 multipart）。与 PR #363 总览的 multipart 描述不一致——实现以路由为准，若后续需改 multipart 是契约 PR。_

_注：本组**不再有记录 id**。#1001 让 engine 成为文件的唯一真源，于是 `resource_id`
在每个文件响应里恒为空，而三个 id 寻址路由实际只解析 link 记录。link 已移出本面，
因此 id 直接退出契约，而不是继续以 `""` 上报——用空串代表"没有 id"是一个哨兵值，
调用方在失败之前无法把它与真实地址区分开。`GET /stat` 同时取代了 id 寻址的单条查询
与 `check-name`：它向工作区回答存在性，与列表读取同一个真源，两者不可能互相矛盾。_

`GET /resources` 列表接口接收目录路径，空路径表示工作区根目录。设备拒绝列表请求且父目录条目确认目标为文件时，接口返回 400，提示 `path must refer to a directory`。查询单个条目的元数据使用 `GET /resources/stat`。

`DELETE` 通过父目录列表确认目标存在且类型明确，再清理资源记录和文件内容。目标不存在时返回 404；父目录列表结果无法区分缺失与故障，或目标类型无效时，返回 502。列表报错会继续向上返回，资源记录不会被删除。

_注：这里的 `Page` 是后端在整个目录列表上做的切片——engine 的 `ListDirRequest`
没有 page/limit/cursor。`page_size` 约束的是响应体，而不是设备往返；翻到后面的页
与第一页开销相同。这只有在列表非递归时才成比例；若将来加 `recursive=true`，必须
一并重新审视分页。_

### 🟪 totalfrank + lucas-xzp · P3 —— skills，共担 · `openapi_v1/skills/router.py`

Desktop 对共享 Center Skill 的详情、内容、参数、Direct desired-state 与
异步 Reference 接入约束见 [Desktop Center Skill 前端接入说明](desktop-center-skills.zh-CN.md)。

上传与删除属于 Bot-owned `local://` 生命周期；经授权的 Local、Repo、Center
资产共用详情、内容、参数与 Direct desired-state。目录、市场、发布、异步 Center
Reference 和通用 SkillSet 操作仍使用各自独立 API。collection 的可选 `active`
filter 是 Active-list 机制。所有操作均要求 verified principal、按 owner/Bot
作用域处理，并使用标准 `Envelope` / `Page`。

| 方法 | 路径 | 用途 | 成功响应 |
|---|---|---|---|
| GET | `/openapi/v1/bots/{bot_id}/skills` | 列出精确 Bot-owned Local Skill 元数据（`bot_id`、可选 owner locator、`active`、`keyword`、分页） | `Envelope[Page[Skill]]` |
| POST | `/openapi/v1/bots/{bot_id}/skills` | 创建或安全替换一个原始 `application/zip` Local Skill 包 | `201 Envelope[SkillUpload]` / 替换时 `200` |
| POST | `/openapi/v1/bots/{bot_id}/skills/upload-folder` | 创建或替换浏览器选择的 Local Skill 目录 | `201 Envelope[SkillUpload]` / 替换时 `200` |
| GET | `/openapi/v1/bots/{bot_id}/skills/{skill_id}` | 读取一个部署范围 Skill ID 的公开元数据 | `Envelope[Skill]` |
| GET | `/openapi/v1/bots/{bot_id}/skills/{skill_id}/content` | 读取已授权资产的当前期望内容 | `Envelope[SkillContent]` |
| GET/PUT | `/openapi/v1/bots/{bot_id}/skills/{skill_id}/parameters` | 读取或替换该 Bot 上按 name 存储的参数 | `Envelope[SkillParameters]` |
| POST | `/openapi/v1/bots/{bot_id}/skills/{skill_id}/activate` | 设为 Active desired state 并同步 runtime | `Envelope[SkillState]` |
| POST | `/openapi/v1/bots/{bot_id}/skills/{skill_id}/deactivate` | 设为 Inactive desired state 并同步 runtime | `Envelope[SkillState]` |
| DELETE | `/openapi/v1/bots/{bot_id}/skills/{skill_id}` | 可恢复地删除一个 Inactive Local Skill | `Envelope[Deleted]` |
| GET | `/openapi/v1/bots/skills/{skill_id}/readme` | 不选择 Bot，读取可见的共享或 Local 文档 | `Envelope[SkillContent]` |

原始 ZIP 和目录上传的大小超限均返回 `413101`。稳定 Local Skill subcode 为 `400101`、`404000`、
`409101`–`409104`、`413101`、`502101`、`502102`；既有公共类别保持原有 `xxx000` code。
上传包无效保持 HTTP 400 / `400101`，超限保持 HTTP 413 / `413101`。
错误 `data.reason` 为可选的稳定原因，调用方应容忍旧服务端无此字段及未知值，
不得根据英文 `message` 分支。包结构原因：`invalid_package`、`invalid_zip`、
`unreadable_archive`、`unsafe_file_path`、`duplicate_file_path`、`missing_skill_file`、
`multiple_skill_files`、`invalid_wrapper`、`wrapper_name_mismatch`、`invalid_encoding`、
`invalid_metadata`。元数据细分原因：`MISSING_FRONTMATTER`、`INVALID_FRONTMATTER`、
`INVALID_ENCODING`、`MISSING_NAME`、`MISSING_DESCRIPTION`、`INVALID_NAME_TYPE`、
`INVALID_DESCRIPTION_TYPE`、`EMPTY_NAME`、`EMPTY_DESCRIPTION`、`NAME_TOO_LONG`、
`DESCRIPTION_TOO_LONG`、`INVALID_NAME`、`RESERVED_NAME`。超限原因：`too_large`、
`file_too_large`、`too_many_files`、`expanded_too_large`、`compressed_too_large`。
响应不包含原始文件内容或解析器异常。
Generated OpenAPI 继续由 Backend Router 与 DTO 派生。

**发布闸口：现在不得标记 Track B complete。** #725 的 cleanup-work DDL 必须先部署并验证，
真实 owner/collaborator 预发验收仍需要已授权凭据与 Bot container。见英文
[runbook 与回滚说明](skills-track-b-preprod-acceptance.md)。

### 🟩 lucas-xzp · P1 —— routines（7 个端点）· `openapi_v1/routines/router.py`
定时/触发的 Agent 任务（原来的 "cron"）；触发器是嵌套对象。
| 方法 | 路径 | 用途 | 成功响应 |
|---|---|---|---|
| GET | `/openapi/v1/bots/{bot_id}/routines` | 列表（`bot_id`、`status`、分页） | `Envelope[RoutinePage]` |
| POST | `/openapi/v1/bots/{bot_id}/routines` | 创建 | `201 Envelope[Routine]` |
| GET | `/openapi/v1/bots/{bot_id}/routines/{routine_id}` | 获取 | `Envelope[Routine]` |
| PATCH | `/openapi/v1/bots/{bot_id}/routines/{routine_id}` | 局部更新 | `Envelope[Routine or RoutineOperationBatch]` |
| DELETE | `/openapi/v1/bots/{bot_id}/routines/{routine_id}` | 删除 | `Envelope[Deleted]` |
| POST | `/openapi/v1/bots/{bot_id}/routines/{routine_id}/run` | 立即执行一次 | `Envelope[RoutineRun or RoutineOperationBatch]` |
| GET | `/openapi/v1/bots/{bot_id}/routines/{routine_id}/runs` | 执行历史（分页） | `Envelope[RoutineRunPage]` |

目标字段的位置、各方法默认值、Caller 权限与部分失败说明见[运行目标契约](engine-surface.zh-CN.md#routines-运行目标)。

### 🟩 lucas-xzp · P2 —— identity（3 个端点）· `openapi_v1/identity/router.py`
读写某个 Agent 的身份 markdown 文件（RULES、SOUL 等），`file_type` 是枚举白名单。没有自己的
Track A 阶段 —— 由 bots 隔离（Stage 1 ✅）覆盖。
| 方法 | 路径 | 用途 | 成功响应 |
|---|---|---|---|
| GET | `/openapi/v1/bots/{bot_id}/identity` | 列出身份文件（含是否存在） | `Envelope[IdentityFileList]` |
| GET | `/openapi/v1/bots/{bot_id}/identity/{file_type}` | 读取单个身份文件 | `Envelope[IdentityFile]` |
| PUT | `/openapi/v1/bots/{bot_id}/identity/{file_type}` | 覆写单个身份文件（`content`） | `Envelope[IdentityFileRef]` |

### ✅ loadtest（2 个端点）· `openapi_v1/loadtest/router.py` —— **已实现**

两个刻意什么都不做的端点，用于让压测量出**链路本身**的开销 —— 网关的鉴权与转发、
本服务的中间件栈、框架的请求处理 —— 而不让这个数字里混进数据库往返、engine 调用或
Agent 状态。它们不是产品面，而是其它端点的数字所参照的基线。

| 方法 | 路径 | 用途 | 成功响应 |
|---|---|---|---|
| GET | `/openapi/v1/bots/loadtest/hello` | 返回常量 `hello world` | `Envelope[HelloWorld]`（`data.message == "hello world"`） |
| WEBSOCKET | `/openapi/v1/bots/loadtest/ws/echo` | 把收到的每一帧原样回送 | ——（见下） |

**鉴权 —— 与本面上其它操作完全一致。** 两者都声明了 `require_principal`，因此没有通过
校验的 `X-Avernet-Principal` 的调用方在 handler 运行前就会被拒绝：HTTP 端点返回标准
`ErrorEnvelope` 的 `401`；socket 则以关闭码 `1008` 拒绝 —— 在 accept 之前拒绝握手，
客户端看到的是 HTTP `403`。经网关时两者都从 `/openapi/v1/bots/**` 继承
`user: required`，`route_security` 中没有为它们开豁免。**不豁免是刻意的**：绕开鉴权测出
的数字描述的是一条没有调用方能走的链路。

**不按用户维度收敛。** 两者都不带 `?user_id=` —— 它们不读也不写任何数据，没有可供该参数
指称的范围。参见上文"为终端用户命名"；HTTP 那个已与另外四个同理豁免的目录类读操作一起
记录在 `test_explicit_user_id.py` 中，并且不声明 `403`。

**socket 的契约**（在此写全，因为 WebSocket 没有 OpenAPI 表示，**不会**出现在任何生成
产物里 —— 下面这份就是契约全文，而不是某份机器可读文件的摘要）：

- **帧类型。** 文本帧与二进制帧都接受，并按收到时的类型原样回送。载荷逐字节返回：不做
  裁剪、不重新编码、不解析、不作任何解释，因此驱动端可以自行选择载荷形态。
- **顺序。** 进一帧、出一帧，保持顺序。不做批处理与合并，也没有服务端主动发起的帧 ——
  客户端没先说的话，socket 不会说。
- **断开。** 由客户端关闭结束连接；服务端不主动先关，也不自行发送关闭帧。传输层掉线是
  同样的结果。两者都不是错误，也不会按错误记录日志。
- **生命周期。** 无空闲超时、无 ping/pong，除 ASGI server 及前置 L7 跳所施加的限制外，
  不设消息条数或大小上限。

**路由。** HTTP 端点通过 `bots` domain 直达后端，网关无需改动。socket 需要自己的
domain —— `bots` 未声明 `protocols`，因此只服务 HTTP 平面 —— 即
`apps/gateway/configs/application.yaml` 中的 `bots-loadtest-ws`：仅 socket 平面、
原样转发到后端、无 rewrite。`ws` 这一段正是该占用所锚定的位置，与
`/openapi/v1/bots/messages/ws/**` 同形，因此日后在 `loadtest` 下新增的 HTTP 端点
天然落在其外。

> **已知缺口。** `AvernetTenantMiddleware` 与公共访问日志在非 HTTP scope 上都会提前
> 返回，因此该 socket 运行在**默认**租户下，且不写访问日志行。在这里无害 —— 它不读也
> 不写数据 —— 但在本面上任何 socket 路由开始接触数据之前，这是第一件要修的事：在默认
> 租户下执行按租户收敛的读取是数据隔离故障，而不只是少了一行日志。

### ⬜ 未分配 · Track C —— engine 运行时（21 个端点）
这不是一个 Track B 类别 —— 它们包装的是 Bot 设备上的 **engine adapter**，
而不是某个后端服务。逐端点清单、每个端点对应的 engine 路由，以及那约 72 条
*不*包装的 engine 路由的裁定，都在
**[`engine-surface.zh-CN.md`](engine-surface.zh-CN.md)**。摘要：

| 组 | 端点数 | 公共路径 |
|---|---|---|
| sessions | 10 | `/openapi/v1/bots/{bot_id}/sessions…` —— 拥有者/协作者运维，含收藏 |
| engine | 4 | `/openapi/v1/bots/{bot_id}/engine/{status,capabilities,available,restart}` |
| models | 2 | `/openapi/v1/bots/{bot_id}/models`、`…/models/{model_id}` |
| nodes | 1 | `/openapi/v1/bots/{bot_id}/nodes` —— 只读节点清单 |
| approvals | 3 | `/openapi/v1/bots/{bot_id}/approvals/mode`（GET/PUT）、`…/modes` |
| connection | 1 | `/openapi/v1/bots/{bot_id}/connection` —— 完整 WS URL，取代 `get_device_connection` |

---

## 完成的定义（整个 `/openapi/v1` 工作）

1. **Track A：** 每一类数据（bots、resources、skills、mcp、routines）都带有
   `avernet_tenant` 并被守卫，Stage-1 的测试形态全绿。—— _6 个里完成 2 个（bots ✅、mcp ✅ PR #564）。_
2. 全程内部 API 保持不变（`to_dict()` 无泄漏；内部套件不作修改）。—— _仍然成立：#494
   时整个 `tests/community` 全绿（9171 通过，3 跳过）。_
3. **Track B：** 七个 `/openapi/v1` 类别的处理器均已实现且租户安全，各自带测试 + PR。
   —— _7 个里完成 2 个（bots ✅、mcp ✅）。_
4. F2 租户前导索引就位（强制策略）。—— _⬜_
5. 后台/定时任务已针对按租户正确性完成复查。—— _⬜_
6. `require_principal` / `resolve_avernet_tenant` 已接到真实验证器（认证工作线）——
   到此，第二个租户才能安全地持有真实数据，公共界面也才会停止一律返回 401。
   —— _✅ 两半均已合并（[#634](https://github.com/inclusionAI/Avernet/pull/634)、[#599](https://github.com/inclusionAI/Avernet/pull/599)），`user` 调用方已可往返。
   接纳**外部租户**如今是一个独立且需要刻意为之的步骤：`route_security` 必须接受其凭证，
   **并且**委托必须给这份凭证一个可用于作用域的终端用户（认证设计 §15）。_
7. **跨租户的外部身份问题已定案（[#556](https://github.com/inclusionAI/Avernet/issues/556)）** —— Passport、授权关系与 BCN 都带上
   租户维度，从而可以在公共路径上重新打开 BCN 同步。—— _⬜（2026-07-29 新增；它是开启
   多租户的前置闸口）。_
8. **Track C：** 六个 engine 运行时组（18 个端点）均已实现、按 owner 收敛且能力感知，
   并且 `…/connection` 返回 socket URL，使任何外部调用方都看不到 proxypass target
   或裸设备 token。—— _✅ 6 组全部完成（PR #630 为基线，后续增加 engine restart
   与 nodes）。_

---

## 横切的延后事项

- **F2 —— 租户前导索引（强制的公司策略）。** 带有租户列的表必须有租户前导索引。延后到专门的
  索引工作中；**多租户上线前必须完成**。做的时候：把 `avernet_tenant` 前置到支撑查询的复合
  索引上（`idx_owner` → `(avernet_tenant, owner_id)`、`idx_bot_id_entity_id`、
  `idx_entity`、搜索索引），采用**先建新、再删旧**（命名约定把索引名与其列绑定，因此先建后删，
  避免出现无索引的窗口）。低基数索引（`idx_status`、`idx_is_delete`）与唯一查找索引
  （`idx_binding_id`）保持不动。
- ~~**真实的调用方身份验证器。**~~ **两半均已完成** —— 见上文**认证接缝**一节。
  `caller_owner_id` 本来就接受带 `user_id` 的对象，这正是它能零改动落地的原因。网关
  [#599](https://github.com/inclusionAI/Avernet/pull/599) 已合并，线上形状也已通过往返
  验证，`user` 调用方端到端可用。
- **`app` / `access_key` 调用方的 owner 语义。** 仍未定，但现在是显式的：这类调用方在
  校验阶段即被**拒绝**（2026-08-02），而不是悄悄地没有作用域。要定它属于委托工作线
  （认证设计 §15）；只加一条 `route_security` 规则是不够的 —— 一个指不出人的凭证，
  依然无法按 owner 作用域。
- **后台/定时任务。** 现在都解析为默认租户（在全部数据都是 `teamclaw` 时是正确的）；在第二个
  租户持有真实数据之前需复查（skill_center / governance / dormant / 设备轮询器中的定时扫描、
  轮询器、同步循环）。
- **建议：** 加一个架构守卫/lint，标记 core 中新出现的裸 `threading.Thread` /
  `ThreadPoolExecutor`，这样未来的请求内 spawn 就不会悄悄丢失租户。

---

## Track A Stage 1 中踩过的坑（帮你省下往返）

- 把 `do_orm_execute` 读守卫注册在 **`Session` 类**上（可覆盖所有运行时，包括树外的公司 DB
  插件），而不是注册在某一个插件上。
- 在 `with_loader_criteria` 里用**直接表达式**，不要用 lambda —— lambda 形式会被缓存，
  从而钉死第一个租户（造成泄漏）。已验证。
- `before_insert` 在 `server_default` **之前**触发，因此未设置的插入在那里确实是 `None`，
  会被打上标记；抛错分支只在显式冲突的租户时触发。
- 任何新的跨模块导入之后都要跑 `tests/community/architecture/` —— 上下文边界守卫在 Stage 1
  就因未声明的 `utils.avernet_tenant` 导入**两次**让 CI 失败（要在模块的 README 里声明）。
- `uv sync` 需要 `--default-index https://pypi.org/simple`（沙箱里屏蔽了固定的 aliyun
  镜像）。本地 pre-push 钩子在这里跑不了 singlebox —— 用 `--no-verify` 推送并依赖远端 CI。
  **`--no-verify` 对 force-push 同样适用**（普通 `git push` 会运行约 10 分钟的钩子并超时）。
- 执行会 `cd` 到仓库根目录的 `git` 命令后，cwd 会漂移到仓库根；跑 `uv run` 前先
  `cd apps/backend`。

## Track B bots 中踩过的坑（PR #494）

- **信封会从你没看的地方漏出去。** 处理器级别的装饰器只覆盖处理器*内部*的失败。未知路径
  （404）、方法不对（405）、请求体校验失败（422）都在路由跑起来*之前*就抛出了，此前它们
  返回的是 `{"detail": ...}` —— 而这恰恰是新接入方最先撞上的三件事。已在 `app.py` 里按
  路径限定于 `/openapi/v1` 一次性解决，不要再重复解决。
- **基类必须映射在最后。** `ENVELOPE_ERRORS` 按插入顺序在第一个 `isinstance` 命中时返回，
  因此列在基类*之后*的具体子类永远轮不到。
- **不在你类别继承体系里的错误照样会逃逸。** engine-config 的几个失败是平级的
  `RuntimeError` 兄弟类，不是 `BotServiceError` 的子类 —— 每一条有据可查的传播路径都得单独
  加一条映射。请 grep 你的服务实际会抛什么，不要假设一个基类就都覆盖了。
- **绝不要转发异常自带的实体头**（`Content-Length`/`Content-Type`）—— 它们描述的是被丢弃的
  那个响应体。但协议头要转发（405 的 `Allow`、401 的 `WWW-Authenticate`）。
- **`extra="forbid"` 是表达"不可变"的方式。** 没有它，bot 更新里的 `engine` 会被悄悄丢掉，
  而调用方以为改成功了。
- **凡是内部界面也在做的事，抽出来，别复制。** 创建/Passport 编排如果有两份拷贝，一个版本
  之内就会漂移。抽取必须是行为保持的 —— 用"内部测试套件不作修改"来证明这一点。
- **即便是行为保持的抽取，也会照出内部的既有 bug。** 有四个内部 `/api/bots` 的缺陷，是把
  逻辑从路由里读出来之后才看见的（见 bots 表下方的说明）。要预期到这一点，并明确决定要不要
  在同一个 PR 里修。
- 一个"只是接线"的 PR 走了十六轮自动评审。请为评审轮次留出预算；那些在接线 PR 里无法定案的
  问题，应当立成 issue（#556 / #559 / #560），而不是绕着它们打补丁。

---

## Changelog（变更记录）（每次挪动看板时追加一条带日期的记录）

- **2026-10-22** —— **acli：引擎缺少端点时返回 `409 engine_outdated`。** 安装、卸载、
  取消或列表请求收到的 `404`（不只是 FastAPI 原生的）现在都返回 `409`，`data.code: engine_outdated`，
  不再是 `502`「无法连接引擎」；添加或删除操作立即结束，不再重试最长 40 分钟。轮询引擎已接受的
  操作时收到的 `404` 仍会重试。
- **2026-10-21** —— **acli CLI 操作化。** 添加、删除与新增的安装/卸载取消都是由 backend 任务执行的操作：
  可选 `async`，同步最多等 30 秒后返回 `202`，用 `GET …/cli-operations[/{operation_id}]` 查询；同一运行时同时只有
  一个添加/删除（进行中再提交返回 `409` 并带正在进行的操作）。`stage` 指定服务型 bot 的 draft/verify/online 运行时；
  列表读取运行时容器；安装前先授权，且从不撤销授权。
- **2026-10-15** —— **Bot 的 acli CLI。** 新增 `GET`/`POST /openapi/v1/bots/{bot_id}/clis`、
  `GET /openapi/v1/bots/market/clis` 与 `DELETE …/clis/{cli_code}`：搜索 acli 市场、添加（先安装后授权）与删除
  （先撤销后卸载）bot 的工具，均为全部成功或全部不变，回滚失败时返回具体状态。AgentPass 仍是唯一记录，
  acli 市场是唯一目录。
- **2026-08-27** —— **Owner 级定时任务聚合列表。** 新增
  `GET /openapi/v1/bots/routines/all`：按认证用户聚合其名下（含协作参与）所有 Bot
  的定时任务，全部运行态（draft/verify/online）平铺，同一配置跨运行态可多行并以
  `runtime_stage` 区分；`Routine` 纯加法扩展可选字段
  `bot_name`/`owner_id`/`runtime_stage`（per-bot 列表同享 `bot_name` 回填）。
  机器调用者按 `USER_GATED` 接纳（同 `/bots/ceiling`：须持有该用户至少一个实时
  delegation，否则 404 掩蔽）；服务层复用 `list_all_crons` 的 fan-out/去重/部分失败
  容忍，`failed_targets` 不出公开面。地址为字面量 `all`，挂载先于 legacy
  `/{routine_id}` shim 以免被通配捕获。Gateway `bots.openapi.json` 已重新生成，需
  同步独立维护的 OCB/Sofapy 副本；转发与鉴权由既有宽泛 `/openapi/v1/bots/**` 规则
  覆盖。
- **2026-08-20** —— **新增认证 Bot Catalog 查询。** 提供
  `GET /openapi/v1/bots/catalog/search` 与 `/discover`；User 和 App 身份读取
  相同的公开白名单投影，不再接受 `user_id` 或返回用户 `friendship`。
  `/search` 通过租户范围的 `(bot_id, entity_id)` BCS 元信息端口做内连接；当前端口未配置，固定返回
  `502000 / Catalog service unavailable`，不会降级为 Backend-only 结果。

- **2026-08-19** —— **新增 Bot 归属空间变更能力。** 新增
  `PUT /openapi/v1/bots/{bot_id}/space`：显式传 `user_id` 和数值型目标
  `space_id`；校验 Bot owner、目标空间成员关系，应用按
  `GRANT_CHECKED_OWN_BOT` 判权；拒绝桌面 Bot 迁入 TEAM Space；重复设置返回
  `changed=false`；持久化按 tenant/owner 限定且错误不会被吞掉。生产 Bot Inventory 已通过
  成员校验的 Spaces Service API adapter 消费数值型 PERSONAL/TEAM Space。该接口仍只是窄范围
  归属更新；协作者调整与回滚语义归待建设的 B 线 migration workflow。

- **2026-08-19** —— **Bot 工坊 Channels 以完整公共 API 形式恢复。** 在
  `/openapi/v1/bots/{bot_id}/channels` 下新增 6 个 Bot-first 的 draft 钉钉渠道操作；显式
  `user_id`、可选共享 Bot `owner_id`、应用按 `GRANT_CHECKED_ADDRESSED_BOT` 判权，读取允许
  可操作协作者，写入要求 ADMIN，并保留协作 Bot 的编辑锁约束（未由调用方持锁时返回 423）。
  机密仅写入；运行时同步失败统一映射为 502。Track A 为 `ac_channel_config` 增加
  `avernet_tenant` 守卫和 tenant 前导索引，并以 4 个隔离测试覆盖。
  阶段 3 DDL 必须先于代码部署。下方保留 2026-08-03 的删除记录，因为它解释了为何当时应删除
  已发布但只会返回 500 的旧桩。

- **2026-08-19** —— **Bot 工作台应用准入按操作形状收敛。** `/bots/all` 与
  `/bots/local` 改为 `GRANT_FILTERED`，只把授权给调用应用、且由委托用户拥有的 Bot
  交给 Service，并在分页前完成过滤；本地设备与目录读取改为 `USER_GATED`，要求调用
  应用持有该用户至少一个实时 delegation；本地 Bot 详情、重启、删除和打开目录改为
  `GRANT_CHECKED_OWN_BOT`。本地创建和创建授权轮询仍为 human-only，因为请求发生时没有
  既存 Bot 可供 grant 覆盖。Gateway 仅为这两个创建事务保留 user-required 覆盖，其余路径
  允许应用身份到达 Backend 后接受实时 grant 校验。

- **2026-08-18** —— **data-init 触发/状态契约闭环。** 公开触发接口现在在 HTTP
  边界读取 `IAM_TOKEN` Cookie，并传入 typed `DataInitServiceProtocol`；Service 只在本次
  初始化确实需要执行时暂存凭证。新增 `GET /openapi/v1/bots/{bot_id}/data-init`，供前端
  轮询受控公开状态（`not_started`、`pending_init`、`in_progress`、`completed`、`failed`），
  不暴露 Bot `ext`、凭证或下游同步细节。Gateway `bots.openapi.json` 已重新生成；独立
  OCB/Sofapy 副本及真实 IAM/Engine/下游 E2E 仍属于部署验证项。

- **2026-08-17** —— **TC Bot 工作台与本地工作流。** 新增聚合的 `/bots/all`
  清单、个人本地设备/创建/读取/重启/删除/打开目录工作流、休眠 Bot 激活、冷启动数据初始化，
  以及 engine 进程级重启。该日初始版本把 local 与聚合清单保持 human-only；此结论已由
  2026-08-19 的按操作形状准入规则取代。engine restart 只发布 bot-first
  地址，因为此前没有可供退役的公共路径。本次生成的 Gateway `bots.openapi.json` 是该公共面的
  发布产物，必须原样同步到独立 OCB Gateway。

- **2026-08-18** —— 将旧 `/api/v1/token/iam` 的 IAM Token 返回和按需 Caller
  身份准备能力合并迁移为 `POST /openapi/v1/bots/{bot_id}/iam-token`。前端只传
  Bot 与运行时上下文，Backend 判断是否需要 Caller Exchange；该操作要求 Gateway
  用户身份并复核 `user_id`，应用单独调用按 `REFUSED` 拒绝。响应统一使用 Envelope，
  敏感响应由统一中间件禁止缓存；实际发布前仍需同步 OCB Gateway SOFA 配置。

- **2026-08-15** —— **Agent 在前的寻址。** 每个带 Agent 作用域的操作都迁到
  `/openapi/v1/bots/{bot_id}/<component>/…`，推翻了 2026-08-03 的组件在前规则。原先九个
  在查询串里取 `bot_id`、一个在请求体里取的操作，现在都从路径上取 —— 它们的地址上本来就
  有位置可放，让客户端填两遍的重复字段就此消失。同时带上两处契约修正：`skills` 的 owner
  定位参数改为与整个面一致的 `owner_id`，`PUT …/approvals/mode` 不再接收它从未读取过的
  `session_key`。`TODO(#960)` 随之从七个操作收窄到四个，而非关闭：Agent 在路径上之后，
  `require_granted_bot` 为除四个 `{skill_id}` skills 操作之外的每一个操作检查授权；
  那四个的 Bot owner 只有读到技能记录后才知道，因此仍在各自 handler 里检查
  （`admission.SKILL_SCOPED_OPERATIONS`）。带 Agent 作用域的组件名离开了 `{bot_id}` 那
  一段，因此旧地址删除后保留名清单从十五个降到六个。**没有删除任何东西** —— 此前的四十
  一个地址全部照常应答，形态不变，标记为 `deprecated` 并带 `Deprecation`/`Sunset` 响应
  头；窗口至 **2027-08-15**，实际删除由流量决定。参见上文**待退役地址**与
  `specs/2026-08-15-openapi-v1-bot-first-addressing`。

- **2026-08-09** —— **engine-runtime 各组开始服务共享 Bot 与已发布阶段。** 运维者规则
  取代了共享 Bot 一律拒绝：Bot 的拥有者与 member 级及以上协作者可以操作它 —— 包括公开
  的 personal bot、带协作者的 Bot、以及 service bot 的 verify/online 运行态 —— 通过两个
  可选 query 参数（`owner_id` 默认为调用者；`stage` 默认为 `draft`），默认值保证此前的
  每个请求逐字节不变。非运维者得到与 Bot 不存在时一致的应答；死阶段返回 `409`
  `"No live runtime at the requested stage"`；501 现在只表示「不服务该 Bot 类型」。
  relay 的 `draft_device` 改为必填无默认的 `stage`，阶段→binding 规则唯一存放于
  `core/engine_runtime/stage.py`（与 connection 服务共用，并与 cron 的保留 verify 规则
  一致），`sharing.py` / `BotFacts.is_shared` 退役。详见上文 **操作共享 Bot 与已发布
  阶段** 与 `specs/2026-08-09-openapi-v1-access-expansion/`。看板已挪动：sessions 行
  备注。后续工作已建 issue #906–#911。

- **2026-08-09（追记，记录 2026-08-07 合入的 PR #880）** —— **草稿 service bot 曾在整个
  公共面被服务、且始终指向 draft 设备。** 该变更落地时没有 spec 目录也没有变更记录；
  在此补记以保全文档历史。它把 Track C 门禁从「仅私有 personal bot」放宽到「未共享
  personal bot + service bot 未共享的发布前草稿」，所有被门禁的转发固定
  `draft_device=True` —— 也就是上一条 2026-08-09 访问扩展所取代的状态。其 docstring 中
  `publish_bot_id + "pub" + version` 的命名方案说法与事实不符（代码写入的是
  `publish_bot_id = bot_id`；draft 与已发布运行态的真正分界是 binding 的存放位置 ——
  `ac_bots.binding_id` 与 `ac_bot_publish.ext.binding.{verify,online}`），已由访问扩展
  修正。

- **2026-08-09** —— **新增 `loadtest` 组件，也是本面上第一个 WebSocket。** 两个刻意
  什么都不做的端点 —— `GET …/loadtest/hello` 返回常量，`WEBSOCKET …/loadtest/ws/echo`
  原样回送 —— 让压测能够测出公共链路本身的开销，而不把服务调用混进这个数字。两者都和其它
  端点一样要求 `require_principal`；都不按用户维度收敛，因此 HTTP 那个与另外四个没有用户
  维度的操作归为一类。为了让同一个依赖服务于两个平面，`require_principal` 与
  `resolve_caller` 的入参从 `Request` 放宽为 `HTTPConnection`，没有已验证调用方的握手以
  关闭码 `1008` 拒绝，而不是用它根本无法承载的 `401` envelope —— **HTTP 行为没有变化**。
  由于 WebSocket 不会出现在任何生成产物中，socket 的完整契约写在上文 **各组件端点** 一节
  里而非通过文档发布；网关经仅 socket 平面的 `bots-loadtest-ws` domain 提供该地址，
  socket 平面上的租户与访问日志缺口也一并记录在那里。

- **2026-08-09** —— **公共面现在显式指定终端用户。** 65 个操作中的 56 个改为接受必填的
  `user_id` query 参数，不再从已验证 principal 推导 owner；指定其他用户返回 `403`。四个
  没有用户维度的操作（`check-name`、三个 MCP 目录读）不带该参数，Bot Logs 保持不变 ——
  它自己的 `user_id` 是相反的含义。`bot_id` 没有挪动。谁可以调用什么完全没有改变：这是
  为「App 代表用户调用」准备契约，而不是放行它。详见上文 **显式指定终端用户** 与
  `specs/2026-08-08-openapi-v1-explicit-user-id/`。

- **2026-08-04** —— **Skills Track B integration/release gate 的实现与 CI 已完成，但不等于
  release complete。** Served OpenAPI 现锁定为恰好六个 Bot-owned Local Skill 操作；旧的
  `{bot_id}/skills` install/uninstall stub 已移除。组装真实 guard 测试证明另一租户不能 list、
  detail、upload/replace、activate、deactivate 或 delete 目标租户的 Local Skill。#725 的
  owner 加 authorized collaborator 的预发生命周期仍为 **PRE-PROD PENDING**。可执行验收、验证与回滚清单在
  `skills-track-b-preprod-acceptance.md`。

- **2026-07-27** —— 交接 README 创建。Track A Stage 1（bots + 可复用机制）已完成，位于
  **PR #456**，等待审批。Track B 尚未开始。
- **2026-07-27** —— 按**纵向切片**完成分工（无跨人阻塞）：**totalfrank** = bots、
  mcp；**lucas-xzp** = resources、skills、routines、identity。排序问题已定 → 按类别纵向切片。
  新增**各组件端点清单**（来自路由桩 + PR #363），并标注 `/openapi/v1/bots/...` 与顶层路径的
  分歧、以及两个提议的 ★ skills 端点。
- **2026-07-27** —— 新增**优先级分层**：P1 = bots、mcp、resources、routines；P2 =
  channels、identity；P3 = skills。**skills 改为共担**（totalfrank + lucas-xzp，包含它的
  Track A 阶段与端点），因为它是最复杂的类别。两个状态看板都加了优先级列；各组件标题也标注了
  层级。
- **2026-07-27** —— skills 端点从两张表（桩里 5 个 + 提议 2 个）合并为**一张带"状态"列的
  7 行表**，这样一眼就能看出是 7 个端点，而不是看起来像 2 个。
- **2026-07-27** —— **Track A Stage 1 已合并（PR #456）。** bots 带上了
  `avernet_tenant`；可复用机制（租户载体、守卫、中间件、`resolve_avernet_tenant` 接缝）
  已在 `dev` 上。bots 的共同闸口就此解除。
- **2026-07-28** —— **Track A 阶段 2（ac_resource）DONE**（lucas-xzp，分支 `rongzhi_0727`，pending rebase/push）。把 PR #456 的 BotModel guard 工厂化到 `(BotModel, ResourceModel)`：单 Session read listener 链式 `with_loader_criteria`（直接表达式非 lambda）+ per-mapper `before_insert`。红→绿：resource tenant isolation/guard 以及 routines/identity 间接隔离测试。`to_dict()` 不暴露 tenant。**DDL（ac_resource ADD COLUMN）已由 lucas-xzp 在平台提交工单，部署前须先落地；`ac_bot_publish` 经核实本期 openapi_v1 handler 不读，留待 service_bot owner 或后续 verify/online 阶段。** 阶段 6（例程）保持 ⬜ TODO——无表，靠 ac_bots 间接隔离已由 Session 0 覆盖，真 DONE 留给 Track B routines handler 接通时。
- **2026-07-29** —— **Track B bots 已合并（PR #494）—— 第一个落地的公共类别。**
  13 个 `/openapi/v1/bots` 端点全部接到内部服务，通过 `caller_owner_id` 做 owner 限定，
  并由 Track A 守卫做租户限定（别的租户的 `{bot_id}` → 被掩盖的 404，且是针对真实守卫
  验证过的）。同时沉淀了其余六个类别可复用的 **Track B 共享基建**（`responses.py`、
  `contracts.py`/`ERROR_RESPONSES`、`principal.py`、`clusters.py` 的 ACRA/ANDC、
  `errors.py`），并在 `app.py` 里从结构上封死了信封逃逸。抽出了
  `core/bot_management/create_flow.py` 与 `readiness.py`，让两套界面共用一份实现。
  新增架构门禁 `test_service_api_conformance.py`。全量测试 9171 通过 / 3 跳过。
  看板更新：Track A 阶段 1 → 已合并，Track B bots → 已完成；新增 **Track B 基建 +
  操作手册**一节以及 Track B 的踩坑记录。
- **2026-07-29** —— 从 #494 的评审中沉淀出三条需要继承的决策，并加入横切看板：
  **[#556](https://github.com/inclusionAI/Avernet/issues/556)** 跨租户的 Agent 身份撞车（**开启多租户的前置闸口**，现已列为 DoD 第 7 条）、
  **[#559](https://github.com/inclusionAI/Avernet/issues/559)** 异步创建出的 bot 可能不是被授权的那个、
  **[#560](https://github.com/inclusionAI/Avernet/issues/560)** 外部身份写入失败被吞掉。三者都是 `dev` 上的既有问题。
  同时把**"认证落地前一律返回 401"**这一状态写到了文档开头 —— 公共界面虽已实现，但尚不可
  被真正调用。
- **2026-07-29** —— **Track A 阶段 5（MCP 配置）完成 —— PR #564。** 隔离了两张表：
  `ac_user_mcp_config` 与 `ac_bot_mcp_call_config`。Track B 的 `mcp` 已解除阻塞。
  在照搬这个阶段之前，有四点值得先了解：
  1. 阶段 1 的守卫现在是**与模型解耦**的 —— 即 `utils/avernet_tenant_guard`
     配合 `register_avernet_tenant_guard(Model)`。后续阶段只需注册，不必重新实现。
     `plugin_api/models.py` 中已不再保留守卫的实现体。
  2. **先检查你的表上有没有包含被隔离维度的唯一键。** `ac_user_mcp_config` 上原本是
     `UNIQUE (user_id, server_code, env)`，这会导致"两个租户、同一个用户工号"在**写入**
     时报重复键错误 —— 哪怕读取侧的隔离完全正确。`ac_bots` 没有唯一键，所以阶段 1
     从未遇到这个问题。该键必须以 `avernet_tenant` 打头。
  3. 它的**上线时间点与加列不同**：加列必须赶在代码发布之前，而换键只需赶在第二个租户
     写入之前。两者都记录在上文新增的"带外执行的库表变更"一节中。
  4. **先摸清范围，再动手隔离。** 六个 `mcp` 端点里有四个其实是走 HTTP 调 MCP Center，
     根本没有本地表；而配置写入链路确实会碰到的 `ac_entity_device_binding` 则不需要任何
     改动 —— 因为那条查询是 JOIN 到 `ac_bots` 上的，而 `with_loader_criteria` 对 JOIN
     子句同样生效。这是实测确认的，不是推断。
- **2026-07-29** —— **渠道降级（并非取消）**，Track A 阶段 3 与 Track B 端点均已搁置，
  范围保持不变。
- **2026-07-30** —— **Track B mcp 合并（PR #610）—— 第二个落地的公共类别（7 个里 2 个）。**
  6 个 `/openapi/v1/bots/mcp` 端点全部接到内部 MCP 服务，经由一套从内部 `/api/mcp` 路由
  **抽取出来的共享 `core/mcp/` 流程**（`presentation.py` 里的掩码 / `extInfo` 剥除 /
  网络类型白名单；`config_flow.py` 里的 写入→下发→回滚 与 读取；`errors.py` 里的类型化
  领域错误），使两套界面回答一致。内部路由现在调用这套流程 —— 由
  `test_mcp_config_internal_unchanged.py` + `test_mcp.py` **保持不修改**通过来证明行为保持。
  公共处理器用 `caller_owner_id` 做 owner 作用域，由 Stage 5 守卫做租户作用域（跨租户配置
  不可见且不可覆写，已通过流程针对真实守卫验证）。决策：路径保持嵌套（**为 mcp 定案了路径
  分歧**）、去掉 `sync_mode`（`extra="forbid"` → 422）、下发失败回滚 → 502、严格枚举
  `endpoint_env`/`transport_protocol`（无 `DEV`）。**保留 fail-open** 的权限行为（市场异常时；
  仅供参考的端点），已用测试钉住。看板已挪动：Track B mcp → 完成；"参考样板"清单现在把这里
  列为第二个样板，专门示范*抽取共享逻辑*的模式。
- **2026-07-30** —— **网关 principal 校验落地（后端这一半）。** PR #456 埋下的两处接缝
  变成了真的：`require_principal` 校验网关签发的 `X-Avernet-Principal`（HS256、
  `aud=backend`、`principals[]`），`resolve_avernet_tenant` 从中读出租户 —— **没有改动
  任何 handler、路由或中间件**，这正是当初留这两处接缝的目的。新增
  `core/gateway_principal/`（我们自己的 DTO + 验证器，不 import 网关类型）与
  `utils/gateway_principal_config.py`（环境变量，**没有 dev 兜底密钥** —— 未设置即 401）。
  是对着网关 PR [#599](https://github.com/inclusionAI/Avernet/pull/599) 的契约写的，
  没有等它合并 —— 因为 #599 明确把组件侧验证器留给我们。刻意加的守卫：线上传来的租户是
  `teamclaw` 一律拒绝、身份集合租户不一致一律拒绝、转发过来的密钥不做投影、"没带凭据"与
  "凭据非法"的 401 逐字节一致。一处必要的连带修复：查表逻辑挪进
  `responses.py::mapped_error_response`，应用 catch-all 改为查同一张表 —— 因为接缝是在
  *依赖*里抛错的，不改的话未认证的公共请求会返回 500 而不是 401。看板已挪动：横切的验证器
  行与 DoD 第 6 项 → 后端这一半完成。**上游仍有闸口**：#599 合并，以及
  `route_security.yaml` 允许本界面真实的调用方；另外 `app` / `access_key` 调用方在有人
  就"它们归属于谁"定案之前一律 401。SDD：
  `apps/backend/specs/2026-07-30-gateway-principal-verifier/`。
- **2026-08-19** —— **新增只读 Node OpenAPI。** 当前前端与 Engine 只支持
  `GET /api/nodes`，所以公共 API 只增加
  `GET /openapi/v1/bots/{bot_id}/nodes`，沿用其他运行时组的 owner/editor、Bot grant 与
  stage 门禁。它转发 `status`、`platform`、`limit`、`offset`，只发布稳定节点字段，
  不虚构 register/unregister/status-write 操作。
- **2026-07-30** —— **Track C 已实现（PR #630）** —— 五个组共 16 个 engine 运行时
  端点，外加 `core/engine_runtime/`（relay 与 connection service）及其 Service API
  Protocol。动这条主线或参考它之前，有七点值得知道：
  1. **Track C 不改动自己前缀之外的任何契约。** 曾经加过 `Envelope.warning` 又移除：
     两个 OSS 引擎里，本面唯一能触达的 *limited* 能力只有 `claude_code` 的
     `SESSION_CREATE`，而那条说明讲的是 session key 如何建立，并非结果不完整 ——
     该字段会在 16 个端点里的 15 个、以及其余六个类别上永远为空。`501`/`504`
     放进按组的字典，也是同一个道理。
  2. **engine 自己的文案永远不会到达调用方。** 能力说明与 `limited`/`fallback` 的
     解释是内部工程文案且不总是英文；只发布能力**名字**。字段描述与 docstring 会被
     原样发布进 OpenAPI 文档，所以理由要写在 `#` 注释里 —— 现已有测试在发布文本里
     出现内部标记时让构建失败。
  3. **sessions 组只服务 `personal` bot。** engine 在会话列表上接受 `user_id`、
     记日志、然后**丢弃**它，因此设备会返回它持有的全部会话。在 `service` bot 上
     那就是所有 caller 的。门禁在转发**之前**判定，不是事后过滤。
  4. **`GET /api/engine/status` 是唯一没有信封的 engine 路由** —— 它原样返回
     `EngineManager.status()`。把它当作有信封处理，会让每一次对健康设备的调用都失败。
  5. **engine 的任何 404 都是"资源不存在"，不是"能力缺失"。** 传输层对未知
     session id、未知 model id 抛的是同一个 not-found 错误；映射成 501 会告诉调用方
     它的 bot 失去了 sessions 能力。
  6. **隔离是"别把它弄丢"，不是"把它建起来"。** 没有表、没有 DDL、没有 Track A
     阶段 —— 但守卫看不见设备调用，所以隔离测试在全部 16 条路由上断言的是
     **传输层从未被调用**，而不只是返回了 404。
  7. **singlebox E2E 流阻塞在认证工作线上**，不在本模块 —— 所有 `/openapi/v1`
     路由都返回 401，流只能断言 401。在网关校验器落地之前，`engine_runtime`
     继续留在 `SINGLEBOX_E2E_EXEMPT` 里。
- **2026-07-30** —— **新增 Track C —— 公共 API 现在也包装 engine。** 此前前端从
  `get_device_connection` 拿到连接，再经 `/proxypass/{target}` 自己去调 Bot 的
  engine adapter；那次移交会对外发布 proxypass 拓扑和裸设备 token，并且让
  engine —— 一个从未被设计成公共契约的东西 —— 成为集成方直接编程的对象。Track C
  改为把 engine 面向客户端的 HTTP 包装到 `/openapi/v1/bots/{bot_id}/…` 之下。
  有五点值得知道：
  1. **是 16 个端点，不是 89 个。** engine 在 25 个 router 中提供 89 条 HTTP 路由
     + 6 个 WS。范围规则只包装前端*直连*的那些（sessions 7、engine 3、models 2、
     approvals 3），外加一个新增的 `…/connection`。经由后端的 engine 路由仍归
     已经在其之上的后端契约；**nodes 已移除** —— 前端确实 proxypass 了它，按规则
     本应包装，但产品并不需要在公共面上暴露节点清单。
  2. **`/api/cron` 早就是这个形状了。** 后端 `/api/cron` → `CronRelayService` →
     `DeviceAdapterTransport` → engine 一直在生产上跑，而 `routines` 的桩已经
     import 了 `CronRelayServiceProtocol`。Track C 是把既有形状一般化，不是发明
     一个新的。
  3. **没有 Track A 阶段，没有 DDL** —— 这是第一条在构造上就成立（而非碰巧成立）
     的主线。已在开头加了提示，免得有人去找一个不存在的阶段。
  4. **WebSocket 不包装。** `…/connection` 交还一条可直接使用的 `wss://` URL，
     凭据就在 URL 里，socket 由调用方自己持有。不做 `POST /chat`，也不转发
     engine 的帧格式。
  5. **两处排除是契约决策，不是偷懒。** 包装 `engine/switch` 会成为绕过 #494
     `engine` 不可变裁定的后门；包装 `engine/restart` 会让同一个 bot 有两个重启动词。

  完整清单、逐端点映射，以及每一条未包装 engine 路由的裁定：
  **[`engine-surface.zh-CN.md`](engine-surface.zh-CN.md)**。看板变动：新增 Track C
  小节（6 组完成 0 组），新增 DoD 第 8 条。**负责人仍未分配。**
- **2026-08-02** —— **身份接纳定案：仅 `user`。** `verify_principal_token` 现在会拒绝
  任何不指向终端用户的身份集合，因此 `bot` / `app` / `access_key` 调用方是**按设计**
  返回 `401`，而不是因为 `caller_owner_id` 拿到空 owner 才抛错。四点值得知道：
  1. **拒绝之所以挪位置，是因为原来的位置可以被绕过。** 来自 `caller_owner_id` 的 401
     只覆盖会调用它的 handler —— 而 `resources/router.py` 里有四个不调用
     （`list_resources`、`create_resource`、`get_resource`、`update_resource`），它们按
     调用方自带的 `bot_id` 作用域。无法作用域的调用方能进到这些 handler 并拿到数据。把
     拒绝放到校验阶段，这条规则对所有路由都成立，包括还没写的。**每个 handler 都得记住
     的不变量，不是不变量。**
  2. **`bot` 失去了 owner 兜底。** `VerifiedCaller.user_id` 不再回退到 `bot.owner_id`。
     它原本不可达（没有任何 `route_security` 规则要求或接受 `bot`），但那是一份没人决定
     过的常设授权 —— 让 bot 在整个公共契约上以其 owner 的身份行事。要做面向 bot 的界面，
     应当刻意重新加回来。
  3. **user **加上**其他身份依然被接受。** 网关会转发它解析出的整个集合，因此声明
     `user: required, app: optional` 的路由会产生两个 principal。规则是"必须含 user"，
     不是"不能含别的" —— 后者会拒掉网关认为合法的请求。
  4. **认证现在挂在 `build_public_router()`**，与 `ERROR_RESPONSES` 并列，因此以后新增
     的路由**在构造上**无法遗漏，而不是靠 `test_public_routes_require_principal` 事后
     抓到。行为零变化 —— 每个路由本就声明了 `PrincipalDep`，且 FastAPI 会缓存依赖，
     每请求只解析一次。

  本次同时更正了看板：网关 [#599](https://github.com/inclusionAI/Avernet/pull/599)
  **已合并**（此前有三处仍记为未合并）；principal 线上契约已通过把真实网关签名器接进
  真实后端验证器做往返验证 —— 形状一致、转发来的机密不外投、`aud`/`iss` 不符即拒。
  **新记为待办：** 没有任何跨仓测试钉住这份契约，任一侧改字段名都会让两边测试保持绿色
  而线上全 401。整套测试 10204 通过 / 3 跳过。SDD：
  `apps/backend/specs/2026-08-02-public-api-user-only-principal/`。

- **2026-08-19 —— Bot Editors 协作者 CRUD。** 公共面新增
  `GET/POST /openapi/v1/bots/{bot_id}/editors`、
  `PATCH/DELETE /openapi/v1/bots/{bot_id}/editors/{editor_id}` 与
  `DELETE /openapi/v1/bots/{bot_id}/editors/me`。五个操作都允许持有目标 Bot 有效 grant
  的 App 调用；App 以委托用户的实时权限执行，并在每次请求重新判定。当前调用人仍通过
  必填的 `user_id` query 参数表达，新增目标成员则在 body 中使用 `editor_user_id`。角色收紧为
  `admin | member` 闭集。读取需要 Member 权限，增删改需要 Owner/Admin；非 Owner 的
  Admin 要退出时必须调用 `/me`，不能通过管理删除接口删掉自己。所有带 `{editor_id}`
  的写操作都会在执行前把记录重新绑定到被寻址 Bot 的主键、Bot id、Owner 和环境，任一
  不符都返回与不存在完全相同的固定 404。Bot 关联 Team Space 时，新增或调整角色前要求
  目标用户仍是该 Space 的有效成员；无法解析的 Space 引用按 fail-closed 拒绝。Owner
  不存放在 editor 表中，因此当前契约有意允许零个或多个协作者 Admin，也不把成员变更
  绑定到草稿 edit lock。

- **2026-08-19 —— Bot 工坊接入 Spaces 正式契约。** Bot 创建、本地 Bot 工作流以及
  `GET /openapi/v1/bots/all` 的 `space_id` / `X-Space-Id` 统一改为 Space 数值主键，
  `space_code` 继续作为独立且稳定的外部编码。工坊卡片与 Spaces API 对齐，返回
  `space_id`、`space_code`、`space_name`、`space_type`，替换临时的字符串
  `space_id`、`name`、`kind` 结构。这是一次协调后的 breaking 契约修正，Gateway
  产物通过兼容性闸门并显式使用 `--allow-breaking` 发布。Team Space 工坊会展示该
  Space 下所有受支持的云端 Bot，不再按 Bot Owner 过滤；Space 成员关系只决定可见性，
  实际操作仍由 Bot Owner/Editor 决定。Team Editor 必须保持有效 Space 成员身份，
  Personal Space 允许 Editor，Bot Owner 离开 Team Space 后仍保留其 Bot 权限。

- **2026-08-19 —— 副屏配置 CRUD。** 新增
  `GET/POST /openapi/v1/bots/{bot_id}/render-screens` 与
  `PATCH/DELETE /openapi/v1/bots/{bot_id}/render-screens/{render_screen_id}`。
  GET 返回副屏渲染所需的“组件库名称 → UMD CDN URL”非敏感映射：已认证真人可读取
  显式寻址的 Bot，不要求 Editor；App 只有在该 Bot 存在有效 grant 时才能调用。写操作
  要求委托用户的实时有效 Editor 权限达到 `MEMBER+`，Team Editor 会同步
  复核当前 Space 成员身份。所有公开 `render_screen_id` 在修改或删除前都会重新绑定到
  当前 Bot id、Owner 和环境，任一不符均返回与不存在相同的固定 404。请求 body 为严格
  模型，CDN 地址只接受 HTTP(S) URL。
- **2026-08-03** —— **`/openapi/v1/bots` 路径规范化 + 删除 channels。**
  每个组件的路由现在都位于 `/openapi/v1/bots/<component>/…` 之下，`{bot_id}` 作为组件
  **之内**的第一段 —— 见新增的**寻址规则**一节，新增组件前应先读它。此前并存三种形态，而
  其中只有一种是原本设计的那种：`identity` 多带一段冗余的 `/bot/`；`connection`、
  `engine`、`approvals`、`sessions`、`models`、`skills` 把 `{bot_id}` 放在了自己的组件名
  之前 —— 这让那些路由文件无法自述地址，也让共享 base 之下再容纳第二个 owner 变得不可能
  （BCS 从另一侧撞上同一冲突，并以同样方式解决）。`skills` 另外获得一段字面的 `catalog`，
  否则它的两类资源都会去争 `/openapi/v1/bots/{bot_id}/skills/{…}`。`channels` 是删除而非搁置。
  当时已发布路径 41 条（此前 43 条）。handler、schema、状态码、鉴权规则与租户隔离规则均未改变
  —— 只改地址，且**不提供兼容别名**：该界面尚无可达的外部调用方，因此没有需要保留的契约。
  网关钉住的 `bots.openapi.json` 经真实兼容性闸门（`--allow-breaking`）重新生成；它自
  Track C 起就已过期，只有 32 条路径，而后端发布的是 43 条。新增测试
  `tests/…/openapi_v1/test_path_convention.py` 针对生成的文档断言该规则以及本文的保留名
  清单，使两者都在测试而非评审中失败。SDD：
  `apps/backend/specs/2026-08-03-openapi-v1-path-normalization/`。
- **2026-08-04** —— **Track B Skills 契约最终定为 6 个端点。** 删除独立的
  `/skills/active` 路由，改用列表的可选 `active` 过滤条件。同时定案了 Bot 范围的
  原始 ZIP 上传、同名替换、owner 与协作者语义、离线可读、变更操作的 Bot ready 闸口，
  以及运行时同步失败时的补偿。Skill Center 发布和租户级可复用 Skill 仍属于后续契约。


专家模板的独立目录、字面搜索、分类和详情合同见[专家模板发现 API](expert-market.zh-CN.md)。
