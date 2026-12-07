# 在测试 Bot 上验收 RSI

按[预发操作手册](../../../../docs/specs/2026-12-03-evolution-backend-control/preflight.md)准备插件、数据库、权限和单 Bot 放行。先走 §4–5 的零模型 persona 标题用例：记录父修订，查看实际候选 diff 和 0 → 1 的分数，核对 active 未动、沙箱已销毁。已有标题时不提交候选是有效结果。

再按 §6 使用[本地会议 Skill 样例](examples/rsi-acceptance/meeting-actions-local/SKILL.md)和显式模型预算，比较同八题的父/候选证据。未涨分也是有效结果；缺少题目、模型失败或沙箱未确认回收不能视作通过。不在真实用户 Bot 上改基线来制造成功。

在两次独立的测试 Run 分别验证拒绝和批准。对已完成的 Run 调用 `POST /openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/review`，提交 `decision`（`reject` 或 `approve`）、`reason`、`revision` 和 `expected_parent`。真实 Owner 才能操作，协作 Bot 遵守原编辑锁。拒绝不创建晋升；批准要求评测涨分，且 Genome 复查候选来源、父版本与现场漂移。重复同一决定不重复启动 Apply。请求结果不确定，先读 Run 的 `review`；有 `authorization_id` 时，用它读取 `GET /openapi/v1/bots/{bot_id}/genome/promotions/{id}`。授权存在但查不到晋升不等于已启动；处理前置拒绝后只按原决定重试。`pending/applying` 不是已生效。`applied` 核对 active=候选、previous=父版及现场无漂移；`applied_partial` 须核对 partial 标签和未交付项；`apply_failed` 不移动 refs。
