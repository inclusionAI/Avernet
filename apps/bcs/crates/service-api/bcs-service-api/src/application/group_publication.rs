//! Group A2A publication read use case (group A2A publication spec §3/§4).
//!
//! The anonymous public Card projection consumes THIS application
//! contract, never a core or repository read: it judges effective
//! publication from the authoritative same-statement snapshot and translates store or decode failures
//! into a dependency fault. The HTTP boundary maps `NotPublished` to 404
//! and `DependencyUnavailable` to 503 — never the other way round.

use crate::types::catalog_labels::CatalogLabels;

/// Transport-independent projection facts of one effectively published
/// group. Carries no Card template, no context and no members; the shared
/// HTTP wire encoder derives the public Card from these facts plus the
/// trusted public base.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PublishedGroup {
    pub group_id: String,
    /// Display name; possibly blank, the wire projection falls back to the
    /// group ID (spec §4).
    pub display_name: String,
    /// Catalog labels for the directory writer; the public HTTP Card never
    /// serializes them.
    pub labels: CatalogLabels,
}

/// Application contract of the two published outcomes (spec §3 table):
/// only `NotPublished` means withdraw; `DependencyUnavailable` never withdraws.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PublicationError {
    /// Authoritative not-published decision, including confirmed absence.
    NotPublished,
    /// Authoritative read, decode or dependency fault: the caller must
    /// answer 503 and must not fake a 404 or touch catalog state.
    DependencyUnavailable(String),
}

#[async_trait::async_trait]
pub trait GroupPublicationService: Send + Sync {
    /// Judge effective publication for one group ID: normal collaboration group ∧ `public` ∧ `support_a2a` ∧ qualified
    /// ID ∧ `record_status=active` ∧ lifecycle `Active` or `Completed`,
    /// all on the committed authoritative read plane. Never reads Runner
    /// or Fuse health.
    async fn published(
        &self,
        group: &str,
    ) -> Result<PublishedGroup, PublicationError>;
}
