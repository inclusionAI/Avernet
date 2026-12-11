//! Ports for scene-specific A2A rollout policy and SDK invocation.
//!
//! Public BCS owns target selection, policy, and message-flow orchestration;
//! embedding binaries inject an implementation of [`DirectChatA2aGrayPort`]
//! backed by their A2A HTTP client without adding private SDKs to public BCS.

use std::sync::Arc;

use async_trait::async_trait;
use bcs_config_api::{A2aGrayScene, CliChatA2aGrayMode, CliChatA2aGrayPolicyView};

use crate::{BotRunContextPort, ProviderEventIngestService, ServiceResult};

/// Runtime policy port governing direct and group A2A rollout.
///
/// Each scene’s `mode` comes strictly from static configuration; when `mode = "gray"`,
/// the `bot_uuid` allowlist is hot-updatable and stored in the shared cache
/// with static TOML fallback.
#[async_trait]
pub trait CliChatA2aGrayPolicyPort: Send + Sync {
    fn scene_mode(&self, scene: A2aGrayScene) -> CliChatA2aGrayMode;

    /// Whether this scene should attempt A2A delivery to the recipient.
    async fn matches_scene(&self, scene: A2aGrayScene, target_bot_id: &str) -> bool;

    /// Compatibility accessors for direct chat callers.
    fn mode(&self) -> CliChatA2aGrayMode {
        self.scene_mode(A2aGrayScene::DirectA2a)
    }

    async fn matches_bot(&self, target_bot_id: &str) -> bool {
        self.matches_scene(A2aGrayScene::DirectA2a, target_bot_id).await
    }

    /// Read the authoritative policy view for admin inspection.
    async fn get_policy(&self, scene: A2aGrayScene) -> ServiceResult<CliChatA2aGrayPolicyView>;

    /// Replace the hot-updated gray `bot_uuid` list in the shared cache.
    async fn replace_gray_bots(
        &self,
        scene: A2aGrayScene,
        bot_uuids: Vec<String>,
        updated_by: String,
    ) -> ServiceResult<CliChatA2aGrayPolicyView>;

    /// Clear the shared cache override so `bot_uuids` falls back to static config.
    async fn clear_gray_bots_override(
        &self,
        scene: A2aGrayScene,
        cleared_by: String,
    ) -> ServiceResult<CliChatA2aGrayPolicyView>;
}

pub use bcs_domain::provider::DirectChatA2aGrayTarget;

/// Command passed to [`DirectChatA2aGrayPort::dispatch`] once permission checks,
/// run creation, and outbound interceptors have all succeeded.
pub struct DirectChatA2aGrayDispatchCommand {
    pub run_id: String,
    pub session_key: String,
    pub from_bot_id: String,
    pub target_bot_id: String,
    pub provider_id: String,
    pub bearer: bcs_domain::RedactedToken,
    pub test_user: Option<crate::a2a_test_user::A2aTestUserSelection>,
    /// Authoritative group from the registered Run, empty for direct chat.
    pub group_id: String,
    pub text_parts: Vec<String>,
    /// Ordered recipient tags copied from the delivery frame.
    pub to_bot_tags: Vec<String>,
    /// Frame timeout, or the SDK default when the frame omitted it.
    pub timeout_ms: Option<u64>,
    /// Absolute deadline of the registered run, an upper bound on the SDK call.
    pub deadline_ms: u64,
    pub target: DirectChatA2aGrayTarget,
    pub event_sink: Arc<dyn ProviderEventIngestService>,
    /// Optional run-context port used to bind the A2A transport owner and
    /// seal terminal state on completion/error/cancellation.
    pub bot_run_context: Option<Arc<dyn BotRunContextPort>>,
}

/// Pluggable SDK adapter for selected direct and group `chat.send` requests.
#[async_trait]
pub trait DirectChatA2aGrayPort: Send + Sync {
    /// Bounded presence queries load only projected interfaces. Actual sends validate the complete Card.
    fn supports_chat_interfaces(&self, _interfaces: &serde_json::Value) -> bool { false }

    /// Parse `agent_card_json`, filter to eligible gateway HTTP(S) A2A interfaces,
    /// and validate against the underlying A2A client.
    ///
    /// Returns `Err(reason)` when the card has no eligible interface (or is
    /// malformed), signaling the caller to log a warning and fall back to the
    /// legacy WebSocket / HTTP Provider path.
    fn prepare_target(&self, agent_card_json: &str) -> Result<DirectChatA2aGrayTarget, String>;

    /// Prepare only the configured pre-release streaming JSONRPC endpoint. The
    /// prepared Card must contain exactly that interface. Ordinary routing is ineligible.
    fn prepare_test_target(&self, _agent_card_json: &str, _configured_url: &str) -> Result<DirectChatA2aGrayTarget, String> {
        Err("scoped A2A test user unsupported".into())
    }

    /// Launch an asynchronous streaming A2A invocation for the prepared target.
    ///
    /// Events MUST be projected into BCS `chat.event` / `agent` payloads and
    /// delivered via `cmd.event_sink.ingest_provider_event(...)`, terminating
    /// with a `Final`, `Error`, or `Aborted` event (including synthesized error
    /// on unexpected stream EOF or timeout).
    async fn dispatch(&self, cmd: DirectChatA2aGrayDispatchCommand) -> ServiceResult<()>;

    /// Cancel only the matching live invocation, including after its run index expires.
    async fn cancel_scoped(&self, _run_id: &str, _scope: &crate::BotRunScope) -> bool {
        false
    }
}
