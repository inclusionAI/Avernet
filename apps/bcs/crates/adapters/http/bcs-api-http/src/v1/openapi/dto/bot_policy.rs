//! Request DTOs for the dedicated Owner-only Bot policy surface.
//!
//! The PATCH body is exactly one known boolean field in an object. It is
//! deserialized directly (never through `serde_json::Value`, which collapses
//! duplicate keys): the single named untagged variant accepts only an object,
//! and `deny_unknown_fields` rejects every extra key.

#[derive(Debug, serde::Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub enum PatchBotPolicyRequest {
    Set { allow_public_workflow_usage: bool },
}
