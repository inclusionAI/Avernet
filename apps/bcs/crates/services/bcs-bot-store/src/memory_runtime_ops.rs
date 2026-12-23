//! Streaming connection and request-response bodies for `MemoryBotRepo`.
//!
//! Moved verbatim from the `BotRepoPort` trait impl during the bot-avatar
//! plan Task 1 file-size split; the trait impl keeps explicit delegations
//! to these `*_impl` inherent methods.

use std::time::{Duration, Instant};

use tokio::sync::oneshot;
use tracing::{debug, info, warn};

use bcs_config::resolve_env_str as resolve_env;
use bcs_service_api::{
    BotCapabilities, ConnectStreamError, FriendCheckInStrategy, UserVisibility,
    is_mock_token,
};
use bcs_service_api::port::repo::BotRepoPort;

use super::MemoryBotRepo;
use super::{BotConnection, RegisteredBotInner};

impl MemoryBotRepo {
    pub(super) async fn connect_or_promote_streaming_impl(
        &self,
        bot_id: String,
    ) -> Result<String, ConnectStreamError> {
        let existing_token = self.load_token(&bot_id).await;
        let is_mock = existing_token.as_deref().map(is_mock_token).unwrap_or(false);
        let bot_exists = {
            let in_mem = self.bots.read().await.get(&bot_id).is_some();
            in_mem || existing_token.is_some() || self.bot_info_path(&bot_id).exists()
        };
        let in_memory_connected = {
            let bots = self.bots.read().await;
            bots.get(&bot_id)
                .map(|bot| bot.ws_connection.is_some())
                .unwrap_or(false)
        };
        let token_preview = |t: &str| format!("{}...", &t[..t.len().min(4)]);

        match (bot_exists, is_mock, in_memory_connected) {
            (false, _, _) => {
                let session_token = uuid::Uuid::new_v4().to_string();
                let mut bots = self.bots.write().await;
                bots.insert(
                    bot_id.clone(),
                    RegisteredBotInner {
                        bot_id: bot_id.clone(),
                        last_heartbeat: Instant::now(),
                        capabilities: BotCapabilities::default(),
                        ws_connection: Some(BotConnection {
                            session_token: session_token.clone(),
                            connected_at: Instant::now(),
                        }),
                        session_token: Some(session_token.clone()),
                        env: Some(resolve_env()),
                        status: bcs_service_api::ActorStatus::Online,
                        actor_kind: bcs_service_api::ActorKind::Bot,
                        created_by: None,
                        protocol_version: 1,
                        user_visibility: UserVisibility::default(),
                        friend_ext: serde_json::Map::new(),
                        friend_check_in_strategy: FriendCheckInStrategy::default(),
                    },
                );
                self.token_to_bot
                    .write()
                    .await
                    .insert(session_token.clone(), bot_id.clone());
                info!(
                    bot_id = %bot_id,
                    branch = "create",
                    token_preview = %token_preview(&session_token),
                    "register_streaming_connection: create"
                );
                Ok(session_token)
            }
            (true, true, _) => {
                let previous_mock = existing_token.clone();
                let session_token = uuid::Uuid::new_v4().to_string();
                // Persist FIRST (disk file): if this fails, surface the error
                // before any in-memory mutation, so memory and the persisted
                // file never split into a half-state that only surfaces as a
                // stale-MOCK reconnect after a restart. Persisting before the
                // `bots.write()` lock also sidesteps the prior deadlock:
                // `save_token` re-acquires `bots.write()`.
                if let Err(err) = self.save_token(&bot_id, &session_token).await {
                    warn!(
                        request_id = %bcs_observability::CurrentRequestId,
                        bot_id = %bot_id,
                        error = %err,
                        "connect_or_promote_streaming: promote_mock disk persist failed; refusing ws"
                    );
                    return Err(ConnectStreamError::InternalError(format!(
                        "promote_mock: failed to persist promoted token: {err}"
                    )));
                }
                let mut bots = self.bots.write().await;
                if let Some(bot) = bots.get_mut(&bot_id) {
                    bot.ws_connection = Some(BotConnection {
                        session_token: session_token.clone(),
                        connected_at: Instant::now(),
                    });
                    bot.session_token = Some(session_token.clone());
                    bot.last_heartbeat = Instant::now();
                } else {
                    // A reconnection restores the matching durable
                    // registration instead of publishing default
                    // capabilities (and their default visibility).
                    let capabilities = self
                        .load_capabilities_from_disk(&bot_id)
                        .await
                        .unwrap_or_default();
                    bots.insert(
                        bot_id.clone(),
                        RegisteredBotInner {
                            bot_id: bot_id.clone(),
                            last_heartbeat: Instant::now(),
                            capabilities,
                            status: bcs_service_api::ActorStatus::Online,
                            actor_kind: bcs_service_api::ActorKind::Bot,
                            created_by: None,
                            protocol_version: 1,
                            user_visibility: UserVisibility::default(),
                            friend_ext: serde_json::Map::new(),
                            friend_check_in_strategy: FriendCheckInStrategy::default(),
                            env: Some(resolve_env()),
                            ws_connection: Some(BotConnection {
                                session_token: session_token.clone(),
                                connected_at: Instant::now(),
                            }),
                            session_token: Some(session_token.clone()),
                        },
                    );
                }
                let mut token_to_bot = self.token_to_bot.write().await;
                if let Some(prev) = previous_mock {
                    token_to_bot.remove(&prev);
                }
                token_to_bot.insert(session_token.clone(), bot_id.clone());
                info!(
                    bot_id = %bot_id,
                    branch = "promote_mock",
                    previous_token_kind = "mock",
                    token_preview = %token_preview(&session_token),
                    "register_streaming_connection: promote_mock"
                );
                Ok(session_token)
            }
            (true, false, true) => {
                warn!(
                    request_id = %bcs_observability::CurrentRequestId,
                    bot_id = %bot_id,
                    branch = "already_connected",
                    "connect_or_promote_streaming: real-token bot already connected"
                );
                Err(ConnectStreamError::AlreadyConnected(bot_id))
            }
            (true, false, false) => {
                warn!(
                    request_id = %bcs_observability::CurrentRequestId,
                    bot_id = %bot_id,
                    branch = "already_registered",
                    "connect_or_promote_streaming: refusing empty/stale-token claim of real-token bot"
                );
                Err(ConnectStreamError::AlreadyRegistered(bot_id))
            }
        }
    }

    pub(super) async fn register_streaming_connection_impl(&self, bot_id: String) -> Result<String, ()> {
        let mut bots = self.bots.write().await;

        // Check if bot is already connected
        if let Some(bot) = bots.get(&bot_id) {
            if bot.ws_connection.is_some() {
                warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, "Bot already has an active streaming connection");
                return Err(());
            }
        }

        // Generate session token
        let session_token = uuid::Uuid::new_v4().to_string();

        // Either create new bot entry or update existing one
        if let Some(bot) = bots.get_mut(&bot_id) {
            bot.ws_connection = Some(BotConnection {
                session_token: session_token.clone(),
                connected_at: Instant::now(),
            });
            bot.session_token = Some(session_token.clone());
            bot.last_heartbeat = Instant::now();
        } else {
            // Create new bot entry, restoring the matching durable
            // registration when one exists (the entry is still updated with
            // capabilities on onboard).
            let capabilities = self
                .load_capabilities_from_disk(&bot_id)
                .await
                .unwrap_or_default();
            bots.insert(
                bot_id.clone(),
                RegisteredBotInner {
                    bot_id: bot_id.clone(),
                    last_heartbeat: Instant::now(),
                    capabilities,
                    ws_connection: Some(BotConnection {
                        session_token: session_token.clone(),
                        connected_at: Instant::now(),
                    }),
                    session_token: Some(session_token.clone()),
                    env: Some(resolve_env()),
                    status: bcs_service_api::ActorStatus::Online,
                    actor_kind: bcs_service_api::ActorKind::Bot,
                    created_by: None,
                    protocol_version: 1,
                    user_visibility: UserVisibility::default(),
                    friend_ext: serde_json::Map::new(),
                    friend_check_in_strategy: FriendCheckInStrategy::default(),
                },
            );
        }

        // Store token mapping
        let mut token_to_bot = self.token_to_bot.write().await;
        token_to_bot.insert(session_token.clone(), bot_id.clone());

        info!(bot_id = %bot_id, token = %session_token, "Bot streaming connection registered");

        Ok(session_token)
    }

    pub(super) async fn reconnect_streaming_impl(&self, existing_token: String) -> Result<(String, String), ()> {
        // Check if token is valid and get bot_id
        let bot_id = {
            let token_to_bot = self.token_to_bot.read().await;
            match token_to_bot.get(&existing_token) {
                Some(id) => id.clone(),
                None => {
                    warn!(request_id = %bcs_observability::CurrentRequestId, token = %existing_token, "Unknown token for reconnection");
                    return Err(());
                }
            }
        };

        let mut bots = self.bots.write().await;

        // A same-token reconnect recovers a STALE streaming slot instead of
        // failing: once the occupying connection's heartbeat has expired
        // (BOT_EXPIRY), that transport can no longer prove liveness — refusing
        // the very Bot the token resolves to would wedge it offline until the
        // half-open or revoked socket happened to notice it is dead. A LIVE
        // connection (fresh heartbeat) is never displaced: duplicate
        // same-token connects keep failing `already_connected`, and the
        // displaced stale socket's late cleanup is ownership-guarded at the
        // WS layer (see bcs-ws `BotConnectionRegistry::disconnect_owned`), so
        // it cannot delete this newer connection either.
        if let Some(bot) = bots.get(&bot_id) {
            if let Some(previous) = &bot.ws_connection {
                if bot.last_heartbeat.elapsed() <= crate::BOT_EXPIRY {
                    warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, "Bot already has an active live connection");
                    return Err(());
                }
                warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, connected_at_ms = previous.connected_at.elapsed().as_millis() as u64, "Same-token reconnect recovers the stale streaming slot of a dead connection");
            }
        }

        // Update or create bot entry with connection
        if let Some(bot) = bots.get_mut(&bot_id) {
            bot.ws_connection = Some(BotConnection {
                session_token: existing_token.clone(),
                connected_at: Instant::now(),
            });
            bot.last_heartbeat = Instant::now();
        } else {
            // Bot not in memory: restore the durable registration instead of
            // creating default capabilities that would hide its visibility.
            let capabilities = self
                .load_capabilities_from_disk(&bot_id)
                .await
                .unwrap_or_default();
            bots.insert(
                bot_id.clone(),
                RegisteredBotInner {
                    bot_id: bot_id.clone(),
                    last_heartbeat: Instant::now(),
                    capabilities,
                    ws_connection: Some(BotConnection {
                        session_token: existing_token.clone(),
                        connected_at: Instant::now(),
                    }),
                    session_token: Some(existing_token.clone()),
                    env: Some(resolve_env()),
                    status: bcs_service_api::ActorStatus::Online,
                    actor_kind: bcs_service_api::ActorKind::Bot,
                    created_by: None,
                    protocol_version: 1,
                    user_visibility: UserVisibility::default(),
                    friend_ext: serde_json::Map::new(),
                    friend_check_in_strategy: FriendCheckInStrategy::default(),
                },
            );
        }

        info!(bot_id = %bot_id, token = %existing_token, "Bot streaming connection re-established");

        Ok((bot_id, existing_token))
    }

    pub(super) async fn disconnect_streaming_impl(&self, bot_id: &str) {
        let mut bots = self.bots.write().await;

        if let Some(bot) = bots.get_mut(bot_id) {
            if let Some(conn) = bot.ws_connection.take() {
                // DO NOT remove token_to_bot mapping - token should persist for reconnection
                info!(
                    bot_id = %bot_id,
                    token = %conn.session_token,
                    duration_ms = conn.connected_at.elapsed().as_millis() as u64,
                    "Bot streaming connection removed (token preserved for reconnection)"
                );
            }
        } else {
            debug!(bot_id = %bot_id, "Bot not found for disconnect");
        }
    }

    pub(super) async fn is_connected_impl(&self, bot_id: &str) -> bool {
        let bots = self.bots.read().await;
        bots.get(bot_id)
            .map(|b| b.ws_connection.is_some())
            .unwrap_or(false)
    }

    pub(super) async fn send_frame_impl(&self, bot_id: &str, _frame: String) -> Result<(), ()> {
        warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, "Bot frame delivery is owned by the ws adapter");
        Err(())
    }

    pub(super) async fn list_connected_impl(&self) -> Vec<String> {
        let bots = self.bots.read().await;
        bots.iter()
            .filter(|(_, b)| b.ws_connection.is_some())
            .map(|(id, _)| id.clone())
            .collect()
    }

    pub(super) async fn store_token_mapping_impl(&self, token: String, bot_id: String) {
        let mut token_to_bot = self.token_to_bot.write().await;
        token_to_bot.insert(token.clone(), bot_id.clone());
        debug!(bot_id = %bot_id, token = %token, "Token mapping stored");
    }

    pub(super) async fn get_protocol_version_impl(&self, bot_id: &str) -> u32 {
        let bots = self.bots.read().await;
        bots.get(bot_id).map(|b| b.protocol_version).unwrap_or(1)
    }

    pub(super) async fn set_protocol_version_impl(&self, bot_id: &str, version: u32) {
        let mut bots = self.bots.write().await;
        if let Some(bot) = bots.get_mut(bot_id) {
            bot.protocol_version = version;
        }
    }

    pub(super) async fn register_http_connection_impl(&self, bot_id: String, token: String) -> String {
        // Create a minimal bot entry if it doesn't exist
        {
            let mut bots = self.bots.write().await;
            if !bots.contains_key(&bot_id) {
                bots.insert(
                    bot_id.clone(),
                    RegisteredBotInner {
                        bot_id: bot_id.clone(),
                        last_heartbeat: Instant::now(),
                        capabilities: BotCapabilities::default(),
                        ws_connection: None,
                        session_token: Some(token.clone()),
                        env: Some(resolve_env()),
                        status: bcs_service_api::ActorStatus::Online,
                        actor_kind: bcs_service_api::ActorKind::Bot,
                        created_by: None,
                        protocol_version: 1,
                        user_visibility: UserVisibility::default(),
                        friend_ext: serde_json::Map::new(),
                        friend_check_in_strategy: FriendCheckInStrategy::default(),
                    },
                );
                info!(bot_id = %bot_id, "Created minimal bot entry for HTTP connection");
            }
        }
        // Store token mapping
        self.store_token_mapping(token.clone(), bot_id.clone())
            .await;
        token
    }

    pub(super) async fn send_request_impl(
        &self,
        bot_id: &str,
        method: &str,
        params: serde_json::Value,
        timeout_ms: u64,
    ) -> Result<serde_json::Value, String> {
        let request_id = uuid::Uuid::new_v4().to_string();
        let frame = serde_json::json!({
            "type": "req",
            "id": request_id,
            "method": method,
            "params": params,
        });
        let frame_str = serde_json::to_string(&frame).map_err(|e| e.to_string())?;

        let (tx, rx) = oneshot::channel::<serde_json::Value>();
        {
            let mut pending = self.pending_requests.write().await;
            pending.insert(request_id.clone(), tx);
        }

        if self.send_frame(bot_id, frame_str).await.is_err() {
            let mut pending = self.pending_requests.write().await;
            pending.remove(&request_id);
            return Err(format!("Bot '{}' not connected", bot_id));
        }

        match tokio::time::timeout(Duration::from_millis(timeout_ms), rx).await {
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

    pub(super) async fn resolve_pending_request_impl(&self, request_id: &str, response: serde_json::Value) {
        let mut pending = self.pending_requests.write().await;
        if let Some(tx) = pending.remove(request_id) {
            let _ = tx.send(response);
        }
    }
}
