use super::*;
use crate::memory::{MemoryEdgeGrantStore, MemoryPermissionProfileStore};

struct RecordingTransactionDb {
    inner: Arc<dyn DbPlugin>,
    statements: std::sync::Mutex<Vec<DbStatement>>,
}

impl RecordingTransactionDb {
    fn new(inner: Arc<dyn DbPlugin>) -> Self {
        Self { inner, statements: std::sync::Mutex::new(Vec::new()) }
    }

    fn record(&self, statement: DbStatement) -> DbStatement {
        self.statements.lock().unwrap().push(statement.clone());
        statement
    }

    fn sql(&self) -> Vec<String> {
        self.statements.lock().unwrap().iter().map(|statement| statement.sql().to_string()).collect()
    }
}

#[async_trait]
impl DbPlugin for RecordingTransactionDb {
    async fn query(&self, statement: DbStatement) -> bcs_db_api::DbResult<Vec<DbRow>> {
        let statement = self.record(statement);
        // Record production MySQL SQL, but use SQLite TEXT (default BINARY
        // collation) for exact string comparisons and a decodable peer ID.
        let execution_sql = statement.sql().replace(" AS BINARY)", " AS TEXT)");
        if execution_sql != statement.sql() {
            self.inner.query(DbStatement::with_params(execution_sql, statement.params().to_vec())).await
        } else {
            self.inner.query(statement).await
        }
    }

    async fn execute(&self, statement: DbStatement) -> bcs_db_api::DbResult<DbExecuteResult> {
        self.inner.execute(statement).await
    }

    async fn transaction(
        &self,
        steps: Vec<bcs_db_api::DbTransactionStep>,
    ) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        let steps = steps.into_iter().map(|step| {
            let statement = match &step {
                bcs_db_api::DbTransactionStep::Query(statement)
                | bcs_db_api::DbTransactionStep::QueryRequired { statement, .. }
                | bcs_db_api::DbTransactionStep::Execute(statement)
                | bcs_db_api::DbTransactionStep::ExecuteChecked { statement, .. } => statement,
                // DbTransactionStep is #[non_exhaustive]; a variant this
                // exactness shim does not recognize is a programming error.
                _ => unreachable!("unsupported DbTransactionStep variant in friend mutation exactness recorder"),
            };
            let mut recorded = self.record(statement.clone());
            // MySQL's row-lock suffix is deliberately stripped only at the
            // SQLite execution boundary; the captured statement keeps it.
            let without_lock = recorded.sql().replace(" FOR UPDATE", "");
            if without_lock != recorded.sql() {
                recorded = DbStatement::with_params(without_lock, recorded.params().to_vec())
                    .with_transaction_u64_columns(["id"]);
            }
            match step {
                bcs_db_api::DbTransactionStep::Query(_) => bcs_db_api::DbTransactionStep::Query(recorded),
                bcs_db_api::DbTransactionStep::QueryRequired { min_rows, .. } => {
                    bcs_db_api::DbTransactionStep::QueryRequired { statement: recorded, min_rows }
                }
                bcs_db_api::DbTransactionStep::Execute(_) => bcs_db_api::DbTransactionStep::Execute(recorded),
                bcs_db_api::DbTransactionStep::ExecuteChecked { expected_affected_rows, .. } => {
                    bcs_db_api::DbTransactionStep::ExecuteChecked { statement: recorded, expected_affected_rows }
                }
                _ => unreachable!("unsupported DbTransactionStep variant in friend mutation exactness recorder"),
            }
        }).collect();
        self.inner.transaction(steps).await
    }

    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> {
        self.inner.health_check().await
    }
}

#[tokio::test]
async fn mysql_revoke_uses_exact_residuals_and_selected_edge_ids() {
    let seed = sqlite_store().await;
    let profiles = DbPermissionProfileStore::sqlite(seed.db.clone());
    let a = profiles.ensure_default_profile("A", "dev").await.unwrap();
    let b = profiles.ensure_default_profile("B", "dev").await.unwrap();
    seed.insert_grant(default_grant("A", "B", "dev", b)).await.unwrap();
    seed.insert_grant(default_grant("B", "A", "dev", a)).await.unwrap();
    let recording = Arc::new(RecordingTransactionDb::new(seed.db));
    let store = DbEdgeGrantStore::mysql(recording.clone());

    let revoked = store.revoke_friend_relation("A", "B", "dev").await.unwrap();
    assert_eq!(revoked.len(), 2);
    let statements = recording.sql();
    assert!(!statements.is_empty());
    let candidate = &statements[0];
    for residual in [
        "CAST(g.env AS BINARY) = CAST(? AS BINARY)",
        "CAST(p.env AS BINARY) = CAST(g.env AS BINARY)",
        "CAST(p.bot_id AS BINARY) = CAST(g.to_id AS BINARY)",
        "CAST(g.from_id AS BINARY) = CAST(? AS BINARY)",
        "CAST(g.to_id AS BINARY) = CAST(? AS BINARY)",
    ] {
        assert!(candidate.contains(residual), "missing {residual}: {candidate}");
    }
    let updates: Vec<_> = statements.iter().filter(|sql| sql.starts_with("UPDATE edge_grants")).collect();
    assert_eq!(updates.len(), 2);
    for sql in updates {
        assert!(sql.contains("WHERE id = ? AND status = 'approved'"),
            "updates must be point mutations of selected edge ids: {sql}");
        assert!(!sql.contains("FROM permission_profiles") && !sql.contains("from_id = ?"),
            "updates must not repeat the broader relation predicate: {sql}");
    }
}

#[tokio::test]
async fn mysql_human_lookup_has_exact_environment_and_profile_owner_residuals() {
    let seed = sqlite_store().await;
    let profile = seed_default(&seed, "friend", "dev").await;
    seed.insert_grant(default_grant("human_alice", "friend", "dev", profile)).await.unwrap();
    let recording = Arc::new(RecordingTransactionDb::new(seed.db));
    let store = DbEdgeGrantStore::mysql(recording.clone());

    let friends = store.find_human_friend_bots("human_alice", "dev", &["friend".into()]).await.unwrap();
    assert_eq!(friends, HashSet::from(["friend".to_string()]));
    let sql = &recording.sql()[0];
    for residual in [
        "CAST(g.from_id AS BINARY) = CAST(? AS BINARY)",
        "CAST(g.env AS BINARY) = CAST(? AS BINARY)",
        "CAST(p.env AS BINARY) = CAST(g.env AS BINARY)",
        "CAST(p.bot_id AS BINARY) = CAST(g.to_id AS BINARY)",
        "CAST(g.to_id AS BINARY) IN (CAST(? AS BINARY))",
    ] {
        assert!(sql.contains(residual), "missing {residual}: {sql}");
    }
}

async fn seed_revoke_matrix(repo: &dyn EdgeGrantRepoPort, profiles: &dyn PermissionProfileRepoPort) -> (u64, u64) {
    let a = profiles.ensure_default_profile("A", "dev").await.unwrap();
    let b = profiles.ensure_default_profile("B", "dev").await.unwrap();
    let forward = repo.insert_grant(default_grant("A", "B", "dev", b)).await.unwrap();
    let reverse = repo.insert_grant(default_grant("B", "A", "dev", a)).await.unwrap();
    let lower = profiles.ensure_default_profile("b", "dev").await.unwrap();
    repo.insert_grant(default_grant("a", "b", "dev", lower)).await.unwrap();
    let trailing = profiles.ensure_default_profile("B ", "dev").await.unwrap();
    repo.insert_grant(default_grant("A", "B ", "dev", trailing)).await.unwrap();
    let other = profiles.ensure_default_profile("B", "DEV").await.unwrap();
    repo.insert_grant(default_grant("A", "B", "DEV", other)).await.unwrap();
    repo.insert_grant(default_grant("A", "B", "dev", b + 100)).await.unwrap();
    let mut rules = default_grant("A", "B", "dev", b);
    rules.grant_kind = GrantKind::Rules;
    repo.insert_grant(rules).await.unwrap();
    (forward, reverse)
}

async fn check_revoke_matrix(repo: &dyn EdgeGrantRepoPort, profiles: &dyn PermissionProfileRepoPort) {
    let expected = seed_revoke_matrix(repo, profiles).await;
    let mut revoked = repo.revoke_friend_relation("A", "B", "dev").await.unwrap();
    revoked.sort_unstable();
    let (forward, reverse) = expected;
    let mut expected = vec![forward, reverse];
    expected.sort_unstable();
    assert_eq!(revoked, expected);
    assert!(!repo.has_friend_edge("A", "B", "dev").await.unwrap());
    for (peer, env) in [("b", "dev"), ("B ", "dev"), ("B", "DEV")] {
        let actor = if peer == "b" { "a" } else { "A" };
        assert!(repo.is_authorized(actor, peer, env).await, "must preserve {actor} -> {peer} in {env}");
    }
}

#[tokio::test]
async fn sqlite_revoke_matrix_keeps_case_space_environment_non_default_and_rules_variants() {
    let store = sqlite_store().await;
    let profiles = DbPermissionProfileStore::sqlite(store.db.clone());
    check_revoke_matrix(&store, &profiles).await;
}

#[tokio::test]
async fn sqlite_unfriend_never_updates_an_unselected_zero_id() {
    let store = sqlite_store().await;
    store.db.execute(DbStatement::new(
        "INSERT INTO edge_grants (id, env, from_id, to_id, grant_kind, grant_ref_id) \
         VALUES (0, 'other', 'X', 'Y', 'rules', 0)",
    )).await.unwrap();
    let profiles = DbPermissionProfileStore::sqlite(store.db.clone());
    let profile = profiles.ensure_default_profile("B", "dev").await.unwrap();
    let friend = store.insert_grant(default_grant("A", "B", "dev", profile)).await.unwrap();

    // The first removal selects one ID; its replay selects none.
    for expected in [vec![friend], vec![]] {
        assert_eq!(store.revoke_friend_relation("A", "B", "dev").await.unwrap(), expected);
        let rows = store.db.query(DbStatement::new("SELECT status FROM edge_grants WHERE id = 0")).await.unwrap();
        assert_eq!(rows[0].get_string("status").unwrap().as_deref(), Some("approved"));
    }
}

#[tokio::test]
async fn memory_revoke_matrix_matches_sqlite() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let store = MemoryEdgeGrantStore::new(profiles.clone());
    check_revoke_matrix(&store, profiles.as_ref()).await;
}
