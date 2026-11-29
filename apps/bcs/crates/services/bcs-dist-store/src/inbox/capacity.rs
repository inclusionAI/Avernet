//! Per-request and per-document physical size limits.
//!
//! The MVP no longer keeps a shard-wide admission ledger.  Capacity observations
//! therefore describe only limits that are still enforced on an individual
//! Inbox record; historical admission counts are intentionally unavailable.

/// Diagnostic shape kept for API compatibility.  The fields that represented a
/// shard-wide retained-history budget are no longer populated by the provider.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RetentionCapacityObservation {
    pub charged_history_entries: u64,
    pub history_entries_remaining: u64,
    pub history_bytes_remaining: u64,
    pub normal_entries_remaining: u64,
    pub normal_bytes_remaining: u64,
    pub session_reservations_remaining: u64,
    pub distinct_sessions_remaining: u64,
    pub minimum_inbox_entries_remaining: u64,
    pub minimum_inbox_bytes_remaining: u64,
    pub minimum_normal_inbox_entries_remaining: u64,
    pub minimum_normal_inbox_bytes_remaining: u64,
    pub near_limit: bool,
}
