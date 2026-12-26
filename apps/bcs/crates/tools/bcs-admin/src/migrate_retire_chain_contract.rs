//! Retirement contract shared by the ordinary SQLite suite and the real MySQL
//! migration-chain gate. Both drivers exercise pre-DROP divergence, interrupted
//! retirement, idempotent retry, and byte-exact identity.
//! Only the MySQL gate changes/restores legacy collation semantics in its
//! disposable database and exercises InnoDB locks and unique-key collisions.

use std::sync::Arc;

use anyhow::Result;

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
/// optionally supplied request store for the creation contracts.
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
    /// New migrations appended after the retirement tail also apply on the
    /// SQLite chain; MySQL stops at the selected 050 target. Bumped for the
    /// sqlite 052 event_scope_epoch_backfill CR migration.
    fn tail_applied(&self) -> usize {
        match self {
            Self::Sqlite => 5,
            Self::Mysql(_) => 1,
        }
    }

    /// Rows appended to bcs_schema_migrations after the interrupted prefix
    /// also include later sqlite versions; bumped for sqlite 052
    /// (event_scope_epoch_backfill), which adds a fourth post-tail row.
    fn history_tail(&self) -> usize {
        match self {
            Self::Sqlite => 4,
            Self::Mysql(_) => 0,
        }
    }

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

    // Non-empty native request and ownership sentinels make preservation of
    // the active ledgers observable, not just equality of empty tables.
    for sql in [
        "INSERT INTO permission_requests (request_id,env,from_id,to_id,request_kind,status,created_by) VALUES ('chain-native-pending','chain-retire','chain-retire-a','chain-retire-b','connect','pending','retire-owner-a')",
        "INSERT INTO bcs_actor_relations (from_id,to_id,env,kinds,is_creator) VALUES ('human_retire-owner-a','chain-retire-a','chain-retire',0,1)",
    ] { raw.execute(DbStatement::new(sql)).await?; }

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

    target.finish(raw, target.tail_applied()).await?;
    verify_no_legacy_tables(raw, flavor).await?;
    target.finish(raw, 0).await?;

    // Pre-retirement history names/checksums and every active row are
    // byte-identical; the tail only appended its own records.
    let after = snapshot_active(raw).await?;
    assert_eq!(after.history.len(), before.history.len() + target.tail_applied());
    assert_eq!(
        &after.history[..before.history.len()],
        &before.history[..],
        "pre-retirement migration history must be untouched"
    );
    assert_eq!(after.history.len(), version + target.history_tail());
    let retirement = after
        .history
        .iter()
        .find(|record| record.get_i64("version").ok().flatten() == Some(version as i64))
        .expect("retirement record");
    assert_eq!(
        retirement.get_string("name")?.as_deref(),
        Some("retire_legacy_friendship")
    );
    if matches!(target, Retirement::Sqlite) {
        for (offset, name) in ["collaboration_checkpoint_progress_version", "chat_dist_sessions", "bot_policy_profile"].iter().enumerate() {
            let record = &after.history[version + offset];
            assert_eq!(record.get_i64("version")?, Some((version + offset + 1) as i64));
            assert_eq!(record.get_string("name")?.as_deref(), Some(*name));
        }
    }
    for ((table, old_rows), (_, new_rows)) in before.tables.iter().zip(&after.tables) {
        assert!(old_rows == new_rows, "{table} content must be unchanged by the retirement apply");
    }
    println!("retire-chain: predecessor upgrade, interrupted tail convergence and history comparison passed");
    Ok(())
}

/// Real InnoDB claims only: no service preflight, fake DB or timing wrapper.
pub async fn verify_mysql_decision_fencing(db: Arc<dyn DbPlugin>) -> Result<()> {
    use bcs_service_api::port::repo::{ConnectDecisionCommand, ConnectDecisionOutcome};
    let env = "retire-fence";
    let flavor = DbSqlFlavor::Mysql;
    let profiles = DbPermissionProfileStore::new(db.clone(), flavor);
    let profile_a = profiles.ensure_default_profile("fence-a", env).await?;
    let profile_b = profiles.ensure_default_profile("fence-b", env).await?;
    let requests = DbPermissionRequestStore::new(db.clone(), flavor);
    for (id, from, to) in [("fence-f", "fence-a", "fence-b"), ("fence-r", "fence-b", "fence-a")] {
        db.execute(DbStatement::with_params(
            "INSERT INTO permission_requests (request_id,env,from_id,to_id,request_kind,status,created_by) VALUES (?,?,?,?,'connect','pending','fence-a')",
            vec![id.into(), env.into(), from.into(), to.into()],
        )).await?;
    }
    let stale = ConnectDecisionCommand {
        request_id: "fence-f".into(), env: env.into(), status: RequestStatus::Approved,
        decided_by: "fence-owner".into(), decision_reason: None, reverse_request_id: Some("fence-r".into()),
        approval_edges: vec![grant(env, "fence-a", "fence-b", profile_b), grant(env, "fence-b", "fence-a", profile_a)],
    };
    let ConnectDecisionOutcome::Applied { mut edge_ids } = requests.decide_connect(stale.clone()).await? else {
        anyhow::bail!("the initial pending approval must win");
    };
    assert_eq!(edge_ids.len(), 2);
    let first = DbEdgeGrantStore::new(db.clone(), flavor);
    let second = DbEdgeGrantStore::new(db, flavor);
    let (a, b) = tokio::join!(first.revoke_friend_relation("fence-a", "fence-b", env), second.revoke_friend_relation("fence-a", "fence-b", env));
    let (mut a, mut b) = (a?, b?);
    assert!((a.len() == 2 && b.is_empty()) || (b.len() == 2 && a.is_empty()), "exactly one repo must own both transitions");
    a.append(&mut b);
    a.sort_unstable(); edge_ids.sort_unstable();
    assert_eq!(a, edge_ids);
    assert_eq!(requests.decide_connect(stale).await?, ConnectDecisionOutcome::NotPending);
    assert!(!first.has_friend_edge("fence-a", "fence-b", env).await?);
    assert!(!second.has_friend_edge("fence-b", "fence-a", env).await?);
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
    // An ignored insert for a near identity must never borrow the existing default.
    let profiles = DbPermissionProfileStore::mysql(db.clone());
    let original = profiles.ensure_default_profile("profile-owner", "profile-env").await?;
    for bot in ["PROFILE-OWNER", "profile-owner "] {
        anyhow::ensure!(profiles.ensure_default_profile(bot, "profile-env").await.is_err(),
            "accepted a non-exact default for {bot:?}");
    }
    // The environment column keeps its deployed collation. If the variant can
    // be inserted as a distinct key, it must get its own ID, never the original.
    if let Ok(id) = profiles.ensure_default_profile("profile-owner", "PROFILE-ENV").await {
        anyhow::ensure!(id != original, "accepted a default from a different environment");
    }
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
    let case_edge = insert_case(&grants, env, "human_case-actor", "case-bot", case_profile).await?;
    anyhow::ensure!(grants.revoke_friend_relation("human_CASE-ACTOR", "case-bot", env).await
        .map_err(|error| anyhow::anyhow!("case revoke: {error}"))?.is_empty());
    preserve(&db, case_edge).await?;
    anyhow::ensure!(grants.find_human_friend_bots("human_CASE-ACTOR", env, &["case-bot".into()]).await
        .map_err(|error| anyhow::anyhow!("case Human lookup: {error}"))?.is_empty());

    let space_profile = profiles.ensure_default_profile("space-bot", env).await
        .map_err(|error| anyhow::anyhow!("space profile: {error}"))?;
    let space_edge = insert_case(&grants, env, "human_space-actor ", "space-bot", space_profile).await?;
    anyhow::ensure!(grants.revoke_friend_relation("human_space-actor", "space-bot", env).await
        .map_err(|error| anyhow::anyhow!("space revoke: {error}"))?.is_empty());
    preserve(&db, space_edge).await?;
    anyhow::ensure!(grants.find_human_friend_bots("human_space-actor", env, &["space-bot".into()]).await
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
    create_contract::verify_concurrent_creation(db.clone(), flavor, env).await?;
    create_contract::verify_discovery_join(db.clone(), flavor).await?;

    println!("retire-chain: revoke and directed Human friend exactness passed on {flavor:?}");
    Ok(())
}
