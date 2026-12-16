# BCN 钉钉绑定高阶能力对齐（迁移兼容方案）

- 日期：2026-12-16
- 状态：随实现提交评审
- 关联需求：intake_76c9d2778faad0dd8ab9933f（BCN 钉钉绑定希望对齐开源插件全部高阶能力）
- 关联设计：`2026-09-03-channel-binding-mode-design.md`（binding_mode 统一契约）

## 1. 背景与目标

用户当前通过开源钉钉插件 `openclaw-channel-dingtalk` 绑定 Bot，并希望迁移到
BCN 绑定以获得群内按用户隔离 Session、服务 Bot 多实例 Session 一致性。
旧契约中，以下六个字段只在 `binding_mode=plugin` 下可用，BCN 绑定会被
422 拒绝：`card_template_key`、`dm_policy`、`allowlist`、`reply_to_message`、
`aix_enable`、`include_sender_name`。

本次目标：

1. 六个字段成为两种绑定方式共享的配置，`bcn_gateway` 创建/更新不再 422。
2. 后端把字段随 BCS 绑定配置全量下发，由钉钉 provider 在消息边界执行，
   使迁移后行为与 plugin 模式一致。
3. 保留 BCN 独有能力（`group_chat_scope`、`outbound_visibility`、
   `forward_sender_identity`、多实例 Session 亲和）不变。

## 2. 契约与字段映射

### 2.1 模式校验矩阵（本次变更）

| `config` 字段 | plugin | bcn_gateway（变更后） |
|---|---|---|
| `card_template_key` | ✅ | ✅ |
| `dm_policy` | ✅ | ✅ |
| `allowlist` | ✅ | ✅ |
| `reply_to_message` | ✅ | ✅ |
| `aix_enable` | ✅ | ✅ |
| `include_sender_name` | ✅ | ✅ |
| `group_chat_scope` / `outbound_visibility` / `forward_sender_identity` | ❌ 422 | ✅ |

`binding_mode` 仍然创建后不可变；切换模式仍是删除重建。`stage` 规则不变。

### 2.2 agentclaw → BCS 绑定 payload

`_binding_payload` 保持 BCS 全量替换语义，新增/补充以下键：

| agentclaw config | BCS binding config | 说明 |
|---|---|---|
| `card_template_key` | `send_mode.card_template_key` | 仅 `streaming_card` 时发送；缺省 `content` |
| `dm_policy` | `dm_policy` | `open` / `disabled` |
| `allowlist` | `allowlist` | `["*"]` 或 StaffId 列表 |
| `reply_to_message` | `reply_to_message` | 缺省 `true` |
| `aix_enable` | `aix_enable` | 缺省 `true` |
| `include_sender_name` | `include_sender_name` | 缺省 `true` |

字段始终显式发送，避免 PATCH 全量替换把旧值清空。BCS provider 对缺失键
保留与 plugin 契约一致的默认值。

## 3. 运行时语义（OCB 钉钉 provider）

1. **`dm_policy=disabled`**：单聊（`conversationType=1`）消息在 provider 入口
   静默丢弃（不提交下游、不回失败提示），群聊行为不变。
2. **`allowlist`**：非空且不含 `*` 时，仅允许 StaffId 命中的发送者；同时
   匹配回调原始值（保留前导零）与归一化后的 SSO 工号。未命中消息静默丢弃。
3. **`include_sender_name=true`**：消息正文前置 `[发送者昵称] `，让 Bot 上下文
   能区分群内不同用户；昵称为空时保持原文。
4. **`reply_to_message=true`**：普通消息优先走钉钉 `sessionWebhook` 回复，
   与原消息保持会话关联；`false` 时跳过 webhook，改用 OpenAPI 机器人发送。
5. **`aix_enable=false`**：关闭 AIX 流式卡片扩展，即使配置了流式卡片也回退
   普通 Markdown 文本；`true` 时沿用 `send_mode`。
6. **`card_template_key`**：流式卡片渲染时用作模板变量键；缺省 `content`。

> 说明：provider 只做消息边界行为，不改变 BCS 的 Session 隔离、群路由、
> 多实例亲和和 Caller 身份披露逻辑。

## 4. 迁移步骤

1. 在 Bot 渠道管理中选择 `binding_mode=bcn_gateway` 创建新渠道，填入与
   原插件相同的 `client_id` / `client_secret` / `robot_code`。
2. 按原插件配置填写六个能力字段；未显式填写的字段按默认值（私聊开放、
   白名单 `*`、回复关联、AIX 开启、发送者名称进入上下文）。
3. 激活渠道（`PUT .../status`），后端 fail-closed 地创建/激活 BCS 绑定并
   下发配置；失败时渠道保持 inactive。
4. 删除旧插件渠道，避免同一 robot 双绑定冲突（BCS 按
   `(channel_type, account_ref)` 全局判重，冲突会显式 409）。

### 4.1 能力对照

| 能力 | 迁移前（plugin） | 迁移后（BCN） |
|---|---|---|
| 流式消息 / 图片 / 文件 / `/new` | ✅ | ✅ 保持 |
| `card_template_key` | ✅ | ✅ provider `send_mode` |
| `dm_policy` | ✅ | ✅ provider 入口过滤 |
| `allowlist` | ✅ | ✅ provider 入口过滤 |
| `reply_to_message` | ✅ | ✅ webhook 关联 / API 直发 |
| `aix_enable` | ✅ | ✅ 流式卡片总开关 |
| `include_sender_name` | ✅ | ✅ 正文前置发送者名称 |
| 群内按用户 Session 隔离 | ❌ | ✅ BCN 独有 |
| 多实例 Session 一致性 | ❌ | ✅ BCN 独有 |

## 5. 兼容与回滚

- 存量 `plugin` 行行为不变；存量 `bcn_gateway` 行缺少新键时 provider 使用
  默认值，等价于旧行为。
- 回滚应用版本后，新增的 BCS config 键会被旧 provider 忽略（serde 默认
  允许未知字段），不会阻断绑定；流式卡片仍按旧 `send_mode` 工作。
- 关闭 `aix_enable` 或切换 `reply_to_message` 只影响后续消息，不追溯历史。

## 6. 验证

1. 后端单测：`bcn_gateway` 创建/更新接受六个字段；`_binding_payload` 全量
   下发默认值与覆盖值。
2. provider 单测：`dm_policy` 单聊丢弃、`allowlist` 命中/未命中、
   `include_sender_name` 前缀、`aix_enable=false` 回退普通消息。
3. 联调（simulator）：预发创建 BCN 绑定，验证单聊/群聊、白名单、引用回复、
   流式卡片开关与迁移后 Session 隔离。

## 7. 未决项

- 开源插件 `openclaw-channel-dingtalk` 当前公开版本只暴露
  `dmPolicy`/`allowFrom`/`groupAllowFrom`/`groupPolicy`；`card_template_key`
  等字段来自 TeamClaw 旧插件页契约。若用户实际插件版本存在额外字段，
  按本方案的 provider 语义逐项对齐，不回退到“仅换接入地址”。
- `aix_enable` 在旧实现中的精确产品语义缺少一手文档；本方案以“AIX 流式
  卡片总开关”落地，若产品确认另有含义，需要单独评审调整。
