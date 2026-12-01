//! Real typed SPI registry; no alternate reducer or legacy SessionSpec.
use super::{NOW, ROUND_DEADLINE_MS, StateMachineDefinition};
use bcs_dist_model::*;
use bcs_dist_runner_fsm::FsmReducerRunner;
use bcs_dist_worker::RunnerRegistry;
use bcs_service_api::core::{
    dist_fsm::{FsmModeConfig, FsmNodeBinding},
    dist_runner::*,
};
use futures::executor::block_on;
pub fn full_config(spec: &SessionSpec) -> FsmModeConfig {
    let Payload::Inline(raw) = &spec.mode_envelope.payload else {
        panic!("fixture config")
    };
    serde_json::from_value(raw.clone()).unwrap()
}
pub fn spec_for(graph: &StateMachineDefinition, version: u8) -> SessionSpec {
    let limits = SessionLimits {
        max_queued_tasks: 32,
        max_task_steps: 512,
        task_timeout_millis: ROUND_DEADLINE_MS as u64,
        max_inline_bytes: 65_536,
    };
    let bindings: Vec<_> = graph
        .nodes
        .keys()
        .map(|id| FsmNodeBinding {
            node: CorrelationKey(id.clone()),
            agent: AgentId(format!("agent-{id}")),
            binding_version: BindingVersion(format!("binding-{version}")),
            query_by_request: true,
            query_by_task: true,
            isolated_memory: true,
        })
        .collect();
    let workflow = WorkflowRef {
        definition_id: "fixture-definition".into(),
        revision: format!("v{version}"),
        digest: bcs_dist_encoding::fsm_revision_digest(
            &serde_json::to_value(graph).unwrap(),
            &serde_json::to_value(&bindings).unwrap(),
            &serde_json::to_value(&limits).unwrap(),
        ),
    };
    let agents = bindings
        .iter()
        .map(|b| AuthorizedAgent {
            agent: b.agent.clone(),
        })
        .collect();
    let cfg = FsmModeConfig {
        workflow,
        definition: graph.clone(),
        participants: bindings,
    };
    let raw = serde_json::to_value(cfg).unwrap();
    let digest = bcs_dist_encoding::digest_json(&raw);
    SessionSpec {
        schema_version: SESSION_SCHEMA_VERSION,
        sid: Sid("s0042.fixture".into()),
        shard: ShardId(42),
        scope: TaskScope {
            tenant: TenantId("tenant".into()),
            principal: PrincipalId("principal".into()),
        },
        target: SessionTarget::Group {
            group: GroupId("fixture-group".into()),
        },
        mode_envelope: ModeConfigEnvelope {
            mode: CollaborationMode::StateMachine,
            mode_version: 1,
            revision: format!("v{version}"),
            digest: digest.clone(),
            payload: Payload::Inline(raw),
        },
        authorized_agents: agents,
        limits,
        digest,
        created_at: TimestampMillis(0),
    }
}
pub struct Round {
    pub spec: SessionSpec,
    pub workflow: StateMachineDefinition,
    tid: Option<Tid>,
    state: Option<RunnerState>,
}
impl Round {
    pub fn open(workflow: StateMachineDefinition, version: u8) -> Self {
        Self {
            spec: spec_for(&workflow, version),
            workflow,
            tid: None,
            state: None,
        }
    }
    pub fn checked(
        &self,
        spec: &SessionSpec,
        graph: &StateMachineDefinition,
        inputs: &[RunnerInput],
    ) -> Result<Decision, RunnerError> {
        let runner = RunnerRegistry::new(FsmReducerRunner::d0());
        let mut cfg = full_config(spec);
        cfg.definition = graph.clone();
        let config = runner.validate_session(spec, &serde_json::to_value(cfg).unwrap())?;
        let tid = self
            .tid
            .as_ref()
            .or_else(|| {
                inputs.iter().find_map(|i| {
                    if let RunnerInput::GroupStart { input } = i {
                        Some(&input.key.tid)
                    } else {
                        None
                    }
                })
            })
            .expect("task identity");
        let ctx = EvaluationContext {
            spec,
            config: config.as_ref(),
            tid,
            downstream_generation: 0,
            now: TimestampMillis(NOW),
        };
        let initial;
        let state = if let Some(s) = &self.state {
            s
        } else {
            initial = block_on(runner.init(&ctx))?;
            &initial
        };
        block_on(runner.reduce(&ctx, state, inputs))
    }
    pub fn step(&mut self, inputs: &[RunnerInput]) -> Decision {
        let d = self.checked(&self.spec, &self.workflow, inputs).unwrap();
        if self.tid.is_none() {
            self.tid = inputs.iter().find_map(|i| {
                if let RunnerInput::GroupStart { input } = i {
                    Some(input.key.tid.clone())
                } else {
                    None
                }
            });
        }
        self.state = Some(d.next_state.clone());
        d
    }
    /// Dispatched (node, attempt, did) tuples in emission order.
    pub fn dispatches(decision: &Decision) -> Vec<(String, u32, String)> {
        decision
            .actions
            .iter()
            .filter_map(|action| match action {
                ActionIntent::StartDispatch(spec) => {
                    Some((spec.source.0.clone(), spec.attempt, spec.did.0.clone()))
                }
                _ => None,
            })
            .collect()
    }

    /// Cancel-requested dispatch ids in emission order.
    pub fn cancels(decision: &Decision) -> Vec<String> {
        decision
            .actions
            .iter()
            .filter_map(|action| match action {
                ActionIntent::CancelDispatch { did, .. } => Some(did.0.clone()),
                _ => None,
            })
            .collect()
    }

    pub fn finished(decision: &Decision) -> Vec<(TerminalStatus, Payload)> {
        decision
            .actions
            .iter()
            .filter_map(|action| match action {
                ActionIntent::FinishTask { status, result, .. } => Some((*status, result.clone())),
                _ => None,
            })
            .collect()
    }
}
pub fn dispatch_of(decision: &Decision, node: &str) -> (u32, String) {
    let hits: Vec<_> = Round::dispatches(decision)
        .into_iter()
        .filter(|(n, _, _)| n == node)
        .collect();
    assert_eq!(hits.len(), 1, "one dispatch for {node}");
    (hits[0].1, hits[0].2.clone())
}
