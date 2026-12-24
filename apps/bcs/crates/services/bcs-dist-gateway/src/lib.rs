//! Gateway core service of the distributed executor plane.
//!
//! [`DistGatewayCore`] implements `DistGatewayCoreService` over injected Worker
//! admission/output facades and the session specification port. It checks the
//! resolved scope and maps results, forwarding already formatted output views.
//! It holds no storage code, output conversion rules or transport types.

mod admission;
mod error;

use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::core::dist_gateway::*;
use bcs_service_api::core::dist_admission::TaskAdmissionCoreService;
use bcs_service_api::port::dist_output::{DistTaskOutputReaderPort, FormattedFollowItem};
use bcs_service_api::port::repo::distributed::session::SessionStorePort;
use bcs_service_api::port::repo::distributed::task_feed::*;
use error::read_error;
use futures::StreamExt;
use futures::stream::BoxStream;
use std::sync::Arc;

type AdmissionObserver = Arc<dyn Fn(&AdmissionReceipt) + Send + Sync>;

pub struct DistGatewayCore {
    admitted: Option<AdmissionObserver>,
    inbox: Arc<dyn TaskAdmissionCoreService>,
    tasks: Arc<dyn DistTaskOutputReaderPort>,
    sessions: Arc<dyn SessionStorePort>,
}

impl DistGatewayCore {
    pub fn new(
        inbox: Arc<dyn TaskAdmissionCoreService>,
        tasks: Arc<dyn DistTaskOutputReaderPort>,
        sessions: Arc<dyn SessionStorePort>,
    ) -> Self {
        Self {
            admitted: None,
            inbox,
            tasks,
            sessions,
        }
    }

    /// Fires only for a confirmed first user admission, never for duplicate receipts.
    pub fn with_admission_observer(mut self, observer: impl Fn(&AdmissionReceipt) + Send + Sync + 'static) -> Self {
        self.admitted = Some(Arc::new(observer));
        self
    }
}

#[async_trait]
impl DistGatewayCoreService for DistGatewayCore {
    async fn admit(
        &self,
        scope: &TaskScope,
        command: AdmitTaskCommand,
    ) -> Result<CoreAdmission, DistGatewayCoreError> {
        admission::admit(self, scope, command).await
    }

    async fn session_target(
        &self,
        scope: &TaskScope,
        sid: &Sid,
    ) -> Result<SessionTarget, DistGatewayCoreError> {
        Ok(self.session_binding(scope, sid).await?.0)
    }

    async fn session_binding(
        &self,
        scope: &TaskScope,
        sid: &Sid,
    ) -> Result<(SessionTarget, Option<String>), DistGatewayCoreError> {
        // Another scope's session is reported as absent, like its tasks.
        match self.sessions.get_spec(sid).await.map_err(read_error)? {
            Some(spec) if &spec.scope == scope && spec.valid_binding() => Ok((spec.target, spec.external_context_id)),
            _ => Err(DistGatewayCoreError::NotFound),
        }
    }

    async fn get_task(&self, scope: &TaskScope, tid: &Tid) -> Result<TaskView, DistGatewayCoreError> {
        self.tasks.get_view(scope, tid).await.map_err(read_error)?.ok_or(DistGatewayCoreError::NotFound)
    }

    async fn restore_task(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<RestoredTaskCut, DistGatewayCoreError> {
        restored_cut(self.tasks.restore(scope, tid).await.map_err(read_error)?)
    }

    async fn restore_task_at_stream_tail(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<RestoredTaskCut, DistGatewayCoreError> {
        restored_cut(self.tasks.restore_at_stream_tail(scope, tid).await.map_err(read_error)?)
    }
    /// Restore the admission cut for a streaming send, including a fast producer.
    async fn restore_task_at_start(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<RestoredTaskCut, DistGatewayCoreError> {
        restored_cut(self.tasks.restore_at_start(scope, tid).await.map_err(read_error)?)
    }

    async fn validate_resume(
        &self,
        scope: &TaskScope,
        cursor: &TaskCursor,
    ) -> Result<CoreResumeCheck, DistGatewayCoreError> {
        Ok(
            match self.tasks.validate_resume(scope, cursor).await.map_err(read_error)? {
                ResumeCheck::Valid => CoreResumeCheck::Valid,
                ResumeCheck::Gap => CoreResumeCheck::Gap,
                ResumeCheck::InvalidScope => CoreResumeCheck::InvalidScope,
            },
        )
    }

    fn follow_task(
        &self,
        scope: TaskScope,
        cursor: TaskCursor,
    ) -> BoxStream<'static, Result<CoreFollowItem, DistGatewayCoreError>> {
        self.tasks
            .follow(scope, cursor)
            .map(|item| {
                Ok(match item.map_err(read_error)? {
                    FormattedFollowItem::Gap => CoreFollowItem::Gap,
                    FormattedFollowItem::Events { events, next } => CoreFollowItem::Events { events, next },
                })
            })
            .boxed()
    }
}

fn restored_cut(restored: Option<RestoredTask>) -> Result<RestoredTaskCut, DistGatewayCoreError> {
    let (view, cursor) = match restored {
        None => return Err(DistGatewayCoreError::NotFound),
        Some(RestoredTask::Final(view)) => (view, None),
        Some(RestoredTask::Live { view, cursor }) => (view, Some(cursor)),
    };
    Ok(RestoredTaskCut { view, cursor })
}
