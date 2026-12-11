//! Ports for `bcs-cli chat` A2A gray policy management and A2A invocation.
//!
//! Public BCS owns the rollout policy contract and `A2aChat` orchestration;
//! embedding binaries inject an implementation of [`DirectChatA2aGrayPort`]
//! backed by their A2A HTTP client without adding private SDKs to public BCS.

use std::sync::Arc;

use async_trait::async_trait;
use bcs_config_api::{CliChatA2aGrayMode, CliChatA2aGrayPolicyView};

use crate::{BotRunContextPort, ProviderEventIngestService, ServiceResult};

/// Runtime policy port governing `bcs-cli chat` A2A gray rollout.
///
/// Global `mode` comes strictly from static configuration; when `mode = "gray"`,
/// the `bot_uuid` allowlist is hot-updatable and stored in the shared cache
/// with static TOML fallback.
#[async_trait]
pub trait CliChatA2aGrayPolicyPort: Send + Sync {
    /// Current global switch (from static configuration).
    fn mode(&self) -> CliChatA2aGrayMode;

    /// Whether `target_bot_id` should attempt the A2A gray delivery path.
    async fn matches_bot(&self, target_bot_id: &str) -> bool;

    /// Read the authoritative policy view for admin inspection.
    async fn get_policy(&self) -> ServiceResult<CliChatA2aGrayPolicyView>;

    /// Replace the hot-updated gray `bot_uuid` list in the shared cache.
    async fn replace_gray_bots(
        &self,
        bot_uuids: Vec<String>,
        updated_by: String,
    ) -> ServiceResult<CliChatA2aGrayPolicyView>;

    /// Clear the shared cache override so `bot_uuids` falls back to static config.
    async fn clear_gray_bots_override(
        &self,
        cleared_by: String,
    ) -> ServiceResult<CliChatA2aGrayPolicyView>;
}

/// Prepared, validated A2A HTTP target extracted from a Bot's `AgentCard`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DirectChatA2aGrayTarget {
    /// Selected gateway HTTP(S) A2A endpoint URL (for observability / audit).
    pub selected_url: String,
    /// Selected A2A protocol binding (`JSONRPC` or `HTTP+JSON`).
    pub protocol_binding: String,
    /// Filtered `AgentCard` JSON containing ONLY the selected gateway HTTP interface(s).
    pub filtered_card_json: String,
}

/// Data-only delivery payload carried through `BotDeliveryPort::deliver_cli_chat_a2a_gray`
/// and `PreparedManagedDelivery` for both non-queued and queued `bcs-cli chat` paths.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DirectChatA2aGrayDelivery {
    pub run_id: String,
    pub session_key: String,
    pub from_bot_id: String,
    pub target_bot_id: String,
    pub message: String,
    pub timeout_ms: u64,
    pub target: DirectChatA2aGrayTarget,
}

/// Command passed to [`DirectChatA2aGrayPort::dispatch`] once permission checks,
/// run creation, and outbound interceptors have all succeeded.
pub struct DirectChatA2aGrayDispatchCommand {
    pub run_id: String,
    pub session_key: String,
    pub from_bot_id: String,
    pub target_bot_id: String,
    pub message: String,
    pub timeout_ms: u64,
    pub target: DirectChatA2aGrayTarget,
    pub event_sink: Arc<dyn ProviderEventIngestService>,
    /// Optional run-context port used to bind the A2A transport owner and
    /// seal terminal state on completion/error/cancellation.
    pub bot_run_context: Option<Arc<dyn BotRunContextPort>>,
}

/// Pluggable A2A invocation adapter for `bcs-cli chat` gray requests.
#[async_trait]
pub trait DirectChatA2aGrayPort: Send + Sync {
    /// Parse `agent_card_json`, filter to eligible gateway HTTP(S) A2A interfaces,
    /// and validate against the underlying A2A client.
    ///
    /// Returns `Err(reason)` when the card has no eligible interface (or is
    /// malformed), signaling the caller to log a warning and fall back to the
    /// legacy WebSocket / HTTP Provider path.
    fn prepare_target(&self, agent_card_json: &str) -> Result<DirectChatA2aGrayTarget, String>;

    /// Launch an asynchronous streaming A2A invocation for the prepared target.
    ///
    /// Events MUST be projected into BCS `chat.event` / `agent` payloads and
    /// delivered via `cmd.event_sink.ingest_provider_event(...)`, terminating
    /// with a `Final`, `Error`, or `Aborted` event (including synthesized error
    /// on unexpected stream EOF or timeout).
    async fn dispatch(&self, cmd: DirectChatA2aGrayDispatchCommand) -> ServiceResult<()>;

    /// Whether this invoker currently owns an in-flight run with `run_id`.
    async fn is_active(&self, _run_id: &str) -> bool {
        false
    }

    /// Best-effort cancellation for an in-flight run started by [`Self::dispatch`].
    async fn cancel(&self, run_id: &str);
}
