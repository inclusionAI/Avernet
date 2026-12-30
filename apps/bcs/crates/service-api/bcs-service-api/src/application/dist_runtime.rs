pub use crate::port::repo::distributed::ownership::{HandoffOutcome, HandoffRequest, ShardClaim};
pub use crate::types::dist_runtime::{DrainOutcome, RuntimeError, RuntimeSnapshot};
use async_trait::async_trait;
use bcs_dist_model::{Instance, RequestId, ShardId};
use std::time::Duration;

/// No business submission API; inputs arrive through SessionInbox.
#[async_trait]
pub trait DistWorkerRuntimeService: Send + Sync {
    /// The host binds the source via instance authentication or a channel
    /// restricted to mutually trusted Workers. Do not derive it from the JSON
    /// request body. The application checks it against the precise source claim.
    async fn accept_handoff(
        &self,
        _authenticated_source: Instance,
        _request: HandoffRequest,
    ) -> Result<HandoffOutcome, RuntimeError> {
        Err(RuntimeError {
            code: "worker_handoff_unsupported".into(),
        })
    }
    async fn handoff_done(
        &self,
        _authenticated_source: Instance,
        _target: ShardClaim,
        _request_id: RequestId,
    ) -> Result<bool, RuntimeError> {
        Err(RuntimeError {
            code: "worker_handoff_unsupported".into(),
        })
    }
    async fn wake(
        &self,
        _authenticated_source: Instance,
        _shard: ShardId,
    ) -> Result<(), RuntimeError> {
        Err(RuntimeError {
            code: "worker_wake_unsupported".into(),
        })
    }
    async fn snapshot(&self) -> Result<RuntimeSnapshot, RuntimeError>;
    async fn drain(&self, grace: Duration) -> Result<DrainOutcome, RuntimeError>;
}

/// No business submission API; calls arrive through DispatchBoard.
#[async_trait]
pub trait DistConnectorRuntimeService: Send + Sync {
    /// A draining Connector offers one of its command partitions. The host
    /// binds the source like for the Worker; the application checks it
    /// against the source claim.
    async fn accept_handoff(
        &self,
        authenticated_source: Instance,
        request: HandoffRequest,
    ) -> Result<HandoffOutcome, RuntimeError>;
    async fn snapshot(&self) -> Result<RuntimeSnapshot, RuntimeError>;
    async fn drain(&self, grace: Duration) -> Result<DrainOutcome, RuntimeError>;
}
