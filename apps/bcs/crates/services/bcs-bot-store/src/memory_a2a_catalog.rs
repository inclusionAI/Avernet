//! Read-only Fuse catalog projection over the shared in-memory Bot repository.
//! The complete Card lives in the persisted profile, not in BotCapabilities.
use std::sync::Arc;

use async_trait::async_trait;
use bcs_service_api::port::repo::a2a_bot::{A2aCatalogRepoPort, CatalogCardSnapshot};
use bcs_service_api::{BotControlPlaneRepoPort, ServiceError, ServiceResult};

use super::MemoryBotRepo;

pub struct MemoryA2aCatalogRepo {
    bots: Arc<MemoryBotRepo>,
    env: String,
}

impl MemoryA2aCatalogRepo {
    pub fn new(bots: Arc<MemoryBotRepo>, env: String) -> Self {
        Self { bots, env }
    }
}

#[async_trait]
impl A2aCatalogRepoPort for MemoryA2aCatalogRepo {
    async fn catalog_snapshot(&self, bot_uuid: &str) -> ServiceResult<Option<CatalogCardSnapshot>> {
        if self
            .bots
            .get_control_plane(bot_uuid, &self.env)
            .await?
            .is_none()
        {
            return Ok(None);
        }
        // Plain ephemeral registry Bots do not persist a profile; they still
        // publish the basic catalog projection. A malformed existing file is
        // an error, never treated as a missing Card.
        let Some(stored) = self.bots.read_stored_profile(bot_uuid).await? else {
            return Ok(Some(CatalogCardSnapshot {
                agent_card: None,
                catalog_labels: Default::default(),
            }));
        };
        if stored.record.registration_env.as_deref() != Some(self.env.as_str()) {
            return Err(ServiceError::InternalError(
                "Bot catalog profile environment mismatch".into(),
            ));
        }
        if stored
            .agent_card
            .as_ref()
            .is_some_and(|card| !card.is_object())
        {
            return Err(ServiceError::InternalError(
                "stored AgentCard must be an object".into(),
            ));
        }
        Ok(Some(CatalogCardSnapshot {
            agent_card: stored.agent_card,
            catalog_labels: Default::default(),
        }))
    }
}
