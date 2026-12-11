//! Application service contract for Human-only `bcs-cli chat` A2A gray administration.

use async_trait::async_trait;
use bcs_config_api::CliChatA2aGrayPolicyView;

use crate::{CallerContext, ServiceResult};

/// Application-layer facade exposed to the HTTP adapter for inspecting and
/// hot-updating the gray `bot_uuid` allowlist (global `mode` remains config-only).
/// Every authenticated Human may read. Both mutations require a staff number
/// in the deployment's `cli_chat_a2a_gray.operator_staff_nos` allowlist.
#[async_trait]
pub trait CliChatA2aGrayAdminService: Send + Sync {
    async fn get_policy(&self, caller: CallerContext) -> ServiceResult<CliChatA2aGrayPolicyView>;

    async fn replace_gray_bots(
        &self,
        caller: CallerContext,
        bot_uuids: Vec<String>,
    ) -> ServiceResult<CliChatA2aGrayPolicyView>;

    async fn clear_gray_bots_override(
        &self,
        caller: CallerContext,
    ) -> ServiceResult<CliChatA2aGrayPolicyView>;
}
