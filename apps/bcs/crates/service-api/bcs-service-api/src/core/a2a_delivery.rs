//! Durable correlation between a local delivery Run and a remote A2A Task.
use crate::types::{
    a2a_bot::A2aInterface,
    a2a_delivery::{A2aContextScope, A2aRunRecord},
};
use crate::{RedactedToken, ServiceResult};
use async_trait::async_trait;

pub struct A2aSubmission {
    pub run_id: String,
    pub scope: A2aContextScope,
    pub group_id: String,
    pub interface: A2aInterface,
    pub credential_kind: String,
    pub extensions: Vec<String>,
    pub request_digest: String,
    pub deadline_ms: u64,
}

pub enum SubmissionStatus {
    Available,
    /// Only a live owner of this Run may acknowledge the earlier submission.
    ExistingTask,
}

pub enum A2aRunChange {
    BindTask {
        task_id: String,
        context_id: String,
    },
    Completed,
    Failed,
    Canceled,
    Unknown,
}

#[async_trait]
pub trait A2aDeliveryCoreService: Send + Sync {
    async fn check_submission(
        &self,
        run_id: &str,
        scope: &A2aContextScope,
        digest: &str,
    ) -> ServiceResult<SubmissionStatus>;
    /// Freeze route, request and prior session context before preparing the remote client.
    async fn prepare(&self, submission: A2aSubmission) -> ServiceResult<A2aRunRecord>;
    /// Reserve a fresh submission before any side-effecting peer call.
    async fn reserve(&self, record: &A2aRunRecord) -> ServiceResult<()>;
    async fn bearer(&self, record: &A2aRunRecord) -> ServiceResult<RedactedToken>;
    async fn transition(
        &self,
        record: &mut A2aRunRecord,
        change: A2aRunChange,
    ) -> ServiceResult<()>;
    async fn reconcile_tracking(&self, observed: &mut A2aRunRecord) -> ServiceResult<()>;
    async fn cancel_target(
        &self,
        run_id: &str,
        scope: &A2aContextScope,
    ) -> ServiceResult<A2aRunRecord>;
    /// Return true only if a remote cancellation is also durably confirmed for this Run.
    async fn confirm_canceled(&self, record: &mut A2aRunRecord) -> ServiceResult<bool>;
}
