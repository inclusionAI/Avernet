//! Bot-owned A2A configuration; no credentials or SDK/framework types.
use async_trait::async_trait;
pub use crate::types::a2a_bot::*;
use crate::ServiceResult;

/// Bounded snapshot for generating a Card from an existing Provider Bot.
/// The raw bot_info is deliberately opaque; this repository never normalizes it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GeneratedCardSource {
    pub bot_uuid: String,
    pub provider_id: String,
    pub provider_bot_ref: String,
    /// Raw nullable affiliation columns are fenced and never repaired by backfill.
    pub stored_provider_id: Option<String>,
    pub stored_provider_bot_ref: Option<String>,
    pub stored_connection_mode: Option<String>,
    /// Effective mode; legacy binding-only rows may have no stored mode.
    pub connection_mode: crate::bot_provider::BotConnectionMode,
    pub name: String,
    pub bot_info: Option<String>,
    pub revision: u64,
}

/// Current live Bot catalog data, independent of whether an AgentCard exists.
/// The Card is optional; an absent Bot is represented by the outer Option.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CatalogCardSnapshot {
    pub agent_card: Option<serde_json::Value>,
    pub catalog_labels: crate::types::catalog_labels::CatalogLabels,
}

#[async_trait]
pub trait A2aCatalogRepoPort: Send + Sync {
    /// Read Card and labels from the same live row, including Bots without a Card.
    /// Invalid non-null Card/labels are errors; SQL NULL labels are an empty map.
    async fn catalog_snapshot(&self, bot_uuid: &str) -> ServiceResult<Option<CatalogCardSnapshot>>;
}

#[async_trait]
pub trait A2aBotRepoPort: Send + Sync {
    /// Exact live Provider Bot in this environment. Nonempty Bot affiliation
    /// takes precedence; absent Provider ID falls back to an active binding,
    /// without overriding a conflicting nonempty Bot reference. Gateway always
    /// requires that binding; canonical Plugin membership does not.
    /// Does not read or decode any existing Card, URL or credentials.
    async fn generated_card_source(&self, _provider_id: &str, _bot_uuid: &str) -> ServiceResult<Option<GeneratedCardSource>> {
        Err(crate::ServiceError::InternalError("generated Card source unavailable".into()))
    }
    /// Replace only agent_card and increment revision, with a CAS fence on
    /// binding (for Gateway or legacy fallback), raw affiliation/mode, revision
    /// and raw profile. False on conflict; no affiliation columns are updated.
    async fn write_generated_card(&self, _source: &GeneratedCardSource, _card: &serde_json::Value) -> ServiceResult<bool> {
        Err(crate::ServiceError::InternalError("generated Card write unavailable".into()))
    }
    /// At most 256 identities, undeleted rows in this environment only. Does
    /// not expose credentials, selected routes or management metadata.
    async fn cards_for_bots(&self, bot_uuids: &[String]) -> ServiceResult<std::collections::BTreeMap<String, serde_json::Value>>;
    /// Absent key: legacy Bot. None value: A2A Bot whose Card does not match.
    /// Text query matches the local BCS display name/ID or Card text; skill
    /// selectors always use Card skills. Local display names remain discoverable.
    /// Only matching Cards load their full payload; never fall back to legacy
    /// capabilities for a nonmatching A2A Bot.
    async fn discovery_cards(&self, bot_uuids: &[String], query: Option<&str>, skills: &[String])
        -> ServiceResult<std::collections::BTreeMap<String, Option<serde_json::Value>>>;
    async fn get(&self, bot_uuid: &str) -> ServiceResult<Option<A2aBotRecord>>;
    /// Up to 256 requested IDs. Absent rows are non-A2A; invalid A2A rows
    /// remain present with ready=false so callers cannot fall back to webhook.
    async fn availability_many(&self, bot_uuids: &[String]) -> ServiceResult<Vec<A2aBotAvailability>>;
    /// Replace all configuration atomically on an existing, active Provider Bot.
    /// revision must be expected_revision + 1. False means stale/absent binding.
    async fn compare_and_set_with_visibility(&self,record:&A2aBotRecord,expected:u64,visibility:Option<A2aRegistrationVisibility>)->ServiceResult<bool> {
        if visibility.is_some() { return Err(crate::ServiceError::InternalError("visibility update unavailable".into())); }
        self.compare_and_set(record,expected).await
    }
    async fn compare_and_set(&self, record: &A2aBotRecord, expected_revision: u64) -> ServiceResult<bool>;
    /// Atomic explicit replacement, incrementing the stored revision internally.
    /// Returns this write's committed snapshot; never reads back a subsequent writer.
    async fn replace(&self, record: &A2aBotRecord) -> ServiceResult<A2aBotRecord>;
    /// Reapplies the Card projection to generic Bot columns without changing
    /// the committed Card, source URL or revision. Revision fencing prevents a
    /// stale refresh from overwriting a newer Card's derived fields.
    async fn synchronize_card_projection(&self, record: &A2aBotRecord) -> ServiceResult<()>;
    /// Bounded keyset page of URL-backed Cards, at most 16 full snapshots.
    /// Inline Cards are excluded; callers keep their refresh-round cursor.
    async fn get_by_name(&self, provider_id:&str, name:&str)->ServiceResult<Option<A2aBotRecord>>;
    /// Exact, case-sensitive source extension agentId in one Provider; never a global lookup.
    async fn get_by_provider_ref(&self, provider_id:&str, provider_bot_ref:&str)->ServiceResult<Option<A2aBotRecord>>;
    async fn refreshable(&self, after_bot_uuid: Option<&str>, limit: u32) -> ServiceResult<Vec<A2aBotRecord>>;
    /// Bounded keyset page of every A2A Card in this environment, URL-backed
    /// or inline, ordered by bot UUID; at most 100 rows. Rows are decoded one
    /// by one, so a damaged row is reported without failing the page.
    async fn cards_page(&self, _after_bot_uuid: Option<&str>, _limit: u32) -> ServiceResult<Vec<A2aCardPageEntry>> {
        Err(crate::ServiceError::InternalError("A2A Card paging unavailable".into()))
    }
    /// Reconcile write: replace only the Card document and bump its revision,
    /// in one statement fenced by the Provider binding and expected revision.
    /// Visibility, status, labels and the Bot projection are left as stored.
    /// `false` when the binding or revision no longer matches.
    async fn rewrite_card_document(&self, _record: &A2aBotRecord, _expected_revision: u64) -> ServiceResult<bool> {
        Err(crate::ServiceError::InternalError("A2A Card rewrite unavailable".into()))
    }
}

/// One row of a reconcile page. `record` is the decode error when the stored
/// row cannot be read, so the caller can report it and move past it.
#[derive(Clone, Debug, PartialEq)]
pub struct A2aCardPageEntry {
    pub bot_uuid: String,
    pub record: Result<A2aBotRecord, String>,
}
