//! Live gateway delivery state.
use serde::{Deserialize, Serialize};
use crate::types::{a2a::ChatGatewayContextMode, a2a_bot::A2aInterface};

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct A2aContextScope {
    pub bot_id: String,
    pub session_id: String,
    pub provider_id: String,
    pub provider_bot_ref: String,
    pub interface_url: String,
    pub tenant: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum A2aRunState { Submitting, Running, Completed, Failed, Canceled, Unknown }

impl A2aRunState {
    pub fn is_terminal(self) -> bool { matches!(self, Self::Completed | Self::Failed | Self::Canceled) }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct A2aRunRecord {
    pub run_id: String,
    pub scope: A2aContextScope,
    pub interface: A2aInterface,
    /// Negotiation frozen at submission; later Card refresh cannot change it.
    #[serde(default)]
    pub extensions: Vec<String>,
    pub remote_task_id: Option<String>,
    pub context_id: Option<String>,
    #[serde(default)]
    pub context_mode: ChatGatewayContextMode,
    #[serde(default)]
    pub session_bound: bool,
    pub state: A2aRunState,
    pub deadline_ms: u64,
}

pub fn is_valid_gateway_id(id: &str) -> bool {
    !id.trim().is_empty() && id.chars().count() <= 256 && !id.chars().any(char::is_control)
}

/// Caller-provided context IDs must fit the distributed Gateway's 256-byte JSON slot.
pub fn is_valid_caller_context(id: &str) -> bool {
    is_valid_gateway_id(id) && serde_json::to_vec(id).is_ok_and(|encoded| encoded.len() <= 256)
}

impl A2aRunRecord {
    /// A standalone Message may omit context. Any supplied context must agree with the frozen one.
    pub fn observe_context(&mut self, observed: Option<String>) -> crate::ServiceResult<()> {
        if let Some(observed) = observed {
            if !is_valid_gateway_id(&observed) || self.context_id.as_ref().is_some_and(|expected| expected != &observed) {
                return Err(crate::ServiceError::InvalidOperation { message: "A2A: invalid or changed remote context".into(), request_id: None });
            }
            self.context_id = Some(observed);
        }
        Ok(())
    }
}
