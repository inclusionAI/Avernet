//! Durable storage for A2A delivery correlations.
use async_trait::async_trait;
use crate::ServiceResult;
pub use crate::types::a2a_delivery::{A2aContextScope, A2aRunRecord, A2aRunState};

#[async_trait]
pub trait A2aRunRepoPort: Send + Sync {
    async fn get(&self, run_id: &str) -> ServiceResult<Option<A2aRunRecord>>;
    /// Version 1, no remote Task yet. False means the run already exists.
    async fn create(&self, record: &A2aRunRecord) -> ServiceResult<bool>;
    /// Atomically updates the run binding and revision-fenced shared Task input.
    /// Multiple runs may bind the same remote Task only within the same trusted scope.
    /// Remote identity is immutable after binding. Returns the committed projection,
    /// including its Task revision; None means a run/Task CAS conflict.
    /// Context is established on first binding, not rewritten on ordinary updates.
    /// No event/token cursor is written per text delta.
    async fn compare_and_set(&self, record: &A2aRunRecord, expected_version: u64) -> ServiceResult<Option<A2aRunRecord>>;
    async fn context(&self, scope: &A2aContextScope) -> ServiceResult<Option<String>>;
    /// Fail closed before a run-scoped abort could cancel another active run's Task.
    async fn has_other_active_task_run(&self, record: &A2aRunRecord) -> ServiceResult<bool>;
    /// At most two records: enough to prove a scope cancel is unambiguous.
    async fn active(&self, scope: &A2aContextScope) -> ServiceResult<Vec<A2aRunRecord>>;
}
