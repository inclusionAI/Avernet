use bcs_db_api::{DbPlugin, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_message_store::{MemoryMessageRepo, MySqlMessageStore};
use bcs_test_support::contract::repo::message_delivery::message_delivery_repo_port_contract_tests;
use std::sync::Arc;

struct RecordingQueries { inner: Arc<dyn DbPlugin>, queries: std::sync::Mutex<Vec<(DbStatement, usize)>> }

struct StaleStandaloneSessionRead { inner: Arc<dyn DbPlugin> }

#[tokio::test]
async fn sqlite_legacy_policy_read_and_application_migration_preserve_cas() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_config_api::message_delivery::{DeliveryPolicy, DeliveryPolicyRecord};
    use bcs_message_flow::delivery_policy::LiveDeliveryPolicy;
    use bcs_service_api::port::repo::message_delivery::MessageDeliveryRepoPort;
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    let repo = MySqlMessageStore::sqlite(db.clone(), "dev".into());
    let mut legacy = DeliveryPolicy::default();
    legacy.flow_enabled.group = true;
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_message_delivery_policy (env, version, policy_json, updated_by, updated_at_ms) VALUES (?, ?, ?, ?, ?)",
        vec!["dev".into(), 7_i64.into(), serde_json::to_string(&legacy)?.into(), "human_original".into(), 1_i64.into()],
    )).await?;
    let original = repo.load_policy().await?;
    assert_eq!(original.version, 7);
    assert_eq!(original.policy, legacy, "reading must not silently migrate the snapshot");
    assert!(repo.replace_policy(7, DeliveryPolicyRecord { version: 8, ..original.clone() }).await.is_err(), "new writes remain strict");
    let upgraded = LiveDeliveryPolicy::load_compatible(&repo).await?;
    assert_eq!(upgraded.version, 8);
    assert!(upgraded.policy.flow_enabled.group && upgraded.policy.flow_enabled.system);
    assert_eq!(upgraded.updated_by, "system:group-system-policy-migration");
    assert_eq!(repo.load_policy().await?, upgraded);
    assert_eq!(LiveDeliveryPolicy::load_compatible(&repo).await?, upgraded);
    assert!(repo.replace_policy(7, upgraded.clone()).await.is_err(), "old versions cannot overwrite migration");

    // An old switch mismatch must not mask unrelated corruption.
    legacy.defaults.max_running = 0;
    db.execute(DbStatement::with_params(
        "UPDATE bcs_message_delivery_policy SET policy_json = ? WHERE env = ?",
        vec![serde_json::to_string(&legacy)?.into(), "dev".into()],
    )).await?;
    assert!(repo.load_policy().await.is_err());
    Ok(())
}

#[tokio::test]
async fn sqlite_control_batches_are_indexed_fair_and_bounded() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_service_api::port::repo::message_delivery::*;
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    db.execute(DbStatement::new("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<110000) INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,updated_at_ms,attempt_no,semantic_projection_json) SELECT printf('history%06d',x),'dev',printf('history-m%d',x),'bot','session','g',x,'group','send','completed',1,0,1,1,1,0,'{}' FROM n")).await?;
    let recording = Arc::new(RecordingQueries { inner: db.clone(), queries: Default::default() });
    let repo = MySqlMessageStore::sqlite(recording.clone(), "dev".into());
    assert!(repo.work_batch(DeliveryWorkBatch::Control, 1000, "ignored", 32).await?.is_empty());
    let queries = recording.queries.lock().unwrap().clone();
    assert_eq!(queries.len(), 5);
    for ((query, count), index) in queries.iter().zip(["idx_delivery_run_deadline", "idx_delivery_run_deadline", "idx_delivery_pending_abort", "idx_delivery_cancel_deadline", "idx_delivery_run_deadline"]) {
        assert_eq!(*count, 0);
        let plan = db.query(DbStatement::with_params(format!("EXPLAIN QUERY PLAN {}", query.sql()), query.params().to_vec())).await?;
        let detail = plan.iter().map(|r| bcs_db_api::db_get_column::<String>(r, "detail").unwrap()).collect::<Vec<_>>().join("; ");
        eprintln!("control plan: {detail}");
        assert!(detail.contains(index), "{detail}");
        assert!(!detail.contains("USE TEMP B-TREE"), "{detail}");
    }
    db.execute(DbStatement::new("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<160) INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,updated_at_ms,attempt_no,semantic_projection_json,run_deadline_at_ms,cancel_deadline_at_ms,abort_request_id) SELECT printf('due%03d',x),'dev',printf('due-m%d',x),'bot','session','g',x,'group','send',CASE WHEN x<=30 THEN 'dispatching' WHEN x<=60 THEN 'running' WHEN x<=120 THEN 'cancelling' ELSE 'unknown' END,1,1,1,1,1,1,'{}',1000-x,1000-x,CASE WHEN x>90 AND x<=120 THEN printf('abort%d',x) ELSE NULL END FROM n")).await?;
    let page = repo.work_batch(DeliveryWorkBatch::Control, 1000, "zzzz", 32).await?;
    assert_eq!(page.len(), 32);
    assert_eq!(page.iter().map(|d| &d.delivery_id).collect::<std::collections::BTreeSet<_>>().len(), 32);
    // Five equal shares, oldest deadline first rather than delivery-ID order:
    // dispatching(7) running(7) cancelling-unclaimed(6) cancelling-abort(6)
    // then the uncertain-unknown run-deadline class(6).
    assert_eq!(page[0].delivery_id, "due030");
    assert_eq!(page[7].delivery_id, "due060");
    assert_eq!(page[14].delivery_id, "due061");
    assert_eq!(page[20].delivery_id, "due120");
    assert_eq!(page[26].delivery_id, "due160");
    db.execute(DbStatement::new("UPDATE bcs_message_deliveries SET status='completed' WHERE delivery_id LIKE 'due%' AND status != 'running'")).await?;
    let page = repo.work_batch(DeliveryWorkBatch::Control, 1000, "", 32).await?;
    assert_eq!(page.len(), 30, "unused class shares must be lent");
    assert!(page.iter().all(|d| d.state.status == bcs_domain::message_delivery::MessageDeliveryStatus::Running));
    assert_eq!(repo.work_batch(DeliveryWorkBatch::Control, 1000, "", 1).await?.len(), 1);
    assert!(repo.work_batch(DeliveryWorkBatch::Control, 1000, "", 0).await?.is_empty());
    Ok(())
}

#[tokio::test]
async fn sqlite_session_unfinished_lookup_is_indexed_and_bounded() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_service_api::port::repo::message_delivery::*;
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    // Unfinished sends of the Session across several Bots, plus rows that
    // must not match: terminal, inject, and another Session.
    db.execute(DbStatement::new("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<8) INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,updated_at_ms,attempt_no,semantic_projection_json) SELECT printf('row%02d',x),'dev',printf('m%d',x),printf('bot%d',x % 3),CASE WHEN x=8 THEN 'other' ELSE 'doomed' END,'g',x,'group',CASE WHEN x=7 THEN 'inject' ELSE 'send' END,CASE x WHEN 1 THEN 'queued' WHEN 2 THEN 'dispatching' WHEN 3 THEN 'running' WHEN 4 THEN 'unknown' WHEN 5 THEN 'completed' WHEN 6 THEN 'queued' WHEN 7 THEN 'pending_context' ELSE 'queued' END,1,0,1,1,1,0,'{}' FROM n")).await?;
    let recording = Arc::new(RecordingQueries { inner: db.clone(), queries: Default::default() });
    let repo = MySqlMessageStore::sqlite(recording.clone(), "dev".into());
    let rows = repo.lookup(DeliveryLookup::SessionUnfinished { session: "doomed".into(), after: None, limit: 10 }).await?;
    let mut ids = rows.iter().map(|r| r.delivery_id.as_str()).collect::<Vec<_>>();
    ids.sort();
    assert_eq!(ids, vec!["row01", "row02", "row03", "row04", "row06"]);
    // Keyset pages: each continues after the previous page's last row and
    // together they return every unfinished row exactly once.
    let (mut paged, mut after) = (Vec::new(), None);
    loop {
        let page = repo.lookup(DeliveryLookup::SessionUnfinished { session: "doomed".into(), after: after.clone(), limit: 2 }).await?;
        assert!(page.len() <= 2);
        let Some(last) = page.last() else { break };
        after = Some((last.source_message_id.clone(), last.delivery_id.clone()));
        paged.extend(page.into_iter().map(|r| r.delivery_id));
    }
    assert_eq!(paged, vec!["row01", "row02", "row03", "row04", "row06"]);
    let query = recording.queries.lock().unwrap()[0].0.clone();
    let plan = db.query(DbStatement::with_params(format!("EXPLAIN QUERY PLAN {}", query.sql()), query.params().to_vec())).await?;
    let plan = plan.iter().map(|r| bcs_db_api::db_get_column::<String>(r, "detail").unwrap()).collect::<Vec<_>>().join("; ");
    assert!(plan.contains("idx_delivery_session_message"), "{plan}");
    Ok(())
}

#[tokio::test]
async fn sqlite_bound_context_page_does_not_read_unbounded_bodies() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_service_api::port::repo::message_delivery::*;
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    db.execute(DbStatement::new("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<10000) INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,updated_at_ms,attempt_no,semantic_projection_json,bound_to_delivery_id) SELECT printf('context%05d',x),'dev',printf('message%05d',x),'bot','session','g',x,'group','inject','bound',2,0,1,1,1,0,'{}','carrier' FROM n")).await?;
    let recording = Arc::new(RecordingQueries { inner: db.clone(), queries: Default::default() });
    let repo = MySqlMessageStore::sqlite(recording.clone(), "dev".into());
    let page = repo.bounded_contexts("carrier", 25).await?;
    assert_eq!(page.total, 10000); assert_eq!(page.rows.len(), 25);
    assert_eq!(page.rows[0].source_session_seq, 10000);
    assert_eq!(page.rows[24].source_session_seq, 9976);
    let queries = recording.queries.lock().unwrap().clone();
    assert_eq!(queries.len(), 3);
    assert!(queries.iter().all(|(q,n)| *n <= 25 && !q.sql().contains("FROM bcs_messages ")));
    let query = &queries[1].0;
    let plan = db.query(DbStatement::with_params(format!("EXPLAIN QUERY PLAN {}", query.sql()), query.params().to_vec())).await?;
    let plan = plan.iter().map(|r| bcs_db_api::db_get_column::<String>(r, "detail").unwrap()).collect::<Vec<_>>().join("; ");
    assert!(plan.contains("idx_delivery_bound_seq"), "{plan}");
    assert!(!plan.contains("USE TEMP B-TREE"), "{plan}");
    Ok(())
}

#[tokio::test]
async fn bound_contexts_partition_required_and_ordinary_rows_before_paging() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_service_api::port::repo::message_delivery::MessageDeliveryRepoPort;
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    for (seq, projection) in [
        (1_i64, "{}"),
        (2, r#"{"required_context":null}"#),
        (3, r#"{"required_context":false}"#),
        (4, r#"{"required_context":true}"#),
    ] {
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_message_deliveries
             (delivery_id, env, source_message_id, target_bot_id, session_id, group_id, source_session_seq,
              flow_kind, kind, status, state_version, may_have_been_sent, available_at_ms, created_at_ms,
              updated_at_ms, attempt_no, semantic_projection_json, bound_to_delivery_id)
             VALUES (?, 'dev', ?, 'bot', 'session', 'g', ?, 'system', 'inject', 'bound', 2, 0, 1, 1, 1, 0, ?, 'carrier')",
            vec![format!("row{seq}").into(), format!("msg{seq}").into(), seq.into(), projection.into()],
        )).await?;
    }
    let repo = MySqlMessageStore::sqlite(db, "dev".into());
    // The newest row is required. It must neither consume an ordinary slot nor appear twice.
    for (limit, expected) in [(0, vec![4]), (1, vec![4, 3]), (3, vec![4, 3, 2, 1])] {
        let page = repo.bounded_contexts("carrier", limit).await?;
        assert_eq!(page.total, 4);
        assert_eq!(page.rows.iter().map(|row| row.source_session_seq).collect::<Vec<_>>(), expected);
    }
    Ok(())
}

#[tokio::test]
async fn batch_initialization_is_atomic_and_preserves_required_contexts() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_domain::{DeliveryType, NewMessage, SenderType};
    use bcs_domain::message_delivery::{DeliveryFlowKind, MessageDeliveryStatus as Status};
    use bcs_service_api::port::repo::message_delivery::*;
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants) VALUES ('batch', 'g', 'dev', '[]')")).await?;
    let repos: Vec<Box<dyn MessageDeliveryRepoPort>> = vec![Box::new(MemoryMessageRepo::new().with_environment("dev".into())), Box::new(MySqlMessageStore::sqlite(db, "dev".into()))];
    let make = |id: &str, kind, required| AdmitMessageDeliveries {
        display_message: None, message_id: id.into(), flow_kind: DeliveryFlowKind::System, now_ms: 1, expire_at_ms: Some(10), event: None,
        message: NewMessage { visibility_domain: bcs_domain::MessageVisibilityDomain::Chat, audience: None, group_id: "g".into(), session_id: "batch".into(), sender_id: "system".into(), sender_type: SenderType::System, message_type: "system".into(), content: serde_json::json!({"text":id}), client_msg_id: Some(id.into()), owner_bot_id: None, created_at: 1, run_id: String::new() },
        targets: vec![DeliveryAdmissionTarget { rejection: None, target_bot_id: "bot".into(), kind, max_queued: 2, semantic_projection_json: serde_json::json!({"required_context":required}), run_id: None }],
    };
    for repo in repos {
        let mut invalid = make("invalid", DeliveryType::Send, false); invalid.message.content = serde_json::json!({});
        assert!(repo.admit_batch(vec![make("rollback", DeliveryType::Inject, true), invalid]).await.is_err());
        assert!(repo.list_deliveries(None).await?.is_empty());
        let mut duplicate_identity = make("rollback", DeliveryType::Inject, false);
        duplicate_identity.message.client_msg_id = Some("different-request".into());
        assert!(repo.admit_batch(vec![make("rollback", DeliveryType::Inject, true), duplicate_identity]).await.is_err());
        assert!(repo.list_deliveries(None).await?.is_empty(), "a later insert failure must roll back earlier inserts and sequence allocation");
        let batch = vec![make("required", DeliveryType::Inject, true), make("ordinary-old", DeliveryType::Inject, false), make("ordinary-new", DeliveryType::Inject, false), make("driver", DeliveryType::Send, false)];
        let results = repo.admit_batch(batch.clone()).await?;
        assert_eq!(results.iter().map(|r| r.message.session_seq).collect::<Vec<_>>(), vec![1,2,3,4]);
        let carrier = &results[3].deliveries[0].delivery_id;
        let contexts = repo.bounded_contexts(carrier, 1).await?;
        assert_eq!(contexts.total, 3);
        assert_eq!(contexts.rows.len(), 2);
        assert_eq!(contexts.rows[0].source_message_id, "ordinary-new");
        assert_eq!(contexts.rows[1].source_message_id, "required");
        assert_eq!(contexts.rows[1].expire_at_ms, None);
        assert_eq!(contexts.rows[1].state.status, Status::Bound);
        assert!(repo.admit_batch(batch).await?.iter().all(|r| r.duplicate));
        assert_eq!(repo.list_deliveries(None).await?.len(), 4);
        let results = repo.admit_batch(vec![make("second", DeliveryType::Send, false), make("third", DeliveryType::Send, false)]).await?;
        assert_eq!(results[0].deliveries[0].state.status, Status::Queued);
        assert_eq!(results[1].deliveries[0].state.status, Status::RejectedCapacity);
        let expired: Vec<_> = (0..120).map(|n| make(&format!("expired-{n}"), DeliveryType::Inject, false)).collect();
        repo.admit_batch(expired).await?;
        let lookup = || DeliveryLookup::LanePendingContextCarrier { bot:"bot".into(), session:"batch".into(), now_ms:20 };
        assert!(repo.lookup(lookup()).await?.is_empty());
        repo.admit(make("late-required", DeliveryType::Inject, true)).await?;
        let pending = repo.lookup(lookup()).await?;
        assert_eq!(pending.len(), 1);
        assert_eq!(pending[0].source_message_id, "late-required", "expired metadata before required initialization must not hide a drain carrier");
    }
    Ok(())
}
#[async_trait::async_trait]
impl DbPlugin for RecordingQueries {
    async fn query(&self, statement: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> {
        let result = self.inner.query(statement.clone()).await?;
        self.queries.lock().unwrap().push((statement, result.len())); Ok(result)
    }
    async fn execute(&self, statement: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> { self.inner.execute(statement).await }
    async fn transaction(&self, steps: Vec<bcs_db_api::DbTransactionStep>) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> { self.inner.transaction(steps).await }
    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> { self.inner.health_check().await }
}

#[async_trait::async_trait]
impl DbPlugin for StaleStandaloneSessionRead {
    async fn query(&self, statement: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> {
        if statement.sql().starts_with("SELECT current_msg_seq FROM bcs_group_sessions") {
            return Ok(Vec::new());
        }
        self.inner.query(statement).await
    }
    async fn execute(&self, statement: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> { self.inner.execute(statement).await }
    async fn transaction(&self, steps: Vec<bcs_db_api::DbTransactionStep>) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> { self.inner.transaction(steps).await }
    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> { self.inner.health_check().await }
}

#[tokio::test]
async fn newly_created_session_sequence_uses_transactional_read() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_domain::{DeliveryType, NewMessage, SenderType};
    use bcs_domain::message_delivery::DeliveryFlowKind;
    use bcs_service_api::port::repo::message_delivery::*;
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants) VALUES ('new-session', 'g', 'dev', '[]')")).await?;
    let routed = Arc::new(StaleStandaloneSessionRead { inner: db });
    let repo = MySqlMessageStore::sqlite(routed, "dev".into());
    let result = repo.admit(AdmitMessageDeliveries {
        display_message: None, message_id: "initial-context".into(), flow_kind: DeliveryFlowKind::System,
        now_ms: 1, expire_at_ms: None, event: None,
        message: NewMessage { visibility_domain: bcs_domain::MessageVisibilityDomain::ManagerWorker,
            audience: Some(bcs_domain::MessageAudience::FullOnly), group_id: "g".into(),
            session_id: "new-session".into(), sender_id: "system".into(), sender_type: SenderType::System,
            message_type: "system".into(), content: serde_json::json!({"text":"initial context"}),
            client_msg_id: None, owner_bot_id: None, created_at: 1, run_id: String::new() },
        targets: vec![DeliveryAdmissionTarget { rejection: None, target_bot_id: "manager".into(),
            kind: DeliveryType::Send, max_queued: 1, semantic_projection_json: serde_json::json!({}), run_id: None }],
    }).await?;
    assert_eq!(result.message.session_seq, 1);
    assert_eq!(result.deliveries[0].source_session_seq, 1);
    Ok(())
}

use bcs_db_migrations as migrations;

#[tokio::test]
async fn conformance_memory_delivery_repo() -> Result<(), Box<dyn std::error::Error>> {
    message_delivery_repo_port_contract_tests(
        &MemoryMessageRepo::new().with_environment("dev".into()),
    )
    .await
}

#[tokio::test]
async fn conformance_sqlite_delivery_repo() -> Result<(), Box<dyn std::error::Error>> {
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants) VALUES ('contract-group:abcd1234', 'contract-group', 'dev', '[]')")).await?;
    message_delivery_repo_port_contract_tests(&MySqlMessageStore::sqlite(db, "dev".into())).await
}

#[tokio::test]
async fn pooled_file_sqlite_preserves_contract_and_concurrent_capacity() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_domain::{DeliveryType, NewMessage, SenderType};
    use bcs_domain::message_delivery::{DeliveryFlowKind, MessageDeliveryStatus as Status};
    use bcs_service_api::port::repo::message_delivery::{AdmitMessageDeliveries, DeliveryAdmissionTarget, MessageDeliveryRepoPort};
    let dir = tempfile::tempdir()?;
    let db = Arc::new(LocalSqliteDbPlugin::new_file(dir.path().join("deliveries.db"))?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants) VALUES ('contract-group:abcd1234', 'contract-group', 'dev', '[]')")).await?;
    let repo = MySqlMessageStore::sqlite(db.clone(), "dev".into());
    message_delivery_repo_port_contract_tests(&repo).await?;
    let make = |i: usize, session: String, kind: DeliveryType| AdmitMessageDeliveries {
        display_message: None, message_id: format!("concurrent-{i}"),
        message: NewMessage { visibility_domain: bcs_domain::MessageVisibilityDomain::Chat, audience: None,
            group_id: "contract-group".into(), session_id: session,
            sender_id: "human".into(), sender_type: SenderType::Human,
            message_type: "chat".into(), content: serde_json::json!({"text":"concurrent"}),
            client_msg_id: Some(format!("concurrent-{i}")), owner_bot_id: None,
            created_at: 100, run_id: String::new(),
        },
        flow_kind: DeliveryFlowKind::Group, now_ms: 100, expire_at_ms: None, event: None,
        targets: vec![DeliveryAdmissionTarget { rejection: None,
            target_bot_id: "capacity-bot".into(), kind, max_queued: 3,
            semantic_projection_json: serde_json::json!({"version":1}), run_id: None,
        }],
    };
    let mut tasks = tokio::task::JoinSet::new();
    for i in 0..20 {
        let session = format!("concurrent-session-{i}");
        db.execute(DbStatement::with_params("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants) VALUES (?, 'contract-group', 'dev', '[]')", vec![session.clone().into()])).await?;
        let command = make(i, session, DeliveryType::Send);
        let repo = repo.clone();
        tasks.spawn(async move { repo.admit(command).await });
    }
    let mut queued = 0;
    let mut rejected = 0;
    while let Some(result) = tasks.join_next().await {
        match result??.deliveries[0].state.status {
            Status::Queued => queued += 1,
            Status::RejectedCapacity => rejected += 1,
            other => panic!("unexpected admission {other:?}"),
        }
    }
    assert_eq!((queued, rejected), (3, 17));
    // Same-session writes and duplicate requests remain serialized even when
    // no Send capacity key participates (Inject-only admission).
    for i in 20..40 {
        for _ in 0..2 {
            let command = make(i, "concurrent-session-0".into(), DeliveryType::Inject);
            let repo = repo.clone();
            tasks.spawn(async move { repo.admit(command).await });
        }
    }
    let mut seqs = std::collections::BTreeSet::new();
    let mut duplicates = 0;
    while let Some(result) = tasks.join_next().await {
        let admitted = result??;
        if admitted.duplicate { duplicates += 1; } else { assert!(seqs.insert(admitted.message.session_seq)); }
    }
    assert_eq!(duplicates, 20);
    assert_eq!(seqs.len(), 20);
    Ok(())
}

#[tokio::test]
async fn sqlite_large_backlog_is_bounded_and_alias_reads_are_indexed() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_service_api::port::repo::message_delivery::*;
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    // Synthetic persistent backlog: query tests never touch the running stack.
    db.execute(DbStatement::new("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<10000) INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,updated_at_ms,attempt_no,semantic_projection_json) SELECT printf('d%05d',x),'dev',printf('m%05d',x),printf('bot%03d',x%80),printf('s%05d',x),'g',x,'group',CASE WHEN x<=9000 THEN 'inject' ELSE 'send' END,CASE WHEN x<=9000 THEN 'pending_context' ELSE 'queued' END,1,0,1,1,1,0,'{}' FROM n")).await?;
    let recording = Arc::new(RecordingQueries { inner: db.clone(), queries: Default::default() });
    let repo = MySqlMessageStore::sqlite(recording.clone(), "dev".into());
    let page = repo.queued_bots("", 32).await?;
    assert_eq!(page.len(), 32);
    let next = repo.queued_bots(page.last().unwrap(), 32).await?;
    assert_eq!(next.len(), 32); assert!(page.iter().all(|b| !next.contains(b)));
    let heads = repo.queued_heads(&page[0], "", 8).await?;
    assert_eq!(heads.len(), 8);
    assert_eq!(repo.active_count(&page[0]).await?, 0);
    let statistics = repo.queue_statistics().await?;
    assert_eq!(statistics.iter().filter(|s| s.status == "queued").map(|s| s.count).sum::<u64>(), 1000);
    assert_eq!(statistics.iter().filter(|s| s.status == "pending_context").map(|s| s.count).sum::<u64>(), 9000);
    db.execute(DbStatement::new("UPDATE bcs_message_deliveries SET kind='send', status='unknown', may_have_been_sent=1 WHERE delivery_id='d00001'")).await?;
    assert_eq!(repo.active_count("bot001").await?, 1);
    db.execute(DbStatement::new("UPDATE bcs_message_deliveries SET session_id='s00001' WHERE delivery_id='d09041'")).await?;
    let blocked = repo.queued_heads("bot001", "", 64).await?;
    assert!(blocked.iter().all(|d| d.delivery_id != "d09041"));
    let statements = recording.queries.lock().unwrap().clone();
    for (statement, count) in &statements {
        assert!(!statement.sql().contains("SELECT *"), "scheduler loaded payload: {}", statement.sql());
        assert!(*count <= 64, "unbounded scheduler response: {count}");
    }
    let (head_query, _) = statements.iter().find(|(s,_)| s.sql().contains("SELECT q.delivery_id")).unwrap();
    let plan = db.query(DbStatement::with_params(format!("EXPLAIN QUERY PLAN {}", head_query.sql()), head_query.params().to_vec())).await?;
    let detail = plan.iter().map(|r| bcs_db_api::db_get_column::<String>(r, "detail").unwrap()).collect::<Vec<_>>().join("; ");
    eprintln!("candidate plan: {detail}");
    assert!(detail.contains("idx_delivery_heads"));
    for (query, expected) in [
        ("SELECT DISTINCT target_bot_id FROM bcs_message_deliveries WHERE env='dev' AND kind='send' AND status='queued' AND target_bot_id>'' ORDER BY target_bot_id LIMIT 32", "idx_delivery_queued_bots"),
        ("SELECT * FROM bcs_message_deliveries WHERE env='dev' AND target_bot_id='bot001' AND downstream_run_id='alias'", "idx_delivery_run_alias"),
    ] {
        let plan = db.query(DbStatement::new(format!("EXPLAIN QUERY PLAN {query}"))).await?;
        let detail = plan.iter().map(|r| bcs_db_api::db_get_column::<String>(r, "detail").unwrap()).collect::<Vec<_>>().join("; ");
        eprintln!("{detail}"); assert!(detail.contains(expected), "{detail}"); assert!(!detail.contains("USE TEMP B-TREE"), "{detail}");
    }
    Ok(())
}

#[tokio::test]
async fn task_prefix_batch_without_lookup_columns_deduplicates_and_retains_uncertain_expiry() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_service_api::port::repo::message_delivery::{DeliveryLookup, MessageDeliveryRepoPort};
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    for (delivery, task, intent, status, terminal, sent) in [
        ("first", "11111111-0000-0000-0000-000000000000", "abcdef12000000000000000000000000", "queued", None, false),
        ("duplicate", "11111111-0000-0000-0000-000000000000", "abcdef12000000000000000000000000", "queued", None, false),
        ("second", "22222222-0000-0000-0000-000000000000", "abcdef12ffffffffffffffffffffffff", "expired", Some(1_i64), true),
        ("old", "33333333-0000-0000-0000-000000000000", "abcdef12333333333333333333333333", "completed", Some(1_i64), true),
    ] {
        let projection = serde_json::json!({"task":{"leg":"dispatch","task_id":task,"assignment_intent_id":format!("bcs_intent_{intent}")}}).to_string();
        db.execute(DbStatement::with_params("INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,updated_at_ms,attempt_no,semantic_projection_json,terminal_at_ms) VALUES (?,'dev',?,'worker','s','g',1,'task','send',?,1,?,1,1,1,0,?,?)",
            vec![delivery.into(),delivery.into(),status.into(),sent.into(),projection.into(),terminal.map_or(bcs_db_api::DbValue::Null, Into::into)])).await?;
    }
    // Uncertain markers are superseded by actual assignments, even after expiry.
    for (id, marker) in [("known-unknown", serde_json::json!({"task_uncertain_id":"abcdef12000000000000000000000000"})),
        ("unknown-only", serde_json::json!({"task_uncertain_id":"f1234567000000000000000000000000"})),
        ("old-rejection", serde_json::json!({"task_rejected_id":"abcdef12aaaaaaaaaaaaaaaaaaaaaaaa"}))] {
        db.execute(DbStatement::with_params("INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,updated_at_ms,attempt_no,semantic_projection_json) VALUES (?,'dev',?,'manager','s','g',1,'system','send','queued',1,0,1,1,1,0,?)",
            vec![id.into(), id.into(), marker.to_string().into()])).await?;
    }
    let recording = Arc::new(RecordingQueries { inner: db.clone(), queries: Default::default() });
    let repo = MySqlMessageStore::sqlite(recording.clone(), "dev".into());
    let rows = repo.lookup(DeliveryLookup::TaskPrefixes { prefixes: vec!["abcdef12".into();20], retained_after_ms:100, legacy_intents:Vec::new() }).await?;
    assert_eq!(rows.len(), 2, "dedup deliveries before collision limit; uncertain expiry remains");
    assert!(rows.iter().all(|r| r.delivery_id != "old"));
    let queries = recording.queries.lock().unwrap();
    assert_eq!(queries.len(), 1, "a maximum batch is one query, not per-ref N+1");
    drop(queries);
    let indexes = db.query(DbStatement::new("SELECT name FROM sqlite_master WHERE name LIKE 'idx_delivery_task_lookup_%'")).await?;
    assert!(indexes.is_empty(), "fresh installations need no lookup indexes");
    recording.queries.lock().unwrap().clear();
    let prefixes = std::iter::once("abcdef12".to_string())
        .chain((1..20).map(|n| format!("{n:08x}"))).collect();
    let legacy_intents = (1..=256).map(|n| format!("{n:032x}")).collect();
    let rows = repo.lookup(DeliveryLookup::TaskPrefixes { prefixes, retained_after_ms:100, legacy_intents }).await?;
    assert_eq!(rows.len(), 2);
    assert_eq!(recording.queries.lock().unwrap()[0].0.params().len(), 301, "bounded below SQLite's 999 bind limit");
    assert_eq!(recording.queries.lock().unwrap().len(), 1, "20 DISTINCT selectors also use one query");
    let rows = repo.lookup(DeliveryLookup::TaskPrefix { prefix:"abcdef120".into(), retained_after_ms:100, legacy_intents:Vec::new() }).await?;
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].semantic_projection_json["task"]["task_id"], "11111111-0000-0000-0000-000000000000");
    let rows = repo.lookup(DeliveryLookup::TaskPrefix { prefix:"f1234567".into(), retained_after_ms:100, legacy_intents:Vec::new() }).await?;
    assert_eq!(rows.len(), 1, "unconfirmed requests remain discoverable");
    assert_eq!(rows[0].delivery_id, "unknown-only");
    Ok(())
}

#[tokio::test]
async fn task_uncertainty_suppression_precedes_limit_and_reads_legacy_results() -> Result<(), Box<dyn std::error::Error>> {
    use bcs_service_api::port::repo::message_delivery::{DeliveryLookup, MessageDeliveryRepoPort};
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    migrations::run_sqlite_migrations(db.as_ref()).await?;
    let ids = (1..=4).map(|n| format!("aabbccdd{n:024x}")).collect::<Vec<_>>();
    for (i, intent) in ids.iter().enumerate() {
        db.execute(DbStatement::with_params("INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,updated_at_ms,attempt_no,semantic_projection_json) VALUES (?,'dev',?,'manager','s','g',1,'system','send','queued',1,0,1,1,1,0,?)",
            vec![format!("marker-{i}").into(),format!("source-{i}").into(),serde_json::json!({"task_uncertain_id":intent}).to_string().into()])).await?;
    }
    // Only a legacy result is durable: after restart it must still suppress its
    // obsolete unknown notice, without becoming a cancellable Worker delivery.
    db.execute(DbStatement::with_params("INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,updated_at_ms,attempt_no,semantic_projection_json) VALUES ('result','dev','result','manager','s','g',1,'task','send','queued',1,0,1,1,1,0,?)",
        vec![serde_json::json!({"task":{"leg":"result","task_id":"12345678-0000-0000-0000-000000000000","assignment_intent_id":format!("bcs_intent_{}",ids[3])}}).to_string().into()])).await?;
    let recording = Arc::new(RecordingQueries { inner:db, queries:Default::default() });
    let repo = MySqlMessageStore::sqlite(recording.clone(), "dev".into());
    let rows = repo.lookup(DeliveryLookup::TaskPrefix { prefix:"aabbccdd".into(), retained_after_ms:100,
        legacy_intents:ids[..2].to_vec() }).await?;
    assert_eq!(rows.len(), 1, "suppression before LIMIT must expose the third unresolved identity");
    assert_eq!(rows[0].semantic_projection_json["task_uncertain_id"], ids[2]);
    assert_eq!(recording.queries.lock().unwrap().len(), 1);
    Ok(())
}
