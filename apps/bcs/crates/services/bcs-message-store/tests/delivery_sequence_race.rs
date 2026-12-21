//! A plain message append (`current_msg_seq + 1`, outside the managed writer
//! locks) may commit between the admission's sequence read and its CAS
//! commit. The admission must re-plan instead of failing the send, and must
//! never retry a commit it cannot prove was rolled back.
use bcs_db_api::{DbError, DbPlugin, DbStatement, DbTransactionStep};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_db_migrations as migrations;
use bcs_domain::message_delivery::DeliveryFlowKind;
use bcs_domain::{DeliveryType, NewMessage, SenderType};
use bcs_message_store::MySqlMessageStore;
use bcs_service_api::port::repo::MessageRepoPort;
use bcs_service_api::port::repo::message_delivery::*;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

const SESSION: &str = "race-session";

fn tool_call(n: usize) -> NewMessage {
    NewMessage { visibility_domain: bcs_domain::MessageVisibilityDomain::Chat, audience: None,
        group_id: "g".into(), session_id: SESSION.into(), sender_id: "bot".into(), sender_type: SenderType::Bot,
        message_type: "tool_call".into(), content: serde_json::json!({"tool": n}), client_msg_id: None,
        owner_bot_id: None, created_at: 1, run_id: String::new() }
}

fn admission(id: &str) -> AdmitMessageDeliveries {
    AdmitMessageDeliveries {
        display_message: None, message_id: id.into(), flow_kind: DeliveryFlowKind::Group, now_ms: 1, expire_at_ms: Some(1_000), event: None,
        message: NewMessage { visibility_domain: bcs_domain::MessageVisibilityDomain::Chat, audience: None, group_id: "g".into(),
            session_id: SESSION.into(), sender_id: "bot".into(), sender_type: SenderType::Bot, message_type: "chat".into(),
            content: serde_json::json!({"text": id}), client_msg_id: Some(id.into()), owner_bot_id: None, created_at: 1, run_id: String::new() },
        targets: vec![DeliveryAdmissionTarget { rejection: None, target_bot_id: "peer".into(), kind: DeliveryType::Send,
            max_queued: 100, semantic_projection_json: serde_json::json!({}), run_id: None }],
    }
}

async fn database(file: Option<&std::path::Path>) -> Result<Arc<LocalSqliteDbPlugin>, Box<dyn std::error::Error>> {
    let db = Arc::new(match file { Some(path) => LocalSqliteDbPlugin::new_file(path)?, None => LocalSqliteDbPlugin::new()? });
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    db.execute(DbStatement::with_params("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants) VALUES (?, 'g', 'dev', '[]')", vec![SESSION.into()])).await?;
    Ok(db)
}

fn is_sequence_read(steps: &[DbTransactionStep]) -> bool {
    matches!(steps, [DbTransactionStep::Query(s)] if s.sql().starts_with("SELECT current_msg_seq FROM bcs_group_sessions"))
}

/// Commits one plain append right after each of the first `interleave`
/// sequence reads, exactly like the production `tool_call` event did.
struct AppendAfterSequenceRead { inner: Arc<LocalSqliteDbPlugin>, plain: MySqlMessageStore, interleave: AtomicUsize, appended: AtomicUsize, commits: AtomicUsize }

impl AppendAfterSequenceRead {
    fn new(inner: Arc<LocalSqliteDbPlugin>, interleave: usize) -> Arc<Self> {
        let plain = MySqlMessageStore::sqlite(inner.clone(), "dev".into());
        Arc::new(Self { inner, plain, interleave: AtomicUsize::new(interleave), appended: AtomicUsize::new(0), commits: AtomicUsize::new(0) })
    }
}

#[async_trait::async_trait]
impl DbPlugin for AppendAfterSequenceRead {
    async fn query(&self, statement: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> { self.inner.query(statement).await }
    async fn execute(&self, statement: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> { self.inner.execute(statement).await }
    async fn transaction(&self, steps: Vec<DbTransactionStep>) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        let sequence_read = is_sequence_read(&steps);
        if !sequence_read { self.commits.fetch_add(1, Ordering::SeqCst); }
        let result = self.inner.transaction(steps).await?;
        if sequence_read && self.interleave.fetch_update(Ordering::SeqCst, Ordering::SeqCst, |n| n.checked_sub(1)).is_ok() {
            let n = self.appended.fetch_add(1, Ordering::SeqCst);
            self.plain.append_message(tool_call(n)).await.map_err(|e| DbError::Backend(e.to_string()))?;
        }
        Ok(result)
    }
    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> { self.inner.health_check().await }
}

/// Session sequences of every persisted message, ascending, plus the
/// session's current sequence and every delivery's source sequence.
async fn ledger(db: &LocalSqliteDbPlugin) -> Result<(Vec<i64>, i64, Vec<(String, i64)>), Box<dyn std::error::Error>> {
    let messages = db.query(DbStatement::with_params("SELECT session_seq FROM bcs_messages WHERE env = 'dev' AND session_id = ? ORDER BY session_seq", vec![SESSION.into()])).await?;
    let seqs = messages.iter().map(|row| bcs_db_api::db_get_column::<i64>(row, "session_seq")).collect::<Result<Vec<_>, _>>()?;
    let current = db.query(DbStatement::with_params("SELECT current_msg_seq FROM bcs_group_sessions WHERE env = 'dev' AND session_id = ?", vec![SESSION.into()])).await?;
    let current: i64 = bcs_db_api::db_get_column(&current[0], "current_msg_seq")?;
    let deliveries = db.query(DbStatement::with_params("SELECT source_message_id, source_session_seq FROM bcs_message_deliveries WHERE env = 'dev' AND session_id = ? ORDER BY source_session_seq", vec![SESSION.into()])).await?;
    let deliveries = deliveries.iter().map(|row| Ok((bcs_db_api::db_get_column(row, "source_message_id")?, bcs_db_api::db_get_column(row, "source_session_seq")?)))
        .collect::<Result<Vec<_>, DbError>>()?;
    Ok((seqs, current, deliveries))
}

#[tokio::test]
async fn plain_append_inside_the_admission_window_is_replanned() -> Result<(), Box<dyn std::error::Error>> {
    let db = database(None).await?;
    let racing = AppendAfterSequenceRead::new(db.clone(), 1);
    let repo = MySqlMessageStore::sqlite(racing.clone(), "dev".into());

    let admitted = repo.admit(admission("bcs-cli-send")).await?;

    assert_eq!(racing.appended.load(Ordering::SeqCst), 1, "the tool_call must land inside the window");
    assert_eq!(racing.commits.load(Ordering::SeqCst), 2, "one rolled-back CAS commit, one re-planned commit");
    assert_eq!(admitted.message.session_seq, 2, "the tool_call took seq 1");
    assert_eq!(admitted.deliveries[0].source_session_seq, 2);
    let (seqs, current, deliveries) = ledger(&db).await?;
    assert_eq!(seqs, vec![1, 2]);
    assert_eq!(current, 2);
    assert_eq!(deliveries, vec![("bcs-cli-send".to_string(), 2)]);
    Ok(())
}

#[tokio::test]
async fn sustained_sequence_race_is_bounded_and_fails_closed() -> Result<(), Box<dyn std::error::Error>> {
    let db = database(None).await?;
    let racing = AppendAfterSequenceRead::new(db.clone(), usize::MAX);
    let repo = MySqlMessageStore::sqlite(racing.clone(), "dev".into());

    let error = repo.admit(admission("starved")).await.unwrap_err();

    assert!(matches!(error, MessageDeliveryRepoError::Conflict), "{error:?}");
    assert_eq!(racing.commits.load(Ordering::SeqCst), 3, "bounded attempts");
    let (seqs, current, deliveries) = ledger(&db).await?;
    let appended = racing.appended.load(Ordering::SeqCst) as i64;
    assert_eq!(seqs, (1..=appended).collect::<Vec<_>>(), "only the plain appends committed");
    assert_eq!(current, appended);
    assert!(deliveries.is_empty(), "no partial admission");
    Ok(())
}

/// A rolled-back CAS whose session sequence did not move is a delivery-state
/// conflict, not a sequence race: it is reported once, never re-planned.
struct DeliveryCasFails { inner: Arc<LocalSqliteDbPlugin>, commits: AtomicUsize }

#[async_trait::async_trait]
impl DbPlugin for DeliveryCasFails {
    async fn query(&self, statement: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> { self.inner.query(statement).await }
    async fn execute(&self, statement: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> { self.inner.execute(statement).await }
    async fn transaction(&self, steps: Vec<DbTransactionStep>) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        if is_sequence_read(&steps) { return self.inner.transaction(steps).await; }
        self.commits.fetch_add(1, Ordering::SeqCst);
        Err(DbError::ConditionFailed { expected: 1, actual: 0 })
    }
    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> { self.inner.health_check().await }
}

#[tokio::test]
async fn condition_failure_without_sequence_movement_is_not_retried() -> Result<(), Box<dyn std::error::Error>> {
    let db = database(None).await?;
    let failing = Arc::new(DeliveryCasFails { inner: db.clone(), commits: AtomicUsize::new(0) });
    let repo = MySqlMessageStore::sqlite(failing.clone(), "dev".into());

    let error = repo.admit(admission("delivery-conflict")).await.unwrap_err();

    assert!(matches!(error, MessageDeliveryRepoError::Conflict), "{error:?}");
    assert_eq!(failing.commits.load(Ordering::SeqCst), 1);
    Ok(())
}

#[tokio::test]
async fn concurrent_plain_and_queued_writes_keep_one_gapless_sequence() -> Result<(), Box<dyn std::error::Error>> {
    let dir = tempfile::tempdir()?;
    let db = database(Some(&dir.path().join("race.db"))).await?;
    let repo = MySqlMessageStore::sqlite(db.clone(), "dev".into());
    let mut appends = tokio::task::JoinSet::new();
    let mut admissions = tokio::task::JoinSet::new();
    for n in 0..40 {
        let plain = repo.clone();
        appends.spawn(async move { plain.append_message(tool_call(n)).await });
        if n % 4 == 0 {
            let queued = repo.clone();
            let id = format!("queued-{n}");
            admissions.spawn(async move { (id.clone(), queued.admit(admission(&id)).await) });
        }
    }
    let mut plain_seqs = Vec::new();
    while let Some(result) = appends.join_next().await { plain_seqs.push(result??.session_seq); }
    let mut admitted = Vec::new();
    while let Some(result) = admissions.join_next().await {
        match result? {
            (id, Ok(result)) => { assert!(!result.duplicate); assert_eq!(result.deliveries[0].source_session_seq, result.message.session_seq); admitted.push((id, result.message.session_seq)); }
            // Only a proven-uncommitted conflict may surface; never Storage.
            (_, Err(error)) => assert!(matches!(error, MessageDeliveryRepoError::Conflict), "{error:?}"),
        }
    }

    let (seqs, current, deliveries) = ledger(&db).await?;
    let total = (plain_seqs.len() + admitted.len()) as i64;
    assert_eq!(seqs, (1..=total).collect::<Vec<_>>(), "no lost, duplicated or skipped sequence");
    assert_eq!(current, total);
    admitted.sort_by_key(|(_, seq)| *seq);
    assert_eq!(deliveries, admitted, "each committed admission has exactly its own delivery");
    Ok(())
}
