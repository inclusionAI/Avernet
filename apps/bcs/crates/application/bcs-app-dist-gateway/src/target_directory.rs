//! Route to the host's matching directory for both authorization and resolution.
use async_trait::async_trait;
use bcs_dist_model::{CollaborationMode, SessionTarget, TaskScope};
use bcs_service_api::port::dist_agent::{DirectoryError, DistSessionDirectoryPort, FrozenSessionProposal};
use std::sync::Arc;

pub struct TargetDirectory {
    direct: Arc<dyn DistSessionDirectoryPort>,
    group: Arc<dyn DistSessionDirectoryPort>,
}
impl TargetDirectory {
    pub fn new(direct: Arc<dyn DistSessionDirectoryPort>, group: Arc<dyn DistSessionDirectoryPort>) -> Self {
        Self { direct, group }
    }
    fn select(&self, target: &SessionTarget) -> (&dyn DistSessionDirectoryPort, CollaborationMode) {
        match target {
            SessionTarget::DirectAgent { .. } => (self.direct.as_ref(), CollaborationMode::DirectA2a),
            SessionTarget::Group { .. } => (self.group.as_ref(), CollaborationMode::StateMachine),
        }
    }
}
#[async_trait]
impl DistSessionDirectoryPort for TargetDirectory {
    async fn authorize(&self, scope: &TaskScope, target: &SessionTarget) -> Result<(), DirectoryError> {
        self.select(target).0.authorize(scope, target).await
    }
    async fn resolve(&self, scope: &TaskScope, target: &SessionTarget) -> Result<FrozenSessionProposal, DirectoryError> {
        let (directory, mode) = self.select(target);
        let frozen = directory.resolve(scope, target).await?;
        if frozen.target != *target || frozen.mode_envelope.mode != mode { return Err(DirectoryError::InvalidRevision); }
        Ok(frozen)
    }
}
