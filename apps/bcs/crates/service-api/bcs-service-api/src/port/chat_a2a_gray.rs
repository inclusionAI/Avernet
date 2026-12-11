//! Ports for scene-specific A2A rollout policy.
//!
//! Public BCS owns target selection, policy, and message-flow orchestration;
//! the runtime invocation adapter that consumes this policy for selected
//! direct and group `chat.send` requests lands separately with the host
//! supplied A2A client binding.

use async_trait::async_trait;
use bcs_config_api::{A2aGrayScene, ChatA2aGrayMode, ChatA2aGrayPolicyView};

use crate::ServiceResult;

/// Runtime policy port governing direct and group A2A rollout.
///
/// Each scene’s `mode` comes strictly from static configuration; when `mode = "gray"`,
/// the `bot_uuid` allowlist is hot-updatable and stored in the shared cache
/// with static TOML fallback.
#[async_trait]
pub trait ChatA2aGrayPolicyPort: Send + Sync {
    fn scene_mode(&self, scene: A2aGrayScene) -> ChatA2aGrayMode;

    /// Whether this scene should attempt A2A delivery to the recipient.
    async fn matches_scene(&self, scene: A2aGrayScene, target_bot_id: &str) -> bool;

    /// Compatibility accessors for direct chat callers.
    fn mode(&self) -> ChatA2aGrayMode {
        self.scene_mode(A2aGrayScene::DirectA2a)
    }

    async fn matches_bot(&self, target_bot_id: &str) -> bool {
        self.matches_scene(A2aGrayScene::DirectA2a, target_bot_id).await
    }

    /// Read the authoritative policy view for admin inspection.
    async fn get_policy(&self, scene: A2aGrayScene) -> ServiceResult<ChatA2aGrayPolicyView>;

    /// Replace the hot-updated gray `bot_uuid` list in the shared cache.
    async fn replace_gray_bots(
        &self,
        scene: A2aGrayScene,
        bot_uuids: Vec<String>,
        updated_by: String,
    ) -> ServiceResult<ChatA2aGrayPolicyView>;

    /// Clear the shared cache override so `bot_uuids` falls back to static config.
    async fn clear_gray_bots_override(
        &self,
        scene: A2aGrayScene,
        cleared_by: String,
    ) -> ServiceResult<ChatA2aGrayPolicyView>;
}
