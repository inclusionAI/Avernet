use super::*;
use bcs_service_api::{WsCloseReason, WsErrorKind, WsLifecycleInstrumentationHook, WsPeer};

#[tokio::test]
async fn unexpected_frontend_frames_are_ignored_with_correlated_warnings() {
    let state = new_state();
    let (tx, mut rx) = mpsc::channel(8);
    let mut connection = WebClientConnectionState::default();
    let _protected_rx = connection.open_protected_queue();
    let frames = [
        (BcsFrame::Response(ResponseFrame::ok("unexpected-response", serde_json::json!({}))), "Unexpected ResponseFrame from frontend client"),
        (BcsFrame::Event(bcs_protocol::EventFrame::new("unexpected.event", None, None)), "Unexpected EventFrame from frontend client"),
    ];
    for (frame, message) in frames {
        let (result, logs) = bcs_test_support::capture_request_logs("unexpected-web-frame", async {
            dispatch_client_frame(&state.dispatch_state, &serde_json::to_string(&frame).unwrap(), &tx,
                &mut connection, &WorkbenchConnectionAuth::UserBound { actor_id: None, caller_ingress: None }).await
        }).await;
        assert!(matches!(result.unwrap(), WebDispatchOutcome::Dispatched));
        assert!(rx.try_recv().is_err(), "unexpected client frames must not produce responses");
        assert!(connection.subscribed_sessions.is_empty());
        let warning = logs.iter().find(|event| event["fields"]["message"] == message).expect(message);
        assert_eq!(warning["level"], "WARN");
        assert_eq!(warning["fields"]["request_id"], "unexpected-web-frame");
    }
}

#[tokio::test]
async fn invalid_session_authorization_context_closes_and_logs_request_id() {
    let state = new_state();
    let (tx, mut rx) = mpsc::channel(8);
    let mut connection = WebClientConnectionState::default();
    let _protected_rx = connection.open_protected_queue();
    let auth = WorkbenchConnectionAuth::SessionBound {
        tenant: None, actor_id: "bot-not-a-human".into(), group_id: "group-web-1".into(), session_id: "session-bound-1".into(),
        caller_ingress: None,
    };
    let frame = BcsFrame::Request(RequestFrame::new("invalid-binding", "connect", Some(serde_json::json!({
        "group_id":"group-web-1", "session_id":"session-bound-1"
    }))));
    let (result, logs) = bcs_test_support::capture_request_logs("invalid-session-context", async {
        dispatch_client_frame(&state.dispatch_state, &serde_json::to_string(&frame).unwrap(), &tx, &mut connection, &auth).await
    }).await;
    assert!(matches!(result.unwrap(), WebDispatchOutcome::Close));
    let response = recv_response(&mut rx).await;
    assert_eq!(response.id, "invalid-binding");
    assert_eq!(response.error.unwrap().code, "session_access_revoked");
    assert!(connection.subscribed_sessions.is_empty());
    let warning = logs.iter().find(|event| event["fields"]["message"] == "session-bound connect is missing a valid V1 authorization context").unwrap();
    assert_eq!(warning["fields"]["request_id"], "invalid-session-context");
}

#[tokio::test]
async fn interaction_service_failures_preserve_connect_ack_and_retryable_resolution_error() {
    let state = new_state();
    *state.interactions.pending_error.lock().await = Some(bcs_service_api::ServiceError::InternalError("pending store unavailable".into()));
    let (tx, mut rx) = mpsc::channel(8);
    let mut connection = WebClientConnectionState::default();
    let _protected_rx = connection.open_protected_queue();
    let (_, logs) = bcs_test_support::capture_request_logs("interaction-failure-request", async {
        connect_session_bound(&state, &tx, &mut rx, &mut connection).await;
        assert!(rx.try_recv().is_err(), "failed replay must not fabricate an interaction event");
        *state.interactions.next_result.lock().await = Some(Err(InteractionServiceError::Internal("internal resolution store unavailable".into())));
        let frame = BcsFrame::Request(RequestFrame::new("resolve-unavailable", "interaction.resolve", Some(serde_json::json!({
            "bcsRunId":"run-diagnostic", "interactionId":"interaction-diagnostic", "idempotencyKey":"diagnostic-key", "decision":"allow_once"
        }))));
        dispatch_client_frame(&state.dispatch_state, &serde_json::to_string(&frame).unwrap(), &tx, &mut connection, &session_bound_auth()).await.unwrap();
        let response = recv_response(&mut rx).await;
        assert_eq!(response.id, "resolve-unavailable");
        assert!(!response.ok);
        let error = response.error.unwrap();
        assert_eq!(error.code, "interaction_resolve_failed");
        assert_eq!(error.message, "Interaction resolution could not be processed");
        assert!(error.retryable);
        assert_eq!(error.details.unwrap()["interactionStatus"], "pending");
        assert_eq!(state.interactions.resolves.lock().await.len(), 1);
        assert_eq!(connection.subscribed_sessions.len(), 1, "service failure must preserve subscription");
    }).await;
    // The resolution logger explicitly records `%message`; JSON retains that
    // application error under `message`, while the protocol response stays generic.
    for message in ["pending interaction replay failed after connect", "internal resolution store unavailable"] {
        let warning = logs.iter().find(|event| event["fields"]["message"] == message)
            .unwrap_or_else(|| panic!("missing warning {message}: {logs:?}"));
        assert_eq!(warning["level"], "WARN");
        assert_eq!(warning["fields"]["request_id"], "interaction-failure-request");
    }
}

#[tokio::test]
async fn frontend_socket_malformed_binary_and_abrupt_close_logs_keep_request_id() {
    use futures::SinkExt;
    use tokio_tungstenite::tungstenite::Message;
    let state = new_state();
    let registry = state.dispatch_state.frontend_connections.clone();
    let run_channels = state.dispatch_state.run_channels.clone();
    let hook = Arc::new(RecordingWsLifecycleHook::default());
    let (_, logs) = bcs_test_support::capture_request_logs("web-socket-diagnostic", async {
        let (addr, mut finished_rx, server) = spawn_web_ws_handler(
            state.dispatch_state.clone(),
            WorkbenchConnectionAuth::UserBound { actor_id: None, caller_ingress: None },
            hook.clone(),
        )
        .await;
        let (mut socket, _) = tokio_tungstenite::connect_async(format!("ws://{addr}/ws")).await.unwrap();
        // Review scenario 1 preconditions: before the disconnect the client
        // has registered real lifecycle resources on the connection — one
        // session subscription plus one run-channel registration via
        // chat.send. The disconnect cleanup must release both.
        connect_frontend_session(&mut socket).await;
        assert_eq!(registry.connection_count("session-web-1").await, 1, "connect must register the frontend session subscription");
        assert!(run_channels.is_registered("run-web-1").await, "chat.send must register the connection's run channel");
        socket.send(Message::Binary(vec![1, 2, 3].into())).await.unwrap();
        socket.send(Message::Text("{".into())).await.unwrap();
        let response = next_frontend_json(&mut socket).await;
        assert_eq!(response["ok"], false);
        assert_eq!(response["error"]["code"], "dispatch_error");
        // 不可解析帧没有请求 id 可回显：保留 legacy 占位 "error"。
        assert_eq!(response["id"], "error");
        // 可解析的 req 帧派发失败时：错误响应必须回显请求 id —— 客户端按 id
        // 等待应答，id-less 错误在 UI 侧表现为"毫无响应"（客户端永远等不到）。
        socket
            .send(Message::Text(
                r#"{"type":"req","id":"boom-123","method":"connect","params":"malformed"}"#.into(),
            ))
            .await.unwrap();
        let response = next_frontend_json(&mut socket).await;
        assert_eq!(response["ok"], false);
        assert_eq!(response["id"], "boom-123");
        assert_eq!(response["error"]["code"], "dispatch_error");
        // Drop TCP without a close frame: the EOF-shaped abrupt disconnect
        // of a page unload / network switch (review scenario 1).
        drop(socket);
        timeout(Duration::from_secs(5), &mut finished_rx).await.unwrap().unwrap();
        server.abort();
        let _ = server.await;
    }).await;
    for (message, level) in [
        ("Received unexpected binary frame", "WARN"),
        ("Frame dispatch error", "WARN"),
        // An abrupt TCP drop without a close handshake is an expected client
        // disconnect: it must be classified like the bot handler does —
        // debug-level, request-id correlated — and must NOT surface as the
        // ERROR-level "WebSocket error" alarm-record source.
        ("WebSocket connection reset without close frame", "DEBUG"),
    ] {
        let event = logs.iter().find(|event| event["fields"]["message"] == message).expect(message);
        assert_eq!(event["level"], level);
        assert_eq!(event["fields"]["request_id"], "web-socket-diagnostic");
    }
    assert!(
        !logs.iter().any(|event| event["level"] == "ERROR" && event["fields"]["message"] == "WebSocket error"),
        "abrupt client drop without close handshake must not log the ERROR-level WebSocket error record"
    );
    // Review scenario 1: verify the runtime metrics recorded through the
    // recording hook — ProtocolError error events must be zero and the
    // lifecycle close must be ClientClose exactly once; after the handler
    // drains its cleanup loop the subscription and the run channel are gone.
    let errors = hook.errors.lock().await;
    assert_eq!(
        errors.iter().filter(|(.., kind)| *kind == WsErrorKind::ProtocolError).count(),
        0,
        "an EOF-shaped disconnect must not report the ProtocolError metric, got {errors:?}"
    );
    let closes = hook.closes.lock().await;
    assert_eq!(closes.len(), 1, "one connection must report exactly one closed lifecycle event");
    assert!(
        closes.iter().any(|(.., reason)| *reason == WsCloseReason::ClientClose),
        "abrupt disconnect without close frame must close as ClientClose, got {closes:?}"
    );
    drop(closes);
    drop(errors);
    assert_eq!(registry.connection_count("session-web-1").await, 0, "the frontend subscription must be released on disconnect");
    assert!(!run_channels.is_registered("run-web-1").await, "the run channel must be unregistered on disconnect");
}

#[tokio::test]
async fn user_bound_unknown_method_preserves_protocol_error_response() {
    let state = new_state();
    let (tx, mut rx) = mpsc::channel(8);
    let mut connection_state = WebClientConnectionState::default();
    let _protected_rx = connection_state.open_protected_queue();
    let request = BcsFrame::Request(RequestFrame::new("unknown-1", "future.method", None));

    dispatch_client_frame(
        &state.dispatch_state,
        &serde_json::to_string(&request).unwrap(),
        &tx,
        &mut connection_state,
        &WorkbenchConnectionAuth::UserBound {
            actor_id: Some("human_100001".to_string()),
            caller_ingress: None,
        },
    )
    .await
    .unwrap();

    let response = recv_response(&mut rx).await;
    assert!(!response.ok);
    assert_eq!(
        response.error.as_ref().map(|error| error.code.as_str()),
        Some("unknown_method")
    );
}

// ---------------------------------------------------------------------------
// Recording metrics hook + shared frontend WS test environment.
//
// The review requires the disconnect regressions to verify the RUNTIME
// lifecycle metrics through a recording hook instead of source-string
// matching: the tests above and the unmasked-frame counterexample below all
// replay through this harness.
// ---------------------------------------------------------------------------

/// Recording tap for `WsLifecycleInstrumentationHook`: accumulates the
/// runtime lifecycle events the production handlers report, so tests can
/// assert the actual observed events and counts.
#[derive(Default)]
struct RecordingWsLifecycleHook {
    errors: Mutex<Vec<(WsPeer, &'static str, WsErrorKind)>>,
    closes: Mutex<Vec<(WsPeer, &'static str, WsCloseReason)>>,
}

#[async_trait]
impl WsLifecycleInstrumentationHook for RecordingWsLifecycleHook {
    async fn accepted(&self, _peer: WsPeer, _endpoint: &'static str) {}

    async fn registered(&self, _peer: WsPeer, _endpoint: &'static str) {}

    async fn error(&self, peer: WsPeer, endpoint: &'static str, kind: WsErrorKind) {
        self.errors.lock().await.push((peer, endpoint, kind));
    }

    async fn closed(
        &self,
        peer: WsPeer,
        endpoint: &'static str,
        close_reason: WsCloseReason,
        _duration: Duration,
    ) {
        self.closes
            .lock()
            .await
            .push((peer, endpoint, close_reason));
    }
}

/// Spawn the production frontend WS handler behind `/ws` on an ephemeral
/// listener. Returns the bound address, a receiver that resolves once
/// `handle_client_connection` finished (after its final `closed` event), and
/// the server join handle.
async fn spawn_web_ws_handler(
    dispatch_state: Arc<WebDispatchState>,
    auth: WorkbenchConnectionAuth,
    metrics_hook: Arc<dyn WsLifecycleInstrumentationHook>,
) -> (
    std::net::SocketAddr,
    tokio::sync::oneshot::Receiver<()>,
    tokio::task::JoinHandle<()>,
) {
    use tracing::instrument::WithSubscriber;
    let dispatch = ::tracing::dispatcher::get_default(Clone::clone);
    let request_id = bcs_observability::current_request_id();
    let (finished_tx, finished_rx) = tokio::sync::oneshot::channel();
    let finished_tx = Arc::new(Mutex::new(Some(finished_tx)));
    let app = axum::Router::new().route("/ws", axum::routing::get(move |ws: axum::extract::ws::WebSocketUpgrade| {
        let state = dispatch_state.clone();
        let dispatch = dispatch.clone();
        let request_id = request_id.clone();
        let finished_tx = finished_tx.clone();
        let auth = auth.clone();
        let metrics_hook = metrics_hook.clone();
        async move {
            ws.on_upgrade(move |socket| bcs_observability::with_request_id(request_id, async move {
                bcs_ws::web::handle_client_connection(socket, state, auth, metrics_hook).await;
                finished_tx.lock().await.take().unwrap().send(()).unwrap();
            }).with_subscriber(dispatch))
        }
    }));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap(); });
    (addr, finished_rx, server)
}

type FrontendClientSocket =
    tokio_tungstenite::WebSocketStream<tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>>;

async fn next_frontend_json(socket: &mut FrontendClientSocket) -> serde_json::Value {
    use futures::StreamExt;
    let response = timeout(Duration::from_secs(2), socket.next())
        .await
        .unwrap()
        .unwrap()
        .unwrap();
    match response {
        tokio_tungstenite::tungstenite::Message::Text(text) => {
            serde_json::from_str(&text).expect("frontend text frame parses as JSON")
        }
        other => panic!("expected a text response frame, got {other:?}"),
    }
}

/// Complete a UserBound `connect` over the client socket — registering the
/// connection's session subscription — and drive one `chat.send` that
/// resolves through the recording message flow with a run-channel
/// registration for `run-web-1`. Both are the per-connection resources the
/// disconnect-cleanup scenarios must release.
async fn connect_frontend_session(socket: &mut FrontendClientSocket) {
    use futures::SinkExt;
    let connect = BcsFrame::Request(RequestFrame::new(
        "connect-lifecycle",
        "connect",
        Some(serde_json::json!({
            "group_id": "group-web-1",
            "session_id": "session-web-1"
        })),
    ));
    socket
        .send(tokio_tungstenite::tungstenite::Message::Text(
            serde_json::to_string(&connect).unwrap().into(),
        ))
        .await
        .unwrap();
    let response = next_frontend_json(socket).await;
    assert_eq!(response["ok"], true, "connect must succeed: {response}");

    let send = BcsFrame::Request(RequestFrame::new(
        "send-lifecycle",
        "chat.send",
        Some(serde_json::json!({
            "group_id": "group-web-1",
            "session_id": "session-web-1",
            "bot_id": "human_100001",
            "message": "register the run channel for disconnect cleanup"
        })),
    ));
    socket
        .send(tokio_tungstenite::tungstenite::Message::Text(
            serde_json::to_string(&send).unwrap().into(),
        ))
        .await
        .unwrap();
    let response = next_frontend_json(socket).await;
    assert_eq!(response["ok"], true, "chat.send must succeed: {response}");
}

/// Review scenario 2: sending an unmasked client frame is a GENUINE
/// protocol fault — the negative counterexample proving the
/// reset-without-close-handshake classification does not swallow real
/// protocol errors. It must keep the alarm-grade ERROR record and the
/// ProtocolError metric, close as ProtocolError (never ClientClose), and
/// the cleanup must still release the subscription and run channel.
#[tokio::test]
async fn frontend_unmasked_client_frame_reports_protocol_error_and_closes_as_protocol_error() {
    let state = new_state();
    let registry = state.dispatch_state.frontend_connections.clone();
    let run_channels = state.dispatch_state.run_channels.clone();
    let hook = Arc::new(RecordingWsLifecycleHook::default());
    let (_, logs) = bcs_test_support::capture_request_logs("web-unmasked-frame", async {
        let (addr, mut finished_rx, server) = spawn_web_ws_handler(
            state.dispatch_state.clone(),
            WorkbenchConnectionAuth::UserBound { actor_id: Some("human_100001".into()), caller_ingress: None },
            hook.clone(),
        )
        .await;
        let (mut socket, _) = tokio_tungstenite::connect_async(format!("ws://{addr}/ws")).await.unwrap();
        connect_frontend_session(&mut socket).await;
        assert_eq!(registry.connection_count("session-web-1").await, 1, "connect must register the frontend session subscription");
        assert!(run_channels.is_registered("run-web-1").await, "chat.send must register the connection's run channel");
        // Write a raw, deliberately unmasked text frame straight into the
        // client TCP stream: RFC 6455 requires client frames to be masked,
        // so the production parser must reject it.
        let tcp = match socket.get_ref() {
            tokio_tungstenite::MaybeTlsStream::Plain(tcp) => tcp,
            other => panic!("expected plain TCP client stream, got {other:?}"),
        };
        tcp.writable().await.unwrap();
        tcp.try_write(&[0x81, 0x05, b'h', b'e', b'l', b'l', b'o'])
            .unwrap();
        timeout(Duration::from_secs(5), &mut finished_rx).await.unwrap().unwrap();
        assert!(!run_channels.is_registered("run-web-1").await, "the run channel must be unregistered after the protocol fault");
        assert_eq!(registry.connection_count("session-web-1").await, 0, "the frontend subscription must be released after the protocol fault");
        server.abort();
        let _ = server.await;
    }).await;
    let error_event = logs
        .iter()
        .find(|event| event["level"] == "ERROR" && event["fields"]["message"] == "WebSocket error")
        .expect("unmasked frame must keep the alarm-grade websocket error log");
    assert!(
        error_event["fields"]["error"]
            .as_str()
            .unwrap()
            .contains("unmasked frame"),
        "expected the unmasked-frame protocol error, got {error_event}"
    );
    assert_eq!(
        error_event["fields"]["request_id"], "web-unmasked-frame",
        "the protocol-error record must keep the request id"
    );
    assert!(
        !logs.iter().any(|event| event["fields"]["message"] == "WebSocket connection reset without close frame"),
        "a genuine protocol fault must not flow through the reset-classification branch"
    );
    let errors = hook.errors.lock().await;
    assert_eq!(
        errors.iter().filter(|(.., kind)| *kind == WsErrorKind::ProtocolError).count(),
        1,
        "unmasked frame must report the ProtocolError metric exactly once, got {errors:?}"
    );
    drop(errors);
    let closes = hook.closes.lock().await;
    assert_eq!(closes.len(), 1, "one connection must report exactly one closed lifecycle event");
    assert!(
        closes.iter().any(|(.., reason)| *reason == WsCloseReason::ProtocolError),
        "unmasked frame must close as ProtocolError, got {closes:?}"
    );
    assert!(
        !closes.iter().any(|(.., reason)| *reason == WsCloseReason::ClientClose),
        "a genuine protocol fault must not be misclassified as a ClientClose, got {closes:?}"
    );
}
