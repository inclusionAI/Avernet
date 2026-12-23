use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::extract::ws::{Message, WebSocket};
use bcs_service_api::{
    WsCloseReason, WsErrorKind, WsLifecycleInstrumentationHook, WsPeer,
};
use futures::{SinkExt, StreamExt};
use serde::Deserialize;
use serde_json::Value;
use tokio::sync::mpsc;
use tracing::{debug, error, info, warn};

use crate::shared::OutboundFrame;
use crate::shared::is_connection_reset_without_closing_handshake;
use crate::web::{
    dispatch_client_frame, WebClientConnectionState, WebDispatchOutcome, WebDispatchState,
    WebWsDispatchError, WorkbenchConnectionAuth,
};

static CLIENT_COUNTER: AtomicU64 = AtomicU64::new(0);

const CLIENT_IDLE_TIMEOUT: Duration = Duration::from_secs(60);

#[derive(Debug, Deserialize)]
struct PingFrame {
    #[allow(dead_code)]
    r#type: String,
}

pub async fn handle_client_connection(
    socket: WebSocket,
    state: Arc<WebDispatchState>,
    auth: WorkbenchConnectionAuth,
    metrics_hook: Arc<dyn WsLifecycleInstrumentationHook>,
) {
    let leadership_shutdown = state.frontend_connections.connection_epoch.subscribe();
    let (mut ws_tx, mut ws_rx) = socket.split();
    let (client_tx, mut client_rx) = mpsc::channel::<String>(256);
    let mut connection_state = WebClientConnectionState::default();
    let mut protected_rx = connection_state.open_protected_queue();
    let connection_shutdown = connection_state.shutdown.clone();

    let connected_at = Instant::now();
    let client_id = CLIENT_COUNTER.fetch_add(1, Ordering::Relaxed);
    let send_error_seen = Arc::new(AtomicBool::new(false));
    let mut close_reason = WsCloseReason::Unknown;
    let mut flush_server_close = false;
    metrics_hook
        .accepted(WsPeer::Frontend, crate::web::FRONTEND_WS_ENDPOINT)
        .await;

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
                frame = protected_rx.recv() => {
                    // The FINAL writer: every protected frame in this
                    // queue was ALREADY authorized at the enqueue
                    // boundary against its operation's frozen permit
                    // (bot-authority spec §8.2 — 已准入输出不追溯).
                    // No authorization happens here: the writer just
                    // drains in order, so a mid-operation revocation
                    // or an admission-store read error can never
                    // interrupt an admitted stream.
                    let frame = match frame {
                        Some(frame) => frame,
                        None => break,
                    };
                    match frame {
                        OutboundFrame::Data { payload }
                        | OutboundFrame::Terminal { payload }
                        | OutboundFrame::ConnectionControl { payload } => payload,
                    }
                }
            };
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
        }
        if write_shutdown.is_cancelled() {
            // Drop the receiver first so concurrent senders immediately observe a
            // closed channel instead of enqueuing into a socket that is already
            // closing for leadership loss.
            drop(client_rx);
            crate::shared::leadership_close::close_for_leadership_change(&mut ws_tx).await;
        } else {
            let _ = ws_tx.send(Message::Close(None)).await;
        }
    });

    info!(
        client_id = client_id,
        bound_actor_id = ?auth.actor_id(),
        "New frontend WebSocket connection established"
    );

    loop {
        let next_message = tokio::select! {
            biased;
            _ = leadership_shutdown.cancelled() => {
                close_reason = WsCloseReason::ServerClose;
                info!(reason = "leadership_lost", "Closing WebSocket on non-leader");
                break;
            }
            _ = connection_shutdown.cancelled() => {
                close_reason = WsCloseReason::ServerClose;
                flush_server_close = true;
                break;
            }
            next_message = tokio::time::timeout(CLIENT_IDLE_TIMEOUT, ws_rx.next()) => next_message,
        };
        match next_message {
            Ok(Some(msg_result)) => {
                match msg_result {
                    Ok(Message::Text(text)) => {
                        debug!(client_id = client_id, len = text.len(), "Received text frame");

                        if is_ping_frame(&text) {
                            send_pong(&client_tx).await;
                            debug!(client_id = client_id, "Ping received, pong sent");
                            continue;
                        }

                        match dispatch_client_frame(
                            &state,
                            &text,
                            &client_tx,
                            &mut connection_state,
                            &auth,
                        ).await {
                            Ok(outcome) => {
                                debug!(client_id = client_id, "Frame dispatched successfully");
                                match outcome {
                                    WebDispatchOutcome::ClientConnect { subscribed } => {
                                        if subscribed {
                                            metrics_hook
                                                .registered(
                                                    WsPeer::Frontend,
                                                    crate::web::FRONTEND_WS_ENDPOINT,
                                                )
                                                .await;
                                        } else {
                                            metrics_hook
                                                .error(
                                                    WsPeer::Frontend,
                                                    crate::web::FRONTEND_WS_ENDPOINT,
                                                    WsErrorKind::RegisterRejected,
                                                )
                                                .await;
                                        }
                                    }
                                    WebDispatchOutcome::Close => {
                                        close_reason = WsCloseReason::ProtocolError;
                                        flush_server_close = true;
                                        break;
                                    }
                                    WebDispatchOutcome::Dispatched => {}
                                }
                            }
                            Err(e) => {
                                warn!(request_id = %bcs_observability::CurrentRequestId, client_id = client_id, error = %e, "Frame dispatch error");
                                let error_kind = if matches!(&e, WebWsDispatchError::ClientConnectError(_)) {
                                    WsErrorKind::RegisterRejected
                                } else {
                                    WsErrorKind::DispatchError
                                };
                                metrics_hook
                                    .error(
                                        WsPeer::Frontend,
                                        crate::web::FRONTEND_WS_ENDPOINT,
                                        error_kind,
                                    )
                                    .await;
                                // Echo the request id when the failing frame
                                // carries one: Workbench clients await responses
                                // BY REQUEST ID, so a dangling id-less error res
                                // surfaces in the UI as "no response at all".
                                // Unparseable/non-request frames keep the
                                // legacy "error" placeholder.
                                let request_frame_id = serde_json::from_str::<Value>(&text)
                                    .ok()
                                    .and_then(|frame| {
                                        let is_request =
                                            frame.get("type").and_then(Value::as_str) == Some("req");
                                        let id = frame.get("id").and_then(Value::as_str)?;
                                        is_request.then(|| id.to_string())
                                    })
                                    .unwrap_or_else(|| "error".to_string());
                                let _ = client_tx.send(
                                    serde_json::json!({
                                        "type": "res",
                                        "id": request_frame_id,
                                        "ok": false,
                                        "error": {
                                            "code": "dispatch_error",
                                            "message": e.to_string()
                                        }
                                    }).to_string()
                                ).await;
                            }
                        }
                    }
                    Ok(Message::Binary(data)) => {
                        warn!(request_id = %bcs_observability::CurrentRequestId, client_id = client_id, len = data.len(), "Received unexpected binary frame");
                    }
                    Ok(Message::Ping(_data)) => {
                        debug!(client_id = client_id, "Received WebSocket ping");
                    }
                    Ok(Message::Pong(_)) => {
                        debug!(client_id = client_id, "Received WebSocket pong");
                    }
                    Ok(Message::Close(close_frame)) => {
                        close_reason = WsCloseReason::ClientClose;
                        info!(
                            client_id = client_id,
                            close_code = ?close_frame.as_ref().map(|f| f.code),
                            close_reason = ?close_frame.as_ref().map(|f| f.reason.to_string()),
                            "WebSocket close frame received"
                        );
                        break;
                    }
                    Err(e) => {
                        // An abrupt peer TCP reset (page unload / network
                        // switch) never carries a close handshake; that is
                        // an expected client lifecycle event, not a server
                        // fault — classify it like the bot handler does
                        // instead of feeding ERROR-level alarm noise.
                        if is_connection_reset_without_closing_handshake(&e) {
                            close_reason = WsCloseReason::ClientClose;
                            debug!(
                                request_id = %bcs_observability::CurrentRequestId,
                                client_id = client_id,
                                error = %e,
                                "WebSocket connection reset without close frame"
                            );
                        } else {
                            close_reason = WsCloseReason::ProtocolError;
                            error!(request_id = %bcs_observability::CurrentRequestId, client_id = client_id, error = %e, "WebSocket error");
                            metrics_hook
                                .error(
                                    WsPeer::Frontend,
                                    crate::web::FRONTEND_WS_ENDPOINT,
                                    WsErrorKind::ProtocolError,
                                )
                                .await;
                        }
                        break;
                    }
                }
            }
            Ok(None) => {
                info!(client_id = client_id, "WebSocket stream ended");
                break;
            }
            Err(_timeout) => {
                close_reason = WsCloseReason::IdleTimeout;
                info!(
                    client_id = client_id,
                    timeout_secs = CLIENT_IDLE_TIMEOUT.as_secs(),
                    "Client idle timeout, closing connection"
                );
                let _ = client_tx.send(
                    serde_json::json!({
                        "type": "event",
                        "event": "close",
                        "payload": {
                            "reason": "idle_timeout",
                            "message": format!("No activity for {} seconds", CLIENT_IDLE_TIMEOUT.as_secs())
                        }
                    }).to_string()
                ).await;
                break;
            }
        }
    }

    if send_error_seen.load(Ordering::Relaxed) {
        close_reason = WsCloseReason::SendError;
        metrics_hook
            .error(
                WsPeer::Frontend,
                crate::web::FRONTEND_WS_ENDPOINT,
                WsErrorKind::SendError,
            )
            .await;
    }

    for run_id in &connection_state.active_run_ids {
        state.run_channels.unregister(run_id).await;
        debug!(client_id = client_id, run_id = %run_id, "Unregistered run channel on disconnect");
    }
    for (session_id, conn_id, _) in &connection_state.subscribed_sessions {
        state.frontend_connections.unsubscribe(session_id, *conn_id).await;
        debug!(
            client_id = client_id,
            session_id = %session_id,
            conn_id = conn_id,
            "Unsubscribed frontend connection on disconnect"
        );
    }

    info!(
        client_id = client_id,
        duration_ms = connected_at.elapsed().as_millis() as u64,
        active_runs = connection_state.active_run_ids.len(),
        subscribed_sessions = connection_state.subscribed_sessions.len(),
        "Frontend client disconnected"
    );

    if flush_server_close || leadership_shutdown.is_cancelled() {
        drop(client_tx);
        let _ = tokio::time::timeout(Duration::from_secs(2), &mut write_handle).await;
    }
    write_handle.abort();
    metrics_hook
        .closed(
            WsPeer::Frontend,
            crate::web::FRONTEND_WS_ENDPOINT,
            close_reason,
            connected_at.elapsed(),
        )
        .await;
}

fn is_ping_frame(text: &str) -> bool {
    if text.contains(r#""type":"ping""#) || text.contains(r#""type": "ping""#) {
        serde_json::from_str::<PingFrame>(text).is_ok()
    } else {
        false
    }
}

async fn send_pong(tx: &mpsc::Sender<String>) {
    let ts = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0);

    let pong = serde_json::json!({
        "type": "event",
        "event": "pong",
        "payload": {
            "ts": ts
        }
    });

    let _ = tx.send(pong.to_string()).await;
}
