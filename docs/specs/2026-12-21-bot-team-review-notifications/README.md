# Bot 小队审核通知配置

## 背景

Bot 小队节点已经支持人工审核。进入真实审核等待时，业务还需要把这次卡点交给一个业务指定
的 Space Bot 处理。该通知是产品层能力，不能和协议层审核流程耦成同一个同步调用。

## 目标

1. 审核开启的节点可以在创建/编辑小队时额外选择一个通知 Bot。
2. 只有同 Space 且当前可用的 Bot 能被保存，且历史小队无需迁移。
3. 协议层节点进入 `RUN_FINISHED` 的真实人工审核等待后，独立调度器把事件发送给配置的 Bot。
4. 事件包含待办标题、内容、来源 URL、小队/版本、当前节点、节点产物和待办审核链接。
5. 通知失败不影响 TODO/协议层状态；本地状态表保证成功投递后不再次发送，失败后可重试，传输仍使用稳定消息 ID 幂等。

## 非目标

- 配置存入既有 immutable BotTeam/Todo template definition JSON；运行期新增独立的投递状态表，不改 Config/BotTeam 定义表。
- 通知 Bot 不进入节点执行队列，不改变审核角色或 TODO 权限。
- 不复用或修改 WorkOrder/DingTalk 通知链，不自动完成审核。
- 不为历史 BotTeam 补默认通知 Bot。

## 实现边界

- Backend：`review_notify_bot_id` 贯通 BotTeam schema/model/template definition code，保存前解析
  并校验 Space Bot，必须与 `approval_required` 同时使用。
- Frontend：仅在 `approvalRequired` 为真时展示“审核通知 Bot”单选；关闭审批时清空该配置。
- Runtime：`TodoBotTeamReviewNotifyScheduler` 独立持锁扫描 active manual Product Todos；
  匹配 pinned revision 中配置的审核节点和 runtime `RUN_FINISHED` Stage 后发送事件。
- Storage：`ac_todo_bot_team_review_notification` 记录 `sending/sent/failed`、尝试次数与错误；
  `sent` 拒绝再次 claim，failed 状态允许下一 tick 重试。
- Transport：复用 OpenApiBotPort 和 BaaS 稳定 `message_id` 幂等；OpenApiBotPort 未配置时
  解析为 fail-closed no-op。

## 验收

- 开启审核并选择 Space Bot：创建/编辑后可以在明细中读回该 Bot。
- 关闭审核：不能保存通知 Bot，前端关闭审核时自动清空。
- 未配置通知（默认）：没有任何额外 Bot 消息。
- 审核等待：配置 Bot 收到事件，事件包含来源、待办内容和当前节点产物；同一目标成功发送后不重复发送。
- 失败重试：失败状态记录错误并可在后续 tick 重新 claim，直至成功或继续失败隔离。
- 非审核状态、无配置节点、非 BotTeam manual Todo：跳过。
- Bot 不在 Space、Bot 已不可用、传输失败：单条失败被隔离，后续 tick 重试；状态同步不受影响。

## 验证

- Backend focused tests：BotTeam service、review notify service/scheduler、DI config、HTTP
  BotTeam、template codec/definition。均已通过（见提交内实现）。
- Frontend focused tests：BotTeam editor、todo controller、todo mapper。均已通过。
- `apps/backend/tests/community/architecture` 与 frontend typecheck/lint/open-core 检查通过。
