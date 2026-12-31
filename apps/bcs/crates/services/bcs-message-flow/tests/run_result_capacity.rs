//! Exercise the same private receipt across capacity, storage and transport boundaries.
use std::sync::{Arc, atomic::{AtomicUsize, Ordering}};
use std::time::Duration;
use bcs_config_api::message_delivery::DeliveryPolicyRecord;
use bcs_db_api::{DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement,
    DbTransactionStep, DbTransactionStepResult};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_domain::message_delivery::{MessageDeliveryStatus as Status, PersistedMessageDelivery as Row};
use bcs_message_flow::{BcsMessageFlow, MemoryBotRunContextStore, delivery_policy::LiveDeliveryPolicy,
    delivery_runtime::{DeliveryRuntime, DeliveryRuntimeConfig}, managed_delivery::ManagedMessageDelivery,
    queued_group::QueuedGroupPreparation};
use bcs_message_store::MySqlMessageStore;
use bcs_service_api::{DeliveryTransitionCommand, GroupCoreService, ManagedMessageDeliveryService,
    MessageFlowService, SessionStatus, StateMachineResultPublishCommand, StateMachineRunStatus};
use bcs_service_api::core::message_delivery::DeliveryLifecycleEvent as Event;
use bcs_service_api::port::repo::{MessageRepoPort, StateMachineRunReason, StateMachineRunResultV1};
use bcs_service_api::port::repo::message_delivery::{DeliveryLookup, MessageDeliveryRepoPort};

#[path = "../../../bootstrap/bcs/src/migrations.rs"]
#[allow(dead_code)]
mod migrations;
#[path = "support/session.rs"]
mod sessions;
#[path = "../../../test-support/message_flow_contract_support.rs"]
mod support;

const SESSION: &str = "group-1:result";
const CREATOR: &str = "bot-driver";
const WAIT: Duration = Duration::from_secs(10);

struct Database(std::path::PathBuf);

impl Drop for Database {
    fn drop(&mut self) { std::fs::remove_dir_all(&self.0).unwrap(); }
}

struct FaultDb {
    db: LocalSqliteDbPlugin,
    canonical_reads: AtomicUsize,
    promotions: AtomicUsize,
    // 1 fails inside promotion, 2 loses its acknowledgement, 3 fails the
    // canonical message read used for both authorization and payload.
    fault: AtomicUsize,
}

#[async_trait::async_trait]
impl DbPlugin for FaultDb {
    async fn query(&self, s: DbStatement) -> DbResult<Vec<DbRow>> {
        if s.sql().contains("FROM bcs_messages WHERE env = ? AND session_id = ? AND message_id = ?") {
            self.canonical_reads.fetch_add(1, Ordering::SeqCst);
            if self.fault.compare_exchange(3, 0, Ordering::SeqCst, Ordering::SeqCst).is_ok() {
                return Err(DbError::Backend("temporary canonical read failure".into()));
            }
        }
        self.db.query(s).await
    }
    async fn execute(&self, s: DbStatement) -> DbResult<DbExecuteResult> { self.db.execute(s).await }
    async fn health_check(&self) -> DbResult<DbHealth> { self.db.health_check().await }
    async fn transaction(&self, mut steps: Vec<DbTransactionStep>) -> DbResult<Vec<DbTransactionStepResult>> {
        let promotion = steps.iter().any(|s| matches!(s, DbTransactionStep::Execute(q)
            if q.sql().contains("SET status='queued'")));
        if promotion { self.promotions.fetch_add(1, Ordering::SeqCst); }
        let fault = if promotion { self.fault.swap(0, Ordering::SeqCst) } else { 0 };
        if fault == 1 {
            steps.push(DbTransactionStep::Execute(DbStatement::new("INSERT INTO missing_capacity_table VALUES (1)")));
        }
        let result = self.db.transaction(steps).await?;
        if fault == 2 { return Err(DbError::Backend("promotion acknowledgement lost".into())); }
        Ok(result)
    }
}

fn summary() -> StateMachineRunResultV1 {
    StateMachineRunResultV1 {
        schema_version: 1, run_id: "failed-vote".into(), workflow_name: "vote".into(),
        status: StateMachineRunStatus::Failed, failed_node_id: Some("tally".into()),
        attempt: Some(1), reason_category: Some(StateMachineRunReason::NodeFailed),
        completed_node_ids: vec![],
    }
}

struct Fixture {
    support: support::FlowTestSupport,
    db: Arc<FaultDb>,
    repo: Arc<MySqlMessageStore>,
    flow: Arc<BcsMessageFlow>,
    service: Arc<ManagedMessageDelivery>,
    policy: Arc<LiveDeliveryPolicy>,
}

impl Fixture {
    async fn open(path: &Database, scope: &str) -> Self {
        let file = path.0.join("capacity.sqlite");
        let fresh = !file.exists();
        let db = Arc::new(FaultDb {
            db: LocalSqliteDbPlugin::new_file(file).unwrap(), fault: AtomicUsize::new(0),
            canonical_reads: AtomicUsize::new(0), promotions: AtomicUsize::new(0),
        });
        let repo = Arc::new(MySqlMessageStore::sqlite(db.clone(), "test".into()));
        if fresh {
            migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
            db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants)
                VALUES ('group-1:result', 'group-1', 'test', '[]'), ('other', 'group-1', 'test', '[]')")).await.unwrap();
            let mut policy = DeliveryPolicyRecord { version: 1, updated_by: "human_operator".into(), ..Default::default() };
            policy.policy.defaults.max_queued = 1;
            policy.policy.defaults.min_send_interval_ms = 0;
            repo.replace_policy(0, policy).await.unwrap();
        }
        let policy = Arc::new(LiveDeliveryPolicy::new(repo.clone(), repo.load_policy().await.unwrap()));
        let service = Arc::new(ManagedMessageDelivery::new(repo.clone()).with_policy(policy.clone()));
        let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
        support.registry.set_protocol_version(CREATOR, 3).await;
        let mut group = support.group.get("group-1").await.unwrap();
        if scope == "stale" {
            support.group.close_on_master("group-1").await;
            assert_eq!(support.group.get("group-1").await.unwrap().status, bcs_domain::GroupStatus::Active);
        }
        if scope == "closed" {
            group.status = bcs_domain::GroupStatus::Closed;
            support.group.upsert(group.clone()).await.unwrap();
        }
        let mut session = sessions::test_session(SESSION, "group-1", group.participants);
        if scope == "removed" { session.participants.retain(|p| p.bot_uuid != CREATOR); }
        if scope == "ended" { session.status = SessionStatus::Completed; }
        let mut sessions = sessions::StaticSessionManagement::new(session);
        if scope == "unavailable" { sessions = sessions.with_get_failure(); }
        let mut flow = BcsMessageFlow::new(support.group.clone(), support.routing.clone(), support.registry.clone(),
            support.bot_delivery.clone(), support.frontend_delivery.clone())
            .with_message_repo(repo.clone()).with_managed_deliveries(service.clone())
            .with_bot_run_context(Arc::new(MemoryBotRunContextStore::default()))
            .with_session_management(Arc::new(sessions));
        flow.delivery_policy = Some(policy.clone());
        Self { support, db, repo, flow: Arc::new(flow), service, policy }
    }

    fn preparation(&self) -> QueuedGroupPreparation {
        QueuedGroupPreparation { flow: Arc::downgrade(&self.flow), deliveries: self.service.clone() }
    }

    async fn receipt(&self) -> Row {
        let rows = self.repo.lookup(DeliveryLookup::Message(summary().message_id())).await.unwrap();
        assert_eq!(rows.len(), 1);
        rows.into_iter().next().unwrap()
    }

    async fn transition(&self, row: &Row, event: Event) -> Result<Row, bcs_service_api::ManagedDeliveryError> {
        self.service.transition(DeliveryTransitionCommand {
            delivery_id: row.delivery_id.clone(), expected_state_version: row.state.state_version,
            event, now_ms: chrono::Utc::now().timestamp_millis(), request_id: None, actor_id: None,
            reply: None, transport_context_json: None, deadline_at_ms: None,
        }).await
    }

    async fn scan(&self) -> Result<Option<usize>, bcs_service_api::ManagedDeliveryError> {
        self.service.recover_capacity_page(&self.preparation(), WAIT).await
    }
}

async fn full() -> (Database, Row, Row) {
    let path = Database(std::env::temp_dir().join(format!("capacity-{}", uuid::Uuid::new_v4())));
    std::fs::create_dir(&path.0).unwrap();
    let f = Fixture::open(&path, "valid").await;
    let result = summary();
    let command = f.flow.prepare_state_machine_run_result(StateMachineResultPublishCommand {
        run_id: result.run_id.clone(), group_id: "group-1".into(), session_id: SESSION.into(),
        sender_bot_id: CREATOR.into(), content: result.text().unwrap(), created_at_ms: bcs_protocol::now_ms(),
    }).await.unwrap().unwrap();
    let mut ordinary = command.clone();
    ordinary.message_id = "occupant".into();
    ordinary.message.client_msg_id = Some("occupant".into());
    ordinary.message.run_id.clear();
    ordinary.message.session_id = "other".into();
    ordinary.message.content = serde_json::json!({"text":"occupant"});
    ordinary.targets[0].semantic_projection_json = serde_json::json!({"version":1});
    let slot = f.repo.admit(ordinary).await.unwrap().deliveries.remove(0);
    assert_eq!(slot.state.status, Status::Queued);
    f.repo.compose_run_result_transaction(Some(command), vec![], vec![]).await.unwrap();
    let waiting = f.receipt().await;
    assert_eq!(waiting.state.status, Status::WaitingCapacity);
    assert!(f.transition(&waiting, Event::CapacityAvailable).await.is_err());
    assert!(f.transition(&waiting, Event::StartSend).await.is_err());
    assert_eq!(f.scan().await.unwrap(), Some(1));
    let held = f.receipt().await;
    assert!(held.available_at_ms > held.updated_at_ms);
    assert_eq!(held.attempt_no, 0);
    assert_eq!(held.state.status, Status::WaitingCapacity);
    assert!(f.support.bot_delivery.frames().await.is_empty());
    (path, slot, held)
}

#[tokio::test]
async fn capacity_release_reopens_same_file_and_reconciles_both_commit_outcomes() {
    let (path, slot, held) = full().await;
    let f = Fixture::open(&path, "valid").await;
    f.transition(&slot, Event::CancelRequested).await.unwrap();
    let original = f.receipt().await;
    f.db.fault.store(1, Ordering::SeqCst);
    assert!(f.scan().await.is_err());
    assert_eq!(f.db.fault.load(Ordering::SeqCst), 0);
    assert_eq!(serde_json::json!(f.receipt().await), serde_json::json!(original));
    f.db.fault.store(2, Ordering::SeqCst);
    f.scan().await.unwrap();
    assert_eq!(f.db.fault.load(Ordering::SeqCst), 0);
    let queued = f.receipt().await;
    assert_eq!(queued.state.status, Status::Queued);
    assert_eq!(queued.attempt_no, 0);
    assert_eq!(queued.run_id, held.run_id);
    assert_eq!(queued.delivery_id, held.delivery_id);
    assert_eq!(queued.source_session_seq, held.source_session_seq);
    assert_eq!(f.repo.get_current_seq(SESSION).await.unwrap(), held.source_session_seq);
    drop(f);

    let f = Fixture::open(&path, "valid").await;
    let runtime = DeliveryRuntime {
        policy: Some(f.policy.clone()), service: f.service.clone(),
        preparation: Arc::new(f.preparation()), transport: f.support.bot_delivery.clone(),
        config: DeliveryRuntimeConfig {
            max_safe_retries: 1, pause_dispatch: false, bots: Default::default(),
            tick: Duration::from_millis(10), expiry_tick: Duration::from_millis(50),
            io_timeout: WAIT, run_timeout: WAIT, cancel_timeout: WAIT,
            startup_recovery_grace: WAIT, max_tasks: 2, max_abort_tasks: 1,
        },
    };
    // The first preparation after restart fails to load the source.
    // No transport attempt is permitted until the next preparation.
    f.db.fault.store(3, Ordering::SeqCst);
    let (stop, rx) = tokio::sync::watch::channel(false);
    let worker = tokio::spawn(runtime.run(rx));
    tokio::time::timeout(WAIT, async {
        loop {
            let row = f.receipt().await;
            if row.last_error_code.as_deref() == Some("run_result_check_unavailable") {
                assert_eq!(row.state.status, Status::Queued);
                assert_eq!(row.attempt_no, 0);
                assert!(row.available_at_ms > row.updated_at_ms);
                break;
            }
            tokio::task::yield_now().await;
        }
        while f.receipt().await.submitted_at_ms.is_none() { tokio::task::yield_now().await; }
    }).await.unwrap();
    stop.send(true).unwrap();
    worker.await.unwrap().unwrap();
    assert_eq!(f.scan().await.unwrap(), Some(0));
    let uncertain = f.receipt().await;
    assert_eq!(uncertain.state.status, Status::Unknown);
    assert_eq!(uncertain.attempt_no, 1);
    assert_eq!(uncertain.delivery_id, held.delivery_id);
    let frames = f.support.bot_delivery.frames().await;
    assert_eq!(frames.len(), 1);
    let bcs_protocol::BcsFrame::Request(frame) = &frames[0] else { panic!("expected chat.send") };
    assert_eq!(frame.method, "chat.send");
    let context = &frame.params.as_ref().unwrap()["session_context"];
    assert_eq!(context["recipient"], CREATOR);
    assert_eq!(context["message"], summary().text().unwrap());
    // Two preparations, each reading the canonical source exactly once.
    // No fallible IM lookup after send-start for a text-only private result.
    assert_eq!(f.db.canonical_reads.load(Ordering::SeqCst), 2);
}

enum Probe {
    Allow,
    Stall,
    StallFirst,
    OnlyCreator,
    RetryDenyAllow,
}

struct CountChecks {
    calls: AtomicUsize,
    probe: Probe,
}

#[async_trait::async_trait]
impl bcs_service_api::ManagedDeliveryPreparationService for CountChecks {
    async fn authorize_capacity(&self, row: &Row) -> bcs_service_api::ServiceResult<bool> {
        let call = self.calls.fetch_add(1, Ordering::SeqCst);
        match self.probe {
            Probe::Stall => std::future::pending().await,
            Probe::StallFirst if call == 0 => std::future::pending().await,
            Probe::OnlyCreator if row.target_bot_id != CREATOR => std::future::pending().await,
            Probe::RetryDenyAllow if call == 0 => Err(bcs_service_api::ServiceError::InternalError("read unavailable".into())),
            Probe::RetryDenyAllow if call == 1 => Ok(false),
            _ => Ok(true),
        }
    }
    async fn is_available(&self, _: &str) -> bool { unreachable!() }
    async fn prepare(&self, _: &Row) -> bcs_service_api::ServiceResult<bcs_service_api::PreparedManagedDelivery> { unreachable!() }
    async fn before_send(&self, _: &Row, _: &bcs_service_api::BotDeliveryCommand) -> bcs_service_api::ServiceResult<()> { unreachable!() }
    async fn prepare_abort(&self, _: &Row) -> bcs_service_api::ServiceResult<bcs_service_api::BotAbortDeliveryCommand> { unreachable!() }
}

async fn page_with_one_free_slot() -> (Database, Fixture) {
    let path = Database(std::env::temp_dir().join(format!("capacity-{}", uuid::Uuid::new_v4())));
    std::fs::create_dir(&path.0).unwrap();
    let f = Fixture::open(&path, "valid").await;
    let mut policy = f.repo.load_policy().await.unwrap();
    policy.version += 1;
    policy.policy.defaults.max_queued = 32;
    f.repo.replace_policy(1, policy).await.unwrap();
    f.policy.refresh_for_takeover().await.unwrap();
    let mut holders = Vec::new();
    for i in 0..64 {
        let run_id = format!("attempt-{i}");
        let mut command = f.flow.prepare_state_machine_run_result(StateMachineResultPublishCommand {
            run_id: run_id.clone(), group_id: "group-1".into(), session_id: SESSION.into(),
            sender_bot_id: CREATOR.into(), content: run_id, created_at_ms: bcs_protocol::now_ms(),
        }).await.unwrap().unwrap();
        if i < 32 {
            holders.push(f.repo.admit(command).await.unwrap().deliveries.remove(0));
        } else {
            let lane = format!("lane-{i}");
            f.db.execute(DbStatement::with_params("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants)
                VALUES (?, 'group-1', 'test', '[]')", vec![lane.as_str().into()])).await.unwrap();
            command.message.session_id = lane;
            let mut results = f.repo.compose_run_result_transaction(Some(command), vec![], vec![]).await.unwrap();
            assert_eq!(results.remove(0).deliveries[0].state.status, Status::WaitingCapacity);
        }
    }
    f.transition(&holders[0], Event::CancelRequested).await.unwrap();
    (path, f)
}

#[tokio::test]
async fn capacity_scan_returns_one_failure_and_logs_each_other_failed_delivery() {
    let (_path, f) = page_with_one_free_slot().await;
    f.db.execute(DbStatement::new(
        "UPDATE bcs_message_deliveries SET target_bot_id='other-bot' WHERE session_id IN ('lane-32','lane-33')"
    )).await.unwrap();
    f.db.execute(DbStatement::new(
        "CREATE TRIGGER fail_promotion BEFORE UPDATE OF status ON bcs_message_deliveries
         WHEN OLD.status='waiting_capacity' AND NEW.status='queued'
         BEGIN SELECT RAISE(ABORT, 'promotion unavailable'); END"
    )).await.unwrap();
    let checks = CountChecks { calls: AtomicUsize::new(0), probe: Probe::Allow };
    let (result, events) = bcs_test_support::capture_request_logs(
        "capacity-failures", f.service.recover_capacity(&checks, WAIT),
    ).await;
    assert!(result.unwrap_err().to_string().contains("promotion unavailable"));
    assert_eq!(f.db.promotions.load(Ordering::SeqCst), 32);
    let mut waiting: std::collections::BTreeMap<_, _> = f.repo.waiting_capacity(
        chrono::Utc::now().timestamp_millis(), 32,
    ).await.unwrap().into_iter().map(|c| (c.delivery.delivery_id, c.delivery.target_bot_id)).collect();
    assert_eq!(waiting.len(), 32);
    for event in events.iter().filter(|e| e["fields"]["message"] == "additional RunResult capacity check failed") {
        assert_eq!(event["level"], "WARN");
        let fields = &event["fields"];
        assert!(fields["error"].as_str().unwrap().contains("promotion unavailable"));
        let bot = waiting.remove(fields["delivery_id"].as_str().unwrap()).unwrap();
        assert_eq!(fields["bot_id"], bot);
    }
    assert_eq!(waiting.len(), 1, "only the returned failure skips the warning");
}

#[tokio::test]
async fn stalled_authorization_only_backs_off_probed_heads_within_one_page_budget() {
    let (_path, f) = page_with_one_free_slot().await;
    let checks = CountChecks { calls: AtomicUsize::new(0), probe: Probe::Stall };
    assert_eq!(f.service.recover_capacity_page(&checks, Duration::from_millis(50)).await.unwrap(), Some(32));
    assert_eq!(checks.calls.load(Ordering::SeqCst), 1);
    let rows = f.repo.list_deliveries(None).await.unwrap();
    assert_eq!(rows.iter().filter(|r| r.state.status == Status::WaitingCapacity).count(), 32);
    assert_eq!(rows.iter().filter(|r| r.last_error_code.as_deref() == Some("run_result_check_unavailable")).count(), 1);
    let retried = rows.iter().find(|r| r.last_error_code.is_some()).unwrap();
    assert_eq!(f.repo.waiting_capacity(retried.updated_at_ms, 32).await.unwrap().len(), 31);
}

#[tokio::test]
async fn older_bot_is_probed_before_lexically_earlier_stalled_bots() {
    let (_path, f) = page_with_one_free_slot().await;
    let page = f.repo.waiting_capacity(chrono::Utc::now().timestamp_millis(), 32).await.unwrap();
    let first = &page[0].delivery.delivery_id;
    // Put four unresponsive targets behind the first due creator lane.
    for (i, candidate) in page.iter().skip(1).enumerate() {
        f.db.execute(DbStatement::with_params(
            "UPDATE bcs_message_deliveries SET target_bot_id=? WHERE delivery_id=?",
            vec![format!("a-{}", i % 4).into(), candidate.delivery.delivery_id.as_str().into()],
        )).await.unwrap();
    }
    let checks = CountChecks { calls: AtomicUsize::new(0), probe: Probe::OnlyCreator };
    f.service.recover_capacity(&checks, Duration::from_millis(100)).await.unwrap();
    assert_eq!(f.repo.get_delivery(first).await.unwrap().unwrap().state.status, Status::Queued);
    assert_eq!(f.db.promotions.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn independent_lane_can_promote_while_first_authorization_is_stalled() {
    let (_path, f) = page_with_one_free_slot().await;
    let mut policy = f.repo.load_policy().await.unwrap();
    policy.version += 1;
    policy.policy.defaults.max_queued += 1;
    f.repo.replace_policy(policy.version - 1, policy).await.unwrap();
    f.policy.refresh_for_takeover().await.unwrap();
    let checks = CountChecks { calls: AtomicUsize::new(0), probe: Probe::StallFirst };
    let second = f.repo.waiting_capacity(chrono::Utc::now().timestamp_millis(), 32).await.unwrap()[1].delivery.delivery_id.clone();
    let scan = f.service.recover_capacity(&checks, WAIT);
    tokio::pin!(scan);
    tokio::select! {
        _ = &mut scan => panic!("first authorization should still be blocked"),
        _ = async {
            while f.repo.get_delivery(&second).await.unwrap().unwrap().state.status != Status::Queued {
                tokio::task::yield_now().await;
            }
        } => {}
    }
    assert_eq!(checks.calls.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn one_free_slot_stops_authorizing_after_first_success_in_a_full_page() {
    let (_path, f) = page_with_one_free_slot().await;
    let checks = CountChecks { calls: AtomicUsize::new(0), probe: Probe::RetryDenyAllow };
    f.service.recover_capacity(&checks, WAIT).await.unwrap();
    assert_eq!(checks.calls.load(Ordering::SeqCst), 3);
    assert_eq!(f.db.promotions.load(Ordering::SeqCst), 1);
    let rows = f.repo.list_deliveries(None).await.unwrap();
    assert_eq!(rows.iter().filter(|r| r.state.status == Status::Queued).count(), 32);
    assert_eq!(rows.iter().filter(|r| r.state.status == Status::Failed).count(), 1);
    assert_eq!(rows.iter().filter(|r| r.state.status == Status::WaitingCapacity && r.available_at_ms > r.updated_at_ms).count(), 30);
    assert!(rows.iter().all(|r| r.attempt_no == 0));
}

#[tokio::test]
async fn capacity_scope_failure_backs_off_and_explicit_revocation_never_sends() {
    for scope in ["unavailable", "removed", "ended", "closed", "stale", "cancel"] {
        let (path, slot, held) = full().await;
        let f = Fixture::open(&path, scope).await;
        if scope == "cancel" { f.transition(&held, Event::CancelRequested).await.unwrap(); }
        f.transition(&slot, Event::CancelRequested).await.unwrap();
        f.scan().await.unwrap();
        let after = f.receipt().await;
        if scope == "unavailable" {
            assert_eq!(after.state.status, Status::WaitingCapacity);
            assert!(after.available_at_ms > after.updated_at_ms);
            assert_eq!(after.last_error_code.as_deref(), Some("run_result_check_unavailable"));
        } else {
            assert_eq!(after.state.status, if scope == "cancel" { Status::Cancelled } else { Status::Failed });
        }
        assert_eq!(after.attempt_no, 0);
        assert!(!after.state.may_have_been_sent);
        assert!(f.support.bot_delivery.frames().await.is_empty());
    }
}
