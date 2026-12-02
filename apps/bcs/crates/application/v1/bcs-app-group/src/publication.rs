//! Group A2A publication read use case (group A2A publication spec §3/§4).
//!
//! The eligibility predicate is fixed HERE: any unrecognized enum value
//! or corrupted raw data on the authoritative snapshot is a dependency
//! fault, and the path never consults a display cache, a Runner, or a
//! Fuse receipt.

use super::*;

use bcs_service_api::application::group_publication::{
    GroupPublicationService, PublishedGroup, PublicationError,
};

/// Reads the authoritative publication snapshot through the Group Core
/// contract and fixes the effective-publication predicate on it.
pub struct GroupPublicationServiceImpl {
    groups: Arc<dyn GroupCoreService>,
}

impl GroupPublicationServiceImpl {
    pub fn new(groups: Arc<dyn GroupCoreService>) -> Self {
        Self { groups }
    }
}

#[async_trait]
impl GroupPublicationService for GroupPublicationServiceImpl {
    async fn published(&self, group: &str) -> Result<PublishedGroup, PublicationError> {
        // Read the committed group, not the display cache or Fuse.
        let snapshot = self
            .groups
            .read_publication_snapshot(group)
            .await
            .map_err(|error| PublicationError::DependencyUnavailable(error.to_string()))?;
        let Some(snapshot) = snapshot else {
            return Err(PublicationError::NotPublished);
        };
        if snapshot.group_id != group || snapshot.group_kind != GroupKind::Normal {
            return Err(PublicationError::NotPublished);
        }
        // Decode-validity precedes every publication gate: an unrecognized
        // enum value or drifted raw datum on the authoritative row is a
        // dependency fault for the WHOLE row, never shadowed by a gate into
        // a fake 404 (spec §3 table; 禁止缺省兜底的兼容展示解码).
        match snapshot.visibility.as_str() {
            "public" | "private" => {}
            other => {
                return Err(PublicationError::DependencyUnavailable(format!(
                    "stored Group has unsupported visibility '{other}'"
                )))
            }
        }
        match snapshot.record_status.as_str() {
            "active" | "provisioning" | "deleted" => {}
            other => {
                return Err(PublicationError::DependencyUnavailable(format!(
                    "stored Group has unsupported record_status '{other}'"
                )))
            }
        }
        // The effective publication gates order by cheapest authoritative
        // fact first; none reads Runner or Fuse health (spec §3).
        if snapshot.visibility != "public" || !snapshot.support_a2a {
            return Err(PublicationError::NotPublished);
        }
        // Historical public normal rows were backfilled to `true`; an
        // unaddressable ID still cannot serve a public Card URL, and no
        // lossy transcoding of the old ID opens new operations here.
        if !bcs_service_api::types::is_supported_a2a_group_id(&snapshot.group_id) {
            return Err(PublicationError::NotPublished);
        }
        if snapshot.record_status != "active" {
            return Err(PublicationError::NotPublished);
        }
        match snapshot.status {
            bcs_service_api::GroupStatus::Active | bcs_service_api::GroupStatus::Completed => {}
            bcs_service_api::GroupStatus::Closed
            | bcs_service_api::GroupStatus::Error
            | bcs_service_api::GroupStatus::Inactive => {
                return Err(PublicationError::NotPublished)
            }
        }
        Ok(PublishedGroup {
            group_id: snapshot.group_id,
            display_name: snapshot.label.clone().unwrap_or_default(),
            labels: snapshot.catalog_labels,
        })
    }
}
