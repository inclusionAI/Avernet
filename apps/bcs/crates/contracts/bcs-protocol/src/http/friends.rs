//! Wire types for the legacy `/friends/*` and Bot friend list endpoints.
use serde::{Deserialize, Serialize};

/// Request body for `POST /friends/request`.
#[derive(Debug, Clone, Deserialize)]
pub struct CreateFriendRequestBody {
    /// Old path: caller bot UUID (fallback when no Bearer). Used by bcs-cli.
    #[serde(default)]
    pub from_bot: Option<String>,
    /// Compatibility fields are parsed but do not select the caller on `/friends/request`.
    #[serde(default)]
    pub from_actor: Option<String>,
    #[serde(default)]
    pub actor_kind: Option<String>,
    pub to_bot: String,
    #[serde(default)]
    pub message: Option<String>,
}

/// Query parameters for `GET /friends/requests`.
#[derive(Debug, Clone, Deserialize)]
pub struct ListRequestsQuery {
    #[serde(default = "default_direction")]
    pub direction: String,
    #[serde(default)]
    pub status: Option<String>,
    /// Retained for wire and Rust compatibility; the legacy listing is not paginated.
    #[serde(default = "default_page")]
    pub page: u32,
    #[serde(default = "default_page_size")]
    pub page_size: u32,
    /// Optional actor selected by a legacy client; authorized by the HTTP handler.
    #[serde(default)]
    pub bot_uuid: Option<String>,
}
fn default_direction() -> String {
    "received".into()
}
fn default_page() -> u32 {
    1
}
fn default_page_size() -> u32 {
    20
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
