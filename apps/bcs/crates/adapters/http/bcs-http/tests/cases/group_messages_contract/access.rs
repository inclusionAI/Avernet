use super::*;

#[tokio::test]
async fn delivery_query_preserves_bot_precedence_and_raw_success_for_both_callers() {
    let (app, _, _, _, _, _, flow, _) = build_group_app().await;
    for bearer in [None, Some("Bearer intruder-token")] {
        let mut request = Request::post("/openapi/v1/collaboration/sessions/s/message-deliveries/query")
            .header("content-type", "application/json");
        if let Some(token) = bearer {
            request = request.header("authorization", token);
        }
        let response = app.clone().oneshot(request.body(Body::from(r#"{"message_ids":["m"]}"#)).unwrap()).await.unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        let body = to_bytes(response.into_body(), 4096).await.unwrap();
        assert_eq!(serde_json::from_slice::<Value>(&body).unwrap(), serde_json::json!([]));
    }
    let callers = flow.delivery_callers.lock().await;
    assert!(matches!(&callers[..], [CallerContext::Human(human), CallerContext::Bot(bot)]
        if human.actor_id == "human_123" && bot.bot_uuid == "intruder-bot"));
}

#[tokio::test]
async fn collaboration_delivery_routes_require_authenticated_caller() {
    let (app, ..) = build_group_app_with_identity(Arc::new(NoUserIdentity)).await;
    for (method, path, body) in [
        ("GET", "/openapi/v1/collaboration/messages/m/deliveries?session_id=group-1:abcdef12", ""),
        ("POST", "/openapi/v1/collaboration/sessions/group-1:abcdef12/message-deliveries/query", r#"{"message_ids":["m"]}"#),
        ("POST", "/openapi/v1/collaboration/messages/m/deliveries/d/cancel", r#"{"session_id":"group-1:abcdef12"}"#),
        ("POST", "/openapi/v1/collaboration/messages/m/deliveries/cancel", r#"{"session_id":"group-1:abcdef12"}"#),
        ("POST", "/openapi/v1/collaboration/messages/m/deliveries/d/resolve", r#"{"session_id":"group-1:abcdef12","expected_state_version":3,"resolution":"confirmed_not_sent","reason":"verified"}"#),
    ] {
        let response = app.clone().oneshot(Request::builder().method(method).uri(path)
            .extension(bcs_network_tracing::HttpServerTraceId("delivery-trace".into()))
            .header("x-request-id", "delivery-request")
            .header("content-type", "application/json").body(Body::from(body)).unwrap()).await.unwrap();
        assert_eq!(response.status(), StatusCode::UNAUTHORIZED, "{method} {path}");
        let json: Value = serde_json::from_slice(&to_bytes(response.into_body(), 4096).await.unwrap()).unwrap();
        assert_eq!(json["data"]["error_code"], "unauthenticated");
        assert_eq!(json["code"], 40100);
        assert_eq!(json["request_id"], "delivery-request");
        assert_eq!(json["traceId"], "delivery-trace");
    }
}

#[tokio::test]
async fn oversized_delivery_posts_return_a_traced_error_envelope() {
    let (app, ..) = build_group_app().await;
    // Leading JSON whitespace pushes each valid request past Axum's default 2 MiB limit.
    let padding = " ".repeat(2 * 1024 * 1024);
    for (path, body) in [
        ("/openapi/v1/collaboration/sessions/s/message-deliveries/query", r#"{"message_ids":["m"]}"#),
        ("/openapi/v1/collaboration/messages/m/deliveries/d/cancel", r#"{"session_id":"s"}"#),
        ("/openapi/v1/collaboration/messages/m/deliveries/cancel", r#"{"session_id":"s"}"#),
        ("/openapi/v1/collaboration/messages/m/deliveries/d/resolve",
            r#"{"session_id":"s","expected_state_version":3,"resolution":"confirmed_not_sent","reason":"verified"}"#),
    ] {
        let request = Request::post(path)
            .header("content-type", "application/json")
            .header("x-request-id", "delivery-request")
            .extension(bcs_network_tracing::HttpServerTraceId("delivery-trace".into()))
            .body(Body::from(format!("{padding}{body}"))).unwrap();
        let response = app.clone().oneshot(request).await.unwrap();
        assert_eq!(response.status(), StatusCode::PAYLOAD_TOO_LARGE, "{path}");
        let body = to_bytes(response.into_body(), 4096).await.unwrap();
        let json: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(json["code"], 41300);
        assert_eq!(json["data"]["error_code"], "payload_too_large");
        assert_eq!(json["request_id"], "delivery-request");
        assert_eq!(json["traceId"], "delivery-trace");
    }
}

#[tokio::test]
async fn delivery_query_and_cancel_report_public_errors_and_ingress_ids() {
    let (app, _, _, _, _, _, flow, _) = build_group_app().await;
    let query = "/openapi/v1/collaboration/sessions/s/message-deliveries/query";
    let cancel = "/openapi/v1/collaboration/messages/m/deliveries/cancel";
    for (path, body, error, status, code) in [
        (query, "{", None, 400, "invalid_request"),
        (query, r#"{"message_ids":["m"]}"#, Some(ServiceError::Unauthorized("private detail".into())), 401, "unauthenticated"),
        (query, r#"{"message_ids":["m"]}"#, Some(ServiceError::InvalidOperation { message: "private detail".into(), request_id: None }), 400, "invalid_request"),
        (query, r#"{"message_ids":["m"]}"#, Some(ServiceError::InternalError("private detail".into())), 503, "service_unavailable"),
        (query, r#"{"message_ids":["m"]}"#, Some(ServiceError::Forbidden("private detail".into())), 403, "forbidden"),
        (query, r#"{"message_ids":["m"]}"#, Some(ServiceError::SessionNotFound("s".into())), 404, "session_not_found"),
        (query, r#"{"message_ids":["m"]}"#, Some(ServiceError::GroupNotFound("g".into())), 404, "group_not_found"),
        (cancel, r#"{"session_id":"s"}"#, Some(ServiceError::Conflict("private detail".into())), 409, "conflict"),
    ] {
        *flow.next_delivery_error.lock().await = error;
        let request = Request::post(path).header("content-type", "application/json")
            .header("x-request-id", "request-1")
            .extension(bcs_network_tracing::HttpServerTraceId("trace-1".into()))
            .body(Body::from(body)).unwrap();
        let response = app.clone().oneshot(request).await.unwrap();
        assert_eq!(response.status(), status);
        let json: Value = serde_json::from_slice(&to_bytes(response.into_body(), 4096).await.unwrap()).unwrap();
        assert_eq!(json["data"]["error_code"], code);
        assert_eq!(json["code"], u32::from(status) * 100);
        assert_eq!(json["request_id"], "request-1");
        assert_eq!(json["traceId"], "trace-1");
        assert!(!json.to_string().contains("private detail"));
    }
}

#[tokio::test]
async fn delivery_posts_map_bad_content_type_and_invalid_json_fields_to_400_envelope() {
    let (app, ..) = build_group_app().await;
    let query = "/openapi/v1/collaboration/sessions/s/message-deliveries/query";
    let cancel = "/openapi/v1/collaboration/messages/m/deliveries/cancel";
    let resolve = "/openapi/v1/collaboration/messages/m/deliveries/d/resolve";
    for (path, content_type, body) in [
        // Formerly 415 Unsupported Media Type from raw Axum Json<T>.
        (query, Some("text/plain"), r#"{"message_ids":["m"]}"#),
        (cancel, None, r#"{"session_id":"s"}"#),
        // Formerly 422 Unprocessable Entity (unknown field, missing required field, wrong field type).
        (query, Some("application/json"), r#"{"message_ids":["m"],"unknown_field":true}"#),
        (cancel, Some("application/json"), r#"{}"#),
        (resolve, Some("application/json"), r#"{"session_id":"s","expected_state_version":"bad","resolution":"confirmed_not_sent","reason":"verified"}"#),
    ] {
        let mut builder = Request::post(path)
            .header("x-request-id", "delivery-req")
            .extension(bcs_network_tracing::HttpServerTraceId("delivery-trace".into()));
        if let Some(ct) = content_type {
            builder = builder.header("content-type", ct);
        }
        let response = app.clone().oneshot(builder.body(Body::from(body)).unwrap()).await.unwrap();
        assert_eq!(response.status(), StatusCode::BAD_REQUEST, "{path} {content_type:?} {body}");
        let json: Value = serde_json::from_slice(&to_bytes(response.into_body(), 4096).await.unwrap()).unwrap();
        assert_eq!(json["code"], 40000);
        assert_eq!(json["data"]["error_code"], "invalid_request");
        assert_eq!(json["request_id"], "delivery-req");
        assert_eq!(json["traceId"], "delivery-trace");
    }
}

#[tokio::test]
async fn session_messages_without_identity_returns_unauthorized() {
    let (
        app,
        _group_store,
        _routing,
        _bot_delivery,
        _frontend_delivery,
        _bot_request,
        _message_flow,
        group_message_history,
    ) = build_group_app_with_identity(Arc::new(NoUserIdentity)).await;

    let response = app
        .oneshot(
            Request::builder()
                .method("GET")
                .uri("/sessions/group-1:abcdef12/messages")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    assert!(group_message_history.session_calls.lock().await.is_empty());
}
async fn scoped_session_history_app(
    strategy: GroupStrategy,
    scope: bcs_domain::MessageViewScope,
) -> (
    axum::Router,
    Arc<RecordingGroupMessageHistory>,
    Arc<RecordingStateMachineHistoryRuntime>,
    TempDir,
) {
    let temp_dir = TempDir::new().unwrap();
    let registry = Arc::new(BotCore::with_base_dir(temp_dir.path().to_path_buf()));
    for (bot_id, owner) in [
        ("owner-bot", "123"),
        ("other-bot", "456"),
        ("outside-bot", "123"),
    ] {
        registry.register(bot_id.to_string(), BotCapabilities::default()).await.unwrap();
        registry.save_created_by(bot_id, owner, true).await.unwrap();
    }
    let mut human = Participant::human("human_123", ParticipantRole::Observer);
    human.message_view_scope = scope;
    let participants = vec![
        Participant::bot("owner-bot", ParticipantRole::Driver),
        Participant::bot("other-bot", ParticipantRole::Consultant),
        human,
        Participant::human("human_456", ParticipantRole::Observer),
    ];
    let mut group = Group::new("scoped-group", "owner-bot", participants.clone());
    group.group_strategy = strategy;
    group.status = GroupStatus::Active;
    let group_store = Arc::new(GroupStore::new());
    group_store.upsert(group).await.unwrap();
    let session = test_session("scoped-group:abcdef12", "scoped-group", participants);
    let history = Arc::new(RecordingGroupMessageHistory::default());
    let runtime = Arc::new(RecordingStateMachineHistoryRuntime {
        calls: Mutex::new(Vec::new()),
        human_views: Mutex::new(Vec::new()),
        result: SessionHistoryResult {
            session_id: session.id.clone(),
            messages: rich_session_messages(),
            limit: 20,
            before: None,
            next_before: None,
        },
    });
    let mut services = Services::noop();
    services.bot_query = Arc::new(bcs_bot::Bot::new(registry.clone(), Arc::new(NoopEdgeGrantRepo)));
    services.registry = registry;
    services.group = group_store;
    services.session_management = Arc::new(StaticSessionManagement::new(session));
    services.group_message_history = history.clone();
    services.collaboration_runtime = runtime.clone();
    // LIVE authority chain mirroring the fixture
    // `created_by` rows (bot-authority plan Task 6.5):
    // the adapter probes consult it instead of
    // `list_bots_by_creator`.
    let authority = bcs_test_support::lazy_authority_chain().hook;
    authority.seed_owner("owner-bot", "123");
    authority.seed_owner("other-bot", "456");
    authority.seed_owner("outside-bot", "123");
    services.bot_authority_hook = authority;
    let app = build_router(HttpAppState::new(services).with_user_identity(Arc::new(
        ChainUserIdentityPort::new(static_auth_chain("123", "Owner")),
    )));
    (app, history, runtime, temp_dir)
}

#[tokio::test]
async fn session_messages_bot_view_is_independent_of_human_scope() {
    for strategy in [GroupStrategy::Chat, GroupStrategy::ManagerWorker, GroupStrategy::StateMachine] {
        for scope in [bcs_domain::MessageViewScope::Full, bcs_domain::MessageViewScope::Participant] {
            let (app, history, runtime, _temp_dir) = scoped_session_history_app(strategy, scope).await;
            let response = app.oneshot(
                Request::builder()
                    .uri("/sessions/scoped-group:abcdef12/messages?view_bot_id=owner-bot&limit=20")
                    .body(Body::empty()).unwrap(),
            ).await.unwrap();
            assert_eq!(response.status(), StatusCode::OK, "{strategy:?}, {scope:?}");
            let body = to_bytes(response.into_body(), usize::MAX).await.unwrap();
            assert_eq!(serde_json::from_slice::<Value>(&body).unwrap(),
                serde_json::to_value(rich_session_messages()).unwrap());
            assert!(runtime.human_views.lock().await.is_empty(), "Bot tab must not use Human projection");
            if strategy == GroupStrategy::StateMachine {
                assert!(history.session_calls.lock().await.is_empty());
                assert_eq!(runtime.calls.lock().await.len(), 1);
            } else {
                let calls = history.session_calls.lock().await;
                assert_eq!(calls.len(), 1);
                assert_eq!(calls[0].view_bot_id.as_deref(), Some("owner-bot"));
                assert!(runtime.calls.lock().await.is_empty(), "Bot tab must not merge Human snapshots");
            }
        }
    }
}

#[tokio::test]
async fn session_messages_explicit_view_requires_owned_session_bot() {
    for strategy in [GroupStrategy::Chat, GroupStrategy::ManagerWorker, GroupStrategy::StateMachine] {
        for scope in [bcs_domain::MessageViewScope::Full, bcs_domain::MessageViewScope::Participant] {
            let (app, history, runtime, _temp_dir) = scoped_session_history_app(strategy, scope).await;
            for actor in ["other-bot", "outside-bot", "missing-bot", "human_456"] {
                let response = app.clone().oneshot(
                    Request::builder()
                        .uri(format!("/sessions/scoped-group:abcdef12/messages?view_bot_id={actor}&limit=20"))
                        .body(Body::empty()).unwrap(),
                ).await.unwrap();
                assert_eq!(response.status(), StatusCode::FORBIDDEN, "{strategy:?}, {scope:?}, {actor}");
            }
            assert!(history.session_calls.lock().await.is_empty());
            assert!(runtime.calls.lock().await.is_empty());
        }
    }
}
#[tokio::test]
async fn state_machine_session_messages_non_session_human_returns_forbidden() {
    let mut group = Group::new(
        "sm-group-human-forbidden",
        "driver-bot",
        vec![Participant::bot("driver-bot", ParticipantRole::Driver)],
    );
    group.group_strategy = GroupStrategy::StateMachine;
    group.status = GroupStatus::Active;
    let group_store = Arc::new(GroupStore::new());
    group_store.upsert(group).await.unwrap();

    let session = test_session(
        "sm-group-human-forbidden:abcdef12",
        "sm-group-human-forbidden",
        vec![Participant::bot("driver-bot", ParticipantRole::Driver)],
    );
    let collaboration_runtime = Arc::new(RecordingStateMachineHistoryRuntime {
        calls: Mutex::new(Vec::new()),
        human_views: Mutex::new(Vec::new()),
        result: SessionHistoryResult {
            session_id: session.id.clone(),
            messages: vec![],
            limit: 20,
            before: None,
            next_before: None,
        },
    });
    let mut services = Services::noop();
    services.group = group_store;
    services.session_management = Arc::new(StaticSessionManagement::new(session));
    services.collaboration_runtime = collaboration_runtime.clone();
    // LIVE authority chain with NO seeded edges: the
    // intruding Human controls nothing.
    services.bot_authority_hook = bcs_test_support::lazy_authority_chain().hook;
    let app = build_router(HttpAppState::new(services).with_user_identity(Arc::new(
        ChainUserIdentityPort::new(static_auth_chain("456", "Intruder")),
    )));

    let response = app
        .oneshot(
            Request::builder()
                .method("GET")
                .uri("/sessions/sm-group-human-forbidden:abcdef12/messages?limit=20")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::FORBIDDEN);
    assert!(collaboration_runtime.calls.lock().await.is_empty());
}

#[tokio::test]
async fn state_machine_session_messages_group_only_bot_returns_forbidden() {
    let temp_dir = TempDir::new().unwrap();
    let registry = Arc::new(BotCore::with_base_dir(temp_dir.path().to_path_buf()));
    registry
        .register(
            "driver-bot".to_string(),
            BotCapabilities {
                name: Some("Driver".to_string()),
                visibility: "public".to_string(),
                ..BotCapabilities::default()
            },
        )
        .await
        .unwrap();
    registry
        .register(
            "intruder-bot".to_string(),
            BotCapabilities {
                name: Some("Intruder".to_string()),
                visibility: "public".to_string(),
                ..BotCapabilities::default()
            },
        )
        .await
        .unwrap();
    registry
        .store_token_mapping("intruder-token".to_string(), "intruder-bot".to_string())
        .await;

    let mut group = Group::new(
        "sm-group-bot-forbidden",
        "driver-bot",
        vec![
            Participant::bot("driver-bot", ParticipantRole::Driver),
            Participant::bot("intruder-bot", ParticipantRole::Observer),
        ],
    );
    group.group_strategy = GroupStrategy::StateMachine;
    group.status = GroupStatus::Active;
    let group_store = Arc::new(GroupStore::new());
    group_store.upsert(group).await.unwrap();

    let session = test_session(
        "sm-group-bot-forbidden:abcdef12",
        "sm-group-bot-forbidden",
        vec![Participant::bot("driver-bot", ParticipantRole::Driver)],
    );
    let collaboration_runtime = Arc::new(RecordingStateMachineHistoryRuntime {
        calls: Mutex::new(Vec::new()),
        human_views: Mutex::new(Vec::new()),
        result: SessionHistoryResult {
            session_id: session.id.clone(),
            messages: vec![],
            limit: 20,
            before: None,
            next_before: None,
        },
    });
    let mut services = Services::noop();
    services.registry = registry;
    services.group = group_store;
    services.session_management = Arc::new(StaticSessionManagement::new(session));
    services.collaboration_runtime = collaboration_runtime.clone();
    let app =
        build_router(HttpAppState::new(services).with_user_identity(Arc::new(NoUserIdentity)));

    let response = app
        .oneshot(
            Request::builder()
                .method("GET")
                .uri("/sessions/sm-group-bot-forbidden:abcdef12/messages?limit=20")
                .header("authorization", "Bearer intruder-token")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::FORBIDDEN);
    assert!(collaboration_runtime.calls.lock().await.is_empty());
}

#[tokio::test]
async fn state_machine_session_messages_without_identity_returns_unauthorized() {
    let mut group = Group::new(
        "sm-group-no-auth",
        "driver-bot",
        vec![Participant::bot("driver-bot", ParticipantRole::Driver)],
    );
    group.group_strategy = GroupStrategy::StateMachine;
    group.status = GroupStatus::Active;
    let group_store = Arc::new(GroupStore::new());
    group_store.upsert(group).await.unwrap();

    let session = test_session(
        "sm-group-no-auth:abcdef12",
        "sm-group-no-auth",
        vec![Participant::bot("driver-bot", ParticipantRole::Driver)],
    );
    let collaboration_runtime = Arc::new(RecordingStateMachineHistoryRuntime {
        calls: Mutex::new(Vec::new()),
        human_views: Mutex::new(Vec::new()),
        result: SessionHistoryResult {
            session_id: session.id.clone(),
            messages: vec![],
            limit: 20,
            before: None,
            next_before: None,
        },
    });
    let mut services = Services::noop();
    services.group = group_store;
    services.session_management = Arc::new(StaticSessionManagement::new(session));
    services.collaboration_runtime = collaboration_runtime.clone();
    let app =
        build_router(HttpAppState::new(services).with_user_identity(Arc::new(NoUserIdentity)));

    let response = app
        .oneshot(
            Request::builder()
                .method("GET")
                .uri("/sessions/sm-group-no-auth:abcdef12/messages?limit=20")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    assert!(collaboration_runtime.calls.lock().await.is_empty());
}
