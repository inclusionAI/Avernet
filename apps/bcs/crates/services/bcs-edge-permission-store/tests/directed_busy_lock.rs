//! Real BEGIN-busy regression for the directed store's error classification.
//!
//! The singlebox E2E stack runs SQLite, so the operation the live server can
//! actually hit is a second connection holding the database write lock: the
//! mutation transaction's `BEGIN IMMEDIATE` then fails with
//! `database is locked` — a `DbError::LockWaitTimeoutRolledBack` minted by
//! the plugin's not-started-BEGIN path. This exercises the REAL store path
//! that classifies such an error (the retry filter's `is_duplicate_key` and
//! the logged `db_error_kind` diagnostics), not a mock, and asserts the
//! recorded classification like directed_logs.rs does.

#![allow(clippy::unwrap_used, clippy::expect_used)]
use std::sync::Arc;
use bcs_service_api::{ServiceError, port::repo::directed_edge::DirectedEdgeRepoPort, types::directed_edge::*};
use tracing::instrument::WithSubscriber;

mod directed_support;
use directed_support::*;

#[derive(Clone, Default)]
struct CapturedLog(Arc<std::sync::Mutex<Vec<u8>>>);
impl std::io::Write for CapturedLog {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0.lock().unwrap().extend_from_slice(bytes);
        Ok(bytes.len())
    }
    fn flush(&mut self) -> std::io::Result<()> { Ok(()) }
}

#[tokio::test]
async fn busy_write_lock_is_reported_as_storage_failure_and_recovers() {
    let dir = tempfile::tempdir().expect("temp dir");
    let file = dir.path().join("directed_busy_lock.db");
    let log = CapturedLog::default();
    let writer = log.clone();
    let subscriber = tracing_subscriber::fmt().with_ansi(false)
        .with_writer(move || writer.clone()).finish();

    // The subscriber must be installed for this test's own diagnostics:
    // without one, tracing's field expressions (including the
    // db_error_kind classification this regression asserts) never evaluate.
    async fn blocked_then_recovers(log: CapturedLog, file: std::path::PathBuf) {
        let (db, store) = fixture_at_file(&file).await;
        assert_eq!(state(&store, &command("A", "B")).await, DirectedEdgeState::Absent);

        // The "unrelated external transaction" holding the database: an open
        // BEGIN IMMEDIATE that owns SQLite's single write lock. Snapshot reads
        // still proceed (WAL); only the mutation's write transaction blocks
        // on BEGIN and then fails with the busy driver error.
        let holder = rusqlite::Connection::open(&file).expect("holder connection");
        holder.execute_batch("BEGIN IMMEDIATE;").expect("holder takes the write lock");

        let blocked = store
            .execute(&command("A", "B"), DirectedEdgeAction::Grant)
            .await;
        assert!(
            matches!(blocked, Err(ServiceError::InternalError(_))),
            "a busy BEGIN must surface as the store's storage failure, got {:?}",
            blocked.err().map(|e| e.to_string())
        );
        // The blocked mutation must not have written anything while the lock
        // was held: no default profile and no grant row exist.
        assert_eq!(count(db.as_ref(), "permission_profiles").await, 0);
        assert_eq!(count(db.as_ref(), "edge_grants").await, 0);
        // The failure's diagnostics must classify the marked busy error as a
        // backend failure, not as a retriable duplicate-key conflict.
        let captured = String::from_utf8(log.0.lock().unwrap().clone()).unwrap();
        assert!(captured.contains("directed edge storage failed"), "missing failure log: {captured}");
        assert!(captured.contains("error_kind=backend "), "busy lock is a backend error: {captured}");

        // Release the lock; the same mutation now commits through the real path.
        holder.execute_batch("ROLLBACK;").expect("holder releases the lock");
        drop(holder);

        assert_eq!(
            store
                .execute(&command("A", "B"), DirectedEdgeAction::Grant)
                .await
                .expect("grant commits after the lock is released")
                .outcome,
            Some(DirectedEdgeOutcome::Created)
        );
        assert_eq!(state(&store, &command("A", "B")).await, DirectedEdgeState::Approved);
        assert_eq!(count(db.as_ref(), "permission_profiles").await, 1);
        assert_eq!(count(db.as_ref(), "edge_grants").await, 1);
    }

    blocked_then_recovers(log, file).with_subscriber(subscriber).await;
}
