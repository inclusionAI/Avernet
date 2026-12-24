//! Atomic A2A admission under the Provider's own management principal.
use std::sync::Arc;
use async_trait::async_trait;
use bcs_service_api::core::prepared_agent_save::PreparedAgentSave;
use bcs_service_api::{BotCapabilities, ProviderBotBinding, ProviderCoreService,
    ProviderBotConnectionMode, RegisterProviderBotParams, ServiceError, ServiceResult};
use bcs_service_api::bot_provider::BotProviderRecord;
use bcs_service_api::core::a2a_bot::{A2aProviderRegistrationCoreService, A2aProviderRegistrationResult};
use bcs_service_api::port::repo::a2a_bot::A2aBotRecord;
use bcs_service_api::port::repo::bot_provider::BotProviderRepoPort;
use bcs_service_api::types::a2a_bot::{A2aRegistrationCard, a2a_card_bcs_interfaces::BcsInterfacePolicy};
use bcs_service_api::types::bot_authority::{AuthorityActor, AuthorityMutation, OwnershipInitialization};
use super::{ids::{new_bot_uuid, new_session_token}, provider_core::parse_downlink_config};

pub struct A2aProviderRegistrationCore {
    providers: Arc<dyn ProviderCoreService>,
    bots: Arc<dyn BotProviderRepoPort>,
    catalog_changes: Option<Arc<dyn bcs_service_api::port::CatalogChangePort>>,
    bcs_interfaces: Arc<BcsInterfacePolicy>,
}

impl A2aProviderRegistrationCore {
    pub fn new(providers: Arc<dyn ProviderCoreService>, bots: Arc<dyn BotProviderRepoPort>) -> Self {
        Self { providers, bots, catalog_changes: None, bcs_interfaces: Arc::new(BcsInterfacePolicy::disabled()) }
    }
    pub fn with_catalog_changes(mut self, port: Option<Arc<dyn bcs_service_api::port::CatalogChangePort>>) -> Self {
        self.catalog_changes = port;
        self
    }
    /// The same policy instance as `A2aBotCore::with_bcs_interfaces`.
    pub fn with_bcs_interfaces(mut self, policy: Arc<BcsInterfacePolicy>) -> Self {
        self.bcs_interfaces = policy;
        self
    }
}

// Deliberately log only identifiers already available at the commit boundary.
// The identity-only queue does not propagate these fields into detached work.
pub(super) fn log_catalog_change(mutation: &'static str, bot: &str, provider: &str, reference: &str, revision: u64) {
    let bounded = |value: &str| value.chars().filter(|c| !c.is_control()).take(256).collect::<String>();
    tracing::info!(target: "bcs_observation", event = "agent_card.catalog_change_requested",
        mutation, bot_id = %bounded(bot), provider_id = %bounded(provider),
        provider_bot_ref = %bounded(reference), revision,
        request_id = %bcs_observability::CurrentRequestId,
        "AgentCard committed; requesting catalog synchronization");
}

fn invalid(message: &str) -> ServiceError {
    ServiceError::InvalidOperation { message: message.into(), request_id: None }
}

fn identity_conflict() -> ServiceError {
    ServiceError::A2aManagement(
        bcs_service_api::types::a2a_bot::a2a_management::ManagementError::new(
            bcs_service_api::types::a2a_bot::a2a_management::ManagementCode::AgentIdentityConflict,
            "agent_id", "IDENTITY_CONFLICT"),)
}

/// Resolve the persisted dedicated `bcs_bots.agent_code` without degrading a
/// trusted Authenticate-as-Agent/subbot derivation. A declared string wins only
/// when it exactly matches the trusted value or when no independent value exists.
fn resolve_agent_code(
    trusted: &bcs_service_api::types::provider_identity::ProviderBotIdentity,
    declaration: &bcs_service_api::types::a2a_bot::A2aAgentIdentity,
) -> ServiceResult<Option<String>> {
    match declaration {
        bcs_service_api::types::a2a_bot::A2aAgentIdentity::Omitted
        | bcs_service_api::types::a2a_bot::A2aAgentIdentity::Null => Ok(trusted.agent_code.clone()),
        bcs_service_api::types::a2a_bot::A2aAgentIdentity::Text(value) => {
            if trusted.agent_code.as_deref().is_none_or(|current| current == value.as_str()) {
                Ok(Some(value.clone()))
            } else {
                Err(identity_conflict())
            }
        }
    }
}

#[async_trait]
impl A2aProviderRegistrationCoreService for A2aProviderRegistrationCore {
    async fn register(&self, provider_id: &str, admin_token: &str, params: RegisterProviderBotParams,
        card: A2aRegistrationCard) -> ServiceResult<A2aProviderRegistrationResult> {
        self.prepare_registration(provider_id, admin_token, params, card).await?.commit().await
    }

    async fn prepare_registration(&self, provider_id: &str, admin_token: &str, params: RegisterProviderBotParams,
        card: A2aRegistrationCard) -> ServiceResult<PreparedAgentSave<'_, A2aProviderRegistrationResult>> {
        // Repeat credential/enabled checks after the outbound Card fetch.
        let provider = self.providers.get_provider(provider_id, admin_token).await?;
        if provider.disabled { return Err(ServiceError::Forbidden("provider_disabled".into())); }
        let downlink = parse_downlink_config(&provider.config)?;
        if !downlink.enabled {return Err(invalid("A2A requires enabled Provider downlink"));}
        self.providers.a2a_authentication(provider_id,&card.agent_card).await?;
        if params.bot_name!=bcs_service_api::types::a2a_names::card_bot_name(&card.agent_card).map_err(invalid)? {return Err(invalid("Bot name must match AgentCard.name"));}
        let (owner, initial_managers) = bcs_service_api::types::bot_authority::normalize_provider_owners(&params.owners)?;
        if params.connection_mode != ProviderBotConnectionMode::Gateway || params.webhook_url.is_some()
            || !(2..=64).contains(&params.bot_name.chars().count()) || params.bot_name != params.bot_name.trim()
            || card.interface.protocol_version != "1.0" || !card.agent_card.is_object()
            || card.registered_at_ms < 0 {
            return Err(invalid("invalid A2A Provider registration"));
        }
        let identity = bcs_service_api::types::provider_identity::normalize(downlink.auth_mode, &params.provider_bot_ref)
            .map_err(invalid)?;
        let reference = &identity.provider_bot_ref;
        if reference.is_empty() || reference.len() > 256 || !reference.bytes().all(|c|
            c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-' | b'.' | b':')) {
            return Err(invalid("invalid provider_bot_ref"));
        }
        if self.bots.get_provider_bot_by_ref(provider_id, reference).await?.is_some() {
            return Err(ServiceError::Conflict("Provider/ref already registered; configure or refresh its Card explicitly".into()));
        }
        let bot_uuid = if downlink.auth_mode == bcs_service_api::ProviderAuthMode::AgentPassSubbots {
            new_bot_uuid()
        } else { params.bot_uuid.unwrap_or_else(new_bot_uuid) };
        let agent_code = resolve_agent_code(&identity, &card.agent_id)?;
        let capabilities = BotCapabilities { name: Some(params.bot_name), summary: params.summary,
            domains: params.domains, skills: params.skills, scopes: params.scopes,
            visibility: card.visibility.as_str().into(), agent_code: agent_code.clone(), ..Default::default() };
        let bot = BotProviderRecord { bot_uuid: bot_uuid.clone(), provider_id: provider_id.into(),
            provider_bot_ref: reference.clone(), connection_mode: ProviderBotConnectionMode::Gateway,
            webhook_url: None, is_deleted: false };
        let token = new_session_token();
        let initialization = OwnershipInitialization { initial_manager_user_ids: initial_managers,
                owner_user_id: owner.clone(), mutation: AuthorityMutation {
            mutation_id: uuid::Uuid::new_v4().to_string(), actor: AuthorityActor::Provider {provider_id:provider_id.into()},
        }};
        let agent_card = self.bcs_interfaces.normalize(&bot_uuid, &card.agent_card)?;
        let snapshot = A2aBotRecord { catalog_labels: card.catalog_labels, bot_uuid: bot_uuid.clone(), provider_id: provider_id.into(),
            provider_bot_ref: reference.clone(), agent_card_url: card.agent_card_url, agent_card,
            visibility: card.visibility, status: bcs_service_api::ActorStatus::Online,
            user_visibility: Default::default(), agent_id: agent_code, revision:1 };
        let now = u64::try_from(card.registered_at_ms).map_err(|_|invalid("invalid registration time"))?;
        let provider_id = provider_id.to_owned();
        Ok(PreparedAgentSave::new(snapshot, move |snapshot| async move {
            self.bots.create_provider_admin_a2a_bot_with_ownership(
                bot, capabilities.clone(), &owner, &token, initialization, snapshot,
            ).await?;
            if let Some(port) = &self.catalog_changes {
                log_catalog_change("register", &bot_uuid, &provider_id, &identity.provider_bot_ref, 1);
                port.agent_changed(&bot_uuid);
            }
            Ok(A2aProviderRegistrationResult { binding: ProviderBotBinding {bot_uuid, provider_id,
                provider_bot_ref:identity.provider_bot_ref.clone(), webhook_url:None, disabled:false, created_at:now, updated_at:now},
                bot_runtime_token:token, capabilities, identity, auth_mode:downlink.auth_mode })
        }))
    }
}
