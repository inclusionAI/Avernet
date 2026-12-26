# 服务 Bot OpenAPI 契约

本文记录 Bot 工坊第一期服务 Bot 接口。路径遵循最新 dev 的 bot-first 规范，
统一前缀为 `/openapi/v1/bots`。

## 通用约定

- 所有接口均要求认证。
- `user_id`：必填 Query，表示实际操作人。
- `entity_id`：可选 Query，省略时为当前用户；访问协作 Bot 时传 Bot Owner。
- `owner_id`：已废弃，`entity_id` 的旧名字；仅在未传 `entity_id` 时读取，两者同时传且不一致时答 `422`。迁移完成后移除。
- 成功和失败统一使用 OpenAPI v1 Envelope。
- 常规生命周期动作按 `bot_id`、当前环境和目标状态选择最新可操作版本；进度、回滚和设备断点重试等精确版本接口显式使用 `publication_id`，并校验该发布单属于目标 Bot 和当前环境。
- 服务 Bot 直接创建和授权完成路径会在产生外部副作用前拒绝不支持服务化的引擎。

## 接口清单

| Method | URL | 用途 |
| --- | --- | --- |
| GET | `/all` | 统一 Bot 卡片列表；服务 Bot 最多展开两张版本卡片 |
| POST | `/{bot_id}/lifecycle/upgrade` | 将支持的云端个人 Bot 转为服务 Bot |
| GET | `/{bot_id}/lifecycle` | 查询最多两张可见生命周期卡片 |
| DELETE | `/{bot_id}/lifecycle` | 删除从未正式发布的初始草稿 Bot |
| GET | `/{bot_id}/lifecycle/approval` | 查询审批开关 |
| PUT | `/{bot_id}/lifecycle/approval` | Owner 修改审批开关 |
| POST | `/{bot_id}/lifecycle/advance` | 推进到预发或线上 |
| POST | `/{bot_id}/lifecycle/restart` | 重启预发或线上运行时 |
| POST | `/{bot_id}/lifecycle/cancel-staging` | 销毁预发并退回草稿 |
| POST | `/{bot_id}/lifecycle/offline` | 下线线上版本 |
| POST | `/{bot_id}/lifecycle/retry` | 重试最新失败发布 |
| POST | `/{bot_id}/lifecycle/{publication_id}/devices/retry-failed` | 在原工作流重试该版本的失败设备 |
| POST | `/{bot_id}/lifecycle/reset-to-draft` | 按 entity 和版本将失败发布退回草稿 |
| POST | `/{bot_id}/lifecycle/scale` | 按 Bot 白名单容量门禁对线上服务 Bot 进行扩缩容 |
| POST | `/{bot_id}/lifecycle/{publication_id}/upgrade` | 从运行中的服务发布创建下一个草稿版本 |
| GET | `/{bot_id}/lifecycle/{publication_id}/progress` | 查询该发布单的 BaaS 发布进度 |
| GET | `/{bot_id}/lifecycle/{publication_id}/can-rollback` | 查询该发布单是否可回滚 |
| POST | `/{bot_id}/lifecycle/{publication_id}/rollback` | 回滚到上一个正式版本并重新部署 |
| GET | `/{bot_id}/edit-lock` | 查询编辑锁 |
| POST | `/{bot_id}/edit-lock` | 获取编辑锁 |
| DELETE | `/{bot_id}/edit-lock` | 释放自己的编辑锁 |
| POST | `/{bot_id}/edit-lock/steal` | Bot Member 及以上抢占编辑锁 |
| POST | `/{bot_id}/build-ignore` | ADMIN 添加或删除下一次构建的发布排除规则 |

完整示例：

```text
GET /openapi/v1/bots/20260817_abcd1234/lifecycle?user_id=165137&entity_id=168944
```

## 构建发布排除规则

```http
POST /openapi/v1/bots/example-service/build-ignore?user_id=example-owner&entity_id=example-owner
Content-Type: application/json

{"operation":"add","path":"workflow/recovery/runtime.sqlite"}
```

删除时将 `operation` 改为 `remove`，不使用 `delete`。请求体只接受
`operation` 和 `path`；`bot_id` 在路径中，`user_id` 和可选 `entity_id`
沿通用 Query 约定传入。接口复用既有构建排除服务，要求 ADMIN 权限，
应用调用还需目标 Bot 的授权；不提供内部管理员绕过。

成功返回标准 Envelope，`data` 保留 `scope="build"`、`bot_id`、解析后的
稳定 `entity_id`、`engine_type`、`paths`、`revision`、`changed` 和
`request_id`。重复添加或删除不存在项返回 `changed=false`，不增加 revision。
该接口只更改下一次构建的保存规则，无 `stage`，不修改已有发布物或运行实例。

参数或额外 body 字段错误为 `422`；业务权限拒绝为 `403`，无法访问或解析的
Bot 保持既有 `404` 掩码。非法相对路径、必需构建路径、非服务 Bot、规则容量或
并发冲突为 `409`；意外存储错误为安全的 `500`，不会伪装成成功。

## 统一列表服务卡片

`GET /openapi/v1/bots/all` 中，个人/本地 Bot 仍各占一张卡；服务 Bot 按发布版本展开，
并增加以下字段：

```json
{
  "bot_id": "20260817_abcd1234",
  "card_id": "service:20260817_abcd1234:102",
  "kind": "service",
  "display_state": "service_prestable",
  "status": "prestable",
  "internal_status": "validating",
  "publication_id": 102,
  "publication_version": 3,
  "live_version": 2,
  "actions": ["view", "publish_online", "restart", "cancel_staging"]
}
```

规则：

1. 最多返回两个版本卡片，按版本号和发布记录 ID 倒序。
2. `upgraded` 不展示。
3. 多个 `released` 只保留最新一个参与排序。
4. publication 采用一次批量查询，不按服务 Bot 逐个查询。
5. 非服务 Bot 的 `publication_id/publication_version/live_version` 为 `null`，`card_id` 等于 `bot_id`。

## 生命周期查询

`GET /openapi/v1/bots/{bot_id}/lifecycle` 返回更完整的版本信息：

```json
{
  "code": 200000,
  "message": "OK",
  "data": {
    "bot_id": "20260817_abcd1234",
    "items": [
      {
        "bot_id": "20260817_abcd1234",
        "publication_id": 102,
        "card_id": "service:20260817_abcd1234:102",
        "version": 3,
        "status": "prestable",
        "internal_status": "validating",
        "live_version": 2,
        "deployment": null,
        "approval": null,
        "available_actions": ["publish_online", "restart_publish", "cancel_staging"],
        "created_at": "2026-08-17T12:00:00",
        "updated_at": "2026-08-17T12:10:00"
      }
    ]
  },
  "request_id": "trace-id"
}
```

稳定产品状态为 `draft/deploying/prestable/running/offline`。前端使用 `status` 和
`available_actions` 渲染，不根据 `internal_status` 自行推断动作。

统一列表的服务 Bot 展示态分别为 `service_draft/service_deploying/`
`service_prestable/service_online/service_offline`。旧值 `service_staging` 仅保留在
schema 中用于兼容，不再由新投影产生。

## 推进和重启请求

推进请求：

```http
POST /openapi/v1/bots/{bot_id}/lifecycle/advance?user_id=165137
Content-Type: application/json

{"stage":"prestable"}
```

`stage` 使用 `prestable` 或 `online`。为兼容已接入的旧客户端，后端仍接受
`staging`，并按 `prestable` 处理。重启使用同样的 stage 枚举：

```http
POST /openapi/v1/bots/{bot_id}/lifecycle/restart?user_id=165137
Content-Type: application/json

{"stage":"online"}
```

动作成功返回 HTTP 202：

```json
{
  "code": 202000,
  "message": "Accepted",
  "data": {
    "bot_id": "20260817_abcd1234",
    "publication_id": 102,
    "action": "publish_online",
    "accepted": true,
    "operation_status": "waiting_approval",
    "approval": {
      "required": true,
      "status": "PROCESSING",
      "approval_id": "approval-id",
      "approval_url": "https://example.invalid/approval"
    }
  },
  "request_id": "trace-id"
}
```

`pending` 表示已入队；`waiting_approval` 表示等待已有审批流处理。

## 审批与编辑锁

- Owner 可修改 `should_approval`。
- 开启审批后，非 Owner 的上线和下线需要审批。
- 草稿进入预发时，如果 Bot 存在协作者，操作者必须持有编辑锁。
- 编辑锁只适用于“存在协作者且存在可编辑草稿”的服务 Bot；其他状态返回
  `need_lock=false`，也不能创建或抢占新锁。
- Member 可获取、释放自己的锁并抢占编辑锁。
- 未持锁推进预发返回 423。

## 服务 Bot 动作矩阵

| 产品状态 | 统一列表动作 |
| --- | --- |
| `draft` | `view/edit/publish_staging`；仅从未正式发布的初始草稿额外有 `delete` |
| `deploying` | `view` |
| `prestable` | `view/publish_online/restart/cancel_staging` |
| `running` | `view/chat/restart/offline` |
| `offline` | `view` |

生命周期详情中的 `available_actions` 使用领域命令名，其中重启为
`restart_publish`；前端应以接口返回动作作为最终依据。

## 删除语义

只有 Owner 可以删除，且必须是从未正式发布的初始草稿。只要同一 Bot 曾存在
`success/upgraded/released` 任一历史状态，即永久禁止删除整个服务 Bot。

## 交付边界

- 空间成员可见性和角色映射依赖业务空间生产 Adapter；当前未接入时保持拒绝优先，
  不会因 `X-Space-Id` 自动放宽权限。
- Flow、Channel、Skill Set、文件复用统一 Bot OpenAPI，由对应能力模块提供，
  本生命周期模块不重复实现。
- 容器实例和独立协作者 CRUD 属后续批次，不包含在本文第一期接口内。服务 Bot 评测由独立的 bot-first 接口 `/openapi/v1/bots/{bot_id}/eval/...` 提供，语义与权限见 [service_bot README](../../src/agentclaw/community/core/service_bot/README.md)。
- 本次不删除存量 `/api` 内部接口。新 OpenAPI 是新增的 bot-first 公开面；未调用新接口的现有前端和调用方行为不变。

## 主要错误

| HTTP | 含义 |
| --- | --- |
| 400 | 参数非法 |
| 401 | 未认证 |
| 403 | `user_id` 与认证身份不一致 |
| 404 | Bot 不存在或调用方无权访问（统一掩蔽） |
| 409 | 状态或 Bot/引擎组合不支持该动作 |
| 422 | 请求模型校验失败 |
| 423 | 协作草稿推进预发时未持锁 |
| 500 | 内部错误 |


### 按版本退回草稿

```http
POST /openapi/v1/bots/example-bot/lifecycle/reset-to-draft?user_id=example-user&entity_id=example-entity
Content-Type: application/json

{"version": 3}
```

`entity_id` 必填；`version` 必须是大于零的整数。接口精确解析该服务 Bot 的版本对应的发布单 ID，复用通用状态/ext 乐观锁服务执行 `failed → draft`，并将 `ext.source_status` 设为空字符串，保留其余扩展信息。返回 HTTP 200 和现有 `ServicePublication` 卡片（含 `publication_id`、`version` 和 `draft` 状态）。不触发构建、重启或发布。

沿用 MEMBER、应用授权和协作编辑锁检查；不存在或无权访问返回 404，非服务 Bot 返回 501，非失败态或并发修改返回 409，未持有所需编辑锁返回 423。重复退回已处于草稿的版本返回 409。源和目标状态不可由请求覆盖。

兼容边界：公共权限及协作锁沿用既有 Owner/entity 地址校验；若同一 Bot ID 的 entity 恰与另一记录的 Owner 重名导致地址歧义，请求会被拒绝且不修改发布单。本接口不迁移通用权限或锁服务。

### 按版本回滚

```http
GET /openapi/v1/bots/example-bot/lifecycle/7/can-rollback?user_id=example-user&owner_id=example-owner
POST /openapi/v1/bots/example-bot/lifecycle/7/rollback?user_id=example-user&owner_id=example-owner
```

回滚把当前版本退回上一个正式版本并重新部署，支持两种回滚形态：当前 `SUCCESS` 的反悔回滚，以及失败前状态为 `online_pub` 的 `FAILED` 失败回滚（覆盖 online 灰度失败与发布后重启失败两种配对；verify/试运行失败请走 retry / reset-to-draft，不在回滚范围）。可回滚条件与 `can-rollback` 读接口同源：状态门槛、存在配对目标版本（current `SUCCESS` → 目标 `UPGRADED`；current `FAILED` → 目标 `SUCCESS`〔灰度在线失败，supersede 未触发〕或目标 `UPGRADED`〔成功发布后重启失败，supersede 已触发〕）、当前版本非回滚恢复而来（无 `rollback_restored_from` 标记）、版本链未延伸、目标有构建产物。

不可回滚时 `POST .../rollback` 返回 HTTP 409：`can-rollback` 判定拒绝（状态门槛、链条件、产物缺失等）或翻转时并发/状态不符的，`message` 携带具体受控原因用于解释与下一步选择；其余查询态竞态冲突（如请求时单据已不存在/状态漂移）仍返回通用冲突文案。需要 ADMIN 及以上权限；不存在或无权访问返回 404。

### 服务 Bot 扩缩容

```http
POST /openapi/v1/bots/example-bot/lifecycle/scale?user_id=example-user&entity_id=example-entity
Content-Type: application/json

{"count": 4}
```

- `entity_id` 必填；Body 仅开放 `count`（大于等于 1 的严格正整数），传入未开放字段（如 `cpu`）返回 `422`。
- 需要对目标服务 Bot 具备 `ADMIN` 及以上权限（无需协作编辑锁），且当前环境存在已发布 `SUCCESS` 线上版本、有效在线 binding 及支持扩缩容的运行时引擎（`teclaw` 等不支持扩缩容的引擎返回 `409`）。
- 强制查询 `ac_entity_user_list` 白名单（`subject_type='bot'`、`entity_id='{bot_id}:{entity_id}'`、`user_list_type='service_bot_scale'`、`bot_type in ('service', 'all')`），校验 `count * per_instance_cpu <= business_ext.capacity`（单实例 CPU 优先读 `service_bot_config.cpu`，缺失时默认 `2` 核；未命中白名单、配置非法或超出容量均 fail-closed 返回 `403` 且不修改 `bot.ext`）。
- 校验通过后增量更新 `bot.ext.service_bot_config.device_count`（完整保留 `cpu`/`memory`/`disk`/`should_approval` 等既有字段），调用 `PublishFlowService.scale_bot` 触发 BaaS 扩缩容；触发失败时自动补偿恢复 `device_count`。
- 成功返回 HTTP `202 Accepted`：

```json
{
  "code": 202000,
  "message": "Accepted",
  "data": {
    "bot_id": "example-bot",
    "entity_id": "example-entity",
    "publication_id": 102,
    "bot_uuid": "BOT-UUID-1",
    "target_count": 4,
    "per_instance_cpu": 8,
    "cpu_source": "bot_config",
    "required_cpu": 32,
    "capacity_cpu": 32,
    "baas_publish_id": 700,
    "accepted": true
  },
  "request_id": "trace-id"
}
```

## 失败设备断点重试

`POST /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/devices/retry-failed`
直接复用应用层的失败设备重试能力：先核验显式协作者 MEMBER 权限与编辑锁，
再校验发布单的 Bot 主键、Bot ID 和环境归属，不创建新的发布/重启工作流。
`publication_id` 是 Backend 发布单 ID，不是 BaaS workflow ID。

可省略请求体，或提交 `{"max_manual_retries": 3}`；字段须为 1..10 的整数，
表示设备累计手动重试次数上限。其他 body 字段拒绝。operator 来自已验证的
`user_id` 身份，tenant 来自服务配置，不能由调用方覆盖。

HTTP 200 / code 200000 的 data 保留 `publication_id`、`baas_publish_id`、
`requested`、`accepted_count`、`skipped_count`、`accepted`、`skipped`、
`max_manual_retries` 与 `coordination_status`。部分受理与零受理如实返回；
受理不代表发布已成功。下游已受理而 Backend 状态 CAS/入队失败时，返回
HTTP 409 / code 409000，并在 data 保留完整受理结果，
`coordination_status=failed`；不得因此自动重复 POST。后续状态仍用原进度链路查询。
不存在/归属不匹配返回 404，状态/下游拒绝返回 409，服务失败返回 502；
认证、授权和参数校验沿用 OpenAPI v1 的统一错误信封。

## Publication failure details

A failed deployment can include an additive nullable `deployment.failure` value.
It contains fixed safe `code`, `message`, `step`, `action`, `stage`, the observed
`occurred_at`, nullable workflow/operation identifiers, `failed_count`, and up to
twenty `devices` summaries. Each instance summary carries `instance_id`, safe
`code`/`message`, `execution` (`executed`, `not_executed`, or `unknown`) and a
confirmed nonnegative `exit_code`, otherwise null. No raw stdout, stderr,
exception text or provider response is exposed in this field.

`deployment.error_message` uses the same safe summary. `failed_count` is the
number of BaaS failed records, which can include records that never executed
because an earlier batch failed; it is not an executed-instance count. The
snapshot is read from the current publication and validated against its current
action/stage/workflow. Retried or successful publications do not display an old
snapshot. Historical failures without a safe snapshot receive fixed contextual
guidance. This adds no provider query to lifecycle card reads.

The existing coding-engine pre-restart failure contract is retained: a serving
version remains `running`/`prestable` with `deployment=null`; the current safe
operation failure stays in `ext.aicoding.restart`.

## 团队空间普通个人 Bot 的编辑锁扩展

既有 `/{bot_id}/edit-lock` GET/POST/DELETE 与 `/steal` 路径增加对团队空间内
普通云端个人 Bot 的支持。AICoding、Claude Code 等 Coding 引擎类以及桌面 Bot
不在本次扩展范围，维持既有业务。服务 Bot 生命周期接口不变。

GET 响应新增 `can_edit`，表示当前用户具有 Owner 或显式协作者资格，与持锁状态
独立。普通空间成员可查询但不能获取、抢占或释放锁；锁写操作继续使用无权限 404
掩码。存在协作者时，个人 Bot 配置写操作需要当前操作者持锁，未持锁为 423；
没有协作者的 Owner 不需先取锁。原有 Owner 专属操作不因持锁而向协作者开放。
个人 Bot 仍修改自己的运行配置，不新增草稿发布、预发或线上发布流程。
