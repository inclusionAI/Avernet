//! Process-local implementation of the Bot Provider metadata contract.
//! Like MemoryProviderStore, identity metadata is scoped to this store instance.
use super::*;
use bcs_service_api::bot_provider::{BotConnectionMode, BotProviderRecord};
use bcs_service_api::port::repo::{BotRepoPort, bot_provider::BotProviderRepoPort};
use crate::memory::MemoryBotRepo;

pub struct MemoryBotProviderStore {
    bots: Arc<MemoryBotRepo>,
    bindings: Arc<MemoryProviderStore>,
    records: RwLock<BTreeMap<String, BotProviderRecord>>,
}

impl MemoryBotProviderStore {
    pub fn new(bots: Arc<MemoryBotRepo>, bindings: Arc<MemoryProviderStore>) -> Self {
        Self { bots, bindings, records: RwLock::new(BTreeMap::new()) }
    }
}

fn conflict() -> ServiceError { ServiceError::Conflict("Bot or Provider/ref is already registered or changed".into()) }

fn binding_now_ms() -> ServiceResult<u64> {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .map(|value| value.as_millis() as u64)
        .map_err(|_| ServiceError::InternalError("system clock is before epoch".into()))
}

impl MemoryBotProviderStore {
    async fn restore_provider_registration_inner(
        &self, record: BotProviderRecord, capabilities: BotCapabilities, owner: &str, token: &str,
        initialization: bcs_service_api::types::bot_authority::OwnershipInitialization,
        generated: Option<serde_json::Value>,
    ) -> ServiceResult<()> {
        bot_storage::validate_record(&record)?;
        if owner.trim().is_empty() || token.is_empty() || owner.trim() != initialization.owner_user_id {
            return Err(ServiceError::InvalidOperation { message: "Bot owner and runtime credential are required".into(), request_id: None });
        }
        let now = binding_now_ms()?;
        let mut records = self.records.write().await;
        let previous = records.get(&record.bot_uuid).cloned();
        if previous.as_ref().is_some_and(|previous| {
            !previous.is_deleted || previous.provider_id != record.provider_id
                || previous.provider_bot_ref != record.provider_bot_ref
        }) {
            return Err(conflict());
        }
        let name = capabilities.name.as_deref().unwrap_or(&record.bot_uuid);
        for existing in records.values().filter(|r| {
            !r.is_deleted && r.provider_id == record.provider_id && r.bot_uuid != record.bot_uuid
        }) {
            if let Some(bot) = self.bots.try_get(&existing.bot_uuid).await? {
                if bot.capabilities.name.as_deref().unwrap_or(&existing.bot_uuid) == name {
                    return Err(ServiceError::Conflict("Bot name is already in use in this Provider".into()));
                }
            }
        }
        let mut bindings = self.bindings.bindings_by_bot.write().await;
        let mut refs = self.bindings.binding_ref_index.write().await;
        let key = (record.provider_id.clone(), record.provider_bot_ref.clone());
        if refs.get(&key).is_some_and(|id| id != &record.bot_uuid)
            || bindings.get(&record.bot_uuid).is_some_and(|binding| {
                binding.provider_id != record.provider_id || binding.provider_bot_ref != record.provider_bot_ref
            })
        {
            return Err(conflict());
        }
        if previous.is_none() && !bindings.get(&record.bot_uuid).is_some_and(|binding| {
            binding.disabled && binding.provider_id == record.provider_id
                && binding.provider_bot_ref == record.provider_bot_ref
        }) {
            return Err(conflict());
        }
        // Restored legacy bindings may predate the local affiliation fence.
        self.bots.persist_provider_affiliation(&record).await?;
        self.bots.restore_provider_registration(
            record.bot_uuid.clone(), capabilities, owner, token, &initialization, &record.provider_id, generated,
        ).await?;
        records.insert(record.bot_uuid.clone(), record.clone());
        match record.connection_mode {
            BotConnectionMode::Gateway => {
                let created_at = bindings.get(&record.bot_uuid).map(|binding| binding.created_at).unwrap_or(now);
                bindings.insert(record.bot_uuid.clone(), ProviderBotBinding {
                    bot_uuid: record.bot_uuid.clone(), provider_id: record.provider_id.clone(),
                    provider_bot_ref: record.provider_bot_ref.clone(), webhook_url: record.webhook_url,
                    disabled: false, created_at, updated_at: now,
                });
                refs.insert(key, record.bot_uuid);
            }
            BotConnectionMode::Plugin => {
                bindings.remove(&record.bot_uuid);
                if refs.get(&key).is_some_and(|id| id == &record.bot_uuid) {
                    refs.remove(&key);
                }
            }
        }
        Ok(())
    }

}

#[async_trait]
impl BotProviderRepoPort for MemoryBotProviderStore {
    async fn validate_provider_bot_name(&self, provider_id:&str, name:&str, exclude_bot:Option<&str>) -> ServiceResult<()> {
        let records=self.records.read().await;
        for existing in records.values().filter(|r| !r.is_deleted && r.provider_id==provider_id && Some(r.bot_uuid.as_str())!=exclude_bot) {
            if let Some(bot)=self.bots.try_get(&existing.bot_uuid).await? {
                if bot.capabilities.name.as_deref().unwrap_or(&existing.bot_uuid)==name {
                    return Err(ServiceError::Conflict("Bot name is already in use in this Provider".into()));
                }
            }
        }
        Ok(())
    }
    async fn validate_provider_affiliation(&self, provider_id: &str, bot_uuid: &str) -> ServiceResult<()> {
        self.bindings.check_affiliation_scope(provider_id, bot_uuid).await
    }
    async fn collaboration_actors(&self, ids: &[String]) -> ServiceResult<Vec<bcs_service_api::port::repo::collaboration_actor::CollaborationActor>> {
        use bcs_service_api::port::repo::collaboration_actor::CollaborationActor;
        if ids.len() > 256 { return Err(ServiceError::InvalidOperation { message: "collaboration actor batch exceeds 256".into(), request_id: None }); }
        let records = self.records.read().await.clone();
        let mut result = Vec::new();
        for id in ids {
            if let Some(bot) = self.bots.try_get(id).await? {
                let provider_id = records.get(id).map(|record| record.provider_id.clone());
                let provider = match provider_id.as_deref() {
                    Some(provider_id) => self.bindings.get_provider(provider_id).await?,
                    None => None,
                };
                result.push(CollaborationActor { actor_id: id.clone(), owner: bot.created_by, provider_id,
                    provider_config: provider.as_ref().map(|provider| provider.config.clone()),
                    provider_disabled: provider.is_some_and(|provider| provider.disabled) });
            }
        }
        Ok(result)
    }
    async fn get_provider_bot_by_ref(&self, provider_id: &str, provider_bot_ref: &str) -> ServiceResult<Option<BotProviderRecord>> {
        Ok(self.records.read().await.values().find(|r| r.provider_id == provider_id && r.provider_bot_ref == provider_bot_ref).cloned())
    }

    async fn list_provider_bot_metadata(&self, provider_id: Option<&str>) -> ServiceResult<Vec<BotProviderRecord>> {
        Ok(self.records.read().await.values().filter(|r| provider_id.is_none_or(|id| r.provider_id == id)).cloned().collect())
    }

    async fn get_connection_mode(&self, bot_uuid: &str) -> ServiceResult<Option<BotConnectionMode>> {
        if let Some(record) = self.get_provider_bot(bot_uuid).await? { return Ok(Some(record.connection_mode)); }
        Ok(self.bots.try_get(bot_uuid).await?.map(|_| BotConnectionMode::Plugin))
    }

    async fn attach_provider_bot(&self, record: BotProviderRecord) -> ServiceResult<()> {
        bot_storage::validate_record(&record)?;
        let _policy_write = self.bindings.policy_gate.write().await;
        self.validate_provider_affiliation(&record.provider_id, &record.bot_uuid).await?;
        let mut records = self.records.write().await;
        let mut bindings = self.bindings.bindings_by_bot.write().await;
        let mut refs = self.bindings.binding_ref_index.write().await;
        if self.bots.try_get(&record.bot_uuid).await?.is_none() { return Err(ServiceError::BotNotFound(record.bot_uuid)); }
        if records.values().any(|r| r.provider_id == record.provider_id && r.provider_bot_ref == record.provider_bot_ref && r.bot_uuid != record.bot_uuid) { return Err(conflict()); }
        if let Some(previous) = records.get(&record.bot_uuid) {
            if previous.is_deleted || previous.provider_id != record.provider_id || previous.provider_bot_ref != record.provider_bot_ref
                || (previous.connection_mode == BotConnectionMode::Gateway && (record.connection_mode != BotConnectionMode::Gateway || previous.webhook_url != record.webhook_url)) { return Err(conflict()); }
        }
        let key = (record.provider_id.clone(), record.provider_bot_ref.clone());
        if refs.get(&key).is_some_and(|id| id != &record.bot_uuid) { return Err(conflict()); }
        if let Some(binding) = bindings.get(&record.bot_uuid) {
            if binding.disabled || record.connection_mode != BotConnectionMode::Gateway || binding.provider_id != record.provider_id
                || binding.provider_bot_ref != record.provider_bot_ref || binding.webhook_url != record.webhook_url { return Err(conflict()); }
        } else if record.connection_mode == BotConnectionMode::Gateway {
            if records.get(&record.bot_uuid).is_some_and(|previous| previous.connection_mode == BotConnectionMode::Gateway) { return Err(conflict()); }
            let now = binding_now_ms()?;
            bindings.insert(record.bot_uuid.clone(), ProviderBotBinding {
                bot_uuid: record.bot_uuid.clone(), provider_id: record.provider_id.clone(), provider_bot_ref: record.provider_bot_ref.clone(),
                webhook_url: record.webhook_url.clone(), disabled: false, created_at: now, updated_at: now,
            });
            refs.insert(key, record.bot_uuid.clone());
        }
        self.bots.persist_provider_affiliation(&record).await?;
        self.bots
            .mark_provider_managed(&record.bot_uuid)
            .await;
        records.insert(record.bot_uuid.clone(), record);
        Ok(())
    }

    async fn get_provider_bot(&self, bot_uuid: &str) -> ServiceResult<Option<BotProviderRecord>> {
        Ok(self.records.read().await.get(bot_uuid).cloned())
    }

    async fn create_provider_bot_with_ownership(
        &self, record: BotProviderRecord, capabilities: BotCapabilities, owner: &str, token: &str,
        initialization: bcs_service_api::types::bot_authority::OwnershipInitialization,
    ) -> ServiceResult<()> {
        self.create_owned_registration(record, capabilities, owner, token, initialization, false, None).await
    }

    async fn create_provider_admin_bot_with_ownership(
        &self, record: BotProviderRecord, capabilities: BotCapabilities, owner: &str, token: &str,
        initialization: bcs_service_api::types::bot_authority::OwnershipInitialization,
    ) -> ServiceResult<()> {
        self.create_owned_registration(record, capabilities, owner, token, initialization, true, None).await
    }

    async fn create_provider_admin_bot_with_generated_card(
        &self, record: BotProviderRecord, capabilities: BotCapabilities, owner: &str, token: &str,
        initialization: bcs_service_api::types::bot_authority::OwnershipInitialization,
        card: serde_json::Value,
    ) -> ServiceResult<()> {
        self.create_owned_registration(record, capabilities, owner, token, initialization, true, Some(card)).await
    }

    async fn restore_provider_bot_with_generated_card(
        &self, record: BotProviderRecord, capabilities: BotCapabilities, owner: &str, token: &str,
        initialization: bcs_service_api::types::bot_authority::OwnershipInitialization,
        card: serde_json::Value,
    ) -> ServiceResult<()> {
        self.restore_provider_registration_inner(record, capabilities, owner, token, initialization, Some(card)).await
    }

    async fn restore_provider_bot_with_ownership(
        &self, record: BotProviderRecord, capabilities: BotCapabilities, owner: &str, token: &str,
        initialization: bcs_service_api::types::bot_authority::OwnershipInitialization,
    ) -> ServiceResult<()> {
        self.restore_provider_registration_inner(record, capabilities, owner, token, initialization, None).await
    }

    async fn create_provider_bot(&self, record: BotProviderRecord, capabilities: BotCapabilities, owner: &str, token: &str) -> ServiceResult<()> {
        bot_storage::validate_record(&record)?;
        if owner.trim().is_empty() || token.is_empty() {
            return Err(ServiceError::InvalidOperation { message: "Bot owner and runtime credential are required".into(), request_id: None });
        }
        let mut records = self.records.write().await;
        let name=capabilities.name.as_deref().unwrap_or(&record.bot_uuid);
        for existing in records.values().filter(|r| !r.is_deleted && r.provider_id==record.provider_id) {
            if let Some(bot)=self.bots.try_get(&existing.bot_uuid).await? {
                if bot.capabilities.name.as_deref().unwrap_or(&existing.bot_uuid)==name {
                    return Err(ServiceError::Conflict("Bot name is already in use in this Provider".into()));
                }
            }
        }
        let mut bindings = self.bindings.bindings_by_bot.write().await;
        let mut refs = self.bindings.binding_ref_index.write().await;
        let key = (record.provider_id.clone(), record.provider_bot_ref.clone());
        if records.contains_key(&record.bot_uuid) || refs.contains_key(&key)
            || bindings.contains_key(&record.bot_uuid)
            || records.values().any(|existing| existing.provider_id == record.provider_id && existing.provider_bot_ref == record.provider_bot_ref)
        { return Err(conflict()); }
        let now = binding_now_ms()?;
        if !self.bots.create_registration_once(record.bot_uuid.clone(), capabilities, owner, token, Some(&record)).await? {
            return Err(conflict());
        }
        self.bots
            .mark_provider_managed(&record.bot_uuid)
            .await;
        if record.connection_mode == BotConnectionMode::Gateway {
            bindings.insert(record.bot_uuid.clone(), ProviderBotBinding {
                bot_uuid: record.bot_uuid.clone(), provider_id: record.provider_id.clone(), provider_bot_ref: record.provider_bot_ref.clone(),
                webhook_url: record.webhook_url.clone(), disabled: false, created_at: now, updated_at: now,
            });
            refs.insert(key, record.bot_uuid.clone());
        }
        records.insert(record.bot_uuid.clone(), record);
        Ok(())
    }

    async fn update_provider_webhook(&self, provider_id: &str, bot_uuid: &str, webhook_url: Option<String>, updated_at: u64) -> ServiceResult<BotProviderRecord> {
        let mut records = self.records.write().await;
        let record = records.get_mut(bot_uuid).ok_or_else(|| ServiceError::BotNotFound(bot_uuid.into()))?;
        if record.provider_id != provider_id { return Err(ServiceError::Forbidden("provider_id_mismatch".into())); }
        if record.is_deleted || record.connection_mode != BotConnectionMode::Gateway { return Err(conflict()); }
        let mut bindings = self.bindings.bindings_by_bot.write().await;
        let binding = bindings.get_mut(bot_uuid).filter(|b| !b.disabled && b.provider_id == provider_id && b.provider_bot_ref == record.provider_bot_ref).ok_or_else(conflict)?;
        record.webhook_url = webhook_url.clone();
        binding.webhook_url = webhook_url;
        binding.updated_at = updated_at;
        Ok(record.clone())
    }

    async fn delete_provider_bot(&self, provider_id: &str, bot_uuid: &str, updated_at: u64) -> ServiceResult<bool> {
        let mut records = self.records.write().await;
        let record = records.get_mut(bot_uuid).ok_or_else(|| ServiceError::BotNotFound(bot_uuid.into()))?;
        if record.provider_id != provider_id { return Err(ServiceError::Forbidden("provider_id_mismatch".into())); }
        if record.is_deleted { return Ok(false); }
        let mut bindings = self.bindings.bindings_by_bot.write().await;
        let binding = if record.connection_mode == BotConnectionMode::Gateway {
            Some(bindings.get_mut(bot_uuid).filter(|b| !b.disabled && b.provider_id == provider_id && b.provider_bot_ref == record.provider_bot_ref).ok_or_else(conflict)?)
        } else { None };
        if !self.bots.soft_delete(bot_uuid).await { return Err(conflict()); }
        record.is_deleted = true;
        if let Some(binding) = binding { binding.disabled = true; binding.updated_at = updated_at; }
        Ok(true)
    }

    /// Atomic Provider retirement (memory mirror, Task 4,
    /// spec §7.1): the branch is derived and re-verified
    /// from the SAME records the read paths use, then ONE
    /// staged pass of the shared Bot State revokes the
    /// authority edges, closes the valid pending
    /// transfers (fixed system marker) and writes the
    /// `retire` audit together with the Bot tombstone.
    /// The metadata record / binding disable publish
    /// only after that staged pass committed (they are
    /// infallible memory writes), so a failure anywhere
    /// leaves the projection byte-identical. A repeat on
    /// an already-tombstoned Bot is idempotent and returns
    /// `changed = false`.
    async fn retire_with_authority(
        &self,
        retire: bcs_service_api::core::provider::ProviderRetire,
    ) -> ServiceResult<bcs_service_api::core::provider::ProviderRetirement> {
        use bcs_service_api::core::provider::ProviderRetireBranch;
        crate::ownership::validate_mutation(&retire.mutation)?;
        // The branch derivation mirrors the SQL store:
        // same 归属规则, same mismatches.
        let source = {
            let records = self.records.read().await;
            if let Some(existing) = records.get(&retire.bot_id) {
                if existing.provider_id != retire.provider_id {
                    return Err(ServiceError::Forbidden("provider_id_mismatch".into()));
                }
                if existing.provider_bot_ref != retire.provider_bot_ref {
                    return Err(ServiceError::Conflict("Bot Provider membership cannot be replaced".into()));
                }
                RetireSource::Metadata
            } else if let Some(binding) = self.bindings.bindings_by_bot.read().await.get(&retire.bot_id) {
                if binding.provider_id != retire.provider_id
                    || binding.provider_bot_ref != retire.provider_bot_ref
                {
                    return Err(ServiceError::Forbidden("provider_id_mismatch".into()));
                }
                RetireSource::BindingFallback
            } else if crate::retirement::is_owner_suffixed_bot_id(&retire.bot_id)
                && retire.expected_branch == ProviderRetireBranch::LegacyUnbound
            {
                RetireSource::LegacyUnbound
            } else {
                return Err(retirement_branch_mismatch(retire.expected_branch));
            }
        };
        if source.branch() != retire.expected_branch {
            return Err(retirement_branch_mismatch(retire.expected_branch));
        }

        let changed = self
            .bots
            .retire_core_state_provider(&retire.bot_id, &retire.mutation)
            .await?;
        // Infallible post-swap publication of the
        // Provider projection (nothing left can fail).
        {
            let mut records = self.records.write().await;
            if let Some(existing) = records.get_mut(&retire.bot_id) {
                existing.is_deleted = true;
            }
            let mut bindings = self.bindings.bindings_by_bot.write().await;
            if let Some(binding) = bindings.get_mut(&retire.bot_id) {
                binding.disabled = true;
            }
        }
        Ok(bcs_service_api::core::provider::ProviderRetirement {
            bot_id: retire.bot_id,
            provider_id: retire.provider_id,
            provider_bot_ref: retire.provider_bot_ref,
            changed,
            branch: source.branch(),
        })
    }
}

/// Source of the memory retirement: which durable
/// record routed the command (mirrors the SQL
/// store's derivation).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum RetireSource {
    Metadata,
    BindingFallback,
    LegacyUnbound,
}

impl RetireSource {
    fn branch(self) -> bcs_service_api::core::provider::ProviderRetireBranch {
        match self {
            RetireSource::Metadata => bcs_service_api::core::provider::ProviderRetireBranch::Metadata,
            RetireSource::BindingFallback => bcs_service_api::core::provider::ProviderRetireBranch::BindingFallback,
            RetireSource::LegacyUnbound => bcs_service_api::core::provider::ProviderRetireBranch::LegacyUnbound,
        }
    }
}

fn retirement_branch_mismatch(
    expected: bcs_service_api::core::provider::ProviderRetireBranch,
) -> ServiceError {
    ServiceError::Conflict(format!(
        "retirement branch does not match the stored identity \
         state (expected {expected:?})"
    ))
}

impl MemoryBotProviderStore {
    async fn create_owned_registration(
        &self, record: BotProviderRecord, capabilities: BotCapabilities, owner: &str, token: &str,
        initialization: bcs_service_api::types::bot_authority::OwnershipInitialization,
        provider_admin: bool, generated: Option<serde_json::Value>,
    ) -> ServiceResult<()> {
        bot_storage::validate_record(&record)?;
        if owner.trim().is_empty() || token.is_empty() {
            return Err(ServiceError::InvalidOperation { message: "Bot owner and runtime credential are required".into(), request_id: None });
        }
        if owner.trim() != initialization.owner_user_id {
            return Err(crate::ownership::initialization_invalid_public(
                "registration owner must be the verified registration owner",
            ));
        }
        // The projection guards span validation AND the Bot
        // composite AND the install, so a concurrent
        // same-ref/same-Bot registration cannot pass the
        // validation window: the winner commits, the loser
        // sees it and conflicts (old create_provider_bot
        // discipline).
        let now = binding_now_ms()?;
        let mut records = self.records.write().await;
        let name=capabilities.name.as_deref().unwrap_or(&record.bot_uuid);
        for existing in records.values().filter(|r| !r.is_deleted && r.provider_id==record.provider_id) {
            if let Some(bot)=self.bots.try_get(&existing.bot_uuid).await? {
                if bot.capabilities.name.as_deref().unwrap_or(&existing.bot_uuid)==name {
                    return Err(ServiceError::Conflict("Bot name is already in use in this Provider".into()));
                }
            }
        }
        if records.contains_key(&record.bot_uuid) {
            return Err(conflict());
        }
        if records.values().any(|existing| {
            existing.provider_id == record.provider_id
                && existing.provider_bot_ref == record.provider_bot_ref
        }) {
            return Err(conflict());
        }
        // Same order as insert_binding and attach: bindings before ref index.
        let mut bindings = self.bindings.bindings_by_bot.write().await;
        let mut refs = self.bindings.binding_ref_index.write().await;
        let key = (record.provider_id.clone(), record.provider_bot_ref.clone());
        if refs.get(&key).is_some_and(|id| *id != record.bot_uuid) {
            return Err(conflict());
        }
        if !self
            .bots
            .create_registration_with_authority(
                record.bot_uuid.clone(),
                capabilities,
                owner,
                token,
                &initialization,
                provider_admin.then_some(record.provider_id.as_str()),
                Some(&record), generated,
            )
            .await?
        {
            return Err(conflict());
        }
        self.bots
            .mark_provider_managed(&record.bot_uuid)
            .await;
        records.insert(record.bot_uuid.clone(), record.clone());
        if record.connection_mode == BotConnectionMode::Gateway {
            bindings.insert(record.bot_uuid.clone(), ProviderBotBinding {
                bot_uuid: record.bot_uuid.clone(), provider_id: record.provider_id.clone(),
                provider_bot_ref: record.provider_bot_ref.clone(),
                webhook_url: record.webhook_url.clone(), disabled: false,
                created_at: now, updated_at: now,
            });
            refs.insert((record.provider_id.clone(), record.provider_bot_ref.clone()), record.bot_uuid.clone());
        }
        Ok(())
    }

}

#[cfg(test)]
#[path = "memory_provider_registration_tests.rs"]
mod registration_tests;
