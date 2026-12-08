//! Retirement contract shared by the ordinary SQLite suite and the real MySQL
//! migration-chain gate. Both drivers exercise pre-DROP divergence, interrupted
//! retirement, idempotent retry, durable decisions, and byte-exact identity.
//! Only the MySQL gate changes/restores legacy collation semantics in its
//! disposable database and exercises InnoDB locks and unique-key collisions.

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use anyhow::Result;
use async_trait::async_trait;
use tokio::sync::Barrier;

use bcs_db_api::{DbPlugin, DbRow, DbSqlFlavor, DbStatement, DbValue};
use bcs_domain::edge_permission::{
    EdgeGrant, EdgeStatus, GrantKind, OriginatorPolicyType, PermissionRequest, RequestStatus,
};
use bcs_edge_permission::DbConnectService;
use bcs_edge_permission_store::{
    DbBotActorConfigStore, DbEdgeGrantStore, DbPermissionProfileStore, DbPermissionRequestStore,
};
use bcs_service_api::application::connect::ConnectService;
use bcs_service_api::port::repo::{
    EdgeGrantRepoPort, PermissionProfileRepoPort, PermissionRequestRepoPort,
};
use bcs_service_api::{NoopFriendAuthSyncPort, NoopFriendConnectNotificationPort};

use super::{MigrateArgs, MigrateGlobalArgs};

#[path = "migrate_connect_creation_contract.rs"]
mod create_contract;

/// Retire-scenario actors/rows live under their own env so other chain
/// fixtures and contracts never see them.
const ENV: &str = "chain-retire";
/// The Task-5 rerun uses a second isolated env and its own actor ids.
const ATOMIC_ENV: &str = "chain-atomic";

async fn table_names(db: &dyn DbPlugin, flavor: DbSqlFlavor) -> Result<Vec<String>> {
    match flavor {
        DbSqlFlavor::Mysql => super::chain_table_names(db).await,
        DbSqlFlavor::Sqlite => db.query(DbStatement::new("SELECT name FROM sqlite_master WHERE type='table'"))
            .await?.iter().map(|row| Ok(bcs_db_api::db_get_column(row, "name")?)).collect(),
    }
}

pub async fn verify_no_legacy_tables(db: &dyn DbPlugin, flavor: DbSqlFlavor) -> Result<()> {
    let names = table_names(db, flavor).await?;
    for legacy in ["bcs_friendships", "bcs_friend_requests"] {
        anyhow::ensure!(
            !names.iter().any(|name| name == legacy),
            "the migrated chain must not contain legacy table {legacy}"
        );
    }
    Ok(())
}

fn args_to(version: u16) -> MigrateArgs {
    let mut args = super::chain_args();
    args.to = Some(version);
    args
}

async fn legacy_row_count(db: &dyn DbPlugin, table: &str) -> Result<i64> {
    let rows = db
        .query(DbStatement::new(format!(
            "SELECT COUNT(*) AS n FROM `{table}` WHERE env = 'chain-retire'"
        )))
        .await?;
    Ok(bcs_db_api::db_get_column(&rows[0], "n")?)
}

struct Snapshot {
    history: Vec<DbRow>,
    tables: Vec<(&'static str, Vec<DbRow>)>,
}

/// Compare all persisted values in deterministic row order, without rendering
/// actor IDs or the contents of active tables in assertion failure output.
async fn snapshot_active(db: &dyn DbPlugin) -> Result<Snapshot> {
    let history = db.query(DbStatement::new(
        "SELECT version, name, dialect, checksum, applied_at FROM bcs_schema_migrations ORDER BY version"
    )).await?;
    let mut tables = Vec::new();
    for table in [
        "edge_grants",
        "permission_profiles",
        "permission_requests",
        "bcs_actor_relations",
    ] {
        let rows = db.query(DbStatement::new(format!("SELECT * FROM `{table}` ORDER BY id"))).await?;
        tables.push((table, rows));
    }
    Ok(Snapshot { history, tables })
}

/// A Connect service assembly over the migrated schema, with an
/// optionally wrapped request store for the race harness.
fn connect_service(
    db: Arc<dyn DbPlugin>,
    flavor: DbSqlFlavor,
    env: &str,
    requests: Option<Arc<dyn PermissionRequestRepoPort>>,
) -> DbConnectService {
    DbConnectService::new(
        Arc::new(DbEdgeGrantStore::new(db.clone(), flavor)),
        Arc::new(DbPermissionProfileStore::new(db.clone(), flavor)),
        requests.unwrap_or_else(|| Arc::new(DbPermissionRequestStore::new(db.clone(), flavor))),
        Arc::new(DbBotActorConfigStore::new(db, flavor)),
        None,
        Arc::new(NoopFriendConnectNotificationPort),
        Arc::new(NoopFriendAuthSyncPort),
        env.to_string(),
    )
}

async fn seed_bot(db: &dyn DbPlugin, env: &str, bot_uuid: &str, created_by: &str) -> Result<()> {
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots \
         (bot_uuid, env, name, visibility, user_visibility, friend_check_in_strategy, bot_info, friend_ext, status, created_by) \
         VALUES (?, ?, ?, 'protected', 'protected', 'APPROVAL', '{}', '{}', 'online', ?)",
        vec![
            DbValue::from(bot_uuid),
            DbValue::from(env),
            DbValue::from(bot_uuid),
            DbValue::from(created_by),
        ],
    ))
    .await?;
    Ok(())
}

/// Task 5's barrier port wrapper: A (`block_after_enter = false`) joins the
/// entry barrier and returns its pending read; B (`block_after_enter = true`)
/// waits at the release barrier after entering, so A's approval and revoke
/// commit before B continues.
struct LateApprovalRequests {
    inner: Arc<dyn PermissionRequestRepoPort>,
    request_id: String,
    entered: Arc<Barrier>,
    release: Arc<Barrier>,
    block_after_enter: bool,
    reads: AtomicUsize,
}

#[async_trait]
impl PermissionRequestRepoPort for LateApprovalRequests {
    async fn insert(&self, request: PermissionRequest) -> bcs_service_api::ServiceResult<()> {
        self.inner.insert(request).await
    }

    async fn create_connect_requests(
        &self,
        requests: Vec<PermissionRequest>,
        approval_edges: Vec<EdgeGrant>,
    ) -> bcs_service_api::ServiceResult<bcs_service_api::port::repo::ConnectCreationOutcome> {
        self.inner.create_connect_requests(requests, approval_edges).await
    }

    async fn get(&self, request_id: &str, env: &str) -> Option<PermissionRequest> {
        self.inner.get(request_id, env).await
    }

    async fn get_strict(
        &self,
        request_id: &str,
        env: &str,
    ) -> bcs_service_api::ServiceResult<Option<PermissionRequest>> {
        let result = self.inner.get_strict(request_id, env).await;
        if request_id == self.request_id && self.reads.fetch_add(1, Ordering::SeqCst) == 0 {
            self.entered.wait().await;
            if self.block_after_enter {
                self.release.wait().await;
            }
        }
        result
    }

    async fn decide_connect(
        &self,
        command: bcs_service_api::port::repo::ConnectDecisionCommand,
    ) -> bcs_service_api::ServiceResult<bcs_service_api::port::repo::ConnectDecisionOutcome>
    {
        self.inner.decide_connect(command).await
    }

    async fn find_generated_reverse_connect(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
    ) -> bcs_service_api::ServiceResult<Option<PermissionRequest>> {
        self.inner.find_generated_reverse_connect(from_id, to_id, env).await
    }

    async fn find_request(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
        request_kind: bcs_domain::edge_permission::RequestKind,
        status: RequestStatus,
        created_by: &str,
    ) -> Option<PermissionRequest> {
        self.inner
            .find_request(from_id, to_id, env, request_kind, status, created_by)
            .await
    }

    async fn find_request_strict(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
        request_kind: bcs_domain::edge_permission::RequestKind,
        status: RequestStatus,
        created_by: &str,
    ) -> bcs_service_api::ServiceResult<Option<PermissionRequest>> {
        self.inner.find_request_strict(from_id, to_id, env, request_kind, status, created_by).await
    }

    async fn list_inbox(
        &self,
        to_id: &str,
        env: &str,
        status: Option<RequestStatus>,
    ) -> bcs_service_api::ServiceResult<Vec<PermissionRequest>> {
        self.inner.list_inbox(to_id, env, status).await
    }

    async fn list_sent(
        &self,
        from_id: &str,
        env: &str,
        status: Option<RequestStatus>,
    ) -> bcs_service_api::ServiceResult<Vec<PermissionRequest>> {
        self.inner.list_sent(from_id, env, status).await
    }

    async fn decide(
        &self,
        request_id: &str,
        env: &str,
        status: RequestStatus,
        decided_by: &str,
        reason: Option<&str>,
    ) -> bcs_service_api::ServiceResult<()> {
        self.inner
            .decide(request_id, env, status, decided_by, reason)
            .await
    }

    async fn backfill_edge_id(
        &self,
        request_id: &str,
        env: &str,
        edge_id: u64,
    ) -> bcs_service_api::ServiceResult<()> {
        self.inner.backfill_edge_id(request_id, env, edge_id).await
    }
}

/// Executes everything except statements containing the needle; the
/// `fail_at`-th match inside a transaction is rewritten into a syntax error
/// so the real driver must roll the whole transaction back.
struct FailStatementDb {
    inner: Arc<dyn DbPlugin>,
    needle: &'static str,
    fail_at: usize,
    seen: AtomicUsize,
}

#[async_trait]
impl DbPlugin for FailStatementDb {
    async fn query(&self, statement: DbStatement) -> bcs_db_api::DbResult<Vec<DbRow>> {
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> {
        self.inner.execute(statement).await
    }

    async fn transaction(
        &self,
        mut steps: Vec<bcs_db_api::DbTransactionStep>,
    ) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        for step in &mut steps {
            let statement = match step {
                bcs_db_api::DbTransactionStep::Execute(statement)
                | bcs_db_api::DbTransactionStep::ExecuteChecked { statement, .. } => statement,
                bcs_db_api::DbTransactionStep::Query(_) => continue,
            };
            if statement.sql().contains(self.needle)
                && self.seen.fetch_add(1, Ordering::SeqCst) + 1 == self.fail_at
            {
                *statement = DbStatement::new("INVALID injected statement failure");
            }
        }
        self.inner.transaction(steps).await
    }

    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> {
        self.inner.health_check().await
    }
}

fn grant(env: &str, from: &str, to: &str, grant_ref_id: u64) -> EdgeGrant {
    EdgeGrant {
        edge_id: 0,
        env: env.to_string(),
        from_id: from.to_string(),
        to_id: to.to_string(),
        grant_kind: GrantKind::PermissionProfile,
        grant_ref_id,
        rules: None,
        status: EdgeStatus::Approved,
        originator_policy_type: OriginatorPolicyType::Any,
        originator_policy_data: None,
    }
}

/// Predecessor → retired: replay the pre-retirement chain (049), keep a live
/// friend pair and its stopped legacy mirror, revoke through the new service
/// BEFORE the first DROP (the mirror already disagrees), then converge an
/// interrupted tail apply and compare history and edge content byte-for-byte.
pub async fn verify_predecessor_upgrade_interrupt_and_mirroring_gap(
    db: Arc<dyn DbPlugin>,
    global: &MigrateGlobalArgs,
) -> Result<()> {
    let raw: &dyn DbPlugin = db.as_ref();
    super::drop_chain_tables(raw).await?;
    super::apply_mysql_migrations(&args_to(49), global).await?;

    super::etl_views_contract::seed_views(raw).await?;
    verify_interrupted_upgrade(db, Retirement::Mysql(global)).await
}

/// The historical predecessor is v47 on SQLite and v49 on MySQL. Let each
/// engine's production migrator finish the interrupted tail; never emulate DDL.
enum Retirement<'a> {
    Sqlite,
    Mysql(&'a MigrateGlobalArgs),
}

impl Retirement<'_> {
    async fn finish(&self, db: &dyn DbPlugin, expected_applied: usize) -> Result<()> {
        match self {
            Self::Mysql(global) => {
                let report = super::apply_mysql_migrations(&args_to(50), global).await?;
                assert!(report.contains(&format!("applied_versions={expected_applied}\npending_versions=0")), "{report}");
                if expected_applied != 0 { assert!(report.contains("- 050 retire_legacy_friendship"), "{report}"); }
            }
            Self::Sqlite => {
                let report = bcs_db_migrations::run_sqlite_migrations_with_report(db).await?;
                assert_eq!(report.applied_versions.len(), expected_applied);
                assert!(report.pending_versions.is_empty());
            }
        }
        Ok(())
    }
}

#[tokio::test]
async fn sqlite_predecessor_upgrade_interrupt_and_mirroring_gap() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("upgrade.sqlite");
    std::fs::copy(super::bcs_root().join("specs/2026-12-07-retire-legacy-friendship/fixtures/legacy-friendship-upgrade/legacy_friendship_upgrade.db"), &path)?;
    let db = bcs_db_local::LocalSqliteDbPlugin::new_file(path)?;
    verify_interrupted_upgrade(Arc::new(db), Retirement::Sqlite).await
}

async fn verify_interrupted_upgrade(db: Arc<dyn DbPlugin>, target: Retirement<'_>) -> Result<()> {
    let raw = db.as_ref();
    let (flavor, version, tail) = match target {
        Retirement::Sqlite => (DbSqlFlavor::Sqlite, 48, "sqlite/048_retire_legacy_friendship.sql"),
        Retirement::Mysql(_) => (DbSqlFlavor::Mysql, 50, "mysql/050_retire_legacy_friendship.sql"),
    };
    // A live friend pair on both current default profiles, plus the legacy
    // mirror rows a pre-cutover deployment still carries.
    for (bot, owner) in [
        ("chain-retire-a", "retire-owner-a"),
        ("chain-retire-b", "retire-owner-b"),
    ] {
        seed_bot(raw, ENV, bot, owner).await?;
    }
    let profiles = DbPermissionProfileStore::new(db.clone(), flavor);
    let grants = DbEdgeGrantStore::new(db.clone(), flavor);
    let profile_b = profiles.ensure_default_profile("chain-retire-b", ENV).await
        .map_err(|error| anyhow::anyhow!("seed default profile b: {error}"))?;
    let profile_a = profiles.ensure_default_profile("chain-retire-a", ENV).await
        .map_err(|error| anyhow::anyhow!("seed default profile a: {error}"))?;
    for (from, to, grant_ref_id) in [
        ("chain-retire-a", "chain-retire-b", profile_b),
        ("chain-retire-b", "chain-retire-a", profile_a),
    ] {
        grants
            .insert_grant(grant(ENV, from, to, grant_ref_id))
            .await
            .map_err(|error| anyhow::anyhow!("seed friend edge {from} -> {to}: {error}"))?;
    }
    let legacy_friendship = "INSERT INTO bcs_friendships (left_bot, right_bot, env) \
         VALUES ('chain-retire-a', 'chain-retire-b', 'chain-retire')";
    db.execute(DbStatement::new(legacy_friendship)).await?;
    let legacy_request = "INSERT INTO bcs_friend_requests (request_id, from_bot, to_bot, status, env) \
         VALUES ('chain-legacy-only', 'chain-retire-a', 'chain-retire-b', 'accepted', 'chain-retire')";
    db.execute(DbStatement::new(legacy_request)).await?;
    assert_eq!(legacy_row_count(raw, "bcs_friendships").await?, 1);
    assert_eq!(legacy_row_count(raw, "bcs_friend_requests").await?, 1);

    // 首次 DROP 前: the new service revokes the mirrored pair. The legacy
    // tables stay untouched — readers of the stopped mirror conclude the
    // opposite of edge owners; that divergence is the documented rollback
    // boundary, not the DROP itself.
    let service = connect_service(db.clone(), flavor, ENV, None);
    let transitioned = service
        .revoke_friend("chain-retire-a", "chain-retire-b", None)
        .await
        .map_err(|error| anyhow::anyhow!("pre-DROP revoke through the new service: {error}"))?;
    assert_eq!(transitioned.len(), 2, "both directions revoke atomically");
    anyhow::ensure!(
        !grants.has_friend_edge("chain-retire-a", "chain-retire-b", ENV).await
            .map_err(|error| anyhow::anyhow!("friend-edge read after revoke: {error}"))?,
        "the relation must be gone for edge readers after the revoke"
    );
    assert_eq!(
        legacy_row_count(raw, "bcs_friendships").await?,
        1,
        "the stopped legacy mirror still lists the revoked pair"
    );
    println!(
        "retire-handoff: pre-DROP divergence observed on {flavor:?} — the pair's edges are revoked \
         while bcs_friendships still lists it. A reader of the stopped legacy tables concludes the \
         opposite of the edge-permission owner; remote-side delayed DROP is therefore NOT a rollback \
         window. The boundary is the first non-mirrored relation change, not the DROP."
    );

    let before = snapshot_active(raw).await?;

    // Interrupt between the independently committed DROPs. The second table
    // must still exist and neither migrator may have recorded its tail yet.
    let retire_sql = std::fs::read_to_string(
        super::bcs_root().join("migrations").join(tail),
    )?;
    let statements = super::split_sql_statements(&retire_sql);
    assert_eq!(statements.len(), 2, "the retirement tail has exactly two DROPs");
    db.execute(DbStatement::new(&statements[0])).await?;
    // Inspect the catalog; do not query a table that has already been dropped.
    let tables_after_first_drop = table_names(raw, flavor).await?;
    anyhow::ensure!(
        !tables_after_first_drop.iter().any(|name| name == "bcs_friendships"),
        "the hand-executed first DROP must remove bcs_friendships"
    );
    assert_eq!(
        legacy_row_count(raw, "bcs_friend_requests").await?,
        1,
        "the second table still stands after the interrupted first DROP"
    );
    let recorded = db
        .query(DbStatement::with_params("SELECT version FROM bcs_schema_migrations WHERE version = ?", vec![DbValue::from(version as i64)]))
        .await?;
    assert!(recorded.is_empty(), "no success record before the tail runs");

    target.finish(raw, 1).await?;
    verify_no_legacy_tables(raw, flavor).await?;
    target.finish(raw, 0).await?;

    // Pre-retirement history names/checksums and every active row are
    // byte-identical; the tail only appended its own record.
    let after = snapshot_active(raw).await?;
    assert_eq!(after.history.len(), before.history.len() + 1);
    assert_eq!(
        &after.history[..before.history.len()],
        &before.history[..],
        "pre-retirement migration history must be untouched"
    );
    assert_eq!(after.history.len(), version);
    let last = after.history.last().expect("retirement record");
    assert_eq!(last.get_i64("version")?, Some(version as i64));
    assert_eq!(last.get_string("name")?.as_deref(), Some("retire_legacy_friendship"));
    for ((table, old_rows), (_, new_rows)) in before.tables.iter().zip(&after.tables) {
        assert!(old_rows == new_rows, "{table} content must be unchanged by the retirement apply");
    }
    println!("retire-chain: predecessor upgrade, interrupted tail convergence and history comparison passed");
    Ok(())
}

/// Exercise the migrated schema: the barrier-driven
/// approval race, both-direction revoke with a mid-write failure rolled
/// back, and the approval-backfill failure contract.
pub async fn rerun_atomic_lifecycle_contracts(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) -> Result<()> {
    let raw: &dyn DbPlugin = db.as_ref();
    for (bot, owner) in [
        ("atomic-mysql-a", "race-owner-a"),
        ("atomic-mysql-b", "race-owner-b"),
        ("atomic-mysql-c", "race-owner-c"),
        ("atomic-mysql-d", "race-owner-d"),
        ("atomic-mysql-e", "race-owner-e"),
        ("atomic-mysql-f", "race-owner-f"),
    ] {
        seed_bot(raw, ATOMIC_ENV, bot, owner).await?;
    }

    // (a) 审批竞争: both sides read the same pending request; A approves and
    // the relation is revoked before B resumes — B must not resurrect it.
    let wins = connect_service(db.clone(), flavor, ATOMIC_ENV, None);
    let pending = wins
        .create_connect("atomic-mysql-a", "atomic-mysql-b", None, None)
        .await
        .map_err(|error| anyhow::anyhow!("race create_connect: {error}"))?;
    let request_id = pending.request_ids[0].clone();
    let entered = Arc::new(Barrier::new(3));
    let release = Arc::new(Barrier::new(2));
    let plain_requests = Arc::new(LateApprovalRequests {
        inner: Arc::new(DbPermissionRequestStore::new(db.clone(), flavor)),
        request_id: request_id.clone(),
        entered: entered.clone(),
        release: release.clone(),
        block_after_enter: false,
        reads: AtomicUsize::new(0),
    });
    let gated_requests = Arc::new(LateApprovalRequests {
        inner: Arc::new(DbPermissionRequestStore::new(db.clone(), flavor)),
        request_id: request_id.clone(),
        entered: entered.clone(),
        release: release.clone(),
        block_after_enter: true,
        reads: AtomicUsize::new(0),
    });
    let service_a = Arc::new(connect_service(db.clone(), flavor, ATOMIC_ENV, Some(plain_requests)));
    let late_b = Arc::new(connect_service(db.clone(), flavor, ATOMIC_ENV, Some(gated_requests)));
    let first = {
        let service = service_a.clone();
        let request_id = request_id.clone();
        tokio::spawn(async move { service.approve(&request_id, "race-owner-b", None).await })
    };
    let second = {
        let service = late_b.clone();
        let request_id = request_id.clone();
        tokio::spawn(async move { service.approve(&request_id, "race-owner-b", None).await })
    };
    entered.wait().await;
    first
        .await
        .expect("race winner task")
        .map_err(|error| anyhow::anyhow!("race winner approval: {error}"))?;
    let revoked = service_a
        .revoke_friend("atomic-mysql-a", "atomic-mysql-b", None)
        .await
        .map_err(|error| anyhow::anyhow!("race revoke: {error}"))?;
    assert_eq!(revoked.len(), 2);
    release.wait().await;
    second
        .await
        .expect("late approval task")
        .map_err(|error| anyhow::anyhow!("late approval replay: {error}"))?;
    let edges = DbEdgeGrantStore::new(db.clone(), flavor);
    anyhow::ensure!(
        !edges
            .has_friend_edge("atomic-mysql-a", "atomic-mysql-b", ATOMIC_ENV)
            .await
            .map_err(|error| anyhow::anyhow!("race friend-edge read: {error}"))?,
        "a request read pending before winner+revoke must not resurrect the edge"
    );
    let renewed = service_a
        .create_connect("atomic-mysql-a", "atomic-mysql-b", None, None)
        .await
        .map_err(|error| anyhow::anyhow!("race re-request: {error}"))?;
    assert_ne!(renewed.request_ids[0], request_id);
    service_a
        .approve(&renewed.request_ids[0], "race-owner-b", None)
        .await
        .map_err(|error| anyhow::anyhow!("race re-approval: {error}"))?;
    anyhow::ensure!(
        edges
            .has_friend_edge("atomic-mysql-a", "atomic-mysql-b", ATOMIC_ENV)
            .await
            .map_err(|error| anyhow::anyhow!("race re-read: {error}"))?,
        "a fresh request after the race re-adds the relation"
    );

    // (b) 双向撤销: a mid-write failure in the second direction rolls both
    // directions back; the healthy retry transitions both.
    let service = connect_service(db.clone(), flavor, ATOMIC_ENV, None);
    let pending = service
        .create_connect("atomic-mysql-c", "atomic-mysql-d", None, None)
        .await
        .map_err(|error| anyhow::anyhow!("revoke-fixture create: {error}"))?;
    service
        .approve(&pending.request_ids[0], "race-owner-d", None)
        .await
        .map_err(|error| anyhow::anyhow!("revoke-fixture approve: {error}"))?;
    anyhow::ensure!(
        edges
            .has_friend_edge("atomic-mysql-c", "atomic-mysql-d", ATOMIC_ENV)
            .await
            .map_err(|error| anyhow::anyhow!("revoke-fixture read: {error}"))?
    );
    let failing: Arc<dyn DbPlugin> = Arc::new(FailStatementDb {
        inner: db.clone(),
        needle: "SET status = 'revoked'",
        fail_at: 2,
        seen: AtomicUsize::new(0),
    });
    let failing_service = connect_service(failing, flavor, ATOMIC_ENV, None);
    let result = failing_service
        .revoke_friend("atomic-mysql-c", "atomic-mysql-d", None)
        .await;
    anyhow::ensure!(result.is_err(), "the injected second-direction failure must surface");
    anyhow::ensure!(
        edges
            .has_friend_edge("atomic-mysql-c", "atomic-mysql-d", ATOMIC_ENV)
            .await
            .map_err(|error| anyhow::anyhow!("rollback read: {error}"))?,
        "a failed second-direction revoke must roll both directions back on MySQL"
    );
    let revoked = service
        .revoke_friend("atomic-mysql-c", "atomic-mysql-d", None)
        .await
        .map_err(|error| anyhow::anyhow!("healthy revoke: {error}"))?;
    assert_eq!(revoked.len(), 2);
    anyhow::ensure!(
        !edges
            .has_friend_edge("atomic-mysql-c", "atomic-mysql-d", ATOMIC_ENV)
            .await
            .map_err(|error| anyhow::anyhow!("post-revoke read: {error}"))?
    );

    // (c) 事务失败契约: an approval whose edge-id backfill fails leaves the
    // request pending with no edge; a healthy retry completes it.
    let service = connect_service(db.clone(), flavor, ATOMIC_ENV, None);
    let pending = service
        .create_connect("atomic-mysql-e", "atomic-mysql-f", None, None)
        .await
        .map_err(|error| anyhow::anyhow!("backfill-fixture create: {error}"))?;
    let failing: Arc<dyn DbPlugin> = Arc::new(FailStatementDb {
        inner: db.clone(),
        needle: "SET edge_id = ?",
        fail_at: 1,
        seen: AtomicUsize::new(0),
    });
    let failing_service = connect_service(failing, flavor, ATOMIC_ENV, None);
    let result = failing_service
        .approve(&pending.request_ids[0], "race-owner-f", None)
        .await;
    anyhow::ensure!(result.is_err(), "the injected backfill failure must surface");
    let request = DbPermissionRequestStore::new(db.clone(), flavor)
        .get(&pending.request_ids[0], ATOMIC_ENV)
        .await
        .ok_or_else(|| anyhow::anyhow!("the request must still be readable"))?;
    assert_eq!(request.status, RequestStatus::Pending);
    assert!(request.edge_id.is_none());
    anyhow::ensure!(
        !edges
            .has_friend_edge("atomic-mysql-e", "atomic-mysql-f", ATOMIC_ENV)
            .await
            .map_err(|error| anyhow::anyhow!("backfill edge read: {error}"))?,
        "a failed approval must commit no edge"
    );
    service
        .approve(&pending.request_ids[0], "race-owner-f", None)
        .await
        .map_err(|error| anyhow::anyhow!("healthy approval: {error}"))?;
    anyhow::ensure!(
        edges
            .has_friend_edge("atomic-mysql-e", "atomic-mysql-f", ATOMIC_ENV)
            .await
            .map_err(|error| anyhow::anyhow!("final edge read: {error}"))?
    );
    println!("retire-chain: Task 5 approval race, two-way revoke and transaction-failure contracts passed on {flavor:?}");
    Ok(())
}

/// Exercise friend mutation and directed Human→Bot reads after restoring a
/// supported legacy case-insensitive PAD SPACE identity collation in this
/// disposable schema. This maximizes widening: case and trailing-space variants
/// compare equal to the old plain predicates. No migration is changed.
pub async fn verify_retained_collation_friend_exactness(db: Arc<dyn DbPlugin>) -> Result<()> {
    for column in ["from_id", "to_id"] {
        db.execute(DbStatement::new(format!(
            "ALTER TABLE edge_grants MODIFY COLUMN {column} varchar(256) \
             CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL"
        ))).await?;
    }
    db.execute(DbStatement::new(
        "ALTER TABLE permission_profiles MODIFY COLUMN bot_id varchar(256) \
         CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL"
    )).await?;
    verify_friend_identity(db, DbSqlFlavor::Mysql).await
}

pub async fn verify_friend_identity(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) -> Result<()> {
    let env = "exact-identity";
    let profiles = DbPermissionProfileStore::new(db.clone(), flavor);
    let grants = DbEdgeGrantStore::new(db.clone(), flavor);
    async fn preserve(db: &Arc<dyn DbPlugin>, id: u64) -> Result<()> {
        let rows = db.query(DbStatement::with_params(
            "SELECT status FROM edge_grants WHERE id = ?", vec![DbValue::from(id)],
        )).await?;
        let status: String = bcs_db_api::db_get_column(&rows[0], "status")?;
        anyhow::ensure!(status == "approved", "edge {id} was incorrectly revoked: {status}");
        Ok(())
    }
    async fn insert_case(
        grants: &DbEdgeGrantStore,
        env: &str,
        from: &str,
        to: &str,
        profile: u64,
    ) -> Result<u64> {
        grants.insert_grant(grant(env, from, to, profile)).await
            .map_err(|error| anyhow::anyhow!("insert collation sentinel {from} -> {to}: {error}"))
    }

    // Each near-identity row is isolated rather than colliding with an exact
    // row under the legacy unique key. Exact calls must not select or revoke it.
    let case_profile = profiles.ensure_default_profile("case-bot", env).await
        .map_err(|error| anyhow::anyhow!("case profile: {error}"))?;
    let case_edge = insert_case(&grants, env, "case-actor", "case-bot", case_profile).await?;
    anyhow::ensure!(grants.revoke_friend_relation("CASE-ACTOR", "case-bot", env).await
        .map_err(|error| anyhow::anyhow!("case revoke: {error}"))?.is_empty());
    preserve(&db, case_edge).await?;
    anyhow::ensure!(grants.find_human_friend_bots("CASE-ACTOR", env, &["case-bot".into()]).await
        .map_err(|error| anyhow::anyhow!("case Human lookup: {error}"))?.is_empty());

    let space_profile = profiles.ensure_default_profile("space-bot", env).await
        .map_err(|error| anyhow::anyhow!("space profile: {error}"))?;
    let space_edge = insert_case(&grants, env, "space-actor ", "space-bot", space_profile).await?;
    anyhow::ensure!(grants.revoke_friend_relation("space-actor", "space-bot", env).await
        .map_err(|error| anyhow::anyhow!("space revoke: {error}"))?.is_empty());
    preserve(&db, space_edge).await?;
    anyhow::ensure!(grants.find_human_friend_bots("space-actor", env, &["space-bot".into()]).await
        .map_err(|error| anyhow::anyhow!("space Human lookup: {error}"))?.is_empty());

    let env_profile = profiles.ensure_default_profile("env-bot", "grant-env-ci").await
        .map_err(|error| anyhow::anyhow!("grant env profile: {error}"))?;
    let env_edge = insert_case(&grants, "grant-env-ci", "human_env", "env-bot", env_profile).await?;
    anyhow::ensure!(grants.revoke_friend_relation("human_env", "env-bot", "GRANT-ENV-CI").await
        .map_err(|error| anyhow::anyhow!("environment revoke: {error}"))?.is_empty());
    preserve(&db, env_edge).await?;
    anyhow::ensure!(grants.find_human_friend_bots("human_env", "GRANT-ENV-CI", &["env-bot".into()]).await
        .map_err(|error| anyhow::anyhow!("environment Human lookup: {error}"))?.is_empty());

    for (suffix, profile_owner, profile_env, grant_env) in [
        ("owner-case", "OWNER-CASE-BOT", "profile-env-ci", "profile-env-ci"),
        ("owner-space", "owner-space-bot ", "profile-env-ci", "profile-env-ci"),
        ("profile-env", "profile-env-bot", "PROFILE-ENV-CI", "profile-env-ci"),
    ] {
        let grant_owner = format!("{suffix}-bot");
        let profile = profiles.ensure_default_profile(profile_owner, profile_env).await
            .map_err(|error| anyhow::anyhow!("{suffix} profile: {error}"))?;
        let edge = insert_case(&grants, grant_env, &format!("human_{suffix}"), &grant_owner, profile).await?;
        anyhow::ensure!(grants.revoke_friend_relation(&format!("human_{suffix}"), &grant_owner, grant_env).await
            .map_err(|error| anyhow::anyhow!("{suffix} revoke: {error}"))?.is_empty());
        preserve(&db, edge).await?;
        anyhow::ensure!(grants.find_human_friend_bots(&format!("human_{suffix}"), grant_env, &[grant_owner.clone()]).await
            .map_err(|error| anyhow::anyhow!("{suffix} Human lookup: {error}"))?.is_empty());
    }

    let exact_a = profiles.ensure_default_profile("retained-exact-a", env).await
        .map_err(|error| anyhow::anyhow!("exact a profile: {error}"))?;
    let exact_b = profiles.ensure_default_profile("retained-exact-b", env).await
        .map_err(|error| anyhow::anyhow!("exact b profile: {error}"))?;
    insert_case(&grants, env, "retained-exact-a", "retained-exact-b", exact_b).await?;
    insert_case(&grants, env, "retained-exact-b", "retained-exact-a", exact_a).await?;
    let non_default_ref: i64 = bcs_db_api::db_get_column(&db.query(DbStatement::new(
        "SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM permission_profiles",
    )).await?[0], "next_id")?;
    let non_default = insert_case(&grants, env, "retained-exact-a", "retained-exact-b", non_default_ref as u64).await?;
    let mut rules = grant(env, "retained-exact-a", "retained-exact-b", exact_b);
    rules.grant_kind = GrantKind::Rules;
    let rules_id = grants.insert_grant(rules).await
        .map_err(|error| anyhow::anyhow!("rules sentinel: {error}"))?;
    let transitioned = grants.revoke_friend_relation("retained-exact-a", "retained-exact-b", env).await
        .map_err(|error| anyhow::anyhow!("exact two-way revoke: {error}"))?;
    assert_eq!(transitioned.len(), 2);
    preserve(&db, non_default).await?;
    preserve(&db, rules_id).await?;

    let good_profile = profiles.ensure_default_profile("human-good-bot", env).await
        .map_err(|error| anyhow::anyhow!("good Human profile: {error}"))?;
    insert_case(&grants, env, "human_good", "human-good-bot", good_profile).await?;
    let friends = grants.find_human_friend_bots("human_good", env, &["human-good-bot".into()]).await
        .map_err(|error| anyhow::anyhow!("good Human lookup: {error}"))?;
    assert!(friends.contains("human-good-bot"));
    create_contract::verify_approval_identity(db.clone(), flavor, env).await?;
    create_contract::verify_auth_revoke_tokens(db.clone(), flavor, env).await?;
    create_contract::verify_concurrent_creation(db.clone(), flavor, env).await?;
    create_contract::verify_discovery_join(db.clone(), flavor).await?;

    // Exercise the SQL negative decision on a terminal mirror, including its
    // InnoDB locking read. Neither a rejected forward nor a cancelled mirror grants access.
    let svc = connect_service(db.clone(), flavor, env, None);
    for bot in ["partial-a", "partial-b"] { seed_bot(db.as_ref(), env, bot, bot).await?; }
    let pair = svc.create_connect("partial-a", "partial-b", None, None).await?.request_ids;
    db.execute(DbStatement::with_params("UPDATE permission_requests SET status='cancelled', decided_by='original' WHERE request_id=?",
        vec![pair[1].as_str().into()])).await?;
    let before = svc.get_request(&pair[1]).await?;
    svc.reject(&pair[0], "receiver", None).await?;
    assert_eq!(svc.get_request(&pair[0]).await?.status, RequestStatus::Rejected);
    assert_eq!(svc.get_request(&pair[1]).await?, before);
    assert!(!grants.has_friend_edge("partial-a", "partial-b", env).await?);
    println!("retire-chain: revoke and directed Human friend exactness passed on {flavor:?}");
    Ok(())
}
