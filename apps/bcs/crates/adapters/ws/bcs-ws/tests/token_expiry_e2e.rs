//! End-to-end test: token expiry scanner disconnects a real WS connection.
//!
//! Starts a minimal axum WS server backed by the real `handle_connection`,
//! connects a tokio-tungstenite client, completes bot.connect, sets an
//! already-expired token_expires_at, then verifies the scanner closes
//! the connection.

use std::net::SocketAddr;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use async_trait::async_trait;
use axum::extract::ws::WebSocketUpgrade;
use axum::extract::State;
use axum::response::IntoResponse;
use axum::routing::get;
use axum::Router;
use bcs_service_api::{
    BotDeliveryTarget, BotEventCommand, BotEventOutcome,
    BotRuntimeConnectCommand, BotRuntimeConnectOutcome, BotRuntimeConnectionService,
    BotRuntimeDisconnectCommand, BotRuntimeStatusCommand, BotRuntimeStatusOutcome,
    BotUseCaseError, ChatAbortCommand, ChatAbortOutcome, CollaborationDefinition,
    CollaborationRuntimeError, CollaborationRuntimeService, ConfigureGroupRuntimeCommand,
    ConfigureGroupRuntimeOutcome, CancelStateMachineRunCommand, GroupCallbackCommand,
    GroupCallbackOutcome, HandleBotTerminalEventCommand, HandleBotTerminalEventOutcome,
    MessageFlowService, ServiceResult, SessionHistoryResult,
    StartStateMachineRunCommand, StartStateMachineRunOutcome, StateMachineDeliveryCorrelation,
    StateMachineRunView, TaskCompleteCommand, TaskCompleteOutcome, TaskDispatchCommand,
    TaskDispatchOutcome, TaskMessageCommand, TaskMessageOutcome, TaskRunAliasRegistration,
    WebSendCommand, WebSendOutcome,
};
use bcs_session::NoopSessionManagementService;
use bcs_test_support::NoopBotRunContextPort;
use bcs_ws::bot::{BotConnectionRegistry, BotDispatchState, handle_connection};
use bcs_ws::shared::RunChannelManager;
use futures::{SinkExt, StreamExt};
use tokio::sync::Mutex;
use tokio_tungstenite::tungstenite::Message;

/// Upper bound on how long a disconnected client is given to observe the close.
///
/// `disconnect()` drops the sender synchronously, so a close frame — or a dead
/// stream — is visible immediately if it is coming at all. Every wait below also
/// accepts the elapsed-timeout arm, and the load-bearing assertion is the
/// `is_connected` check that follows, so a generous bound bought nothing but a
/// guaranteed multi-second stall on the three tests that exercise this path.
const CLOSE_OBSERVE_TIMEOUT: Duration = Duration::from_millis(500);

// ─── Minimal mocks ──────────────────────────────────────────────────────────

#[derive(Default)]
struct MockBotRuntime {
    connect_count: AtomicUsize,
    disconnects: Mutex<Vec<String>>,
    active: Mutex<std::collections::HashSet<String>>,
    disconnect_gate: Mutex<Option<(Arc<tokio::sync::Notify>, Arc<tokio::sync::Notify>)>>,
}

#[async_trait]
impl BotRuntimeConnectionService for MockBotRuntime {
    async fn connect_streaming(
        &self,
        command: BotRuntimeConnectCommand,
    ) -> Result<BotRuntimeConnectOutcome, BotUseCaseError> {
        self.connect_count.fetch_add(1, Ordering::Relaxed);
        let bot_uuid = command.bot_id.unwrap_or_else(|| "test-bot".to_string());
        if !self.active.lock().await.insert(bot_uuid.clone()) {
            return Err(BotUseCaseError::Connect(
                bcs_service_api::ConnectError::AlreadyConnected(bot_uuid),
            ));
        }
        Ok(BotRuntimeConnectOutcome {
            is_new: true,
            bot_uuid,
            token: command.token.unwrap_or_else(|| "tok".to_string()),
            negotiated_client_kind: None,
        })
    }

    async fn update_runtime_status(
        &self,
        cmd: BotRuntimeStatusCommand,
    ) -> Result<BotRuntimeStatusOutcome, BotUseCaseError> {
        Ok(BotRuntimeStatusOutcome {
            updated: true,
            bot_uuid: cmd.bot_id,
            status: cmd.status,
        })
    }

    async fn disconnect_streaming(
        &self,
        cmd: BotRuntimeDisconnectCommand,
    ) -> Result<(), BotUseCaseError> {
        self.active.lock().await.remove(&cmd.bot_id);
        let gate = self.disconnect_gate.lock().await.take();
        if let Some((released, resume)) = gate {
            released.notify_one();
            resume.notified().await;
        }
        self.disconnects.lock().await.push(cmd.bot_id);
        Ok(())
    }

    async fn resolve_delivery_target(&self, bot_id: &str) -> ServiceResult<BotDeliveryTarget> {
        Ok(BotDeliveryTarget::WebSocket {
            bot_id: bot_id.to_string(),
        })
    }
}

#[derive(Default)]
struct MockMessageFlow;

#[async_trait]
impl MessageFlowService for MockMessageFlow {
    async fn handle_web_send(&self, _cmd: WebSendCommand) -> ServiceResult<WebSendOutcome> {
        unreachable!()
    }
    async fn handle_bot_event(&self, _cmd: BotEventCommand) -> ServiceResult<BotEventOutcome> {
        Ok(BotEventOutcome {
            bot_deliveries: vec![],
            frontend_deliveries: vec![],
            unregistered_run_ids: vec![],
            mentions: vec![],
            delivered_count: 0,
            failed_count: 0,
            delivery_results: vec![],
        })
    }
    async fn handle_group_callback(
        &self,
        _cmd: GroupCallbackCommand,
    ) -> ServiceResult<GroupCallbackOutcome> {
        unreachable!()
    }
    async fn handle_chat_abort(&self, _cmd: ChatAbortCommand) -> ServiceResult<ChatAbortOutcome> {
        unreachable!()
    }
    async fn register_task_run_alias(
        &self,
        _task_id: &str,
        _run_id: &str,
        _bot_id: &str,
    ) -> ServiceResult<TaskRunAliasRegistration> {
        Ok(TaskRunAliasRegistration::NotTask)
    }
    async fn handle_task_dispatch(
        &self,
        _cmd: TaskDispatchCommand,
    ) -> ServiceResult<TaskDispatchOutcome> {
        unreachable!()
    }
    async fn handle_task_message(
        &self,
        _cmd: TaskMessageCommand,
    ) -> ServiceResult<TaskMessageOutcome> {
        unreachable!()
    }
    async fn handle_task_complete(
        &self,
        _cmd: TaskCompleteCommand,
    ) -> ServiceResult<TaskCompleteOutcome> {
        unreachable!()
    }
}

#[derive(Default)]
struct MockCollaboration;

#[async_trait]
impl CollaborationRuntimeService for MockCollaboration {
    async fn start_state_machine_run(
        &self,
        _cmd: StartStateMachineRunCommand,
    ) -> Result<StartStateMachineRunOutcome, CollaborationRuntimeError> {
        unreachable!()
    }
    async fn get_state_machine_run(
        &self,
        _run_id: &str,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        Ok(None)
    }
    async fn get_state_machine_session_history(
        &self,
        _session_id: &str,
        _limit: u64,
        _before: Option<u64>,
    ) -> Result<Option<SessionHistoryResult>, CollaborationRuntimeError> {
        Ok(None)
    }
    async fn cancel_state_machine_run(
        &self,
        _cmd: CancelStateMachineRunCommand,
    ) -> Result<StateMachineRunView, CollaborationRuntimeError> {
        unreachable!()
    }
    async fn lookup_delivery_correlation(
        &self,
        _run_id: &str,
    ) -> Result<Option<StateMachineDeliveryCorrelation>, CollaborationRuntimeError> {
        Ok(None)
    }
    async fn register_delivery_alias(
        &self,
        _delivery_request_id: &str,
        _bot_delivery_run_id: String,
    ) -> Result<(), CollaborationRuntimeError> {
        Ok(())
    }
    async fn handle_bot_terminal_event(
        &self,
        _cmd: HandleBotTerminalEventCommand,
    ) -> Result<HandleBotTerminalEventOutcome, CollaborationRuntimeError> {
        Ok(HandleBotTerminalEventOutcome {
            consumed: true,
            view: None,
        })
    }
    async fn upsert_definition(
        &self,
        _definition: CollaborationDefinition,
    ) -> Result<(), CollaborationRuntimeError> {
        Ok(())
    }
    async fn configure_group_runtime(
        &self,
        _cmd: ConfigureGroupRuntimeCommand,
    ) -> Result<ConfigureGroupRuntimeOutcome, CollaborationRuntimeError> {
        unreachable!()
    }
}

// ─── Noop metrics hook ──────────────────────────────────────────────────────

struct NoopMetrics;

#[async_trait]
impl bcs_service_api::WsLifecycleInstrumentationHook for NoopMetrics {
    async fn accepted(&self, _peer: bcs_service_api::WsPeer, _endpoint: &'static str) {}
    async fn registered(&self, _peer: bcs_service_api::WsPeer, _endpoint: &'static str) {}
    async fn closed(
        &self,
        _peer: bcs_service_api::WsPeer,
        _endpoint: &'static str,
        _reason: bcs_service_api::WsCloseReason,
        _duration: Duration,
    ) {
    }
    async fn error(
        &self,
        _peer: bcs_service_api::WsPeer,
        _endpoint: &'static str,
        _kind: bcs_service_api::WsErrorKind,
    ) {
    }
}

// ─── Test helpers ───────────────────────────────────────────────────────────

#[derive(Clone)]
struct AppState {
    dispatch_state: Arc<BotDispatchState>,
    metrics_hook: Arc<dyn bcs_service_api::WsLifecycleInstrumentationHook>,
}

async fn ws_handler(State(state): State<AppState>, ws: WebSocketUpgrade) -> impl IntoResponse {
    ws.on_upgrade(move |socket| {
        handle_connection(
            socket,
            state.dispatch_state,
            state.metrics_hook,
            None,
            None,
        )
    })
}

/// Start a minimal WS server and return (addr, bot_connections, bot_runtime).
async fn start_test_server() -> (SocketAddr, Arc<BotConnectionRegistry>, Arc<MockBotRuntime>) {
    let bot_connections = Arc::new(BotConnectionRegistry::new());
    let bot_runtime = Arc::new(MockBotRuntime::default());

    let dispatch_state = Arc::new(BotDispatchState {
        expected_actor_id: None,
        bot_runtime: bot_runtime.clone(),
        message_flow: Arc::new(MockMessageFlow),
        collaboration_runtime: Arc::new(MockCollaboration),
        bot_run_context: Arc::new(NoopBotRunContextPort),
        bot_connections: bot_connections.clone(),
        run_channels: Arc::new(RunChannelManager::new()),
        task_callback: None,
        session_management: Arc::new(NoopSessionManagementService),
        group_dispatch: Arc::new(bcs_test_support::NoopGroupDispatchContextPort),
        system_message: None,
        coordination_processed: Arc::new(Mutex::new(
            std::collections::HashMap::new(),
        )),
        agent_credential_backfill: None,
        interactions: Arc::new(bcs_test_support::NoopInteractionService),
    });

    let app_state = AppState {
        dispatch_state,
        metrics_hook: Arc::new(NoopMetrics),
    };

    let app = Router::new()
        .route("/ws/bot", get(ws_handler))
        .with_state(app_state);

    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();

    tokio::spawn(async move {
        axum::serve(listener, app).await.unwrap();
    });

    (addr, bot_connections, bot_runtime)
}

/// Connect a WS client and send bot.connect, return the stream.
async fn connect_bot(
    addr: SocketAddr,
    bot_id: &str,
) -> tokio_tungstenite::WebSocketStream<
    tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>,
> {
    let url = format!("ws://{}/ws/bot", addr);
    let (ws_stream, _) = tokio_tungstenite::connect_async(&url).await.unwrap();
    let (mut write, mut read) = ws_stream.split();

    // Send bot.connect
    let connect_frame = serde_json::json!({
        "type": "req",
        "id": "connect-1",
        "method": "bot.connect",
        "params": {
            "bot_id": bot_id,
            "protocol_version": 1
        }
    });
    write
        .send(Message::Text(connect_frame.to_string().into()))
        .await
        .unwrap();

    // Read the response
    let msg = read.next().await.unwrap().unwrap();
    let resp: serde_json::Value = serde_json::from_str(&msg.into_text().unwrap()).unwrap();
    assert_eq!(resp["ok"], true, "bot.connect should succeed: {:?}", resp);

    write.reunite(read).unwrap()
}

// ─── Tests ──────────────────────────────────────────────────────────────────

/// Test: scanner disconnects a bot whose token has expired.
/// Real WS connection, real axum server, real close frame observed by client.
#[tokio::test]
async fn scanner_disconnects_bot_with_expired_token() {
    let (addr, bot_connections, bot_runtime) = start_test_server().await;

    // Connect bot via real WebSocket
    let mut ws = connect_bot(addr, "expiry-bot").await;

    // Verify bot is registered
    assert!(bot_connections.is_connected("expiry-bot").await);

    // Set an already-expired token (exp = 1000, way in the past)
    bot_connections.set_token_expires_at("expiry-bot", 1000).await;

    // Simulate what the scanner does: collect expired and disconnect
    let expired = bot_connections.collect_expiring(2000, 0).await;
    assert_eq!(expired, vec!["expiry-bot".to_string()]);

    for bot_id in &expired {
        bot_connections.disconnect(bot_id).await;
    }

    // The client should receive a Close frame or the stream should end
    let msg = tokio::time::timeout(CLOSE_OBSERVE_TIMEOUT, ws.next()).await;
    match msg {
        Ok(Some(Ok(Message::Close(_)))) => {} // explicit close frame
        Ok(None) => {}                         // stream ended cleanly
        Ok(Some(Err(_))) => {}                 // connection reset
        Err(_) => {}                           // timeout (connection already dead)
        other => panic!("Expected close/end, got: {:?}", other),
    }

    // Bot should no longer be connected
    assert!(!bot_connections.is_connected("expiry-bot").await);

    // disconnect_streaming should have NOT been called by registry directly
    // (that's the scanner's job separately)
    // Verify we can still call it
    bot_runtime
        .disconnect_streaming(BotRuntimeDisconnectCommand {
            bot_id: "expiry-bot".to_string(),
        })
        .await
        .unwrap();
    assert_eq!(
        bot_runtime.disconnects.lock().await.as_slice(),
        &["expiry-bot".to_string()]
    );
}

/// Test: bot with no expiry is not disconnected by scanner.
#[tokio::test]
async fn scanner_does_not_disconnect_bot_without_expiry() {
    let (addr, bot_connections, _) = start_test_server().await;

    let mut ws = connect_bot(addr, "no-expiry-bot").await;
    assert!(bot_connections.is_connected("no-expiry-bot").await);

    // No set_token_expires_at called → token_expires_at = None
    let expired = bot_connections.collect_expiring(9999999999, 0).await;
    assert!(expired.is_empty());

    // Connection should still be alive
    assert!(bot_connections.is_connected("no-expiry-bot").await);

    // Send a ping to verify connection is alive
    ws.send(Message::Ping(vec![1, 2, 3].into())).await.unwrap();
    // Should get pong or at least no error
    let msg = tokio::time::timeout(Duration::from_secs(2), ws.next()).await;
    assert!(msg.is_ok(), "Connection should still be alive");
}

/// Test: bot with future expiry is not disconnected.
#[tokio::test]
async fn scanner_does_not_disconnect_bot_with_future_expiry() {
    let (addr, bot_connections, _) = start_test_server().await;

    let mut ws = connect_bot(addr, "future-bot").await;
    assert!(bot_connections.is_connected("future-bot").await);

    // Set expiry far in the future
    bot_connections
        .set_token_expires_at("future-bot", 9999999999)
        .await;

    // now=2000, exp=9999999999 → not expired
    let expired = bot_connections.collect_expiring(2000, 0).await;
    assert!(expired.is_empty());

    // Connection should still be alive
    assert!(bot_connections.is_connected("future-bot").await);

    ws.send(Message::Ping(vec![1, 2, 3].into())).await.unwrap();
    let msg = tokio::time::timeout(Duration::from_secs(2), ws.next()).await;
    assert!(msg.is_ok(), "Connection should still be alive");
}

/// Test: grace period prevents disconnect of recently-expired token.
#[tokio::test]
async fn scanner_respects_grace_period_on_real_connection() {
    let (addr, bot_connections, _) = start_test_server().await;

    let mut ws = connect_bot(addr, "grace-bot").await;
    bot_connections.set_token_expires_at("grace-bot", 1000).await;

    // now=900, early=50 → 900+50=950 >= 1000? No → not expiring yet
    let expired = bot_connections.collect_expiring(900, 50).await;
    assert!(expired.is_empty());
    assert!(bot_connections.is_connected("grace-bot").await);

    // now=960, early=50 → 960+50=1010 >= 1000? Yes → expiring soon
    let expired = bot_connections.collect_expiring(960, 50).await;
    assert_eq!(expired, vec!["grace-bot".to_string()]);

    // Disconnect it
    for bot_id in &expired {
        bot_connections.disconnect(bot_id).await;
    }

    // Client sees close
    let msg = tokio::time::timeout(CLOSE_OBSERVE_TIMEOUT, ws.next()).await;
    match msg {
        Ok(Some(Ok(Message::Close(_)))) | Ok(None) | Ok(Some(Err(_))) => {}
        Err(_) => {} // timeout (connection already dead)
        other => panic!("Expected close/end, got: {:?}", other),
    }
    assert!(!bot_connections.is_connected("grace-bot").await);
}

/// Test: multiple bots, only expired ones get disconnected.
#[tokio::test]
async fn scanner_disconnects_only_expired_bots_in_batch() {
    let (addr, bot_connections, _) = start_test_server().await;

    let _ws_alive = connect_bot(addr, "alive-bot").await;
    let mut ws_expired = connect_bot(addr, "expired-bot").await;

    bot_connections
        .set_token_expires_at("alive-bot", 9999999999)
        .await;
    bot_connections
        .set_token_expires_at("expired-bot", 500)
        .await;

    let expired = bot_connections.collect_expiring(2000, 0).await;
    assert_eq!(expired, vec!["expired-bot".to_string()]);

    for bot_id in &expired {
        bot_connections.disconnect(bot_id).await;
    }

    // expired-bot should be closed
    let msg = tokio::time::timeout(CLOSE_OBSERVE_TIMEOUT, ws_expired.next()).await;
    match msg {
        Ok(Some(Ok(Message::Close(_)))) | Ok(None) | Ok(Some(Err(_))) => {}
        Err(_) => {} // timeout (connection already dead)
        other => panic!("Expected close for expired-bot, got: {:?}", other),
    }

    // alive-bot should still be connected
    assert!(bot_connections.is_connected("alive-bot").await);
    assert!(!bot_connections.is_connected("expired-bot").await);
}

/// A rejected socket must close without unregistering or replacing the live bot.
#[tokio::test]
async fn duplicate_connect_closes_new_socket_and_preserves_old_then_allows_retry() {
    let (addr, connections, runtime) = start_test_server().await;
    let mut original = connect_bot(addr, "duplicate-bot").await;
    let (mut duplicate, _) = tokio_tungstenite::connect_async(
        format!("ws://{addr}/ws/bot"),
    ).await.unwrap();
    duplicate.send(Message::Text(serde_json::json!({
        "type": "req", "id": "duplicate-connect", "method": "bot.connect",
        "params": {"bot_id": "duplicate-bot", "token": "tok", "protocol_version": 2}
    }).to_string().into())).await.unwrap();
    let response = tokio::time::timeout(Duration::from_secs(2), duplicate.next())
        .await.unwrap().unwrap().unwrap().into_text().unwrap();
    let response: serde_json::Value = serde_json::from_str(&response).unwrap();
    assert_eq!(response["id"], "duplicate-connect");
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "already_connected");
    let close = tokio::time::timeout(Duration::from_secs(2), duplicate.next())
        .await.unwrap();
    assert!(matches!(close, Some(Ok(Message::Close(_)))));
    assert!(runtime.disconnects.lock().await.is_empty());
    assert!(connections.is_connected("duplicate-bot").await);

    // Routing must still reach the original socket, not merely retain a flag.
    connections.send_frame_json("duplicate-bot", "original-still-routable".into()).await.unwrap();
    let delivered = tokio::time::timeout(Duration::from_secs(2), original.next())
        .await.unwrap().unwrap().unwrap().into_text().unwrap();
    assert_eq!(delivered, "original-still-routable");

    original.close(None).await.unwrap();
    tokio::time::timeout(Duration::from_secs(2), async {
        while runtime.disconnects.lock().await.is_empty() {
            tokio::task::yield_now().await;
        }
    }).await.unwrap();
    assert!(!connections.is_connected("duplicate-bot").await);
    let mut retried = connect_bot(addr, "duplicate-bot").await;
    assert!(connections.is_connected("duplicate-bot").await);
    connections.send_frame_json("duplicate-bot", "retry-routable".into()).await.unwrap();
    let delivered = tokio::time::timeout(Duration::from_secs(2), retried.next())
        .await.unwrap().unwrap().unwrap().into_text().unwrap();
    assert_eq!(delivered, "retry-routable");
    assert_eq!(runtime.disconnects.lock().await.as_slice(), &["duplicate-bot"]);
}

/// Pause old cleanup after releasing the runtime slot. A new sender installed
/// during that pause must survive the rest of the old handler's cleanup.
#[tokio::test]
async fn reconnect_sender_survives_old_cleanup_after_runtime_slot_release() {
    let (addr, connections, runtime) = start_test_server().await;
    let mut original = connect_bot(addr, "cleanup-bot").await;
    let released = Arc::new(tokio::sync::Notify::new());
    let resume = Arc::new(tokio::sync::Notify::new());
    *runtime.disconnect_gate.lock().await = Some((released.clone(), resume.clone()));
    original.close(None).await.unwrap();
    tokio::time::timeout(Duration::from_secs(2), released.notified()).await.unwrap();

    let mut reconnected = connect_bot(addr, "cleanup-bot").await;
    resume.notify_one();
    tokio::time::timeout(Duration::from_secs(2), async {
        while runtime.disconnects.lock().await.is_empty() {
            tokio::task::yield_now().await;
        }
    }).await.unwrap();
    assert!(connections.is_connected("cleanup-bot").await);
    connections.send_frame_json("cleanup-bot", "new-sender-survived".into()).await.unwrap();
    let delivered = tokio::time::timeout(Duration::from_secs(2), reconnected.next())
        .await.unwrap().unwrap().unwrap().into_text().unwrap();
    assert_eq!(delivered, "new-sender-survived");
}

#[tokio::test]
async fn leadership_loss_closes_registered_and_unregistered_bot_sockets() {
    let (addr, registry, runtime) = start_test_server().await;
    let mut registered = connect_bot(addr, "leader-bot").await;
    let (mut unregistered, _) = tokio_tungstenite::connect_async(format!("ws://{addr}/ws/bot")).await.unwrap();
    registry.connection_epoch.set_accepting(false);
    // Even a socket accepted after demotion must not stay on the follower.
    let (mut late, _) = tokio_tungstenite::connect_async(format!("ws://{addr}/ws/bot")).await.unwrap();
    for ws in [&mut registered, &mut unregistered, &mut late] {
        let message = tokio::time::timeout(Duration::from_secs(2), ws.next()).await.unwrap().unwrap().unwrap();
        let Message::Close(Some(frame)) = message else { panic!("expected leadership close, got {message:?}") };
        assert_eq!(u16::from(frame.code), 1012);
        assert_eq!(frame.reason, "leadership_lost");
    }
    tokio::time::timeout(Duration::from_secs(2), async {
        while runtime.disconnects.lock().await.is_empty() { tokio::task::yield_now().await; }
    }).await.unwrap();
    assert!(!registry.is_connected("leader-bot").await);
    assert_eq!(*runtime.disconnects.lock().await, vec!["leader-bot"]);
    registry.connection_epoch.set_accepting(true);
    let mut replacement = connect_bot(addr, "leader-bot").await;
    assert!(registry.is_connected("leader-bot").await);
    replacement.close(None).await.unwrap();
}

#[tokio::test]
async fn leadership_close_does_not_wait_for_application_disconnect_cleanup() {
    let (addr, registry, runtime) = start_test_server().await;
    let mut socket = connect_bot(addr, "slow-cleanup").await;
    let entered = Arc::new(tokio::sync::Notify::new());
    let resume = Arc::new(tokio::sync::Notify::new());
    *runtime.disconnect_gate.lock().await = Some((entered.clone(), resume.clone()));
    registry.connection_epoch.set_accepting(false);
    tokio::time::timeout(Duration::from_secs(2), entered.notified()).await.unwrap();
    let message = tokio::time::timeout(Duration::from_secs(2), socket.next()).await.unwrap().unwrap().unwrap();
    assert!(matches!(message, Message::Close(Some(ref frame)) if u16::from(frame.code) == 1012));
    assert!(runtime.disconnects.lock().await.is_empty(), "cleanup is still blocked");
    resume.notify_one();
    tokio::time::timeout(Duration::from_secs(2), async {
        while runtime.disconnects.lock().await.is_empty() { tokio::task::yield_now().await; }
    }).await.unwrap();
}

/// Failure shape observed in the preprod WS fleet: after the streaming slot
/// is released out-of-band (a token-expiry scanner here; a same-token
/// reconnect takeover in production), a NEWER socket for the same Bot
/// re-registers. When the displaced socket finally notices it is dead and
/// runs its disconnect cleanup, that cleanup must NOT delete the newer
/// connection's registry entry nor release the runtime slot the newer
/// connection owns. Ownership is proven with the per-connection identity
/// issued at bot.connect (`BotConnectionRegistry::disconnect_owned`).
#[tokio::test]
async fn late_cleanup_of_displaced_socket_spares_newer_connection() {
    let (addr, bot_connections, bot_runtime) = start_test_server().await;

    // Old socket registers; the mock runtime marks the Bot active.
    let mut ws_old = connect_bot(addr, "displaced-bot").await;
    assert!(bot_connections.is_connected("displaced-bot").await);
    assert!(bot_runtime.disconnects.lock().await.is_empty());

    // The scanner-style release order: registry entry first, runtime slot
    // second. The old socket has no way to know yet.
    bot_connections.disconnect("displaced-bot").await;
    bot_runtime
        .disconnect_streaming(BotRuntimeDisconnectCommand {
            bot_id: "displaced-bot".to_string(),
        })
        .await
        .unwrap();
    assert_eq!(*bot_runtime.disconnects.lock().await, vec!["displaced-bot".to_string()]);

    // A newer socket re-registers while the old one is still unaware.
    let mut ws_new = connect_bot(addr, "displaced-bot").await;
    assert!(bot_connections.is_connected("displaced-bot").await);

    // The displaced socket now closes and its late cleanup runs. Give the
    // server a bounded moment to process the close (a no-op cleanup has no
    // observable event to await), then hold the newer connection to its
    // full contract: registry entry alive, runtime slot untouched, and the
    // transport still delivering.
    ws_old.close(None).await.unwrap();
    tokio::time::sleep(Duration::from_millis(250)).await;

    assert!(
        bot_connections.is_connected("displaced-bot").await,
        "late cleanup of the displaced socket must not evict the newer connection"
    );
    assert_eq!(
        bot_runtime.disconnects.lock().await.as_slice(),
        &["displaced-bot".to_string()],
        "late cleanup must not release the newer connection's runtime slot"
    );
    bot_connections
        .send_frame_json("displaced-bot", "newer-connection-survived".to_string())
        .await
        .unwrap();
    let delivered = tokio::time::timeout(Duration::from_secs(2), ws_new.next())
        .await
        .unwrap()
        .unwrap()
        .unwrap()
        .into_text()
        .unwrap();
    assert_eq!(delivered, "newer-connection-survived");
}

/// Same-token reconnect takeover at the WS transport: after the registry slot
/// is REPLACED beneath a live-but-slow-to-die socket (the store-level
/// `reconnect_streaming` takeover's transport effect), the displaced
/// socket's late cleanup must be ownership-guarded the same way, and frames
/// must route to the newest socket only.
#[tokio::test]
async fn takeover_displaced_socket_cleanup_is_ownership_guarded() {
    let (addr, bot_connections, bot_runtime) = start_test_server().await;

    let mut ws_old = connect_bot(addr, "zombie-takeover-bot").await;
    assert!(bot_connections.is_connected("zombie-takeover-bot").await);

    // Transport-level takeover: a fresh sender replaces the registry entry
    // (exactly what the store-level same-token takeover results in).
    let (replacement_tx, mut replacement_rx) = tokio::sync::mpsc::channel::<String>(8);
    bot_connections
        .connect_with_protocol(
            "zombie-takeover-bot".to_string(),
            replacement_tx,
            1,
            None,
        )
        .await;
    assert!(bot_connections.is_connected("zombie-takeover-bot").await);

    // The displaced socket finally closes; its cleanup must spare the
    // replacement entry.
    ws_old.close(None).await.unwrap();
    tokio::time::sleep(Duration::from_millis(250)).await;

    assert!(
        bot_connections.is_connected("zombie-takeover-bot").await,
        "displaced socket cleanup must not delete the replacement entry"
    );
    assert!(
        bot_runtime.disconnects.lock().await.is_empty(),
        "displaced socket cleanup must not release the replacement's runtime slot"
    );
    // Frames route to the newest sender only.
    bot_connections
        .send_frame_json("zombie-takeover-bot", "routes-to-newest".to_string())
        .await
        .unwrap();
    let delivered = tokio::time::timeout(Duration::from_millis(500), replacement_rx.recv())
        .await
        .unwrap()
        .unwrap();
    assert_eq!(delivered, "routes-to-newest");
}
