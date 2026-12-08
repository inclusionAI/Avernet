# 旧 Friendship 退役：回滚分界交接记录

- 日期：2026-12-08。
- 适用发布：edge-only friendship 单链路（本分支全部 Task，源码基线 Avernet
  `bdf4e42a9d`）+ schema 退役迁移 SQLite `048_retire_legacy_friendship.sql` /
  MySQL·OceanBase `050_retire_legacy_friendship.sql`。
- 绑定设计：[spec.md](spec.md) §5.2；迁移操作细节见
  [migrations/README.md](../../migrations/README.md#retiring-the-legacy-friendship-tables-sqlite-048--mysql-050)。
- 读者：发布与回滚决策人、DBA、值班运维。

## 一句话结论

**回滚分界是第一笔不再镜像的关系变更，不是 DROP。** 只要切换后的二进制处理过一次
只写边表的新增、批准、拒绝、取消或撤销（含 Owner 代解除），旧表就再也没被同步；
即使两张旧表还物理存在，旧读者的视图已经从那一刻起过期。推迟物理 DROP
**不构成**回滚窗口。

## 为什么第一笔未镜像变更就越界

切换前 Connect 会把好友变化反向写回 `bcs_friendships`，旧读者与新读者一致。
切换后的二进制（本发布）只读写 `edge_grants` / `permission_profiles` /
`permission_requests`：

- 新读者以「approved + permission_profile + 目标 Bot 当前有效 default profile」
  的边为唯一好友事实；旧表冻结在切换时刻的内容。
- 第一笔仅写边表的变更（例：撤销一段好友关系）发生后，旧表里那条
  `bcs_friendships` 行依然在。任何仍读旧表的二进制会继续认为双方是好友，
  与权威判定相反。

Task 6 把这一分歧做成了可执行用例并接进 MySQL 门禁：在第一次 DROP 之前用新服务
撤销一对真实好友，边被撤销、停止维护的旧行仍然说「是好友」——旧读者会得出相反
结论。该场景的事实依据由 SQLite 侧已执行用例与构造不变量给出；
`full_mysql_migration_chain_applies_and_preserves_history` 的 phase-4 扩展已写好并
编译验证，**由 CI 的真实 MySQL 环境仲裁执行**（本机无 `BCS_TEST_MYSQL_URL`，
未实测——分歧论证不依赖这次未执行的运行，它是写入路径的结构性结论）。

## 生产必须遵守的次序

1. **发布前**：确认外部调用方已退出六个旧 V1 操作；按环境确认线上数据迁移
   完成、备份/保留策略与兼容窗口。未覆盖的环境暂停该环境发布，不自动补旧关系。
2. **排空**：排空所有依赖旧表的实例与旧 writer；新旧二进制不同时接收同一环境
   流量。SQLite 单机：冻结写入并停电排空后、**在新版本首次启动之前**完成文件
   备份——首启即执行 048 退役迁移，启动后的备份救不回退役前 schema；也绝不与
   仍读旧 schema 的进程共用同一个 SQLite 文件。
3. **远端 schema**：先上线并验证新二进制不依赖两张旧表（新二进制的运行不需要
   它们，见下「验证清单」），再由 DBA 按既有远端版本迁移流程单独执行经批准的
   物理退役（`bcs-admin db migrate --dialect mysql --check-files/--check-db` →
   审批后 apply 050）。应用启动永不执行远端 DROP。物理 DROP 可以推迟，但推迟
   期间不得把「表还在」当作可回滚依据。
4. **中断处理**：SQLite 048 / MySQL 050 均为两条 `DROP TABLE IF EXISTS`，幂等；
   中断重跑会收敛，失败绝不会被记为成功版本。已记历史、名称与校验和不得改写。

## 越界判定（开放写流量后逐条核对）

满足任一条件即按**已越界**处理：

- 无法证明自切换以来零笔未镜像关系变更；或
- 两张旧表已在任一环境被 DROP（含 SQLite 首启自动执行 048）；或
- 存在仍在读写旧表的进程与新二进制共用同一环境或同一 SQLite 文件。

**已越界一律不得直接回切旧二进制**：旧二进制会以过期旧表放行已被撤销的好友，
并重新打开双写/镜像的不可能状态。默认向前修复。

## 确需回退时的唯一可接受程序

仅当「写流量仍冻结 + 能证明零未镜像变更 + 旧 schema 与数据仍完整」三者同时成立
时才评估回退；评估与执行必须：

1. 冻结全部写流量（含运维侧手工写）。
2. 独立对账：逐条核对切换后的每一笔边授予/撤销与请求决定（edge_grants 与
   permission_requests 为唯一事实源），产出书面差异清单。
3. 审查恢复方案：必要时恢复 schema 与数据，经评审后执行；**不得**把旧快照当作
   授权事实源直接起服务，**不得**自动重启双写。
4. 任一条件不成立：不回退，向前修复并记录决策。

## 回滚/恢复演练的验证清单

- 目标库 `sqlite_master` / `information_schema` 中不再存在
  `bcs_friendships`、`bcs_friend_requests` 及其索引（SQLite 侧已在四个时点核对：
  空库首启、完整好友生命周期、重启、严格失败路径均为 0；Singlebox 再加一次
  运行中核对与重启复核）。
- `edge_grants` / `permission_profiles` / `permission_requests` 与
  `bcs_actor_relations` 的切换前内容逐项未变（升级用例逐行比对）。
- 新接口行为：friend-connections 创建/列表/批准/拒绝/取消/解除与非 V1
  `/friends/*` 兼容面一致；仅旧表 ID 返回 not-found 且不阻挡新申请。
- Singlebox 隔离启动在无旧表时 friends/edge_permission E2E 通过（见 Task 7
  发布前验证记录）。

## 证据指针

- 升级 fixture：`apps/bcs/specs/2026-12-07-retire-legacy-friendship/fixtures/legacy-friendship-upgrade/`
  （含生成器与 metadata；只读消费，库内内容逐字节固定）。
- SQLite 端到端：`crates/bootstrap/bcs/tests/integration_friend_cutover.rs`
  （空库无表 + 升级库退役 + 旧请求 ID 结算 + not-found + 新申请）。
- 退役迁移与启动过滤：`crates/services/bcs-db-migrations/src/migrations/retire_legacy_friendship_tests.rs`、
  `retired_bootstrap_objects.rs`。
- MySQL 门禁（CI 仲裁）：`cargo test -p bcs-admin
  full_mysql_migration_chain_applies_and_preserves_history -- --ignored --nocapture
  --test-threads=1`（phase 1 全链无旧表；phase 4 升级、DROP 前分歧、中断重跑、
  历史逐项比对与并发生命周期重跑）。
