//! In-memory group repository implementation.
//!
//! This repository is intended for tests and local single-node development.

use std::collections::HashMap;
use std::sync::Arc;

use async_trait::async_trait;
use tokio::sync::RwLock;
use tracing::debug;

use bcs_event_store::MemoryEventStore;
use bcs_service_api::port::repo::{
    CommitGroupEventfulMutation, FinalizeGroupProvisioning, GroupEventfulMutation, GroupRepoPort,
};
use bcs_service_api::types::authorization_snapshot::GroupAuthorizationSnapshot;
use bcs_service_api::types::MessageViewScope;
use bcs_service_api::{
    Group as DomainGroup, GroupHumanNotifyPolicy, GroupKind, GroupMessage,
    GroupMutableFieldsPatch, GroupStatus, GroupStrategy, HumanMentionNotifyMode, Participant,
    ParticipantMode, ServiceError, ServiceResult, generated_group_id,
};
use bcs_service_api::{GroupMetricCount, GroupMetricsSnapshotPort};

/// In-memory implementation of [`GroupRepoPort`].
#[derive(Debug, Default)]
pub struct MemoryGroupRepo {
    groups: RwLock<HashMap<String, DomainGroup>>,
    // Writes and snapshot reads both lock groups before templates.
    catalog_labels: RwLock<HashMap<String,bcs_service_api::types::catalog_labels::CatalogLabels>>,
    card_templates: RwLock<HashMap<String, serde_json::Value>>,
    message_counts: RwLock<HashMap<String, usize>>,
    event_store: Option<Arc<MemoryEventStore>>,
    event_env: Option<String>,
    /// Shared Bot policy write gate and pure facts reader. `None` keeps the
    /// legacy ungated behavior for tests and embedded callers.
    pub(crate) admission: Option<super::memory_admission::AdmissionGuard>,
}

impl MemoryGroupRepo {
    /// Create a new group store.
    pub fn new() -> Self {
        Self::default()
    }

    pub fn with_event_store(
        mut self,
        event_store: Arc<MemoryEventStore>,
        env: impl Into<String>,
    ) -> Self {
        self.event_store = Some(event_store);
        self.event_env = Some(env.into());
        self
    }

    /// Legacy direct member add, expressed through the versioned commit so the
    /// Bot admission gate applies. Re-adding an existing member stays an
    /// idempotent no-op, matching the legacy primitive.
    async fn add_member(
        &self,
        id: &str,
        participant: Participant,
        actor_is_public: bool,
    ) -> ServiceResult<()> {
        let current = {
            let groups = self.groups.read().await;
            groups
                .get(id)
                .cloned()
                .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?
        };
        if current
            .participants
            .iter()
            .any(|existing| existing.bot_uuid == participant.bot_uuid)
        {
            return Ok(());
        }
        self.commit_eventful_mutation_with_snapshot(CommitGroupEventfulMutation {
            group_id: id.to_string(),
            expected_version: current.version,
            mutated_at_ms: super::memory_admission::unix_millis(),
            mutation: GroupEventfulMutation::AddParticipant {
                participant,
                actor_is_public,
            },
            event: None,
        })
        .await
        .map(|_| ())
    }
}

fn normalize_service_mode_for_metrics(mode: Option<&str>) -> Option<String> {
    match mode.map(str::trim).filter(|s| !s.is_empty()) {
        None => None,
        Some("master_slave") => Some("master_slave".to_string()),
        Some(_) => Some("other".to_string()),
    }
}

#[async_trait]
impl GroupMetricsSnapshotPort for MemoryGroupRepo {
    async fn group_counts(&self) -> ServiceResult<Vec<GroupMetricCount>> {
        let groups = self.groups.read().await;
        let mut counts: Vec<GroupMetricCount> = Vec::new();
        for group in groups.values() {
            let service_mode = normalize_service_mode_for_metrics(group.service_mode.as_deref());
            if let Some(existing) = counts.iter_mut().find(|count| {
                count.status == group.status
                    && count.kind == group.group_kind
                    && count.group_strategy == group.group_strategy
                    && count.service_mode == service_mode
            }) {
                existing.count = existing.count.saturating_add(1);
            } else {
                counts.push(GroupMetricCount {
                    status: group.status,
                    kind: group.group_kind,
                    group_strategy: group.group_strategy,
                    service_mode,
                    count: 1,
                });
            }
        }
        Ok(counts)
    }
}

#[async_trait]
impl GroupRepoPort for MemoryGroupRepo {
    async fn read_detail_snapshot(&self, id: &str) -> ServiceResult<Option<bcs_service_api::types::GroupMutationSnapshot>> {
        // Keep the same groups-before-labels lock order as atomic writers.
        let groups = self.groups.read().await;
        let labels = self.catalog_labels.read().await;
        Ok(groups.get(id).map(|group| bcs_service_api::types::GroupMutationSnapshot {
            group: group.clone(), catalog_labels: labels.get(id).cloned().unwrap_or_default(),
        }))
    }

    async fn read_card_snapshot(&self, id: &str) -> ServiceResult<Option<bcs_service_api::types::GroupCardSnapshot>> {
        let groups = self.groups.read().await;
        let Some(group) = groups.get(id) else { return Ok(None); };
        let cards = self.card_templates.read().await;
        let card_template = cards.get(id).cloned().map(|card|
            super::card_template::project_stored_template(card, id, group.label.as_deref(), group.context.as_deref())
        ).transpose()?;
        Ok(Some(bcs_service_api::types::GroupCardSnapshot {
            version: group.version,
            catalog_labels:self.catalog_labels.read().await.get(id).cloned().unwrap_or_default(),
            group_id: group.id.clone(), group_kind: group.group_kind,
            group_strategy: group.group_strategy, visibility: group.visibility.clone(),
            record_status: group.record_status.clone(), card_template,
        }))
    }

    async fn has_public_group_with_members(&self, actor_ids: &[String]) -> ServiceResult<bool> {
        let ids = actor_ids.iter().collect::<std::collections::HashSet<_>>();
        Ok(self.groups.read().await.values().any(|g| g.visibility == "public" && g.record_status != "deleted"
            && g.participants.iter().any(|p| ids.contains(&p.bot_uuid))))
    }

    async fn finalize_provisioning(&self, command: FinalizeGroupProvisioning) -> ServiceResult<()> {
        let event_store =
            self.event_store
                .as_ref()
                .ok_or_else(|| ServiceError::InvalidOperation {
                    message: "Memory Group provisioning requires the shared Memory Event Store"
                        .to_string(),
                    request_id: None,
                })?;
        let mut groups = self.groups.write().await;
        let group = groups
            .get_mut(&command.group_id)
            .ok_or_else(|| ServiceError::GroupNotFound(command.group_id.clone()))?;
        if group.record_status != "provisioning" {
            return Err(ServiceError::InvalidOperation {
                message: format!(
                    "Group '{}' is not awaiting provisioning finalization",
                    command.group_id
                ),
                request_id: None,
            });
        }
        let updated_at = command.finalized_at_ms;
        event_store
            .finalize_group_provisioning(
                &command.group_id,
                &command.subscription_ids,
                &command.events,
                command.finalized_at_ms,
                &command.env,
                || {
                    group.record_status = "active".to_string();
                    group.updated_at = updated_at;
                    Ok(())
                },
            )
            .await
            .map_err(|error| ServiceError::InternalError(error.to_string()))?;
        Ok(())
    }

    async fn commit_eventful_mutation(
        &self,
        command: CommitGroupEventfulMutation,
    ) -> ServiceResult<DomainGroup> {
        Ok(self.commit_eventful_mutation_with_snapshot(command).await?.group)
    }

    async fn commit_eventful_mutation_with_snapshot(
        &self,
        command: CommitGroupEventfulMutation,
    ) -> ServiceResult<bcs_service_api::types::GroupMutationSnapshot> {
        // Short read: clone the current Group and release the read lock so the
        // Bot gate is never taken while holding a Group lock.
        let current = {
            let groups = self.groups.read().await;
            groups
                .get(&command.group_id)
                .cloned()
                .ok_or_else(|| ServiceError::GroupNotFound(command.group_id.clone()))?
        };
        if current.version != command.expected_version {
            return Err(ServiceError::Conflict(format!(
                "Group '{}' expected version {}, found {}",
                command.group_id, command.expected_version, current.version
            )));
        }
        if let GroupEventfulMutation::PatchMutableFields(patch)=&command.mutation {
            super::validate_catalog_labels(&current,patch.catalog_labels.as_ref())?;
        }
        let deleting = matches!(&command.mutation, GroupEventfulMutation::Delete);
        if deleting && command.event.is_some() {
            return Err(ServiceError::InvalidOperation {
                message: "Group deletion is not part of the public Event Catalog".to_string(),
                request_id: None,
            });
        }
        // Build the candidate from the observed snapshot to derive the exact
        // incremental admission set before touching the Bot gate.
        let mut preliminary = current.clone();
        apply_memory_group_mutation(&mut preliminary, &command.mutation, command.mutated_at_ms)?;
        let ids = super::memory_admission::admission_ids_for(Some(&current), &preliminary);
        // Take the shared Bot gate, read the facts, then revalidate the
        // snapshot under the Group write lock. `_held` is declared before
        // `groups`, so the Bot gate drops after the Group/Card/Event writes.
        let _held = self.admit(&ids).await?;
        let mut groups = self.groups.write().await;
        let locked = groups
            .get(&command.group_id)
            .cloned()
            .ok_or_else(|| ServiceError::GroupNotFound(command.group_id.clone()))?;
        if locked.version != command.expected_version
            || locked.visibility != current.visibility
            || !super::memory_admission::participants_unchanged(
                &locked.participants,
                &current.participants,
            )
        {
            return Err(ServiceError::Conflict(format!(
                "Group '{}' changed concurrently",
                command.group_id
            )));
        }
        // Apply to the locked state so unrelated columns written while the Bot
        // gate was held are preserved.
        let mut candidate = locked;
        apply_memory_group_mutation(&mut candidate, &command.mutation, command.mutated_at_ms)?;

        let mut cards = self.card_templates.write().await;
        if let Some(event) = command.event.as_ref() {
            let event_store =
                self.event_store
                    .as_ref()
                    .ok_or_else(|| ServiceError::InvalidOperation {
                        message:
                            "Eventful Memory Group mutation requires the shared Memory Event Store"
                                .to_string(),
                        request_id: None,
                    })?;
            event_store
                .commit_group_mutation(&command.group_id, event, || {
                    if deleting {
                        groups.remove(&command.group_id);
                    } else {
                        groups.insert(command.group_id.clone(), candidate.clone());
                    }
                    Ok(())
                })
                .await
                .map_err(|error| ServiceError::InternalError(error.to_string()))?;
        } else if deleting {
            if let Some(event_store) = self.event_store.as_ref() {
                let env =
                    self.event_env
                        .as_deref()
                        .ok_or_else(|| ServiceError::InvalidOperation {
                            message: "Memory Group deletion requires an Event environment"
                                .to_string(),
                            request_id: None,
                        })?;
                event_store
                    .commit_group_deletion(&command.group_id, env, command.mutated_at_ms, || {
                        groups.remove(&command.group_id);
                        Ok(())
                    })
                    .await
                    .map_err(|error| ServiceError::InternalError(error.to_string()))?;
            } else {
                // Eventing is an optional capability in isolated tests and
                // embedded callers. Without an Event Store there can be no
                // subscriptions or pending deliveries to reconcile.
                groups.remove(&command.group_id);
            }
        } else {
            groups.insert(command.group_id.clone(), candidate.clone());
        }
        if deleting {
            cards.remove(&command.group_id);
            self.catalog_labels.write().await.remove(&command.group_id);
        } else if matches!(&command.mutation, GroupEventfulMutation::PatchMutableFields(patch) if patch.label.is_some() || patch.context.is_some() || patch.catalog_labels.is_some()) {
            super::card_template::update_memory_template(&mut cards, &candidate);
        }
        if let GroupEventfulMutation::PatchMutableFields(patch)=&command.mutation {
            if let Some(labels)=&patch.catalog_labels { self.catalog_labels.write().await.insert(command.group_id.clone(),labels.clone()); }
        }
        let catalog_labels = self.catalog_labels.read().await
            .get(&command.group_id).cloned().unwrap_or_default();
        Ok(bcs_service_api::types::GroupMutationSnapshot { group: candidate, catalog_labels })
    }

    async fn upsert(&self, group: DomainGroup) -> ServiceResult<()> {
        self.upsert_with_catalog_labels(group,None).await
    }
    async fn upsert_with_catalog_labels(&self,group:DomainGroup,labels:Option<bcs_service_api::types::catalog_labels::CatalogLabels>)->ServiceResult<()> {
        super::validate_catalog_labels(&group,labels.as_ref())?;
        // Short read: full admission for a new Group, incremental for a stored
        // one, decided from this observed snapshot.
        let before = {
            let groups = self.groups.read().await;
            groups.get(&group.id).cloned()
        };
        let ids = super::memory_admission::admission_ids_for(before.as_ref(), &group);
        let _held = self.admit(&ids).await?;
        let mut groups = self.groups.write().await;
        match before.as_ref() {
            Some(before) => {
                // Revalidate the exact snapshot the incremental ids came from.
                let Some(current) = groups.get(&group.id) else {
                    return Err(ServiceError::Conflict(format!(
                        "Group '{}' changed concurrently",
                        group.id
                    )));
                };
                if current.version != before.version
                    || !super::memory_admission::participants_unchanged(
                        &current.participants,
                        &before.participants,
                    )
                {
                    return Err(ServiceError::Conflict(format!(
                        "Group '{}' changed concurrently",
                        group.id
                    )));
                }
            }
            None => {
                if groups.contains_key(&group.id) {
                    return Err(ServiceError::Conflict(
                        "Group identity already exists".into(),
                    ));
                }
            }
        }
        let mut cards = self.card_templates.write().await;
        super::card_template::update_memory_template(&mut cards, &group);
        if let Some(labels)=labels { self.catalog_labels.write().await.insert(group.id.clone(),labels); }
        debug!(group_id = %group.id, "Group upserted");
        groups.insert(group.id.clone(), group);
        Ok(())
    }

    async fn create_with_catalog_labels(&self,group:DomainGroup,labels:Option<bcs_service_api::types::catalog_labels::CatalogLabels>)->ServiceResult<()> {
        super::validate_catalog_labels(&group,labels.as_ref())?;
        let exists = {
            let groups = self.groups.read().await;
            groups.contains_key(&group.id)
        };
        if exists { return Err(ServiceError::Conflict("Group identity already exists".into())); }
        // A create admits the full target set when the new Group is public.
        let ids = super::memory_admission::admission_ids_for(None, &group);
        let _held = self.admit(&ids).await?;
        let mut groups=self.groups.write().await;
        if groups.contains_key(&group.id) {return Err(ServiceError::Conflict("Group identity already exists".into()));}
        let mut cards=self.card_templates.write().await;
        super::card_template::update_memory_template(&mut cards,&group);
        if let Some(labels)=labels {self.catalog_labels.write().await.insert(group.id.clone(),labels);}
        groups.insert(group.id.clone(),group);
        Ok(())
    }

    async fn patch_mutable_fields(
        &self,
        id: &str,
        patch: GroupMutableFieldsPatch,
    ) -> ServiceResult<()> {
        if patch.visibility.is_some() {
            // Visibility may newly admit Bots, so this patch shares the
            // versioned commit and its Bot gate. Other patches keep the
            // legacy direct write.
            let current = {
                let groups = self.groups.read().await;
                groups
                    .get(id)
                    .cloned()
                    .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?
            };
            return self
                .commit_eventful_mutation_with_snapshot(CommitGroupEventfulMutation {
                    group_id: id.to_string(),
                    expected_version: current.version,
                    mutated_at_ms: super::memory_admission::unix_millis(),
                    mutation: GroupEventfulMutation::PatchMutableFields(patch),
                    event: None,
                })
                .await
                .map(|_| ());
        }
        let mut groups = self.groups.write().await;
        let group = groups
            .get_mut(id)
            .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?;
        let mut cards = self.card_templates.write().await;
        super::validate_catalog_labels(group,patch.catalog_labels.as_ref())?;
        let updates_card = patch.label.is_some() || patch.context.is_some() || patch.catalog_labels.is_some();
        if let Some(labels)=patch.catalog_labels { self.catalog_labels.write().await.insert(id.into(),labels); }
        if let Some(label) = patch.label {
            group.label = Some(label);
        }
        if let Some(context) = patch.context {
            group.context = Some(context);
        }
        if updates_card {
            super::card_template::update_memory_template(&mut cards, group);
        }
        if let Some(opening_message) = patch.opening_message {
            group.opening_message = opening_message;
        }
        if let Some(visibility) = patch.visibility {
            group.visibility = visibility;
        }
        if let Some(delivery) = patch.default_bot_final_delivery {
            group
                .routing_policy
                .get_or_insert_with(Default::default)
                .default_bot_final_delivery = delivery;
        }
        if let Some(mode) = patch.human_mention_notify_mode {
            group.human_mention_notify_mode = mode;
        }
        group.updated_at = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|duration| duration.as_millis() as u64)
            .unwrap_or(0);
        Ok(())
    }

    async fn get(&self, id: &str) -> Option<DomainGroup> {
        let groups = self.groups.read().await;
        groups.get(id).cloned()
    }

    async fn add_message(&self, id: &str, message: GroupMessage) -> ServiceResult<()> {
        let mut groups = self.groups.write().await;
        let group = groups
            .get_mut(id)
            .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?;

        // Update timestamp
        group.updated_at = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);

        group.messages.push(message);
        Ok(())
    }

    async fn add_participant(&self, id: &str, participant: Participant) -> ServiceResult<()> {
        self.add_member(id, participant, true).await
    }

    async fn add_participant_with_visibility_guard(
        &self,
        id: &str,
        participant: Participant,
        actor_is_public: bool,
    ) -> ServiceResult<()> {
        self.add_member(id, participant, actor_is_public).await
    }

    async fn remove_participant(&self, group_id: &str, bot_uuid: &str) -> ServiceResult<()> {
        let mut groups = self.groups.write().await;
        let group = groups
            .get_mut(group_id)
            .ok_or_else(|| ServiceError::GroupNotFound(group_id.to_string()))?;

        let initial_len = group.participants.len();
        group.participants.retain(|p| p.bot_uuid != bot_uuid);

        if group.participants.len() == initial_len {
            return Err(ServiceError::ParticipantNotFound(bot_uuid.to_string()));
        }

        group.updated_at = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        Ok(())
    }

    async fn update_participant_mode(
        &self,
        id: &str,
        actor_id: &str,
        mode: ParticipantMode,
    ) -> ServiceResult<()> {
        let mut groups = self.groups.write().await;
        let group = groups
            .get_mut(id)
            .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?;

        let participant = group
            .participants
            .iter_mut()
            .find(|p| p.bot_uuid == actor_id)
            .ok_or_else(|| ServiceError::BotNotFound(actor_id.to_string()))?;

        // Idempotent: skip if already at the desired mode.
        if participant.effective_mode() == mode {
            return Ok(());
        }
        participant.mode = Some(mode);
        group.updated_at = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        debug!(group_id = %id, actor_id = %actor_id, ?mode, "Participant mode updated");
        Ok(())
    }

    async fn update_participant_message_view_scope(
        &self,
        id: &str,
        actor_id: &str,
        message_view_scope: MessageViewScope,
    ) -> ServiceResult<()> {
        let mut groups = self.groups.write().await;
        let group = groups
            .get_mut(id)
            .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?;
        let participant = group
            .participants
            .iter_mut()
            .find(|participant| participant.bot_uuid == actor_id)
            .ok_or_else(|| ServiceError::ParticipantNotFound(actor_id.to_string()))?;
        if !message_view_scope.is_valid_for(participant.actor_kind) {
            return Err(ServiceError::InvalidOperation {
                message: "Bot participants must use full message_view_scope".to_string(),
                request_id: None,
            });
        }
        participant.message_view_scope = message_view_scope;
        group.updated_at = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|duration| duration.as_millis() as u64)
            .unwrap_or(0);
        Ok(())
    }

    async fn update_label(&self, id: &str, label: Option<String>) -> ServiceResult<()> {
        let mut groups = self.groups.write().await;
        let group = groups
            .get_mut(id)
            .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?;

        let mut cards = self.card_templates.write().await;
        group.label = label;
        super::card_template::update_memory_template(&mut cards, group);
        group.updated_at = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        Ok(())
    }

    async fn update_status(&self, id: &str, status: GroupStatus) -> ServiceResult<()> {
        let mut groups = self.groups.write().await;
        let group = groups
            .get_mut(id)
            .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?;

        group.status = status;
        group.updated_at = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        Ok(())
    }

    async fn delete(&self, id: &str) -> ServiceResult<Option<DomainGroup>> {
        let mut groups = self.groups.write().await;
        let mut cards = self.card_templates.write().await;
        cards.remove(id);
        self.catalog_labels.write().await.remove(id);
        Ok(groups.remove(id))
    }

    async fn list(&self) -> Vec<DomainGroup> {
        self.list_paginated(0, u64::MAX).await
    }

    async fn list_paginated(&self, offset: u64, limit: u64) -> Vec<DomainGroup> {
        let groups = self.groups.read().await;
        let mut ordered = groups.values().cloned().collect::<Vec<_>>();
        DomainGroup::sort_by_updated_at_desc(&mut ordered);
        ordered
            .into_iter()
            .skip(offset as usize)
            .take(limit as usize)
            .collect()
    }

    async fn find_by_participant(&self, bot_uuid: &str) -> Vec<DomainGroup> {
        let groups = self.groups.read().await;
        groups
            .values()
            .filter(|g| g.participants.iter().any(|p| p.bot_uuid == bot_uuid))
            .cloned()
            .collect()
    }

    async fn find_by_participant_filtered(
        &self,
        bot_uuid: &str,
        kind: Option<GroupKind>,
        label_query: Option<&str>,
    ) -> Vec<DomainGroup> {
        let label_query = label_query.map(str::trim).filter(|q| !q.is_empty());
        let label_query_lower = label_query.map(str::to_lowercase);
        let groups = self.groups.read().await;
        groups
            .values()
            .filter(|g| g.participants.iter().any(|p| p.bot_uuid == bot_uuid))
            .filter(|g| kind.is_none_or(|kind| g.group_kind == kind))
            .filter(|g| {
                label_query_lower
                    .as_deref()
                    .is_none_or(|q| g.label.as_deref().unwrap_or("").to_lowercase().contains(q))
            })
            .cloned()
            .collect()
    }

    async fn count(&self) -> u64 {
        let groups = self.groups.read().await;
        groups.len() as u64
    }

    async fn count_by_kind(&self, kind: Option<GroupKind>) -> u64 {
        let groups = self.groups.read().await;
        match kind {
            None => groups.len() as u64,
            Some(kind) => groups.values().filter(|g| g.group_kind == kind).count() as u64,
        }
    }

    async fn count_by_participant(&self, bot_uuid: &str) -> u64 {
        let groups = self.groups.read().await;
        groups
            .values()
            .filter(|g| g.participants.iter().any(|p| p.bot_uuid == bot_uuid))
            .count() as u64
    }

    async fn find_by_participant_paginated(
        &self,
        bot_uuid: &str,
        offset: u64,
        limit: u64,
    ) -> Vec<DomainGroup> {
        let groups = self.groups.read().await;
        let mut ordered = groups
            .values()
            .filter(|g| g.participants.iter().any(|p| p.bot_uuid == bot_uuid))
            .cloned()
            .collect::<Vec<_>>();
        DomainGroup::sort_by_updated_at_desc(&mut ordered);
        ordered
            .into_iter()
            .skip(offset as usize)
            .take(limit as usize)
            .collect()
    }

    async fn list_paginated_by_kind(
        &self,
        kind: Option<GroupKind>,
        offset: u64,
        limit: u64,
    ) -> Vec<DomainGroup> {
        let groups = self.groups.read().await;
        let mut ordered = groups
            .values()
            .filter(|g| kind.is_none_or(|k| g.group_kind == k))
            .cloned()
            .collect::<Vec<_>>();
        DomainGroup::sort_by_updated_at_desc(&mut ordered);
        ordered
            .into_iter()
            .skip(offset as usize)
            .take(limit as usize)
            .collect()
    }

    async fn update_visibility(&self, id: &str, visibility: &str) -> ServiceResult<()> {
        let current = {
            let groups = self.groups.read().await;
            groups
                .get(id)
                .cloned()
                .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?
        };
        self.commit_eventful_mutation_with_snapshot(CommitGroupEventfulMutation {
            group_id: id.to_string(),
            expected_version: current.version,
            mutated_at_ms: super::memory_admission::unix_millis(),
            mutation: GroupEventfulMutation::PatchMutableFields(GroupMutableFieldsPatch {
                visibility: Some(visibility.to_string()),
                ..Default::default()
            }),
            event: None,
        })
        .await
        .map(|_| ())
    }

    async fn count_filtered(
        &self,
        kind: Option<GroupKind>,
        visibility: Option<&str>,
        label: Option<&str>,
    ) -> u64 {
        let groups = self.groups.read().await;
        groups
            .values()
            .filter(|g| kind.is_none_or(|k| g.group_kind == k))
            .filter(|g| visibility.is_none_or(|v| g.visibility == v))
            .filter(|g| {
                label
                    .map(str::trim)
                    .filter(|l| !l.is_empty())
                    .is_none_or(|l| {
                        g.label
                            .as_deref()
                            .unwrap_or("")
                            .to_lowercase()
                            .contains(&l.to_lowercase())
                    })
            })
            .count() as u64
    }

    async fn list_paginated_filtered(
        &self,
        offset: u64,
        limit: u64,
        kind: Option<GroupKind>,
        visibility: Option<&str>,
        label: Option<&str>,
    ) -> Vec<DomainGroup> {
        let groups = self.groups.read().await;
        let mut filtered: Vec<DomainGroup> = groups
            .values()
            .filter(|g| kind.is_none_or(|k| g.group_kind == k))
            .filter(|g| visibility.is_none_or(|v| g.visibility == v))
            .filter(|g| {
                label
                    .map(str::trim)
                    .filter(|l| !l.is_empty())
                    .is_none_or(|l| {
                        g.label
                            .as_deref()
                            .unwrap_or("")
                            .to_lowercase()
                            .contains(&l.to_lowercase())
                    })
            })
            .cloned()
            .collect();
        DomainGroup::sort_by_updated_at_desc(&mut filtered);
        filtered
            .into_iter()
            .skip(offset as usize)
            .take(limit as usize)
            .collect()
    }

    async fn find_dm_by_pair_key(&self, dm_pair_key: &str) -> Option<DomainGroup> {
        let groups = self.groups.read().await;
        groups
            .values()
            .find(|g| {
                g.group_kind == GroupKind::Dm && g.dm_pair_key.as_deref() == Some(dm_pair_key)
            })
            .cloned()
    }

    async fn insert_dm_group_if_absent(&self, group: DomainGroup) -> ServiceResult<bool> {
        let pair_key = group.dm_pair_key.clone().ok_or_else(|| {
            ServiceError::InternalError(
                "insert_dm_group_if_absent requires group.dm_pair_key".to_string(),
            )
        })?;
        let mut groups = self.groups.write().await;
        if groups
            .values()
            .any(|g| g.group_kind == GroupKind::Dm && g.dm_pair_key.as_deref() == Some(&pair_key))
        {
            return Ok(false);
        }
        groups.insert(group.id.clone(), group);
        Ok(true)
    }

    async fn read_human_notify_policy(
        &self,
        group_id: &str,
    ) -> ServiceResult<Option<GroupHumanNotifyPolicy>> {
        // One read-lock acquisition; copy mode/driver before releasing it so
        // the policy read never depends on cache state.
        let groups = self.groups.read().await;
        let Some(group) = groups.get(group_id) else {
            return Ok(None);
        };
        Ok(Some(GroupHumanNotifyPolicy {
            mode: group.human_mention_notify_mode,
            driver_bot_id: group.driver_bot.clone(),
        }))
    }

    async fn read_authorization_snapshot(
        &self,
        group_id: &str,
    ) -> ServiceResult<Option<GroupAuthorizationSnapshot>> {
        // Memory projects from the CURRENT state, so a second store
        // instance always observes the just-committed value.
        let groups = self.groups.read().await;
        let env = bcs_config::resolve_env_str();
        Ok(groups
            .get(group_id)
            .map(|group| super::authorization_snapshot::memory_snapshot(env, group)))
    }

    async fn message_count(&self, id: &str) -> ServiceResult<usize> {
        let counts = self.message_counts.read().await;
        Ok(counts.get(id).copied().unwrap_or(0))
    }

    async fn increment_message_count(&self, id: &str) -> ServiceResult<()> {
        let mut counts = self.message_counts.write().await;
        *counts.entry(id.to_string()).or_insert(0) += 1;
        Ok(())
    }

    async fn reset_message_count(&self, id: &str) -> ServiceResult<()> {
        let mut counts = self.message_counts.write().await;
        counts.insert(id.to_string(), 0);
        Ok(())
    }
}

#[path = "memory_builder.rs"]
pub mod builder;
pub use builder::GroupBuilder;

#[path = "memory_mutation.rs"]
mod mutation;

use mutation::apply_memory_group_mutation;

#[cfg(test)]
#[path = "memory_tests.rs"]
mod tests;

#[cfg(test)]
#[path = "memory_card_tests.rs"]
mod card_tests;
