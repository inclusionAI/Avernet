//! Retire-legacy-friendship schema contract (spec §5.1).
//!
//! CONFORMANCE_WAIVED: `SpyDb` is a test-only recording double around
//! `LocalSqliteDbPlugin`, not a production impl (R25.2 precedent:
//! `bcs-system-message` test doubles).
//!
//! Two invariants, both proven against the REAL runner:
//!
//! - A fresh database never receives the two retired tables or their six
//!   indexes — a SQL spy over both bootstrap phases proves the CREATE
//!   statements are never executed (checking only the final sqlite_master
//!   cannot catch create-then-drop).
//! - An upgraded database drops them through one idempotent versioned
//!   migration; an interrupted apply (first DROP done, second pending, no
//!   success record) converges on retry, a DROP failure records no success,
//!   and pre-retirement history plus active edge/profile/request/relation
//!   rows stay byte-identical across runs and reopens.
//!
//! The retired set and the CREATE-header parsing below are the test oracle;
//! the production filter has its own copy and module tests.
use super::*;

use async_trait::async_trait;
use bcs_db_api::{DbExecuteResult, DbHealth, DbRow, DbTransactionStepResult};
use bcs_db_local::LocalSqliteDbPlugin;
use std::collections::BTreeSet;

/// The exact frozen set of retired bootstrap objects (test oracle).
const RETIRED_OBJECT_NAMES: [&str; 8] = [
    "bcs_friendships",
    "bcs_friend_requests",
    "uk_friendships_pair",
    "idx_friendships_left",
    "idx_friendships_right",
    "uk_friend_requests_req",
    "idx_friend_requests_from",
    "idx_friend_requests_to",
];

/// The version registered for the retirement migration; the pre-retirement
/// chain tail is everything below it.
const RETIRE_VERSION: i64 = 48;

fn is_retired_object_name(name: &str) -> bool {
    RETIRED_OBJECT_NAMES
        .iter()
        .any(|retired| retired.eq_ignore_ascii_case(name))
}

/// Parse the object name out of a `CREATE TABLE/INDEX/UNIQUE INDEX IF NOT
/// EXISTS <name>` header. Any other statement shape parses to `None`; this
/// is exact header-token parsing, never a substring match.
fn create_header_object_name(sql: &str) -> Option<&str> {
    let tokens: Vec<&str> = sql.split_whitespace().collect();
    if !tokens.first()?.eq_ignore_ascii_case("create") {
        return None;
    }
    let mut i = 1;
    if tokens.get(i)?.eq_ignore_ascii_case("unique") {
        i += 1;
    }
    if !tokens.get(i)?.eq_ignore_ascii_case("table")
        && !tokens.get(i)?.eq_ignore_ascii_case("index")
    {
        return None;
    }
    i += 1;
    for keyword in ["if", "not", "exists"] {
        if !tokens.get(i)?.eq_ignore_ascii_case(keyword) {
            return None;
        }
        i += 1;
    }
    tokens.get(i)?.split('(').next().filter(|name| !name.is_empty())
}

fn retire_migration_entry() -> &'static SqliteMigration {
    SQLITE_VERSIONED_MIGRATIONS
        .iter()
        .find(|migration| migration.version == RETIRE_VERSION)
        .expect("version 48 retire_legacy_friendship must be registered")
}

/// A DbPlugin that records every standalone executed statement and can be
/// armed to fail statements containing an armed (case-insensitive) needle.
struct SpyDb {
    inner: LocalSqliteDbPlugin,
    executed: std::sync::Mutex<Vec<String>>,
    fail_needle: std::sync::Mutex<Option<String>>,
}

impl SpyDb {
    fn new(inner: LocalSqliteDbPlugin) -> Self {
        Self {
            inner,
            executed: std::sync::Mutex::new(Vec::new()),
            fail_needle: std::sync::Mutex::new(None),
        }
    }

    fn executed_sql(&self) -> Vec<String> {
        self.executed
            .lock()
            .expect("executed lock")
            .clone()
    }

    fn fail_statements_containing(&self, needle: &str) {
        *self.fail_needle.lock().expect("fail needle lock") =
            Some(needle.to_ascii_uppercase());
    }

    fn clear_failures(&self) {
        *self.fail_needle.lock().expect("fail needle lock") = None;
    }

    fn should_fail(&self, sql: &str) -> bool {
        self.fail_needle
            .lock()
            .expect("fail needle lock")
            .as_ref()
            .is_some_and(|needle| sql.to_ascii_uppercase().contains(needle))
    }
}

#[async_trait]
impl DbPlugin for SpyDb {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        if self.should_fail(statement.sql()) {
            return Err(DbError::Backend("injected DROP failure".into()));
        }
        self.executed
            .lock()
            .expect("executed lock")
            .push(statement.sql().to_string());
        self.inner.execute(statement).await
    }

    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction(steps).await
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}

/// The brief's sqlite_master query: tables AND indexes of the two legacy
/// names must be empty on every fresh or upgraded database.
async fn retired_object_names(db: &dyn DbPlugin) -> DbResult<Vec<String>> {
    let rows = db
        .query(DbStatement::new(
            "SELECT name FROM sqlite_master \
             WHERE (type = 'table' AND name IN ('bcs_friendships', 'bcs_friend_requests')) \
                OR (type = 'index' AND tbl_name IN ('bcs_friendships', 'bcs_friend_requests')) \
             ORDER BY name",
        ))
        .await?;
    rows.iter()
        .map(|row| db_get_column(row, "name"))
        .collect()
}

async fn assert_active_schema_present(db: &dyn DbPlugin) -> DbResult<()> {
    for table in [
        "edge_grants",
        "permission_profiles",
        "permission_requests",
        "bcs_actor_relations",
        "bcs_bots",
    ] {
        assert!(
            table_exists(db, table).await?,
            "active table {table} must exist"
        );
    }
    Ok(())
}

async fn assert_retirement_recorded(db: &dyn DbPlugin) -> DbResult<()> {
    let entry = retire_migration_entry();
    assert_eq!(entry.name, "retire_legacy_friendship");
    let applied = applied_sqlite_migration(db, RETIRE_VERSION)
        .await?
        .expect("the retirement version must be recorded after a successful apply");
    assert_eq!(applied.name, entry.name);
    assert_eq!(applied.dialect, "sqlite");
    assert_eq!(applied.checksum, sqlite_migration_checksum(entry));
    Ok(())
}

#[derive(Debug, Clone, PartialEq)]
struct ActiveSnapshot {
    history: Vec<DbRow>,
    edges: Vec<DbRow>,
    profiles: Vec<DbRow>,
    requests: Vec<DbRow>,
    relations: Vec<DbRow>,
}

async fn snapshot_active(db: &dyn DbPlugin) -> DbResult<ActiveSnapshot> {
    Ok(ActiveSnapshot {
        history: db
            .query(DbStatement::new(format!(
                "SELECT version, name, dialect, checksum FROM bcs_schema_migrations \
                 WHERE version < {RETIRE_VERSION} ORDER BY version"
            )))
            .await?,
        edges: db
            .query(DbStatement::new("SELECT * FROM edge_grants ORDER BY id"))
            .await?,
        profiles: db
            .query(DbStatement::new(
                "SELECT * FROM permission_profiles ORDER BY id",
            ))
            .await?,
        requests: db
            .query(DbStatement::new(
                "SELECT * FROM permission_requests ORDER BY id",
            ))
            .await?,
        relations: db
            .query(DbStatement::new(
                "SELECT * FROM bcs_actor_relations ORDER BY id",
            ))
            .await?,
    })
}

/// Seed the two retired tables plus active-table rows an upgrade must never
/// touch: an approved and a revoked edge on a default profile, mixed new-store
/// request states, and ownership/subscription relation rows.
async fn seed_pre_cutover_rows(db: &dyn DbPlugin) -> DbResult<()> {
    db.execute(DbStatement::new(
        "INSERT INTO bcs_friend_requests (request_id, from_bot, to_bot, status, env) VALUES \
         ('old-pending', 'botA', 'botB', 'pending', 'dev'), \
         ('old-approved', 'botA', 'botB', 'accepted', 'dev'), \
         ('old-rejected', 'botA', 'botB', 'rejected', 'pre')",
    ))
    .await?;
    db.execute(DbStatement::new(
        "INSERT INTO bcs_friendships (left_bot, right_bot, env) VALUES \
         ('botA', 'botB', 'dev'), ('botB', 'botA', 'pre')",
    ))
    .await?;
    db.execute(DbStatement::new(
        "INSERT INTO permission_profiles \
         (id, bot_id, env, name, rules_template, revision, digest, is_default, status, created_by) \
         VALUES (501, 'botB', 'dev', 'default', '{}', 1, 'digest-botb', 1, 'active', 'ownerB')",
    ))
    .await?;
    db.execute(DbStatement::new(
        "INSERT INTO edge_grants (id, env, from_id, to_id, grant_kind, grant_ref_id, status) VALUES \
         (601, 'dev', 'botA', 'botB', 'permission_profile', 501, 'approved'), \
         (602, 'dev', 'botB', 'botA', 'permission_profile', 501, 'revoked')",
    ))
    .await?;
    db.execute(DbStatement::new(
        "INSERT INTO permission_requests \
         (request_id, edge_id, env, from_id, to_id, request_kind, status, created_by) VALUES \
         ('new-pending', NULL, 'dev', 'botC', 'botA', 'connect', 'pending', 'botC'), \
         ('new-approved', 601, 'dev', 'botA', 'botB', 'connect', 'approved', 'botA'), \
         ('new-rejected', NULL, 'pre', 'botB', 'botC', 'connect', 'rejected', 'botB')",
    ))
    .await?;
    db.execute(DbStatement::new(
        "INSERT INTO bcs_actor_relations (from_id, to_id, env, kinds, allow, deny, is_creator) VALUES \
         ('human_ownerB', 'botB', 'dev', 0, 0, 0, 1), \
         ('botA', 'botB', 'dev', 2, 1, 0, 0)",
    ))
    .await?;
    Ok(())
}

/// Build a database exactly as a pre-retirement deployment would look: the
/// current bootstrap tables phase, then the frozen legacy DDL for the
/// retired set only (this migration-focused test constructs the old schema
/// explicitly; normal fixtures never do), then every version before the
/// retirement apply, then the seeded rows.
async fn build_pre_retirement_fixture(db: &dyn DbPlugin) -> DbResult<()> {
    run_sqlite_bootstrap_tables(db).await?;
    for ddl in SQLITE_DDL_STATEMENTS.iter().copied() {
        if let Some(name) = create_header_object_name(ddl)
            && is_retired_object_name(name)
        {
            db.execute(DbStatement::new(ddl)).await?;
        }
    }
    for migration in SQLITE_VERSIONED_MIGRATIONS
        .iter()
        .filter(|migration| migration.version < RETIRE_VERSION)
    {
        apply_sqlite_migration(db, migration).await?;
    }
    seed_pre_cutover_rows(db).await
}

// ── fresh bootstrap: never create ─────────────────────────────────────────

#[tokio::test]
async fn bootstrap_phases_never_execute_retired_object_creates() -> DbResult<()> {
    let spy = SpyDb::new(LocalSqliteDbPlugin::new()?);
    run_sqlite_bootstrap_tables(&spy).await?;
    run_sqlite_bootstrap_indexes(&spy).await?;

    let mut created = BTreeSet::new();
    for sql in spy.executed_sql() {
        if let Some(name) = create_header_object_name(&sql) {
            created.insert(name.to_string());
        }
    }
    // Positive control: the spy really observed CREATE headers of retained
    // objects, so an empty retired intersection is evidence, not blindness.
    for retained in ["bcs_bots", "bcs_actor_relations", "uk_bots_bot_env"] {
        assert!(
            created.contains(retained),
            "spy must observe retained CREATE header {retained}"
        );
    }
    for retired in RETIRED_OBJECT_NAMES {
        assert!(
            !created.contains(retired),
            "bootstrap executed a CREATE for retired object {retired}"
        );
    }
    Ok(())
}

#[tokio::test]
async fn fresh_file_bootstrap_run_twice_creates_no_legacy_objects() -> DbResult<()> {
    let temp = tempfile::tempdir().expect("temp dir");
    let path = temp.path().join("fresh.db");
    {
        let db = LocalSqliteDbPlugin::new_file(&path)?;
        let first = run_sqlite_migrations_with_report(&db).await?;
        assert_eq!(
            first.applied_versions.len(),
            SQLITE_VERSIONED_MIGRATIONS.len(),
            "a fresh file applies every recorded version once"
        );
        assert!(
            retired_object_names(&db).await?.is_empty(),
            "first bootstrap must not create any retired table or index"
        );
        assert_active_schema_present(&db).await?;
    }
    {
        let reopened = LocalSqliteDbPlugin::new_file(&path)?;
        let second = run_sqlite_migrations_with_report(&reopened).await?;
        assert!(
            second.applied_versions.is_empty(),
            "the second run is fully recorded already: {second:?}"
        );
        assert!(
            retired_object_names(&reopened).await?.is_empty(),
            "restart must not rebuild any retired table or index"
        );
        assert_active_schema_present(&reopened).await?;
        assert_retirement_recorded(&reopened).await?;
    }
    Ok(())
}

#[test]
fn frozen_baseline_ddl_exposes_exactly_the_retired_set() {
    let retired_in_baseline: BTreeSet<String> = SQLITE_DDL_STATEMENTS
        .iter()
        .filter_map(|ddl| create_header_object_name(ddl))
        .filter(|name| is_retired_object_name(name))
        .map(str::to_string)
        .collect();
    let expected: BTreeSet<String> = RETIRED_OBJECT_NAMES
        .iter()
        .copied()
        .map(str::to_string)
        .collect();
    assert_eq!(
        retired_in_baseline, expected,
        "the frozen baseline DDL must expose exactly the eight retired objects"
    );
}

#[test]
fn retire_migration_files_drop_only_the_two_legacy_tables() {
    for (dialect, sql) in [
        (
            "sqlite",
            include_str!("../../../../../migrations/sqlite/048_retire_legacy_friendship.sql"),
        ),
        (
            "mysql",
            include_str!("../../../../../migrations/mysql/050_retire_legacy_friendship.sql"),
        ),
    ] {
        // Raw byte-exact content, no comment stripping: the plan fixes the
        // file at exactly the two DROP statements, so any reintroduced
        // comment, statement or wording change changes these bytes.
        assert_eq!(
            sql, "DROP TABLE IF EXISTS bcs_friendships;\nDROP TABLE IF EXISTS bcs_friend_requests;\n",
            "{dialect}: the retirement migration file must contain exactly the two DROP statements"
        );
        let upper = sql.to_ascii_uppercase();
        for forbidden in [
            "BCS_ACTOR_RELATIONS",
            "EDGE_GRANTS",
            "PERMISSION_PROFILES",
            "PERMISSION_REQUESTS",
            "DELETE",
            "INSERT",
            "UPDATE",
            "ALTER",
            "CREATE",
        ] {
            assert!(
                !upper.contains(forbidden),
                "{dialect}: the retirement migration must not reference {forbidden}"
            );
        }
    }
}

#[test]
fn sqlite_v48_checksum_covers_the_file_bytes_and_earlier_algorithm_is_unchanged() {
    let entry = retire_migration_entry();
    assert_eq!(entry.name, "retire_legacy_friendship");
    let mut hasher = Sha256::new();
    hasher.update(b"48\n");
    hasher.update(b"retire_legacy_friendship\n");
    hasher.update(include_bytes!(
        "../../../../../migrations/sqlite/048_retire_legacy_friendship.sql"
    ));
    assert_eq!(sqlite_migration_checksum(entry), hex::encode(hasher.finalize()));

    // The ≤47 algorithm stays untouched: version 47 still checksums
    // version + name + its file bytes, earlier ones version + name only.
    let v47 = SQLITE_VERSIONED_MIGRATIONS
        .iter()
        .find(|migration| migration.version == 47)
        .expect("version 47 dist_immutable_objects stays registered");
    let mut hasher = Sha256::new();
    hasher.update(b"47\n");
    hasher.update(b"dist_immutable_objects\n");
    hasher.update(include_bytes!(
        "../../../../../migrations/sqlite/047_dist_immutable_objects.sql"
    ));
    assert_eq!(
        sqlite_migration_checksum(v47),
        hex::encode(hasher.finalize()),
        "the pre-retirement checksum algorithm must stay unchanged"
    );
    let v46 = SQLITE_VERSIONED_MIGRATIONS
        .iter()
        .find(|migration| migration.version == 46)
        .expect("version 46 configured_catalog_labels stays registered");
    let mut hasher = Sha256::new();
    hasher.update(b"46\n");
    hasher.update(b"configured_catalog_labels\n");
    assert_eq!(
        sqlite_migration_checksum(v46),
        hex::encode(hasher.finalize()),
        "checksums without file bytes must stay unchanged"
    );
}

// ── upgrade and interruption ──────────────────────────────────────────────

/// The Task-5 `friend_cutover_tests` no-import case, moved here and extended
/// into the full upgrade contract: the retirement apply drops the legacy
/// tables, imports nothing from them, changes no pre-retirement history or
/// active rows, and restays converged on repeat runs and reopens.
#[tokio::test]
async fn upgrade_drops_legacy_without_import_or_history_or_active_row_changes() -> DbResult<()> {
    let temp = tempfile::tempdir().expect("temp dir");
    let path = temp.path().join("upgrade.db");
    let db = LocalSqliteDbPlugin::new_file(&path)?;
    build_pre_retirement_fixture(&db).await?;
    assert!(table_exists(&db, "bcs_friendships").await?);
    assert!(table_exists(&db, "bcs_friend_requests").await?);
    let before = snapshot_active(&db).await?;
    assert_eq!(
        before.requests.len(),
        3,
        "fixture seeds exactly three new-store requests"
    );

    for run in 1..=2 {
        run_sqlite_migrations(&db).await?;
        assert!(
            retired_object_names(&db).await?.is_empty(),
            "run {run}: retired objects must be dropped and never rebuilt"
        );
        assert_eq!(
            snapshot_active(&db).await?,
            before.clone(),
            "run {run}: pre-retirement history and active rows must be byte-identical"
        );
        assert_retirement_recorded(&db).await?;
    }

    // The legacy rows are neither imported nor readable any more: the
    // new-store requests are exactly the seeded ones, nothing gained.
    let requests = db
        .query(DbStatement::new(
            "SELECT request_id, status FROM permission_requests ORDER BY request_id",
        ))
        .await?;
    assert_eq!(requests.len(), 3);
    for (row, (id, status)) in requests.iter().zip([
        ("new-approved", "approved"),
        ("new-pending", "pending"),
        ("new-rejected", "rejected"),
    ]) {
        assert_eq!(row.get_string("request_id")?.as_deref(), Some(id));
        assert_eq!(row.get_string("status")?.as_deref(), Some(status));
    }

    for reopen in 1..=2 {
        let reopened = LocalSqliteDbPlugin::new_file(&path)?;
        run_sqlite_migrations(&reopened).await?;
        assert!(
            retired_object_names(&reopened).await?.is_empty(),
            "reopen {reopen}: the retired objects must stay dropped"
        );
        assert_eq!(
            snapshot_active(&reopened).await?,
            before.clone(),
            "reopen {reopen}: history and active rows stay byte-identical"
        );
        assert_retirement_recorded(&reopened).await?;
    }
    Ok(())
}

#[tokio::test]
async fn interrupted_after_first_drop_retry_converges() -> DbResult<()> {
    let db = LocalSqliteDbPlugin::new()?;
    build_pre_retirement_fixture(&db).await?;
    // Residue of an interrupted first apply: the first table already dropped,
    // the second still present, and no version-48 success record.
    db.execute(DbStatement::new("DROP TABLE bcs_friendships"))
        .await?;
    assert!(table_exists(&db, "bcs_friend_requests").await?);
    assert!(applied_sqlite_migration(&db, RETIRE_VERSION).await?.is_none());
    let before = snapshot_active(&db).await?;

    for attempt in 1..=2 {
        run_sqlite_migrations(&db).await?;
        assert!(
            retired_object_names(&db).await?.is_empty(),
            "attempt {attempt}: the interrupted apply must converge"
        );
        assert_eq!(snapshot_active(&db).await?, before.clone());
        assert_retirement_recorded(&db).await?;
    }
    Ok(())
}

#[tokio::test]
async fn drop_failure_records_no_success_and_retry_succeeds() -> DbResult<()> {
    let spy = SpyDb::new(LocalSqliteDbPlugin::new()?);
    build_pre_retirement_fixture(&spy).await?;

    spy.fail_statements_containing("DROP TABLE");
    let error = run_sqlite_migrations(&spy)
        .await
        .expect_err("an injected DROP failure must abort the migration run");
    assert!(
        error.to_string().contains("injected DROP failure"),
        "{error}"
    );
    assert!(
        applied_sqlite_migration(&spy, RETIRE_VERSION).await?.is_none(),
        "a failed retirement must never record success"
    );
    assert!(
        table_exists(&spy, "bcs_friendships").await?,
        "every DROP failed, so the first table must still exist"
    );
    assert!(
        table_exists(&spy, "bcs_friend_requests").await?,
        "every DROP failed, so the second table must still exist"
    );

    spy.clear_failures();
    let before = snapshot_active(&spy).await?;
    run_sqlite_migrations(&spy).await?;
    assert!(retired_object_names(&spy).await?.is_empty());
    assert_eq!(snapshot_active(&spy).await?, before);
    assert_retirement_recorded(&spy).await?;
    Ok(())
}

#[tokio::test]
async fn second_drop_failure_leaves_a_retryable_unrecorded_tail() -> DbResult<()> {
    let spy = SpyDb::new(LocalSqliteDbPlugin::new()?);
    build_pre_retirement_fixture(&spy).await?;
    let before = snapshot_active(&spy).await?;
    spy.fail_statements_containing("DROP TABLE IF EXISTS bcs_friend_requests");
    let failure = run_sqlite_migrations(&spy).await.expect_err("only the second DROP is injected");
    assert!(failure.to_string().contains("injected DROP failure"), "{failure}");
    assert!(!table_exists(&spy, "bcs_friendships").await?);
    assert!(table_exists(&spy, "bcs_friend_requests").await?);
    assert!(applied_sqlite_migration(&spy, RETIRE_VERSION).await?.is_none());
    assert_eq!(snapshot_active(&spy).await?, before);

    spy.clear_failures();
    run_sqlite_migrations(&spy).await?;
    assert!(retired_object_names(&spy).await?.is_empty());
    assert_retirement_recorded(&spy).await?;
    assert_eq!(snapshot_active(&spy).await?, before);
    Ok(())
}
