//! Private failure/abort notification. The terminal Run transaction is the only producer.
use async_trait::async_trait;
use serde::{Deserialize, Serialize};
use crate::{RunResultCommand, RunResultPath, ServiceResult};

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RunResultStatus { Pending, Delivered, Skipped, Failed, Unknown }

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RunResultProgress {
    pub path: Option<RunResultPath>,
    /// Written before Direct IO. On takeover, this means unknown, never retry.
    pub sending: bool,
    pub attempts: u32,
    pub next_attempt_at_ms: u64,
    pub delivery_id: Option<String>,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct RunResultCheckpoint {
    pub command: RunResultCommand,
    pub progress: RunResultProgress,
    pub status: RunResultStatus,
    pub lease_owner: Option<String>,
    pub lease_token: i64,
    pub lease_until_ms: Option<u64>,
}

#[derive(Clone, Debug)]
pub enum RunResultUpdate {
    /// Freeze path before the first call, count subsequent calls on that same path.
    Begin(RunResultPath),
    /// For Direct this requires proof the recipient could not have received it.
    Retry { at_ms: u64 },
    Queued { delivery_id: String },
    Delivered,
    Ineligible,
    Conflict,
    Rejected,
    Unknown,
    Expired,
}

/// A single pending index also contains in-flight work. Callers advance the
/// cursor over leased/backed-off rows without claiming them. All writes compare
/// the original token, owner, expiry and progress. A final update closes the lease.
#[async_trait]
pub trait RunResultRepoPort: Send + Sync {
    async fn get_result(&self, run_id: &str) -> ServiceResult<Option<RunResultCheckpoint>>;
    /// Exclusive cursor, at most 32 (run_id, earliest_claim_ms) pairs.
    async fn pending_results(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<(String, u64)>>;
    async fn claim_result(&self, run_id: &str, owner: String, now: u64, until: u64)
        -> ServiceResult<Option<RunResultCheckpoint>>;
    /// Return the updated checkpoint, or None when a competing write won.
    async fn advance_result(&self, claim: &RunResultCheckpoint, update: RunResultUpdate, now: u64)
        -> ServiceResult<Option<RunResultCheckpoint>>;
}

impl RunResultCheckpoint {
    pub fn new(command: RunResultCommand) -> Self {
        Self {
            command, progress: RunResultProgress::default(), status: RunResultStatus::Pending,
            lease_owner: None, lease_token: 0, lease_until_ms: None,
        }
    }
}
