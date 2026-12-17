# 公开群 Bot 使用授权：独立 bot_policy Profile Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 Owner 独立控制 Bot 进入公开群的资格，不改变好友审批、群外权限、已公开群或会话。

**Architecture:** BCS 在 `permission_profiles` 中保存非默认 `bot_policy`，按 Bot 注册或补缺时的 `visibility == "public"` 写入初值，切换前分批回填存量。Owner 通过独立 `GET/PATCH /openapi/v1/collaboration/bots/{bot_id}/policy` 管理配置，普通 Bot API 与 `mine` 不变。Group 只对待准入名单读取策略并在事务中复核，不根据可见性二次判断。

**Tech Stack:** Rust / Cargo、BCS Service API、DbPlugin、SQLite、MySQL、Memory、OpenAPI V1、Gateway / pytest、React / TypeScript / Jest。

**Spec:** [允许 Bot 在公开群中使用，保留好友审批](spec.md)。执行前阅读同目录最新 spec；基线为 `origin/dev` @ `4d102ca01e`。本文是实施计划，不是实施或验证记录。

## Global Constraints

- `permission_profiles` 中精确匹配 `(env, bot_id, name='bot_policy', is_default=0, status='active')`。`rules_template` 是 `{"allow_public_workflow_usage":true}` 或同键 `false` 的对象。无 Bot 新列、无新表、不改 `friend_ext`、不迁移 `visibility`、不建 Group 或虚拟主体授权边。
- `default`、普通自定义模板及其 ID、规则、版本、摘要、好友关系不变。策略不能作为可授予的模板、工具权限或 A2A grant。数据损坏、存储异常不当作普通缺省，不覆盖损坏数据。
- `public` 仅用于初始化：存量回填、新注册和缺策略的 Owner GET 使用当时已落库的 `visibility == "public"`，两种布尔值均落盘。已保存值永不重算。群准入只检查存活实体 Bot 的 `allow_public_workflow_usage == true`；无策略或缺键不放行，禁止用 `public` 兜底。可见性和组织范围不限制策略读写。仍保留 DM、`same_owner`、邀请、好友、身份、角色和订阅限制。
- GET/PATCH 各自在请求开始时调用一次 `require_owner`，含兼容模式下的历史 Owner。转交中只认事实 Owner，已鉴权请求不因转交重查或重放。先鉴权再初始化；首次 PATCH 直接落显式值。只返回完整 `bot_id` 和布尔键。`/bots/mine` 不增字段、查询或初始化。转交、所有权同步、可见性、范围、审批、发布和回调不改策略。删除注销失效，重新注册以新状态初始化。
- MySQL 停写回填；SQLite 每次在启动迁移后、接流量前自动补缺并复核。**一旦启用 Policy 写入，不支持直接回退到不认识 `bot_policy` 的旧版本。** 无兼容构建则保持维护并前向修复。
- 新建公开群、私密转公开检查全部固定 Bot（含 Driver）；已公开群仅检查新固定 Bot。重复公开、移除、增加 Human、其他群属性、已有群的会话创建/恢复/临时增员/Channel/重跑均零新增策略读取。不重审历史、不增加 Session 字段或临时发起人标识。
- 每批最多 100 个去重、排序后的完整 Bot ID；不得按短 ID、显示名、Owner 拼接后缀或只按 `is_default=0` 查策略。环境由装配端绑定。存储失败必须传播，不能退回缓存、空列表或 `false`。同事务验证群版本和授权，不跨网络投递持锁。
- `Frontend Nextgen → Gateway → BCS`，不调 Backend 发布、风控、工单、审批回调。不改变普通可见性发布。遵循 [ADR 0027](../../../../docs/adr/0027-bot-publication-risk-is-the-application-state.md)、[BCS 规则](../../AGENTS.md)、[分层规则](../../CLAUDE.md)、[开发规则](../../../../docs/agents/development.md)。禁止全局格式化、重写已提交迁移、降低测试断言或跳过 hooks。改动的源文件不超过 1,000 行；新增独立模块，不给接近上限的文件堆实现。
- 只用隔离测试数据；不执行线上 DDL、发布、推送或替真实 Bot 授权。所有复验命令和预期均待执行。每个任务先记录红灯、再记录绿灯；缺环境显式记为未验证，不能记作通过。

---

## 任务地图与执行约定

全部任务交付同一条授权链。先固定纯规则，再完成两种存储和写入保护，最后才在生产装配中一起开启。**不能先开放 PATCH，再补运行时隔离或提交复核。**

| 任务 | 前置 | 责任与主要目录 | 验收 |
| --- | --- | --- | --- |
| T1 | 无 | `bcs-service-api` 策略类型、资格和集合差 | AC-01、04、08、09、10、14、16 |
| T2 | 无 | `bcs-db-migrations`、`bcs-admin` 非默认模板共存 | AC-15、18 |
| T3 | T1、T2 | `bcs-edge-permission-store` 隔离授权、请求和模板改写 | AC-02、15、16 |
| T4 | T1–T3 | `bcs-edge-permission` 读写、首次 GET 和存量回填 | AC-01、04、05、08、09、12–16、18 |
| T5 | T4 | `bcs-bot-store` Memory 策略、磁盘恢复和读写锁 | AC-05、08、09、14、15、17 |
| T6 | T4、T5 | 注册初始化、注销和同 UUID 复活 | AC-05、14、17、18 |
| T7 | T4、T5 | `bcs-app-bot` 独立 `/policy` GET / PATCH、鉴权与 OpenAPI | AC-05、07、11、13、14、17 |
| T8 | T4 | `bcs-group-store` SQL 事务 | AC-06、08、10、12、16 |
| T9 | T5、T8 | `bcs-group-store` Memory 原子提交 | AC-06、08、10、12 |
| T10 | T7–T9 | `bcs-group`、`bcs-app-group` 入口与结构化拒绝 | AC-01–04、06、08、10、12 |
| T11 | T3–T10 | `bootstrap/bcs` SQLite 启动补缺、全入口装配、HTTP 及 MySQL 并发 | AC-01–06、08–14、17、18 |
| T12 | T7、T10 | `gateway` 路由、契约及错误透传 | AC-07、11 |
| T13 | T7 | `frontend-nextgen` 独立 Policy 客户端、目标身份与错误恢复 | AC-05、07、09、11、13、14 |
| T14 | T12、T13 | 公开设置 UI 与群管理反馈 | AC-01、03、07、09–11、14 |
| T15 | 全部 | 端到端回归、迁移/回退验证与交付文档 | AC-01–18 |

**路径**：T1–T11 和 T15 默认在 `apps/bcs/` 执行，T12 在 `apps/gateway/`，T13–T14 在 `apps/frontend-nextgen/`。文件列表中的花括号表示逐个文件。`API=crates/service-api/bcs-service-api`、`S=crates/services`、`A=crates/application/v1`、`H=crates/adapters/http/bcs-api-http`、`B=crates/bootstrap/bcs`、`C=crates/test-support/bcs-test-support`、`M=crates/tools/bcs-admin`。这些缩写只用于文件地图；命令可直接在标明的工作目录执行。

**每个提交**：先 `git status --short`，按 Files 清单用 `git add --` 逐路径暂存本任务的实际改动，再 `git diff --cached --check && git diff --cached --stat`，复核无无关文件。下文给出提交主题，按仓库的本地提交规范补充正文和贡献记录。任务中已有文件按函数名定位，行号只用于基线；测试片段放入标明的模块、沿用其 imports 和 fixture。

**执行前基线**：从仓库根执行以下只读检查，记录版本和已有失败。不得从其他功能分支拷贝实现或迁移。若目标基线向前移动，重新核对新迁移尾号、Service API 版本和所有权兼容路径；只调整尚未提交的新迁移编号及对应测试。

```bash
git status -sb && git log -2 --oneline
cd apps/bcs
ls migrations/mysql/*.sql | tail -2; ls migrations/sqlite/*.sql | tail -2
cargo metadata --locked --no-deps --format-version 1 >/dev/null
cargo check --locked --workspace --all-targets
python3 -m pytest -q tests/openapi
```

基线预期：MySQL 052、SQLite 049、`bcs-service-api` 16.0.0。不要把已有失败与本次新增失败混记；按测试名保存对照。没有依赖时先按各应用 README 准备本地工具链。

### Task 1: 固定策略 JSON、资格与增量准入契约
**Files:**
- Create: `API/src/{types,core,port/repo}/bot_policy.rs`、`API/tests/bot_policy.rs`。
- Modify: `API/src/{types,core,port/repo}/mod.rs`、`API/Cargo.toml`、`Cargo.lock`、`API/CONTEXT.md`。
- Test: `C/src/contract/{repo,core}/{bot_policy,mod}.rs`（新建两个 `bot_policy.rs`，在两个 `mod.rs` 注册）。
**Interfaces:** 消费现有 `ServiceResult`、`ServiceError`。产出 `types::bot_policy`、`port::repo::bot_policy::BotPolicyRepoPort`、`core::bot_policy::BotPolicyCoreService`，仓储和 Core 每个实例绑定一个环境。下游不接收前端传入的 `env`。
- [ ] **1.1 红灯：** 在 `API/tests/bot_policy.rs` 分别验证初值、显式关、字段类型和增量名单。`cargo test -p bcs-service-api --test bot_policy` 预期缺模块；不得先把可见性加入资格类型。
```rust
use bcs_service_api::types::bot_policy::*;
#[test]
fn visibility_seeds_once_but_never_decides_admission() {
    assert!(initial_usage("public"));
    for v in ["private", "protected", "PUBLIC", ""] { assert!(!initial_usage(v)); }
    assert_eq!(policy_value(None).unwrap(), None);
    assert_eq!(policy_value(Some("{}")).unwrap(), Some(false));
    for bad in ["[]", "[true]", "{", r#"{"allow_public_workflow_usage":1}"#, r#"{"allow_public_workflow_usage":null}"#,
        r#"{"allow_public_workflow_usage":true,"allow_public_workflow_usage":false}"#,
        r#"{"allow_public_workflow_usage":false,"allow_public_workflow_\u0075sage":true}"#] {
        assert!(policy_value(Some(bad)).is_err());
        assert!(merge_policy(Some(bad),true).is_err());
    }
    let saved = merge_policy(None,false).unwrap().unwrap();
    assert_eq!(policy_value(Some(&saved)).unwrap(),Some(false));
    assert_eq!(merge_policy(Some(&saved),false).unwrap(),None);
    let ids = vec!["a".to_string(),"b".into(),"c".into()];
    assert_eq!(admission_ids(Some((true,&ids[..2])),true,&ids),vec!["c"]);
    assert_eq!(admission_ids(Some((false,&ids[..2])),true,&ids),ids);
    assert_eq!(blocking_ids(&ids,&[BotPolicyFact{id:"b".into(),granted:true}]),vec!["a","c"]);
}
```
- [ ] **1.2** 在三个 `mod.rs` 注册 `pub mod bot_policy;`。以下类型派生 `Debug, Clone, PartialEq, Eq`，`PolicyWrite` 再派生 `Copy`。`BotPolicyFact` 只表示已存活的 Bot 的布尔事实，缺策略不产生行。`ensure` 代表已鉴权的 GET，`save` 代表已鉴权的 PATCH。`actor` 仅用于审计；Repo 不承担 Owner 判断。
```rust
pub const POLICY_BATCH: usize = 100;
pub const POLICY_NAME: &str = "bot_policy";
pub const USAGE_KEY: &str = "allow_public_workflow_usage";
pub struct BotPolicyFact { pub id:String, pub granted:bool }
pub struct PolicyChange { pub id:String, pub actor:String, pub value:bool }
pub enum PolicyWrite { Saved(bool), Missing, Conflict }
pub fn initial_usage(visibility: &str) -> bool { visibility == "public" }
```
- [ ] **1.3** 从原始文本直接解析命名布尔字段，先限定对象，再让 Serde 拒绝重复键（含转义同名）和非布尔值。不得先转 `Value` 丢弃重复键。存储允许未来键，只有合并写才在验证后转 `Value`，PATCH 请求体另按 T7 严格限定。
```rust
use crate::types::{ServiceError, ServiceResult};
use serde_json::Value;
use std::collections::BTreeSet;
fn invalid_policy() -> ServiceError { ServiceError::InternalError("invalid bot_policy".into()) }
#[derive(serde::Deserialize)]
struct UsageFields { #[serde(default)] allow_public_workflow_usage: bool }
pub fn policy_value(raw: Option<&str>) -> ServiceResult<Option<bool>> {
    let Some(raw) = raw else { return Ok(None) };
    if !raw.trim_start().starts_with('{') { return Err(invalid_policy()); }
    let fields: UsageFields = serde_json::from_str(raw).map_err(|_| invalid_policy())?;
    Ok(Some(fields.allow_public_workflow_usage))
}
pub fn merge_policy(raw: Option<&str>, value: bool) -> ServiceResult<Option<String>> {
    let previous = policy_value(raw)?;
    let mut doc: Value = serde_json::from_str(raw.unwrap_or("{}")).map_err(|_| invalid_policy())?;
    if previous == Some(value) && doc.get(USAGE_KEY).is_some() { return Ok(None); }
    doc[USAGE_KEY] = Value::Bool(value);
    Ok(Some(doc.to_string()))
}
pub fn admission_ids(before: Option<(bool,&[String])>, public_after: bool, after: &[String]) -> Vec<String> {
    if !public_after { return vec![]; }
    let mut ids: BTreeSet<_> = after.iter().cloned().collect();
    if let Some((true, old)) = before { for id in old { ids.remove(id); } }
    ids.into_iter().collect()
}
pub fn blocking_ids(ids: &[String], facts: &[BotPolicyFact]) -> Vec<String> {
    let ok: BTreeSet<_> = facts.iter().filter(|b| b.granted).map(|b| &b.id).collect();
    ids.iter().filter(|id| !ok.contains(*id)).cloned().collect::<BTreeSet<_>>().into_iter().collect()
}
```
- [ ] **1.4** 两个 trait 分文件注册。`facts` 是群检查的纯读取，`ensure` 和 `save` 只能由已鉴权操作调用。因 T10 新增 `ApplicationError` 变体影响穷举匹配，本轮 `bcs-service-api` 主版本从 16.0.0 升至 17.0.0，记录重编译和合同传播范围。
```rust
#[async_trait::async_trait]
pub trait BotPolicyRepoPort: Send + Sync {
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>>;
    async fn ensure(&self, id: &str) -> ServiceResult<PolicyWrite>;
    async fn save(&self, change: &PolicyChange) -> ServiceResult<PolicyWrite>;
}
#[async_trait::async_trait]
pub trait BotPolicyCoreService: Send + Sync {
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>>;
    async fn blocking(&self, ids: &[String]) -> ServiceResult<Vec<String>>;
    async fn ensure(&self, id: &str) -> ServiceResult<PolicyWrite>;
    async fn save(&self, change: &PolicyChange) -> ServiceResult<PolicyWrite>;
}
```
- [ ] **1.5** 在 `C` 建两个契约，传入 `protected` 实体 Bot，初始策略可以不存在或已按可见性初始化为 false。另用无策略 `public` fixture 验证 `facts` 不写入、GET 初始化为 true；首次 PATCH false 后 GET 必须仍是 false。
```rust
pub async fn bot_policy_repo_port_contract_tests(repo: &dyn BotPolicyRepoPort, id: &str) {
    let ids = [id.to_owned()];
    let c = PolicyChange { id:id.into(), actor:"alice".into(), value:true };
    assert_eq!(repo.ensure(id).await.unwrap(),PolicyWrite::Saved(false));
    assert!(!repo.facts(&ids).await.unwrap()[0].granted);
    for _ in 0..2 { assert_eq!(repo.save(&c).await.unwrap(), PolicyWrite::Saved(true)); }
    assert_eq!(repo.ensure(id).await.unwrap(),PolicyWrite::Saved(true));
    let close = PolicyChange { value:false, ..c };
    assert_eq!(repo.ensure("missing").await.unwrap(),PolicyWrite::Missing);
    assert_eq!(repo.save(&close).await.unwrap(), PolicyWrite::Saved(false));
}
pub async fn bot_policy_core_service_contract_tests(core: &dyn BotPolicyCoreService, id: &str) {
    let ids = vec![id.to_owned()];
    assert_eq!(core.blocking(&ids).await.unwrap(), ids);
    let c = PolicyChange { id:id.into(), actor:"alice".into(), value:true };
    assert_eq!(core.save(&c).await.unwrap(), PolicyWrite::Saved(true));
    assert!(core.blocking(&ids).await.unwrap().is_empty());
    assert_eq!(core.blocking(&["missing".into()]).await.unwrap(), vec!["missing"]);
}
```
- [ ] **1.6 绿灯：** `cargo check -p bcs-service-api -p bcs-test-support && cargo test --locked -p bcs-service-api --test bot_policy`。检查 lock diff 无第三方升级。提交 `feat(bcs): define bot policy and incremental admission contracts`。

### Task 2: 让默认、普通非默认与策略 Profile 可以共存
**Files:**
- Create: `migrations/mysql/054_bot_policy_profile.sql`、`migrations/sqlite/051_bot_policy_profile.sql`、`S/bcs-db-migrations/src/migrations/bot_policy_tests.rs`、`M/src/migrate/bot_policy.rs`。
- Modify: `S/bcs-db-migrations/src/lib.rs`（清单、分派、checksum、测试模块）、`M/src/migrate.rs`（`apply_mysql_migration`）、`migrations/README.md`。
- Test: `S/bcs-db-migrations/src/migrations/{tests,tests/bot_provider_storage,auth_session_version_migration_tests,catalog_labels_tests,collaboration_checkpoint_tests}.rs`、`M/src/{migrate_mysql_chain_tests,migrate_human_input_index_tests,migrate_retire_chain_contract}.rs`。
**Interfaces:** 消费原 `uk_profile_bot_env_default` 和迁移历史；产出 `bot_policy_profile` 版本、保留名校验与唯一槽位。不是为每个模板名增加一个可写槽位。历史 DDL 及嵌入 Rust 的 SQLite 旧迁移均冻结。
- [ ] **2.1 红灯：** 用 `#[cfg(test)] #[path="migrations/bot_policy_tests.rs"] mod bot_policy_tests;` 挂载。新测试先跑至 SQLite 49，保留默认和自定义记录再升级；再测全新库、预占名称冲突、二次启动、历史 checksum。冲突用独立库，断言迁移失败、索引及数据保持且没有 50 的成功记录。
```rust
use super::*;
#[tokio::test]
async fn bot_policy_has_its_own_slot() -> DbResult<()> {
    let db = bcs_db_local::LocalSqliteDbPlugin::new()?;
    run_sqlite_bootstrap_tables(&db).await?;
    for m in SQLITE_VERSIONED_MIGRATIONS.iter().filter(|m| m.version <= 49) {
        apply_sqlite_migration(&db, m).await?;
    }
    let add = |name: &str, default: i64| DbStatement::with_params(
        "INSERT INTO permission_profiles(bot_id,env,name,rules_template,digest,is_default,created_by) VALUES('b','dev',?,'{}','d',?,'test')",
        vec![name.into(), default.into()]);
    db.execute(add("default",1)).await?; db.execute(add("custom",0)).await?;
    run_sqlite_migrations(&db).await?;
    db.execute(add("bot_policy",0)).await?;
    assert!(db.execute(add("bot_policy",0)).await.is_err());
    assert!(db.execute(add("other-default",1)).await.is_err());
    assert!(db.execute(add("other-custom",0)).await.is_err());
    run_sqlite_migrations(&db).await?;
    assert_eq!(db.query(DbStatement::new("SELECT id FROM permission_profiles")).await?.len(),3);
    Ok(())
}
```
- [ ] **2.2** `cargo test -p bcs-db-migrations bot_policy_has_its_own_slot`，预期第三条 INSERT 被旧唯一索引拒绝。MySQL 先在 `mysql_v20_prefix_upgrade_reports_the_complete_pending_tail` 断言 `Some(53)`、`21..=53`、`applied_versions=33` 和新文件名，运行 `cargo test -p bcs-admin mysql_v20_prefix_upgrade_reports_the_complete_pending_tail`，预期仍为 52。
- [ ] **2.3** SQLite 在 **51 未记录时** 执行事务：先用带 `with_transaction_u64_columns(["ok"])` 的单行 `SELECT CASE WHEN EXISTS (SELECT 1 FROM permission_profiles WHERE name='bot_policy') THEN NULL ELSE 1 END AS ok` 拒绝存量保留名，再用 `bcs_db_api::split_sql_statements` 加入下列 DDL。注册 `SqliteMigration { version:51, name:"bot_policy_profile" }`，checksum 按 49 分支增加 `include_bytes!("../../../../migrations/sqlite/051_bot_policy_profile.sql")`。不改 `schema.rs` 旧初始化；保留原索引名，事务完成但历史未写时，未开放新写入，重做索引可收敛。
```sql
DROP INDEX IF EXISTS uk_profile_bot_env_default;
CREATE UNIQUE INDEX uk_profile_bot_env_default ON permission_profiles(
  bot_id, env, is_default, CASE WHEN is_default=0 AND name='bot_policy' THEN 1 ELSE 0 END
) WHERE status='active';
```
- [ ] **2.4** MySQL 用一个 ALTER 原子交换索引，保留现有 `status` 维度，不给 `is_default=1` 开第二个槽位。`bot_policy_slot` 只作生成列，不进入业务 INSERT 或 JSON。检查已有 `SELECT *` 按列名解码。在停写窗口执行，库中保留名检查和生成表达式采用同一字节比较。
```sql
ALTER TABLE permission_profiles
  DROP INDEX uk_profile_bot_env_default,
  ADD COLUMN bot_policy_slot TINYINT GENERATED ALWAYS AS
    (CASE WHEN is_default=0 AND CAST(name AS BINARY)=CAST('bot_policy' AS BINARY)
          THEN 1 ELSE 0 END) VIRTUAL,
  ADD UNIQUE KEY uk_profile_bot_env_default(bot_id,env,is_default,status,bot_policy_slot);
```
- [ ] **2.5** `M/src/migrate/bot_policy.rs` 新增 `pub(super) async fn needs_ddl(db: &dyn DbPlugin) -> anyhow::Result<bool>`。在 `apply_mysql_migration` 仅为这个新版本调用。执行前查 `information_schema.columns` 和 `statistics` 的当前库、表、生成列类型/表达式、唯一性与索引顺序，检查保留名称；只有完整旧形态执行 DDL，完整目标形态且无版本记录时只走原有历史写入，半成品或名称冲突报错。已记录版本走原 checksum 机制，不误拒正常策略。`--emit-sql` 的外部执行者也须先跑以下检查；在 `migrations/README.md` 写明第一条查询返回非空停止，禁止直接导入现有模板。`migrate.rs` 只添加模块与调用，保持 ≤1,000 行。
```sql
SELECT id FROM permission_profiles
WHERE CAST(name AS BINARY)=CAST('bot_policy' AS BINARY) LIMIT 1;
SELECT index_name, non_unique, seq_in_index, column_name FROM information_schema.statistics
WHERE table_schema=DATABASE() AND table_name='permission_profiles'
  AND index_name='uk_profile_bot_env_default' ORDER BY seq_in_index;
```
- [ ] **2.6** 两份 SQLite 枚举追加 `(50, "bot_policy_profile", "sqlite")`（按原类型转 String），pending 数量为 50，升级范围 `30..=50`。`tests.rs` 已 998 行，新增用例只放新文件。更新其他尾号断言和 MySQL `1..=53`、`mysql[52]`、全链 53、从 050 补尾 3（含 `verify_cleanup` 参数）；退休用例 SQLite `tail_applied=3`、`history_tail=2`，逐条检查 49、50，不删掉 49 的断言。保留 MySQL 指定 `--to 50` 历史断言。
- [ ] **2.7 绿灯：** `cargo test -p bcs-db-migrations && cargo test -p bcs-admin migrate`，应发现新用例且离线用例通过。真实 MySQL 验收按 T11，未跑不得称全链通过。提交 `feat(bcs): reserve a separate non-default bot policy slot`。

### Task 3: 禁止策略被当作运行时模板使用
**Files:**
- Modify: `API/src/port/repo/{permission_profile,edge_grant}.rs`、`S/bcs-edge-permission-store/src/{profiles,edge_grants,requests,connect_write,memory}.rs`、`S/bcs-bot-store/src/{memory_edge_grants,memory_permission_profile}.rs`。
- Test: `S/bcs-edge-permission-store/tests/{authority_runtime_isolation,conformance_memory,conformance_edge_grant,directed_edges}.rs`、`S/bcs-edge-permission-store/src/memory_tests.rs`、`S/bcs-edge-permission/src/tests/admission.rs`、`C/src/contract/repo/permission_profile.rs`。
**Interfaces:** 在 `PermissionProfileRepoPort` 增加 `async fn policy_profile_ids(&self, ids: &[u64]) -> ServiceResult<std::collections::HashSet<u64>>`，只返回其中属于保留策略的 ID；不支持时由 trait 默认实现返回 `InternalError`，生产实现均显式实现。`WeakMemoryPermissionProfileRepo` 升级失败传播错误。只隔离 `GrantKind::PermissionProfile` 和 `RequestKind::PermissionProfile` 的策略引用，不能过滤同数字的 `Rules`。
- [ ] **3.1 红灯：** `authority_runtime_isolation.rs` 使用已有 `fixture`、`owner_edge`。将误引用同时从 SQL 直插，以证明写端防护不是唯一屏障；另以相同 ID 建 `rules` 正向对照。`cargo test -p bcs-edge-permission-store --test authority_runtime_isolation bot_policy`，预期当前通用插边成功而断言失败。
```rust
#[tokio::test]
async fn bot_policy_is_not_a_runtime_profile() {
    let f = fixture().await;
    f.db.execute(bcs_db_api::DbStatement::new("INSERT INTO permission_profiles(id,bot_id,env,name,rules_template,digest,is_default,created_by) VALUES(99,'bot_target','dev','bot_policy','{}','d',0,'alice')")).await.unwrap();
    let edge = bcs_domain::edge_permission::EdgeGrant {
        grant_kind: bcs_domain::edge_permission::GrantKind::PermissionProfile,
        grant_ref_id:99, ..owner_edge(HUMAN, ENV)
    };
    assert!(f.store.insert_grant(edge).await.is_err());
    f.db.execute(bcs_db_api::DbStatement::new("INSERT INTO edge_grants(env,from_id,to_id,grant_kind,grant_ref_id) VALUES('dev','human_operator','bot_target','permission_profile',99)")).await.unwrap();
    assert!(!f.store.is_authorized(HUMAN,BOT,ENV).await);
    assert!(f.store.list_active_grants(HUMAN,BOT,ENV).await.is_empty());
}
```
- [ ] **3.2** SQL `list_active_grants` 将 `FROM edge_grants` 别名设为 `g`，在现有关系和状态谓词内加反查排除策略 ID（含已失效的保留行），保留正常非默认和已有 wrong-ref 合同。`insert_grant` 与 Profile 申请 `insert` 在同一事务里验证目标 ID 不是策略再写，保留实际插入 ID/幂等查回。`upsert_revision` 按数据库中原始行的名称而非输入名称防护，用锁定校验 + UPDATE、拒绝而非伪成功。Connect 的 `push_approval_edge` 继续在事务中验证目标活跃 default；定向管理继续只选默认。下例为 SQLite 条件，MySQL 保留索引定位 `p.id` 并对保留名做二进制比较。
```sql
AND (g.grant_kind = 'rules' OR
    (g.grant_kind = 'permission_profile' AND NOT EXISTS (
      SELECT 1 FROM permission_profiles p
      WHERE p.id = g.grant_ref_id AND p.name = 'bot_policy')))
```
- [ ] **3.3** Memory 用共享 Profile 分配器查 ID，不以请求的 `name` 为准。普通插边、直接申请、两个原子 Connect 的 `approval_edges` 都在写入前一次性校验，防止只写出第一条。`list_active_grants` 先复制候选、释放 `grants` 读锁，再批量过滤；接口无 `Result` 时记错且不返回无法判定的模板。连接请求仓储未接 Profile 且请求需鉴别时拒绝；纯 Connect 请求无额外查表。补同一批同时存在无关合法边的隔离用例。
```rust
let ids: Vec<u64> = candidates.iter().filter(|g| g.grant_kind == GrantKind::PermissionProfile)
    .map(|g| g.grant_ref_id).collect();
if !ids.is_empty() {
    match self.profiles.policy_profile_ids(&ids).await {
        Ok(policy) => candidates.retain(|g| g.grant_kind != GrantKind::PermissionProfile || !policy.contains(&g.grant_ref_id)),
        Err(e) => { tracing::warn!(error=%e, "profile classification failed");
                    candidates.retain(|g| g.grant_kind == GrantKind::Rules); }
    }
}
```
- [ ] **3.4** 测试伪造通用模板更新不会覆盖策略、申请被拒、异常边不能出现在 `build_authz_context`；`default` 为 `[]` 时保持 ID/摘要不变。补齐只有 `edge_grants` 的精简测试库所需 `permission_profiles` 结构，不放宽 `run_edge_grant_repo_contract` 对合法边、非好友边的断言。
- [ ] **3.5 绿灯：** `cargo test -p bcs-edge-permission-store -p bcs-edge-permission -p bcs-bot-store --no-fail-fast`，关注 `authority_runtime_isolation`、`conformance_memory`、`directed_edges`、Connect 原子回滚与日志。提交 `fix(bcs): isolate bot policies from runtime grants and template edits`。

### Task 4: 策略只读查询、Owner 首次读取和存量回填
**Files:**
- Create: `S/bcs-edge-permission/src/bot_policy.rs`、`S/bcs-edge-permission-store/src/{bot_policy,bot_policy_sql,bot_policy_backfill}.rs`、`M/src/{bot_policy,bot_policy_tests}.rs`。
- Modify: `S/{bcs-edge-permission,bcs-edge-permission-store}/{src/lib.rs,CONTEXT.md,Cargo.toml}`（测试依赖 `bcs-db-migrations`）、`M/{Cargo.toml,src/main.rs,src/bot_authority.rs}`、`Cargo.lock`、`migrations/README.md`。
- Test: 新建 `S/bcs-edge-permission/tests/conformance_bot_policy.rs`、`S/bcs-edge-permission-store/tests/{conformance_bot_policy,bot_policy_sql}.rs`、`M/src/bot_policy_tests.rs`。
**Interfaces:** `BotPolicyCore::new(repo: Arc<dyn BotPolicyRepoPort>) -> Self`、`DbBotPolicyStore::new(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor, env: String) -> Self` 分别实现 T1 Core 和 Repo 并在 crate 根导出。`bot_policy_sql` 提供 `facts_statement(flavor: DbSqlFlavor, env: &str, ids: &[String]) -> DbStatement`、`decode_facts(rows:&[DbRow]) -> ServiceResult<Vec<BotPolicyFact>>` 和 `seed_statement(flavor:DbSqlFlavor,env:&str,ids:&[String]) -> DbStatement`，仅 Store 用于组装调用方事务。Core 不接触 DB。

- [ ] **4.1 红灯：** 两个 `conformance_bot_policy` 分别在真实 SQLite 库调用 T1 的 `bcs_test_support::contract::repo::bot_policy::bot_policy_repo_port_contract_tests` 和 `bcs_test_support::contract::core::bot_policy::bot_policy_core_service_contract_tests`。另以未初始化主体覆盖首次读和直接关。`cargo test -p bcs-edge-permission-store -p bcs-edge-permission --test conformance_bot_policy` 预期缺 Store/Core。
```rust
#[tokio::test]
async fn public_is_only_an_initializer() {
    use bcs_db_api::{DbPlugin,DbSqlFlavor,DbStatement};
    use bcs_service_api::{port::repo::bot_policy::BotPolicyRepoPort,types::bot_policy::*};
    let db=std::sync::Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    db.execute(DbStatement::new("INSERT INTO bcs_bots(bot_uuid,env,name,visibility) VALUES('b','dev','B','public'),('c','dev','C','public')")).await.unwrap();
    let repo=bcs_edge_permission_store::DbBotPolicyStore::new(db.clone(),DbSqlFlavor::Sqlite,"dev".into());
    assert!(repo.facts(&["b".into()]).await.unwrap().is_empty());
    assert_eq!(repo.ensure("b").await.unwrap(),PolicyWrite::Saved(true));
    for id in ["b","c"] {
        let c=PolicyChange{id:id.into(),actor:"alice".into(),value:false};
        assert_eq!(repo.save(&c).await.unwrap(),PolicyWrite::Saved(false));
        assert_eq!(repo.ensure(id).await.unwrap(),PolicyWrite::Saved(false));
    }
    assert_eq!(db.query(DbStatement::new("SELECT id FROM permission_profiles WHERE name='bot_policy'")).await.unwrap().len(),2);
}
```
- [ ] **4.2** `facts` 与 `blocking` 不准调用 `ensure`。Core 排序去重、按 100 分批，Repo 拒绝超限。每批一条参数化查询；只要一批失败或发现重复/越界行，整批报错。`decode_facts` 逐行调用 T1 `policy_value`，损坏对象报服务错误。MySQL 对 `env`、完整 ID、名称、状态和类型使用可索引等值条件加二进制残余校验。下例单键，批量替换 IN 内的占位符，不插入用户文本。
```sql
SELECT b.bot_uuid,p.rules_template
FROM bcs_bots b JOIN permission_profiles p ON p.env=b.env AND p.bot_id=b.bot_uuid
WHERE b.env=? AND b.bot_uuid IN (?) AND b.actor_kind='bot' AND b.is_deleted=0
  AND p.name='bot_policy' AND p.is_default=0 AND p.status='active'
ORDER BY b.bot_uuid;
```
```rust
let mut keys=ids.to_vec(); keys.sort_unstable(); keys.dedup();
let mut out=Vec::with_capacity(keys.len());
for batch in keys.chunks(POLICY_BATCH) {
    let mut seen=std::collections::HashSet::new();
    for row in self.repo.facts(batch).await? {
        if batch.binary_search(&row.id).is_err() || !seen.insert(row.id.clone()) {
            return Err(ServiceError::InternalError("invalid bot_policy result set".into()));
        }
        out.push(row);
    }
}
Ok(out)
```
- [ ] **4.3** `ensure` 作一次窄预读，决定是否追加条件 INSERT。`DbPlugin::transaction` 无 Rust 回调：事务内先锁定 `env,bot_uuid,actor_kind='bot',is_deleted=0` 的存活 Bot（MySQL `FOR UPDATE`；SQLite 写事务），下列绑定强制消费一行。零行返回 `Missing`，不可继续初始化。锁内核对策略：已有记录不读可见性、不发 UPDATE；缺失才补，并发初始化输家读胜者结果。预读命中但锁内失效则不复用旧记录。
```rust
let step=steps.len();
steps.push(DbTransactionStep::Query(guard_statement)); // 成功返回 1 AS ok
steps.push(DbTransactionStep::Query(DbStatement::with_transaction_params(
    "SELECT ? AS checked_guard", vec![DbTransactionParam::query_result(step,0,"ok")])));
```
- [ ] **4.4** `seed_statement` 只用于初始化。在 Rust 中生成 `yes=merge_policy(None,true)?`、`no=merge_policy(None,false)?` 两份确定的 JSON 文本，按其原始字节算 `mapping::sha256_hex`。参数依次为两份文本、两个摘要、环境、ID。用实际注册行，不能用注册请求缺省值。MySQL 对 `visibility` 使用 `CAST(b.visibility AS BINARY)=CAST('public' AS BINARY)`；已有策略适用字节精确键。缺失并发由同一 Bot 锁串行化，禁止用 `REPLACE` 或覆盖式 upsert。对 GET 回读一行，核验布尔并返回 `Saved(v)`；回填场景按本批完整 ID 核对每行。以下 SQL 供 SQLite，批量时使用相同的 IN 分批规则。
```sql
INSERT INTO permission_profiles
  (bot_id,env,name,is_default,status,rules_template,revision,digest,created_by,updated_by)
SELECT b.bot_uuid,b.env,'bot_policy',0,'active',
       CASE WHEN b.visibility='public' THEN ? ELSE ? END,1,
       CASE WHEN b.visibility='public' THEN ? ELSE ? END,'system','system'
FROM bcs_bots b LEFT JOIN permission_profiles p ON p.env=b.env AND p.bot_id=b.bot_uuid
  AND p.name='bot_policy' AND p.is_default=0
WHERE b.env=? AND b.bot_uuid IN (?) AND b.actor_kind='bot' AND b.is_deleted=0 AND p.id IS NULL;
```
- [ ] **4.5** `save` 不调用 `ensure`。预读当前 JSON、版本和 ID，计算只改一个键的文本和摘要。事务先按 GET 的条件锁定存活 Bot，再锁策略，逐一校验原状态、ID、revision 和原始字节。无策略时显式插入 Owner 请求值（即使为 false），已有记录用 `ExecuteChecked(1)` 做版本 CAS；同值跳过 UPDATE 仍需锁内核对。两种写均在事务内回读真实值，显式修改人取认证用户，禁止截断。`deleted` 只能经 T6 的新注册路径重置；存活 Bot 与墓碑策略并存是完整性错误，不能被 GET、回填或 PATCH 静默复活。
```sql
UPDATE permission_profiles SET rules_template=?, revision=revision+1,
  digest=?, updated_by=?, gmt_modified=CURRENT_TIMESTAMP
WHERE id=? AND env=? AND bot_id=? AND name='bot_policy' AND is_default=0
  AND status='active' AND revision=?;
```
- [ ] **4.6** 仅已确定回滚的 Profile 并发更新可重新合并一次，再冲突为 `Conflict`，与 Owner 变更无关。连接、超时、解析、越界和未知结果直接报错。0/1/100/101/256 个 ID 分别 0/1/1/2/3 次批读；注入末批故障、损坏 JSON、空对象、显式 false、其他键更新、首次 GET 与 GET/PATCH 竞争。用原文写入 T1 两种重复键，断言 GET/PATCH/事实读取均返回错误，原文、版本与审计不变。
- [ ] **4.7 红灯：** `M/src/bot_policy_tests.rs` 用 `#[cfg(test)] #[path="bot_policy_tests.rs"] mod tests;` 挂到 `M/src/bot_policy.rs`，在迁移后临时 SQLite 插入 101 个 Bot、新旧环境同名、Human、已删除和已有显式 false。预期 dry-run 零写，apply 两页，只补缺失，二次运行 0 条。新建 `DbBotPolicyStore::backfill_page(&self, after_id:u64, apply:bool) -> ServiceResult<BackfillPage>`，`BackfillPage { next_id:Option<u64>, scanned:usize, missing:usize, inserted:usize, invalid:usize }` 仅供维护命令和 T11 的 SQLite 启动流程使用。先 `cargo test -p bcs-admin bot_policy`，预期缺入口。
```rust
// repo 是绑定测试环境的 DbBotPolicyStore；恰好 101 个存活实体，其中 1 个已有策略。
let first=repo.backfill_page(0,false).await.unwrap();
assert_eq!((first.scanned,first.inserted),(100,0));
let one=repo.backfill_page(0,true).await.unwrap();
let two=repo.backfill_page(one.next_id.unwrap(),true).await.unwrap();
assert_eq!(one.inserted+two.inserted,100);
assert_eq!(repo.backfill_page(0,true).await.unwrap().inserted,0);
```
- [ ] **4.8** 在 `bcs-admin` 新增 `bot-policy backfill` 子命令，默认只检查，写入须同时 `--apply --maintenance`。复用 `bot_authority.rs` 的 `open_governance_db`、`GovernanceDb::{plugin,flavor}`（改为 crate 可见）和进程环境，`bcs-edge-permission-store` 从 dev 移至正常依赖，CLI 不拼 SQL。按 `bcs_bots.id > ? ORDER BY id LIMIT 100` 游标及固定环境分页，先确定存活实体名单，再用 T1 验证原始 JSON，重复授权键等计入 `invalid`，含异常的页不做任何写入，调用方报错终止；对缺失的 ID 排序、事务锁行、执行一条条件 INSERT SELECT、批量复核。其余 ID 不写。整页异常回滚并停止，输出环境、游标、计数，不记录隐私内容。停写窗口内从头重跑无覆盖，检查 `missing=0, invalid=0` 后才允许切流。新安装空库检查为零；SQLite 和 MySQL 均跑。以下只展示隔离测试库命令，不连接线上。

```bash
cargo run -p bcs-admin -- bot-policy backfill --sqlite-path "$TEST_DB"
cargo run -p bcs-admin -- bot-policy backfill --sqlite-path "$TEST_DB" --apply --maintenance
cargo run -p bcs-admin -- bot-policy backfill --sqlite-path "$TEST_DB"
```
- [ ] **4.9** 在 `bot_policy_backfill.rs` 为 `DbBotPolicyStore` 封装 `pub async fn initialize_missing(&self) -> ServiceResult<()>`，仅供 SQLite 启动。覆盖空库、重复调用、跨页、半途失败后重启及非法记录阻止启动。CLI 仍区分 dry-run 与 `--apply --maintenance`。
```rust
for apply in [true, false] {
    let mut after = 0;
    loop {
        let page = self.backfill_page(after, apply).await?;
        if page.invalid > 0 || (!apply && page.missing > 0) {
            return Err(ServiceError::InternalError("incomplete bot policy backfill".into()));
        }
        let Some(next) = page.next_id else { break };
        if next <= after { return Err(ServiceError::InternalError("invalid backfill cursor".into())); }
        after = next;
    }
}
Ok(())
```
- [ ] **4.10 绿灯：** `cargo test -p bcs-edge-permission-store --test conformance_bot_policy --test bot_policy_sql && cargo test -p bcs-edge-permission --test conformance_bot_policy && cargo test -p bcs-admin bot_policy`。实际验证单页至多一次扫描、一次批查、一次锁、一次种子写和一次检查，不串行逐 Bot 查库。提交 `feat(bcs): initialize missing policies once and batch backfill live bots`。

### Task 5: Memory 与 SQL 同义，重启和重连不改策略
**Files:**
- Create: `S/bcs-bot-store/src/memory_bot_policy.rs`、`S/bcs-bot-store/tests/conformance_bot_policy.rs`。
- Modify: `S/bcs-bot-store/src/{memory,memory_permission_profile,memory_profile,memory_identity_ops,memory_runtime_ops,memory_control_plane,memory_registration_create,memory_registration_ownership,memory_provider_reactivation,memory_bot_repo_port,memory_agent_bots}.rs`、`S/bcs-bot-store/{CONTEXT.md,Cargo.toml}`（启用 `serde_json` 的 `raw_value`）、`Cargo.lock`。
- Test: `S/bcs-bot-store/tests/{memory_agent_restart,memory_profile_concurrency,memory_authority}.rs`。
**Interfaces:** `MemoryBotRepo` 实现 T1 `BotPolicyRepoPort`，沿现有 `resolve_env()` 环境约束；`pub fn policy_write_gate(&self) -> Arc<tokio::sync::Mutex<()>>` 返回同一把 `record_write_lock` 的克隆。`facts` 在持锁调用时不得再次获取 `record_write_lock`。`MemoryProfileState` 在原 `records`、`next_id` 上新增按 `(env, bot_id)` 索引的 `active_policy`，与 `active_default` 分离。
- [ ] **5.1 红灯：** 驱动用 `tempfile::tempdir()` 隔离。`cargo test -p bcs-bot-store --test conformance_bot_policy` 预期缺失 Repo 实现。`memory_agent_restart.rs` 另测真值和显式撤销两条路径，分别在普通、限定组织、Streaming 重连下重建 Repo，不能依赖上一实例内存。

```rust
#[tokio::test]
async fn conformance_bot_policy_memory() {
    use bcs_bot_store::MemoryBotRepo;
    use bcs_service_api::{BotCapabilities,BotRepoPort};
    use bcs_test_support::contract::repo::bot_policy::bot_policy_repo_port_contract_tests;
    let dir = tempfile::tempdir().unwrap();
    let repo = MemoryBotRepo::with_base_dir(dir.path().into());
    repo.register_with_owner_and_token("b".into(), BotCapabilities {
        name:Some("B".into()), visibility:"protected".into(), ..Default::default()
    },"alice","fixture").await.unwrap();
    bot_policy_repo_port_contract_tests(&repo,"b").await;
}
```
- [ ] **5.2** 在 `memory.rs` 挂 `#[path="memory_bot_policy.rs"] mod bot_policy;`，将 `record_write_lock` 及构造改成 `Arc<Mutex<()>>`。在 `memory_permission_profile.rs` 使用共享分配器和索引操作 `PermissionProfile`，新增 `pub(super) fn policy_record(&self, env:&str, id:&str) -> ServiceResult<Option<&PermissionProfile>>`，缺索引为 None，坏指针/错身份报错。`facts` 批量读取存活身份和策略，不读可见性或范围，不初始化。`ensure`、`save` 取以下相同锁序；`ensure` 已存在立即返回，缺失时按当前有效注册的原始可见性初始化；`save` 始终用显式布尔值。

```rust
pub fn policy_write_gate(&self) -> std::sync::Arc<tokio::sync::Mutex<()>> {
    std::sync::Arc::clone(&self.record_write_lock)
}
// 保存期间只核对注册和策略；不再读取 authority。
let _record = self.record_write_lock.lock().await;
let mut profiles = self.profiles.write().await;
let bots = self.bots.read().await;
let deleted = self.deleted_bot_ids.read().await;
```
- [ ] **5.3** 在 `StoredBotProfile` 增加 `#[serde(default, deserialize_with="read_policy", skip_serializing_if="Option::is_none")] pub(super) bot_policy: Option<PermissionProfile>`，不向 `BotCapabilities`、公开 AgentCard 或注册请求增加字段。读写持久记录时校验 `record.bot_id`、`registration_env`、策略名称、环境、类型和状态。进程内 ID 是共享分配器的键，冷恢复用新的进程内 ID，不用磁盘值覆盖别的模板。首次配置无完整文件但有真实活体时，复用 `capabilities_record` 的生成方式，在拿内层锁前取所需快照；不得把不存在的 Bot 变为已注册。`read_policy` 用 `Box<serde_json::value::RawValue>` 接收原始 Profile，先反序列化仅含 `rules_template: Box<serde_json::value::RawValue>` 的辅助结构，将其 `.get()` 交给 `policy_value`，再从原文解出 `PermissionProfile`。只有字段缺失才为 None；显式 null、重复键或损坏数据不可吞错重写。用真实 `bot.json` 原文测试（勿先构造 `Value`）。核对所有直接序列化点：

```bash
rg -n 'StoredBotProfile \{|PersistedCapabilities \{|write_stored_profile|write_profile_bytes|serde_json::to_vec' crates/services/bcs-bot-store/src/memory*.rs
```
- [ ] **5.4** 新注册按 `initial_usage` 设置初值。重连（含 `connect_or_promote_streaming_impl`）先还原匹配记录，不能先写默认值。挂载有效注册前用原始可见性原子补齐历史缺记录。`facts/ensure/save` 同时支持热注册和有证明的冷注册：复用 `memory_agent_bots.rs` 的存活语义，仅查指定 ID，排除墓碑、错环境和无注册证明文件，坏数据报错。驱逐后已装载的策略仍有效，冷写保留磁盘中的注册信息。不要持有 `bots/deleted` 锁重入读取 helper；在记录写锁内先取得快照，再按锁序发布，落盘成功后不再 await。

```rust
// 目标必须仍是存活的实体 Bot；不存在时返回 PolicyWrite::Missing。
// staged 是在锁内更新过目标键、revision、digest 的 MemoryProfileState 副本。
stored.bot_policy = staged.policy_record(&env, &change.id)?.cloned();
self.write_stored_profile(&change.id, &stored).await?;
*profiles = staged;
```
- [ ] **5.5 绿灯：** `cargo test -p bcs-bot-store --test conformance_bot_policy --test memory_agent_restart --test memory_profile_concurrency --test memory_authority --test open_check_in_visibility`。固定 token、avatar、AgentCard 和其他键不变；注入临时文件写失败和取消，旧内存、旧文件均保留。切换可见性前后布尔值不变。覆盖先 PATCH false、两次 GET、冷注册授权、驱逐后读写、跨环境和损坏文件。重启不得由文件恢复管理边。提交 `feat(bcs): persist memory bot policies with the owning registration`。

### Task 6: 所有新注册同步初始化，注销和同 ID 复活隔离
**Files:**
- Modify: `S/bcs-edge-permission-store/src/authority/lifecycle.rs`、`S/bcs-bot-store/src/{persistent_repo/retirement,persistent_repo/mod,persistent_repo/bot_repo_port,persistent_repo/registry_storage,persistent_repo/registration_create,persistent_repo/registration_ownership,bot_provider_storage,bot_provider_reactivation,memory_retirement,memory_provider_reactivation,memory_profile,memory_bot_repo_port,memory_registration_ownership,memory_registration_create,memory_identity_ops}.rs`。
- Test: `S/bcs-bot-store/tests/common/{authority_lifecycle,authority_lifecycle_registration,authority_lifecycle_reactivation,authority_lifecycle_retirement}.rs`、`C/src/contract/bot_registration_chain.rs`、`S/bcs-bot-store/tests/{registration_create,bot_provider_storage}.rs`、`S/bcs-bot-store/tests/{memory_retirement_atomicity,authority_lifecycle,memory_agent_restart}.rs`、`S/bcs-bot-store/src/memory_provider_registration_tests.rs`。
**Interfaces:** 新增 `lifecycle::retire_bot_policy_statement(flavor: DbSqlFlavor, env: &str, bot_id: &str) -> DbStatement`。保持现有所有权初始化、版本、审计和转交流程不变；只处理策略的注册生命周期。
- [ ] **6.1 红灯：** 在 `provider_reactivation_replaces_registration_and_authority` 退休前授权，恢复后验证新初值。保留原所有权版本 `Some(1)` 和审计断言；测试库 Profile 索引与 T2 对齐。`cargo test -p bcs-bot-store --test authority_lifecycle provider_reactivation` 应先暴露缺少新策略或旧值残留。

```rust
use bcs_service_api::{port::repo::bot_policy::BotPolicyRepoPort, types::bot_policy::*};
let policy = bcs_edge_permission_store::DbBotPolicyStore::new(
    fixture.db.clone(), fixture.flavor, resolve_env());
let grant = PolicyChange { id:"provider-reactivate".into(), actor:"old-owner".into(), value:true };
assert_eq!(policy.save(&grant).await.unwrap(), PolicyWrite::Saved(true));
// 原有注销和恢复步骤之后，新的 protected 注册应已初始化为 false。
assert_eq!(policy.facts(&[grant.id.clone()]).await.unwrap(), vec![BotPolicyFact{id:grant.id,granted:false}]);
```
- [ ] **6.2** 新增 `register_public_has_policy_before_owner_get`：分别通过严格注册、带 Owner 的注册、旧注册首次 INSERT、Provider 普通/管理/A2A 创建，验证首次群资格读取前已存在策略，`public` 为 true，非公开为 false。禁止把注册时创建默认模板的公共 helper 当作新注册的判据：默认模板也可能由加好友触发。沿用 T4 `seed_statement`，放在物理 Bot 插入之后、原事务完成之前，确认每个新注册恰有一条正确策略；新注册遇到残留 active 记录必须阻断，不能静默接受旧值。单条 INSERT 入口改为同一事务，保持重复注册的身份冲突分类。普通 UPDATE、重连、所有权补建不触发初始化。同步更新注册 fixture 中 Profile 数量与“恰有一条默认模板”的分类断言，不把策略算入 default。测试失败注入：种子写失败，注册、绑定、Owner、策略和审计均不部分提交。

```rust
let ids = [bot_id.to_string()];
steps.push(DbTransactionStep::ExecuteChecked {
    statement: bcs_edge_permission_store::bot_policy_sql::seed_statement(flavor,env,&ids),
    expected_affected_rows:1,
});
```
- [ ] **6.3** 普通和 Provider 的 `tombstone_bot_statement`、`delete_provider_bot`、`soft_delete_in_db` 全部在原事务内失效策略。只有墓碑成功才能清理运行时映射；不撤销普通模板或好友边。使用 `{}` 的实际 SHA-256，保留 ID 防止历史异常引用变成运行时授权。

```sql
UPDATE permission_profiles SET status='deleted',rules_template='{}',digest=?,
  revision=revision+1,updated_by='system',gmt_modified=CURRENT_TIMESTAMP
WHERE env=? AND bot_id=? AND name='bot_policy' AND is_default=0 AND status='active';
```
- [ ] **6.4** 复活沿用既有 binding → Bot 锁序和 `is_deleted=1` 的 `ExecuteChecked`。在同一注册事务内，将同键 `deleted` 策略按状态和 Profile revision 条件改回 active，复用原 ID、递增 revision、按新注册可见性重建 JSON 与摘要，不恢复旧键；无历史行则 `seed_statement`。异常残留 active 或条件更新失败须整笔回滚。不变更群或会话成员关系。
- [ ] **6.5** Memory `revoke_disk_registration` 同一次原子替换移除 `registration_env` 和 `bot_policy`。`memory_retirement` 和 `soft_delete` 按 T5 锁序暂存失效标记并清空对象、持久化成功后发布；`memory_provider_reactivation` 在新注册文件中保存新初值。心跳过期或普通断开不等于注销。
- [ ] **6.6 绿灯：** `cargo test -p bcs-bot-store --test authority_lifecycle --test memory_retirement_atomicity --test memory_agent_restart --test conformance_bot_authority && cargo test -p bcs-bot-store --lib`。核对重复注销和新旧 Owner 现有授权行为。连续做两轮「开启 → 注销 → 同 ID 复活」，每轮以新注册的 `visibility` 为初值，分别覆盖 true→false 和 false→true，旧策略 ID 的异常边始终不可用，不撞 deleted 唯一键。提交 `fix(bcs): reset bot policies atomically across registration lifecycles`。

### Task 7: 独立 Owner Policy Service、GET 和 PATCH
**Files:**
- Create: `API/src/application/v1/bot_policy.rs`、`A/bcs-app-bot/src/bot_policy.rs`、`H/src/v1/openapi/{dto,routes}/bot_policy.rs`、`api-contracts/v1/openapi/bot-policy.yaml`。
- Modify: `API/src/application/v1/mod.rs`、`A/bcs-app-bot/src/lib.rs`、`H/src/v1/{common/state,openapi/mod,openapi/dto/mod,openapi/routes/mod}.rs`、`api-contracts/{README.md,v1/openapi.yaml}`。
- Test: `C/src/contract/application/{mod,bot_policy}.rs`、`A/bcs-app-bot/tests/{conformance_bot_policy_service,authority_cutover}.rs`、`H/tests/{bot_routes,bot_routes/policy}.rs`、`tests/openapi/{test_contract,test_bot_v1_contract}.py`。新增模块 `bot_policy` 与独立测试 `policy.rs`；原 Bot 投影、DTO 和 mine 查询不改。
**Interfaces:** `BotPolicyServiceImpl::new(registry:Arc<dyn BotRegistryCoreService>, authority:Arc<dyn BotAuthorityPort>, policy:Arc<dyn BotPolicyCoreService>) -> Self`。对外只暴露 `BotPolicyService`。`ApiState::with_bot_policy_service(self, service:Arc<dyn BotPolicyService>) -> Self`，未接线时返回内部错误，不伪造默认值。
- [ ] **7.1 红灯：** 在 `test_bot_v1_contract.py` 使用已有 `_operation`、`_success_data`，在 `BOT_OPERATIONS` 和 `test_contract.py` 的固定集合分别加两项。`python3 -m pytest -q tests/openapi/test_bot_v1_contract.py -k policy` 预期找不到 path。普通 PATCH 字段集合测试不添加新键。

```python
def test_policy_is_separate_from_bot_and_mine():
    bot = "/openapi/v1/collaboration/bots/{bot_id}"
    key = "allow_public_workflow_usage"
    for method in ("get", "patch"):
        op = _operation(method, bot + "/policy")
        data = _success_data(op)
        assert set(data["required"]) == set(data["properties"]) == {"bot_id",key}
        assert data["properties"][key]["type"] == "boolean"
    body = _operation("patch", bot + "/policy")["requestBody"]["content"]["application/json"]["schema"]
    assert body["required"] == [key] and body["additionalProperties"] is False
    assert key not in _operation("patch", bot)["requestBody"]["content"]["application/json"]["schema"]["properties"]
    assert key not in _contract()["components"]["schemas"]["PhysicalBot"]["properties"]
```
- [ ] **7.2** 在 V1 契约导出 `application::v1::bot_policy`。GET 无请求体。PATCH 只收单个已知布尔字段的对象，见 7.6；应用层不接 HTTP 类型或请求指定的用户、env。

```rust
use super::{AuthenticatedCaller, ApplicationError};
#[derive(Debug,Clone)]
pub struct GetBotPolicy { pub caller:AuthenticatedCaller, pub bot_id:String }
#[derive(Debug,Clone)]
pub struct PatchBotPolicy { pub caller:AuthenticatedCaller, pub bot_id:String, pub allow_public_workflow_usage:bool }
#[derive(Debug,Clone,PartialEq,Eq,serde::Serialize)]
pub struct BotPolicyView { pub bot_id:String, pub allow_public_workflow_usage:bool }
#[async_trait::async_trait]
pub trait BotPolicyService: Send + Sync {
    async fn get_policy(&self, query:GetBotPolicy) -> Result<BotPolicyView,ApplicationError>;
    async fn patch_policy(&self, command:PatchBotPolicy) -> Result<BotPolicyView,ApplicationError>;
}
```
- [ ] **7.3** 用 `authority_cutover.rs` 的 `Fixture`、`human_caller`、`grant_owner_edge`、`grant_manager_edge` 组装实际服务。`C` 中提供 `pub async fn bot_policy_service_contract_tests(service:&dyn BotPolicyService, owner:AuthenticatedCaller, manager:AuthenticatedCaller, id:&str)`，在 `conformance_bot_policy_service.rs` 调用。使用带策略的 public 测试主体和专门省略策略的存量主体；对 Manager 分别验证 GET 和 PATCH 均 403、未初始化行仍不存在。另测历史 Owner 版本 0 直接调用，不先 `mine`，兼容关闭时拒绝。

```rust
let query = |caller| GetBotPolicy { caller, bot_id:id.into() };
assert_eq!(service.get_policy(query(manager.clone())).await.unwrap_err().code(),"forbidden");
let patch = |caller| PatchBotPolicy { caller,bot_id:id.into(),allow_public_workflow_usage:false };
assert_eq!(service.patch_policy(patch(manager)).await.unwrap_err().code(),"forbidden");
assert!(service.get_policy(query(owner.clone())).await.unwrap().allow_public_workflow_usage);
let saved = service.patch_policy(patch(owner.clone())).await.unwrap();
assert!(!saved.allow_public_workflow_usage);
assert_eq!(service.get_policy(query(owner)).await.unwrap(),saved);
```
- [ ] **7.4** 先 `require_authenticated_user` 并验证完整 ID。GET 和 PATCH 分别调用一次 `require_owner`，包括命中已有策略的 GET。若权限返回 `Forbidden`，用 `registry.registered_bot_ids` 区分有效注册（含冷注册）与不存在；未命中时用 `registry.try_get` 识别 Human → 400 `invalid_bot_kind`，其他缺失 → 404 `bot_not_found`。权限或存储故障 → 5xx。不要用仅看热记录的 `ownership_governance_state` 前置拦截。`Saved(v)` 只投影 ID 和 v，`Missing` → 404，Profile `Conflict` → 409。未认证仍由入口拒绝。

```rust
let owner = self.authority.require_owner(&user.id, id).await;
if matches!(&owner, Err(ServiceError::Forbidden(_))) {
    let live = self.registry.registered_bot_ids(&[id.to_owned()]).await.map_err(map_service_error)?;
    if !live.contains(id) {
        if self.registry.try_get(id).await.map_err(map_service_error)?.is_some_and(|b| b.actor_kind == ActorKind::Human) {
            return Err(ApplicationError::invalid("invalid_bot_kind", "Physical Bot required"));
        }
        return Err(ApplicationError::not_found("bot_not_found", "Bot not found"));
    }
}
owner.map_err(map_authority_error)?;
let result = match requested { // None = GET，Some = PATCH
    None => self.policy.ensure(id).await,
    Some(value) => self.policy.save(&PolicyChange { id:id.to_owned(), actor:user.id.clone(), value }).await,
}.map_err(map_service_error)?;
```
- [ ] **7.5** 用计数代理包装真实权限接口：待接受时原 Owner 成功、接收人 403，撤销不变；接受或同步后新请求反转。用 barrier 将已鉴权 PATCH 暂停在 `save` 前，转交后继续，断言可成功且 `require_owner` 总计一次。另测驱逐后仍有授权可 GET/PATCH、重启后无授权 403、墓碑 404、故障 5xx；禁止从文件恢复权限。
- [ ] **7.6** 在 `openapi::protected_router` 内 `.merge(routes::bot_policy::router())`。沿用 `routes/bot.rs` 的 Path 拒绝、`AuthenticatedCaller`、`RequestId` 和 `Envelope::success(20_000,"OK",view,request_id.0)`，设置 `Cache-Control: no-store`。不注册匿名、internal 或 native browser 别名。`H/tests/bot_routes/policy.rs` 复用 `fixtures::HeaderVerifier`、`request`、`response_json`，覆盖 200、400、401、403、404、409、5xx、错误方法和空响应；`FakeBotService` 原接口不新增方法。用 `Result<Json<PatchBotPolicyRequest>, JsonRejection>` 映射非法输入到 `400 invalid_request`。直接传原始字节测试 `[]`、`[true]`、`[false]`、`{}`、重复键、未知键、混入普通字段、数字、字符串、null；断言不调用服务。显式覆盖 Axum 的 HEAD → GET 回落，已认证 HEAD 405，断言不调用 GET、不写入。

```rust
#[derive(Debug,serde::Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub enum PatchBotPolicyRequest { Set { allow_public_workflow_usage: bool } }
// 使用单个命名变体，只接受对象；不要先转 Value，否则重复键会被折叠。
Router::new().route("/bots/{bot_id}/policy", get(get_policy).patch(patch_policy)
    .head(|| async { axum::http::StatusCode::METHOD_NOT_ALLOWED }))
```
- [ ] **7.7** `openapi.yaml` 的 `/openapi/v1/collaboration/bots/{bot_id}/policy` 引用 `./openapi/bot-policy.yaml#/BotPolicyPath`，定义 `get_bot_policy`、`patch_bot_policy`，沿用 Human 控制面安全元数据和错误信封。GET 描述无记录时的原子初始化，PATCH 描述首次显式写入；示例中 `data` 只给 ID 与布尔键。更新六个普通操作之外的两个子资源操作清单。保留原 Bot 端点严格的请求和响应快照。

```yaml
PatchBotPolicyRequest:
  type: object
  additionalProperties: false
  required: [allow_public_workflow_usage]
  properties:
    allow_public_workflow_usage: {type: boolean}
```
- [ ] **7.8 绿灯：** `cargo test -p bcs-app-bot && cargo test -p bcs-api-http --test bot_routes && python3 -m pytest -q tests/openapi/test_bot_v1_contract.py tests/openapi/test_contract.py`。确认旧 `mine`、GET、PATCH 请求均不触发 `BotPolicyRepoPort`。提交 `feat(bcs): expose dedicated owner-only bot policy GET and PATCH`。

### Task 8: SQL 群提交检查精确增量，失败整笔回滚
**Files:**
- Create: `S/bcs-group-store/src/public_group_admission.rs`、`S/bcs-group-store/tests/bot_policy_commit.rs`。
- Modify: `S/bcs-group-store/{Cargo.toml,src/lib.rs,src/store_eventful.rs,src/store_writes.rs,src/provider_scope_guard.rs}`、`S/bcs-edge-permission-store/src/bot_policy_sql.rs`、`Cargo.lock`。`bcs-group-store` 只复用 `bcs-edge-permission-store` 的纯 SQL 构造器及批量解码函数（同 Bot 生命周期合成方向），不得让 Core 引入 Store。
- Test: `S/bcs-group-store/tests/{provider_scope,conformance_eventful_mutations}.rs`。
**Interfaces:** `MySqlGroupStore::with_public_group_admission(self) -> Self` 同时开启原 Provider guard，构造默认关闭仅保留给未装配的旧测试。`async fn append_admission(&self, steps:&mut Vec<DbTransactionStep>, ids:&[String]) -> ServiceResult<Vec<(usize,usize)>>` 返回需绑定的 `(query_step,last_row)`，`admission_denied(error:&DbError, checks:&[(usize,usize)]) -> bool` 精确判定。生产根在 T11 装配。使用现有 `ServiceError::ExistNonPublicBots { bots: Vec<(String,Option<String>)> }`。
- [ ] **8.1 红灯：** 先在 `provider_scope.rs` 用已有 `fixture` 和 `group`。分别运行 `cargo test -p bcs-group-store --test provider_scope bot_policy`、`cargo test -p bcs-group-store --test bot_policy_commit`；预期缺构造器，挂载空守卫后确认现有逻辑不能拦截公开但已关闭的 Bot。新增测试文件用迁移后的 SQLite、独立冷读 Store，覆盖 `new public`、`private→public`、`public→public`、`public→private→public`、仅 C 入群、拒绝 D、移出重邀 B、旧预检为真但已撤销。

```rust
#[tokio::test]
async fn bot_policy_blocks_legacy_publish_after_revocation() {
    let db = fixture().await;
    db.execute(DbStatement::new("UPDATE bcs_bots SET visibility='public' WHERE bot_uuid='local-bot'")).await.unwrap();
    db.execute(DbStatement::new(r#"INSERT INTO permission_profiles(bot_id,env,name,is_default,status,rules_template,revision,digest,created_by) VALUES('local-bot','scope-contract','bot_policy',0,'active','{"allow_public_workflow_usage":false}',1,'fixture','system')"#)).await.unwrap();
    let repo = store(&db).with_public_group_admission();
    repo.upsert(group("p","private","local-bot")).await.unwrap();
    assert!(matches!(repo.update_visibility("p","public").await,
        Err(ServiceError::ExistNonPublicBots { .. })));
    assert_eq!(store(&db).try_get("p").await.unwrap().unwrap().visibility,"private");
}
```
- [ ] **8.2** 版本化提交在 `let mut terminal = current` 之前保存原状态，`apply_db_group_mutation_candidate` 之后取目标。只允许 `Participant::is_bot()` 的完整 ID，Driver 计入，删除传 `public_after=false`。原有 Provider 约束仍可校验全部 Actor；不要把它算作策略批读。保持锁顺序 `Provider → Bot（含未绑定）→ Group CAS → 策略`；在 CAS/Provider guard 后加独立必消费步骤，再追加 Event、Card 和其他写入，索引一律取实际 `steps.len()`。

```rust
let was_public = current.visibility == "public";
let bots = |g:&Group| g.participants.iter().filter(|p| p.is_bot())
    .map(|p| p.bot_uuid.clone()).collect::<Vec<_>>();
let before = bots(&current);
// 保留现有 terminal 候选应用步骤，再执行：
let ids = admission_ids(Some((was_public,&before)), !deleting && terminal.visibility == "public", &bots(&terminal));
```
- [ ] **8.3** `DbPlugin` 事务内不能执行 Rust 回调。Store 组装步骤时用 `self.db.plugin().query(facts_statement(self.flavor, &self.env, chunk))` 每批取一次原文，按 T4 校验行集合并用 T1 严格解析；只保留 `true` 的 `(完整 ID, 原始 JSON)`，不重序列化，不信任应用预检。事务在 T8.2 锁序下复用 T4 的 JOIN、环境、存活和活跃策略谓词，并追加下列参数化条件。每个通过的 ID 一项，用 OR 连接并整体加括号；无通过者用 `AND 1=0`。SELECT 仅投影 `b.bot_uuid`，按 ID 排序，MySQL 追加 `FOR UPDATE`。不依赖各库对重复 JSON 键的提取规则，不读可见性，不初始化。

```sql
-- SQLite，示例为两个已通过严格解析的 ID；MySQL 两侧改为 CAST(... AS BINARY)
AND ((b.bot_uuid=? AND CAST(p.rules_template AS BLOB)=CAST(? AS BLOB))
  OR (b.bot_uuid=? AND CAST(p.rules_template AS BLOB)=CAST(? AS BLOB)))
```
- [ ] **8.4** 空名单不加步。对每个非空 chunk 使用原始待准入数量（不是通过数量）添加下列必消费校验，查询零行本身不会失败；**禁止** `with_transaction_stop_on_no_rows`，它会提交此前步骤。记录每批查询索引，错误只匹配 `DbError::InvalidInput` 中完整 `references missing row {row} from step {step}` 后缀，验证 `1/10` 不混淆；同步将 `public_scope_denied` 和 `transaction_lock_row_is_missing` 的 `contains` 改为精确后缀比对，先识别本次策略步骤。CAS 错仍返回冲突，Provider 拒绝仍为 Forbidden，JSON/转换/超时不能降级到 409。

```rust
let index = steps.len();
steps.push(DbTransactionStep::Query(statement));
let last = chunk.len()-1;
checks.push((index,last));
steps.push(DbTransactionStep::Query(DbStatement::with_transaction_params(
    "SELECT ? AS admitted",vec![DbTransactionParam::query_result(index,last,"bot_uuid")])));
```
- [ ] **8.5** `upsert_sql` 的 `create_only=true` 走全量，直接写入也不可绕过。已有 `guard + 1` 绑定假定下一步就是群 INSERT：显式保存实际的写入步骤索引并让 Provider 守卫先被消费，保持拒绝优先级；失败回滚不发布候选缓存。普通 upsert 对已存在群读取未缓存快照，按差集检查并绑定原版本、可见性与成员快照；若原先不存在走严格 INSERT，撞键冲突，不能覆盖并发创建。存在时使用 带 `WHERE group_id=? AND env=? AND version=?` 的条件更新 且实际变更递增版本，防同版本名单替换；保持 labels、不可变身份和空操作语义。仅对启用策略的写入应用此路径；不改未装配的 Store 契约。原有 `guarded_legacy_mutation` 覆盖 `update_visibility`、`patch_mutable_fields` 及两个 add 入口，传入 true 不能跳过事务。
- [ ] **8.6** 守卫拒绝后只对当次 `ids` 使用 T4 查询、解码与 `blocking_ids` 分批诊断一次。资格不足返回 `ExistNonPublicBots`；若全部仍为 true（其他键变动或已重新授权）返回普通 `Conflict`，不伪造阻塞名单或成功。坏数据及查询故障为服务错误。`conformance_eventful_mutations.rs` 复用 `event_record(ENV,id,event_id)`，逐案验证版本、成员、Card、Event、缓存不变。直接 Store 入口分别注入两种顺序的重复授权键、转义同名，以及预读后原文变更；均不能提交。0/100/101/256 个 ID 按批核对成本：每批 Store 预读、事务原文复核、绑定各 1，失败额外诊断至多 1；应用预检另计。保留 Provider 的 256 Actor 上限。
- [ ] **8.7 绿灯：** `cargo test -p bcs-group-store --test provider_scope --test bot_policy_commit --test conformance_eventful_mutations && cargo test -p bcs-group-store --lib`。断言旧 B 已关闭时增加 C 的策略查询参数中无 B；在末批故障时前批不生效。提交 `feat(bcs): recheck new public group admissions inside SQL commits`。

### Task 9: Memory 群提交共享 Bot 写锁
**Files:**
- Create: `S/bcs-group-store/src/memory_admission.rs`、`S/bcs-group-store/tests/memory_bot_policy.rs`。
- Modify: `S/bcs-group-store/src/{lib,memory,memory_mutation}.rs`、`S/bcs-bot-store/tests/memory_profile_concurrency.rs`。
**Interfaces:** `MemoryGroupRepo::with_public_group_admission(self, gate: Arc<tokio::sync::Mutex<()>>, reader: Arc<dyn BotPolicyRepoPort>) -> Self`；内部 `async fn admit(&self, ids:&[String]) -> ServiceResult<Option<tokio::sync::OwnedMutexGuard<()>>>`。在 `MemoryGroupRepo` 内保存 `admission: Option<AdmissionGuard>`，`AdmissionGuard` 含 `gate` 和 `reader`（即上述同名同型参数）；给封装器实现不打印敏感内容的 `Debug`，保留 `MemoryGroupRepo: Default + Debug`。禁止 `group-store → bot-store` 的反向生产依赖。
- [ ] **9.1 红灯：** 在 `memory_bot_policy.rs` 建 `Reader` 测试替身，`facts` 记录每批 ID，缺行、超时和返回拒绝可单独注入；`ensure` 和 `save` 一旦被调用立即令测试失败，证明群操作不会触发策略初始化或写入。`cargo test -p bcs-group-store --test memory_bot_policy` 应先因缺构造器失败。用真实 Bot Repo 的并发测试放在已有 `bcs-group-store` dev 依赖的 `bcs-bot-store`。

```rust
// 在 tests/memory_profile_concurrency.rs 中加入此用例。
#[tokio::test]
async fn missing_bot_cannot_enter_memory_public_group() {
    use bcs_service_api::{Group,Participant,ParticipantRole,port::repo::GroupRepoPort};
    let dir = tempfile::tempdir().unwrap();
    let bots = std::sync::Arc::new(bcs_bot_store::MemoryBotRepo::with_base_dir(dir.path().into()));
    let groups = bcs_group_store::MemoryGroupRepo::new()
        .with_public_group_admission(bots.policy_write_gate(), bots);
    let mut g = Group::new("public","b",vec![Participant::bot("b",ParticipantRole::Driver)]);
    g.visibility = "public".into();
    assert!(groups.upsert(g).await.is_err());
    assert!(groups.try_get("public").await.unwrap().is_none());
}
```
- [ ] **9.2** 在 `commit_eventful_mutation_with_snapshot` 第一段只短读当前群，克隆并释放群锁；用 `apply_memory_group_mutation` 生成候选和 T1 差集，再取得同一 Bot 记录门闩，读取分批资格。然后才拿 `groups.write()`，复核旧版号、可见性和名单，冲突则不提交。保持外部 Provider `policy_gate`、Bot 门闩、群锁、Card、Event 的顺序；不能持群锁等待 Bot 写锁，不能重入 Provider 锁。`_held` 必须在群与事件提交后才释放。

```rust
if ids.is_empty() { return Ok(None); }
let Some(guard) = self.admission.as_ref() else { return Ok(None) };
let held = guard.gate.clone().lock_owned().await;
let mut facts = Vec::new();
for part in ids.chunks(POLICY_BATCH) { facts.extend(guard.reader.facts(part).await?); }
let denied = blocking_ids(ids, &facts);
if !denied.is_empty() {
    return Err(ServiceError::ExistNonPublicBots { bots:denied.into_iter().map(|id|(id,None)).collect() });
}
Ok(Some(held))
```
- [ ] **9.3** `create_with_catalog_labels` 对公开目标检查全体，已存在返回冲突。`upsert_with_catalog_labels` 原先无群时检查全体，已有公开群仅检查新增，取写锁后核对原先不存在或原版本与成员完全匹配。已接入守卫的 `add_participant`、`add_participant_with_visibility_guard`、`update_visibility`、含 visibility 的 `patch_mutable_fields` 复用版本化提交，直接构造 `CommitGroupEventfulMutation`，`event:None` 仅限无事件旧入口，保持重复成员冲突。空差集不取 Bot 门闩。测试用 `tokio::sync::Notify` 在读取事实和写入之间暂停，另一个任务争取门闩，断言 `try_lock` 失败且撤销无法提前提交；反向先撤销，群写必须失败。
- [ ] **9.4 绿灯：** `cargo test -p bcs-group-store --test memory_bot_policy --test conformance_group_repo && cargo test -p bcs-bot-store --test memory_profile_concurrency`。真实失败不改版本/事件/成员；异步锁测试用 timeout 防止死锁挂住，不用 sleep 判定顺序。提交 `feat(bcs): serialize memory group admission with bot policy updates`。

### Task 10: Group 用例选择检查对象，V1 仅返回有权看到的阻塞名单
**Files:**
- Modify: `S/bcs-group/src/application/management/{mod,create,operations,guards}.rs`、`A/bcs-app-group/src/{lib,update,service,tests}.rs`、`A/bcs-app-group/Cargo.toml`（dev-dependency `bcs-edge-permission`）、`Cargo.lock`、`API/src/{core/group,port/repo/group,types/error}.rs`、`H/src/v1/common/{error,envelope}.rs`、`H/src/v1/a2a/transport.rs`、`api-contracts/v1/{openapi/groups,shared}.yaml`。
- Test: `S/bcs-group/tests/management/{visibility,members,support/fixture}.rs`、`A/bcs-app-group/tests/v1_group_service.rs`、`A/bcs-app-group/tests/v1_group_service/{bot_policy,catalog_labels}.rs`（新建前者）、`H/tests/group_routes/existing.rs`、`tests/openapi/test_group_v1_contract.py`。
**Interfaces:** `GroupManagement::with_bot_policy(self, policy: Arc<dyn BotPolicyCoreService>) -> Self` 和 `GroupServiceImpl::with_bot_policy` 同签名。复用 `GroupMutationKind::AddParticipant.actor_is_public` 与 `GroupEventfulMutation` 的同名预检位，不改变实际 Bot 的 `visibility`。新 `ApplicationError::NonPublicParticipants { blocking_bot_ids: Vec<String> }` 的 `code()` 固定为 `non_public_participant`。
- [ ] **10.1 红灯：** 使用 `Fixture::new_with_bots`，将注册 `driver` 和 `b` 的仓储传给 `BotPolicyCore`，而非只维护管理边的 `authority_repo`。新增 `#[path="v1_group_service/bot_policy.rs"] mod bot_policy;`；子模块 `use super::*;`。原先逐一比较可见性会拒绝以下更新。再次提交前撤销 b，断言仍成功；另用计数包装器确保没有第二次 `blocking`。`cargo test -p bcs-app-group --test v1_group_service bot_policy`。

```rust
#[tokio::test]
async fn public_transition_uses_policy_not_direct_access() {
    let dir = tempfile::tempdir().unwrap();
    let repo = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let mut f = Fixture::new_with_bots(Arc::new(BotCore::with_repo(repo.clone()))).await;
    f.add_public_bot("driver").await;
    f.add_protected_bot("b").await;
    f.groups.upsert(normal_group("g","driver",vec![
        Participant::bot("driver",ParticipantRole::Driver),
        Participant::bot("b",ParticipantRole::Consultant),
    ],GroupStrategy::Chat,1)).await.unwrap();
    // 使用注册实体的真实 MemoryBotRepo，而非独立的控制边仓储。
    let policy = Arc::new(bcs_edge_permission::BotPolicyCore::new(repo));
    use bcs_service_api::{core::bot_policy::BotPolicyCoreService,types::bot_policy::{PolicyChange,PolicyWrite}};
    let mut change = PolicyChange {id:"b".into(),actor:"b".into(),value:true};
    assert_eq!(policy.save(&change).await.unwrap(),PolicyWrite::Saved(true));
    f.service = f.service.with_bot_policy(policy.clone());
    let publish = || UpdateGroup { caller:bot_principal("driver"),group_id:"g".into(),
        patch:GroupPatch { visibility:Some(GroupVisibility::Public),..Default::default() } };
    f.service.update(publish()).await.unwrap();
    change.value = false;
    assert_eq!(policy.save(&change).await.unwrap(),PolicyWrite::Saved(false));
    f.service.update(publish()).await.unwrap();
    assert_eq!(f.groups.get("g").await.unwrap().visibility,"public");
}
```
- [ ] **10.2** `guards.rs` 将 `ensure_all_bots_public` 替换为策略批量预检；`create.rs` 在首会话之前检查全部固定 Bot。`operations.rs` 和 `update.rs` 只在真实转公开时批读；原有 DM、管理权限和 Provider 判定保留。`service.rs::add_participant` 已验证可读可管理，委托 `management.add_member` 前不重复读。删除所有将 Bot `visibility` 当作公开群资格的旧判断；对待准入 Bot 缺少策略服务时返回内部错误，无检查对象时零调用。禁止退回 public。`invite.rs` 的 Human 和临时 Session 成员不检查。

```rust
// 在 operations.rs 的 ensure_reachable 成功后，仅对新固定 Bot 执行。
let new_bot = group.visibility == "public" && bot.actor_kind == ActorKind::Bot
    && !group.participants.iter().any(|p| p.bot_uuid == cmd.bot_id);
if new_bot {
    let policy = self.bot_policy.as_ref().ok_or_else(||
        ServiceError::InternalError("public group policy unavailable".into()))?;
    let denied = policy.blocking(std::slice::from_ref(&cmd.bot_id)).await?;
    if !denied.is_empty() {
        return Err(GroupUseCaseError::Service(ServiceError::ExistNonPublicBots {
            bots:denied.into_iter().map(|id|(id,None)).collect(),
        }));
    }
}
```
- [ ] **10.3** `actor_is_public` 只携带本次预检结论，不能再取 `bot.capabilities.visibility`。保留原有 `ensure_reachable` 和 `try_write_subscription_edge` 的独立规则；不向 `protected` 补写订阅。旧 `management/support/fixture.rs` 给公开场景显式注入 `BotPolicyCoreService` 测试读者，使用独立策略表，测试 `public+false` 拒绝和 `private+true` 在已有私密群转公开时允许。覆盖好友、搜索、私聊、普通邀请和订阅对照；不削弱旧拒绝用例。`v1_group_service/catalog_labels.rs::create_patch_omission_replacement_and_public_transition` 改用 `Fixture::new_with_bots` 和上述真实策略源，在 `configure` 前注入；保留组合 PATCH 的标签及失败回滚断言。逐个核对其余公开场景，禁止把 fixture 批量改为恒准入。
- [ ] **10.4** `A/bcs-app-group` 中保持通用 `map_service_error` 不披露名单，仅在已通过群管理/名单授权的更新、增员分支对 `ExistNonPublicBots` 转换并限制为本次可见检查集合；并发名单漂移无法确认时省略详情。`ErrorResponse`、`ErrorData` 增加可选 `details: Option<BlockingBotDetails>`，`IntoResponse` 透传，其他构造填 `None`。`application_error_response` 返回 HTTP 409、业务码 40900，保留 `traceId` 和 `request_id`。适配所有穷举匹配处（含 A2A、`crates/adapters/http/bcs-http/src/routes/{groups/translation,group_context,providers,register/scoped,sessions}.rs`、`crates/adapters/http/bcs-http/src/oauth/routes.rs`、`A/bcs-app-collaboration-definition/src/lib.rs`，只改实际穷举处），不在其他协议泄露 ID。

```rust
#[derive(Debug,serde::Serialize)]
pub struct BlockingBotDetails { pub blocking_bot_ids:Vec<String> }
// ErrorData 内；让旧消费者在无详情时仍收到原信封。
#[serde(skip_serializing_if="Option::is_none")]
pub details: Option<BlockingBotDetails>,
```

```json
{"code":40900,"message":"Bot is not eligible for this public group","request_id":"demo","data":{"error_code":"non_public_participant","details":{"blocking_bot_ids":["d:2"]}}}
```
- [ ] **10.5** 同步 Group API 中误称所有 Bot 必须 public 的描述、两种 409 示例和 `shared.yaml` 可选详情。断言拒绝增员只包含 D，绝不含旧成员 B；无管理权限得到原 403/404，无详情。`cargo test -p bcs-group --test management && cargo test -p bcs-app-group && cargo test -p bcs-api-http --test group_routes && python3 -m pytest -q tests/openapi/test_group_v1_contract.py && cargo check --workspace --all-targets`。覆盖 Chat、ManagerWorker、StateMachine 及 DM。提交 `feat(bcs): apply incremental public group policy and report blocking bots`。

### Task 11: 装配两个后端，验证真实 HTTP 与提交顺序
**Files:**
- Modify: `B/src/server/{server_construct,server_infrastructure,use_case_wiring,resource_builders}.rs`、`B/tests/integration_friend_cutover.rs`、`M/src/migrate_mysql_chain_tests.rs`。
- Create: `B/tests/integration_friend_cutover/bot_policy.rs`、`M/src/bot_policy_mysql.rs`。Test: `B/tests/{directed_friend_interop,integration_group_visibility}.rs`、`S/bcs-session/tests/session_launch.rs`、`A/bcs-app-session/tests/v1_session_service/participants.rs`、`S/bcs-channel/src/tests/sessions.rs`、`S/bcs-collaboration-runtime/tests/runtime_progression/fixed_loop.rs`（不改 Session 业务）。
**Interfaces:** `build_use_case_bundle`、`build_openapi_v1_state` 各增加同一个 `Arc<dyn BotPolicyCoreService>` 参数。`M/src/bot_policy_mysql.rs` 在 `migrate_mysql_chain_tests.rs` 用 `#[path="bot_policy_mysql.rs"] mod bot_policy_mysql;` 挂载，提供 `pub(super) async fn verify(db: Arc<dyn DbPlugin>, global: &MigrateGlobalArgs) -> anyhow::Result<()>`，只在隔离测试库执行。
- [ ] **11.1 红灯：** 在 `integration_friend_cutover.rs` 用 `#[path="integration_friend_cutover/bot_policy.rs"] mod bot_policy;`。子模块 `use super::*;`，先以真实 principal 和已注册 Owner 发单字段请求，`cargo test -p bcs --test integration_friend_cutover bot_policy -- --test-threads=1` 应因未注入策略失败，不是认证失败。

```rust
#[tokio::test]
async fn owner_policy_round_trip() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let (addr, task) = boot(test_config(&dir.path().join("policy.sqlite"),dir.path())).await;
    let _stop = Stop(task.abort_handle());
    let id = register_owned_bot(addr,"alice","Policy Bot").await;
    let http = reqwest::Client::builder().no_proxy().build().unwrap();
    let url = format!("http://{addr}/openapi/v1/collaboration/bots/{id}/policy");
    for value in [true,false] {
        let expected=json!({"bot_id":id,"allow_public_workflow_usage":value});
        let write=http.patch(&url).header("x-avernet-principal",principal("alice"))
            .json(&json!({"allow_public_workflow_usage":value})).send().await.unwrap();
        assert_eq!(write.status().as_u16(),200);
        assert_eq!(write.json::<serde_json::Value>().await.unwrap()["data"],expected);
        let read=http.get(&url).header("x-avernet-principal",principal("alice")).send().await.unwrap();
        assert_eq!(read.status().as_u16(),200);
        assert_eq!(read.headers()["cache-control"],"no-store");
        assert_eq!(read.json::<serde_json::Value>().await.unwrap()["data"],expected);
    }
}
```
- [ ] **11.2** SQL 在 `server_infrastructure.rs` 的 SQLite 迁移之后、装配任何消费方之前构造 `DbBotPolicyStore`，从 `bcs_app_bot` 导入 `BotPolicyServiceImpl`。给 SQLite/MySQL 两个生产 Group Store 都挂 `with_public_group_admission()`。Memory 在 `MemoryGroupRepo::new().with_event_store(event_repo.clone(), crate::env::resolve_env())` 后传入相同 `bot_repo.policy_write_gate(), bot_repo.clone()`，保留 `GroupCore::with_policy_gate`，不得新建第二个 Bot Repo。两处 `build_use_case_bundle` 在 `GroupManagement` 克隆成 `for_v1_openapi` **之前** 注入；`build_openapi_v1_state` 构造独立 `BotPolicyServiceImpl::new(registry.clone(),bot_authority_hook.clone(),policy.clone())` 交给 `ApiState::with_bot_policy_service`，同时注入 `GroupServiceImpl::with_bot_policy`，普通 `BotServiceImpl` 不改。不得注入 Session、普通 Admission 或好友申请链。

```rust
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
let repo = Arc::new(bcs_edge_permission_store::DbBotPolicyStore::new(
    db_plugin.clone(), db_flavor, crate::env::resolve_env()));
if db_kind == DbPluginKind::LocalSqlite {
    repo.initialize_missing().await.map_err(|e| crate::BcsError::StorageInitError(format!("bot policy: {e}")))?;
}
let policy: Arc<dyn BotPolicyCoreService> = Arc::new(bcs_edge_permission::BotPolicyCore::new(repo));
// Memory 构造函数内另用这一行：
let policy: Arc<dyn BotPolicyCoreService> = Arc::new(bcs_edge_permission::BotPolicyCore::new(bot_repo.clone()));
```
- [ ] **11.3** 在 `integration_friend_cutover/bot_policy.rs` 用文件 SQLite 直接 `boot` 升级，101 个存活 Bot 跨两批，包含 public 与非 public，另加 Human、墓碑和其他环境对照。用首次群公开和库中记录核对补齐结果，之前**不发 GET**；显式 false 与中断恢复放在已记录 050 的新库，另测第二页未补、重复启动不改值；坏 JSON、重复键和末页写失败用 `new_with_storage` 断言启动失败，修复后重启从头补缺。MySQL 启动不得自动执行维护命令。
- [ ] **11.4** 使用同一 Human 控制的 A、B。显式将 A 策略设 true、B 策略设 false（不能靠改可见性建立前置），B 为 `protected + APPROVAL`。用 Human 创建两个私密群，首群 PATCH 公开失败只列 B → Owner PATCH B 的 `/policy` 为 true → 首群 200 → 非成员 POST `/groups/{group_id}/sessions` 传 `{}` → 关闭 B → 首群再开会话成功，第二群 409。C、D 均满足原邀请关系，C 策略开启、D 为 public 但策略关闭；POST `/groups/{group_id}/participants` 加 C 成功，加 D 失败只列 D。Human/Bot 好友申请仍 pending。另在启动后用故障 fixture 删除一条测试策略，再测 GET 缺失初始化、显式关闭不被回填复写、切换可见性后布尔不变，`mine` 和会话的策略查询仅允许 0 次。

```rust
let group_body = json!({"group_kind":"normal","driver_bot_uuid":a,
    "participants":[{"actor_id":a,"role":"driver"},{"actor_id":b,"role":"consultant"}],
    "collaboration":{"strategy":"chat"}});
assert_eq!(denial["data"]["error_code"],"non_public_participant");
assert_eq!(denial["data"]["details"]["blocking_bot_ids"],json!([b]));
```
- [ ] **11.5** AC-03：在集成 fixture 记录 `BotPolicyRepoPort::{facts,ensure,save}` 调用和 `DbPlugin` 普通/事务中的策略 SQL（匹配策略原文或授权事实查询，排除 default 和 T3 运行时保留 ID 过滤）。先通过一次真实公开验证计数器有效。B 在两个公开群，关闭后清零；逐项执行非成员新建、继续消息、恢复、临时增员、Channel 新建及失败状态机重跑，每项断言业务结果、固定名单未变和策略读写增量为零。复用 `session_launch` 的 reactivate、`participants` 的会话增员、Channel `inbound_chat_sessions_inherit_group_humans_and_preserve_membership`、`fixed_loop` 的 `rerun_inherits_historical_plan_bindings_and_ids_with_new_attempt_zero_nodes` 前置条件；不能只跑没有 B 的旧测试。另测 Provider 同 UUID 复活后旧群仍可开会话、移出重邀按新值拒绝。
- [ ] **11.6** 在 MySQL 全链 phase 2 的已迁移库调用 `bot_policy_mysql::verify(migrated_db.clone(), global).await?;`。验证 T2 默认/自定义/策略同时存在、唯一约束、未执行 053 时保留名冲突及相同历史二次运行。保留名冲突用 phase 4 的 050 后、053 前窗口单测：在仅此测试专用 fixture 写入冲突记录，预检应失败，清掉该测试行再让原迁移继续。在真实 TEXT 列写入 T1 重复键样本，验证 `invalid`、GET/PATCH 和 Store 直写均拒绝且保留原文。复用 T1 Repo 契约、T8 真 Store，不得另建简化 DDL 或用手写 UPDATE 替代被测业务写入。100/101/256 的名单数**包含 Driver**，每组唯一 `event_id` 和 `producer_key`。
- [ ] **11.7** MySQL 竞态用独立物理连接持有测试 `bcs_groups` 行锁，异步发起公开操作，观察其在取得 Bot 锁后等待群锁，再用另一个连接上的 `DbBotPolicyStore::save`（`PolicyChange.value=false`） 验证它排在后面。观察连接与池分开，测试在 `performance_schema.data_lock_waits` 关联 `data_locks` 的 `OBJECT_SCHEMA`、表、连接 ID 与测试键；有界轮询，缺观测权限标为未验证。释放群锁后先公开再关闭，已有群保持；反向在应用预检后、事务提交前先完成关闭，必须拒绝准入。另测转交前后分别发起请求、首次 GET 与显式关并发、回填与显式写入并发。待测代码使用真实事务，`sleep` 或一次 `is_finished()` 不能证明锁等待。SQLite 和 Memory 用 barrier 在提交前确定性改变授权再继续，不以它们替代 MySQL 锁证据。

```sql
SELECT w.REQUESTING_THREAD_ID,w.BLOCKING_THREAD_ID,l.OBJECT_NAME,l.INDEX_NAME,l.LOCK_DATA
FROM performance_schema.data_lock_waits w JOIN performance_schema.data_locks l
  ON l.ENGINE=w.ENGINE AND l.ENGINE_LOCK_ID=w.REQUESTING_ENGINE_LOCK_ID
WHERE l.OBJECT_SCHEMA=DATABASE() AND l.OBJECT_NAME IN ('bcs_groups','bcs_bots');
```
- [ ] **11.8 绿灯：** `cargo test -p bcs --test integration_friend_cutover --test directed_friend_interop --test integration_group_visibility -- --test-threads=1 && cargo test -p bcs-session --test session_launch && cargo test -p bcs-app-session --test v1_session_service && cargo test -p bcs-channel --lib && cargo test -p bcs-collaboration-runtime --test runtime_progression`。**仅在确认 `BCS_TEST_MYSQL_URL` 指向独占、空、可销毁的 MySQL 测试库后**运行 `cargo test -p bcs-admin full_mysql_migration_chain_applies_and_preserves_history -- --ignored --test-threads=1`，必须实际执行 1 个用例；该 harness 会清表，不打印 URL、不接共享库。提交 `feat(bcs): wire policy enforcement and verify admission transaction ordering`。

### Task 12: Gateway 保持路由与信封，重新生成公开契约
**Files:**
- Create: `tests/unit/core/forwarding/test_bot_policy_route.py`。Modify/Test: `tests/integration/test_forward_route.py:222–251`。Generate: `configs/schemas/bcn.openapi.json`。Read: `configs/{application.yaml,schemas/README.md}`、`../bcs/scripts/dump_openapi.py`。
**Interfaces:** `GET/PATCH /openapi/v1/collaboration/bots/{bot_id}/policy` 必须直达 BCS；普通 `/bots/mine` 仍为 BCS，原 `/bots/{bot_uuid}/public` 仍由 Backend 处理。只生成本地 schema，不上传宿主。
- [ ] **12.1 红灯：** 新测试单独建文件，不向已超限的 `test_domain_map.py` 追加。`uv run --locked pytest -q tests/unit/core/forwarding/test_bot_policy_route.py` 预期缺新路径，非路由错配。

```python
import json
from pathlib import Path
import yaml
from gateway.community.core.forwarding import DomainMap
_VARS = {f"{key}_server_url": f"http://{key}:8080" for key in
         ("backend", "baas", "bcs", "engine_proxy", "bcsfuse", "clawweb")}

def test_owner_policy_route_and_schema():
    root = Path(__file__).resolve().parents[4] / "configs"
    cfg = yaml.safe_load((root / "application.yaml").read_text())
    dm = DomainMap.from_config(cfg["user_config"]["upstreams"], variables=_VARS)
    bot = "/openapi/v1/collaboration/bots/"
    for suffix in ("mine", "bot:entity/policy"):
        domain = dm.http_domain_for(bot + suffix)
        assert domain and domain.server.name == "bcs" and domain.upstream_path(bot+suffix) == bot+suffix
    publish = dm.http_domain_for(bot+"b/public")
    assert publish and publish.server.name == "backend"
    spec = json.loads((root / "schemas/bcn.openapi.json").read_text())
    operations = spec["paths"][bot + "{bot_id}/policy"]
    key = "allow_public_workflow_usage"
    for method in ("get", "patch"):
        schema = operations[method]["responses"]["200"]["content"]["application/json"]["schema"]
        assert set(schema["properties"]["data"]["properties"]) == {"bot_id",key}
    body = operations["patch"]["requestBody"]["content"]["application/json"]["schema"]
    assert body["properties"][key]["type"] == "boolean" and body["required"] == [key]
    assert key not in spec["components"]["schemas"]["PhysicalBot"]["properties"]
```
- [ ] **12.2** 在 `test_forward_route.py` 复用 `_build` 加返回 409 的 ASGI 上游。另用同一 fixture 验证独立 `/policy` GET 和 PATCH 的签名 principal 不信任伪造入站身份、方法/路径/body 未改、GET 返回 `no-store` 且每次只发一个请求；`/public` 原路由用实际配置测试，不在 `_build` 的简化域表上判定。核对 `409` 示例中的 `data.details.blocking_bot_ids` 与上游契约一致。

```python
def test_public_group_conflict_body_is_preserved():
    body = b'{"code":40900,"data":{"error_code":"non_public_participant","details":{"blocking_bot_ids":["d"]}}}'
    async def upstream(scope: Scope, receive: Receive, send: Send) -> None:
        assert scope["method"] == "PATCH"
        assert scope["path"] == "/openapi/v1/collaboration/groups/g"
        await send({"type":"http.response.start","status":409,"headers":[(b"content-type",b"application/json")]})
        await send({"type":"http.response.body","body":body})
    app, _ = _build(upstream)
    with TestClient(app) as c:
        r = c.patch("/openapi/v1/collaboration/groups/g", json={"visibility":"public"})
    assert r.status_code == 409 and r.content == body
```
- [ ] **12.3** 从上游生成候选，兼容门禁失败则停下定位，不手改 JSON、不使用 `--allow-breaking`，不要生成无关域产物。

```bash
candidate=$(mktemp -d)/bcn.openapi.json
(cd ../bcs && uv run --project ../gateway --locked python scripts/dump_openapi.py "$candidate") &&
uv run --locked python scripts/gate_and_publish_openapi.py configs/schemas/bcn.openapi.json "$candidate" &&
cmp "$candidate" configs/schemas/bcn.openapi.json
```
- [ ] **12.4 绿灯：** `uv run --locked pytest -q tests/unit/core/forwarding/test_bot_policy_route.py tests/unit/core/forwarding/test_domain_map.py tests/integration/test_forward_route.py tests/integration/test_forward_signs_principal.py`。预期所有新增测试通过，原发布路径和鉴权边界不变。提交 `feat(gateway): publish the BCS bot policy contract and test forwarding`。

### Task 13: Nextgen 独立 Policy 客户端与目标身份
**Files:**（`apps/frontend-nextgen/`）
- Create: `src/services/backendApi/collaboration/botPolicyController.ts`、`src/services/collaborationPrivacy/botPolicy.ts`、`test/services/collaborationPrivacy/botPolicy.test.ts`。
- Modify: `src/domain/collaborationPrivacy/loadScope.ts`、`src/services/collaborationPrivacy/collaborationPrivacyRuntimeAdapter.ts`、`src/hooks/useCollaborationPrivacy.ts`（仅完整 ID 解析和消歧）。不修改 `CollaborationBotDto`、`CollaborationBotPatchBody`、`listMyBots` 或其他接口的 wire shape。
- Test: `test/services/collaborationPrivacy/collaborationPrivacyRuntimeAdapter.test.ts`、`test/hooks/useCollaborationPrivacy.test.tsx`。
**Interfaces:** `getBotPolicy(id:string, signal?:AbortSignal):Promise<boolean>`、`patchBotPolicy(id:string, value:boolean, signal?:AbortSignal):Promise<boolean>`。由 `botPolicy.ts` 调用新 Controller 并校验响应，T14 按目标读取；不要并入普通 `DirectSetting` 和发布分支。
- [ ] **13.1 红灯：** 在新测试 mock `@/services/backendApi/httpClient` 的 `backendRequest`，对 GET 及首次 PATCH false 断言返回布尔、完整目标与请求体。`npm test -- --runInBand test/services/collaborationPrivacy/botPolicy.test.ts` 应先报缺模块。

```ts
import {backendRequest} from '@/services/backendApi/httpClient';
import {getBotPolicy, patchBotPolicy} from '@/services/collaborationPrivacy/botPolicy';
import {jest,it,expect} from '@jest/globals';
jest.mock('@/services/backendApi/httpClient');
it('preserves explicit false and never uses the ordinary Bot API', async () => {
  const api = jest.mocked(backendRequest);
  api.mockResolvedValue({code:20000,data:{bot_id:'b:1',allow_public_workflow_usage:false}});
  await expect(getBotPolicy('b:1')).resolves.toBe(false);
  await expect(patchBotPolicy('b:1',false)).resolves.toBe(false);
  expect(api).toHaveBeenCalledTimes(2);
  expect(api).toHaveBeenLastCalledWith('/openapi/v1/collaboration/bots/b%3A1/policy',
    expect.objectContaining({method:'PATCH',injectUserId:false,data:{allow_public_workflow_usage:false}}));
});
```
- [ ] **13.2** Controller 用现有 `backendRequest`，禁止附加 user_id，敏感写不做网络自动重试，失败由当前区域展示。校验 `isEnvelopeSuccessAnyDialect`、精确 ID、严格布尔；错误响应不得用 `Boolean` 转换。只在 PATCH 传 `data`。补 GET path/no body、非 2xx、缺键、错 ID、字符串、重复请求与取消用例。

```ts
// botPolicyController.ts
import {backendRequest} from '../httpClient';
import type {BackendApiEnvelope} from '../types';
export function requestBotPolicy(id:string, value:boolean | undefined, signal?:AbortSignal) {
  const path = `/openapi/v1/collaboration/bots/${encodeURIComponent(id)}/policy`;
  return backendRequest<BackendApiEnvelope<{bot_id:string;allow_public_workflow_usage:boolean}>>(path, {
    ...(value === undefined ? {method:'GET'} : {method:'PATCH',data:{allow_public_workflow_usage:value}}),
    signal,injectUserId:false,retryOnTransient:false,suppressErrorNotification:true,
  });
}
```
```ts
// botPolicy.ts
import {requestBotPolicy} from '@/services/backendApi/collaboration/botPolicyController';
import {isEnvelopeSuccessAnyDialect} from '@/services/backendApi/types';
async function policy(id:string, value:boolean | undefined, signal?:AbortSignal): Promise<boolean> {
  const reply = await requestBotPolicy(id,value,signal);
  if (!isEnvelopeSuccessAnyDialect(reply) || reply.data?.bot_id !== id ||
      typeof reply.data.allow_public_workflow_usage !== 'boolean') throw new Error('无法确认授权状态');
  return reply.data.allow_public_workflow_usage;
}
export const getBotPolicy = (id:string, signal?:AbortSignal) => policy(id,undefined,signal);
export const patchBotPolicy = (id:string,v:boolean,signal?:AbortSignal) => policy(id,v,signal);
```
- [ ] **13.3** 若打开设置时 `mine` 仅返回首屏，沿原分页参数精确查找已指定的 Bot，不能遍历每个 Bot 加载策略。外部 Bot 和带 entityId 的平台 Bot 精确匹配；只对无创建锚点的旧平台行允许完整列表中唯一的短 ID 匹配。`activeBot` 路径加 `exactOnly?:boolean`，在 runtime 与 Hook 两处一致使用；`currentUser` 和全量列表不调用 Policy。已获得 ID 的策略重试只 GET `/policy`，不重跑 `mine`、引擎补查、组织查询或审批检查。

```ts
// 条件：rows 为本次身份下已完整收集且按完整 bot_id 去重的实体 Bot 候选。
const exact = rows.find(row => row.bot_id === id);
const legacy = exactOnly ? [] : rows.filter(row => matchesBotIdentity(row.bot_id,id));
const selected = exact ?? (legacy.length === 1 ? legacy[0] : undefined);
```
- [ ] **13.4 绿灯：** `npm test -- --runInBand test/services/collaborationPrivacy test/hooks/useCollaborationPrivacy.test.tsx && npm run typecheck`。断言跨页同短 ID 只命中精确目标、歧义时无请求、无进展分页终止，错误不影响其他设置。提交 `feat(frontend): load and patch the independent bot policy resource`。

### Task 14: Owner 单开关、失败重载与群错误提示
**Files:**（`apps/frontend-nextgen/`）
- Create: `src/components/CollaborationPrivacy/PublicGroupUsageRow.tsx`、`src/hooks/useBotPolicy.ts`、`src/services/workspace/publicGroupError.ts`、`test/hooks/useBotPolicy.test.tsx`。
- Modify: `src/components/CollaborationPrivacy/{settingsSections,BotGeneralConfigDialog/index,BotGeneralConfigDialog/BotGeneralConfigDialogBody}.tsx`、`src/services/workspace/{groupService,groupMemberService,identityService}.ts`、`src/pages/Workspace/{GroupWorkspaceArea.tsx,hooks/useGroupManagement.ts}`。
- Test: `test/components/CollaborationPrivacy/{BotGeneralConfigDialog,ExternalBotGeneralConfigDialog}.test.tsx`、`test/services/workspace/{groupService,groupMemberService}.test.ts`、`test/pages/Workspace/hooks/useGroupManagement.test.tsx`。
**Interfaces:** `PublicGroupUsageRow({botId,disabled}:{botId:string;disabled:boolean})` 内部独立调用 `useBotPolicy(botId:string)` 返回 `{value:boolean|undefined,busy:boolean,failed:boolean,reload:()=>void,save:(v:boolean)=>Promise<void>}`；`publicGroupError(err:unknown, addedId?:string):DomainError | undefined`；`DomainError.blockingBotIds?:string[]`。`useGroupManagement` 第四个可选参数 `group?:GroupView | null` 接 `ws.selectedGroup`。
- [ ] **14.1 红灯：** 分别放入 jsdom 和 Node 测试。使用 `import * as botPolicy from '@/services/collaborationPrivacy/botPolicy'`；`npm test -- --runInBand test/components/CollaborationPrivacy/BotGeneralConfigDialog.test.tsx test/services/workspace/groupService.test.ts`，预期无开关、409 仍被当成普通冲突。

```tsx
it('开关只展示独立 GET 值，false 可编辑', async () => {
  const bot = makeBot('bot-1:900004');
  jest.spyOn(collaborationPrivacyService,'loadOverview').mockResolvedValue(overviewWithBot(bot));
  const get = jest.spyOn(botPolicy,'getBotPolicy').mockResolvedValue(false);
  render(<BotGeneralConfigDialog bot={rowBot('personal',{entity_id:'900004'})} onClose={jest.fn()} />);
  const control = await screen.findByRole('switch',{name:'允许在公开群中使用'});
  await waitFor(() => expect(control).toBeEnabled());
  expect(control).not.toBeChecked();
  expect(get).toHaveBeenCalledWith('bot-1:900004',expect.anything());
});
```
```ts
it('distinguishes a public admission failure from a stale group version', async () => {
  gc.updateGroup.mockRejectedValue({status:409,data:{data:{error_code:'non_public_participant',
    details:{blocking_bot_ids:['b:1']}}}});
  const result = await groupService.updateGroup('g',{visibility:'public'});
  expect(result).toMatchObject({ok:false,error:{code:'NON_PUBLIC_PARTICIPANT',blockingBotIds:['b:1']}});
});
```
- [ ] **14.2** 弹窗以当前认证 Human、入口种类、完整目标作为 key；平台使用 `compositeBotId(bot.id,bot.entityId)`，外部使用原始 `bot.id`，不以 Owner 拼接。只给已解析到唯一目标的当前 Owner 且 `joinedBcn` 的弹窗传入专属行，保留 `availability.enabled` 和编辑锁；其他复用 `BotVisibilitySettings` 的列表不得挂载该行。`useBotPolicy` 用 `AbortController` 和代次防晚到响应；首次 GET 完成前不显示假值。只允许成功响应更新 `value`，不从 `visibility`、范围或审批状态推断。

```tsx
const {value,busy,failed,reload,save} = useBotPolicy(botId);
const [next,setNext] = useState<boolean>();
return <div className="py-3">
  <span>允许在公开群中使用</span>
  {value !== undefined && <Switch aria-label="允许在公开群中使用" checked={value} loading={busy}
    disabled={disabled || failed || busy} onCheckedChange={setNext} />}
  {failed && <Button disabled={busy} onClick={reload}>重新加载授权</Button>}
  <ConfirmDialog open={next !== undefined} title={next ? '确认开启？' : '确认关闭？'} loading={busy}
    description={next ? enableNotice : disableNotice} onCancel={() => setNext(undefined)}
    onConfirm={async () => { try { if (next !== undefined) await save(next); } finally { setNext(undefined); } }} />
</div>;
```
- [ ] **14.3** `enableNotice` 和 `disableNotice` 使用 spec §3 两段确认文案。`save` 先检查同步的请求锁，调用 `patchBotPolicy` 并展示返回布尔值，失败时保留上次确认值、提示重新读取；重试只发 GET。403/404 使旧值失效，禁用不可用入口；`finally` 只释放本次锁。确认取消、切换身份、重复点击、可见性变更不触发额外 PATCH。授权加载不阻塞其他区域；原有好友和发布提交不请求 Policy。

- [ ] **14.4** 两个 workspace service 的 catch 在通用 409 前调用 `publicGroupError`，仅提取 `BackendRequestError.data.data.error_code` 和可选 `details.blocking_bot_ids`，过滤空串、重复值及非字符串；增员再限制为该 `actorId`。其他错误返回 `undefined` 沿用原处理。`useGroupManagement` 仅使用同一 groupId 的可见 Bot 名单映射，缺详情或无名称用通用文案，不展示其他 ID，不额外发起目录查询；不把失败写成成功或触发成功 toast。

```ts
const names = group?.groupId === groupId ? group.participants
  .filter(p => p.kind === 'bot' && error.blockingBotIds?.includes(p.actorId))
  .map(p => p.name).filter(Boolean) : [];
const reason = names.length ? `${names.join('、')} 暂不能在公开群中使用` : '有 Bot 暂不能在公开群中使用';
toast.error(`${reason}，请联系 Bot Owner 检查公开群授权。`);
```
- [ ] **14.5 绿灯：** `npm test -- --runInBand test/components/CollaborationPrivacy test/hooks/useBotPolicy.test.tsx test/services/workspace/groupService.test.ts test/services/workspace/groupMemberService.test.ts test/pages/Workspace/hooks/useGroupManagement.test.tsx && npm run ci:guardrails && npm run typecheck && npm run lint`。平台及外部都测 `public+false`、`private+true`、Owner 切 Manager、403 和配置缺失；任何 `mine` 列表不得引发逐 Bot GET。提交 `feat(frontend): manage owner policy separately and explain group conflicts`。

### Task 15: 联合验收、回退和交付记录
**Files:**
- Create: `specs/2026-12-16-public-group-bot-usage/verification.md`。Modify: `README.md`、`specs/README.md`、`specs/2026-12-16-public-group-bot-usage/spec.md` 交付状态、`API/CONTEXT.md`、`S/{bcs-bot-store,bcs-edge-permission,bcs-edge-permission-store}/CONTEXT.md`、`migrations/README.md`、`../frontend-nextgen/README.md`。Test: T11 的 `B/tests/integration_friend_cutover/bot_policy.rs` 和 T12–T14 的跨层用例。
- Modify: `scripts/e2e-test/{provider_scope_story.py,session_management_edges_story.py,fuse_cards_story.py,group.sh}`。Create: `scripts/e2e-test/bot_policy_fixture.py`（仅供隔离测试）。
**Interfaces:** 消费 T1–T14 的实际实现和 AC-01–18，产出每条 AC 的实测结果、运行版本及缺口；不引入新的写 API、配置项或发布脚本。
- [ ] **15.1** 先在隔离栈运行 `bash scripts/e2e-test/e2e.sh --test stories` 记录旧前置失败。新增测试 helper `set_usage(base_url, owner, bot_id, value)`，沿用 `stories.sh` 和 `group_session_ws_probe.py` 的本地测试 Human principal，向 `/openapi/v1/collaboration/bots/{bot_id}/policy` 发 PATCH，再 GET 核对完整 ID 和布尔值；不得直改库或给生产增加旧协议入口。Provider scope 用各自 Owner 授权 local、cloud 及参与限制对照的 Bot，避免 `same_owner` 拒绝被策略拒绝掩盖；Session management 中的 `self.manager` 是其注册的 Driver 的 Owner，以该身份授权（不能以 Manager 角色代替 Owner），Fuse cards 用该独立进程的 Owner 授权 target。`group.sh::test_update_group_visibility` 使用独立可清理的 Owner Bot，不改变共享 Bot 的授权。保留可见性等原断言，另验证 `false → 修改 visibility 为 public → GET 仍为 false → 显式开启 → 公开成功`。重跑同一命令，确认三个 Story 和群公开用例真实执行并清理。单独提交 `test(bcs): explicitly authorize public group story fixtures`。
- [ ] **15.2** 在隔离环境跑 [spec §6](spec.md) 完整链路。用两个用户、真实 Gateway 和 BCS，分别走平台与外部入口。确认拒绝公开 → Owner 授权 → 公开 → 非成员创建会话 → 撤销 → 原群再开会话 → 新增 C 成功 → D 失败只列 D → 另一群无法公开。再测范围收窄与恢复、转交、重连和同 UUID 复活。检查存量回填和新注册均有初值、缺策略时仅已鉴权 GET 补齐；普通发布不重算，不追加策略 PATCH。若不能运行真实联调，明确区分模拟网关、BCS HTTP 和真实端到端证据。
- [ ] **15.3** 执行以下回归，每条单独记录退出码。API-1 对提交后的 `HEAD` 才有意义；PR 描述提供“影响的 consumer”、主版本、DTO 构造、错误枚举、存储和装配传播分析。`exit 77` 是跳过而非通过。对照执行前基线，新增失败回到对应任务先复现再修复。

```bash
cargo check --workspace --all-targets --locked
cargo test --locked --no-fail-fast -p bcs-service-api -p bcs-db-migrations -p bcs-admin -p bcs-edge-permission -p bcs-edge-permission-store -p bcs-bot-store -p bcs-group-store -p bcs-group -p bcs-bot -p bcs-app-group -p bcs-app-bot -p bcs-app-session -p bcs-session -p bcs-api-http -p bcs-http
cargo test -p bcs --test integration_friend_cutover --test directed_friend_interop --test integration_group_visibility -- --test-threads=1
python3 -m pytest -q tests/openapi
BCS_BASE_REF=origin/dev bash scripts/ci/check-public-api.sh
bash scripts/ci/check-store-boundaries.sh
bash scripts/ci/check-r25-conformance.sh
BCS_BASE_REF=origin/dev bash scripts/ci/arch-check.sh
(cd ../frontend-nextgen && npm run check:open-core && npm run ci)
(cd ../gateway && uv run --locked pytest -q tests/unit/core/forwarding/test_bot_policy_route.py tests/unit/core/forwarding/test_domain_map.py tests/integration/test_forward_route.py tests/integration/test_forward_signs_principal.py)
```
- [ ] **15.4** 复核 T11 MySQL 并发、批量成本和回滚。隔离环境演练停写 → 升级 → 回填/复核 → 切换 → public Bot 显式关闭 → 兼容回退 → 修改资料、重连 → 再升级。按 spec §7 核查回退构建具备策略存储、运行时隔离、注册生命周期和准入保护；SQL 和 Memory 都要保留 false、拒绝新准入且旧群可用。启用任何 Policy 写入后，旧版不再是回退候选，禁止让它接触已升级数据。无兼容构建则保持维护并前向修复，标记兼容回退未演练，不能以隐藏入口代替。
- [ ] **15.5** 从根目录按 [E2E 标准](../../../../docs/verify/e2e-standard.md) 和 [Feature Map](../../../../FEATURE-MAP.md) 选取当前必跑场景；只有实际完成业务和清理且有证据的用例才算通过。执行文档门禁，补齐契约和导航，记录基线/候选 SHA、命令、通过/失败/忽略、测试后端、未验证原因、独立的合并/宿主集成/部署状态，不提交凭证或运行日志。

```bash
python3 tests/e2e/cli.py select-cases --base-ref origin/dev --out /tmp/e2e-selection.json
python3 tests/e2e/cli.py check-map
python3 scripts/check_agent_docs.py && python3 scripts/check_doc_references.py
git diff --check origin/dev && git status -sb
```
- [ ] **15.6** 按任务地图逐项核销，不以测试数量代替并发和权限证据。确认仅新增 `/bots/{bot_id}/policy` 的 GET/PATCH、普通 Bot 与 mine 不变、无 Backend 改动、无 Session 表变更、无 Bot 新列、无旧迁移重写。提交 `docs(bcs): record bot policy contracts and verification boundaries`。仅本地交付；推送、发布或生产操作另行授权。
