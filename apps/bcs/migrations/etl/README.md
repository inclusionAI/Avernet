# ETL: 好友关系 → 边权限 全量迁移（已退役）

**状态：2026-12-08 起全部退役，不可执行。** 本目录只保留这份历史说明，作为设计
与审计证据；原来的一次性迁移内容不再随仓库分发。

旧流程（Phase 0 补录 → Phase 2 全量 ETL → Phase 3 增量对账 → Phase 4 shadow →
Phase 5 cutover）服务于「`ac_bot_friend` + `bcs_friendships`/`bcs_friend_requests` →
`edge_grants`/`permission_profiles`/`permission_requests`」的数据迁移。该迁移已由用户
于 2026-12-07 确认在线完成（见
[退役设计稿](../../specs/2026-12-07-retire-legacy-friendship/spec.md) 的数据前提），
旧好友链路随后收敛为边权限单链路，两张旧表随 SQLite 048 / MySQL 050
退役迁移物理移除（[迁移总说明](../README.md#retiring-the-legacy-friendship-tables)）。

因此，本目录不再提供任何上线或对账步骤：

- 全量 ETL 与增量对账 SQL（原 `full_etl_friend_migration.sql` /
  `incremental_reconciliation.sql`）已删除。它们以旧双写时代的表结构为前提，重跑只会
  污染已退役语义；历史原文保留在 git 历史中。
- Phase 0 补录脚本 `phase0_backfill_missing_bots.py` 已删除：除本退役流程外没有任何
  独立消费者（CI、Singlebox、Backend 均无引用，其自身注释也把用途绑定在本迁移的
  Phase 0/Installment 5 上）。它读写的 `ac_bots.ext.bcs.bot_uuid` 映射不再由新的
  对账步骤消费。
- Singlebox shadow-compare 可执行入口（原
  `singlebox/apps/bcs/shadow_compare_friend_checks.py`）已随旧存储删除一并退役：旧读不再
  存在，新旧读比对没有第二侧可比。

当前的发布与回滚边界以 [交接记录](../../specs/2026-12-07-retire-legacy-friendship/rollback-handoff.md)
为准：回滚分界是第一笔不再镜像的关系变更，不是 DROP；越界或已删表一律不得直接回切。

需要历史上下文时读：

- [2026-11-11 edge-friend cutover spec](../../specs/2026-11-11-edge-friend-cutover/spec.md) ——
  旧 cutover 阶段的镜像/兼容设计。
- [2026-12-07 retire legacy friendship spec](../../specs/2026-12-07-retire-legacy-friendship/spec.md) ——
  本次单链路收敛与退役验收。
