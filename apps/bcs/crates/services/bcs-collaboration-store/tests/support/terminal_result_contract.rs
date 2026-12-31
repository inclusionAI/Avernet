use super::*;
use bcs_domain::{NewMessage, MessageAudience, MessageVisibilityDomain, SenderType, DeliveryType};
use bcs_domain::message_delivery::{DeliveryFlowKind, MessageDeliveryStatus, PersistedMessageDelivery as Delivery};
use bcs_message_store::{MemoryMessageRepo, MySqlMessageStore};
use bcs_event_store::MemoryEventStore;
use bcs_service_api::port::repo::{CommitStateMachineTerminal as Command, StateMachineRunResultV1, StateMachineRunReason as Reason, MessageRepoPort};
use bcs_service_api::port::repo::message_delivery::{AdmitMessageDeliveries, DeliveryAdmissionTarget,
    DeliveryCompareAndSet, DeliveryLookup, MessageDeliveryRepoError, MessageDeliveryRepoPort};

fn command(run: &StateMachineRun, capacity: u32, status: StateMachineRunStatus) -> Command {
    let result = StateMachineRunResultV1 { schema_version: 1, run_id: run.run_id.clone(), workflow_name: "safe workflow".into(), status,
        failed_node_id: (status == StateMachineRunStatus::Failed).then(|| "answer".into()),
        attempt: (status == StateMachineRunStatus::Failed).then_some(0), reason_category: Some(if status == StateMachineRunStatus::Aborted { Reason::UserAborted } else { Reason::NodeFailed }), completed_node_ids: vec![] };
    let id = result.message_id();
    let admission = AdmitMessageDeliveries { message_id: id.clone(), message: NewMessage {
        group_id: run.group_id.clone(), session_id: run.session_id.clone(), sender_id: "system".into(), sender_type: SenderType::System,
        message_type: "system".into(), content: json!({"text": result.text().unwrap()}), client_msg_id: Some(id), owner_bot_id: run.created_by.clone(),
        visibility_domain: MessageVisibilityDomain::ManagerWorker, audience: Some(MessageAudience::directed(["tester"]).unwrap()),
        created_at: 100, run_id: run.run_id.clone() },
        targets: vec![DeliveryAdmissionTarget { target_bot_id: "tester".into(), kind: DeliveryType::Send, max_queued: capacity,
            rejection: None, semantic_projection_json: json!({"version":1, "drain_context":true,
                "policy_version":0, "state_machine_run_result":run.run_id,
                "participants":[{"id":"tester","is_bot":true}]}), run_id: None }],
        flow_kind: DeliveryFlowKind::System, now_ms: 100, expire_at_ms: None, display_message: None, event: None };
    let mut event = public_event(&format!("terminal:{}", run.run_id), if status == StateMachineRunStatus::Aborted { "state_machine.run.aborted" } else { "state_machine.run.failed" }, None);
    event.event.scope.session_id = Some(run.session_id.clone());
    event.event.subject.id = run.run_id.clone(); event.event.scope.run_id = Some(run.run_id.clone());
    event.event.stream_key = format!("state-machine-run:{}", run.run_id);
    event.event.data.insert("result".into(), serde_json::to_value(&result).unwrap());
    event.event.data.insert("completed_at".into(), json!("2026-08-19T00:00:00.100Z"));
    event.event.data.insert("duration_ms".into(), json!(99));
    event.event.data.insert("scope_invalid".into(), json!(false));
    Command { run_id: run.run_id.clone(), result, admission: Some(admission), event: Some(event), completed_at_ms: 100,
        error: Some("SECRET_WORD private artifact and stacktrace".into()), startup: None }
}

const OTHER_SESSION: &str = "group-1:12345678";

fn ordinary(id: &str, capacity: u32) -> AdmitMessageDeliveries {
    let mut ordinary = command(&test_run(), capacity, StateMachineRunStatus::Failed).admission.unwrap();
    ordinary.message_id = id.into();
    ordinary.message.client_msg_id = Some(ordinary.message_id.clone());
    ordinary.message.session_id = OTHER_SESSION.into();
    ordinary.message.run_id = id.into();
    ordinary.message.content = json!({"text":"occupy the only slot"});
    ordinary.targets[0].semantic_projection_json = json!({"version":1});
    ordinary
}

async fn release(repo: &dyn MessageDeliveryRepoPort, mut row: Delivery) {
    let expected_state_version = row.state.state_version;
    row.state.status = MessageDeliveryStatus::Cancelled;
    row.state.state_version += 1;
    row.updated_at_ms += 10;
    row.terminal_at_ms = Some(row.updated_at_ms);
    repo.commit_transition(vec![DeliveryCompareAndSet { delivery: row, expected_state_version }], None).await.unwrap();
}

fn promotion(mut row: Delivery) -> DeliveryCompareAndSet {
    let expected_state_version = row.state.state_version;
    row.state.status = MessageDeliveryStatus::Queued;
    row.state.state_version += 1;
    row.wait_reason = None;
    row.updated_at_ms = 120;
    row.available_at_ms = 120;
    DeliveryCompareAndSet { delivery: row, expected_state_version }
}

async fn single_slot(store: &dyn StateMachineRunRepoPort, messages: &dyn MessageRepoPort,
    deliveries: &dyn MessageDeliveryRepoPort, events: &dyn EventRepoPort, reason: Reason) {
    let status = if reason == Reason::UserAborted { StateMachineRunStatus::Aborted } else { StateMachineRunStatus::Failed };
    let occupant = deliveries.admit(ordinary(&format!("occupant-{reason:?}"), 1)).await.unwrap().deliveries.remove(0);
    assert_eq!(occupant.state.status, MessageDeliveryStatus::Queued);
    let mut run = test_run();
    run.run_id = format!("single-slot-{reason:?}");
    if reason == Reason::StartupFailed { run.status = StateMachineRunStatus::Pending; }
    store.create_run(run.clone(), vec![]).await.unwrap();
    let mut cmd = command(&run, 1, status);
    if reason == Reason::StartupFailed {
        cmd.startup = Some(bcs_service_api::FailStateMachineStartup {
            run_id: run.run_id.clone(), missing: bcs_service_api::StateMachineMissingStartupFact::Snapshot,
            failed_at_ms: cmd.completed_at_ms, preparation_error: None,
        });
        cmd.result.reason_category = Some(reason);
        cmd.result.failed_node_id = None;
        cmd.result.attempt = None;
        cmd.admission.as_mut().unwrap().message.content["text"] = json!(cmd.result.text().unwrap());
        cmd.event.as_mut().unwrap().event.data.insert("result".into(), json!(cmd.result));
        // Capacity pressure must not bypass the startup preparation grace.
        assert!(!store.commit_terminal(cmd.clone()).await.unwrap());
        assert!(store.get_terminal_result(&run.run_id).await.unwrap().is_none());
        assert!(deliveries.waiting_capacity(100, 32).await.unwrap().is_empty());
        cmd.startup.as_mut().unwrap().preparation_error = Some("private missing snapshot".into());
    }
    let deadline = (status == StateMachineRunStatus::Failed).then_some(200);
    cmd.admission.as_mut().unwrap().expire_at_ms = deadline;
    let mut stale = cmd.clone();
    stale.admission.as_mut().unwrap().targets[0].semantic_projection_json["policy_version"] = json!(42);
    assert!(matches!(store.commit_terminal(stale).await, Err(bcs_service_api::ServiceError::Conflict(_))));
    assert!(store.get_terminal_result(&run.run_id).await.unwrap().is_none());
    assert!(deliveries.waiting_capacity(100, 32).await.unwrap().is_empty());
    assert!(store.commit_terminal(cmd.clone()).await.unwrap());
    let key = cmd.result.message_id();
    let before = messages.get_message_by_id(&run.session_id, &key).await.unwrap().unwrap();
    let rows = deliveries.lookup(DeliveryLookup::Message(key.clone())).await.unwrap();
    assert_eq!(rows.len(), 1);
    let send = &rows[0];
    assert_eq!(send.attempt_no, 0);
    assert!(!send.state.may_have_been_sent);
    assert!(send.request_id.is_none() && send.send_started_at_ms.is_none() && send.terminal_at_ms.is_none());
    assert_eq!(send.expire_at_ms, deadline);
    assert_eq!(send.state.status, MessageDeliveryStatus::WaitingCapacity);
    assert_eq!(send.source_session_seq, before.session_seq);
    assert_eq!(before.owner_bot_id, run.created_by);
    assert_eq!(before.audience, Some(MessageAudience::directed(["tester"]).unwrap()));
    let event_id = &cmd.event.as_ref().unwrap().event.event_id;
    let public = events.get_event(event_id, "test").await.unwrap().unwrap();

    // The extra waiting budget is exactly one. Once exhausted, a second
    // terminal result still commits its Run, checkpoint and durable refusal.
    let mut overflow = run.clone();
    overflow.run_id = format!("overflow-{reason:?}");
    store.create_run(overflow.clone(), vec![]).await.unwrap();
    let extra = command(&overflow, 1, status);
    assert!(store.commit_terminal(extra.clone()).await.unwrap());
    let rejected = DeliveryLookup::Message(extra.result.message_id());
    assert_eq!(deliveries.lookup(rejected.clone()).await.unwrap()[0].state.status, MessageDeliveryStatus::RejectedCapacity);
    assert_eq!(store.get_terminal_result(&overflow.run_id).await.unwrap().unwrap(), extra.result);
    release(deliveries, occupant).await;
    assert!(!store.commit_terminal(cmd.clone()).await.unwrap());
    let mut later = ordinary(&format!("later-{reason:?}"), 1);
    later.message.session_id = run.session_id.clone();
    assert_eq!(deliveries.admit(later).await.unwrap().deliveries[0].state.status, MessageDeliveryStatus::RejectedCapacity);
    let candidates = deliveries.waiting_capacity(120, 32).await.unwrap();
    let [candidate] = candidates.as_slice() else { panic!("expected a single recoverable result") };
    assert_eq!(candidate.queued, 0);
    assert_eq!(candidate.delivery.delivery_id, send.delivery_id);
    let change = promotion(candidate.delivery.clone());
    let (a, b) = tokio::join!(deliveries.promote_waiting(change.clone(), 0, 1), deliveries.promote_waiting(change, 0, 1));
    assert!(matches!((&a, &b), (Ok(true), Err(MessageDeliveryRepoError::Conflict)) |
        (Err(MessageDeliveryRepoError::Conflict), Ok(true))), "promotion results: {a:?}, {b:?}");
    assert!(deliveries.waiting_capacity(120, 32).await.unwrap().is_empty());
    let rows = deliveries.lookup(DeliveryLookup::Message(key.clone())).await.unwrap();
    let [queued] = rows.as_slice() else { panic!("promotion must reuse one Send") };
    assert_eq!(queued.state.status, MessageDeliveryStatus::Queued);
    assert_eq!(queued.delivery_id, send.delivery_id);
    assert_eq!(queued.run_id, send.run_id);
    assert_eq!(queued.attempt_no, 0);
    assert_eq!(queued.target_bot_id, "tester");
    assert_eq!(queued.source_session_seq, before.session_seq);
    assert_eq!(deliveries.queued_heads("tester", "", 10).await.unwrap()[0].delivery_id, send.delivery_id);
    assert_eq!(deliveries.lookup(rejected).await.unwrap()[0].state.status, MessageDeliveryStatus::RejectedCapacity);
    assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, status);
    assert_eq!(store.get_terminal_result(&run.run_id).await.unwrap().unwrap(), cmd.result);
    if reason == Reason::StartupFailed {
        let fact = store.get_startup_failure(&run.run_id).await.unwrap().unwrap();
        assert_eq!(fact.error, "private missing snapshot");
        assert!(!before.content.to_string().contains("private missing snapshot"));
    }
    assert_eq!(messages.get_message_by_id(&run.session_id, &key).await.unwrap().unwrap().session_seq, before.session_seq);
    assert_eq!(events.get_event(event_id, "test").await.unwrap().unwrap().envelope, public.envelope);
    release(deliveries, queued.clone()).await;
}

// Distinct SQL repository instances have disjoint process-local lock tables.
// Race different candidate IDs from different lanes after freeing one slot.
async fn competing_instances(store: &dyn StateMachineRunRepoPort, first: &MySqlMessageStore, second: &MySqlMessageStore) {
    let mut occupants = first.admit_batch(vec![ordinary("slot-a", 2), ordinary("slot-b", 2)]).await.unwrap();
    for (i, session) in ["group-1:abcdef12", OTHER_SESSION].into_iter().enumerate() {
        let mut run = test_run();
        run.run_id = format!("capacity-race-{i}");
        run.session_id = session.into();
        store.create_run(run.clone(), vec![]).await.unwrap();
        assert!(store.commit_terminal(command(&run, 2, StateMachineRunStatus::Failed)).await.unwrap());
    }
    release(first, occupants[0].deliveries.remove(0)).await;
    let mut due = first.waiting_capacity(120, 32).await.unwrap();
    assert_eq!(due.len(), 2);
    assert!(due.iter().all(|row| row.queued == 1));
    let a = promotion(due.pop().unwrap().delivery);
    let b = promotion(due.pop().unwrap().delivery);
    let (left, right) = tokio::join!(first.promote_waiting(a, 0, 2), second.promote_waiting(b, 0, 2));
    assert!(matches!((&left, &right), (Ok(true), Ok(false) | Err(MessageDeliveryRepoError::Conflict)) |
        (Ok(false) | Err(MessageDeliveryRepoError::Conflict), Ok(true))), "competing promotions: {left:?}, {right:?}");
    let pending = first.waiting_capacity(120, 32).await.unwrap();
    assert_eq!(pending.len(), 1);
    assert_eq!(pending[0].queued, 2);
    release(first, occupants[1].deliveries.remove(0)).await;
    let remaining = second.waiting_capacity(120, 32).await.unwrap().remove(0);
    assert!(second.promote_waiting(promotion(remaining.delivery), 0, 2).await.unwrap());
    assert!(first.waiting_capacity(120, 32).await.unwrap().is_empty());
    for i in 0..2 {
        let rows = first.lookup(DeliveryLookup::Message(format!("run-result:capacity-race-{i}"))).await.unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0].state.status, MessageDeliveryStatus::Queued);
        release(first, rows[0].clone()).await;
    }
}

async fn validate_candidates(store: &dyn StateMachineRunRepoPort, messages: &dyn MessageRepoPort,
    deliveries: &dyn MessageDeliveryRepoPort, events: &dyn EventRepoPort) {
    let mut run = test_run();
    run.run_id = "capacity-identity".into();
    store.create_run(run.clone(), vec![]).await.unwrap();
    let original = command(&run, 1, StateMachineRunStatus::Aborted);
    for fault in ["source", "owner", "flow", "type", "visibility", "audience", "body", "projection",
        "human", "task", "extra_send", "inject", "delivery_run", "cleanup"] {
        let mut c = original.clone();
        let a = c.admission.as_mut().unwrap();
        match fault {
            "source" => a.message.run_id = "other".into(),
            "owner" => a.message.owner_bot_id = Some("other".into()),
            "flow" => a.flow_kind = DeliveryFlowKind::Group,
            "type" => a.message.message_type = "chat".into(),
            "visibility" => a.message.visibility_domain = MessageVisibilityDomain::Chat,
            "audience" => a.message.audience = Some(MessageAudience::Public),
            "body" => a.message.content["artifact"] = json!("must not leak"),
            "projection" => a.targets[0].semantic_projection_json["state_machine_run_result"] = json!("another-run"),
            "human" => a.targets[0].semantic_projection_json["participants"][0]["is_bot"] = json!(false),
            "task" => a.targets[0].semantic_projection_json["task"] = json!({"leg":"result"}),
            "extra_send" => a.targets.push(a.targets[0].clone()),
            "inject" => a.targets[0].kind = DeliveryType::Inject,
            "delivery_run" => a.targets[0].run_id = Some(run.run_id.clone()),
            "cleanup" => {
                c.result.reason_category = None;
                a.message.content["text"] = json!(c.result.text().unwrap());
                c.event = None;
            }
            _ => unreachable!(),
        }
        assert!(store.commit_terminal(c).await.is_err(), "accepted {fault}");
    }
    assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    assert!(store.get_terminal_result(&run.run_id).await.unwrap().is_none());
    assert!(messages.get_message_by_id(&run.session_id, &original.result.message_id()).await.unwrap().is_none());
    assert!(deliveries.lookup(DeliveryLookup::Message(original.result.message_id())).await.unwrap().is_empty());
    assert!(events.get_event(&original.event.as_ref().unwrap().event.event_id, "test").await.unwrap().is_none());
    let mut cleanup = original;
    cleanup.result.reason_category = None;
    cleanup.admission = None;
    cleanup.event = None;
    assert!(store.commit_terminal(cleanup).await.unwrap());
    assert!(deliveries.waiting_capacity(120, 32).await.unwrap().is_empty());
}

pub(super) async fn contract(store: &dyn StateMachineRunRepoPort, messages: &dyn MessageRepoPort,
    deliveries: &dyn MessageDeliveryRepoPort, events: &dyn EventRepoPort) {
    validate_candidates(store, messages, deliveries, events).await;
    for reason in [Reason::NodeFailed, Reason::UserAborted, Reason::StartupFailed] {
        single_slot(store, messages, deliveries, events, reason).await;
    }
    for capacity in [0, 100] {
        let mut run = test_run(); run.run_id = format!("terminal-capacity-{capacity}");
        store.create_run(run.clone(), vec![]).await.unwrap();
        let failed = command(&run, capacity, StateMachineRunStatus::Failed);
        let aborted = command(&run, capacity, StateMachineRunStatus::Aborted);
        let (a, b) = tokio::join!(store.commit_terminal(failed.clone()), store.commit_terminal(aborted));
        assert_ne!(a.unwrap(), b.unwrap());
        assert!(!store.commit_terminal(failed.clone()).await.unwrap());
        let result = store.get_terminal_result(&run.run_id).await.unwrap().unwrap();
        assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, result.status);
        let msg = messages.get_message_by_id(&run.session_id, &result.message_id()).await.unwrap().unwrap();
        assert_eq!(msg.content["text"], result.text().unwrap());
        let rows = deliveries.lookup(DeliveryLookup::Message(result.message_id())).await.unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0].state.status, if capacity == 0 { MessageDeliveryStatus::RejectedCapacity } else { MessageDeliveryStatus::Queued });
        let public = events.get_event(&failed.event.unwrap().event.event_id, "test").await.unwrap().unwrap();
        assert!(!format!("{public:?}").contains("SECRET_WORD"));
        assert!(!msg.content.to_string().contains("SECRET_WORD"));
        assert!(!store.mark_node_running_if_run_active(&run.run_id, "answer", 0, "late".into(), 110).await.unwrap());
    }
}

#[tokio::test]
async fn memory_terminal_result_is_atomic_unique_and_capacity_bounded() {
    let events = Arc::new(MemoryEventStore::new());
    let messages = Arc::new(MemoryMessageRepo::new().with_environment("test".into()).with_event_store(events.clone()));
    let store = MemoryCollaborationStore::new().with_event_store(events.clone()).with_message_store(messages.clone());
    contract(&store, messages.as_ref(), messages.as_ref(), events.as_ref()).await;
}

#[tokio::test]
async fn preexisting_message_cannot_commit_an_unrelated_run_transition() {
    let events = Arc::new(MemoryEventStore::new());
    let messages = Arc::new(MemoryMessageRepo::new().with_environment("test".into()).with_event_store(events.clone()));
    let store = MemoryCollaborationStore::new().with_event_store(events.clone()).with_message_store(messages.clone());
    let run = test_run(); store.create_run(run.clone(), vec![]).await.unwrap();
    let c = command(&run, 10, StateMachineRunStatus::Failed);
    messages.admit_batch(vec![c.admission.clone().unwrap()]).await.unwrap();
    assert!(store.commit_terminal(c.clone()).await.is_err());
    assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    assert!(store.get_terminal_result(&run.run_id).await.unwrap().is_none());
    assert!(events.get_event(&c.event.unwrap().event.event_id, "test").await.unwrap().is_none());
}

#[tokio::test]
async fn sqlite_terminal_result_rollback_race_replay_and_restart() {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bootstrap_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (env, group_id, session_id, session_kind, status, participants) VALUES ('test','group-1','group-1:abcdef12','chat','running','[]'), ('test','group-1','group-1:12345678','chat','running','[]')")).await.unwrap();
    let messages = Arc::new(MySqlMessageStore::sqlite(db.clone(), "test".into()));
    let store = MySqlCollaborationStore::sqlite(db.clone(), "test".into()).with_message_store(messages.clone());
    let events = DbEventStore::sqlite(db.clone());
    competing_instances(&store, &messages, &MySqlMessageStore::sqlite(db.clone(), "test".into())).await;
    contract(&store, messages.as_ref(), messages.as_ref(), &events).await;
    let restarted = MySqlCollaborationStore::sqlite(db.clone(), "test".into());
    assert!(restarted.get_terminal_result("terminal-capacity-100").await.unwrap().is_some());
    // A completion concurrent with summary construction must force a retry;
    // the committed message/event may never omit that completed node.
    let mut fenced = test_run(); fenced.run_id = "terminal-node-fence".into();
    let mut node = test_node(); node.run_id = fenced.run_id.clone(); node.status = StateMachineNodeStatus::Completed;
    store.create_run(fenced.clone(), vec![node]).await.unwrap();
    let mut stale = command(&fenced, 100, StateMachineRunStatus::Failed);
    assert!(store.commit_terminal(stale.clone()).await.is_err());
    assert_eq!(store.get_run(&fenced.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    stale.result.completed_node_ids = store.completed_node_ids(&fenced.run_id).await.unwrap();
    stale.admission.as_mut().unwrap().message.content["text"] = json!(stale.result.text().unwrap());
    stale.event.as_mut().unwrap().event.data.insert("result".into(), serde_json::to_value(&stale.result).unwrap());
    assert!(store.commit_terminal(stale).await.unwrap());
    for (table, capacity) in [("bcs_messages", 100), ("bcs_events", 100), ("bcs_message_deliveries", 1)] {
        let mut run = test_run(); run.run_id = format!("rollback-{table}");
        store.create_run(run.clone(), vec![]).await.unwrap();
        let c = command(&run, capacity, StateMachineRunStatus::Failed);
        db.execute(DbStatement::new(format!("CREATE TRIGGER reject_terminal BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT, 'injected'); END"))).await.unwrap();
        assert!(store.commit_terminal(c.clone()).await.is_err());
        assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
        assert!(store.get_terminal_result(&run.run_id).await.unwrap().is_none());
        assert!(messages.get_message_by_id(&run.session_id, &c.result.message_id()).await.unwrap().is_none());
        assert!(messages.lookup(DeliveryLookup::Message(c.result.message_id())).await.unwrap().is_empty());
        assert!(events.get_event(&c.event.as_ref().unwrap().event.event_id, "test").await.unwrap().is_none());
        db.execute(DbStatement::new("DROP TRIGGER reject_terminal")).await.unwrap();
        assert!(store.commit_terminal(c).await.unwrap());
        if capacity == 1 { assert_eq!(messages.waiting_capacity(120, 32).await.unwrap().len(), 1); }
    }
}

#[tokio::test]
async fn sqlite_terminal_replay_preserves_the_original_send_after_lost_commit_ack() {
    // Install only for commit_terminal. The sequence read must succeed, and
    // the caller must see an error only after SQLite commits the writes.
    struct LostCommitAck(Arc<LocalSqliteDbPlugin>);
    #[async_trait]
    impl DbPlugin for LostCommitAck {
        async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
            self.0.query(statement).await
        }
        async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
            self.0.execute(statement).await
        }
        async fn transaction(&self, steps: Vec<DbTransactionStep>) -> DbResult<Vec<DbTransactionStepResult>> {
            let writes = steps.iter().any(|step| !matches!(step, DbTransactionStep::Query(_)));
            let result = self.0.transaction(steps).await?;
            if writes { return Err(DbError::Backend("lost terminal commit acknowledgement".into())); }
            Ok(result)
        }
        async fn health_check(&self) -> DbResult<DbHealth> {
            self.0.health_check().await
        }
    }

    let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos();
    let dir = std::env::temp_dir().join(format!("bcs-terminal-replay-{}-{stamp}", std::process::id()));
    std::fs::create_dir(&dir).unwrap();
    let path = dir.join("terminal.sqlite");
    let run = test_run();
    let cmd = command(&run, 1, StateMachineRunStatus::Failed);
    let receipt = async |db: Arc<LocalSqliteDbPlugin>| {
        let store = MySqlCollaborationStore::sqlite(db.clone(), "test".into());
        let messages = MySqlMessageStore::sqlite(db.clone(), "test".into());
        let result = store.get_terminal_result(&run.run_id).await.unwrap().unwrap();
        assert_eq!(result, cmd.result);
        let checkpoints = db.query(DbStatement::with_params(
            "SELECT operation_key FROM bcs_collaboration_delivery_checkpoints WHERE env = 'test' AND aggregate_id = ? AND operation_kind = 'terminal_result' LIMIT 2",
            vec![run.run_id.as_str().into()],
        )).await.unwrap();
        assert_eq!(checkpoints.len(), 1);
        assert_eq!(bcs_db_api::db_get_column::<String>(&checkpoints[0], "operation_key").unwrap(),
            format!("smrun:{}:terminal-result", run.run_id));
        assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, result.status);
        let msg = messages.get_message_by_id(&run.session_id, &result.message_id()).await.unwrap().unwrap();
        assert_eq!(msg.message_id, format!("run-result:{}", run.run_id));
        assert_eq!(msg.run_id, run.run_id);
        assert_eq!(msg.client_msg_id.as_ref(), Some(&msg.message_id));
        assert_eq!(msg.content["text"], result.text().unwrap());
        assert_eq!(msg.owner_bot_id, run.created_by);
        assert_eq!(msg.audience, Some(MessageAudience::directed(run.created_by.iter()).unwrap()));
        assert_eq!(messages.get_current_seq(&run.session_id).await.unwrap(), msg.session_seq);
        let rows = messages.lookup(DeliveryLookup::Message(msg.message_id.clone())).await.unwrap();
        let [send] = rows.as_slice() else { panic!("expected exactly one terminal Send") };
        assert_eq!(send.source_message_id, msg.message_id);
        assert_eq!(send.flow_kind, DeliveryFlowKind::System);
        assert_eq!(send.session_id, run.session_id);
        let logical_run = send.run_id.as_deref().unwrap();
        assert!(!logical_run.is_empty());
        assert_ne!(logical_run, run.run_id);
        assert_eq!(send.idempotency_key, send.run_id);
        assert_eq!(send.attempt_no, 0);
        assert!(send.request_id.is_none());
        assert_eq!(send.state.kind, DeliveryType::Send);
        assert_eq!(send.state.status, MessageDeliveryStatus::Queued);
        assert_eq!(send.source_session_seq, msg.session_seq);
        assert_eq!(Some(&send.target_bot_id), run.created_by.as_ref());
        let events = db.query(DbStatement::new("SELECT event_id FROM bcs_events WHERE env = 'test' LIMIT 2")).await.unwrap();
        assert_eq!(events.len(), 1);
        let event_id = &cmd.event.as_ref().unwrap().event.event_id;
        let event = DbEventStore::sqlite(db).get_event(event_id, "test").await.unwrap().unwrap();
        (msg.session_seq, serde_json::to_value(send).unwrap(), event.envelope)
    };
    let original = {
        let db = Arc::new(LocalSqliteDbPlugin::new_file(&path).unwrap());
        bootstrap_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
        db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (env, group_id, session_id, session_kind, status, participants) VALUES ('test','group-1','group-1:abcdef12','chat','running','[]')")).await.unwrap();
        MySqlCollaborationStore::sqlite(db.clone(), "test".into()).create_run(run.clone(), vec![]).await.unwrap();
        let store = MySqlCollaborationStore::sqlite(Arc::new(LostCommitAck(db.clone())), "test".into());
        assert!(store.commit_terminal(cmd.clone()).await.is_err());
        receipt(db).await
    };
    {
        let db = Arc::new(LocalSqliteDbPlugin::new_file(&path).unwrap());
        let restarted = MySqlCollaborationStore::sqlite(db.clone(), "test".into());
        let mut replay = cmd.clone();
        replay.event.as_mut().unwrap().event.event_id = "retry-with-same-producer-key".into();
        assert!(!restarted.commit_terminal(replay).await.unwrap());
        assert_eq!(receipt(db).await, original);
    }
    std::fs::remove_dir_all(dir).unwrap();
}

#[tokio::test]
async fn memory_event_failure_rolls_back_run_and_message_and_invalid_target_is_rejected() {
    let messages = Arc::new(MemoryMessageRepo::new().with_environment("test".into()));
    let store = MemoryCollaborationStore::new().with_message_store(messages.clone());
    let run = test_run(); store.create_run(run.clone(), vec![]).await.unwrap();
    messages.admit(ordinary("blocked-event", 1)).await.unwrap();
    let waiting = command(&run, 1, StateMachineRunStatus::Failed);
    assert!(store.commit_terminal(waiting).await.is_err());
    assert!(messages.waiting_capacity(120, 32).await.unwrap().is_empty());
    assert!(store.get_terminal_result(&run.run_id).await.unwrap().is_none());
    let c = command(&run, 10, StateMachineRunStatus::Failed);
    assert!(store.commit_terminal(c.clone()).await.is_err()); // No event journal configured.
    assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    assert!(messages.get_message_by_id(&run.session_id, &c.result.message_id()).await.unwrap().is_none());
    let mut invalid = c; invalid.admission.as_mut().unwrap().targets[0].target_bot_id = "worker".into();
    assert!(store.commit_terminal(invalid).await.is_err());
    let mut leaked = command(&run, 10, StateMachineRunStatus::Failed);
    leaked.event.as_mut().unwrap().event.data.insert("error".into(), json!("SECRET_WORD"));
    assert!(store.commit_terminal(leaked).await.is_err());
    assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
}

#[tokio::test]
#[ignore = "requires BCS_TEST_MYSQL_URL pointing to a disposable migrated database"]
async fn real_mysql_terminal_transaction_and_rollback() {
    use bcs_config_api::{MysqlDbConfig, StatementProtocol};
    use bcs_config_api::mysql::MysqlConnectionConfig;
    use bcs_db_mysql::{MysqlDbManager, MysqlDbPlugin};
    let url = std::env::var("BCS_TEST_MYSQL_URL").expect("test database URL");
    let options = mysql_async::Opts::from_url(&url).unwrap();
    let config = MysqlDbConfig::new().with_database(options.db_name().unwrap()).with_connection(MysqlConnectionConfig {
        connection_type: "direct".into(), host: Some(options.ip_or_hostname().into()), port: Some(options.tcp_port()),
        user: options.user().map(str::to_owned), password: options.pass().map(str::to_owned), extra: BTreeMap::new(),
    }).with_statement_protocol(StatementProtocol::Prepared);
    let manager = MysqlDbManager::new(config).await.unwrap();
    let db = Arc::new(MysqlDbPlugin::new(manager.clone(), "bcs"));
    db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (env, group_id, session_id, session_kind, status, activation_count, participants) VALUES ('test','group-1','group-1:abcdef12','chat','running',1,'[]'), ('test','group-1','group-1:12345678','chat','running',1,'[]')")).await.unwrap();
    let messages = Arc::new(MySqlMessageStore::new(db.clone(), "test".into()));
    let store = MySqlCollaborationStore::new(db.clone(), "test".into()).with_message_store(messages.clone());
    let events = DbEventStore::mysql(db.clone());
    competing_instances(&store, &messages, &MySqlMessageStore::new(db.clone(), "test".into())).await;
    contract(&store, messages.as_ref(), messages.as_ref(), &events).await;
    let mut fenced = test_run(); fenced.run_id = "mysql-terminal-node-fence".into();
    let mut node = test_node(); node.run_id = fenced.run_id.clone(); node.status = StateMachineNodeStatus::Completed;
    store.create_run(fenced.clone(), vec![node]).await.unwrap();
    let mut stale = command(&fenced, 100, StateMachineRunStatus::Failed);
    assert!(store.commit_terminal(stale.clone()).await.is_err());
    stale.result.completed_node_ids = store.completed_node_ids(&fenced.run_id).await.unwrap();
    stale.admission.as_mut().unwrap().message.content["text"] = json!(stale.result.text().unwrap());
    stale.event.as_mut().unwrap().event.data.insert("result".into(), serde_json::to_value(&stale.result).unwrap());
    assert!(store.commit_terminal(stale).await.unwrap());
    for (table, field, capacity) in [("bcs_messages", "message_id", 100), ("bcs_events", "event_id", 100),
        ("bcs_message_deliveries", "source_message_id", 1)] {
        let mut run = test_run(); run.run_id = format!("rollback-{table}");
        store.create_run(run.clone(), vec![]).await.unwrap();
        let c = command(&run, capacity, StateMachineRunStatus::Failed);
        db.execute(DbStatement::new(format!("ALTER TABLE {table} ADD CONSTRAINT reject_terminal CHECK ({field} NOT LIKE '%rollback-{table}%')"))).await.unwrap();
        assert!(store.commit_terminal(c.clone()).await.is_err());
        assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
        assert!(store.get_terminal_result(&run.run_id).await.unwrap().is_none());
        assert!(messages.get_message_by_id(&run.session_id, &c.result.message_id()).await.unwrap().is_none());
        assert!(messages.lookup(DeliveryLookup::Message(c.result.message_id())).await.unwrap().is_empty());
        assert!(events.get_event(&c.event.as_ref().unwrap().event.event_id, "test").await.unwrap().is_none());
        db.execute(DbStatement::new(format!("ALTER TABLE {table} DROP CHECK reject_terminal"))).await.unwrap();
        assert!(store.commit_terminal(c).await.unwrap());
        if capacity == 1 { assert_eq!(messages.waiting_capacity(120, 32).await.unwrap().len(), 1); }
    }
    let mut run = test_run(); run.run_id = "mysql-disconnected-worker".into();
    let mut node = test_node(); node.run_id = run.run_id.clone();
    store.create_run(run, vec![node.clone()]).await.unwrap();
    assert!(store.disconnected_bot_nodes("bot_sm_e2e_driver", 999, None, 64).await.unwrap().is_empty());
    let candidates = store.disconnected_bot_nodes("bot_sm_e2e_driver", 1001, None, 64).await.unwrap();
    assert_eq!(candidates.len(), 1);
    let mut stale = candidates[0].clone(); stale.delivery_request_id = Some("old".into());
    assert!(!store.fail_disconnected_bot_node(&stale, 1001).await.unwrap());
    assert!(store.fail_disconnected_bot_node(&candidates[0], 1001).await.unwrap());
    assert!(!store.fail_disconnected_bot_node(&candidates[0], 1001).await.unwrap());
    assert_eq!(store.get_node_attempt_failure(&node.run_id, &node.node_id, node.attempt).await.unwrap().unwrap().reason_category, Some(bcs_service_api::port::repo::StateMachineRunReason::NodeFailed));
    manager.close().await;
}
