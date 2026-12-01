//! Select exactly one installed runner from the frozen target/mode pair.
//! Never probe runners successively: a digest, authorization or format error
//! from the selected mode is final. Single-mode deployments still use RunnerRegistry.
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::core::dist_runner::*;
use std::{any::Any, sync::Arc};

pub struct TargetRunners {
    direct: Arc<dyn DistRunnerCoreService>,
    group: Arc<dyn DistRunnerCoreService>,
}

impl TargetRunners {
    pub fn new(direct: Arc<dyn DistRunnerCoreService>, group: Arc<dyn DistRunnerCoreService>) -> Self {
        Self { direct, group }
    }

    fn select(&self, spec: &SessionSpec) -> Result<&dyn DistRunnerCoreService, RunnerError> {
        match (&spec.target, spec.mode_envelope.mode) {
            (SessionTarget::DirectAgent { agent }, CollaborationMode::DirectA2a)
                if matches!(spec.authorized_agents.as_slice(), [a] if &a.agent == agent) => Ok(self.direct.as_ref()),
            (SessionTarget::Group { .. }, CollaborationMode::StateMachine) => Ok(self.group.as_ref()),
            _ => Err(RunnerError::InvalidWorkflow { code: "target_mode_mismatch".into() }),
        }
    }
}

#[async_trait]
impl DistRunnerCoreService for TargetRunners {
    fn shares_session_downstream_context(&self, spec: &SessionSpec) -> bool {
        self.select(spec).is_ok_and(|runner| runner.shares_session_downstream_context(spec))
    }
    fn validate_session(&self, spec: &SessionSpec, raw: &serde_json::Value) -> Result<Arc<dyn Any + Send + Sync>, RunnerError> {
        self.select(spec)?.validate_session(spec, raw)
    }
    async fn init(&self, ctx: &EvaluationContext<'_>) -> Result<RunnerState, RunnerError> {
        self.select(ctx.spec)?.init(ctx).await
    }
    async fn reduce(&self, ctx: &EvaluationContext<'_>, state: &RunnerState, inputs: &[RunnerInput]) -> Result<Decision, RunnerError> {
        self.select(ctx.spec)?.reduce(ctx, state, inputs).await
    }
}
