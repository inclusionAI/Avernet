//! Terminal commands, callbacks and bounded recovery results.
use super::StateMachineRunView;
use crate::application::message_flow::ChatEventState;
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone)]
pub struct CancelStateMachineRunCommand {
    pub run_id: String,
    pub reason: Option<String>,
}

/// One bounded progression sweep. Failures are returned per Run so a corrupt
/// snapshot or failed write cannot starve later Runs or be reported as success.
#[derive(Debug, Clone, Default)]
pub struct StateMachineProgressionRecoveryPage {
    pub scanned: usize,
    /// Successful reconciliation passes, including Runs already waiting safely.
    pub reconciled: usize,
    pub next_run_id: Option<String>,
    pub failures: Vec<StateMachineProgressionRecoveryFailure>,
}

#[derive(Debug, Clone)]
pub struct StateMachineProgressionRecoveryFailure {
    pub run_id: String,
    pub error: String,
}

/// Bounded Service Session completion sweep, independent of Running Run pages.
/// `completed` counts CAS winners only; unrelated or newer activations are skipped.
#[derive(Debug, Clone, Default)]
pub struct StateMachineSessionRecoveryPage {
    pub scanned: usize,
    pub completed: usize,
    pub next_session_id: Option<String>,
    pub failures: Vec<StateMachineSessionRecoveryFailure>,
}

#[derive(Debug, Clone)]
pub struct StateMachineSessionRecoveryFailure {
    pub session_id: String,
    pub error: String,
}

#[derive(Debug, Clone)]
pub struct HandleBotTerminalEventCommand {
    pub bot_id: String,
    pub run_id: String,
    pub event_type: String,
    pub event_payload: Value,
    pub state: ChatEventState,
    pub bcs_session_id: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HandleBotTerminalEventOutcome {
    pub consumed: bool,
    pub view: Option<StateMachineRunView>,
}
