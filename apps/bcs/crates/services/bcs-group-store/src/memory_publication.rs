use super::MemoryGroupRepo;
use bcs_service_api::{Group, GroupKind, ServiceResult, types::GroupPublicationSnapshot};

/// Effective switch value of an upsert-style replace: an explicitly true
/// incoming value wins (already validated against the incoming state);
/// an omitted (false) value preserves the stored switch only while the row
/// stays a publishable public normal group, and clears otherwise.
pub(super) fn memory_preserve_support_on_replace(
    stored: Option<&Group>,
    incoming: &Group,
) -> bool {
    incoming.support_a2a
        || stored.is_some_and(|stored| {
            stored.support_a2a
                && incoming.group_kind == GroupKind::Normal
                && incoming.visibility == "public"
        })
}

impl MemoryGroupRepo {
    /// Project the publication snapshot of a group that still exists. The
    /// caller holds the groups read lock while we read the matching labels.
    pub(super) async fn memory_read_publication_snapshot(
        &self,
        group: &Group,
    ) -> ServiceResult<Option<GroupPublicationSnapshot>> {
        let labels = self
            .catalog_labels
            .read()
            .await
            .get(&group.id)
            .cloned()
            .unwrap_or_default();
        let env = bcs_config::resolve_env_str();
        Ok(Some(GroupPublicationSnapshot {
            env,
            group_id: group.id.clone(),
            group_kind: group.group_kind,
            group_strategy: group.group_strategy,
            status: group.status,
            record_status: group.record_status.clone(),
            visibility: group.visibility.clone(),
            support_a2a: group.support_a2a,
            label: group.label.clone(),
            catalog_labels: labels,
        }))
    }

}
