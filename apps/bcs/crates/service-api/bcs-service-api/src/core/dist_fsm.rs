//! Group-only mode payload. Generic session/dispatch contracts stay mode-agnostic.
use bcs_domain::collaboration::{StateMachineDefinition, StateMachineNodeKind};
use bcs_dist_model::*;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use super::dist_runner::RunnerError;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FsmNodeBinding {
    pub node: CorrelationKey,
    pub agent: AgentId,
    pub binding_version: BindingVersion,
    pub query_by_task: bool,
    pub query_by_request: bool,
    pub isolated_memory: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FsmModeConfig {
    pub workflow: WorkflowRef,
    pub definition: StateMachineDefinition,
    pub participants: Vec<FsmNodeBinding>,
}

/// Executor-declared bounds for the strict FSM plane (D0 decision threshold:
/// BotTask-only acyclic DAGs with a single designated final output node,
/// serial or fan-out-join wiring and bounded per-node retry).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FsmCapabilities {
    /// Node kinds this runtime can dispatch. A workflow containing any node
    /// outside this set is rejected at validate() time, never accepted and
    /// suspended. Judge/Loop/HumanInput are excluded at D0.
    pub dispatchable_node_kinds: Vec<StateMachineNodeKind>,
    /// Highest per-node attempt count admitted. A node asking for more is
    /// clamped down to this ceiling; a missing bound means one attempt.
    pub max_attempts: u32,
    /// Maximum parallel transition targets admitted on one node (fan-out).
    pub max_fan_out: u32,
}

/// Frozen, normalized view of a publishable workflow. Reducers and the group
/// directory consume this instead of re-deriving graph rules per publication.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ValidatedWorkflow {
    /// The pinned revision this validation was derived from. An in-flight
    /// round keeps this revision even after a newer one is published.
    pub pinned: WorkflowRef,
    /// The single zero in-degree source node.
    pub entry: CorrelationKey,
    /// The designated single final node: the only source of round product.
    pub final_node: CorrelationKey,
    /// Clamped per-node attempt bounds (final node included).
    pub max_attempts: BTreeMap<String, u32>,
    /// Per-node dispatch timeouts in milliseconds (node override, then the
    /// definition defaults, then the session task timeout).
    pub node_timeout_millis: BTreeMap<String, u64>,
}

/// Shared publication gate for strict-FSM workflows: a pure function over a
/// frozen session spec, a workflow definition and the executor's declared
/// capabilities. Callable with no store, network, clock or randomness. A
/// rejection here happens before any Task exists. The strict group directory
/// reuses this same trait (do not re-derive node whitelists at the Gateway).
pub trait FsmValidatorCoreService: Send + Sync {
    fn validate(
        &self,
        config: &FsmModeConfig,
        limits: &SessionLimits,
        supported: &FsmCapabilities,
    ) -> Result<ValidatedWorkflow, RunnerError>;
}
