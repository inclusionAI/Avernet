//! Delivery of an already committed abnormal Run result. The collaboration
//! store tests cover the transaction that creates the canonical message.
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use bcs_config_api::message_delivery::{BotDeliveryMode, DeliveryPolicy, DeliveryPolicyRecord, SafeRetryConfig};
use bcs_db_api::{DbPlugin, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_domain::message_delivery::{DeliveryFlowKind, MessageDeliveryStatus as Status, PersistedMessageDelivery as Row};
use bcs_domain::{BotDeliveryTarget, DeliveryType, MessageAudience};
use bcs_message_flow::delivery_policy::LiveDeliveryPolicy;
use bcs_message_flow::delivery_runtime::{DeliveryRuntime, DeliveryRuntimeConfig};
use bcs_message_flow::managed_delivery::ManagedMessageDelivery;
use bcs_message_flow::queued_group::QueuedGroupPreparation;
use bcs_message_flow::{BcsMessageFlow, MemoryBotRunContextStore};
use bcs_message_store::MySqlMessageStore;
use bcs_protocol::BcsFrame;
use bcs_service_api::core::message_delivery::DeliveryLifecycleEvent as Event;
use bcs_service_api::port::repo::message_delivery::{DeliveryLookup, MessageDeliveryRepoPort};
use bcs_service_api::port::repo::{MessageRepoPort, StateMachineRunReason, StateMachineRunResultV1};
use bcs_service_api::{
    BotDeliveryCommand, BotDeliveryPort, BotDeliveryResult, BotEventCommand, ChatEventState,
    DeliveryTransitionCommand, GroupCoreService, ManagedMessageDeliveryService,
    MessageFlowService, ServiceError, ServiceResult, StateMachineResultPublishCommand, StateMachineRunStatus,
};
use serde_json::json;
use tokio::sync::{Notify, watch};
use tokio::time::timeout;

#[path = "../../../bootstrap/bcs/src/migrations.rs"]
#[allow(dead_code)]
mod migrations;
#[path = "support/session.rs"]
mod sessions;
#[path = "../../../test-support/message_flow_contract_support.rs"]
mod support;

const SESSION: &str = "group-1:result";
const CREATOR: &str = "bot-driver";
const RUN: &str = "failed-vote";
const ALIAS: &str = "engine-run";
const LIMIT: Duration = Duration::from_secs(10);

fn result() -> StateMachineRunResultV1 {
    StateMachineRunResultV1 {
        schema_version: 1, run_id: RUN.into(), workflow_name: "vote".into(),
        status: StateMachineRunStatus::Failed, failed_node_id: Some("tally".into()),
        attempt: Some(0), reason_category: Some(StateMachineRunReason::NodeFailed),
        completed_node_ids: vec!["vote".into()],
    }
}

#[derive(Clone, Copy, Debug)]
enum Response {
    Lost,
    Submitted,
    Timeout,
    NotSent { retryable: bool },
    Rejected,
}

struct Transport {
    response: Response,
    calls: Mutex<Vec<BotDeliveryCommand>>,
}

#[async_trait::async_trait]
impl BotDeliveryPort for Transport {
    async fn is_available(&self, _: &BotDeliveryTarget) -> bool { true }

    async fn connection_identity(&self, target: &BotDeliveryTarget) -> Option<String> {
        (target.bot_id() == CREATOR).then(|| "creator-connection".into())
    }

    async fn deliver(&self, _: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
        panic!("a queued WebSocket Send must use its pinned connection")
    }

    async fn deliver_on_connection(&self, cmd: BotDeliveryCommand, connection: &str) -> ServiceResult<BotDeliveryResult> {
        assert_eq!(connection, "creator-connection");
        let target_bot_id = cmd.target_bot_id().to_owned();
        // Record the actual attempt before simulating the adapter outcome.
        self.calls.lock().unwrap().push(cmd);
        match self.response {
            Response::Lost => Err(ServiceError::InternalError("response lost after send".into())),
            Response::Timeout => std::future::pending().await,
            Response::NotSent { retryable } => Err(ServiceError::DeliveryNotSent { code: "preflight", retryable }),
            Response::Submitted => Ok(BotDeliveryResult { target_bot_id, delivered: true, error: None }),
            Response::Rejected => Ok(BotDeliveryResult {
                target_bot_id, delivered: false, error: Some(ServiceError::BotNotConnected(CREATOR.into())),
            }),
        }
    }
}

impl Transport {
    fn assert_attempts(&self, row: &Row, count: usize) {
        let calls = self.calls.lock().unwrap();
        assert_eq!(calls.len(), count);
        assert_eq!(row.attempt_no as usize, count);
        let mut requests = std::collections::BTreeSet::new();
        for cmd in calls.iter() {
            assert_eq!(cmd.target_bot_id(), CREATOR);
            assert_eq!(Some(&cmd.run_id), row.run_id.as_ref());
            assert_ne!(cmd.run_id, RUN);
            let BcsFrame::Request(frame) = &cmd.frame else { panic!("expected request") };
            assert_eq!(frame.method, "chat.send");
            assert_ne!(frame.id, cmd.run_id);
            assert!(requests.insert(&frame.id), "safe retries must use fresh request IDs");
            let params = frame.params.as_ref().unwrap();
            assert_eq!(params["bcs_session_id"], SESSION);
            assert_eq!(params["session_context"]["recipient"], CREATOR);
            assert_eq!(params["session_context"]["message"], result().text().unwrap());
        }
        let BcsFrame::Request(last) = &calls.last().unwrap().frame else { unreachable!() };
        assert_eq!(row.request_id.as_ref(), Some(&last.id));
    }
}

struct Database(PathBuf);

impl Database {
    fn new() -> Self {
        let directory = std::env::temp_dir().join(format!("bcs-run-result-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&directory).unwrap();
        Self(directory)
    }
}

impl Drop for Database {
    fn drop(&mut self) {
        std::fs::remove_dir_all(&self.0).unwrap();
    }
}

// A reopened Unknown row might already have the expected state before the
// scheduler starts. Wait until recovery and a scheduling pass actually ran.
#[derive(Default)]
struct Tick(Notify);
impl bcs_service_api::application::message_delivery::DeliveryInstrumentation for Tick {
    fn operation(&self, name: &'static str, _: f64, _: usize, success: bool) {
        if name == "tick" && success { self.0.notify_one(); }
    }
    fn event(&self, _: &'static str, _: &Row) {}
}

struct Fixture {
    flow: Arc<BcsMessageFlow>,
    repo: Arc<MySqlMessageStore>,
    service: Arc<ManagedMessageDelivery>,
    runtime: DeliveryRuntime,
    transport: Arc<Transport>,
    tick: Arc<Tick>,
}

impl Fixture {
    async fn new(db: &Database, response: Response) -> Self {
        let transport = Arc::new(Transport { response, calls: Mutex::new(Vec::new()) });
        let fixture = Self::open(db, transport).await;
        let row = fixture.admit(result()).await;
        assert_eq!(row.state.status, Status::Queued);
        assert!(row.expire_at_ms.is_none());
        assert_eq!(row.attempt_no, 0);
        fixture
    }

    async fn admit(&self, summary: StateMachineRunResultV1) -> Row {
        let admission = self.flow.prepare_state_machine_run_result(StateMachineResultPublishCommand {
            run_id: summary.run_id.clone(), group_id: "group-1".into(), session_id: SESSION.into(),
            sender_bot_id: CREATOR.into(), content: summary.text().unwrap(),
            created_at_ms: bcs_protocol::now_ms(),
        }).await.unwrap().unwrap();
        // Use the terminal path so an immediately queued result has no
        // capacity deadline, even when Unknown has a configured TTL.
        let results = self.repo.compose_run_result_transaction(Some(admission), vec![], vec![]).await.unwrap();
        let [admitted] = results.as_slice() else { panic!("expected one RunResult admission") };
        assert!(!admitted.duplicate);
        assert_eq!(admitted.message.message_id, summary.message_id());
        let [send] = admitted.deliveries.as_slice() else { panic!("expected one Send") };
        send.clone()
    }

    async fn open(directory: &Database, transport: Arc<Transport>) -> Self {
        let path = directory.0.join("messages.sqlite");
        let fresh = !path.exists();
        let db = Arc::new(LocalSqliteDbPlugin::new_file(path).unwrap());
        if fresh {
            migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
            db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants)
                VALUES ('group-1:result', 'group-1', 'test', '[]')")).await.unwrap();
        }
        let repo = Arc::new(MySqlMessageStore::sqlite(db, "test".into()));
        if fresh {
            let mut policy = DeliveryPolicy::default();
            policy.flow_enabled.group = true;
            policy.flow_enabled.system = true;
            policy.defaults.mode = BotDeliveryMode::Enforce;
            policy.defaults.min_send_interval_ms = 0;
            policy.safe_retry = Some(SafeRetryConfig { max_retries: 1, backoff_ms: 10 });
            if matches!(transport.response, Response::Timeout) { policy.queue_ttl_ms = Some(100); }
            repo.replace_policy(0, DeliveryPolicyRecord {
                version: 1, policy, updated_by: "human_operator".into(),
                updated_at_ms: chrono::Utc::now().timestamp_millis(),
            }).await.unwrap();
        }
        let policy = LiveDeliveryPolicy::load_compatible(repo.as_ref()).await.unwrap();
        assert_eq!(policy.policy.safe_retry.as_ref().unwrap().max_retries, 1);
        let live = Arc::new(LiveDeliveryPolicy::new(repo.clone(), policy));
        let tick = Arc::new(Tick::default());
        let service = Arc::new(ManagedMessageDelivery::new(repo.clone())
            .with_policy(live.clone()).with_instrumentation(tick.clone()));
        let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
        support.registry.set_protocol_version(CREATOR, 3).await;
        let group = support.group.get("group-1").await.unwrap();
        let mut flow = BcsMessageFlow::new(support.group, support.routing, support.registry,
            transport.clone(), support.frontend_delivery)
            .with_message_repo(repo.clone()).with_managed_deliveries(service.clone())
            .with_bot_run_context(Arc::new(MemoryBotRunContextStore::default()))
            .with_session_management(Arc::new(sessions::StaticSessionManagement::new(
                sessions::test_session(SESSION, "group-1", group.participants))));
        flow.delivery_policy = Some(live.clone());
        let flow = Arc::new(flow);
        flow.retain_terminal_events();
        let runtime = DeliveryRuntime {
            policy: Some(live), service: service.clone(), transport: transport.clone(),
            preparation: Arc::new(QueuedGroupPreparation { flow: Arc::downgrade(&flow), deliveries: service.clone() }),
            config: DeliveryRuntimeConfig {
                max_safe_retries: 1, pause_dispatch: false, bots: Default::default(),
                tick: Duration::from_millis(5), expiry_tick: Duration::from_millis(10),
                io_timeout: Duration::from_secs(1), run_timeout: Duration::from_secs(60),
                cancel_timeout: Duration::from_secs(1), startup_recovery_grace: Duration::ZERO,
                max_tasks: 2, max_abort_tasks: 1,
            },
        };
        Self { flow, repo, service, runtime, transport, tick }
    }

    async fn row(&self) -> Row {
        let rows = self.service.lookup(DeliveryLookup::Message(result().message_id())).await.unwrap();
        let [row] = rows.as_slice() else { panic!("expected one result Send, got {}", rows.len()) };
        assert_eq!(row.flow_kind, DeliveryFlowKind::System);
        assert_eq!(row.state.kind, DeliveryType::Send);
        assert_eq!(row.target_bot_id, CREATOR);
        assert_eq!(row.semantic_projection_json["state_machine_run_result"], RUN);
        assert_eq!(row.source_message_id, result().message_id());
        row.clone()
    }

    async fn assert_source(&self, row: &Row) {
        let message = self.repo.get_message_by_id(SESSION, &row.source_message_id).await.unwrap().unwrap();
        assert_eq!(message.client_msg_id.as_ref(), Some(&message.message_id));
        assert_eq!(message.owner_bot_id.as_deref(), Some(CREATOR));
        assert_eq!(message.audience, Some(MessageAudience::directed([CREATOR]).unwrap()));
        assert_eq!(message.content["text"], result().text().unwrap());
        assert_eq!(message.run_id, RUN);
        assert_eq!(row.source_session_seq, message.session_seq);
        assert_eq!(self.repo.get_current_seq(SESSION).await.unwrap(), message.session_seq);
        assert_eq!(self.service.snapshot(Some(SESSION)).await.unwrap().len(), 1);
    }

    async fn assert_unchanged(&self, before: &Row) {
        assert_eq!(json!(self.row().await), json!(before));
    }

    async fn dispatch(&self, ready: impl Fn(&Row) -> bool) -> Row {
        let original = self.row().await;
        let mut changes = self.service.subscribe();
        let (_stop, shutdown) = watch::channel(false);
        let task = tokio::spawn(self.runtime.clone().run(shutdown));
        let row = timeout(LIMIT, async {
            loop {
                let rows = changes.recv().await.unwrap();
                if let Some(row) = rows.into_iter().find(&ready) { break row; }
            }
        }).await.expect("runtime did not persist the expected transport outcome");
        // Abrupt exit: a graceful shutdown would run recover() itself, hiding
        // whether a fresh process can recover an unacknowledged submission.
        task.abort();
        assert!(task.await.unwrap_err().is_cancelled());
        assert_eq!(row.delivery_id, original.delivery_id);
        assert_eq!(row.run_id, original.run_id);
        assert_eq!(row.source_session_seq, original.source_session_seq);
        self.assert_unchanged(&row).await;
        self.assert_source(&row).await;
        row
    }

    async fn restart(self, db: &Database, before: &Row) -> Self {
        let transport = self.transport.clone();
        drop(self);
        let reopened = Self::open(db, transport).await;
        reopened.assert_unchanged(before).await;
        let (stop, shutdown) = watch::channel(false);
        let task = tokio::spawn(reopened.runtime.clone().run(shutdown));
        timeout(LIMIT, reopened.tick.0.notified()).await.expect("no post-recovery scheduler tick");
        let after = reopened.row().await;
        // Verify startup recovery before graceful shutdown gets a second
        // opportunity to reconcile Dispatching or Cancelling records.
        let expected = match before.state.status {
            Status::Dispatching | Status::Unknown => Status::Unknown,
            Status::Cancelling => Status::CancelUnknown,
            other => panic!("unexpected pre-restart state {other:?}"),
        };
        assert_eq!(after.state.status, expected);
        stop.send(true).unwrap();
        timeout(LIMIT, task).await.unwrap().unwrap().unwrap();
        reopened.assert_unchanged(&after).await;
        assert_eq!(after.delivery_id, before.delivery_id);
        assert_eq!(after.run_id, before.run_id);
        assert_eq!(after.request_id, before.request_id);
        assert_eq!(after.source_session_seq, before.source_session_seq);
        assert_eq!(after.submitted_at_ms, before.submitted_at_ms);
        assert_eq!(after.accepted_at_ms, before.accepted_at_ms);
        reopened.assert_source(&after).await;
        reopened.transport.assert_attempts(&after, 1);
        reopened
    }

    async fn callback(&self, identity: &str, state: ChatEventState) {
        let event = BotEventCommand {
            bot_id: CREATOR.into(), run_id: identity.into(), group_id: "group-1".into(),
            bcs_session_id: Some(SESSION.into()), state, event_type: "chat".into(),
            event_payload: json!({"message":{"role":"assistant","content":[{"type":"text","text":"received"}]}}),
        };
        timeout(LIMIT, self.flow.handle_bot_event(event)).await.unwrap().unwrap();
    }
}

#[tokio::test]
async fn lost_response_survives_restart_and_only_matching_ack_advances_the_original_send() {
    let db = Database::new();
    let f = Fixture::new(&db, Response::Lost).await;
    let unknown = f.dispatch(|row| row.state.status == Status::Unknown).await;
    assert!(unknown.state.may_have_been_sent);
    assert!(unknown.accepted_at_ms.is_none() && unknown.submitted_at_ms.is_none());
    let f = f.restart(&db, &unknown).await;
    f.assert_unchanged(&unknown).await;

    let request = unknown.request_id.as_deref().unwrap();
    assert!(f.flow.record_delivery_acceptance(request, "bot-observer", Some(ALIAS)).await.is_err());
    f.flow.record_delivery_acceptance("unknown-request", CREATOR, Some(ALIAS)).await.unwrap();
    f.assert_unchanged(&unknown).await;
    f.flow.record_delivery_acceptance(request, CREATOR, Some(ALIAS)).await.unwrap();
    let accepted = f.row().await;
    assert_eq!(accepted.state.status, Status::Running);
    assert!(accepted.accepted_at_ms.is_some());
    assert_eq!(accepted.state.state_version, unknown.state.state_version + 1);
    assert_eq!(accepted.delivery_id, unknown.delivery_id);
    assert_eq!(accepted.run_id, unknown.run_id);
    assert_eq!(accepted.transport_context_json.as_ref().unwrap()["downstream_run_id"], ALIAS);
    f.flow.record_delivery_acceptance(request, CREATOR, Some(ALIAS)).await.unwrap();
    assert!(f.flow.record_delivery_acceptance(request, CREATOR, Some("other-run")).await.is_err());
    f.assert_unchanged(&accepted).await;

    f.callback(ALIAS, ChatEventState::Final).await;
    let completed = f.row().await;
    assert_eq!(completed.state.status, Status::Completed);
    f.callback(ALIAS, ChatEventState::Final).await;
    f.flow.record_delivery_acceptance(request, CREATOR, Some(ALIAS)).await.unwrap();
    f.assert_unchanged(&completed).await;
    f.transport.assert_attempts(&completed, 1);
}

#[tokio::test]
async fn submitted_without_ack_recovers_as_unknown_and_final_can_arrive_first() {
    let db = Database::new();
    let f = Fixture::new(&db, Response::Submitted).await;
    let submitted = f.dispatch(|row| row.submitted_at_ms.is_some()).await;
    assert_eq!(submitted.state.status, Status::Dispatching);
    assert!(submitted.accepted_at_ms.is_none());
    let f = f.restart(&db, &submitted).await;
    let unknown = f.row().await;
    assert_eq!(unknown.state.status, Status::Unknown);
    assert!(unknown.state.may_have_been_sent);
    let request = unknown.request_id.as_deref().unwrap();
    f.callback(request, ChatEventState::Final).await;
    let completed = f.row().await;
    assert_eq!(completed.state.status, Status::Completed);
    f.flow.record_delivery_acceptance(request, CREATOR, Some(ALIAS)).await.unwrap();
    f.callback(request, ChatEventState::Final).await;
    f.assert_unchanged(&completed).await;
    f.transport.assert_attempts(&completed, 1);
}

#[tokio::test]
async fn ack_cannot_claim_another_sends_run_id_as_its_alias() {
    let db = Database::new();
    let f = Fixture::new(&db, Response::Lost).await;
    let unknown = f.dispatch(|row| row.state.status == Status::Unknown).await;
    let f = f.restart(&db, &unknown).await;
    let other = f.admit(StateMachineRunResultV1 { run_id: "other-vote".into(), ..result() }).await;
    let request = unknown.request_id.as_deref().unwrap();
    let reserved = other.run_id.as_deref().unwrap();
    assert!(f.flow.record_delivery_acceptance(request, CREATOR, Some(reserved)).await.is_err());
    f.assert_unchanged(&unknown).await;
    let pending = f.repo.get_delivery(&other.delivery_id).await.unwrap().unwrap();
    assert_eq!(json!(pending), json!(other));
    f.flow.record_delivery_acceptance(request, CREATOR, Some(ALIAS)).await.unwrap();
    let accepted = f.row().await;
    assert_eq!(accepted.state.status, Status::Running);
    f.transport.assert_attempts(&accepted, 1);
}

#[tokio::test]
async fn only_explicitly_retryable_not_sent_consumes_the_retry_budget() {
    for (response, attempts, possible_send) in [
        (Response::NotSent { retryable: true }, 2, false),
        (Response::NotSent { retryable: false }, 1, false),
        (Response::Rejected, 1, true),
    ] {
        let db = Database::new();
        let f = Fixture::new(&db, response).await;
        let failed = f.dispatch(|row| row.state.status == Status::Failed).await;
        f.transport.assert_attempts(&failed, attempts);
        assert_eq!(failed.state.may_have_been_sent, possible_send, "{response:?}");
        assert_eq!(f.service.active_count(CREATOR).await.unwrap(), 0);
        let request = failed.request_id.as_deref().unwrap();
        f.flow.record_delivery_acceptance(request, CREATOR, Some(ALIAS)).await.unwrap();
        f.callback(request, ChatEventState::Final).await;
        f.assert_unchanged(&failed).await;
    }
}

#[tokio::test]
async fn timeout_quarantines_the_original_request_until_expiry_without_resending() {
    let db = Database::new();
    let f = Fixture::new(&db, Response::Timeout).await;
    let mut changes = f.service.subscribe();
    let expired = f.dispatch(|row| row.state.status == Status::Expired).await;
    let unknown = timeout(LIMIT, async {
        loop {
            let rows = changes.recv().await.unwrap();
            if let Some(row) = rows.into_iter().find(|r| r.state.status == Status::Unknown) {
                break row;
            }
        }
    }).await.expect("timeout must enter Unknown before expiry");
    assert!(unknown.state.may_have_been_sent);
    assert!(unknown.submitted_at_ms.is_none() && unknown.accepted_at_ms.is_none());
    assert_eq!(expired.delivery_id, unknown.delivery_id);
    assert_eq!(expired.request_id, unknown.request_id);
    assert!(expired.terminal_at_ms.unwrap() >= unknown.expire_at_ms.unwrap());
    assert!(expired.state.may_have_been_sent);
    assert_eq!(expired.last_error_code.as_deref(), Some("unknown_ttl_expired"));
    assert_eq!(f.service.active_count(CREATOR).await.unwrap(), 0);
    f.transport.assert_attempts(&expired, 1);
    let request = expired.request_id.as_deref().unwrap();
    f.flow.record_delivery_acceptance(request, CREATOR, Some(ALIAS)).await.unwrap();
    f.callback(request, ChatEventState::Final).await;
    f.assert_unchanged(&expired).await;
}

#[tokio::test]
async fn recovered_cancellation_survives_late_ack_and_competing_terminal_callbacks() {
    let db = Database::new();
    let f = Fixture::new(&db, Response::Lost).await;
    let unknown = f.dispatch(|row| row.state.status == Status::Unknown).await;
    // This is the scheduler's cancellation of a Send, not a second
    // cancellation of the already terminal StateMachine Run.
    let now_ms = chrono::Utc::now().timestamp_millis();
    let cancelling = f.service.transition(DeliveryTransitionCommand {
        delivery_id: unknown.delivery_id.clone(), expected_state_version: unknown.state.state_version,
        event: Event::CancelRequested, now_ms, request_id: None, actor_id: None, reply: None,
        transport_context_json: None, deadline_at_ms: Some(now_ms + 30_000),
    }).await.unwrap();
    assert_eq!(cancelling.state.status, Status::Cancelling);
    let f = f.restart(&db, &cancelling).await;
    assert_eq!(f.row().await.state.status, Status::CancelUnknown);
    let request = cancelling.request_id.as_deref().unwrap();
    f.flow.record_delivery_acceptance(request, CREATOR, Some(ALIAS)).await.unwrap();
    let confirmed = f.row().await;
    assert_eq!(confirmed.state.status, Status::CancelUnknown);
    assert!(confirmed.accepted_at_ms.is_some());
    assert_eq!(confirmed.cancel_requested_at_ms, Some(now_ms));

    let canonical = confirmed.run_id.as_deref().unwrap();
    tokio::join!(f.callback(canonical, ChatEventState::Aborted), f.callback(ALIAS, ChatEventState::Final));
    let terminal = f.row().await;
    assert!(matches!(terminal.state.status, Status::Cancelled | Status::Completed));
    assert_eq!(terminal.state.state_version, confirmed.state.state_version + 1);
    assert_eq!(f.service.active_count(CREATOR).await.unwrap(), 0);
    f.callback(ALIAS, ChatEventState::Aborted).await;
    f.callback(canonical, ChatEventState::Final).await;
    f.flow.record_delivery_acceptance(request, CREATOR, Some(ALIAS)).await.unwrap();
    f.assert_unchanged(&terminal).await;
    f.transport.assert_attempts(&terminal, 1);
}
