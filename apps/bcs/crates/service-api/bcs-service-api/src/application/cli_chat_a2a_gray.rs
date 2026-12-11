//! Human-only administration of direct and group A2A rollout lists.

use async_trait::async_trait;
use bcs_config_api::{A2aGrayScene, CliChatA2aGrayPolicyView};

use crate::{CallerContext, ServiceResult};

/// Application-layer facade exposed to the HTTP adapter for inspecting and
/// hot-updating the gray `bot_uuid` allowlist per scene (each `mode` remains config-only).
/// Every authenticated Human may read. Both mutations require a staff number
/// in the deployment's `cli_chat_a2a_gray.operator_staff_nos` allowlist.
#[async_trait]
pub trait CliChatA2aGrayAdminService: Send + Sync {
    async fn get_policy(
        &self,
        caller: CallerContext,
        scene: A2aGrayScene,
    ) -> ServiceResult<CliChatA2aGrayPolicyView>;

    async fn replace_gray_bots(
        &self,
        caller: CallerContext,
        scene: A2aGrayScene,
        bot_uuids: Vec<String>,
    ) -> ServiceResult<CliChatA2aGrayPolicyView>;

    async fn clear_gray_bots_override(
        &self,
        caller: CallerContext,
        scene: A2aGrayScene,
    ) -> ServiceResult<CliChatA2aGrayPolicyView>;
}
