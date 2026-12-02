//! Outbound group HTTP+JSON transport supplied by the host. Separate from Bot delivery:
//! group discovery does not install a peer, and ordinary deliveries never inherit caller headers.
use crate::Events;
use a2a::A2AError;
use async_trait::async_trait;

/// Prepared wire request bound to the selected group URL, with only this call's headers.
pub type GroupHttpRequest = http::Request<Vec<u8>>;

/// Enforce host destination/redirect policy, deadlines and response limits before decoding.
/// Preserve typed protocol errors (including errors received before the SSE stream opens).
#[async_trait]
pub trait GroupHttpPeer: Send + Sync {
    async fn unary(&self, request: GroupHttpRequest) -> Result<serde_json::Value, A2AError>;
    async fn stream(&self, request: GroupHttpRequest) -> Result<Events, A2AError>;
}
