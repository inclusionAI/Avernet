use std::collections::BTreeMap;

use async_trait::async_trait;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::application::group_message::SessionHistoryResult;
use crate::application::message_flow::ChatEventState;
use crate::core::ServiceError;
use crate::port::{JudgeArtifact, JudgeDecision};
use crate::types::{
    CollaborationDefinition, CollaborationDefinitionRef, OpeningMessage, RuntimeParticipantBinding,
    StateMachineAssignee, StateMachineDeliveryCorrelation, StateMachineGraphMode,
    StateMachineNodeKind, StateMachineNodeRun, StateMachineNodeStatus, StateMachineRun,
};

pub const MAX_COLLABORATION_DEFINITION_YAML_BYTES: usize = 256 * 1024;

#[derive(Debug, Clone)]
pub struct ValidateCollaborationDefinitionYamlCommand {
    pub definition_yaml: String,
    pub judge_available: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct CollaborationDefinitionValidationOutcome {
    pub valid: bool,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub errors: Vec<CollaborationDefinitionValidationDiagnostic>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub warnings: Vec<CollaborationDefinitionValidationDiagnostic>,
    pub summary: CollaborationDefinitionValidationSummary,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub participants: Vec<CollaborationDefinitionParticipantSlot>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub graph: Option<CollaborationDefinitionGraphPreview>,
    #[serde(skip_serializing)]
    pub definition: Option<CollaborationDefinition>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CollaborationDefinitionValidationDiagnostic {
    pub code: String,
    pub path: String,
    pub message: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub hint: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct CollaborationDefinitionValidationSummary {
    pub participants: usize,
    pub nodes: usize,
    #[serde(default)]
    pub initial_nodes: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub final_output_node: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CollaborationDefinitionParticipantSlot {
    pub binding: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub display_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub description: Option<String>,
    pub required: bool,
    pub assigned: bool,
}

/// Logical Loop display descriptor. Body IDs are logical IDs, never execution IDs.
/// Preview uses validated authoring; Run graphs use immutable Run authoring snapshots.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct StateMachineLoopGraphView {
    pub display_name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub continue_display_name: Option<String>,
    pub max_iterations: u32,
    pub entry_node_id: String,
    pub result_node_id: String,
    pub body_node_ids: Vec<String>,
    pub continue_outcomes: Vec<String>,
    pub break_outcomes: Vec<String>,
    pub exhausted_outcome: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CollaborationDefinitionGraphPreview {
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub loops: BTreeMap<String, StateMachineLoopGraphView>,
    pub graph_mode: StateMachineGraphMode,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub execution_graph_mode: Option<StateMachineGraphMode>,
    pub nodes: Vec<CollaborationDefinitionGraphNode>,
    pub edges: Vec<CollaborationDefinitionGraphEdge>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CollaborationDefinitionGraphNode {
    pub node_id: String,
    pub display_name: String,
    pub kind: StateMachineNodeKind,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub assignee: Option<StateMachineAssignee>,
    pub final_output: bool,
    pub judge: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub execution: Option<bcs_domain::StateMachineNodeExecutionMetadata>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CollaborationDefinitionGraphEdge {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub display_name: Option<String>,
    pub source: String,
    pub target: String,
    pub outcome: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub loop_route: Option<bcs_domain::StateMachineLoopRoute>,
}

#[derive(Debug, thiserror::Error)]
pub enum CollaborationRuntimeError {
    #[error("state machine run not found: {0}")]
    RunNotFound(String),
    #[error("state machine node not found: {run_id}/{node_id}")]
    NodeNotFound { run_id: String, node_id: String },
    #[error("collaboration definition not found: {0}@{1}")]
    DefinitionNotFound(String, i32),
    #[error("invalid collaboration definition: {0}")]
    InvalidDefinition(String),
    #[error("invalid participant binding: {0}")]
    InvalidParticipantBinding(String),
    #[error("invalid runtime request: {0}")]
    InvalidRequest(String),
    #[error("authentication is required")]
    Unauthenticated,
    #[error("forbidden: {0}")]
    Forbidden(String),
    #[error("judge unavailable: {0}")]
    JudgeUnavailable(String),
    #[error("conflict: {0}")]
    Conflict(String),
    #[error(transparent)]
    Internal(ServiceError),
}

impl From<ServiceError> for CollaborationRuntimeError {
    fn from(value: ServiceError) -> Self {
        match value {
            ServiceError::Conflict(message) => Self::Conflict(message),
            other => Self::Internal(other),
        }
    }
}

#[derive(Debug, Clone)]
pub struct StartStateMachineRunCommand {
    pub group_id: String,
    pub session_id: Option<String>,
    /// Deprecated for HTTP callers. Runtime keeps this for internal tests and
    /// explicit debug starts; normal group-scoped runs resolve the group's
    /// persisted default definition binding.
    pub definition_yaml: Option<String>,
    /// Deprecated for HTTP callers; see `definition_yaml`.
    pub definition: Option<Value>,
    /// Optional override for explicit debug starts. Omit to use group binding.
    pub definition_ref: Option<CollaborationDefinitionRef>,
    /// Optional one-run participant bindings. When present, these override the
    /// group's persisted bindings without mutating the group configuration.
    pub participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
    /// Request-level opening-message override. Only session one-shot starts
    /// may populate this field.
    pub opening_message_override: Option<OpeningMessage>,
    pub input: Value,
    pub caller_id: Option<String>,
    pub authenticated_human: Option<AuthenticatedHumanCaller>,
    /// §15.83 S2: the trusted instance-association template (Human-triggered
    /// caller-aware runs only). The runtime stamps the created run's id
    /// into `workflow_run_id` before registering; absent = Bot-only
    /// caller-closed.
    pub caller_association: Option<crate::port::OrchestrationInstanceAssociation>,
}

#[derive(Debug, Clone)]
pub struct SessionStateMachinePermissionCommand {
    pub session_id: String,
    pub caller_bot_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SessionStateMachinePermissionView {
    pub session_id: String,
    pub group_id: String,
    pub caller_bot_id: String,
    pub allowed: bool,
    pub reason_code: String,
    pub message: String,
    pub policy_version: String,
    pub group_strategy: String,
    pub group_owner_bot_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub active_run_id: Option<String>,
}

#[derive(Debug, Clone)]
pub struct StartSessionStateMachineRunCommand {
    pub session_id: String,
    pub caller_bot_id: String,
    pub definition_yaml: String,
    pub participant_bindings: BTreeMap<String, RuntimeParticipantBinding>,
    pub opening_message: Option<OpeningMessage>,
    pub input: Value,
    pub judge_available: bool,
    /// §15.83 S2 (spec §8.5): present ONLY when the submission carries a
    /// trusted Human caller chain (the adapter resolved it from the same
    /// strict chain + lease the protected web send uses). The instance's
    /// delegation-only association is born at submission and bounds every
    /// node; a Bot-only submission leaves this None and the run executes
    /// caller-closed (the transport gate keeps every node's wire).
    pub caller_association: Option<crate::port::OrchestrationInstanceAssociation>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct AuthenticatedHumanCaller {
    pub actor_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub display_name: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HumanResponseSource {
    Http,
    Channel {
        binding_id: String,
        conversation_id: String,
        message_id: String,
    },
}

#[derive(Debug, Clone)]
pub struct RespondHumanNodeCommand {
    pub run_id: String,
    pub node_id: String,
    pub caller_actor_id: String,
    pub content: String,
    pub source: HumanResponseSource,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RespondHumanNodeOutcome {
    pub node: StateMachineNodeRun,
    pub run: StateMachineRun,
}

#[derive(Debug, Clone)]
pub struct HandleSessionHumanInputCommand {
    pub group_id: String,
    pub session_id: Option<String>,
    pub caller_actor_id: String,
    pub content: String,
    pub source: HumanResponseSource,
    /// §15.83 S2 human-input rearm (spec 2026-10-22): the WS connection's
    /// trusted Human ingress captured at upgrade. Present only on
    /// human-authenticated scopes; runtime-only memory material, never
    /// serialized. The runtime re-arms the run's instance association
    /// window with it after a node consumes the response.
    pub caller_ingress: Option<crate::application::caller_identity::AuthenticatedHumanCallerIngress>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "disposition", rename_all = "snake_case")]
pub enum HandleSessionHumanInputOutcome {
    NotStateMachine,
    Consumed { response: RespondHumanNodeOutcome },
}

#[derive(Debug, Clone)]
pub struct ListPendingHumanNodesCommand {
    pub run_id: String,
    pub caller_actor_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PendingHumanNodeView {
    pub node_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub execution: Option<bcs_domain::StateMachineNodeExecutionMetadata>,
    pub display_name: String,
    pub instruction: String,
    pub response_ref: String,
    #[serde(default)]
    pub judge_outcomes: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub timeout_deadline_ms: Option<u64>,
    #[serde(default)]
    pub upstream_artifacts: Vec<JudgeArtifact>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub loop_context: Option<bcs_domain::LoopContext>,
}

#[derive(Debug, Clone)]
pub struct HumanRunAccessCommand {
    pub run_id: String,
    pub caller_actor_id: String,
}

#[derive(Debug, Clone)]
pub struct StateMachineRunAccessCommand {
    pub run_id: String,
    pub authenticated_human: Option<AuthenticatedHumanCaller>,
}

#[derive(Debug, Clone)]
pub struct ConfigureGroupRuntimeCommand {
    pub group_id: String,
    pub definition_yaml: Option<String>,
    pub definition: Option<Value>,
    pub definition_ref: Option<CollaborationDefinitionRef>,
    pub participant_bindings: BTreeMap<String, RuntimeParticipantBinding>,
    pub auto_start_on_service_invocation: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ConfigureGroupRuntimeOutcome {
    pub group_id: String,
    pub default_definition: Option<CollaborationDefinitionRef>,
    pub auto_start_on_service_invocation: bool,
    #[serde(default)]
    pub requires_human_input_channel: bool,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum DefinitionYamlSource {
    Original,
    GeneratedNormalized,
    NoDefinition,
    Unavailable,
}

#[derive(Debug, Clone)]
pub struct PatchGroupCollaborationDefinitionCommand {
    pub group_id: String,
    pub base_definition: CollaborationDefinitionRef,
    pub definition_yaml: String,
    pub participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
}

#[derive(Debug, Clone)]
pub struct UpgradeGroupCollaborationDefinitionCommand {
    pub group_id: String,
    pub base_definition: CollaborationDefinitionRef,
    pub target_definition: CollaborationDefinitionRef,
    pub participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GroupCollaborationDefinitionView {
    pub group_id: String,
    pub default_definition: Option<CollaborationDefinitionRef>,
    pub definition: Option<CollaborationDefinition>,
    pub definition_yaml: Option<String>,
    pub yaml_source: DefinitionYamlSource,
    pub participant_bindings: BTreeMap<String, RuntimeParticipantBinding>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StateMachineRunView {
    pub run: StateMachineRun,
    pub nodes: Vec<StateMachineNodeRun>,
    /// Complete Loop body mapping from the saved plan, keyed by execution node ID.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub node_execution_metadata: Option<BTreeMap<String, bcs_domain::StateMachineNodeExecutionMetadata>>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub judge_outputs: Vec<StateMachineJudgeOutputView>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StateMachineJudgeOutputView {
    pub node_id: String,
    pub attempt: i32,
    pub created_at: u64,
    pub decision: JudgeDecision,
}

/// More specific presentation state while a node's durable status is
/// `running`. New runtime phases can be added without widening the durable
/// state-machine status model.
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum StateMachineNodeSubStatus {
    AwaitingResponse,
    Judging,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StateMachineNodeRunView {
    pub node: StateMachineNodeRun,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub execution: Option<bcs_domain::StateMachineNodeExecutionMetadata>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sub_status: Option<StateMachineNodeSubStatus>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub judge_outputs: Vec<StateMachineJudgeOutputView>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StateMachineRunGraphView {
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub loops: BTreeMap<String, StateMachineLoopGraphView>,
    pub run: StateMachineRun,
    pub definition: StateMachineGraphDefinitionView,
    pub nodes: Vec<StateMachineGraphNodeView>,
    pub edges: Vec<StateMachineGraphEdgeView>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StateMachineGraphDefinitionView {
    pub id: String,
    pub version: i32,
    pub name: String,
    pub graph_mode: StateMachineGraphMode,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub execution_graph_mode: Option<StateMachineGraphMode>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub execution_plan_compiler_version: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub initial_node: Option<String>,
    #[serde(default)]
    pub initial_nodes: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StateMachineGraphNodeView {
    pub node_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub execution: Option<bcs_domain::StateMachineNodeExecutionMetadata>,
    pub display_name: String,
    pub kind: StateMachineNodeKind,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub assignee: Option<StateMachineAssignee>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub assignee_display_name: Option<String>,
    pub final_output: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub status: Option<StateMachineNodeStatus>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub attempt: Option<i32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub outcome: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub assignee_bot_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub started_at: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub completed_at: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sub_status: Option<StateMachineNodeSubStatus>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StateMachineGraphEdgeView {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub display_name: Option<String>,
    pub source: String,
    pub outcome: String,
    pub target: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub guard: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub loop_route: Option<bcs_domain::StateMachineLoopRoute>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StartStateMachineRunOutcome {
    pub view: StateMachineRunView,
}

#[derive(Debug, Clone)]
pub struct RerunStateMachineCommand {
    pub source_run_id: String,
    pub authenticated_human: Option<AuthenticatedHumanCaller>,
}

#[derive(Debug, Clone)]
pub struct RerunStateMachineOutcome {
    pub view: StateMachineRunView,
    pub created: bool,
}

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

#[async_trait]
pub trait CollaborationRuntimeService: Send + Sync {
    async fn validate_definition_yaml(
        &self,
        cmd: ValidateCollaborationDefinitionYamlCommand,
    ) -> Result<CollaborationDefinitionValidationOutcome, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "collaboration definition YAML validation is not implemented".to_string(),
        ))
    }

    /// Resolve only Bot nodes dispatched synchronously on a configured group launch.
    /// Human input and downstream nodes are not launch dependencies.
    async fn configured_initial_bot_ids(&self, _group: &crate::Group) -> Result<Vec<String>, CollaborationRuntimeError> {
        Err(CollaborationRuntimeError::Internal(ServiceError::InternalError(
            "configured launch preflight is not implemented".into(),
        )))
    }

    async fn start_state_machine_run(
        &self,
        cmd: StartStateMachineRunCommand,
    ) -> Result<StartStateMachineRunOutcome, CollaborationRuntimeError>;

    async fn get_session_state_machine_permission(
        &self,
        cmd: SessionStateMachinePermissionCommand,
    ) -> Result<SessionStateMachinePermissionView, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "session state-machine permission lookup is not implemented".to_string(),
        ))
    }

    async fn start_session_state_machine_run(
        &self,
        cmd: StartSessionStateMachineRunCommand,
    ) -> Result<StartStateMachineRunOutcome, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "session state-machine start is not implemented".to_string(),
        ))
    }

    async fn get_state_machine_run(
        &self,
        run_id: &str,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError>;

    async fn rerun_state_machine_run(
        &self,
        command: RerunStateMachineCommand,
    ) -> Result<RerunStateMachineOutcome, CollaborationRuntimeError> {
        let _ = command;
        Err(CollaborationRuntimeError::InvalidRequest(
            "state machine rerun is not implemented".to_string(),
        ))
    }

    async fn get_state_machine_run_by_session_id(
        &self,
        session_id: &str,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        let _ = session_id;
        Err(CollaborationRuntimeError::InvalidRequest(
            "state machine session lookup is not implemented".to_string(),
        ))
    }

    async fn respond_human_node(
        &self,
        cmd: RespondHumanNodeCommand,
    ) -> Result<RespondHumanNodeOutcome, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "human node response is not implemented".to_string(),
        ))
    }

    async fn handle_session_human_input(
        &self,
        cmd: HandleSessionHumanInputCommand,
    ) -> Result<HandleSessionHumanInputOutcome, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "session human input is not implemented".to_string(),
        ))
    }

    /// Read-only preflight for a saved notification, including queued promotion.
    /// Check the exact Running node/deadline, Run and Session activation. This
    /// is not a lease: cancellation after a send barrier can still race IO.
    async fn human_input_notification_is_current(
        &self, run_id: &str, session_id: &str, node_id: &str, deadline_ms: u64,
    ) -> Result<bool, CollaborationRuntimeError> {
        let _ = (run_id, session_id, node_id, deadline_ms);
        Err(CollaborationRuntimeError::InvalidRequest("HumanInput notification guard is not implemented".into()))
    }

    async fn list_pending_human_nodes(
        &self,
        cmd: ListPendingHumanNodesCommand,
    ) -> Result<Vec<PendingHumanNodeView>, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "pending human node lookup is not implemented".to_string(),
        ))
    }

    async fn get_state_machine_run_for_human(
        &self,
        cmd: HumanRunAccessCommand,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "human state machine access is not implemented".to_string(),
        ))
    }

    async fn get_state_machine_run_with_access(
        &self,
        cmd: StateMachineRunAccessCommand,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        match cmd.authenticated_human {
            Some(human) => {
                self.get_state_machine_run_for_human(HumanRunAccessCommand {
                    run_id: cmd.run_id,
                    caller_actor_id: human.actor_id,
                })
                .await
            }
            None => self.get_state_machine_run(&cmd.run_id).await,
        }
    }

    async fn get_state_machine_node_run_for_human(
        &self,
        cmd: HumanRunAccessCommand,
        node_id: &str,
    ) -> Result<Option<StateMachineNodeRunView>, CollaborationRuntimeError> {
        let _ = (cmd, node_id);
        Err(CollaborationRuntimeError::InvalidRequest(
            "human state machine node access is not implemented".to_string(),
        ))
    }

    async fn get_state_machine_node_run_with_access(
        &self,
        cmd: StateMachineRunAccessCommand,
        node_id: &str,
    ) -> Result<Option<StateMachineNodeRunView>, CollaborationRuntimeError> {
        match cmd.authenticated_human {
            Some(human) => {
                self.get_state_machine_node_run_for_human(
                    HumanRunAccessCommand {
                        run_id: cmd.run_id,
                        caller_actor_id: human.actor_id,
                    },
                    node_id,
                )
                .await
            }
            None => self.get_state_machine_node_run(&cmd.run_id, node_id).await,
        }
    }

    async fn get_state_machine_run_graph_for_human(
        &self,
        cmd: HumanRunAccessCommand,
    ) -> Result<Option<StateMachineRunGraphView>, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "human state machine graph access is not implemented".to_string(),
        ))
    }

    async fn get_state_machine_run_graph_with_access(
        &self,
        cmd: StateMachineRunAccessCommand,
    ) -> Result<Option<StateMachineRunGraphView>, CollaborationRuntimeError> {
        match cmd.authenticated_human {
            Some(human) => {
                self.get_state_machine_run_graph_for_human(HumanRunAccessCommand {
                    run_id: cmd.run_id,
                    caller_actor_id: human.actor_id,
                })
                .await
            }
            None => self.get_state_machine_run_graph(&cmd.run_id).await,
        }
    }

    async fn cancel_state_machine_run_for_human(
        &self,
        cmd: HumanRunAccessCommand,
        reason: Option<String>,
    ) -> Result<StateMachineRunView, CollaborationRuntimeError> {
        let _ = (cmd, reason);
        Err(CollaborationRuntimeError::InvalidRequest(
            "human state machine cancellation is not implemented".to_string(),
        ))
    }

    async fn cancel_state_machine_run_with_access(
        &self,
        cmd: StateMachineRunAccessCommand,
        reason: Option<String>,
    ) -> Result<StateMachineRunView, CollaborationRuntimeError> {
        match cmd.authenticated_human {
            Some(human) => {
                self.cancel_state_machine_run_for_human(
                    HumanRunAccessCommand {
                        run_id: cmd.run_id,
                        caller_actor_id: human.actor_id,
                    },
                    reason,
                )
                .await
            }
            None => {
                self.cancel_state_machine_run(CancelStateMachineRunCommand {
                    run_id: cmd.run_id,
                    reason,
                })
                .await
            }
        }
    }

    async fn get_state_machine_node_run(
        &self,
        run_id: &str,
        node_id: &str,
    ) -> Result<Option<StateMachineNodeRunView>, CollaborationRuntimeError> {
        let _ = (run_id, node_id);
        Ok(None)
    }

    async fn get_state_machine_run_graph(
        &self,
        run_id: &str,
    ) -> Result<Option<StateMachineRunGraphView>, CollaborationRuntimeError> {
        let _ = run_id;
        Ok(None)
    }

    async fn get_state_machine_session_history(
        &self,
        session_id: &str,
        limit: u64,
        before: Option<u64>,
    ) -> Result<Option<SessionHistoryResult>, CollaborationRuntimeError>;

    async fn get_state_machine_session_history_for_view(
        &self,
        session_id: &str,
        limit: u64,
        before: Option<u64>,
        _human_view: crate::types::HumanMessageView,
    ) -> Result<Option<SessionHistoryResult>, CollaborationRuntimeError> {
        self.get_state_machine_session_history(session_id, limit, before)
            .await
    }

    async fn cancel_state_machine_run(
        &self,
        cmd: CancelStateMachineRunCommand,
    ) -> Result<StateMachineRunView, CollaborationRuntimeError>;

    async fn lookup_delivery_correlation(
        &self,
        run_id: &str,
    ) -> Result<Option<StateMachineDeliveryCorrelation>, CollaborationRuntimeError>;

    async fn register_delivery_alias(
        &self,
        delivery_request_id: &str,
        bot_delivery_run_id: String,
    ) -> Result<(), CollaborationRuntimeError>;

    async fn handle_bot_terminal_event(
        &self,
        cmd: HandleBotTerminalEventCommand,
    ) -> Result<HandleBotTerminalEventOutcome, CollaborationRuntimeError>;

    async fn upsert_definition(
        &self,
        definition: CollaborationDefinition,
    ) -> Result<(), CollaborationRuntimeError>;

    async fn upsert_definition_with_source_yaml(
        &self,
        definition: CollaborationDefinition,
        source_yaml: String,
    ) -> Result<(), CollaborationRuntimeError> {
        let _ = source_yaml;
        self.upsert_definition(definition).await
    }

    async fn configure_group_runtime(
        &self,
        cmd: ConfigureGroupRuntimeCommand,
    ) -> Result<ConfigureGroupRuntimeOutcome, CollaborationRuntimeError>;

    /// Abort every active StateMachine run currently associated with a Group.
    ///
    /// This is the first phase of Group deletion: bindings and sessions remain
    /// available if the Group persistence delete subsequently fails.
    async fn cancel_group_runs(
        &self,
        group_id: &str,
        reason: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let _ = (group_id, reason);
        Err(CollaborationRuntimeError::InvalidRequest(
            "group run cancellation is not implemented".to_string(),
        ))
    }

    /// Abort every active StateMachine run associated with one Session.
    async fn cancel_session_runs(
        &self,
        session_id: &str,
        reason: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let _ = (session_id, reason);
        Err(CollaborationRuntimeError::InvalidRequest(
            "session run cancellation is not implemented".to_string(),
        ))
    }

    /// Remove the Group runtime binding and its sessions after the Group row
    /// has been deleted. Implementations must be idempotent so a DELETE retry
    /// can finish cleanup after an earlier partial failure.
    async fn delete_group_runtime_state(
        &self,
        group_id: &str,
    ) -> Result<(), CollaborationRuntimeError> {
        let _ = group_id;
        Err(CollaborationRuntimeError::InvalidRequest(
            "group runtime state deletion is not implemented".to_string(),
        ))
    }

    async fn get_group_collaboration_definition(
        &self,
        group_id: &str,
    ) -> Result<GroupCollaborationDefinitionView, CollaborationRuntimeError> {
        let _ = group_id;
        Err(CollaborationRuntimeError::InvalidRequest(
            "group collaboration definition API is not implemented".to_string(),
        ))
    }

    async fn patch_group_collaboration_definition(
        &self,
        cmd: PatchGroupCollaborationDefinitionCommand,
    ) -> Result<GroupCollaborationDefinitionView, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "group collaboration definition API is not implemented".to_string(),
        ))
    }

    async fn upgrade_group_collaboration_definition(
        &self,
        cmd: UpgradeGroupCollaborationDefinitionCommand,
    ) -> Result<GroupCollaborationDefinitionView, CollaborationRuntimeError> {
        let _ = cmd;
        Err(CollaborationRuntimeError::InvalidRequest(
            "group collaboration definition API is not implemented".to_string(),
        ))
    }

    /// Process one bounded candidate batch. Partial progress returns its count;
    /// a batch with candidate errors and no progress returns an error so the
    /// scheduler can back off instead of treating a failure as an idle scan.
    async fn process_expired_node_timeouts(
        &self,
        limit: usize,
        timeout_grace_ms: u64,
    ) -> Result<usize, CollaborationRuntimeError> {
        let _ = (limit, timeout_grace_ms);
        Ok(0)
    }

    /// Reconcile checkpoint-backed startup, completed-node progression, saved
    /// failure actions and persisted Judging work in one bounded Pending/Running page. Judge takeover uses a fenced
    /// Node lease and the original input/attempt. Never resend a Running Bot or
    /// infer an unpersisted opening/publication. Terminal Sessions have a separate page.
    async fn recover_state_machine_progression(
        &self,
        after_run_id: Option<String>,
        limit: usize,
    ) -> Result<StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        let _ = (after_run_id, limit);
        Err(CollaborationRuntimeError::InvalidRequest(
            "State-machine progression recovery is not configured".into(),
        ))
    }

    /// Replay local immutable history checkpoints, including terminal Runs.
    /// Cursor contains both Run and operation key; never performs network delivery.
    async fn recover_state_machine_history(&self, cursor: Option<String>, limit: usize)
        -> Result<StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        let _ = (cursor, limit);
        Err(CollaborationRuntimeError::InvalidRequest("history recovery is not configured".into()))
    }

    /// Retire unfinished dispatch/Chat work and Node leases for terminal Runs.
    /// Independent bounded cursor; no compilation, delivery or result changes.
    async fn cleanup_state_machine_terminal_work(&self, after_run_id: Option<String>, limit: usize)
        -> Result<StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        let _ = (after_run_id, limit);
        Err(CollaborationRuntimeError::InvalidRequest("terminal cleanup is not configured".into()))
    }

    /// Recover persisted terminal IM intents, including already completed
    /// Sessions. Uses an independent bounded Run cursor; no Run outcome changes.
    async fn recover_state_machine_terminal_im(&self, after_run_id: Option<String>, limit: usize)
        -> Result<StateMachineProgressionRecoveryPage, CollaborationRuntimeError> {
        let _ = (after_run_id, limit);
        Err(CollaborationRuntimeError::InvalidRequest("terminal IM recovery is not configured".into()))
    }

    /// Complete still-Running Service Sessions from their terminal Run's saved
    /// result and activation, preserving normal callback dispatch and preparing
    /// terminal IM intents before the Session leaves the recovery page.
    async fn recover_state_machine_sessions(
        &self,
        after_session_id: Option<String>,
        limit: usize,
    ) -> Result<StateMachineSessionRecoveryPage, CollaborationRuntimeError> {
        let _ = (after_session_id, limit);
        Err(CollaborationRuntimeError::InvalidRequest(
            "State-machine Session recovery is not configured".into(),
        ))
    }

    /// True when this composition mounted the caller orchestration wiring
    /// (instance registrar and/or protected node dispatch port). Routes
    /// may offer OPPORTUNISTIC caller associations only when this is
    /// true: an association template built in an unwired composition is
    /// rejected wholesale by the §15.90 no-registrar guard, so gate every
    /// non-explicit producer on this report.
    fn caller_orchestration_wired(&self) -> bool {
        false
    }
}
