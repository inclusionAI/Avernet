//! V1 DM wires the same live edge store through facade eligibility and the DM guard.

use bcs_edge_permission_store::{DbEdgeGrantStore, DbPermissionProfileStore};

use super::*;

const TARGET: &str = "dm-member";

/// Counts SQL SELECTs that touch `edge_grants`; can fail the Nth such read.
struct CountingDb {
    inner: Arc<dyn DbPlugin>,
    queries: Mutex<usize>,
    fail_on_query: AtomicUsize,
}

impl CountingDb {
    fn reset(&self) {
        *self.queries.lock().unwrap() = 0;
        self.fail_on_query.store(0, Ordering::SeqCst);
    }

    fn read_count(&self) -> usize {
        *self.queries.lock().unwrap()
    }
}

#[async_trait]
impl DbPlugin for CountingDb {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        if statement.sql().contains("edge_grants") {
            let ordinal = {
                let mut queries = self.queries.lock().unwrap();
                *queries += 1;
                *queries
            };
            if ordinal == self.fail_on_query.load(Ordering::SeqCst) {
                return Err(DbError::Backend("injected friend-read failure".into()));
            }
        }
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.inner.execute(statement).await
    }

    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction(steps).await
    }

    async fn transaction_with_options(
        &self,
        steps: Vec<DbTransactionStep>,
        options: bcs_db_api::DbTransactionOptions,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction_with_options(steps, options).await
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}

async fn sql_fixture() -> (Fixture, Arc<CountingDb>) {
    let inner = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(inner.as_ref())
        .await
        .unwrap();
    let db = Arc::new(CountingDb {
        inner,
        queries: Mutex::new(0),
        fail_on_query: AtomicUsize::new(0),
    });
    let mut fixture = Fixture::build(
        None,
        Some(Arc::new(DbEdgeGrantStore::sqlite(db.clone()))),
        None,
    )
    .await;
    // Reuse befriend() with the profiles backing this injected SQL edge store.
    fixture.profiles = Arc::new(DbPermissionProfileStore::sqlite(db.clone()));
    fixture.add_protected_bot(TARGET).await;
    (fixture, db)
}

fn dm_request() -> CreateGroup {
    CreateGroup {
        caller: human_principal_with_profile("alice", "alice", None, None),
        group: CreateGroupSpec::DirectMessage(CreateDirectMessageGroup {
            catalog_labels: None,
            name: None,
            context: None,
            target_actor_id: TARGET.into(),
        }),
    }
}

#[tokio::test]
async fn v1_dm_reads_live_edges_in_facade_and_delegated_guard() {
    let (fixture, db) = sql_fixture().await;

    db.reset();
    assert!(matches!(
        fixture.service.create(dm_request()).await,
        Err(ApplicationError::Forbidden(_))
    ));
    assert_eq!(db.read_count(), 1, "facade rejects before the DM guard");

    fixture.befriend("human_alice", TARGET).await;
    db.reset();
    fixture
        .service
        .create(dm_request())
        .await
        .expect("live Human edge admits V1 DM");
    assert_eq!(db.read_count(), 2, "one pair read in each judgment layer");
}

#[tokio::test]
async fn v1_dm_propagates_friend_read_failure_from_either_layer() {
    let (fixture, db) = sql_fixture().await;
    fixture.befriend("human_alice", TARGET).await;

    for failing_read in [1, 2] {
        db.reset();
        db.fail_on_query.store(failing_read, Ordering::SeqCst);
        let error = fixture
            .service
            .create(dm_request())
            .await
            .expect_err("friend read fails");
        assert!(
            matches!(error, ApplicationError::Internal(_)),
            "read {failing_read}: {error:?}"
        );
        assert_eq!(db.read_count(), failing_read);
    }
}
