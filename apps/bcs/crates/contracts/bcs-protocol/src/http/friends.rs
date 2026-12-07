//! Wire types for the legacy `/friends/*` and Bot friend list endpoints.
use serde::{Deserialize, Serialize};

/// Request body for creating a friend (connect) request.
#[derive(Debug, Clone, Deserialize)]
pub struct CreateFriendRequestBody {
    /// Old path: caller bot UUID (fallback when no Bearer). Used by bcs-cli.
    #[serde(default)]
    pub from_bot: Option<String>,
    pub to_bot: String,
}

/// Query parameters for `GET /friends/requests`.
#[derive(Debug, Clone, Deserialize)]
pub struct ListRequestsQuery {
    #[serde(default = "default_direction")]
    pub direction: String,
    #[serde(default)]
    pub status: Option<String>,
    /// Optional actor selected by a legacy client; authorized by the HTTP handler.
    #[serde(default)]
    pub bot_uuid: Option<String>,
}
fn default_direction() -> String {
    "received".into()
}

/// A friend entry in the friend list response.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FriendEntry {
    /// Friend's bot UUID.
    pub bot_uuid: String,
    /// Friend's display name.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    /// Friend's summary.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub summary: Option<String>,
    /// Whether the friend is currently connected via streaming transport.
    pub is_online: bool,
    /// Dynamic online status matching `actors/list` semantics.
    pub dynamic_status: super::bots::DynamicStatusResponse,
}

/// Response from friend-related API calls.
#[derive(Debug, Serialize, Deserialize)]
pub struct FriendApiResponse {
    pub success: bool,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub message: Option<String>,
    #[serde(default)]
    pub data: Option<serde_json::Value>,
}
