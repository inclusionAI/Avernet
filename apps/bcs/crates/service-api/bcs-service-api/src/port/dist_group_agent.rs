//! Downstream operations for a licensed FSM node. This is intentionally not
//! the Direct client's AgentId-only interface: hosts must authorize the frozen
//! round, logical node, binding version and operation on every network call.
use super::{
    dist_agent::{CancelOutcome, QueryOutcome, RemoteQuery, SendOutcome, StableSendRequest},
    repo::distributed::node_history::PinnedHistory,
};
use async_trait::async_trait;
use bcs_dist_model::*;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GroupCallAuthority {
    pub dispatch: Did,
    pub attempt: u32,
    pub binding: DispatchHistory,
}

#[async_trait]
pub trait DistGroupAgentClientPort: Send + Sync {
    /// A fresh, isolated context for this node attempt; pinned history is
    /// supplied separately and must not be reconstructed from remote memory.
    async fn start(
        &self,
        authority: &GroupCallAuthority,
        request: StableSendRequest,
        history: PinnedHistory,
    ) -> SendOutcome;
    /// ByRequest is always the original stable Start ID, never a resend. ByTask
    /// must resolve the exact recorded remote. Unavailable is not a stop fact.
    async fn query(&self, authority: &GroupCallAuthority, query: RemoteQuery) -> QueryOutcome;
    async fn cancel(
        &self,
        authority: &GroupCallAuthority,
        remote: &RemoteTaskRef,
        request_id: RequestId,
    ) -> CancelOutcome;
}
