use async_trait::async_trait;

use crate::types::{
    EventActor, Group, GroupHumanNotifyPolicy, GroupKind, GroupMessage, GroupMutableFieldsPatch,
    GroupStatus, Participant, MessageViewScope, ParticipantMode, RoutingPolicy, ServiceError,
    ServiceResult, };

use super::AppendEventRecord;

#[derive(Debug, Clone)]
pub struct FinalizeGroupProvisioning {
    pub group_id: String,
    pub env: String,
    pub subscription_ids: Vec<String>,
    /// Ordered Event records. `group.created` must precede any initial
    /// `session.created` record that references it as causation.
    pub events: Vec<AppendEventRecord>,
    pub actor: EventActor,
    pub finalized_at_ms: u64,
}

#[derive(Debug, Clone)]
pub enum GroupEventfulMutation {
    PatchMutableFields(GroupMutableFieldsPatch),
    UpdateStatus(GroupStatus),
    AddParticipant {
        participant: Participant,
        actor_is_public: bool,
    },
    RemoveParticipant {
        actor_id: String,
    },
    UpdateParticipantMode {
        actor_id: String,
        mode: ParticipantMode,
    },
    UpdateParticipantMessageViewScope {
        actor_id: String,
        message_view_scope: MessageViewScope,
        mode: Option<ParticipantMode>,
    },
    UpdateRoutingPolicy(RoutingPolicy),
    Delete,
}

#[derive(Debug, Clone)]
pub struct CommitGroupEventfulMutation {
    pub group_id: String,
    pub expected_version: i32,
    pub mutated_at_ms: u64,
    pub mutation: GroupEventfulMutation,
    /// `None` only when Eventing is disabled. When present, the Event must be
    /// committed in the same transaction as the business mutation.
    pub event: Option<AppendEventRecord>,
}

/// Repository contract for group persistence implementations.
///
/// This is intentionally independent from `GroupCoreService`: repositories own
/// persistence and row/domain mapping, while the core service owns group
/// behavior and orchestration.
#[async_trait]
pub trait GroupRepoPort: Send + Sync {
    /// Read Group metadata and its stored template from one current snapshot,
    /// scoped to the repository environment. Never use the ordinary Group cache.
    /// None means the Group is absent; missing templates remain explicit in the
    /// snapshot. Query/JSON failures must propagate, never look like deletion.
    async fn read_card_snapshot(&self, _id: &str) -> ServiceResult<Option<crate::types::GroupCardSnapshot>> {
        Err(ServiceError::InternalError("Group Card snapshot reads are not configured".into()))
    }

    /// Read uncached metadata/participants and labels from one effective Group
    /// version. Concurrent version changes are retried at most three times;
    /// exhausted races and storage failures are errors, never mixed details.
    async fn read_detail_snapshot(&self, _id: &str) -> ServiceResult<Option<crate::types::GroupMutationSnapshot>> {
        Err(ServiceError::InternalError("Group detail snapshots are not configured".into()))
    }

    /// Process-local membership projection for Provider policy tightening.
    /// Persistent Provider stores enforce the equivalent condition atomically
    /// in their metadata UPDATE instead of issuing a separate Group read.
    async fn has_public_group_with_members(&self, _actor_ids: &[String]) -> ServiceResult<bool> {
        Err(ServiceError::InternalError("public group membership lookup is not configured".into()))
    }

    /// Atomic Group/template/labels write. Legacy upserts preserve labels.
    async fn upsert_with_catalog_labels(&self, group: Group, labels: Option<crate::types::catalog_labels::CatalogLabels>) -> ServiceResult<()> {
        if labels.is_some() { return Err(ServiceError::InternalError("catalog-label Group write unavailable".into())); }
        self.upsert(group).await
    }
    /// Create-only admission: reject an existing identity atomically, without
    /// replacing its management anchors, type, participants or catalog labels.
    /// Implementations must not emulate this using an exists check plus upsert.
    async fn create_with_catalog_labels(&self, _group: Group, _labels: Option<crate::types::catalog_labels::CatalogLabels>) -> ServiceResult<()> {
        Err(ServiceError::InternalError("atomic Group creation unavailable".into()))
    }
    async fn upsert(&self, group: Group) -> ServiceResult<()>;
    /// Atomically make a provisioning Group available, activate its pending
    /// inline subscriptions, and append the ordered creation Events.
    async fn finalize_provisioning(&self, command: FinalizeGroupProvisioning) -> ServiceResult<()> {
        let _ = command;
        Err(ServiceError::InvalidOperation {
            message: "Group provisioning finalization is not configured".to_string(),
            request_id: None,
        })
    }
    /// Capture labels within the mutation transaction/lock, including preserved
    /// labels when the PATCH omits them. Never implement as commit then read.
    async fn commit_eventful_mutation_with_snapshot(
        &self,
        _command: CommitGroupEventfulMutation,
    ) -> ServiceResult<crate::types::GroupMutationSnapshot> {
        Err(ServiceError::InternalError("Group mutation snapshots are not configured".into()))
    }

    /// Apply one already-authorized Group mutation with optimistic versioning.
    /// The returned Group is the committed post-mutation state; for Delete it
    /// is the terminal snapshot that was removed from normal reads.
    async fn commit_eventful_mutation(
        &self,
        command: CommitGroupEventfulMutation,
    ) -> ServiceResult<Group> {
        let _ = command;
        Err(ServiceError::InvalidOperation {
            message: "Eventful Group mutation is not configured".to_string(),
            request_id: None,
        })
    }
    async fn patch_mutable_fields(
        &self,
        id: &str,
        patch: GroupMutableFieldsPatch,
    ) -> ServiceResult<()>;
    async fn get(&self, id: &str) -> Option<Group>;
    async fn try_get(&self, id: &str) -> ServiceResult<Option<Group>> {
        Ok(self.get(id).await)
    }
    async fn add_message(&self, id: &str, message: GroupMessage) -> ServiceResult<()>;
    async fn add_participant(&self, id: &str, participant: Participant) -> ServiceResult<()>;
    /// Add a participant while atomically preserving the invariant that a
    /// public Group may contain only public Bot actors.
    async fn add_participant_with_visibility_guard(
        &self,
        id: &str,
        participant: Participant,
        actor_is_public: bool,
    ) -> ServiceResult<()> {
        let _ = actor_is_public;
        self.add_participant(id, participant).await
    }
    async fn remove_participant(&self, group_id: &str, bot_uuid: &str) -> ServiceResult<()>;
    async fn update_participant_mode(
        &self,
        group_id: &str,
        actor_id: &str,
        mode: ParticipantMode,
    ) -> ServiceResult<()>;
    async fn update_participant_message_view_scope(
        &self,
        group_id: &str,
        actor_id: &str,
        message_view_scope: MessageViewScope,
    ) -> ServiceResult<()>;
    async fn update_label(&self, id: &str, label: Option<String>) -> ServiceResult<()>;
    async fn update_status(&self, id: &str, status: GroupStatus) -> ServiceResult<()>;
    async fn delete(&self, id: &str) -> ServiceResult<Option<Group>>;
    async fn list(&self) -> Vec<Group>;
    /// List groups ordered by `updated_at` descending, then apply pagination.
    async fn list_paginated(&self, offset: u64, limit: u64) -> Vec<Group>;
    /// Find groups by participant. Return order is intentionally undefined;
    /// callers with externally visible ordering needs must sort explicitly.
    async fn find_by_participant(&self, bot_uuid: &str) -> Vec<Group>;
    async fn try_find_by_participant(&self, bot_uuid: &str) -> ServiceResult<Vec<Group>> {
        Ok(self.find_by_participant(bot_uuid).await)
    }
    async fn find_by_participant_filtered(
        &self,
        bot_uuid: &str,
        kind: Option<GroupKind>,
        label_query: Option<&str>,
    ) -> Vec<Group> {
        let label_query = label_query.map(str::trim).filter(|q| !q.is_empty());
        self.find_by_participant(bot_uuid)
            .await
            .into_iter()
            .filter(|group| kind.is_none_or(|kind| group.group_kind == kind))
            .filter(|group| {
                label_query.is_none_or(|q| {
                    group
                        .label
                        .as_deref()
                        .unwrap_or("")
                        .to_lowercase()
                        .contains(&q.to_lowercase())
                })
            })
            .collect()
    }
    async fn count(&self) -> u64;
    async fn count_by_participant(&self, bot_uuid: &str) -> u64;
    /// Find groups by participant ordered by `updated_at` descending, then
    /// apply pagination.
    async fn find_by_participant_paginated(
        &self,
        bot_uuid: &str,
        offset: u64,
        limit: u64,
    ) -> Vec<Group>;
    async fn message_count(&self, id: &str) -> ServiceResult<usize>;
    async fn increment_message_count(&self, id: &str) -> ServiceResult<()>;
    async fn reset_message_count(&self, id: &str) -> ServiceResult<()>;
    async fn count_by_kind(&self, kind: Option<GroupKind>) -> u64;
    /// List groups filtered by kind, ordered by `updated_at` descending, then
    /// apply pagination.
    async fn list_paginated_by_kind(
        &self,
        kind: Option<GroupKind>,
        offset: u64,
        limit: u64,
    ) -> Vec<Group>;
    async fn find_dm_by_pair_key(&self, dm_pair_key: &str) -> Option<Group>;
    async fn insert_dm_group_if_absent(&self, group: Group) -> ServiceResult<bool>;

    /// Update group visibility ("public" or "private").
    async fn update_visibility(&self, id: &str, visibility: &str) -> ServiceResult<()>;

    /// List groups filtered by kind, visibility, and label substring.
    /// Results are ordered by `updated_at` descending with pagination.
    async fn list_paginated_filtered(
        &self,
        offset: u64,
        limit: u64,
        kind: Option<GroupKind>,
        visibility: Option<&str>,
        label: Option<&str>,
    ) -> Vec<Group>;

    /// Count groups matching the given filters.
    async fn count_filtered(
        &self,
        kind: Option<GroupKind>,
        visibility: Option<&str>,
        label: Option<&str>,
    ) -> u64;

    /// Read the Group human-mention notify policy. Fail-closed default that
    /// production Group Core/Store implementations override in Task 2.
    ///
    /// This is a scoped, transport-neutral policy read. `None` means Group
    /// not found; storage or enum parsing errors return `Err`. It must not
    /// call cache-first `get`/`try_get` or load participants/Session state.
    async fn read_human_notify_policy(
        &self,
        _group_id: &str,
    ) -> ServiceResult<Option<GroupHumanNotifyPolicy>> {
        Err(ServiceError::InternalError(
            "current Group human-notify policy read is not implemented".to_string(),
        ))
    }

    /// Read the Group's authorization-fact snapshot (spec §8.3).
    ///
    /// `Ok(None)` means Group not found. This is a strict read
    /// against the MASTER data source: implementations must NOT
    /// consult an ordinary `try_get` display cache and must NOT
    /// fall back to that cache on a read failure. A storage or
    /// decoding failure is always `Err`. The default keeps
    /// unconfigured repository implementations fail-closed.
    async fn read_authorization_snapshot(
        &self,
        _group_id: &str,
    ) -> ServiceResult<Option<crate::types::authorization_snapshot::GroupAuthorizationSnapshot>>
    {
        Err(ServiceError::InternalError(
            "Group authorization snapshot reads are not implemented".to_string(),
        ))
    }

    /// Current group and catalog labels in one authoritative read. Only a
    /// missing group returns None; read/decoding errors must never withdraw a card.
    async fn read_publication_snapshot(
        &self,
        _group_id: &str,
    ) -> ServiceResult<Option<crate::types::group_publication::GroupPublicationSnapshot>>
    {
        Err(ServiceError::InternalError(
            "Group publication snapshot reads are not configured".to_string(),
        ))
    }
}
