//! Group-only creation through the real Group and Session application services.

use std::sync::Arc;

use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use bcs_bot::BotCore;
use bcs_collaboration_runtime::CollaborationRuntime;
use bcs_collaboration_store::MemoryCollaborationStore;
use bcs_group::{GroupConfig, GroupManagement, GroupStore, MemoryGroupRepo};
use bcs_http::{router::build_router, state::HttpAppState};
use bcs_message_store::MemoryMessageRepo;
use bcs_service_api::{
    BotCapabilities, BotDeliveryCommand, BotDeliveryPort, BotDeliveryResult, BotDeliveryTarget,
    BotRegistryCoreService, GroupCoreService, GroupRuntimeBindingRepoPort, JudgeDecision,
    JudgeEvaluatorPort, JudgeRequest, Participant, ServiceResult, SessionManagementService,
    StateMachineDefinitionRepoPort, StateMachineRunRepoPort, SystemMessageEvent,
    SystemMessageService,
};
use bcs_services_container::Services;
use bcs_session::{SessionLaunchApplication, SessionManagementServiceImpl};
use bcs_session_store::MemorySessionRepo;
use serde_json::{Value, json};
use tempfile::TempDir;
use tokio::sync::Mutex;
use tower::ServiceExt;

#[derive(Default)]
struct RecordingSystemMessages(Mutex<Vec<(String, SystemMessageEvent)>>);

#[derive(Default)]
struct RecordingDelivery(Mutex<Vec<BotDeliveryCommand>>);

#[async_trait::async_trait]
impl BotDeliveryPort for RecordingDelivery {
    async fn is_available(&self, _: &BotDeliveryTarget) -> bool {
        true
    }

    async fn deliver(&self, command: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
        let result = BotDeliveryResult {
            target_bot_id: command.target_bot_id().to_string(),
            delivered: true,
            error: None,
        };
        self.0.lock().await.push(command);
        Ok(result)
    }
}

struct UnusedJudge;

#[async_trait::async_trait]
impl JudgeEvaluatorPort for UnusedJudge {
    async fn judge(&self, _: JudgeRequest) -> ServiceResult<JudgeDecision> {
        panic!("this workflow does not use a judge")
    }
}

#[async_trait::async_trait]
impl SystemMessageService for RecordingSystemMessages {
    async fn notify(
        &self,
        _group_id: &str,
        event: SystemMessageEvent,
        session_id: &str,
        _participants: &[Participant],
    ) -> ServiceResult<usize> {
        self.0.lock().await.push((session_id.to_string(), event));
        Ok(1)
    }
}

struct Fixture {
    app: axum::Router,
    groups: Arc<GroupStore>,
    sessions: Arc<SessionManagementServiceImpl>,
    notifications: Arc<RecordingSystemMessages>,
    collaboration: Arc<MemoryCollaborationStore>,
    delivery: Arc<RecordingDelivery>,
    providers: Option<Arc<bcs_bot_store::MemoryProviderStore>>,
    runtime: Arc<dyn bcs_service_api::CollaborationRuntimeService>,
    _temp: TempDir,
}

impl Fixture {
    async fn new() -> Self { Self::with_provider_scope(false).await }

    async fn with_provider_scope(scoped: bool) -> Self {
        use bcs_bot_store::{MemoryBotRepo, MemoryProviderStore};
        use bcs_bot_store::provider::{MemoryBotProviderStore, ProviderBindingProjection};
        use bcs_service_api::{BotRepoPort, ProviderRepoPort, ProviderRecord};
        use bcs_service_api::port::repo::bot_provider::BotProviderRepoPort;
        use bcs_service_api::bot_provider::{BotProviderRecord, BotConnectionMode, DownlinkDetectionSource};
        let temp = TempDir::new().unwrap();
        let bots = Arc::new(MemoryBotRepo::with_base_dir(temp.path().into()));
        let providers = Arc::new(MemoryProviderStore::new());
        let metadata: Arc<dyn BotProviderRepoPort> = Arc::new(MemoryBotProviderStore::new(bots.clone(), providers.clone()));
        let registry = if scoped {
            Arc::new(BotCore::with_provider_repos(bots.clone(), providers.clone(), providers.clone(),
                Arc::new(ProviderBindingProjection::new(providers.clone(), metadata.clone(), DownlinkDetectionSource::BotConnectionMode)))
                .with_bot_provider_repo(metadata.clone()))
        } else { Arc::new(BotCore::with_base_dir(temp.path().into())) };
        for id in ["lead-bot", "member-bot"] {
            if scoped {
                bots.register_with_owner_and_token(id.into(), BotCapabilities { visibility: "public".into(), ..Default::default() }, "alice", &format!("{id}-fixture-token")).await.unwrap();
                continue;
            }
            registry
                .register(
                    id.to_string(),
                    BotCapabilities {
                        name: Some(id.to_string()),
                        visibility: "public".to_string(),
                        ..Default::default()
                    },
                )
                .await
                .unwrap();
        }
        registry
            .store_token_mapping("lead-token".to_string(), "lead-bot".to_string())
            .await;
        let group_repo = Arc::new(MemoryGroupRepo::new());
        if scoped {
            providers.insert_provider(ProviderRecord {
                provider_id: "local".into(), name: "Local".into(),
                config: json!({"downlink": {"enabled": true, "auth_mode": "static_bearer", "protocol_version": "2.0"}}).to_string(), slug: None,
                disabled: false, created_by: "alice".into(), owners: "[]".into(), created_at: 1, updated_at: 1,
            }).await.unwrap();
            metadata.attach_provider_bot(BotProviderRecord {
                bot_uuid: "lead-bot".into(), provider_id: "local".into(), provider_bot_ref: "local-ref".into(),
                connection_mode: BotConnectionMode::Plugin, webhook_url: None, is_deleted: false,
            }).await.unwrap();
            providers.bind_group_scope_source(group_repo.clone(), Arc::downgrade(&metadata));
        }
        let groups = Arc::new(GroupStore::with_repo(group_repo.clone()).with_collaboration_registry(registry.clone()));
        let sessions = Arc::new(SessionManagementServiceImpl::new(
            Arc::new(MemorySessionRepo::new()),
            group_repo,
        ).with_collaboration_registry(registry.clone()));
        let notifications = Arc::new(RecordingSystemMessages::default());
        let mut services = Services::noop();
        services.registry = registry.clone();
        services.group = groups.clone();
        services.session_management = sessions.clone();
        services.system_message = notifications.clone();
        let collaboration = Arc::new(MemoryCollaborationStore::new());
        let delivery = Arc::new(RecordingDelivery::default());
        services.collaboration_runtime = Arc::new(
            CollaborationRuntime::new(
                collaboration.clone(),
                collaboration.clone(),
                collaboration.clone(),
                collaboration.clone(),
                groups.clone(),
                sessions.clone(),
                delivery.clone(),
                Arc::new(UnusedJudge),
            )
            .with_bot_registry(registry.clone())
            .with_message_repo(Arc::new(MemoryMessageRepo::new())),
        );
        let management = Arc::new(GroupManagement::new(
            groups.clone(),
            registry.clone(),
            Arc::new(bcs_test_support::NoopEdgeGrantRepo),
            services.relation.clone(),
            GroupConfig::default(),
            sessions.clone(),
            notifications.clone(),
        ));
        services.group_management = management.clone();
        services.group_query = management;
        services.session_launch = Arc::new(SessionLaunchApplication::new(
            registry,
            groups.clone(),
            sessions.clone(),
            services.collaboration_runtime.clone(),
            notifications.clone(),
        ));
        let runtime = services.collaboration_runtime.clone();
        let mut state = HttpAppState::new(services);
        if scoped {
            let chain = Arc::new(bcs_auth_api::AuthPluginChain::new(vec![Box::new(
                bcs_auth_local::StaticAuthPlugin::with_principal(bcs_auth_api::AuthPrincipal {
                    user_id: Some("bob".into()), ..Default::default()
                })
            )]));
            state = state.with_user_identity(Arc::new(bcs_http::state::ChainUserIdentityPort::new(chain)));
        }
        state.botchat_url = Some("https://example.com".to_string());
        Self {
            app: build_router(state),
            groups,
            sessions,
            notifications,
            collaboration,
            delivery,
            providers: scoped.then_some(providers), runtime,
            _temp: temp,
        }
    }

    async fn request(&self, method: &str, uri: &str, body: Value) -> (StatusCode, Value) {
        let response = self
            .app
            .clone()
            .oneshot(
                Request::builder()
                    .method(method)
                    .uri(uri)
                    .header("authorization", "Bearer lead-token")
                    .header("content-type", "application/json")
                    .body(Body::from(body.to_string()))
                    .unwrap(),
            )
            .await
            .unwrap();
        let status = response.status();
        let body = to_bytes(response.into_body(), usize::MAX).await.unwrap();
        (status, serde_json::from_slice(&body).unwrap())
    }
}

fn group_request(strategy: &str) -> Value {
    let (lead_role, member_role) = if strategy == "manager_worker" {
        ("manager", "worker")
    } else {
        ("driver", "consultant")
    };
    json!({
        "id": "new-group", "driver_bot": "lead-bot",
        "group_strategy": strategy, "topic": "Review", "context": "Prepare first",
        "participants": [
            {"bot_uuid": "lead-bot", "role": lead_role},
            {"bot_uuid": "member-bot", "role": member_role}
        ],
        "create_initial_session": false
    })
}

#[tokio::test]
async fn create_notify_mode_is_persisted_with_or_without_initial_session() {
    for strategy in ["chat", "manager_worker"] {
        for initial_session in [false, true] {
            for mode in [None, Some("all"), Some("driver_bot_only"), Some("none")] {
                let fixture = Fixture::new().await;
                let mut request = group_request(strategy);
                request["create_initial_session"] = json!(initial_session);
                if let Some(mode) = mode {
                    request["human_mention_notify_mode"] = json!(mode);
                }
                let (status, created) = fixture.request("POST", "/groups", request).await;
                assert_eq!(status, StatusCode::OK, "{created}");
                let expected = json!(mode.unwrap_or("all"));
                assert_eq!(created["human_mention_notify_mode"], expected);
                let saved = fixture.groups.get("new-group").await.unwrap();
                assert_eq!(serde_json::to_value(saved.human_mention_notify_mode).unwrap(), expected);
                let (status, detail) = fixture.request("GET", "/groups/new-group", Value::Null).await;
                assert_eq!(status, StatusCode::OK, "{detail}");
                assert_eq!(detail["human_mention_notify_mode"], expected);
            }
        }
    }
}

#[tokio::test]
async fn create_notify_mode_rejects_invalid_legacy_requests_before_persistence() {
    for group_kind in ["normal", "dm"] {
        for mode in [Value::Null, json!("invalid"), json!(1), json!(false), json!([]), json!({})] {
            let fixture = Fixture::new().await;
            let mut request = group_request("chat");
            request["group_kind"] = json!(group_kind);
            request["human_mention_notify_mode"] = mode;
            let response = fixture.app.clone().oneshot(
                Request::builder().method("POST").uri("/groups")
                    .header("authorization", "Bearer lead-token")
                    .header("content-type", "application/json")
                    .body(Body::from(request.to_string())).unwrap(),
            ).await.unwrap();
            let status = response.status();
            let body = to_bytes(response.into_body(), usize::MAX).await.unwrap();
            // Axum preserves serde_json's syntax/data rejection distinction.
            assert!(matches!(status, StatusCode::BAD_REQUEST | StatusCode::UNPROCESSABLE_ENTITY),
                "{request}: {}", String::from_utf8_lossy(&body));
            assert!(String::from_utf8_lossy(&body).contains("human_mention_notify_mode"));
            assert!(fixture.groups.get("new-group").await.is_none());
            assert!(fixture.notifications.0.lock().await.is_empty());
        }
    }
}

#[tokio::test]
async fn create_notify_mode_is_ignored_for_legacy_dm() {
    for mode in ["all", "driver_bot_only", "none"] {
        let fixture = Fixture::new().await;
        let (status, created) = fixture.request("POST", "/groups", json!({
            "group_kind": "dm", "target_actor_id": "member-bot",
            "human_mention_notify_mode": mode
        })).await;
        assert_eq!(status, StatusCode::OK, "{created}");
        let saved = fixture.groups.get(created["id"].as_str().unwrap()).await.unwrap();
        assert_eq!(serde_json::to_value(saved.human_mention_notify_mode).unwrap(), "all");
    }
}

#[tokio::test]
async fn create_support_a2a_omitted_or_explicit_false_defaults_to_false() {
    for explicit in [None, Some(false)] {
        let fixture = Fixture::new().await;
        let mut request = group_request("chat");
        request["visibility"] = json!("public");
        if let Some(value) = explicit {
            request["supportA2A"] = json!(value);
        }
        let (status, created) = fixture.request("POST", "/groups", request).await;
        assert_eq!(status, StatusCode::OK, "{created}");
        assert_eq!(created["supportA2A"], false, "{explicit:?}");
        let saved = fixture.groups.get("new-group").await.unwrap();
        assert!(!saved.support_a2a, "{explicit:?}");
        let (status, detail) = fixture.request("GET", "/groups/new-group", Value::Null).await;
        assert_eq!(status, StatusCode::OK, "{detail}");
        assert_eq!(detail["supportA2A"], false, "{explicit:?}");
    }
}

#[tokio::test]
async fn create_support_a2a_explicit_true_public_normal_persists_the_switch() {
    let fixture = Fixture::new().await;
    let mut request = group_request("chat");
    request["visibility"] = json!("public");
    request["supportA2A"] = json!(true);
    let (status, created) = fixture.request("POST", "/groups", request).await;
    assert_eq!(status, StatusCode::OK, "{created}");
    assert_eq!(created["supportA2A"], true);
    assert!(fixture.groups.get("new-group").await.unwrap().support_a2a);
    let (status, detail) = fixture.request("GET", "/groups/new-group", Value::Null).await;
    assert_eq!(status, StatusCode::OK, "{detail}");
    assert_eq!(detail["supportA2A"], true);
}

#[tokio::test]
async fn create_support_a2a_true_is_rejected_without_public_normal_visibility() {
    // A private normal Group (the visibility default) rejects an explicit
    // enable before any Group or Definition write.
    let fixture = Fixture::new().await;
    let mut request = group_request("chat");
    request["supportA2A"] = json!(true);
    let (status, body) = fixture.request("POST", "/groups", request).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
    assert!(fixture.groups.get("new-group").await.is_none());

    // A DM creation rejects an explicit enable before the DM pair is reused
    // or written.
    let fixture = Fixture::new().await;
    let (status, body) = fixture
        .request(
            "POST",
            "/groups",
            json!({
                "group_kind": "dm",
                "target_actor_id": "member-bot",
                "supportA2A": true
            }),
        )
        .await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
}

#[tokio::test]
async fn create_support_a2a_true_rejects_unroutable_group_ids_before_writes() {
    let invalid_ids = [
        "team/blue".to_string(),
        "team%2Fblue".to_string(),
        ".".to_string(),
        String::new(),
        " ".to_string(),
        "订单".to_string(),
        "a".repeat(65),
    ];
    for id in invalid_ids.iter() {
        let fixture = Fixture::new().await;
        let mut request = group_request("chat");
        request["visibility"] = json!("public");
        request["id"] = json!(id);
        request["supportA2A"] = json!(true);
        let (status, body) = fixture.request("POST", "/groups", request).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{id}: {body}");
        assert!(
            String::from(body.to_string()).contains("group_a2a_id_unsupported"),
            "{id}: the management error must name group_a2a_id_unsupported: {body}"
        );
        assert!(fixture.groups.get(id).await.is_none(), "{id}");
    }

    // Boundary ids (one byte, 64 bytes) remain publishable when enabled.
    for id in ["a".to_string(), "b".repeat(64)] {
        let fixture = Fixture::new().await;
        let mut request = group_request("chat");
        request["visibility"] = json!("public");
        request["id"] = json!(id);
        request["supportA2A"] = json!(true);
        let (status, created) = fixture.request("POST", "/groups", request).await;
        assert_eq!(status, StatusCode::OK, "{id}: {created}");
        assert_eq!(created["supportA2A"], true, "{id}");
        assert!(fixture.groups.get(&id).await.unwrap().support_a2a, "{id}");
    }
}

#[tokio::test]
async fn create_without_a2a_enablement_keeps_legacy_group_ids_working() {
    // The ID whitelist only gates manual enablement (group A2A publication
    // spec §3 地址限制); an existing legacy ID may stay disabled.
    for id in ["team/blue", "订单"] {
        let fixture = Fixture::new().await;
        let mut request = group_request("chat");
        request["id"] = json!(id);
        let (status, created) = fixture.request("POST", "/groups", request).await;
        assert_eq!(status, StatusCode::OK, "{id}: {created}");
        assert_eq!(created["supportA2A"], false, "{id}");
        assert!(!fixture.groups.get(id).await.unwrap().support_a2a, "{id}");
    }
}

async fn assert_group_only_then_explicit_session(strategy: &str) {
    let fixture = Fixture::new().await;
    let (status, created) = fixture
        .request("POST", "/groups", group_request(strategy))
        .await;
    assert_eq!(status, StatusCode::OK, "{created}");
    assert_eq!(created["created"], true);
    for field in ["session_id", "initial_session_id", "initial_run"] {
        assert_eq!(created.get(field), Some(&Value::Null), "{field}");
    }
    assert_eq!(created["context_injected"], 0);
    assert!(!created["chat_url"].as_str().unwrap().contains("&session="));
    let group = fixture
        .groups
        .get("new-group")
        .await
        .expect("group persisted");
    assert_eq!(group.context.as_deref(), Some("Prepare first"));
    assert_eq!(group.label.as_deref(), Some("Group: Review"));
    assert_eq!(group.participants.len(), 2);
    assert!(fixture.notifications.0.lock().await.is_empty());

    for uri in [
        "/groups/new-group/sessions",
        "/groups/new-group/sessions",
        "/groups/new-group/sessions?participant=lead-bot&limit=1",
    ] {
        let (status, listed) = fixture.request("GET", uri, Value::Null).await;
        assert_eq!(status, StatusCode::OK, "{listed}");
        assert_eq!(listed["items"], json!([]));
    }
    assert!(
        fixture
            .sessions
            .list_by_group("new-group", None, 0, 20, None, None)
            .await
            .unwrap()
            .is_empty()
    );
    assert!(fixture.notifications.0.lock().await.is_empty());

    let (status, session) = fixture
        .request(
            "POST",
            "/groups/new-group/sessions",
            json!({
                "session_title": "Ready to start", "session_kind": "chat"
            }),
        )
        .await;
    assert_eq!(status, StatusCode::CREATED, "{session}");
    let sid = session["session_id"].as_str().unwrap();
    assert_eq!(session["group_id"], "new-group");
    assert!(fixture.sessions.get(sid).await.unwrap().is_some());
    let calls = fixture.notifications.0.lock().await;
    assert_eq!(calls.len(), 1);
    assert_eq!(calls[0].0, sid);
    assert!(matches!(
        &calls[0].1,
        SystemMessageEvent::SessionContext { .. }
    ));
}

#[tokio::test]
async fn chat_group_can_remain_empty_until_explicit_session_creation() {
    assert_group_only_then_explicit_session("chat").await;
}

#[tokio::test]
async fn manager_worker_group_can_remain_empty_until_explicit_session_creation() {
    assert_group_only_then_explicit_session("manager_worker").await;
}

#[tokio::test]
async fn group_creation_still_initializes_a_session_by_default_or_explicit_opt_in() {
    for strategy in ["chat", "manager_worker"] {
        for choice in [None, Some(true)] {
            let fixture = Fixture::new().await;
            let mut request = group_request(strategy);
            request
                .as_object_mut()
                .unwrap()
                .remove("create_initial_session");
            if let Some(choice) = choice {
                request["create_initial_session"] = json!(choice);
            }
            let (status, created) = fixture.request("POST", "/groups", request).await;
            assert_eq!(status, StatusCode::OK, "{created}");
            assert!(created["session_id"].is_string());
            assert_eq!(created["initial_session_id"], created["session_id"]);
            assert_eq!(fixture.notifications.0.lock().await.len(), 1);
        }
    }
}

#[tokio::test]
async fn unsupported_no_session_combinations_fail_before_group_creation() {
    for extra in [
        json!({"group_kind": "dm", "target_actor_id": "member-bot"}),
        json!({"event_subscriptions": [{
            "name": "events", "event_filters": ["group.*"],
            "payload": {"mode": "metadata_only"},
            "sink": {"type": "webhook", "url": "https://example.com/events"}
        }]}),
    ] {
        let fixture = Fixture::new().await;
        let mut request = group_request("chat");
        request
            .as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        let (status, error) = fixture.request("POST", "/groups", request).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{error}");
        assert!(
            error.to_string().contains("create_initial_session"),
            "{error}"
        );
        assert!(fixture.groups.get("new-group").await.is_none());
        assert!(
            fixture
                .groups
                .find_by_participant("lead-bot")
                .await
                .is_empty()
        );
        assert!(fixture.notifications.0.lock().await.is_empty());
    }
}

#[tokio::test]
async fn no_session_still_enforces_group_membership_validation() {
    let fixture = Fixture::new().await;
    let mut request = group_request("chat");
    request["participants"][1]["bot_uuid"] = json!("missing-bot");
    let (status, _) = fixture.request("POST", "/groups", request).await;
    assert!(!status.is_success());
    assert!(fixture.groups.get("new-group").await.is_none());
    assert!(fixture.notifications.0.lock().await.is_empty());
}

const WORKFLOW_YAML: &str = r#"name: Deferred workflow
participants:
  writer:
    required: true
runtime:
  kind: state_machine
  state_machine:
    version: 1
    graph_mode: acyclic
    nodes:
      answer:
        kind: bot_task
        display_name: Answer
        assignee:
          type: bot_binding
          binding: writer
        instruction: Answer the request.
        final_output: true
"#;

fn state_machine_request() -> Value {
    let mut request = group_request("state_machine");
    request["participants"] = json!([{"bot_uuid": "lead-bot"}, {"bot_uuid": "member-bot"}]);
    request["collaboration_definition_yaml"] = json!(WORKFLOW_YAML);
    request["participant_bindings"] = json!({
        "writer": {"source": "manual", "bot_ids": ["member-bot"]}
    });
    request["auto_start_on_service_invocation"] = json!(true);
    request["opening_message"] = json!("Run {{bcs.run_id}}");
    request
}

#[tokio::test]
async fn state_machine_keeps_configuration_until_explicit_session_launch() {
    for start_initial_run in [None, Some(false), Some(true)] {
        let fixture = Fixture::new().await;
        let mut request = state_machine_request();
        if let Some(start) = start_initial_run {
            request["start_initial_run"] = json!(start);
        } else {
            // YAML also selects StateMachine when no strategy is supplied.
            request.as_object_mut().unwrap().remove("group_strategy");
        }
        let (status, created) = fixture.request("POST", "/groups", request).await;
        assert_eq!(status, StatusCode::OK, "{created}");
        for field in ["session_id", "initial_session_id", "initial_run"] {
            assert_eq!(created.get(field), Some(&Value::Null), "{field}");
        }
        assert_eq!(created["context_injected"], 0);
        assert!(!created["chat_url"].as_str().unwrap().contains("session="));
        let group = fixture.groups.get("new-group").await.unwrap();
        assert_eq!(
            group.group_strategy,
            bcs_service_api::GroupStrategy::StateMachine
        );
        assert_eq!(group.context.as_deref(), Some("Prepare first"));
        let binding = GroupRuntimeBindingRepoPort::get(&*fixture.collaboration, "new-group")
            .await
            .unwrap()
            .expect("persisted runtime binding");
        assert_eq!(
            binding.participant_bindings["writer"].bot_ids,
            ["member-bot"]
        );
        assert!(binding.auto_start_on_service_invocation);
        let definition = binding.default_definition.unwrap();
        let record = StateMachineDefinitionRepoPort::get_record(
            &*fixture.collaboration,
            &definition.id,
            definition.version,
        )
        .await
        .unwrap()
        .expect("persisted definition");
        assert_eq!(record.yaml_text.as_deref(), Some(WORKFLOW_YAML));
        for _ in 0..2 {
            let (status, listed) = fixture
                .request("GET", "/groups/new-group/sessions", Value::Null)
                .await;
            assert_eq!(status, StatusCode::OK, "{listed}");
            assert_eq!(listed["items"], json!([]));
        }
        assert!(fixture.notifications.0.lock().await.is_empty());
        assert!(fixture.delivery.0.lock().await.is_empty());
        assert!(
            fixture
                .sessions
                .list_by_group("new-group", None, 0, 20, None, None)
                .await
                .unwrap()
                .is_empty()
        );

        let (status, session) = fixture
            .request(
                "POST",
                "/groups/new-group/sessions",
                json!({
                    "session_title": "Start workflow", "input": {"task": "Write an answer"}
                }),
            )
            .await;
        assert_eq!(status, StatusCode::CREATED, "{session}");
        assert_eq!(session["session_kind"], "service_invocation");
        let sid = session["session_id"].as_str().unwrap();
        let run = fixture
            .collaboration
            .get_run_by_session_id(sid)
            .await
            .unwrap()
            .unwrap();
        assert_eq!(run.definition_id, definition.id);
        assert_eq!(run.input, json!({"task": "Write an answer"}));
        assert_eq!(run.status, bcs_service_api::StateMachineRunStatus::Running);
        assert_eq!(fixture.delivery.0.lock().await.len(), 1);
        assert!(fixture.notifications.0.lock().await.is_empty());
    }
}

#[tokio::test]
async fn state_machine_default_session_creation_still_respects_start_initial_run() {
    for start_initial_run in [None, Some(false), Some(true)] {
        let fixture = Fixture::new().await;
        let mut request = state_machine_request();
        request
            .as_object_mut()
            .unwrap()
            .remove("create_initial_session");
        if let Some(start) = start_initial_run {
            request["start_initial_run"] = json!(start);
        }
        let (status, created) = fixture.request("POST", "/groups", request).await;
        assert_eq!(status, StatusCode::OK, "{created}");
        let sid = created["session_id"].as_str().unwrap();
        assert!(fixture.sessions.get(sid).await.unwrap().is_some());
        let run = fixture
            .collaboration
            .get_run_by_session_id(sid)
            .await
            .unwrap();
        assert_eq!(run.is_some(), start_initial_run.unwrap_or(true));
        assert_eq!(
            fixture.delivery.0.lock().await.len(),
            usize::from(start_initial_run.unwrap_or(true))
        );
    }
}

#[tokio::test]
async fn inline_event_subscriptions_require_initial_session_for_every_normal_strategy() {
    for strategy in ["chat", "manager_worker", "state_machine"] {
        let fixture = Fixture::new().await;
        let mut request = if strategy == "state_machine" {
            state_machine_request()
        } else {
            group_request(strategy)
        };
        request["event_subscriptions"] = json!([{
            "name": "events", "event_filters": ["group.*"],
            "payload": {"mode": "metadata_only"},
            "sink": {"type": "webhook", "url": "https://example.com/events"}
        }]);
        let (status, error) = fixture.request("POST", "/groups", request).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{error}");
        assert!(error.to_string().contains("create_initial_session"));
        assert!(fixture.groups.get("new-group").await.is_none());
        assert!(
            GroupRuntimeBindingRepoPort::get(&*fixture.collaboration, "new-group")
                .await
                .unwrap()
                .is_none()
        );
        assert!(
            fixture
                .sessions
                .list_by_group("new-group", None, 0, 20, None, None)
                .await
                .unwrap()
                .is_empty()
        );
        assert!(fixture.delivery.0.lock().await.is_empty());
    }
}

#[tokio::test]
async fn sessionless_state_machine_still_validates_yaml_before_persistence() {
    let fixture = Fixture::new().await;
    let mut request = state_machine_request();
    request["collaboration_definition_yaml"] = json!("name: Invalid definition");
    let (status, error) = fixture.request("POST", "/groups", request).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{error}");
    assert!(
        error
            .to_string()
            .contains("invalid collaboration_definition_yaml")
    );
    assert!(fixture.groups.get("new-group").await.is_none());
}

#[tokio::test]
async fn session_chat_denies_foreign_human_before_enrollment_and_runtime_consumption() {
    use bcs_service_api::{ProviderRepoPort, StartStateMachineRunCommand, AuthenticatedHumanCaller,
        HandleSessionHumanInputCommand, HumanResponseSource, CollaborationRuntimeError,
        CreateOrReactivateCommand, NewSessionParams};
    let fixture = Fixture::with_provider_scope(true).await;
    let (status, created) = fixture.request("POST", "/groups", group_request("chat")).await;
    assert_eq!(status, StatusCode::OK, "{created}");
    let yaml = r#"
api_version: bcs.collaboration/v1
id: scope_review
version: 1
name: Scope Review
participants: {}
runtime:
  kind: state_machine
  state_machine:
    version: 1
    graph_mode: acyclic
    nodes:
      review:
        kind: human_input
        display_name: Review
        instruction: Review this request.
        node_timeout_ms: 60000
"#;
    let started = fixture.runtime.start_state_machine_run(StartStateMachineRunCommand {
        group_id: "new-group".into(), session_id: None, definition_yaml: Some(yaml.into()), definition: None,
        definition_ref: None, participant_bindings: None, opening_message_override: None, input: json!({}),
        caller_id: Some("human_alice".into()), authenticated_human: Some(AuthenticatedHumanCaller {
            actor_id: "human_alice".into(), display_name: None,
        }),
        caller_association: None,
    }).await.unwrap();
    let sid = started.view.run.session_id;
    fixture.sessions.add_participant(&sid, Participant::human("human_bob", bcs_service_api::ParticipantRole::Observer)).await.unwrap();
    let providers = fixture.providers.as_ref().unwrap();
    let mut config: Value = serde_json::from_str(&providers.get_provider("local").await.unwrap().unwrap().config).unwrap();
    config["collaboration_scope"] = json!("same_owner");
    providers.update_provider_metadata("local", None,
        Some(&config.to_string()), None, 2).await.unwrap();
    let before = StateMachineRunRepoPort::get_run(&*fixture.collaboration, &started.view.run.run_id).await.unwrap().unwrap();
    assert!(matches!(fixture.runtime.handle_session_human_input(HandleSessionHumanInputCommand {
        group_id: "new-group".into(), session_id: Some(sid.clone()), caller_actor_id: "human_bob".into(),
        content: "approve".into(), source: HumanResponseSource::Http, caller_ingress: None,
    }).await, Err(CollaborationRuntimeError::Forbidden(_))));
    let response = fixture.app.clone().oneshot(Request::builder().method("POST").uri(format!("/sessions/{sid}/chat"))
        .header("content-type", "application/json").body(Body::from(json!({"message":"approve"}).to_string())).unwrap()).await.unwrap();
    assert_eq!(response.status(), StatusCode::FORBIDDEN);
    let after = StateMachineRunRepoPort::get_run(&*fixture.collaboration, &started.view.run.run_id).await.unwrap().unwrap();
    assert_eq!(after.status, before.status);
    let fresh = fixture.sessions.create_or_reactivate(CreateOrReactivateCommand {
        group_id: "new-group".into(), session_id: None, params: NewSessionParams {
            participants: fixture.groups.get("new-group").await.unwrap().participants,
            caller_id: Some("human_alice".into()), ..Default::default()
        },
    }).await.unwrap().session;
    let notifications_before = fixture.notifications.0.lock().await.len();
    let response = fixture.app.clone().oneshot(Request::builder().method("POST").uri(format!("/sessions/{}/chat", fresh.id))
        .header("content-type", "application/json").body(Body::from(json!({"message":"hello"}).to_string())).unwrap()).await.unwrap();
    assert_eq!(response.status(), StatusCode::FORBIDDEN);
    assert!(!fixture.sessions.get(&fresh.id).await.unwrap().unwrap().participants.iter().any(|p| p.bot_uuid == "human_bob"));
    assert_eq!(fixture.notifications.0.lock().await.len(), notifications_before);
}
