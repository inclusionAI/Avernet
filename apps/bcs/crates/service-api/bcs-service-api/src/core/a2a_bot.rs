use async_trait::async_trait;
use super::prepared_agent_save::{CardWrite, PreparedAgentSave};
use crate::ServiceResult;
use crate::bot_provider::BotProviderRecord;
use crate::port::repo::a2a_bot::A2aBotRecord;

/// Transport-independent Provider-admin registration result. Credentials are
/// returned only after the ownership/Card composite commits.
pub struct A2aProviderRegistrationResult {
    pub binding: crate::ProviderBotBinding,
    pub bot_runtime_token: String,
    pub capabilities: crate::BotCapabilities,
    pub identity: crate::types::provider_identity::ProviderBotIdentity,
    pub auth_mode: crate::ProviderAuthMode,
}

#[async_trait]
pub trait A2aProviderRegistrationCoreService: Send + Sync {
    /// Split registration at the final validation boundary for optional admission.
    async fn prepare_registration(
        &self, _provider_id: &str, _admin_token: &str, _params: crate::RegisterProviderBotParams,
        _card: crate::types::a2a_bot::A2aRegistrationCard,
    ) -> ServiceResult<PreparedAgentSave<'_, A2aProviderRegistrationResult>> {
        Err(crate::ServiceError::InternalError("registration preparation unavailable".into()))
    }
    async fn register(
        &self, provider_id: &str, admin_token: &str, params: crate::RegisterProviderBotParams,
        card: crate::types::a2a_bot::A2aRegistrationCard,
    ) -> ServiceResult<A2aProviderRegistrationResult>;
}

#[async_trait]
pub trait A2aBotCoreService: Send + Sync {
    /// Regenerate a Provider-owned live Bot's document from a protected profile
    /// snapshot. No old Card parsing, mode changes or profile projection writes.
    async fn generate_card(&self, _provider_id: &str, _bot_uuid: &str,
        _template: &crate::types::generated_agent_card::AgentCardTemplate) -> ServiceResult<()> {
        Err(crate::ServiceError::InternalError("AgentCard generation unavailable".into()))
    }
    async fn cards_for_bots(&self, bot_uuids: &[String]) -> ServiceResult<std::collections::BTreeMap<String, serde_json::Value>>;
    async fn discovery_cards(&self, bot_uuids: &[String], query: Option<&str>, skills: &[String])
        -> ServiceResult<std::collections::BTreeMap<String, Option<serde_json::Value>>>;
    async fn provider_binding(&self, provider_id: &str, bot_uuid: &str) -> ServiceResult<BotProviderRecord>;
    async fn get_card(&self, bot_uuid: &str) -> ServiceResult<Option<A2aBotRecord>>;
    async fn get_by_name(&self, provider_id:&str, name:&str)->ServiceResult<Option<A2aBotRecord>>;
    /// Exact, case-sensitive source extension agentId in one Provider; never a global lookup.
    async fn get_by_provider_ref(&self, provider_id:&str, provider_bot_ref:&str)->ServiceResult<Option<A2aBotRecord>>;
    async fn refreshable_cards(&self, after_bot_uuid: Option<&str>, limit:u32) -> ServiceResult<Vec<A2aBotRecord>>;
    async fn replace_card(&self, record: A2aBotRecord) -> ServiceResult<A2aBotRecord>;
    /// Reprojects an unchanged Card during refresh without incrementing revision.
    async fn synchronize_card_projection(&self, record: &A2aBotRecord) -> ServiceResult<()>;
    /// Normalize and recheck the binding, leaving the original CAS fence to commit.
    async fn prepare_card_write(
        &self, _record: A2aBotRecord, _expected: u64, _write: CardWrite,
    ) -> ServiceResult<PreparedAgentSave<'_, A2aBotRecord>> {
        Err(crate::ServiceError::InternalError("card preparation unavailable".into()))
    }
    /// Validates immutable affiliation and atomically commits the Card and management metadata.
    /// Concrete implementations may update the visibility projection when requested;
    /// this default fallback rejects explicit visibility changes.
    async fn commit_card_with_metadata(&self,record:A2aBotRecord,expected:u64,visibility:Option<crate::types::a2a_bot::A2aRegistrationVisibility>)->ServiceResult<A2aBotRecord> {
        if visibility.is_some() { return Err(crate::ServiceError::InternalError("visibility update unavailable".into())); }
        self.commit_card(record,expected).await
    }
    async fn commit_card(&self, record: A2aBotRecord, expected_revision: u64) -> ServiceResult<A2aBotRecord>;
    /// The Card exactly as a commit point would store it: BCS's own configured
    /// interfaces stripped and re-prepended. Without a policy it is unchanged.
    fn normalize_card(&self, _bot_uuid: &str, card: &serde_json::Value) -> ServiceResult<serde_json::Value> {
        Ok(card.clone())
    }
    /// Keyset page of every stored A2A Card, at most 100.
    async fn card_page(&self, _after_bot_uuid: Option<&str>, _limit: u32)
        -> ServiceResult<Vec<crate::port::repo::a2a_bot::A2aCardPageEntry>> {
        Err(crate::ServiceError::InternalError("A2A Card paging unavailable".into()))
    }
    /// Rewrite one stored Card when normalizing changes it, fenced by its revision.
    async fn reconcile_bcs_interfaces(&self, _record: &A2aBotRecord)
        -> ServiceResult<crate::types::a2a_bot::BcsInterfaceReconcileOutcome> {
        Err(crate::ServiceError::InternalError("BCS interface reconcile unavailable".into()))
    }
}
