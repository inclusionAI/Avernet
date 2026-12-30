use std::{collections::HashMap, sync::Arc};

use async_trait::async_trait;
use bcs_service_api::application::ProviderBotListItem;
use bcs_service_api::core::provider::BotWebhookChange;
use bcs_service_api::types::{ProviderBotDetail, ProviderBotLookup};
use bcs_service_api::{
    ActorKind, BotCatalogCleanupPort, BotControlPlaneCoreService, BotRegistryCoreService,
    BotTaskModesQuery,
    ChannelBindingCleanupPort,
    DeleteProviderBotChannelBindingsCommand, DeleteProviderBotChannelBindingsOutcome,
    DeleteProviderBotCommand, DeleteProviderBotOutcome,
    NoopBotCatalogCleanupPort, NoopChannelBindingCleanupPort,
    ProviderBotBinding,
    ProviderBotCoreService,
    ProviderBotRosterItem, ProviderBotTaskModesFilter, ProviderCoreService,
    ProviderManagementService, ProviderRecord, RegisterProviderBotCommand,
    RegisterProviderBotOutcome, RegisterProviderBotParams, RegisterProviderCommand,
    RegisterProviderOutcome, RelationCoreService, RetireProviderBotParams,
    ServiceError, ServiceResult,
    SyncProviderBotCallerConfigurationCommand,
    UpdateProviderBotCommand, UpdateProviderBotOutcome, UpdateProviderCommand,
};
use bcs_service_api::types::bot_profile::{AvatarChange, ProfileWrite};
use bcs_user_directory_api::UserDirectoryPlugin;

#[derive(Clone)]
enum ProviderBotRegistration { Plain, Generated }

pub struct ProviderManagement {
    provider_core: Arc<dyn ProviderCoreService>,
    provider_bot_core: Arc<dyn ProviderBotCoreService>,
    registry: Arc<dyn BotRegistryCoreService>,
    relation: Arc<dyn RelationCoreService>,
    channel_binding_cleanup: Arc<dyn ChannelBindingCleanupPort>,
    bot_catalog_cleanup: Arc<dyn BotCatalogCleanupPort>,
    user_directory: Option<Arc<dyn UserDirectoryPlugin>>,
    control_plane: Option<Arc<dyn BotControlPlaneCoreService>>,
}

impl ProviderManagement {
    pub fn new(
        provider_core: Arc<dyn ProviderCoreService>,
        provider_bot_core: Arc<dyn ProviderBotCoreService>,
        registry: Arc<dyn BotRegistryCoreService>,
        relation: Arc<dyn RelationCoreService>,
    ) -> Self {
        Self {
            provider_core,
            provider_bot_core,
            registry,
            relation,
            channel_binding_cleanup: Arc::new(NoopChannelBindingCleanupPort),
            bot_catalog_cleanup: Arc::new(NoopBotCatalogCleanupPort),
            user_directory: None,
            control_plane: None,
        }
    }

    pub fn with_channel_binding_cleanup(
        mut self,
        channel_binding_cleanup: Arc<dyn ChannelBindingCleanupPort>,
    ) -> Self {
        self.channel_binding_cleanup = channel_binding_cleanup;
        self
    }

    pub fn with_bot_catalog_cleanup(mut self, cleanup: Arc<dyn BotCatalogCleanupPort>) -> Self {
        self.bot_catalog_cleanup = cleanup;
        self
    }

    async fn has_foreign_provider_binding(
        &self,
        provider_id: &str,
        bot_id: &str,
    ) -> ServiceResult<bool> {
        Ok(self
            .provider_bot_core
            .get_provider_bot_owner_by_bot_uuid(bot_id)
            .await?
            .is_some_and(|owner_provider_id| owner_provider_id != provider_id))
    }

    async fn can_clean_extra_provider_ref_bindings(
        &self,
        provider_id: &str,
        provider_bot_ref: &str,
        allow_unbound_owner_suffixed_bot: bool,
    ) -> ServiceResult<bool> {
        if provider_bot_ref.trim().is_empty() {
            return Ok(false);
        }
        if self.has_foreign_provider_binding(provider_id, provider_bot_ref).await? {
            return Ok(false);
        }
        if allow_unbound_owner_suffixed_bot
            && bcs_service_api::core::provider::is_owner_suffixed_bot_id(provider_bot_ref)
        {
            return Ok(true);
        }
        // For non-allowlisted providers, only clean bindings stored under
        // provider_bot_ref when no distinct active bot owns that exact ID.
        Ok(self.registry.try_get(provider_bot_ref).await?.is_none())
    }

    async fn cleanup_deleted_bot_with_ref(
        &self,
        bot_uuid: &str,
        provider_id: &str,
        provider_bot_ref: &str,
        allow_unbound_owner_suffixed_bot: bool,
    ) -> ServiceResult<()> {
        self.channel_binding_cleanup
            .delete_bindings_for_bot(bot_uuid)
            .await?;
        if provider_bot_ref != bot_uuid
            && self
                .can_clean_extra_provider_ref_bindings(
                    provider_id,
                    provider_bot_ref,
                    allow_unbound_owner_suffixed_bot,
                )
                .await?
        {
            self.channel_binding_cleanup
                .delete_bindings_for_bot(provider_bot_ref)
                .await?;
        }
        self.bot_catalog_cleanup.delete_bot(bot_uuid).await
    }

    pub fn with_user_directory(mut self, user_directory: Arc<dyn UserDirectoryPlugin>) -> Self {
        self.user_directory = Some(user_directory);
        self
    }

    /// Inject control-plane reads for the task-mode roster and Provider Bot detail.
    pub fn with_control_plane(
        mut self,
        control_plane: Arc<dyn BotControlPlaneCoreService>,
    ) -> Self {
        self.control_plane = Some(control_plane);
        self
    }

    async fn ensure_owner_binding(&self, bot_uuid: &str, staff_no: &str) -> ServiceResult<()> {
        let nick_name = self.resolve_owner_nick_name(staff_no).await;
        self.registry
            .ensure_human_actor(staff_no, &nick_name)
            .await?;
        let human_id = format!("human_{}", staff_no);
        let env = bcs_config::resolve_env_str();
        self.relation
            .ensure_owner_edges(&human_id, bot_uuid, &env)
            .await
    }

    /// Authority ownership initialization for a freshly created admin Bot
    /// (spec §10.3 trusted delegation): the Provider-admin credential
    /// authenticates the identity authority, so its declared first owner and initial managers
    /// initialize the authority edges the same way the trusted register chain
    /// does — but the audit actor records `Provider { provider_id }`
    /// (the Provider credential is its own principal), never the claimed
    /// Human. The Provider-registration legacy guard already refuses
    /// re-registering an existing Bot under a divergent owner, so a
    /// divergent-owner composite conflict never reaches this call and
    /// every composite failure propagates honestly.
    async fn ensure_authority_ownership(
        &self,
        bot_uuid: &str,
        owner: &str,
        provider_id: &str,
        initial_managers: Vec<String>,
    ) -> ServiceResult<()> {
        let mutation = bcs_service_api::types::bot_authority::AuthorityMutation {
            mutation_id: uuid::Uuid::new_v4().to_string(),
            actor: bcs_service_api::types::bot_authority::AuthorityActor::Provider {
                provider_id: provider_id.to_string(),
            },
        };
        self.registry
            .initialize_provider_authority(bot_uuid, bcs_service_api::types::bot_authority::OwnershipInitialization {
                owner_user_id: owner.to_string(), initial_manager_user_ids: initial_managers, mutation,
            })
            .await?;
        Ok(())
    }

    async fn resolve_owner_nick_name(&self, staff_no: &str) -> String {
        let Some(user_directory) = self.user_directory.as_ref() else {
            return staff_no.to_string();
        };
        match user_directory.lookup_by_staff_no(staff_no).await {
            Ok(Some(profile)) => profile
                .nick_name
                .as_deref()
                .map(str::trim)
                .filter(|nick_name| !nick_name.is_empty())
                .map(str::to_string)
                .unwrap_or_else(|| staff_no.to_string()),
            Ok(None) => {
                tracing::warn!(
                    request_id = %bcs_observability::CurrentRequestId,
                    staff_no = %staff_no,
                    "user directory returned no profile; falling back to staff_no for human actor name"
                );
                staff_no.to_string()
            }
            Err(error) => {
                tracing::warn!(
                    request_id = %bcs_observability::CurrentRequestId,
                    staff_no = %staff_no,
                    error = %error,
                    "user directory lookup failed; falling back to staff_no for human actor name"
                );
                staff_no.to_string()
            }
        }
    }

    async fn reject_existing_bot_uuid_for_unbound_ref(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
        provider_bot_ref: &str,
    ) -> ServiceResult<()> {
        self.provider_core
            .get_provider(provider_id, provider_admin_token)
            .await?;
        let binding = self
            .provider_bot_core
            .get_provider_bot_binding_by_ref(provider_id, provider_bot_ref)
            .await?;
        if binding.is_some() {
            return Ok(());
        }
        if self.registry.get(provider_bot_ref).await.is_some() {
            return Err(ServiceError::Conflict(format!(
                "provider_bot_ref '{}' is already registered as bot_uuid",
                provider_bot_ref
            )));
        }
        Ok(())
    }

    async fn ensure_provider_admin_active(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<ProviderRecord> {
        let provider = self
            .provider_core
            .get_provider(provider_id, provider_admin_token)
            .await?;
        if provider.disabled {
            tracing::warn!(
                request_id = %bcs_observability::CurrentRequestId,
                provider_id = %provider.provider_id,
                "disabled provider admin access rejected"
            );
            return Err(ServiceError::Forbidden("provider_disabled".to_string()));
        }
        Ok(provider)
    }

    /// The requested environment must equal the BCS environment of this
    /// instance; trusted material is never environment-agnostic.
    fn ensure_env_matches(requested: &str) -> ServiceResult<()> {
        if requested == bcs_config::resolve_env_str() {
            Ok(())
        } else {
            Err(ServiceError::InvalidOperation {
                message: "caller configuration environment mismatch".to_string(),
                request_id: None,
            })
        }
    }
}

#[async_trait]
impl ProviderManagementService for ProviderManagement {
    async fn get_provider_by_slug(
        &self, slug: &str,
    ) -> ServiceResult<Option<bcs_service_api::ProviderBasicInfo>> {
        self.provider_core.get_provider_by_slug(slug).await
    }

    async fn resolve_provider_bot_uuid_for_caller_config(
        &self,
        provider_id: &str,
        provider_bot_ref: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<String> {
        self.ensure_provider_admin_active(provider_id, provider_admin_token)
            .await?;
        let binding = self
            .provider_bot_core
            .get_provider_bot_binding_by_ref(provider_id, provider_bot_ref)
            .await?
            .ok_or_else(|| {
                ServiceError::BotNotFound(provider_bot_ref.to_string())
            })?;
        if binding.disabled {
            return Err(ServiceError::BotNotFound(provider_bot_ref.to_string()));
        }
        Ok(binding.bot_uuid)
    }

    async fn get_provider_caller_capabilities(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<Option<bcs_service_api::port::repo::ProviderCallerCapabilities>> {
        // Authenticate first: capability bytes never flow to callers that
        // cannot prove provider admin identity against this provider.
        self.ensure_provider_admin_active(provider_id, provider_admin_token)
            .await?;
        self.provider_core.get_caller_capabilities(provider_id).await
    }

    async fn get_provider_bot_caller_configuration(
        &self,
        provider_id: &str,
        bot_id: &str,
        env: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<bcs_service_api::port::repo::BotCallerConfiguration> {
        self.ensure_provider_admin_active(provider_id, provider_admin_token)
            .await?;
        Self::ensure_env_matches(env)?;
        // Authoritative capability check before the scoped read: a broken or
        // disabled declaration rejects; an undeclared one may still read.
        self.provider_core.get_caller_capabilities(provider_id).await?;
        let core = self.control_plane.clone().ok_or_else(|| {
            ServiceError::InvalidOperation {
                message: "caller configuration management is not configured".to_string(),
                request_id: None,
            }
        })?;
        core.get_provider_caller_configuration(bot_id, env, provider_id)
            .await?
            .ok_or_else(|| ServiceError::InvalidOperation {
                message: "caller_configuration_target_out_of_scope".to_string(),
                request_id: None,
            })
    }

    async fn sync_provider_bot_caller_configuration(
        &self,
        command: SyncProviderBotCallerConfigurationCommand,
        provider_admin_token: &str,
    ) -> ServiceResult<bcs_service_api::port::repo::CallerConfigurationSync> {
        self.ensure_provider_admin_active(&command.provider_id, provider_admin_token)
            .await?;
        Self::ensure_env_matches(&command.env)?;
        // A broken or disabled provider declaration rejects the sync; an
        // undeclared provider may still persist configuration intent.
        self.provider_core
            .get_caller_capabilities(&command.provider_id)
            .await?;
        let core = self.control_plane.clone().ok_or_else(|| {
            ServiceError::InvalidOperation {
                message: "caller configuration management is not configured".to_string(),
                request_id: None,
            }
        })?;
        core.sync_provider_caller_configuration(
            &command.bot_id,
            &command.env,
            &command.provider_id,
            command.snapshot,
        )
        .await?
        .ok_or_else(|| ServiceError::InvalidOperation {
            message: "caller_configuration_target_out_of_scope".to_string(),
            request_id: None,
        })
    }

    async fn register_provider(
        &self,
        command: RegisterProviderCommand,
    ) -> ServiceResult<RegisterProviderOutcome> {
        let registered = self
            .provider_core
            .register_provider_with_a2a(
                command.name,
                command.webhook_url,
                command.auth_mode,
                command.created_by,
                command.protocol_version,
                command.coordination,
                command.slug,
                command.admin_callback_url,
                command.collaboration_scope,
                command.caller_capabilities,
                command.a2a,
            )
            .await?;
        Ok(RegisterProviderOutcome {
            provider_id: registered.provider.provider_id,
            provider_admin_token: registered.provider_admin_token,
            bcs_to_provider_token: registered.bcs_to_provider_token,
        })
    }

    async fn get_provider(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<ProviderRecord> {
        self.provider_core
            .get_provider(provider_id, provider_admin_token)
            .await
    }

    async fn get_active_provider(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<ProviderRecord> {
        self.ensure_provider_admin_active(provider_id, provider_admin_token)
            .await
    }

    async fn update_provider(
        &self,
        command: UpdateProviderCommand,
    ) -> ServiceResult<ProviderRecord> {
        self
            .provider_core
            .update_provider_with_a2a(
                &command.provider_id,
                &command.provider_admin_token,
                &command.authenticated_staff_id,
                command.name,
                command.webhook_url,
                command.protocol_version,
                command.coordination,
                command.organization_management,
                command.slug,
                command.admin_callback_url,
                command.collaboration_scope,
                command.caller_capabilities,
                command.a2a,
            )
            .await
    }

    async fn register_provider_bot(
        &self,
        mut command: RegisterProviderBotCommand,
    ) -> ServiceResult<RegisterProviderBotOutcome> {
        let provider = self.get_active_provider(&command.provider_id, &command.provider_admin_token).await?;
        let config: serde_json::Value = serde_json::from_str(&provider.config).map_err(|_| ServiceError::InternalError("invalid Provider configuration".into()))?;
        let auth_mode: bcs_service_api::ProviderAuthMode = serde_json::from_value(config.pointer("/downlink/auth_mode").cloned().unwrap_or_default()).map_err(|_| ServiceError::InternalError("invalid Provider mode".into()))?;
        let identity = bcs_service_api::types::provider_identity::normalize(auth_mode, &command.provider_bot_ref).map_err(|message| ServiceError::InvalidOperation { message: message.into(), request_id: None })?;
        if auth_mode == bcs_service_api::ProviderAuthMode::AgentPassSubbots { command.bot_uuid = None; command.reject_existing_bot_uuid = false; }
        if command.reject_existing_bot_uuid {
            self.reject_existing_bot_uuid_for_unbound_ref(
                &command.provider_id,
                &command.provider_admin_token,
                &command.provider_bot_ref,
            )
            .await?;
        }
        let (owner, initial_managers) =
            bcs_service_api::types::bot_authority::normalize_provider_owners(&command.owners)?;
        let duplicate_registration = self
            .provider_bot_core
            .get_provider_bot_binding_by_ref(&command.provider_id, &identity.provider_bot_ref)
            .await?
            .is_some_and(|binding| !binding.disabled);
        let register = if command.a2a_supported {
            ProviderBotRegistration::Generated
        } else { ProviderBotRegistration::Plain };
        let params = RegisterProviderBotParams {
                    webhook_url: command.webhook_url,
                    bot_name: command.name,
                    summary: command.summary,
                    owners: vec![owner.clone()],
                    provider_bot_ref: command.provider_bot_ref,
                    domains: command.domains,
                    skills: command.skills,
                    scopes: command.scopes,
                    bot_uuid: command.bot_uuid,
                    connection_mode: command.connection_mode,
                    initial_caller: None,
                };
        let (binding, bot_runtime_token) = match register {
            ProviderBotRegistration::Generated => self.provider_bot_core.register_provider_bot_with_generated_card(
                &command.provider_id, &command.provider_admin_token, params, initial_managers.clone()).await?,
            ProviderBotRegistration::Plain => self.provider_bot_core.register_provider_bot_with_initial_managers(
                &command.provider_id, &command.provider_admin_token, params, initial_managers.clone()).await?,
        };
        // A binding is not an authority-completion marker (Plugin Bots have no
        // Gateway binding). Only version 0 can accept the creation snapshot;
        // retries of initialized Bots preserve transfers and manager revocations.
        let complete_ownership = self.registry
            .ownership_governance_state(&binding.bot_uuid)
            .await?
            .map(|state| state.ownership_version == 0)
            .unwrap_or(true);
        // Atomic multi-user admission already committed the Human/authority
        // lifecycle, like A2A. Do not append retired creator-relation writes.
        if complete_ownership {
            self.ensure_owner_binding(&binding.bot_uuid, &owner).await?;
            self.ensure_authority_ownership(&binding.bot_uuid, &owner, &command.provider_id, initial_managers)
                .await?;
        }
        // Explicit avatar after the registration and ownership composite
        // (bot-avatar plan Task 5): the avatar applies through the same
        // existing-only write contract as every other avatar source, so a
        // fresh registration and a duplicate replay both take it. `Keep`
        // adds no write. The write riding behind the committed registration
        // is the pre-existing non-atomic boundary: a missing live row or a
        // persistence failure returns an error and leaves the already
        // registered Bot in place — no rollback, no retry, and never a
        // silent success without the requested avatar.
        if !matches!(command.avatar, AvatarChange::Keep) {
            let avatar_write = self
                .registry
                .update_avatar_existing(&binding.bot_uuid, command.avatar)
                .await?;
            if avatar_write == ProfileWrite::Missing {
                return Err(ServiceError::BotNotFound(binding.bot_uuid.clone()));
            }
        }
        let created = !duplicate_registration;
        let capabilities = if created {
            match self.registry.get(&binding.bot_uuid).await {
                Some(bot) => Some(bot.capabilities),
                None => {
                    tracing::warn!(
                        request_id = %bcs_observability::CurrentRequestId,
                        bot_uuid = %binding.bot_uuid,
                        provider_id = %binding.provider_id,
                        "register_provider_bot: freshly created bot missing from registry; \
                         capabilities unavailable for visibility sync"
                    );
                    None
                }
            }
        } else {
            None
        };
        Ok(RegisterProviderBotOutcome {
            auth_mode, identity,
            webhook_url: binding.webhook_url,
            bot_uuid: binding.bot_uuid,
            provider_id: binding.provider_id,
            provider_bot_ref: binding.provider_bot_ref,
            bot_runtime_token,
            message: duplicate_registration
                .then(|| "provider bot ref already registered; returning existing bot".to_string()),
            created,
            capabilities,
            actor_kind: ActorKind::Bot,
        })
    }

    async fn list_provider_bots(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<Vec<ProviderBotBinding>> {
        self.provider_bot_core
            .list_provider_bots(provider_id, provider_admin_token)
            .await
    }

    async fn list_provider_bots_with_creators(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
    ) -> ServiceResult<Vec<ProviderBotListItem>> {
        let bindings = self.list_provider_bots(provider_id, provider_admin_token).await?;
        let mut items: Vec<_> = bindings.into_iter().map(ProviderBotListItem::from).collect();

        // Bound the number of full registration records held while projecting creators.
        for batch in items.chunks_mut(100) {
            let ids: Vec<_> = batch.iter().map(|item| item.binding.bot_uuid.clone()).collect();
            let mut creators: HashMap<_, _> = self.registry.try_get_many(&ids).await?
                .into_iter()
                .filter_map(|bot| bot.created_by.map(|creator| (bot.bot_uuid, creator)))
                .collect();
            for item in batch {
                item.created_by = creators.remove(&item.binding.bot_uuid);
            }
        }
        Ok(items)
    }

    async fn get_provider_bot(
        &self, provider_id: &str, provider_admin_token: &str, lookup: &ProviderBotLookup,
    ) -> ServiceResult<Option<ProviderBotDetail>> {
        self.get_active_provider(provider_id, provider_admin_token).await?;
        let control_plane = self.control_plane.as_ref().ok_or_else(|| {
            ServiceError::InternalError("control-plane core not configured".into())
        })?;
        control_plane.find_provider_bot(provider_id, lookup, &bcs_config::resolve_env_str()).await
    }

    async fn list_provider_bots_by_task_modes(
        &self,
        filter: ProviderBotTaskModesFilter,
    ) -> ServiceResult<Vec<ProviderBotRosterItem>> {
        let control_plane = self.control_plane.clone().ok_or_else(|| {
            ServiceError::InternalError("control-plane core not configured".to_string())
        })?;
        // Env-scoped task-mode roster. Provider admission (admin token +
        // `allowed_switch_provider_ids`) is enforced by the route; this use
        // case intentionally does not intersect with provider bot bindings.
        let env = bcs_config::resolve_env_str();
        let views = control_plane
            .list_by_task_modes(BotTaskModesQuery {
                env,
                task_claim_mode: filter.task_claim_mode,
                task_dream_mode: filter.task_dream_mode,
                match_mode: filter.match_mode,
                visibility: filter.visibility,
                status: filter.status,
                user_visibility: filter.user_visibility,
            })
            .await?;
        let items = views
            .into_iter()
            .map(|view| ProviderBotRosterItem {
                bot_id: view.record.bot_id,
                name: view.record.name,
                env: view.record.env,
                task_claim_mode: view.record.task_claim_mode,
                task_dream_mode: view.record.task_dream_mode,
                updated_at: view.record.updated_at,
                visibility: view.record.visibility,
                created_by: view.record.created_by,
                status: view.record.status,
                user_visibility: view.record.user_visibility,
            })
            .collect();
        Ok(items)
    }

    async fn delete_provider_bot(
        &self,
        command: DeleteProviderBotCommand,
    ) -> ServiceResult<DeleteProviderBotOutcome> {
        self.ensure_provider_admin_active(&command.provider_id, &command.provider_admin_token)
            .await?;

        // ONE atomic Provider retirement (spec §7.1): the
        // Core verifies the Provider credential, resolves the
        // branch and commits the tombstone, binding disable,
        // authority cleanup and retire audit in one store
        // transaction. No ordinary delete is chained after a
        // committed Provider deletion.
        let retirement = match self
            .provider_bot_core
            .retire_registered_bot(RetireProviderBotParams {
                provider_id: command.provider_id.clone(),
                provider_admin_token: command.provider_admin_token.clone(),
                provider_bot_ref: command.provider_bot_ref.clone(),
                allow_unbound_owner_suffixed_bot: command.allow_unbound_owner_suffixed_bot,
            })
            .await
        {
            Ok(retirement) => retirement,
            Err(err @ (ServiceError::BotNotFound(_) | ServiceError::BotNotRegistered(_))) => {
                // Even when the bot was never registered in BCS, clean any
                // orphaned channel bindings targeting this allowlisted
                // provider's owner-suffixed ref (without touching foreign
                // providers' bots).
                if command.allow_unbound_owner_suffixed_bot
                    && bcs_service_api::core::provider::is_owner_suffixed_bot_id(
                        &command.provider_bot_ref,
                    )
                    && !self
                        .has_foreign_provider_binding(
                            &command.provider_id,
                            &command.provider_bot_ref,
                        )
                        .await?
                {
                    let deleted_bindings = self
                        .channel_binding_cleanup
                        .delete_bindings_for_bot(&command.provider_bot_ref)
                        .await?;
                    if deleted_bindings > 0 {
                        tracing::info!(
                            request_id = %bcs_observability::CurrentRequestId,
                            provider_id = %command.provider_id,
                            provider_bot_ref = %command.provider_bot_ref,
                            deleted_bindings,
                            "cleaned orphaned channel bindings for unregistered provider bot"
                        );
                    }
                }
                return Err(err);
            }
            Err(error) => return Err(error),
        };

        // Post-commit (spec §7.1): invalidate the
        // runtime/token/metadata caches FIRST — a stale
        // cache must never resurrect a valid identity from
        // before the tombstone — then run the existing
        // external cleanup.
        self.registry.soft_delete(&retirement.bot_id).await;
        if let Err(error) = self
            .cleanup_deleted_bot_with_ref(
                &retirement.bot_id,
                &command.provider_id,
                &command.provider_bot_ref,
                command.allow_unbound_owner_suffixed_bot,
            )
            .await
        {
            // Stable `retirement_cleanup_pending`: the
            // durable retirement is committed and is NEVER
            // rolled back, but the caller does NOT get a
            // full success either. A retry re-derives the
            // identity from the retained
            // tombstone/metadata/binding (all three
            // branches) and is idempotent: no resurrected
            // Bot, no duplicate retire audit, no outbox.
            tracing::warn!(
                request_id = %bcs_observability::CurrentRequestId,
                bot_uuid = %retirement.bot_id,
                provider_id = %command.provider_id,
                error = %error,
                "retirement external cleanup failed; cleanup pending"
            );
            return Err(ServiceError::Conflict(format!(
                "{}: bot {} retirement is committed; retry the \
                 external cleanup",
                bcs_service_api::application::v1::bot_authority::
                    ERROR_RETIREMENT_CLEANUP_PENDING,
                retirement.bot_id
            )));
        }
        Ok(DeleteProviderBotOutcome {
            bot_uuid: retirement.bot_id,
            provider_id: command.provider_id,
            provider_bot_ref: command.provider_bot_ref,
            deleted: retirement.changed,
        })
    }

    async fn delete_provider_bot_channel_bindings(
        &self,
        command: DeleteProviderBotChannelBindingsCommand,
    ) -> ServiceResult<DeleteProviderBotChannelBindingsOutcome> {
        self.ensure_provider_admin_active(&command.provider_id, &command.provider_admin_token)
            .await?;
        let provider_bot_ref = command.provider_bot_ref.as_str();
        let valid_ref = !provider_bot_ref.is_empty()
            && provider_bot_ref.len() <= 256
            && provider_bot_ref
                .chars()
                .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '-' | '_' | '.' | ':'));
        if !valid_ref {
            return Err(ServiceError::InvalidOperation {
                message: format!("invalid provider_bot_ref: '{provider_bot_ref}'"),
                request_id: None,
            });
        }

        let mut targets: Vec<String> = Vec::new();
        if let Some(bot_uuid) = self
            .provider_bot_core
            .get_provider_bot_uuid_by_ref(&command.provider_id, provider_bot_ref)
            .await?
        {
            if !targets.contains(&bot_uuid) {
                targets.push(bot_uuid);
            }
        }
        if let Some(control_plane) = self.control_plane.as_ref() {
            let env = bcs_config::resolve_env_str();
            if let Some(detail) = control_plane
                .find_provider_bot(
                    &command.provider_id,
                    &ProviderBotLookup::ProviderBotRef(provider_bot_ref.to_string()),
                    &env,
                )
                .await?
            {
                if !targets.contains(&detail.bot_uuid) {
                    targets.push(detail.bot_uuid);
                }
            }
        }

        if !targets.is_empty() {
            if !targets.iter().any(|target| target == provider_bot_ref)
                && self
                    .can_clean_extra_provider_ref_bindings(
                        &command.provider_id,
                        provider_bot_ref,
                        command.allow_unbound_owner_suffixed_bot,
                    )
                    .await?
            {
                targets.push(provider_bot_ref.to_string());
            }
        } else {
            if !command.allow_unbound_owner_suffixed_bot {
                return Err(ServiceError::Forbidden(
                    "provider is not allowed to clean channel bindings for an unregistered bot target"
                        .to_string(),
                ));
            }
            if !bcs_service_api::core::provider::is_owner_suffixed_bot_id(provider_bot_ref) {
                return Err(ServiceError::InvalidOperation {
                    message: "provider_bot_ref must be owner-suffixed for unbound channel binding cleanup"
                        .to_string(),
                    request_id: None,
                });
            }
            if self
                .has_foreign_provider_binding(&command.provider_id, provider_bot_ref)
                .await?
            {
                return Err(ServiceError::Forbidden("provider_id_mismatch".to_string()));
            }
            targets.push(provider_bot_ref.to_string());
        }

        let mut deleted_count = 0u64;
        for target in &targets {
            deleted_count += self
                .channel_binding_cleanup
                .delete_bindings_for_bot(target)
                .await?;
        }
        Ok(DeleteProviderBotChannelBindingsOutcome {
            provider_id: command.provider_id,
            provider_bot_ref: command.provider_bot_ref,
            deleted_count,
        })
    }

    async fn set_provider_disabled(
        &self,
        provider_id: &str,
        provider_admin_token: &str,
        authenticated_staff_id: &str,
        disabled: bool,
    ) -> ServiceResult<ProviderRecord> {
        self.provider_core
            .set_provider_disabled(
                provider_id,
                provider_admin_token,
                authenticated_staff_id,
                disabled,
            )
            .await
    }

    async fn update_provider_bot(
        &self,
        command: UpdateProviderBotCommand,
    ) -> ServiceResult<UpdateProviderBotOutcome> {
        let result = if matches!(command.webhook_url, BotWebhookChange::Unchanged) {
            self
            .provider_bot_core
            .update_provider_bot(
                &command.provider_id,
                &command.provider_admin_token,
                &command.provider_bot_ref,
                command.name,
                command.summary,
                command.domains,
                command.skills,
                command.scopes,
                command.visibility,
            )
            .await?
        } else {
            if command.name.is_some() || command.summary.is_some() || command.domains.is_some()
                || command.skills.is_some() || command.scopes.is_some() || command.visibility.is_some()
            {
                return Err(ServiceError::InvalidOperation {
                    message: "webhook_url must be updated separately from Bot capabilities".to_string(),
                    request_id: None,
                });
            }
            let endpoint = match command.webhook_url {
                BotWebhookChange::Set(url) => Some(url),
                BotWebhookChange::Inherit => None,
                BotWebhookChange::Unchanged => unreachable!("handled above"),
            };
            self.provider_bot_core.update_provider_bot_webhook(&command.provider_id,
                &command.provider_admin_token, &command.provider_bot_ref, endpoint).await?
        };
        let capabilities = result.capabilities;
        Ok(UpdateProviderBotOutcome {
            webhook_url: result.binding.webhook_url,
            bot_uuid: result.binding.bot_uuid,
            provider_id: result.binding.provider_id,
            provider_bot_ref: result.binding.provider_bot_ref,
            name: capabilities.name,
            summary: capabilities.summary,
            domains: capabilities.domains,
            skills: capabilities.skills,
            scopes: capabilities.scopes,
            visibility: capabilities.visibility,
        })
    }
}
