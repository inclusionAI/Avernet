//! Minimal projections for the authenticated Bot that started a one-shot Chat Run.
use crate::types::StateMachineRunStatus;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone)]
pub struct CreatorRunAccess {
    pub run_id: String,
    /// Resolved against the server's Bot authority, never taken from request data.
    pub caller_bot_id: String,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RunResultSummary {
    pub run_id: String,
    pub workflow: String,
    pub status: StateMachineRunStatus,
    pub reason: String,
    pub node_id: Option<String>,
    pub attempt: Option<i32>,
    pub completed_nodes: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub truncated: Option<bool>,
}

#[derive(Debug, Serialize)]
pub struct CreatorRunResult {
    pub group_id: String,
    pub session_id: String,
    pub creator_bot_id: String,
    #[serde(flatten)]
    pub summary: RunResultSummary,
}

#[derive(Debug, Serialize)]
pub struct CreatorSubmission {
    pub run_id: String,
    pub group_id: String,
    pub session_id: String,
    pub created_by: String,
}
