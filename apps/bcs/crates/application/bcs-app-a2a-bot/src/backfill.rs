//! Bounded, sequential Provider-scoped regeneration. Sleeps never hold DB locks.
use super::*;
use bcs_service_api::application::a2a_bot::{
    BackfillAgentCardItem, BackfillAgentCardsCommand, BackfillAgentCardsResult,
};
use bcs_service_api::types::a2a_bot::a2a_management::{ManagementCode as Code, ManagementError};

fn invalid_list() -> ServiceError {
    ManagementError::new(Code::InvalidRequest, "bot_ids", "INVALID_BACKFILL_BOT_IDS").into()
}

fn safe_item_code(error: &ServiceError) -> &'static str {
    match error {
        ServiceError::BotNotFound(_) | ServiceError::BotNotRegistered(_)
        | ServiceError::Forbidden(_) | ServiceError::ProviderNotFound(_) => "BOT_NOT_ACCESSIBLE",
        ServiceError::Conflict(_) => "CONCURRENT_MODIFICATION",
        ServiceError::A2aManagement(error) if error.reason == "INVALID_BOT_INFO" => "INVALID_BOT_INFO",
        ServiceError::A2aManagement(error) if error.code == Code::InvalidCard => "INVALID_CARD",
        _ => "STORAGE_ERROR",
    }
}

impl A2aBotManagement {
    pub(super) async fn backfill_templates(&self, command: BackfillAgentCardsCommand) -> ServiceResult<BackfillAgentCardsResult> {
        // Unlike registration this does not require a slug, default owner or
        // static-bearer downlink mode. The credential kind still must be admin.
        let provider = self.providers.authenticate_provider_admin(&command.provider_admin_token).await?;
        if provider.disabled {
            return Err(ManagementError::new(Code::PermissionDenied, "", "PROVIDER_DISABLED").into());
        }
        if provider.provider_id != command.provider_id {
            return Err(ManagementError::new(Code::PermissionDenied, "provider_id", "PROVIDER_MISMATCH").into());
        }
        if command.bot_ids.is_empty() || command.bot_ids.len() > 1000
            || command.bot_ids.iter().any(|id| id.is_empty() || id != id.trim() || id.chars().any(char::is_control)) {
            return Err(invalid_list());
        }
        let template = self.template.as_ref().ok_or_else(|| ServiceError::from(
            ManagementError::new(Code::ServiceUnavailable, "", "CARD_TEMPLATE_NOT_CONFIGURED")))?;
        let total = command.bot_ids.len();
        let mut result = BackfillAgentCardsResult { total, succeeded: 0, failed: 0, items: Vec::with_capacity(total) };
        for (index, bot_id) in command.bot_ids.into_iter().enumerate() {
            let code = match self.core.generate_card(&provider.provider_id, &bot_id, template).await {
                Ok(()) => { result.succeeded += 1; None }
                Err(error) => {
                    result.failed += 1;
                    let code = safe_item_code(&error);
                    // Do not log the source blob, Card, credential or raw SQL error.
                    tracing::warn!(bot_id = %bot_id, provider_id = %provider.provider_id, code, "AgentCard backfill item failed");
                    Some(code.to_owned())
                }
            };
            result.items.push(BackfillAgentCardItem { bot_id, success: code.is_none(), code });
            if (index + 1) % 10 == 0 {
                tokio::time::sleep(std::time::Duration::from_millis(500)).await;
            }
        }
        Ok(result)
    }
}
