use std::collections::HashMap;

use async_trait::async_trait;
use bcs_domain::BotDeliveryTarget;
use bcs_protocol::{BcsFrame, ChatAbortParams, ChatAbortResult, RequestFrame, ResponseFrame};
use bcs_service_api::{
    BotAbortDeliveryCommand, BotAbortDeliveryResult, BotConnectionControlPort, BotDeliveryCommand,
    BotDeliveryPort, BotDeliveryResult, InteractionProviderAck, InteractionProviderCommand,
    InteractionProviderPort, KickReason, ServiceError, ServiceResult,
};
use tokio::sync::{RwLock, mpsc, oneshot};
use tracing::{debug, warn};

fn is_unknown_method_code(code: &str) -> bool {
    [
        "not_found",
        "unknown_method",
        "method_not_found",
        "not_implemented",
    ]
    .iter()
    .any(|candidate| code.eq_ignore_ascii_case(candidate))
}

pub(crate) fn normalize_client_kind(client_kind: Option<String>) -> Option<String> {
    client_kind
        .map(|kind| kind.trim().to_string())
        .filter(|kind| !kind.is_empty())
        .map(|kind| {
            if kind.eq_ignore_ascii_case("native_mcp") {
                "native_mcp".to_string()
            } else {
                kind
            }
        })
}

#[derive(Debug)]
struct BotConnection {
    tx: mpsc::Sender<String>,
    identity: String,
    token_expires_at: Option<u64>,
    protocol_version: u32,
    client_kind: Option<String>,
    run_sequences: HashMap<String, RunSequenceState>,
}

#[derive(Debug, Default)]
struct RunSequenceState {
    committed_seq: Option<u64>,
    pending_seq: Option<u64>,
    terminal_fingerprint: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BotConnectionProtocol {
    pub protocol_version: u32,
    pub client_kind: Option<String>,
}

#[derive(Debug, Default)]
pub struct BotConnectionRegistry {
    pub connection_epoch: crate::shared::connection_epoch::ConnectionEpoch,
    connections: RwLock<HashMap<String, BotConnection>>,
    pending_requests: RwLock<HashMap<String, oneshot::Sender<serde_json::Value>>>,
    pending_abort_requests: RwLock<HashMap<String, oneshot::Sender<ResponseFrame>>>,
    pending_interaction_requests: RwLock<HashMap<String, oneshot::Sender<ResponseFrame>>>,
}

impl BotConnectionRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    pub async fn connect(&self, bot_id: String, tx: mpsc::Sender<String>) {
        self.connect_with_protocol(bot_id, tx, 1, None).await;
    }

    pub async fn connect_with_protocol(
        &self,
        bot_id: String,
        tx: mpsc::Sender<String>,
        protocol_version: u32,
        client_kind: Option<String>,
    ) {
        let client_kind = normalize_client_kind(client_kind);
        self.connections.write().await.insert(
            bot_id,
            BotConnection {
                tx,
                identity: uuid::Uuid::new_v4().to_string(),
                token_expires_at: None,
                protocol_version,
                client_kind,
                run_sequences: HashMap::new(),
            },
        );
    }

    pub async fn protocol(&self, bot_id: &str) -> Option<BotConnectionProtocol> {
        self.connections.read().await.get(bot_id).map(|connection| {
            BotConnectionProtocol {
                protocol_version: connection.protocol_version,
                client_kind: connection.client_kind.clone(),
            }
        })
    }

    /// Reserve a strictly increasing V3 sequence number for one run.
    ///
    /// The reservation is committed only after business processing succeeds;
    /// callers must release it on failure so the same frame can be retried.
    pub async fn reserve_run_event_seq(&self, bot_id: &str, run_id: &str, seq: u64) -> bool {
        let mut connections = self.connections.write().await;
        let Some(connection) = connections.get_mut(bot_id) else {
            return false;
        };
        let state = connection
            .run_sequences
            .entry(run_id.to_string())
            .or_default();
        if state.pending_seq.is_some()
            || state.committed_seq.is_some_and(|previous| seq <= previous)
        {
            return false;
        }
        state.pending_seq = Some(seq);
        true
    }

    pub async fn commit_run_event_seq(
        &self,
        bot_id: &str,
        run_id: &str,
        seq: u64,
        terminal_fingerprint: Option<String>,
    ) -> bool {
        let mut connections = self.connections.write().await;
        let Some(state) = connections
            .get_mut(bot_id)
            .and_then(|connection| connection.run_sequences.get_mut(run_id))
        else {
            return false;
        };
        if state.pending_seq != Some(seq) {
            return false;
        }
        state.pending_seq = None;
        state.committed_seq = Some(seq);
        if terminal_fingerprint.is_some() {
            state.terminal_fingerprint = terminal_fingerprint;
        }
        true
    }

    pub async fn release_run_event_seq(&self, bot_id: &str, run_id: &str, seq: u64) {
        let mut connections = self.connections.write().await;
        let Some(state) = connections
            .get_mut(bot_id)
            .and_then(|connection| connection.run_sequences.get_mut(run_id))
        else {
            return;
        };
        if state.pending_seq == Some(seq) {
            state.pending_seq = None;
        }
    }

    pub async fn is_terminal_replay(
        &self,
        bot_id: &str,
        run_id: &str,
        seq: u64,
        fingerprint: &str,
    ) -> bool {
        self.connections
            .read()
            .await
            .get(bot_id)
            .and_then(|connection| connection.run_sequences.get(run_id))
            .is_some_and(|state| {
                state.committed_seq == Some(seq)
                    && state.terminal_fingerprint.as_deref() == Some(fingerprint)
            })
    }

    pub(super) async fn identity_for_sender(&self, bot_id: &str, sender: &mpsc::Sender<String>) -> Option<String> {
        self.connections.read().await.get(bot_id)
            .filter(|c| c.tx.same_channel(sender))
            .map(|c| c.identity.clone())
    }

    /// A token-expiry or kick may already have removed the sender. Never
    /// release the streaming slot or remove a different socket's registration.
    pub(super) async fn disconnect_sender(&self, bot_id: &str, sender: &mpsc::Sender<String>) -> bool {
        let mut connections = self.connections.write().await;
        if connections.get(bot_id).is_some_and(|c| !c.tx.same_channel(sender)) {
            return false;
        }
        connections.remove(bot_id);
        true
    }

    pub async fn disconnect(&self, bot_id: &str) {
        self.connections.write().await.remove(bot_id);
    }

    pub async fn is_connected(&self, bot_id: &str) -> bool {
        self.connections.read().await.contains_key(bot_id)
    }

    pub async fn set_token_expires_at(&self, bot_id: &str, expires_at: u64) {
        let mut conns = self.connections.write().await;
        if let Some(conn) = conns.get_mut(bot_id) {
            conn.token_expires_at = Some(expires_at);
        }
    }

    /// Collect bot_ids whose token will expire within `early_secs` from now.
    /// i.e. disconnect bots where: now + early_secs >= exp
    pub async fn collect_expiring(&self, now_secs: u64, early_secs: u64) -> Vec<String> {
        let conns = self.connections.read().await;
        conns
            .iter()
            .filter_map(|(bot_id, conn)| {
                let exp = conn.token_expires_at?;
                if now_secs + early_secs >= exp {
                    Some(bot_id.clone())
                } else {
                    None
                }
            })
            .collect()
    }

    pub async fn send_frame_json(&self, bot_id: &str, frame_json: String) -> Result<(), ()> {
        self.send_frame_on_connection(bot_id, frame_json, None).await
    }

    async fn send_frame_on_connection(
        &self,
        bot_id: &str,
        frame_json: String,
        expected_connection: Option<&str>,
    ) -> Result<(), ()> {
        let maybe_tx = self
            .connections
            .read()
            .await
            .get(bot_id)
            .filter(|c| expected_connection.is_none_or(|expected| c.identity == expected))
            .map(|c| c.tx.clone());
        let Some(tx) = maybe_tx else {
            debug!(bot_id = %bot_id, "bot delivery skipped: not connected");
            return Err(());
        };

        tx.send(frame_json).await.map_err(|err| {
            warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, error = %err, "bot delivery failed");
        })
    }

    pub async fn send_request(
        &self,
        bot_id: &str,
        method: &str,
        params: serde_json::Value,
        timeout_ms: u64,
    ) -> Result<serde_json::Value, String> {
        let request_id = uuid::Uuid::new_v4().to_string();
        let frame = BcsFrame::Request(RequestFrame::new(
            request_id.clone(),
            method.to_string(),
            Some(params),
        ));
        let frame_str = serde_json::to_string(&frame).map_err(|e| e.to_string())?;

        let (tx, rx) = oneshot::channel::<serde_json::Value>();
        {
            let mut pending = self.pending_requests.write().await;
            pending.insert(request_id.clone(), tx);
        }

        if self.send_frame_json(bot_id, frame_str).await.is_err() {
            let mut pending = self.pending_requests.write().await;
            pending.remove(&request_id);
            return Err(format!("Bot '{}' not connected", bot_id));
        }

        match tokio::time::timeout(std::time::Duration::from_millis(timeout_ms), rx).await {
            Ok(Ok(payload)) => Ok(payload),
            Ok(Err(_)) => Err("Request channel closed".to_string()),
            Err(_) => {
                let mut pending = self.pending_requests.write().await;
                pending.remove(&request_id);
                Err(format!(
                    "Request to bot '{}' timed out after {}ms",
                    bot_id, timeout_ms
                ))
            }
        }
    }

    pub async fn resolve_pending_request(&self, request_id: &str, response: serde_json::Value) {
        let mut pending = self.pending_requests.write().await;
        if let Some(tx) = pending.remove(request_id) {
            let _ = tx.send(response);
        }
    }

    pub async fn resolve_pending_abort_request(
        &self,
        request_id: &str,
        response: ResponseFrame,
    ) -> bool {
        let mut pending = self.pending_abort_requests.write().await;
        let Some(tx) = pending.remove(request_id) else {
            return false;
        };
        let _ = tx.send(response);
        true
    }

    pub async fn resolve_pending_interaction_request(
        &self,
        request_id: &str,
        response: ResponseFrame,
    ) -> bool {
        let mut pending = self.pending_interaction_requests.write().await;
        let Some(tx) = pending.remove(request_id) else {
            return false;
        };
        let _ = tx.send(response);
        true
    }
}

/// Bot WebSocket 是常驻连接,interaction.resolve 属于控制类请求-回执
/// (bot 只需确认"已收到"),往返延迟应远低于 HTTP 回调场景
/// (HttpProviderTransport 的回调 client 为 65s 总超时,chat.abort 下行
/// 为 60s)。15s 为 spec 定的传输层超时:容忍慢引擎的正常确认,同时
/// 避免故障 bot 把 HITL resolve 挂 60s 以上。
const INTERACTION_RESOLVE_TIMEOUT_MS: u64 = 15_000;

#[async_trait]
impl InteractionProviderPort for BotConnectionRegistry {
    async fn resolve_interaction(
        &self,
        command: InteractionProviderCommand,
    ) -> ServiceResult<InteractionProviderAck> {
        let BotDeliveryTarget::WebSocket { bot_id } = &command.target else {
            return Err(ServiceError::InvalidOperation {
                message: "websocket registry cannot resolve an HTTP Provider interaction".to_string(),
                request_id: Some(command.bcs_run_id),
            });
        };

        let mut params = match command.resolution {
            serde_json::Value::Object(map) => map,
            _ => {
                return Err(ServiceError::InvalidOperation {
                    message: "interaction resolution must be a JSON object".to_string(),
                    request_id: Some(command.bcs_run_id),
                });
            }
        };
        params.insert(
            "bcsRunId".to_string(),
            serde_json::Value::String(command.bcs_run_id.clone()),
        );
        params.insert(
            "runId".to_string(),
            serde_json::Value::String(command.provider_run_id),
        );
        params.insert(
            "interactionId".to_string(),
            serde_json::Value::String(command.interaction_id),
        );
        params.insert(
            "kind".to_string(),
            serde_json::Value::String(command.kind.as_slug().to_string()),
        );
        params.insert(
            "idempotencyKey".to_string(),
            serde_json::Value::String(command.idempotency_key),
        );

        let request_id = uuid::Uuid::new_v4().to_string();
        let frame = BcsFrame::Request(RequestFrame::new(
            request_id.clone(),
            "interaction.resolve",
            Some(serde_json::Value::Object(params)),
        ));
        let frame_json = serde_json::to_string(&frame).map_err(|error| {
            ServiceError::InternalError(format!("serialize interaction.resolve frame: {error}"))
        })?;

        let (tx, rx) = oneshot::channel();
        self.pending_interaction_requests
            .write()
            .await
            .insert(request_id.clone(), tx);

        if self.send_frame_json(bot_id, frame_json).await.is_err() {
            self.pending_interaction_requests
                .write()
                .await
                .remove(&request_id);
            return Err(ServiceError::BotNotConnected(bot_id.clone()));
        }

        let response = match tokio::time::timeout(
            std::time::Duration::from_millis(INTERACTION_RESOLVE_TIMEOUT_MS),
            rx,
        )
        .await
        {
            Ok(Ok(response)) => response,
            Ok(Err(_)) => {
                return Err(ServiceError::InternalError(
                    "interaction.resolve response channel closed".to_string(),
                ));
            }
            Err(_) => {
                self.pending_interaction_requests
                    .write()
                    .await
                    .remove(&request_id);
                return Err(ServiceError::InternalError(format!(
                    "interaction.resolve request timed out after {INTERACTION_RESOLVE_TIMEOUT_MS}ms"
                )));
            }
        };

        if !response.ok {
            let unsupported = response
                .error
                .as_ref()
                .is_some_and(|error| is_unknown_method_code(&error.code));
            let message = response.error.map_or_else(
                || "Bot rejected interaction.resolve".to_string(),
                |error| format!("{}: {}", error.code, error.message),
            );
            return Ok(InteractionProviderAck {
                ok: false,
                retryable: Some(!unsupported),
                error: Some(message),
            });
        }

        Ok(InteractionProviderAck {
            ok: true,
            retryable: None,
            error: None,
        })
    }
}

#[async_trait]
impl BotDeliveryPort for BotConnectionRegistry {
    async fn connection_identity(&self, target: &BotDeliveryTarget) -> Option<String> {
        let BotDeliveryTarget::WebSocket { bot_id } = target else { return None; };
        self.connections.read().await.get(bot_id).map(|c| c.identity.clone())
    }

    async fn deliver_on_connection(
        &self,
        cmd: BotDeliveryCommand,
        connection_id: &str,
    ) -> ServiceResult<BotDeliveryResult> {
        self.deliver_inner(cmd, Some(connection_id)).await
    }

    async fn abort_on_connection(
        &self,
        cmd: BotAbortDeliveryCommand,
        connection_id: &str,
    ) -> ServiceResult<BotAbortDeliveryResult> {
        self.abort_inner(cmd, Some(connection_id)).await
    }

    async fn is_available(&self, target: &BotDeliveryTarget) -> bool {
        match target {
            BotDeliveryTarget::WebSocket { bot_id } => {
                self.connections.read().await.contains_key(bot_id)
            }
            BotDeliveryTarget::HttpProvider { .. } => false,
        }
    }

    async fn deliver(&self, cmd: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
        self.deliver_inner(cmd, None).await
    }

    async fn abort(&self, cmd: BotAbortDeliveryCommand) -> ServiceResult<BotAbortDeliveryResult> {
        self.abort_inner(cmd, None).await
    }
}

impl BotConnectionRegistry {
    async fn deliver_inner(
        &self,
        cmd: BotDeliveryCommand,
        expected_connection: Option<&str>,
    ) -> ServiceResult<BotDeliveryResult> {
        let BotDeliveryTarget::WebSocket { bot_id } = &cmd.target else {
            return Ok(BotDeliveryResult {
                target_bot_id: cmd.target_bot_id().to_string(),
                delivered: false,
                error: Some(ServiceError::InvalidOperation {
                    message: "websocket registry cannot deliver http provider target".to_string(),
                    request_id: Some(cmd.run_id),
                }),
            });
        };
        let frame_json = serde_json::to_string(&cmd.frame)
            .map_err(|err| ServiceError::InternalError(format!("serialize bot frame: {err}")))?;

        match self.send_frame_on_connection(bot_id, frame_json, expected_connection).await {
            Ok(()) => Ok(BotDeliveryResult {
                target_bot_id: bot_id.clone(),
                delivered: true,
                error: None,
            }),
            Err(()) => {
                // No sender was selected, or the local channel returned the
                // frame unqueued. Report that stronger fact for pinned state
                // machine frames only; preserve ordinary Task/Send outcomes.
                let pinned_node = expected_connection.is_some()
                    && matches!(cmd.delivery_kind, bcs_service_api::BotDeliveryKind::TaskDispatch)
                    && matches!(&cmd.frame, BcsFrame::Request(req) if req.method == "chat.send"
                        && req.params.as_ref().and_then(|p| p.pointer("/session_context/group_type"))
                            .and_then(|v| v.as_str()) == Some("state_machine"));
                let pinned_notice = expected_connection.is_some()
                    && matches!(cmd.delivery_kind, bcs_service_api::BotDeliveryKind::Send)
                    && matches!(&cmd.frame, BcsFrame::Request(req) if req.method == "chat.send"
                        && req.params.as_ref().and_then(|p| p.get("channel")).is_some_and(|channel|
                            channel["actor_id"] == bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER
                            && channel["actor_name"] == bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER_NAME
                            && channel.get("identity_forwarding").is_none()));
                let error = if pinned_node {
                    ServiceError::DeliveryNotSent { code: "connection_lost", retryable: true }
                } else if pinned_notice {
                    // The wire sender alone is not proof of private provenance.
                    // The queue must check its durable projection before retry.
                    ServiceError::DeliveryNotSent { code: "state_machine_send_not_enqueued", retryable: true }
                } else {
                    ServiceError::BotNotConnected(bot_id.clone())
                };
                Ok(BotDeliveryResult { target_bot_id: bot_id.clone(), delivered: false, error: Some(error) })
            }
        }
    }

    async fn abort_inner(
        &self,
        cmd: BotAbortDeliveryCommand,
        expected_connection: Option<&str>,
    ) -> ServiceResult<BotAbortDeliveryResult> {
        let BotDeliveryTarget::WebSocket { bot_id } = &cmd.target else {
            return Err(ServiceError::InvalidOperation {
                message: "websocket registry cannot abort an HTTP Provider target".to_string(),
                request_id: Some(cmd.command_id),
            });
        };
        let run_id = cmd
            .run_id
            .as_deref()
            .ok_or_else(|| ServiceError::InvalidOperation {
                message: "Bot WebSocket chat.abort requires an exact run_id".to_string(),
                request_id: Some(cmd.command_id.clone()),
            })?;
        let params = serde_json::to_value(ChatAbortParams {
            session_key: cmd.session_id.clone(),
            run_id: Some(run_id.to_string()),
        })
        .map_err(|error| ServiceError::InternalError(format!("serialize chat.abort: {error}")))?;
        let frame = BcsFrame::Request(RequestFrame::new(
            cmd.command_id.clone(),
            "chat.abort",
            Some(params),
        ));
        let frame_json = serde_json::to_string(&frame).map_err(|error| {
            ServiceError::InternalError(format!("serialize chat.abort frame: {error}"))
        })?;
        let (tx, rx) = oneshot::channel();
        self.pending_abort_requests
            .write()
            .await
            .insert(cmd.command_id.clone(), tx);
        if self.send_frame_on_connection(bot_id, frame_json, expected_connection).await.is_err() {
            self.pending_abort_requests
                .write()
                .await
                .remove(&cmd.command_id);
            return Err(ServiceError::BotNotConnected(bot_id.clone()));
        }
        let response = match tokio::time::timeout(
            std::time::Duration::from_millis(cmd.timeout_ms),
            rx,
        )
        .await
        {
            Ok(Ok(response)) => response,
            Ok(Err(_)) => {
                return Err(ServiceError::InternalError(
                    "chat.abort response channel closed".to_string(),
                ));
            }
            Err(_) => {
                self.pending_abort_requests
                    .write()
                    .await
                    .remove(&cmd.command_id);
                return Err(ServiceError::InternalError(format!(
                    "chat.abort request timed out after {}ms",
                    cmd.timeout_ms
                )));
            }
        };
        if !response.ok {
            if response
                .error
                .as_ref()
                .is_some_and(|error| is_unknown_method_code(&error.code))
            {
                return Err(ServiceError::BotMethodUnsupported {
                    bot_id: bot_id.clone(),
                    method: "chat.abort".to_string(),
                });
            }
            let error = response.error.map_or_else(
                || "Bot rejected chat.abort".to_string(),
                |error| format!("{}: {}", error.code, error.message),
            );
            return Err(ServiceError::InvalidOperation {
                message: error,
                request_id: Some(cmd.command_id),
            });
        }
        let result: ChatAbortResult =
            serde_json::from_value(response.payload.unwrap_or(serde_json::Value::Null)).map_err(
                |error| ServiceError::InternalError(format!("decode chat.abort response: {error}")),
            )?;
        if result.aborted_run_ids.len() > 1
            || result
                .aborted_run_ids
                .first()
                .is_some_and(|aborted| aborted != run_id)
        {
            return Err(ServiceError::InvalidOperation {
                message: "Bot chat.abort returned run ids outside the exact request scope"
                    .to_string(),
                request_id: Some(cmd.command_id),
            });
        }
        Ok(BotAbortDeliveryResult {
            target_bot_id: bot_id.clone(),
            aborted_run_ids: result.aborted_run_ids,
        })
    }
}

#[async_trait]
impl BotConnectionControlPort for BotConnectionRegistry {
    async fn kick(&self, bot_id: &str, reason: KickReason) -> bool {
        let maybe_conn = self.connections.write().await.remove(bot_id);
        let Some(conn) = maybe_conn else {
            debug!(bot_id = %bot_id, "kick skipped: bot not connected");
            return false;
        };
        let frame = serde_json::json!({
            "type": "event",
            "event": "bot.kicked",
            "payload": { "reason": reason.as_str() },
        });
        let frame_str = match serde_json::to_string(&frame) {
            Ok(s) => s,
            Err(err) => {
                warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, error = %err, "kick: failed to serialize event frame");
                return true;
            }
        };
        let _ = conn.tx.send(frame_str).await;
        drop(conn);
        true
    }
}

#[cfg(test)]
mod cleanup_tests {
    use super::*;

    #[tokio::test]
    async fn old_socket_cleanup_cannot_remove_replacement() {
        let registry = BotConnectionRegistry::new();
        let (old, _old_rx) = mpsc::channel(1);
        let (new, _new_rx) = mpsc::channel(1);
        registry.connect("bot".into(), old.clone()).await;
        let first = registry.identity_for_sender("bot", &old).await.unwrap();
        registry.connect("bot".into(), new.clone()).await;
        let second = registry.identity_for_sender("bot", &new).await.unwrap();
        assert_ne!(first, second);
        assert!(registry.identity_for_sender("bot", &old).await.is_none());
        assert!(!registry.disconnect_sender("bot", &old).await);
        assert_eq!(registry.identity_for_sender("bot", &new).await, Some(second));
        assert!(registry.disconnect_sender("bot", &new).await);
        assert!(!registry.is_connected("bot").await);
    }
}
