//! Generated Card preparation and existing Provider-registration writes.
use super::*;
use bcs_service_api::types::bot_profile::{AvatarChange, ExistingProfileUpdate, ProfileWrite};

impl ProviderCore {
    pub(super) fn generated_card(&self, bot_uuid: &str, name: &str, summary: Option<&str>) -> ServiceResult<serde_json::Value> {
        let template = self.agent_card_template.as_ref().ok_or_else(|| ServiceError::InternalError(
            "AgentCard template is not configured".into()))?;
        self.bcs_interfaces.normalize(bot_uuid, &template.build(bot_uuid, name, summary)?)
            .map_err(Into::into)
    }

    pub(super) async fn update_existing_generated_card(
        &self, provider_id: &str, bot_uuid: &str, name: &str, summary: Option<&str>,
        first_attachment: Option<BotProviderRecord>,
    ) -> ServiceResult<()> {
        let existing = self.registry.try_get(bot_uuid).await?
            .ok_or_else(|| ServiceError::BotNotFound(bot_uuid.into()))?;
        let mut capabilities = existing.capabilities;
        if !name.trim().is_empty() { capabilities.name = Some(name.to_owned()); }
        if let Some(summary) = summary { capabilities.summary = Some(summary.to_owned()); }
        let card_name = capabilities.name.as_deref().unwrap_or(bot_uuid);
        let card = self.generated_card(bot_uuid, card_name, capabilities.summary.as_deref())?;
        let metadata = self.bot_providers.as_ref().ok_or_else(|| ServiceError::InternalError(
            "generated Card Provider registration is not configured".into()))?;
        // Replays bypass the ordinary registration preflight. Exclude this Bot,
        // not its Provider peers, before committing a replacement name/Card.
        metadata.validate_provider_bot_name(provider_id, card_name, Some(bot_uuid)).await?;
        if let Some(record) = first_attachment {
            // W-before-P is an attachment, not an affiliated replay. The existing
            // port revalidates policy/membership and preserves token/authority.
            // Commit affiliation before profile publication; failures propagate.
            metadata.attach_provider_bot(record).await?;
        }
        let write = self.registry.update_profile_existing(bot_uuid, ExistingProfileUpdate {
            capabilities, avatar: AvatarChange::Keep, agent_card: Some(card),
        }).await?;
        if write == ProfileWrite::Missing { return Err(ServiceError::BotNotFound(bot_uuid.into())); }
        Ok(())
    }
}
