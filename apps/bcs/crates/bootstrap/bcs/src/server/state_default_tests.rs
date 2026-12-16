use super::*;
use tower::ServiceExt;

#[test]
fn coverage_memory_workbench_composes_group_and_session_lifecycle_without_external_services() {
    const NAME: &str = "server::state_default_tests::coverage_memory_workbench_composes_group_and_session_lifecycle_without_external_services";
    const CHILD: &str = "BCS_WORKBENCH_REGRESSION_CHILD";
    if std::env::var_os(CHILD).is_none() {
        let dir = tempfile::tempdir().unwrap();
        let output = std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", NAME, "--nocapture"]).current_dir(dir.path()).env(CHILD, "1")
            .env("AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE", "test-default-principal-signing-key")
            .env("BCS_SECRET_BCN_GROUP_SESSION_WS_JWT", "test-default-session-signing-key-32bytes")
            .output().unwrap();
        assert!(output.status.success(), "isolated workbench test failed: {}\n{}", String::from_utf8_lossy(&output.stdout), String::from_utf8_lossy(&output.stderr));
        return;
    }
    tokio::runtime::Builder::new_current_thread().enable_all().build().unwrap().block_on(async {
        use bcs_service_api::{BotCapabilities, GroupCreateCommand, HumanMentionNotifyMode, NewSessionParams, SessionKind, CreateOrReactivateCommand, SessionStatus};
        let data = tempfile::tempdir().unwrap();
        let config = BcsConfig { bots_base_dir: data.path().join("bots"), ..BcsConfig::default() };
        let state = Arc::new(BcsServerState::memory_for_config(config));
        let debug = format!("{state:?}");
        assert!(debug.contains("<redacted>"));
        for bot in ["driver", "worker"] {
            state.services.registry.register(bot.into(), BotCapabilities { name: Some(bot.into()), visibility: "public".into(), ..Default::default() }).await.unwrap();
        }
        let group = state.services.group_management.create_group(GroupCreateCommand { catalog_labels:Default::default(),
            group_id: Some("workbench-regression".into()), caller_actor_id: Some("driver".into()), driver_bot_id: "driver".into(),
            label: Some("Regression".into()), topic: None, context: None, opening_message: None, create_initial_session: false,
            human_mention_notify_mode: HumanMentionNotifyMode::None, routing_policy: None, participants: Vec::new(),
            member_bot_ids: vec!["worker".into()], group_kind: None, group_strategy: None, originator: None, visibility: None, support_a2a: false, provisioning: false,
        }).await.unwrap();
        assert_eq!(group.driver_bot_id, "driver");
        let created = state.services.session_management.create_or_reactivate(CreateOrReactivateCommand {
            group_id: group.group_id.clone(), session_id: None,
            params: NewSessionParams { session_kind: SessionKind::ServiceInvocation, ..Default::default() },
        }).await.unwrap();
        assert!(created.created);
        let completed = state.services.session_management.complete_if_running(&created.session.id, Some(serde_json::json!("result")), None).await.unwrap().unwrap();
        assert_eq!(completed.status, SessionStatus::Completed);
        assert!(state.services.session_management.complete_if_running(&created.session.id, None, None).await.unwrap().is_none());
        let resumed = state.services.session_management.create_or_reactivate(CreateOrReactivateCommand {
            group_id: group.group_id, session_id: Some(created.session.id), params: NewSessionParams::default(),
        }).await.unwrap();
        assert!(!resumed.created); assert_eq!(resumed.session.activation_count, 2);
        assert_eq!(resumed.session.status, SessionStatus::Running);
        let http = crate::http_adapter::build_http_app_state(state).await;
        let app = bcs_http::router::build_router(http);
        for (uri, expected) in [("/health", StatusCode::OK), ("/collaboration/templates/missing", StatusCode::NOT_FOUND)] {
            let response = app.clone().oneshot(Request::builder().uri(uri).body(Body::empty()).unwrap()).await.unwrap();
            assert_eq!(response.status(), expected, "{uri}");
        }
    });
}

#[tokio::test]
async fn default_memory_composition_serves_health_and_requires_a_bot_caller() {
    // Default composition reads deployment secrets and relative runtime paths.
    // Isolate them in a child instead of mutating the test process environment.
    const CHILD: &str = "BCS_DEFAULT_COMPOSITION_TEST_CHILD";
    if std::env::var_os(CHILD).is_none() {
        let dir = tempfile::tempdir().unwrap();
        let status = std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "server::state_default_tests::default_memory_composition_serves_health_and_requires_a_bot_caller", "--nocapture"])
            .current_dir(dir.path())
            .env(CHILD, "1")
            .env("AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE", "test-default-principal-signing-key")
            .env("BCS_SECRET_BCN_GROUP_SESSION_WS_JWT", "test-default-session-signing-key-32bytes")
            .status().unwrap();
        assert!(status.success(), "isolated default composition failed: {status}");
        return;
    }
    let dir = tempfile::tempdir().unwrap();
    let config = BcsConfig { bots_base_dir: dir.path().join("bots"), ..BcsConfig::default() };
    let state = Arc::new(BcsServerState::memory_for_config(config));
    let http = crate::http_adapter::build_http_app_state(state).await;
    let app = bcs_http::router::build_router(http);
    for (uri, expected) in [
        ("/health", StatusCode::OK),
        ("/bots", StatusCode::UNAUTHORIZED),
        ("/bots/missing", StatusCode::UNAUTHORIZED),
    ] {
        let response = app.clone().oneshot(Request::builder().uri(uri)
            .body(Body::empty()).unwrap()).await.unwrap();
        assert_eq!(response.status(), expected, "{uri}");
    }
}

#[tokio::test]
async fn create_session_with_retired_driver_returns_404_without_leaving_sessions() {
    use bcs_service_api::{Group, GroupStrategy, Participant, ParticipantRole};

    let dir = tempfile::tempdir().unwrap();
    let mut config = BcsConfig {
        bots_base_dir: dir.path().into(),
        ..Default::default()
    };
    config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
    let server = BcsServer::new_allowing_private_outbound_for_tests(config);
    let services = &server.state.services;
    services
        .registry
        .register("retired".into(), Default::default())
        .await
        .unwrap();
    let mut group = Group::new(
        "group-4744",
        "retired",
        vec![
            Participant::bot("retired", ParticipantRole::Driver),
            Participant::human("human_member", ParticipantRole::Observer),
        ],
    );
    group.group_strategy = GroupStrategy::StateMachine;
    services.group.upsert(group).await.unwrap();
    assert!(services.registry.soft_delete("retired").await);

    assert_rejected_without_sessions(&server).await;
}

async fn assert_rejected_without_sessions(server: &BcsServer) {
    use axum::body::to_bytes;
    use jsonwebtoken::{Algorithm, EncodingKey, Header, encode};
    let services = &server.state.services;
    let router = server.build_router().await.unwrap();
    let mut header = Header::new(Algorithm::HS256);
    header.kid = Some("bare".into());
    let now = chrono::Utc::now().timestamp();
    let token = encode(&header, &serde_json::json!({
        "iss":"gateway", "aud":"bcs", "iat":now-1, "exp":now+60,
        "principals":[{"type":"user", "tenant":"local", "subject":{"id":"member", "username":"member", "tenant_id":"local"}}]
    }), &EncodingKey::from_secret(
        crate::api_auth_wiring::TEST_GATEWAY_PRINCIPAL_SIGNING_KEY.as_bytes(),
    )).unwrap();
    for _ in 0..2 {
        let response = router
            .clone()
            .oneshot(
                Request::post("/openapi/v1/collaboration/groups/group-4744/sessions")
                    .header("content-type", "application/json")
                    .header("x-avernet-principal", &token)
                    .body(Body::from("{}"))
                    .unwrap(),
            )
            .await
            .unwrap();
        let status = response.status();
        let envelope: serde_json::Value =
            serde_json::from_slice(&to_bytes(response.into_body(), 8192).await.unwrap()).unwrap();
        assert_eq!(status, StatusCode::NOT_FOUND, "{envelope}");
        assert_eq!(envelope["data"]["error_code"], "bot_not_found");
    }
    assert!(
        services
            .session_management
            .list_by_group("group-4744", None, 0, 1, None, None)
            .await
            .unwrap()
            .is_empty()
    );
}

#[tokio::test]
async fn retired_initial_worker_does_not_create_sessions() {
    use bcs_service_api::{Group, GroupStrategy, Participant, ParticipantRole};

    let dir = tempfile::tempdir().unwrap();
    let mut config = BcsConfig {
        bots_base_dir: dir.path().into(),
        ..Default::default()
    };
    config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
    let server = BcsServer::new_allowing_private_outbound_for_tests(config);
    let services = &server.state.services;
    services
        .registry
        .register("retired".into(), Default::default())
        .await
        .unwrap();
    let mut group = Group::new(
        "group-4744",
        "live-driver",
        vec![
            Participant::bot("retired", ParticipantRole::Consultant),
            Participant::bot("live-driver", ParticipantRole::Driver),
            Participant::human("human_member", ParticipantRole::Observer),
        ],
    );
    group.group_strategy = GroupStrategy::StateMachine;
    services.group.upsert(group).await.unwrap();
    services
        .registry
        .register("live-driver".into(), Default::default())
        .await
        .unwrap();
    services
        .collaboration_runtime
        .configure_group_runtime(bcs_service_api::ConfigureGroupRuntimeCommand {
            group_id: "group-4744".into(),
            definition_yaml: Some(
                r#"api_version: bcs.collaboration/v1
id: retired-initial-worker
version: 1
name: Initial worker registration
participants:
  worker:
    bot_id: retired
runtime:
  kind: state_machine
  state_machine:
    version: 1
    nodes:
      step:
        kind: bot_task
        display_name: Step
        assignee:
          type: bot_binding
          binding: worker
        instruction: Do the work.
        final_output: true
"#
                .into(),
            ),
            definition: None,
            definition_ref: None,
            participant_bindings: Default::default(),
            auto_start_on_service_invocation: true,
        })
        .await
        .unwrap();
    assert!(services.registry.soft_delete("retired").await);

    assert_rejected_without_sessions(&server).await;
}
