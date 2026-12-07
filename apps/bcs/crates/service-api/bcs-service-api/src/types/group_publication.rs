use crate::types::catalog_labels::CatalogLabels;

/// Manual-enable ID whitelist (group A2A publication spec §3 地址限制):
/// ASCII `[A-Za-z0-9_-]{1,64}` over raw bytes. The candidate is used
/// verbatim — no trimming, no percent-decoding, no renaming — and helper
/// characters like `/`, `%`, `.`, whitespace, or non-ASCII bytes never
/// qualify.
pub fn is_supported_a2a_group_id(group_id: &str) -> bool {
    (1..=64).contains(&group_id.len())
        && group_id.bytes().all(|byte| {
            byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-'
        })
}

/// Validate an explicit create-time opt-in before provisioning any side effects.
/// An omitted ID is checked by the application once it has generated the ID.
pub fn validate_a2a_group_enable(
    kind: crate::types::GroupKind, visibility: &str, id: Option<&str>,
) -> Result<(), String> {
    if kind != crate::types::GroupKind::Normal || visibility != "public" {
        return Err("support_a2a requires a public normal collaboration group".into());
    }
    if let Some(id) = id.filter(|id| !is_supported_a2a_group_id(id)) {
        return Err(format!("group_a2a_id_unsupported: Group id '{id}' must be ASCII [A-Za-z0-9_-] and 1..=64 bytes"));
    }
    Ok(())
}

/// Current committed facts needed to decide publication.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GroupPublicationSnapshot {
    pub env: String,
    pub group_id: String,
    pub group_kind: crate::types::GroupKind,
    pub group_strategy: crate::types::GroupStrategy,
    pub status: crate::types::GroupStatus,
    pub record_status: String,
    pub visibility: String,
    /// Whether the group is configured as an A2A Agent.
    pub support_a2a: bool,
    /// Display name; the Card projection falls back to the group ID.
    pub label: Option<String>,
    pub catalog_labels: CatalogLabels,
}
