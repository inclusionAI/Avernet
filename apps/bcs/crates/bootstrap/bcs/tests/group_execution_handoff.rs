//! Group A2A execution handoff (spec §5 acceptance A6): on the REAL
//! ordinary host, the phase-1 `UnconfiguredGroupExecution` mount answers
//! the typed 503 refusal, and substituting a RECORDER at the same seam —
//! the same group configuration, URL and messageId — proves what phase 2
//! receives: the declared caller, the resolved `includeProgress`, the
//! operation family and the original `contextId`. The recorder answers
//! with SYNTHETIC success bodies only (never a real Task store, never the
//! FSM), so the two-round rewrite of `Session.id`/`Task.id` is wire
//! projection, not execution proof (spec §7: 一期的 recorder 只验证传参和
//! wire，不证明二期门槛).

mod helpers;

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};

use bcs_service_api::application::dist_gateway::GatewayError;
use bcs_service_api::application::group_a2a::{
    DeclaredCaller, GroupExecutionService, GroupOperation, GroupReply,
};
use bcs_service_api::core::{GroupMutationCommand, GroupMutationKind};
use bcs_service_api::port::repo::GroupRepoPort;
use bcs_service_api::types::event::{EventActor, EventActorType};
use bcs_service_api::{Group, GroupStatus, GroupStrategy, GroupMutableFieldsPatch};
use bcs::{BcsConfig, BcsServer, GroupPublicationConfig};
use bcs_group_store::MemoryGroupRepo;
use bcs_test_support::contract::group_a2a::{
    GROUP_CALLER_URI, assert_a2a_error_contract,
};

const PUBLIC_BASE: &str = "https://gateway.example.test";
const U: &str = GROUP_CALLER_URI;

/// One scripted seam answer: a synthetic reply family, or a typed refusal.
enum ScriptedAnswer {
    SendMessage(serde_json::Value),
    Reject(GatewayError),
}

/// The two-round synthetic execution of the handoff suite. Phase-2 facts
/// this projection uses: first round gets `context_id: None` → returns a
/// synthetic `Session.id` context + a fresh Task; a continuing round that
/// echoes the SAME context receives a NEW Task; an unacceptable context is
/// rejected without any ID replacement. `includeProgress` decides only the
/// projected public-progress phase and nothing else here.
struct HandoffRecorder {
    calls: Mutex<Vec<(String, DeclaredCaller, GroupOperation)>>,
    answers: Mutex<VecDeque<ScriptedAnswer>>,
}

impl HandoffRecorder {
    fn new(answers: Vec<ScriptedAnswer>) -> Arc<Self> {
        Arc::new(Self {
            calls: Mutex::new(Vec::new()),
            answers: Mutex::new(answers.into_iter().collect()),
        })
    }

    fn take_calls(&self) -> Vec<(String, DeclaredCaller, GroupOperation)> {
        std::mem::take(&mut self.calls.lock().expect("handoff recorder lock"))
    }
}

#[async_trait::async_trait]
impl GroupExecutionService for HandoffRecorder {
    async fn execute(
        &self,
        group: &str,
        who: &DeclaredCaller,
        operation: GroupOperation,
    ) -> Result<GroupReply, GatewayError> {
        self.calls.lock().expect("handoff recorder lock").push((
            group.to_string(),
            who.clone(),
            operation.clone(),
        ));
        match self
            .answers
            .lock()
            .expect("handoff answers lock")
            .pop_front()
            .expect("every scripted call has an answer")
        {
            ScriptedAnswer::SendMessage(reply) => Ok(GroupReply::SendMessage(reply)),
            ScriptedAnswer::Reject(error) => Err(error),
        }
    }
}

fn publication_test_config(bots_dir: &std::path::PathBuf) -> BcsConfig {
    let mut config = helpers::create_test_config(bots_dir);
    config.metrics.enabled = false;
    config.group_publication = GroupPublicationConfig {
        enabled: true,
        public_base_url: Some(PUBLIC_BASE.to_string()),
        documentation_url: None,
    };
    config
}

struct Fixture {
    addr: std::net::SocketAddr,
    handle: tokio::task::JoinHandle<Result<(), bcs::BcsError>>,
    state: Arc<bcs::server::BcsServerState>,
}

async fn start_scripted_server(
    bots_dir: &std::path::PathBuf,
    answers: Vec<ScriptedAnswer>,
) -> (Fixture, Arc<HandoffRecorder>) {
    let config = publication_test_config(bots_dir);
    let recorder = HandoffRecorder::new(answers);
    let server = BcsServer::new_allowing_private_outbound_for_tests(config)
        .with_group_execution_for_tests(recorder.clone());
    let (addr, handle, state) = server
        .run_on_random_port_with_state()
        .await
        .expect("start ordinary host");
    (
        Fixture { addr, handle, state },
        recorder,
    )
}

async fn start_production_server(bots_dir: &std::path::PathBuf) -> Fixture {
    let config = publication_test_config(bots_dir);
    let server = BcsServer::new_allowing_private_outbound_for_tests(config);
    let (addr, handle, state) = server
        .run_on_random_port_with_state()
        .await
        .expect("start ordinary host");
    Fixture { addr, handle, state }
}

impl Fixture {
    fn repo(&self) -> Arc<MemoryGroupRepo> {
        self.state
            .memory_group_repo
            .clone()
            .expect("in-memory host exposes its Group repo test seam")
    }


    async fn seed_published_group(&self) {
        let repo = self.repo();
        let mut group = Group::new("orders", "driver", Vec::new());
        group.group_strategy = GroupStrategy::Chat;
        group.visibility = "public".to_string();
        group.support_a2a = true;
        group.status = GroupStatus::Active;
        repo.upsert(group).await.expect("seed public chat group");
    }

    /// Executing a request must not mutate the group version or switch.
    async fn catalog_baseline(&self) -> (u64, bool) {
        let group = self.repo().get("orders").await.expect("seeded group");
        (group.version as u64, group.support_a2a)
    }

    async fn session_total(&self) -> u64 {
        self.state
            .group_session_metrics_snapshot
            .group_session_counts()
            .await
            .expect("session counts")
            .into_iter()
            .map(|count| count.count)
            .sum()
    }
}

async fn send(
    addr: &std::net::SocketAddr,
    context_id: Option<&str>,
    message_id: &str,
    metadata_progress: Option<bool>,
) -> reqwest::Response {
    let caller_metadata = match metadata_progress {
        Some(progress) => serde_json::json!({
            U: {"caller": {"id": "order-service", "name": "订单服务"}},
            "includeProgress": progress,
        }),
        None => serde_json::json!({U: {"caller": {"id": "order-service", "name": "订单服务"}}}),
    };
    let extensions = match metadata_progress {
        Some(_) => format!("{U}, {}", bcs_test_support::contract::group_a2a::PROGRESS_URI),
        None => U.to_string(),
    };
    let mut message = serde_json::json!({
        "messageId": message_id,
        "role": "ROLE_USER",
        "parts": [{"text": "两轮"}],
    });
    if let Some(context) = context_id {
        message["contextId"] = serde_json::json!(context);
    }
    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    client
        .post(format!("http://{addr}/api/v1/collaboration/a2a/groups/orders/message:send"))
        .header("a2a-version", "1.0")
        .header("a2a-extensions", extensions)
        .json(&serde_json::json!({
            "message": message,
            "metadata": caller_metadata,
        }))
        .send()
        .await
        .expect("HTTP send")
}

fn synthetic_send_reply(task_id: &str, context_id: &str) -> serde_json::Value {
    serde_json::json!({"task": {
        "id": task_id,
        "contextId": context_id,
        "status": {"state": "TASK_STATE_SUBMITTED"},
        "artifacts": [],
    }})
}

/// The phase-1 refusal and the substituted seam answer the SAME URL, group
/// configuration and messageId: the refusal round proves the typed 503 of
/// the production mount, then the recorder — same facts — receives the
/// correct group, caller, context and progress (A6 第一细节).
#[tokio::test]
async fn a_refused_phase1_message_is_replayed_into_the_recording_seam_unchanged() {
    let bots_dir = helpers::create_temp_bots_dir();
    let production = start_production_server(&bots_dir.path().to_path_buf()).await;
    production.seed_published_group().await;
    let response = send(&production.addr, Some("grp-session-9"), "order-1", Some(true)).await;
    assert_eq!(response.status(), reqwest::StatusCode::SERVICE_UNAVAILABLE);
    let body: serde_json::Value = response.json().await.expect("error body");
    assert_a2a_error_contract(503, &body, "UNAVAILABLE", "GROUP_EXECUTION_NOT_CONFIGURED", "bcs.avernet.com");
    production.handle.abort();

    // 同一 URL、同一 groupId 配置、同一 messageId + 同一 caller → the
    // recorder answers a synthetic success the wire can carry.
    let (server, recorder) = start_scripted_server(
        &bots_dir.path().to_path_buf(),
        vec![ScriptedAnswer::SendMessage(synthetic_send_reply("grp-task-1", "grp-session-9"))],
    )
    .await;
    server.seed_published_group().await;
    let response = send(&server.addr, Some("grp-session-9"), "order-1", Some(true)).await;
    assert_eq!(response.status(), reqwest::StatusCode::OK);
    let body: serde_json::Value = response.json().await.expect("synthetic reply");
    assert_eq!(body["task"]["contextId"], "grp-session-9");

    let calls = recorder.take_calls();
    assert_eq!(calls.len(), 1);
    let (group, caller, operation) = &calls[0];
    assert_eq!(group, "orders");
    assert_eq!(caller.id, "order-service");
    assert_eq!(caller.name.as_deref(), Some("订单服务"));
    let (message_id, context, progress) = match operation {
        GroupOperation::Send(send) => {
            (send.message_id.as_str(), send.context_id.as_deref(), send.include_progress)
        }
        other => panic!("a send reached the seam as {other:?}"),
    };
    assert_eq!(message_id, "order-1", "the refusal round's messageId replays verbatim");
    assert_eq!(context, Some("grp-session-9"));
    assert!(progress, "the explicit includeProgress resolved true at the boundary");
    server.handle.abort();
}

/// The two-round rewrite: first round carries no contextId and the seam
/// receives `None`; the synthetic first answer names the Session-shaped
/// context; the continuing round echoes that context and receives the
/// second Task under the SAME context. No real Session/Task row appears.
#[tokio::test]
async fn two_rounds_share_one_session_context_and_split_their_task_ids() {
    let (server, recorder) = start_scripted_server(
        &helpers::create_temp_bots_dir().path().to_path_buf(),
        vec![
            ScriptedAnswer::SendMessage(synthetic_send_reply("grp-task-1", "grp-session-9")),
            ScriptedAnswer::SendMessage(synthetic_send_reply("grp-task-2", "grp-session-9")),
        ],
    )
    .await;
    server.seed_published_group().await;
    let baseline = server.catalog_baseline().await;
    let sessions_before = server.session_total().await;

    // Round 1: no contextId — the executor owns creating the Session.
    let first = send(&server.addr, None, "order-1", None).await;
    assert_eq!(first.status(), reqwest::StatusCode::OK);
    let first: serde_json::Value = first.json().await.expect("first synthetic reply");
    assert_eq!(first["task"]["id"], "grp-task-1");
    let context = first["task"]["contextId"].as_str().expect("the answer names the Session context");

    // Round 2: the caller replays the SAME contextId; a NEW Task.id rides
    // the SAME Session-shaped context (spec §5 contextId = Session.id).
    let second = send(&server.addr, Some(context), "order-2", Some(true)).await;
    assert_eq!(second.status(), reqwest::StatusCode::OK);
    let second: serde_json::Value = second.json().await.expect("second synthetic reply");
    assert_eq!(second["task"]["id"], "grp-task-2", "a new round means a new Task");
    assert_eq!(second["task"]["contextId"], context, "the context is never re-issued");

    let calls = recorder.take_calls();
    assert_eq!(calls.len(), 2);
    let (first_context, first_progress) = match &calls[0].2 {
        GroupOperation::Send(send) => (send.context_id.clone(), send.include_progress),
        other => panic!("{other:?}"),
    };
    let (second_context, second_progress) = match &calls[1].2 {
        GroupOperation::Send(send) => (send.context_id.clone(), send.include_progress),
        other => panic!("{other:?}"),
    };
    assert_eq!(first_context, None, "round 1 owns the Session creation");
    assert_eq!(second_context.as_deref(), Some(context));
    assert!(!first_progress, "omitted progress defaults false");
    assert!(second_progress, "explicit progress rides the boundary verbatim");
    // The request objects carry no identity copies the seam was never
    // given: no tenant, no bearer, no synthesized Bot identity.
    for (_, _, operation) in &calls {
        let (request, metadata) = match operation {
            GroupOperation::Send(send) => (&send.request, send.request.get("metadata")),
            other => panic!("{other:?}"),
        };
        assert!(request.get("tenant").is_none(), "no tenant is synthesized at the seam");
        assert!(
            metadata
                .and_then(|metadata| metadata.as_object())
                .map(|metadata| metadata.keys().all(|key| key != U && key != "caller"))
                .unwrap_or(true),
            "the caller parameter is stripped before the seam: {metadata:?}"
        );
        assert!(
            !request.to_string().contains("x-avernet-principal")
                && !request.to_string().contains("Authorization"),
            "no principal or credential rides the operation"
        );
    }

    // Synthetic rounds neither create a Session nor change the group setting.
    assert_eq!(
        server.session_total().await,
        sessions_before,
        "synthetic rounds never add Sessions"
    );
    let (version, support) = server.catalog_baseline().await;
    assert!(support, "the switch survives the substitution");
    assert_eq!(
        version, baseline.0,
        "substituting the execution seam never mutates the group"
    );
    server.handle.abort();
}

/// An unacceptable context is rejected as itself: the seam answers the
/// typed CONTEXT_NOT_FOUND row, the original contextId arrives verbatim,
/// and nothing in the refusal replaces or re-issues it.
#[tokio::test]
async fn a_rejected_context_is_refused_without_id_replacement() {
    let (server, recorder) = start_scripted_server(
        &helpers::create_temp_bots_dir().path().to_path_buf(),
        vec![ScriptedAnswer::Reject(GatewayError::Invalid {
            code: "CONTEXT_NOT_FOUND".to_string(),
        })],
    )
    .await;
    server.seed_published_group().await;
    let response = send(&server.addr, Some("unknown-session"), "order-3", None).await;
    assert_eq!(response.status(), reqwest::StatusCode::NOT_FOUND);
    let body: serde_json::Value = response.json().await.expect("error body");
    assert_a2a_error_contract(404, &body, "NOT_FOUND", "CONTEXT_NOT_FOUND", "bcs.avernet.com");
    assert!(
        !body.to_string().contains("contextId"),
        "the refusal carries no substituted context ID"
    );
    let calls = recorder.take_calls();
    let context = match &calls[0].2 {
        GroupOperation::Send(send) => send.context_id.clone(),
        other => panic!("{other:?}"),
    };
    assert_eq!(context.as_deref(), Some("unknown-session"), "the context arrives verbatim, never replaced");
    server.handle.abort();
}

/// A second, Bot-identified caller reaches the SAME seam with its own
/// declared identity: callers are distinguished verbatim, no tenant or
/// principal is synthesized, and — per spec §5 — the declaration proves
/// nothing about the requester and is NOT access isolation.
#[tokio::test]
async fn a_bot_identity_caller_reaches_the_same_seam_without_tenant_synthesis() {
    let (server, recorder) = start_scripted_server(
        &helpers::create_temp_bots_dir().path().to_path_buf(),
        vec![
            ScriptedAnswer::SendMessage(synthetic_send_reply("task-app", "grp-session-app")),
            ScriptedAnswer::SendMessage(synthetic_send_reply("task-bot", "grp-session-bot")),
        ],
    )
    .await;
    server.seed_published_group().await;
    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    for (caller_id, expected_session) in [("order-service", "grp-session-app"), ("bot-relay-7", "grp-session-bot")] {
        let response = client
            .post(format!(
                "http://{}/api/v1/collaboration/a2a/groups/orders/message:send",
                server.addr
            ))
            .header("a2a-version", "1.0")
            .header("a2a-extensions", U)
            .json(&serde_json::json!({
                "message": {"messageId": format!("m-{caller_id}"), "role": "ROLE_USER", "parts": [{"text": "hello"}]},
                "metadata": {U: {"caller": {"id": caller_id}}},
            }))
            .send()
            .await
            .expect("send");
        assert_eq!(response.status(), reqwest::StatusCode::OK, "{caller_id}");
        let body: serde_json::Value = response.json().await.expect("reply");
        assert_eq!(body["task"]["contextId"], expected_session, "{caller_id}");
    }
    let calls = recorder.take_calls();
    assert_eq!(calls.len(), 2);
    // Same group and same seam for both declared identities: the seam never
    // derived a tenant or a principal from the caller.
    assert_eq!(calls[0].0, calls[1].0);
    assert_eq!(calls[0].1.id, "order-service");
    assert_eq!(calls[1].1.id, "bot-relay-7");
    assert!(calls[1].1.name.is_none(), "a nameless Bot declaration stays nameless");
    server.handle.abort();
}

/// A withdrawal commit between two rounds proves the substitution never
/// bypassed the authoritative publication gate: the seam sees the legal
/// first round, the `{"supportA2A": false}` commit stops the second round
/// at 404 before any execution, and the recorder has exactly one call.
#[tokio::test]
async fn a_withdrawal_between_rounds_stops_the_next_call_before_the_seam() {
    let (server, recorder) = start_scripted_server(
        &helpers::create_temp_bots_dir().path().to_path_buf(),
        vec![
            ScriptedAnswer::SendMessage(synthetic_send_reply("grp-task-1", "grp-session-9")),
            ScriptedAnswer::SendMessage(synthetic_send_reply("grp-task-2", "grp-session-9")),
        ],
    )
    .await;
    server.seed_published_group().await;
    let first = send(&server.addr, None, "order-1", None).await;
    assert_eq!(first.status(), reqwest::StatusCode::OK);

    let persisted = server
        .state
        .services
        .group
        .mutate_with_snapshot(GroupMutationCommand {
            group_id: "orders".to_string(),
            actor: EventActor {
                actor_type: EventActorType::Bot,
                id: "driver".to_string(),
                display_name: None,
            },
            correlation_id: None,
            trace_id: None,
            mutation: GroupMutationKind::PatchMutableFields(GroupMutableFieldsPatch {
                support_a2a: Some(false),
                ..Default::default()
            }),
        })
        .await
        .expect("withdrawal commit");
    assert!(!persisted.group.support_a2a);

    let second = send(&server.addr, Some("grp-session-9"), "order-2", None).await;
    assert_eq!(second.status(), reqwest::StatusCode::NOT_FOUND);
    let body: serde_json::Value = second.json().await.expect("error body");
    assert_a2a_error_contract(404, &body, "NOT_FOUND", "GROUP_NOT_PUBLISHED", "bcs.avernet.com");
    assert_eq!(recorder.take_calls().len(), 1, "the refused round never consumed the seam");
    server.handle.abort();
}
