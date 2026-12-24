use std::sync::Arc;
use async_trait::async_trait;
use bcs_service_api::core::prepared_agent_save::{CardWrite, PreparedAgentSave};
use bcs_service_api::{ServiceError, ServiceResult};
use bcs_service_api::bot_provider::{BotConnectionMode, BotProviderRecord};
use bcs_service_api::core::a2a_bot::A2aBotCoreService;
use bcs_service_api::port::repo::{a2a_bot::{A2aBotRecord, A2aBotRepoPort}, bot_provider::BotProviderRepoPort};
use bcs_service_api::types::a2a_bot::{BcsInterfaceReconcileOutcome, a2a_card_bcs_interfaces::BcsInterfacePolicy};

pub struct A2aBotCore {
    cards: Arc<dyn A2aBotRepoPort>,
    bots: Arc<dyn BotProviderRepoPort>,
    catalog_changes: Option<Arc<dyn bcs_service_api::port::CatalogChangePort>>,
    bcs_interfaces: Arc<BcsInterfacePolicy>,
}

impl A2aBotCore {
    pub fn new(cards: Arc<dyn A2aBotRepoPort>, bots: Arc<dyn BotProviderRepoPort>) -> Self {
        Self { cards, bots, catalog_changes: None, bcs_interfaces: Arc::new(BcsInterfacePolicy::disabled()) }
    }
    pub fn with_catalog_changes(mut self, port: Option<Arc<dyn bcs_service_api::port::CatalogChangePort>>) -> Self {
        self.catalog_changes = port;
        self
    }
    /// Apply BCS's own interfaces at every commit point (one shared policy per process).
    pub fn with_bcs_interfaces(mut self, policy: Arc<BcsInterfacePolicy>) -> Self {
        self.bcs_interfaces = policy;
        self
    }
    fn normalized(&self, mut record: A2aBotRecord) -> ServiceResult<A2aBotRecord> {
        record.agent_card = self.bcs_interfaces.normalize(&record.bot_uuid, &record.agent_card)?;
        Ok(record)
    }

    fn notify_card_change(&self, record: &A2aBotRecord, mutation: &'static str) {
        if let Some(port) = &self.catalog_changes {
            super::a2a_provider_registration::log_catalog_change(
                mutation, &record.bot_uuid, &record.provider_id, &record.provider_bot_ref, record.revision,
            );
            port.agent_changed(&record.bot_uuid);
        }
    }
}

#[async_trait]
impl A2aBotCoreService for A2aBotCore {
    async fn generate_card(&self, provider_id: &str, bot_uuid: &str,
        template: &bcs_service_api::types::generated_agent_card::AgentCardTemplate) -> ServiceResult<()> {
        use bcs_service_api::types::generated_agent_card::summary_from_bot_info;
        let source = self.cards.generated_card_source(provider_id, bot_uuid).await?
            .ok_or_else(|| ServiceError::BotNotFound(bot_uuid.into()))?;
        let summary = summary_from_bot_info(source.bot_info.as_deref())?;
        let card = template.build(&source.bot_uuid, &source.name, summary.as_deref())?;
        let card = self.bcs_interfaces.normalize(&source.bot_uuid, &card)?;
        bcs_service_api::types::a2a_bot::a2a_management::validate_management_card(&card)?;
        if !self.cards.write_generated_card(&source, &card).await? {
            return Err(ServiceError::Conflict("AgentCard generation target changed".into()));
        }
        if let Some(port) = &self.catalog_changes {
            port.agent_changed(&source.bot_uuid);
        }
        Ok(())
    }
    async fn discovery_cards(&self, bot_uuids: &[String], query: Option<&str>, skills: &[String])
        -> ServiceResult<std::collections::BTreeMap<String, Option<serde_json::Value>>> {
        let mut cards = std::collections::BTreeMap::new();
        for chunk in bot_uuids.chunks(256) { cards.extend(self.cards.discovery_cards(chunk, query, skills).await?); }
        Ok(cards)
    }
    async fn cards_for_bots(&self, bot_uuids: &[String]) -> ServiceResult<std::collections::BTreeMap<String, serde_json::Value>> {
        let mut cards = std::collections::BTreeMap::new();
        for chunk in bot_uuids.chunks(256) { cards.extend(self.cards.cards_for_bots(chunk).await?); }
        Ok(cards)
    }
    async fn provider_binding(&self, provider_id: &str, bot_uuid: &str) -> ServiceResult<BotProviderRecord> {
        let binding = self.bots.get_provider_bot(bot_uuid).await?
            .ok_or_else(|| ServiceError::Forbidden("A2A Bot binding unavailable".into()))?;
        if binding.provider_id != provider_id || binding.is_deleted
            || binding.connection_mode != BotConnectionMode::Gateway {
            return Err(ServiceError::Forbidden("A2A Bot binding unavailable".into()));
        }
        Ok(binding)
    }

    async fn get_card(&self, bot_uuid: &str) -> ServiceResult<Option<A2aBotRecord>> {
        self.cards.get(bot_uuid).await
    }

    async fn get_by_name(&self,provider_id:&str,name:&str)->ServiceResult<Option<A2aBotRecord>> {self.cards.get_by_name(provider_id,name).await}

    async fn get_by_provider_ref(&self,provider_id:&str,provider_bot_ref:&str)->ServiceResult<Option<A2aBotRecord>> {
        self.cards.get_by_provider_ref(provider_id,provider_bot_ref).await
    }

    async fn refreshable_cards(&self, after:Option<&str>, limit:u32)->ServiceResult<Vec<A2aBotRecord>> {
        self.cards.refreshable(after,limit).await
    }

    async fn replace_card(&self, record:A2aBotRecord)->ServiceResult<A2aBotRecord> {
        let record=self.normalized(record)?;
        let binding=self.provider_binding(&record.provider_id,&record.bot_uuid).await?;
        if binding.provider_bot_ref!=record.provider_bot_ref {return Err(ServiceError::Conflict("A2A Bot binding changed".into()));}
        let saved = self.cards.replace(&record).await?;
        self.notify_card_change(&saved, "replace_card");
        Ok(saved)
    }

    async fn synchronize_card_projection(&self,record:&A2aBotRecord)->ServiceResult<()> {
        let binding=self.provider_binding(&record.provider_id,&record.bot_uuid).await?;
        if binding.provider_bot_ref!=record.provider_bot_ref {return Err(ServiceError::Conflict("A2A Bot binding changed".into()));}
        self.cards.synchronize_card_projection(record).await?;
        self.notify_card_change(record, "synchronize_card_projection");
        Ok(())
    }

    async fn commit_card_with_metadata(&self,record:A2aBotRecord,expected:u64,visibility:Option<bcs_service_api::types::a2a_bot::A2aRegistrationVisibility>)->ServiceResult<A2aBotRecord> {
        self.prepare_card_write(record, expected, CardWrite::Metadata(visibility)).await?.commit().await
    }
    async fn commit_card(&self, record: A2aBotRecord, expected_revision: u64) -> ServiceResult<A2aBotRecord> {
        self.prepare_card_write(record, expected_revision, CardWrite::Refresh).await?.commit().await
    }
    async fn prepare_card_write(&self, record: A2aBotRecord, expected: u64, write: CardWrite)
        -> ServiceResult<PreparedAgentSave<'_, A2aBotRecord>> {
        let record = self.normalized(record)?;
        let binding = self.provider_binding(&record.provider_id, &record.bot_uuid).await?;
        if binding.provider_bot_ref != record.provider_bot_ref {
            return Err(ServiceError::Conflict("A2A Bot binding changed".into()));
        }
        Ok(PreparedAgentSave::new(record, move |record| async move {
            let (saved, mutation) = match write {
                CardWrite::Metadata(visibility) => (
                    self.cards.compare_and_set_with_visibility(&record, expected, visibility).await?,
                    "commit_card_with_metadata",
                ),
                CardWrite::Refresh => (self.cards.compare_and_set(&record, expected).await?, "commit_card"),
            };
            if !saved {
                return Err(ServiceError::Conflict("A2A Card configuration changed".into()));
            }
            self.notify_card_change(&record, mutation);
            Ok(record)
        }))
    }

    fn normalize_card(&self, bot_uuid: &str, card: &serde_json::Value) -> ServiceResult<serde_json::Value> {
        Ok(self.bcs_interfaces.normalize(bot_uuid, card)?)
    }

    async fn card_page(&self, after: Option<&str>, limit: u32)
        -> ServiceResult<Vec<bcs_service_api::port::repo::a2a_bot::A2aCardPageEntry>> {
        self.cards.cards_page(after, limit.clamp(1, 100)).await
    }

    async fn reconcile_bcs_interfaces(&self, record: &A2aBotRecord) -> ServiceResult<BcsInterfaceReconcileOutcome> {
        let card = match self.bcs_interfaces.normalize(&record.bot_uuid, &record.agent_card) {
            Ok(card) => card,
            Err(error) => return Ok(BcsInterfaceReconcileOutcome::Failed(error.reason.into())),
        };
        if card == record.agent_card { return Ok(BcsInterfaceReconcileOutcome::Unchanged); }
        let Some(revision) = record.revision.checked_add(1) else {
            return Ok(BcsInterfaceReconcileOutcome::Failed("REVISION_EXHAUSTED".into()));
        };
        let next = A2aBotRecord { agent_card: card, revision, ..record.clone() };
        // Only the Card document and revision are written: the page snapshot's
        // visibility, status and labels may already be stale. The binding and
        // revision fence share the one UPDATE; a miss is a conflict.
        if !self.cards.rewrite_card_document(&next, record.revision).await? {
            return Ok(BcsInterfaceReconcileOutcome::Conflict);
        }
        self.notify_card_change(&next, "reconcile_bcs_interfaces");
        Ok(BcsInterfaceReconcileOutcome::Rewritten)
    }
}
