#![allow(clippy::unwrap_used, clippy::expect_used)]
use std::sync::Arc;
use bcs_db_api::{DbPlugin, DbStatement};
use bcs_service_api::{port::repo::directed_edge::DirectedEdgeRepoPort, types::directed_edge::*};


#[allow(dead_code)]
mod directed_support;
use directed_support::*;

#[derive(Clone, Default)]
struct CapturedLog(Arc<std::sync::Mutex<Vec<u8>>>);
impl std::io::Write for CapturedLog {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> { self.0.lock().unwrap().extend_from_slice(bytes); Ok(bytes.len()) }
    fn flush(&mut self) -> std::io::Result<()> { Ok(()) }
}
#[tokio::test]
async fn dal_logs_only_committed_changes_and_retains_ingress_trace() {
    use tracing::instrument::WithSubscriber;
    let (db, store) = fixture().await;
    let log = CapturedLog::default();
    let writer = log.clone();
    let subscriber = tracing_subscriber::fmt().with_ansi(false).with_writer(move || writer.clone()).finish();
    bcs_edge_log_context::with_edge_log_context(bcs_edge_log_context::EdgeLogContext {
        request_id: Some("test-request".into()), trace_id: Some("test-trace".into()),
        subject: Some(bcs_edge_log_context::EdgeLogSubject::Provider("P".into())),
    }, async {
        db.execute(DbStatement::new("CREATE TRIGGER fail_edge BEFORE INSERT ON edge_grants BEGIN SELECT RAISE(ABORT, 'private-driver-detail'); END")).await.unwrap();
        assert!(store.execute(&command("A","B"), DirectedEdgeAction::Grant).await.is_err());
        let failed = String::from_utf8(log.0.lock().unwrap().clone()).unwrap();
        assert!(failed.contains("bcs_business_warning: directed edge storage failed"));
        assert!(failed.contains("test-trace"));
        assert!(failed.contains("test-request"));
        assert!(failed.contains("actor_id=P"));
        assert!(failed.contains("caller_type=\"provider\""));
        assert!(failed.contains("providerId=P"));
        assert!(failed.contains("error_kind="));
        assert!(failed.contains("result=\"failed\""));
        assert!(!failed.contains("transaction committed"));
        assert!(!failed.contains("private-driver-detail"));
        assert!(!failed.contains("bcs_edge_grants"));
        db.execute(DbStatement::new("DROP TRIGGER fail_edge")).await.unwrap();
        store.execute(&command("A","B"), DirectedEdgeAction::Grant).await.unwrap();
        store.execute(&command("A","B"), DirectedEdgeAction::Grant).await.unwrap(); // no change
        store.execute(&command("A","B"), DirectedEdgeAction::Revoke).await.unwrap();
        store.execute(&command("A","B"), DirectedEdgeAction::Revoke).await.unwrap(); // no change
        store.execute(&command("B","A"), DirectedEdgeAction::Revoke).await.unwrap(); // absent
        let output = String::from_utf8(log.0.lock().unwrap().clone()).unwrap();
        let committed: Vec<_> = output.lines().filter(|l| l.contains("transaction committed")).collect();
        assert_eq!(committed.len(), 2);
        assert!(committed.iter().all(|l| l.contains("test-trace") && l.contains("test-request")));
        assert!(committed[0].contains("created")); assert!(committed[1].contains("revoked"));
        assert!(committed.iter().all(|l| l.contains("providerId=P") && l.contains("actor_id=P") && l.contains("caller_type=\"provider\"")));
        assert!(!output.contains("provider_id="));
        assert!(!output.contains("Authorization"));
    }).with_subscriber(subscriber).await;
}

#[derive(Clone)]
struct FailingLog;
impl std::io::Write for FailingLog {
    fn write(&mut self, _: &[u8]) -> std::io::Result<usize> { Err(std::io::Error::other("injected log writer failure")) }
    fn flush(&mut self) -> std::io::Result<()> { Ok(()) }
}
#[tokio::test]
async fn log_writer_failure_does_not_undo_committed_authorization() {
    use tracing::instrument::WithSubscriber;
    let (db, store) = fixture().await;
    let subscriber = tracing_subscriber::fmt().with_writer(|| FailingLog).finish();
    async {
        let c = command("A","B");
        let result = store.execute(&c, DirectedEdgeAction::Grant).await.unwrap();
        assert_eq!(result.outcome, Some(DirectedEdgeOutcome::Created));
        assert_eq!(count(db.as_ref(), "edge_grants").await, 1);
        assert_eq!(state(&store, &c).await, DirectedEdgeState::Approved);
        store.execute(&c, DirectedEdgeAction::Revoke).await.unwrap();
        assert_eq!(state(&store, &c).await, DirectedEdgeState::Revoked);
    }.with_subscriber(subscriber).await;
}

struct LostCommitReply {
    inner: Arc<dyn DbPlugin>,
    mutations: std::sync::atomic::AtomicUsize,
}
#[async_trait::async_trait]
impl DbPlugin for LostCommitReply {
    async fn query(&self, s: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> { self.inner.query(s).await }
    async fn execute(&self, s: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> { self.inner.execute(s).await }
    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> { self.inner.health_check().await }
    async fn transaction(&self, steps: Vec<bcs_db_api::DbTransactionStep>) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        let mutation = steps.len() != 3;
        let result = self.inner.transaction(steps).await?;
        if mutation {
            self.mutations.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            // DB committed, but the client cannot know this from the lost reply.
            return Err(bcs_db_api::DbError::Timeout);
        }
        Ok(result)
    }
}

#[tokio::test]
async fn uncertain_commit_is_not_retried_or_logged_as_confirmed_success() {
    use tracing::instrument::WithSubscriber;
    let (db, cleanup) = fixture().await;
    let lost = Arc::new(LostCommitReply { inner: db.clone(), mutations: 0.into() });
    let store = bcs_edge_permission_store::DbDirectedEdgeStore::new(lost.clone(), bcs_db_api::DbSqlFlavor::Sqlite, "test".into());
    let log = CapturedLog::default(); let writer = log.clone();
    let subscriber = tracing_subscriber::fmt().with_ansi(false).with_writer(move || writer.clone()).finish();
    let c = command("A", "B");
    async {
        assert!(store.execute(&c, DirectedEdgeAction::Grant).await.is_err());
        assert_eq!(lost.mutations.load(std::sync::atomic::Ordering::SeqCst), 1);
        let text = String::from_utf8(log.0.lock().unwrap().clone()).unwrap();
        assert!(text.contains("timeout"));
        assert!(!text.contains("transaction committed"));
    }.with_subscriber(subscriber).await;
    // A failed response does not claim that DB rolled back. Check and revoke the
    // actual committed fixture via the healthy store, without replaying the PUT.
    assert_eq!(state(&cleanup, &c).await, DirectedEdgeState::Approved);
    assert_eq!(count(db.as_ref(), "permission_profiles").await, 1);
    assert_eq!(count(db.as_ref(), "edge_grants").await, 1);
    cleanup.execute(&c, DirectedEdgeAction::Revoke).await.unwrap();
    assert_eq!(state(&cleanup, &c).await, DirectedEdgeState::Revoked);
}

#[tokio::test]
async fn reads_emit_no_edge_audit_even_on_db_failure_but_write_preflight_failures_do() {
    use tracing::instrument::WithSubscriber;
    let (db, store) = fixture().await;
    let log = CapturedLog::default();
    let writer = log.clone();
    let subscriber = tracing_subscriber::fmt().with_ansi(false).with_writer(move || writer.clone()).finish();
    async {
        let c = command("A", "B");
        store.execute(&c, DirectedEdgeAction::Get).await.unwrap();
        db.execute(DbStatement::new("DROP TABLE edge_grants")).await.unwrap();
        assert!(store.execute(&c, DirectedEdgeAction::Get).await.is_err());
        let reads = String::from_utf8(log.0.lock().unwrap().clone()).unwrap();
        assert!(!reads.contains("bcs_edge_grants"));
        for action in [DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
            assert!(store.execute(&c, action).await.is_err());
        }
        let output = String::from_utf8(log.0.lock().unwrap().clone()).unwrap();
        assert_eq!(output.lines().filter(|line| line.contains("directed edge storage failed")).count(), 3);
        assert!(!output.contains("transaction committed"));
        assert!(!output.contains("bcs_edge_grants"));
    }.with_subscriber(subscriber).await;
}
