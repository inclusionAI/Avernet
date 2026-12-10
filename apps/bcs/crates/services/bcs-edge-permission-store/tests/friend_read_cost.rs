//! Count actual edge/profile SQL reads and rows across the DB-plugin boundary.
use std::collections::HashSet;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use bcs_db_api::*;
use bcs_domain::edge_permission::{EdgeGrant, EdgeStatus, GrantKind, OriginatorPolicyType};
use bcs_edge_permission_store::{DbEdgeGrantStore, DbPermissionProfileStore};
use bcs_service_api::port::repo::{EdgeGrantRepoPort, PermissionProfileRepoPort};

#[derive(Default)]
struct Reads {
    queries: usize,
    rows: Vec<usize>,
}

struct CountingDb {
    inner: Arc<dyn DbPlugin>,
    reads: Mutex<Reads>,
    fail_on_query: AtomicUsize,
}

impl CountingDb {
    fn reset(&self) {
        *self.reads.lock().unwrap() = Reads::default();
        self.fail_on_query.store(0, Ordering::SeqCst);
    }
}

#[async_trait::async_trait]
impl DbPlugin for CountingDb {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        let friend_read = statement.sql().starts_with("WITH friend_ids")
            && statement.sql().contains("edge_grants")
            && statement.sql().contains("permission_profiles");
        let ordinal = if friend_read {
            let mut reads = self.reads.lock().unwrap();
            reads.queries += 1;
            reads.queries
        } else {
            0
        };
        if ordinal != 0 && ordinal == self.fail_on_query.load(Ordering::SeqCst) {
            return self.inner.query(DbStatement::new(
                "SELECT * FROM missing_friend_read_table",
            )).await;
        }
        let rows = self.inner.query(statement).await?;
        if friend_read {
            self.reads.lock().unwrap().rows.push(rows.len());
        }
        Ok(rows)
    }

    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.inner.execute(statement).await
    }

    async fn transaction(&self, steps: Vec<DbTransactionStep>) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction(steps).await
    }

    async fn transaction_with_options(
        &self,
        steps: Vec<DbTransactionStep>,
        options: DbTransactionOptions,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction_with_options(steps, options).await
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}

async fn sqlite_fixture() -> Arc<dyn DbPlugin> {
    let inner = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
    for statement in [
        "CREATE TABLE edge_grants (\
            id INTEGER PRIMARY KEY AUTOINCREMENT, env VARCHAR(32) NOT NULL, \
            from_id VARCHAR(128) NOT NULL, to_id VARCHAR(128) NOT NULL, \
            grant_kind VARCHAR(32) NOT NULL, grant_ref_id INTEGER NOT NULL, \
            rules TEXT, status VARCHAR(16) NOT NULL DEFAULT 'approved', \
            originator_policy_type VARCHAR(32) NOT NULL DEFAULT 'any', \
            originator_policy_data TEXT, gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
            gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
            UNIQUE (from_id, to_id, env, grant_kind, grant_ref_id))",
        "CREATE TABLE permission_profiles (\
            id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id VARCHAR(128) NOT NULL, \
            env VARCHAR(32) NOT NULL, name VARCHAR(128) NOT NULL DEFAULT 'default', \
            description VARCHAR(512), rules_template TEXT NOT NULL, \
            revision INTEGER NOT NULL DEFAULT 1, digest VARCHAR(128) NOT NULL, \
            is_default INTEGER NOT NULL DEFAULT 0, status VARCHAR(16) NOT NULL DEFAULT 'active', \
            created_by VARCHAR(128) NOT NULL, updated_by VARCHAR(128), \
            gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
            gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, \
            UNIQUE (bot_id, env, is_default, status))",
    ] {
        inner.execute(DbStatement::new(statement)).await.unwrap();
    }
    inner
}

fn grant(from: &str, to: &str, ref_id: u64) -> EdgeGrant {
    EdgeGrant {
        edge_id: 0,
        env: "dev".into(),
        from_id: from.into(),
        to_id: to.into(),
        grant_kind: GrantKind::PermissionProfile,
        grant_ref_id: ref_id,
        rules: None,
        status: EdgeStatus::Approved,
        originator_policy_type: OriginatorPolicyType::Any,
        originator_policy_data: None,
    }
}

#[path = "../../../test-support/authority_mysql_chain.rs"]
mod mysql_chain;

#[tokio::test]
#[ignore = "requires an empty disposable database in BCS_TEST_MYSQL_URL"]
async fn mysql_reciprocal_candidate_read_budget() {
    let database = mysql_chain::MysqlConformanceDb::open_empty().await;
    database.apply_full_migration_chain().await;
    verify_read_budget(database.plugin.clone(), DbSqlFlavor::Mysql).await;
    database.close().await;
}

#[tokio::test]
async fn friend_candidate_reads_are_bounded_and_atomic_on_failure() {
    verify_read_budget(sqlite_fixture().await, DbSqlFlavor::Sqlite).await;
}

async fn verify_read_budget(inner: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) {
    let db = Arc::new(CountingDb {
        inner,
        reads: Mutex::new(Reads::default()),
        fail_on_query: AtomicUsize::new(0),
    });
    let store = DbEdgeGrantStore::new(db.clone(), flavor);
    let profiles = DbPermissionProfileStore::new(db.clone(), flavor);
    let all: Vec<String> = (0..257).map(|index| format!("peer-{index:03}")).collect();
    let actor_profile = profiles.ensure_default_profile("A", "dev").await.unwrap();
    for peer in &all {
        let profile = profiles.ensure_default_profile(peer, "dev").await.unwrap();
        store.insert_grant(grant("A", peer, profile)).await.unwrap();
        store.insert_grant(grant(peer, "A", actor_profile)).await.unwrap();
    }

    for count in [0usize, 1, 100, 101, 257] {
        db.reset();
        let mut candidates = all[..count].to_vec();
        if let Some(first) = candidates.first().cloned() {
            candidates.push(first);
            candidates.push(all[count - 1].clone());
        }
        let peers = store.find_friend_peers("A", "dev", &candidates).await.unwrap();
        assert_eq!(peers, all[..count].iter().cloned().collect::<HashSet<_>>());
        let reads = db.reads.lock().unwrap();
        assert_eq!(reads.queries, count.div_ceil(100), "distinct candidates={count}");
        assert_eq!(reads.rows.iter().sum::<usize>(), count);
        for (batch, rows) in reads.rows.iter().enumerate() {
            assert!(*rows <= (count - batch * 100).min(100));
        }
    }

    db.reset();
    assert!(store.has_friend_edge("A", &all[0], "dev").await.unwrap());
    assert_eq!(db.reads.lock().unwrap().queries, 1, "one pair is one read");

    db.reset();
    let friends = store.list_friends("A", "dev").await.unwrap();
    assert_eq!(friends, all);
    assert_eq!(db.reads.lock().unwrap().queries, 1, "unpaged compatibility list is one read");

    db.reset();
    db.fail_on_query.store(2, Ordering::SeqCst);
    assert!(store.find_friend_peers("A", "dev", &all).await.is_err());
    let reads = db.reads.lock().unwrap();
    assert_eq!(reads.queries, 2, "failure in the second of three chunks");
    assert_eq!(reads.rows, vec![100], "only the successful first chunk returned rows");
}
