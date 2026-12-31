//! WebSocket connection handler for BCS.
//!
//! Handles the lifecycle of a WebSocket connection from a bot.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Instant;

use axum::extract::ws::{Message, WebSocket};
use bcs_service_api::{
    BotRuntimeDisconnectCommand, WsCloseReason, WsLifecycleInstrumentationHook,
    WsErrorKind, WsPeer,
};
use futures::{SinkExt, StreamExt};
use tokio::sync::mpsc;
use tracing::{debug, error, info, warn};

use crate::bot::{BotDispatchOutcome, BotDispatchState, BotWsDispatchError, dispatch_frame};
use crate::shared::is_connection_reset_without_closing_handshake;

/// Handle a WebSocket connection from a bot.
///
/// This function manages the full lifecycle of a bot connection:
/// 1. Sets up read/write loops
/// 2. Dispatches incoming frames
/// 3. Handles cleanup on disconnect
pub async fn handle_connection(
    socket: WebSocket,
    state: Arc<BotDispatchState>,
    metrics_hook: Arc<dyn WsLifecycleInstrumentationHook>,
    agent_token: Option<String>,
    agent_code_header: Option<String>,
) {
    let leadership_shutdown = state.bot_connections.connection_epoch.subscribe();
    let (mut ws_tx, mut ws_rx) = socket.split();
    let (client_tx, mut client_rx) = mpsc::channel::<String>(256);

    let connected_at = Instant::now();
    let send_error_seen = Arc::new(AtomicBool::new(false));
    let mut close_reason = WsCloseReason::Unknown;
    metrics_hook
        .accepted(WsPeer::Bot, crate::bot::BOT_WS_ENDPOINT)
        .await;

    // Write loop: send frames from channel to WebSocket
    let write_send_error = send_error_seen.clone();
    let write_shutdown = leadership_shutdown.clone();
    let mut write_handle = tokio::spawn(async move {
        loop {
            let msg = tokio::select! {
                biased;
                _ = write_shutdown.cancelled() => break,
                msg = client_rx.recv() => match msg {
                    Some(msg) => msg,
                    None => break,
                },
            };
            let close_after_send = should_close_after_sending_bot_frame(&msg);
            let sent = tokio::select! {
                biased;
                _ = write_shutdown.cancelled() => break,
                sent = ws_tx.send(Message::Text(msg.into())) => sent,
            };
            if sent.is_err() {
                debug!("WebSocket send error, connection likely closed");
                write_send_error.store(true, Ordering::Relaxed);
                break;
            }
            if close_after_send {
                break;
            }
        }
        // Send close message when done
        if write_shutdown.is_cancelled() {
            // Drop the receiver first so concurrent senders immediately observe a
            // closed channel (delivery reported as failed) instead of enqueuing
            // into a socket that is already closing for leadership loss.
            drop(client_rx);
            crate::shared::leadership_close::close_for_leadership_change(&mut ws_tx).await;
        } else {
            let _ = ws_tx.send(Message::Close(None)).await;
        }
    });

    // Track registered bot_id for cleanup
    let mut registered_bot_id: Option<String> = None;
    // WS-slot identity issued to THIS socket at bot.connect; cleanup is
    // ownership-guarded so a superseded connection cannot delete the newer
    // one (see `BotConnectionRegistry::disconnect_owned`).
    let mut registered_connection_identity: Option<String> = None;
    let mut observed_bot_uuid: Option<String> = None;

    info!(duration_ms = 0u64, "New WebSocket connection established");

    // Read loop: process incoming frames
    loop {
        let msg_result = tokio::select! {
            biased;
            _ = leadership_shutdown.cancelled() => {
                close_reason = WsCloseReason::ServerClose;
                info!(reason = "leadership_lost", "Closing WebSocket on non-leader");
                break;
            }
            _ = &mut write_handle => break,
            next = ws_rx.next() => match next {
                Some(message) => message,
                None => break,
            },
        };
        match msg_result {
            Ok(Message::Text(text)) => {
                info!(len = text.len(), text = %text, "Received bot frame");

                match dispatch_frame(&state, &text, &client_tx, &mut registered_bot_id).await {
                    Ok(outcome) => {
                        debug!("Frame dispatched successfully");
                        if let BotDispatchOutcome::BotConnect {
                            registered,
                            bot_uuid,
                            connection_identity,
                        } = outcome
                        {
                            if registered_connection_identity.is_none() {
                                registered_connection_identity = connection_identity;
                            }
                            if observed_bot_uuid.is_none() {
                                observed_bot_uuid = bot_uuid;
                            }
                            if registered {
                                metrics_hook
                                    .registered(WsPeer::Bot, crate::bot::BOT_WS_ENDPOINT)
                                    .await;
                                if let (Some(token), Some(bot_uuid)) =
                                    (&agent_token, &registered_bot_id)
                                {
                                    if let Some(exp) = crate::bot::decode_jwt_exp(token) {
                                        state
                                            .bot_connections
                                            .set_token_expires_at(bot_uuid, exp)
                                            .await;
                                    }
                                }
                                if let (Some(backfill), Some(bot_uuid)) =
                                    (&state.agent_credential_backfill, &registered_bot_id)
                                {
                                    let backfill = Arc::clone(backfill);
                                    let bot_uuid = bot_uuid.clone();
                                    let at = agent_token.clone();
                                    let ac = agent_code_header.clone();
                                    tokio::spawn(bcs_observability::in_current_context(async move {
                                        backfill.backfill(&bot_uuid, at, ac).await;
                                    }));
                                }
                            } else {
                                metrics_hook
                                    .error(
                                        WsPeer::Bot,
                                        crate::bot::BOT_WS_ENDPOINT,
                                        WsErrorKind::RegisterRejected,
                                    )
                                    .await;
                            }
                        }
                    }
                    Err(e) => {
                        warn!(request_id = %bcs_observability::CurrentRequestId, error = %e, "Frame dispatch error");
                        let error_kind =
                            if let BotWsDispatchError::BotConnectError { bot_uuid, .. } = &e {
                                if observed_bot_uuid.is_none() {
                                    observed_bot_uuid = bot_uuid.clone();
                                }
                                WsErrorKind::RegisterRejected
                            } else {
                                WsErrorKind::DispatchError
                            };
                        metrics_hook
                            .error(WsPeer::Bot, crate::bot::BOT_WS_ENDPOINT, error_kind)
                            .await;
                        // Preserve the request id so reconnecting clients can observe
                        // the rejection before this unregistered socket is closed.
                        let duplicate_connect = matches!(
                            &e,
                            BotWsDispatchError::BotConnectError { source, .. }
                                if matches!(source.as_ref(), BotWsDispatchError::BotAlreadyConnected(_))
                        );
                        let request_id = if duplicate_connect {
                            serde_json::from_str::<serde_json::Value>(&text)
                                .ok()
                                .and_then(|frame| frame.get("id").cloned())
                                .unwrap_or_else(|| serde_json::json!("error"))
                        } else {
                            serde_json::json!("error")
                        };
                        // Send error response if possible
                        let _ = client_tx
                            .send(
                                serde_json::json!({
                                    "type": "res",
                                    "id": request_id,
                                    "ok": false,
                                    "error": {
                                        "code": if duplicate_connect { "already_connected" } else { "dispatch_error" },
                                        "message": e.to_string()
                                    }
                                })
                                .to_string(),
                            )
                            .await;
                    }
                }
            }
            Ok(Message::Binary(data)) => {
                warn!(request_id = %bcs_observability::CurrentRequestId, len = data.len(), "Received unexpected binary frame");
            }
            Ok(Message::Ping(_data)) => {
                debug!("Received ping, sending pong");
                // WebSocket automatically responds to ping with pong
            }
            Ok(Message::Pong(_)) => {
                debug!("Received pong");
            }
            Ok(Message::Close(close_frame)) => {
                close_reason = WsCloseReason::ClientClose;
                info!(
                    close_code = ?close_frame.as_ref().map(|f| f.code),
                    close_reason = ?close_frame.as_ref().map(|f| f.reason.to_string()),
                    "WebSocket close frame received"
                );
                break;
            }
            Err(e) => {
                let bot_uuid = observed_bot_uuid
                    .as_deref()
                    .or(registered_bot_id.as_deref());
                let registered = registered_bot_id.is_some();
                if is_connection_reset_without_closing_handshake(&e)
                    || is_io_connection_reset_by_peer(&e)
                {
                    close_reason = WsCloseReason::ClientClose;
                    debug!(
                        bot_uuid = bot_uuid.unwrap_or("unknown"),
                        registered,
                        error = %e,
                        "WebSocket connection reset without close frame"
                    );
                } else {
                    close_reason = WsCloseReason::ProtocolError;
                    log_websocket_error(&e, bot_uuid, registered);
                    metrics_hook
                        .error(
                            WsPeer::Bot,
                            crate::bot::BOT_WS_ENDPOINT,
                            WsErrorKind::ProtocolError,
                        )
                        .await;
                }
                break;
            }
        }
    }

    if send_error_seen.load(Ordering::Relaxed) {
        close_reason = WsCloseReason::SendError;
        metrics_hook
            .error(
                WsPeer::Bot,
                crate::bot::BOT_WS_ENDPOINT,
                WsErrorKind::SendError,
            )
            .await;
    }

    // Cleanup on disconnect
    if let Some(bot_id) = &registered_bot_id {
        // Ownership-guarded cleanup: after a same-token reconnect takeover (or
        // a scanner disconnect that re-admitted a newer socket) this handler no
        // longer owns the transport entry — the displaced socket's late
        // cleanup must NOT delete the newer connection nor release the runtime
        // slot the newer connection owns. The registry entry goes first and
        // only an owner cleanup proceeds to the runtime slot.
        let still_owns_slot = match &registered_connection_identity {
            Some(identity) => state.bot_connections.disconnect_owned(bot_id, identity).await,
            None => {
                state.bot_connections.disconnect(bot_id).await;
                true
            }
        };
        if !still_owns_slot {
            warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, "Superseded connection closed; newer connection retained");
        } else if let Err(err) = state
            .bot_runtime
            .disconnect_streaming(BotRuntimeDisconnectCommand {
                bot_id: bot_id.clone(),
            })
            .await
        {
            warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, error = %err, "Failed to record bot streaming disconnect");
        }

        // Bot is now offline but token persists for reconnection

        info!(
            bot_id = %bot_id,
            duration_ms = connected_at.elapsed().as_millis() as u64,
            "Bot disconnected"
        );
    } else {
        info!(
            duration_ms = connected_at.elapsed().as_millis() as u64,
            "Unregistered WebSocket connection closed"
        );
    }

    // Stop the write loop
    if leadership_shutdown.is_cancelled() {
        // The writer sends a retryable close independently of registry cleanup.
        if !write_handle.is_finished() {
            let _ = tokio::time::timeout(std::time::Duration::from_secs(2), &mut write_handle).await;
        }
    }
    write_handle.abort();
    metrics_hook
        .closed(
            WsPeer::Bot,
            crate::bot::BOT_WS_ENDPOINT,
            close_reason,
            connected_at.elapsed(),
        )
        .await;
}

fn log_websocket_error(error: &impl std::fmt::Display, bot_uuid: Option<&str>, registered: bool) {
    error!(
        request_id = %bcs_observability::CurrentRequestId,
        bot_uuid = bot_uuid.unwrap_or("unknown"),
        registered,
        error = %error,
        "WebSocket error"
    );
}

fn should_close_after_sending_bot_frame(frame: &str) -> bool {
    let Ok(value) = serde_json::from_str::<serde_json::Value>(frame) else {
        return false;
    };

    match value.get("type").and_then(|ty| ty.as_str()) {
        Some("event") => value
            .get("event")
            .and_then(|event| event.as_str())
            .is_some_and(|event| event == "bot.kicked"),
        Some("res") => {
            let is_error = value
                .get("ok")
                .and_then(|ok| ok.as_bool())
                .is_some_and(|ok| !ok);
            let is_connection_rejection = value
                .get("error")
                .and_then(|error| error.get("code"))
                .and_then(|code| code.as_str())
                .is_some_and(|code| matches!(code, "bot_delivery_is_provider" | "already_connected"));
            is_error && is_connection_rejection
        }
        _ => false,
    }
}

#[cfg(test)]
mod log_tests {
    use std::collections::HashMap;
    use std::sync::{Arc, Mutex};

    use tracing::field::{Field, Visit};
    use tracing::{Event, Subscriber};
    use tracing_subscriber::Layer;
    use tracing_subscriber::layer::Context;
    use tracing_subscriber::prelude::*;

    use super::*;

    #[derive(Clone, Default)]
    struct EventCapture {
        events: Arc<Mutex<Vec<HashMap<String, String>>>>,
    }

    impl<S> Layer<S> for EventCapture
    where
        S: Subscriber,
    {
        fn on_event(&self, event: &Event<'_>, _ctx: Context<'_, S>) {
            let mut fields = HashMap::new();
            event.record(&mut FieldVisitor(&mut fields));
            self.events.lock().unwrap().push(fields);
        }
    }

    struct FieldVisitor<'a>(&'a mut HashMap<String, String>);

    impl Visit for FieldVisitor<'_> {
        fn record_bool(&mut self, field: &Field, value: bool) {
            self.0.insert(field.name().to_string(), value.to_string());
        }

        fn record_str(&mut self, field: &Field, value: &str) {
            self.0.insert(field.name().to_string(), value.to_string());
        }

        fn record_debug(&mut self, field: &Field, value: &dyn std::fmt::Debug) {
            self.0
                .insert(field.name().to_string(), format!("{value:?}"));
        }
    }

    fn capture_error_event(bot_uuid: Option<&str>) -> HashMap<String, String> {
        let capture = EventCapture::default();
        let events = Arc::clone(&capture.events);
        let subscriber = tracing_subscriber::registry().with(capture);

        tracing::subscriber::with_default(subscriber, || {
            log_websocket_error(&"boom", bot_uuid, false);
        });

        events.lock().unwrap().pop().expect("expected error event")
    }

    #[test]
    fn websocket_error_log_includes_observed_bot_uuid() {
        let event = capture_error_event(Some("bot-provider"));

        assert_eq!(
            event.get("bot_uuid").map(String::as_str),
            Some("bot-provider")
        );
        assert_eq!(event.get("registered").map(String::as_str), Some("false"));
    }

    #[test]
    fn websocket_error_log_uses_unknown_before_bot_connect() {
        let event = capture_error_event(None);

        assert_eq!(event.get("bot_uuid").map(String::as_str), Some("unknown"));
        assert_eq!(event.get("registered").map(String::as_str), Some("false"));
    }
}

// The messages-only checker `is_connection_reset_without_closing_handshake`
// lives in `crate::shared` (shared with the web handler); this module imports
// it and keeps the io-level ECONNRESET classifier below, which is bot-side
// only.

/// True when the transport error chain carries the io-level abrupt peer TCP
/// reset (ECONNRESET) — the same expected client lifecycle event as
/// `is_connection_reset_without_closing_handshake`, surfacing through the
/// io layer instead of the websocket protocol layer. Like that signature,
/// the peer dropped the connection without a close handshake, so the bot
/// handler treats it as a normal client close rather than a server fault.
///
/// Classification walks the `source()` chain (`axum::Error` → tungstenite
/// error → `std::io::Error`) and matches on `ErrorKind::ConnectionReset`, so
/// it keeps working when the io error's Display text changes between
/// constructors or platforms — `Connection reset by peer (os error 104)` and
/// the errno-less `connection reset` share the same `kind()` and both
/// classify. Chains that never expose an io error fall back to the verified
/// production message anchor so the observed signature stays covered.
fn is_io_connection_reset_by_peer(error: &(dyn std::error::Error + 'static)) -> bool {
    let mut current: Option<&(dyn std::error::Error + 'static)> = Some(error);
    while let Some(err) = current {
        if let Some(io_err) = err.downcast_ref::<std::io::Error>() {
            return io_err.kind() == std::io::ErrorKind::ConnectionReset;
        }
        current = err.source();
    }
    error
        .to_string()
        .contains("Connection reset by peer (os error")
}

#[cfg(test)]
mod tests {
    use crate::shared::is_connection_reset_without_closing_handshake;

    use super::{is_io_connection_reset_by_peer, should_close_after_sending_bot_frame};

    #[test]
    fn closes_after_bot_kicked_event_frame() {
        let frame = r#"{"type":"event","event":"bot.kicked","payload":{"reason":"delivery_switched_to_provider"}}"#;
        assert!(should_close_after_sending_bot_frame(frame));
    }

    #[test]
    fn closes_after_provider_delivery_rejection_response() {
        let frame = r#"{"type":"res","id":"connect-1","ok":false,"error":{"code":"bot_delivery_is_provider","message":"Bot delivery is configured for HttpProvider"}}"#;
        assert!(should_close_after_sending_bot_frame(frame));
    }

    #[test]
    fn does_not_close_after_normal_response_frame() {
        let frame = r#"{"type":"res","id":"connect-1","ok":true,"payload":{}}"#;
        assert!(!should_close_after_sending_bot_frame(frame));
    }

    #[test]
    fn treats_connection_reset_without_close_frame_as_client_disconnect() {
        let error = "WebSocket protocol error: Connection reset without closing handshake";
        assert!(is_connection_reset_without_closing_handshake(&error));
    }

    #[test]
    fn classifies_io_level_connection_reset_by_error_kind_through_wrapped_chains() {
        use tokio_tungstenite::tungstenite::Error as TungsteniteError;
        // Every io error constructor whose kind() is ConnectionReset must be
        // an expected client disconnect: the ErrorKind-only form whose
        // Display is just "connection reset" (which a message match would
        // miss) and the errno-backed production form. Errno numbers differ
        // per platform, so each raw form is pinned to the target OS where it
        // is ECONNRESET.
        let mut io_resets: Vec<fn() -> std::io::Error> =
            vec![|| std::io::Error::from(std::io::ErrorKind::ConnectionReset)];
        #[cfg(target_os = "linux")]
        io_resets.push(|| std::io::Error::from_raw_os_error(104));
        #[cfg(target_os = "macos")]
        io_resets.push(|| std::io::Error::from_raw_os_error(54));
        for make_io_error in io_resets {
            // Production shape: the read loop sees an axum::Error wrapping a
            // tungstenite io error, so the kind() sits two source() hops down.
            let tungstenite_wrapped = axum::Error::new(TungsteniteError::Io(make_io_error()));
            assert!(
                is_io_connection_reset_by_peer(&tungstenite_wrapped),
                "tungstenite-wrapped io reset must classify: {tungstenite_wrapped}"
            );
            // axum::Error directly over the io error (one source() hop) and a
            // bare io error (top-level downcast) must classify too.
            let axum_wrapped = axum::Error::new(make_io_error());
            assert!(
                is_io_connection_reset_by_peer(&axum_wrapped),
                "axum-wrapped io reset must classify: {axum_wrapped}"
            );
            assert!(
                is_io_connection_reset_by_peer(&make_io_error()),
                "bare io reset must classify"
            );
        }
    }

    #[test]
    fn does_not_classify_other_transport_faults_as_io_level_disconnect() {
        use tokio_tungstenite::tungstenite::Error as TungsteniteError;
        // Negative counterexamples: genuine transport faults must stay on the
        // ERROR + ProtocolError path, never be downgraded.
        let io_faults: [fn() -> std::io::Error; 4] = [
            || std::io::Error::from(std::io::ErrorKind::BrokenPipe),
            || std::io::Error::from(std::io::ErrorKind::TimedOut),
            || std::io::Error::from(std::io::ErrorKind::ConnectionAborted),
            || std::io::Error::from_raw_os_error(32),
        ];
        for make_io_error in io_faults {
            let tungstenite_wrapped = axum::Error::new(TungsteniteError::Io(make_io_error()));
            assert!(
                !is_io_connection_reset_by_peer(&tungstenite_wrapped),
                "wrapped transport fault must stay on the alerting path: {tungstenite_wrapped}"
            );
            assert!(!is_io_connection_reset_by_peer(&make_io_error()));
        }
        // Protocol-level faults are not client disconnects.
        let protocol = axum::Error::new(TungsteniteError::ConnectionClosed);
        assert!(!is_io_connection_reset_by_peer(&protocol));
    }

    #[test]
    fn message_fallback_covers_verified_production_signature_only() {
        #[derive(Debug)]
        struct DisplayOnlyError(&'static str);
        impl std::fmt::Display for DisplayOnlyError {
            fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str(self.0)
            }
        }
        impl std::error::Error for DisplayOnlyError {}
        // Chains that hide the io error entirely: the verbatim production
        // signature ("IO error: Connection reset by peer (os error 104)"),
        // observed on a registered bot socket whose server-side cleanup,
        // token preservation, and same-token reconnect were verified in prod
        // logs, keeps classifying through the message fallback.
        let production = DisplayOnlyError("IO error: Connection reset by peer (os error 104)");
        assert!(is_io_connection_reset_by_peer(&production));
        assert!(is_io_connection_reset_by_peer(&DisplayOnlyError(
            "IO error: Connection reset by peer (os error 54)"
        )));
        // Other errno-bearing texts, the errno-less ErrorKind Display, and
        // protocol errors stay on the alerting path under the fallback.
        for text in [
            "IO error: Broken pipe (os error 32)",
            "IO error: Connection timed out (os error 110)",
            "IO error: Connection aborted (os error 103)",
            "WebSocket protocol error: SendAfterClosing",
            "Connection reset by peer",
            "connection reset",
        ] {
            assert!(
                !is_io_connection_reset_by_peer(&DisplayOnlyError(text)),
                "fallback must not classify {text} as a client disconnect"
            );
        }
    }

    #[test]
    fn does_not_classify_other_transport_errors_as_expected_disconnect() {
        // Negative counterexample: genuine protocol/IO faults must stay on
        // the ERROR + ProtocolError path, never be downgraded.
        for error in [
            "WebSocket protocol error: SendAfterClosing",
            "IO error: Connection reset by peer",
            "WebSocket protocol error: InvalidCloseSequence",
        ] {
            assert!(!is_connection_reset_without_closing_handshake(&error));
        }
    }
}
