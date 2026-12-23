use async_trait::async_trait;
use bcs_dist_model::*;
use futures::stream::BoxStream;
use crate::port::dist_output::FormattedOutputEvent;

pub use super::dist_admission::TaskAdmissionCommand as AdmitTaskCommand;

/// The input is admitted, whether by this call or an earlier one.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CoreAdmission(pub AdmissionReceipt);

#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum DistGatewayCoreError {
    #[error("task not found")]
    NotFound,
    #[error("scope or target mismatch")]
    ScopeMismatch,
    #[error("invalid task transition")]
    InvalidTransition,
    #[error("input content conflict")]
    ContentConflict,
    #[error("dependency unavailable: {code}")]
    Unavailable { code: String },
    #[error("input outcome unknown")]
    OutcomeUnknown { input_id: InputId },
}

#[derive(Debug, Clone, PartialEq)]
pub struct RestoredTaskCut {
    pub view: TaskView,
    pub cursor: Option<TaskCursor>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum CoreFollowItem {
    Events {
        events: Vec<FormattedOutputEvent>,
        next: TaskCursor,
    },
    Gap,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CoreResumeCheck {
    Valid,
    Gap,
    InvalidScope,
}

/// Validates resolved domain scope, frozen definitions and task transitions.
/// Application owns caller resolution, transport normalization and waiting.
#[async_trait]
pub trait DistGatewayCoreService: Send + Sync {
    async fn admit(
        &self,
        scope: &TaskScope,
        command: AdmitTaskCommand,
    ) -> Result<CoreAdmission, DistGatewayCoreError>;
    /// The group a session was frozen for at admission. NotFound when the
    /// session is absent or belongs to another scope.
    async fn session_target(
        &self,
        scope: &TaskScope,
        sid: &Sid,
    ) -> Result<SessionTarget, DistGatewayCoreError>;
    async fn session_binding(
        &self,
        scope: &TaskScope,
        sid: &Sid,
    ) -> Result<(SessionTarget, Option<String>), DistGatewayCoreError> {
        Ok((self.session_target(scope, sid).await?, None))
    }
    async fn get_task(&self, scope: &TaskScope, tid: &Tid) -> Result<TaskView, DistGatewayCoreError> {
        Ok(self.restore_task(scope, tid).await?.view)
    }
    async fn restore_task(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<RestoredTaskCut, DistGatewayCoreError>;
    /// Get a fresh snapshot and continue after the observed stream tail.
    async fn restore_task_at_stream_tail(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<RestoredTaskCut, DistGatewayCoreError> {
        self.restore_task(scope, tid).await
    }
    /// Restore the admission cut for a streaming send, including a fast producer.
    async fn restore_task_at_start(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<RestoredTaskCut, DistGatewayCoreError> {
        self.restore_task(scope, tid).await
    }
    async fn validate_resume(
        &self,
        scope: &TaskScope,
        cursor: &TaskCursor,
    ) -> Result<CoreResumeCheck, DistGatewayCoreError>;
    fn follow_task(
        &self,
        scope: TaskScope,
        cursor: TaskCursor,
    ) -> BoxStream<'static, Result<CoreFollowItem, DistGatewayCoreError>>;
}
