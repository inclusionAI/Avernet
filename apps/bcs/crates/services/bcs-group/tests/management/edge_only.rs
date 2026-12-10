//! Consumer wiring and read budgets; grant-shape/lifecycle matrices belong to edge-store.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use bcs_db_api::{
    DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement,
    DbTransactionStep, DbTransactionStepResult,
};
use bcs_edge_permission_store::{DbEdgeGrantStore, DbPermissionProfileStore};

use super::*;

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
    let fixture = Fixture::with_edge_stores(
        Arc::new(DbPermissionProfileStore::sqlite(db.clone())),
        Arc::new(DbEdgeGrantStore::sqlite(db.clone())),
    );
    (fixture, db)
}

#[tokio::test]
async fn group_creation_batches_friend_reads_and_propagates_later_batch_failure() {
    let (mut fixture, db) = sql_fixture().await;
    fixture = fixture.with_bot("driver", "Driver", "public", None);
    let mut participants = vec![participant("driver", Some("driver"))];
    // Cross one batch boundary without repeating the store's full size matrix.
    for index in 0..101 {
        let member = format!("member-{index:03}");
        fixture = fixture
            .with_bot(&member, &member, "protected", None)
            .with_friendship("driver", &member)
            .await;
        participants.push(participant(&member, None));
    }
    let service = fixture.service_with_limits(102, 10, 10);
    let create = || {
        let mut cmd = create_cmd(Some("driver"), "driver", participants.clone());
        cmd.create_initial_session = false;
        cmd
    };

    db.reset();
    db.fail_on_query.store(2, Ordering::SeqCst);
    let error = service
        .create_group(create())
        .await
        .expect_err("second batch fails");
    assert!(matches!(
        error,
        GroupUseCaseError::Service(ServiceError::InternalError(_))
    ));
    assert_eq!(db.read_count(), 2);
    assert!(
        fixture.group.get("group-under-test").await.is_none(),
        "no partial Group"
    );

    db.execute(DbStatement::new("UPDATE edge_grants SET status='revoked' WHERE from_id='member-100' AND to_id='driver'"))
        .await.unwrap();
    assert!(matches!(service.create_group(create()).await, Err(GroupUseCaseError::Forbidden(_))));
    assert!(fixture.group.get("group-under-test").await.is_none());
    db.execute(DbStatement::new("UPDATE edge_grants SET status='approved' WHERE from_id='member-100' AND to_id='driver'"))
        .await.unwrap();
    db.reset();
    let detail = service
        .create_group(create())
        .await
        .expect("live edges admit all candidates");
    assert_eq!(detail.participants.len(), 102);
    assert_eq!(
        db.read_count(),
        2,
        "one SQL read per <=100 friend candidates, not per member"
    );
}

#[tokio::test]
async fn human_dm_reads_live_edge_and_propagates_read_failure() {
    let (fixture, db) = sql_fixture().await;
    let fixture = fixture
        .with_human("human_bob", "Bob")
        .with_bot("target", "Target", "protected", Some("owner"))
        .with_friendship("human_bob", "target")
        .await;
    let service = fixture.service_with_limits(5, 10, 10);
    let dm = || DmCreateCommand {
        group_id: Some("dm-edge".into()),
        caller_actor_id: Some("human_bob".into()),
        driver_bot: None,
        target_actor_id: "target".into(),
        label: None,
        topic: None,
        context: None,
        provisioning: false,
    };

    db.reset();
    db.fail_on_query.store(1, Ordering::SeqCst);
    let error = service
        .create_dm(dm())
        .await
        .expect_err("friend read fails");
    assert!(matches!(
        error,
        GroupUseCaseError::Service(ServiceError::InternalError(_))
    ));
    assert_eq!(db.read_count(), 1);
    assert!(fixture.group.get("dm-edge").await.is_none());

    db.reset();
    assert!(
        service
            .create_dm(dm())
            .await
            .expect("live Human edge admits DM")
            .created
    );
    assert_eq!(
        db.read_count(),
        1,
        "Human DM guard reads the live edge once"
    );
}
