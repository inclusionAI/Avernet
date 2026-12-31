//! Append-path bounded-retry contract for a foreign 1213 deadlock (CR rework).
//!
//! The message-store append path's bounded lock-wait retry loop already
//! covers a foreign text-shaped 1205 lock wait and the bundled plugin's
//! structured `LockWaitTimeout`. The 1213 deadlock branch of the same
//! classifier was only pinned at the classifier level; this contract pins
//! it end to end through `append_message_with_event`'s single retry layer,
//! using a mock `DbPlugin` that surfaces a foreign access layer's text
//! `ERROR 1213 (40001): Deadlock found when trying to get lock` (InnoDB
//! picks a 1213 victim and rolls it fully back before surfacing, so the
//! shared budget must replay the same idempotent steps). The transient
//! pair replays within the three-attempt budget and commits exactly once;
//! a persistent hold exhausts the same budget, fails closed surfacing the
//! upstream 1213, and never double-runs the transaction.

#![allow(clippy::expect_used, clippy::unwrap_used)]

use std::collections::BTreeMap;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use async_trait::async_trait;
use bcs_db_api::{
    DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement,
    DbTransactionStep, DbTransactionStepResult, DbValue,
};
use bcs_domain::{MessageVisibilityDomain, NewMessage, SenderType};
use bcs_message_store::MySqlMessageStore;
use bcs_service_api::port::NewEvent;
use bcs_service_api::port::repo::{AppendEventRecord, AppendMessageWithEvent, MessageRepoPort};
use bcs_service_api::types::{EventScope, EventSubject, EVENT_SCHEMA_VERSION_V1};

const FOREIGN_DEADLOCK_TEXT: &str =
    "tx.error: ERROR 1213 (40001): Deadlock found when trying to get lock; \
     try restarting transaction";

/// A test `DbPlugin` that injects a bounded number of foreign-text-shaped
/// 1213 deadlocks into `transaction` before letting it succeed with the
/// canned append step results `append_message_with_event` consumes.
struct DeadlockThenSucceed {
    transaction_calls: AtomicUsize,
    deadlock_failures: usize,
}

impl DeadlockThenSucceed {
    fn transient(count: usize) -> Self {
        Self { transaction_calls: AtomicUsize::new(0), deadlock_failures: count }
    }
    fn persistent() -> Self {
        Self { transaction_calls: AtomicUsize::new(0), deadlock_failures: usize::MAX }
    }
}

#[async_trait]
impl DbPlugin for DeadlockThenSucceed {
    async fn query(&self, _statement: DbStatement) -> DbResult<Vec<DbRow>> {
        Ok(Vec::new())
    }

    async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
        Ok(DbExecuteResult::default())
    }

    async fn transaction(
        &self,
        _steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        let calls = self.transaction_calls.fetch_add(1, Ordering::Relaxed) + 1;
        if calls <= self.deadlock_failures {
            return Err(DbError::Backend(FOREIGN_DEADLOCK_TEXT.to_string()));
        }
        // The append-with-event steps the store reads by index: step 1's
        // in-transaction idempotency COALESCE column (empty here), step 2's
        // session sequence, and the two executed writes around them.
        let mut idempotency_row = BTreeMap::new();
        idempotency_row.insert("existing_message_id".to_string(), DbValue::from("miss"));
        let mut seq_row = BTreeMap::new();
        seq_row.insert("current_msg_seq".to_string(), DbValue::from(7_i64));
        Ok(vec![
            DbTransactionStepResult::Executed(DbExecuteResult {
                affected_rows: 1,
                last_insert_id: None,
            }),
            DbTransactionStepResult::Rows(vec![DbRow::new(idempotency_row)]),
            DbTransactionStepResult::Rows(vec![DbRow::new(seq_row)]),
            DbTransactionStepResult::Executed(DbExecuteResult {
                affected_rows: 1,
                last_insert_id: None,
            }),
        ])
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        Ok(DbHealth::healthy())
    }
}

fn append_command(message_id: &str) -> AppendMessageWithEvent {
    AppendMessageWithEvent {
        message_id: message_id.to_string(),
        message: NewMessage {
            group_id: "group-1".to_string(),
            session_id: "group-1:session".to_string(),
            sender_id: "bot-worker".to_string(),
            sender_type: SenderType::Bot,
            message_type: "chat".to_string(),
            content: serde_json::json!("hello"),
            client_msg_id: None,
            owner_bot_id: Some("bot-worker".to_string()),
            created_at: 1,
            run_id: "run-1".to_string(),
            visibility_domain: MessageVisibilityDomain::Chat,
            audience: None,
        },
        event: AppendEventRecord {
            event: NewEvent {
                event_id: format!("evt-{message_id}"),
                event_type: "message.created".to_string(),
                schema_version: EVENT_SCHEMA_VERSION_V1.to_string(),
                producer: "group-flow".to_string(),
                producer_key: "message:created".to_string(),
                occurred_at: "2026-12-25T00:00:00.000Z".to_string(),
                subject: EventSubject {
                    subject_type: "message".to_string(),
                    id: message_id.to_string(),
                },
                scope: EventScope {
                    group_id: Some("group-1".to_string()),
                    session_id: Some("group-1:session".to_string()),
                    ..EventScope::default()
                },
                stream_key: "group:group-1:session".to_string(),
                actor: None,
                correlation_id: None,
                causation_event_id: None,
                trace_id: None,
                data: BTreeMap::new(),
            },
            recorded_at: "2026-12-25T00:00:01.000Z".to_string(),
            retention_until_ms: 2_000_000_000_000,
            env: "dev".to_string(),
        },
    }
}

#[tokio::test]
async fn append_replays_a_foreign_deadlock_within_the_budget() {
    let db = Arc::new(DeadlockThenSucceed::transient(2));
    let store = MySqlMessageStore::new(db.clone(), "dev".to_string());

    let persisted = store
        .append_message_with_event(append_command("msg-deadlock-1"))
        .await
        .expect("transient 1213 deadlocks replay within the shared budget");
    assert_eq!(persisted.message_id, "msg-deadlock-1");
    assert_eq!(persisted.session_seq, 7);
    assert_eq!(
        db.transaction_calls.load(Ordering::Relaxed),
        3,
        "two 1213 deadlocks plus one successful replay"
    );
}

#[tokio::test]
async fn append_fails_closed_when_the_deadlock_budget_is_exhausted() {
    let db = Arc::new(DeadlockThenSucceed::persistent());
    let store = MySqlMessageStore::new(db.clone(), "dev".to_string());

    let error = store
        .append_message_with_event(append_command("msg-deadlock-2"))
        .await
        .expect_err("a persistent 1213 hold must exhaust the budget");
    assert!(
        format!("{error}").contains("1213"),
        "the lock-conflict failure must surface the upstream deadlock: {error}"
    );
    assert_eq!(
        db.transaction_calls.load(Ordering::Relaxed),
        3,
        "the retry budget stays bounded under persistent deadlock contention"
    );
}
