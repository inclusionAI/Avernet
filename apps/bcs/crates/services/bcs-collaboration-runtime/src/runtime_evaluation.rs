use super::*;

impl CollaborationRuntime {
    pub(super) async fn evaluate_node_outcome(
        &self,
        compiled: &CompiledStateMachine,
        run: &StateMachineRun,
        node_id: &str,
        attempt: i32,
        artifact_text: &str,
    ) -> Result<JudgeEvaluationResult, CollaborationRuntimeError> {
        let state_machine = match &compiled.definition.runtime {
            CollaborationRuntimeDefinition::StateMachine(state_machine) => state_machine,
            _ => return Ok(JudgeEvaluationResult::Outcome("complete".to_string(), None)),
        };
        let Some(node) = state_machine.nodes.get(node_id) else {
            return Ok(JudgeEvaluationResult::Outcome("complete".to_string(), None));
        };
        let Some(judge) = &node.judge else {
            return Ok(JudgeEvaluationResult::Outcome("complete".to_string(), None));
        };
        let upstream_outputs = self
            .judge_upstream_outputs(compiled, &run.run_id, node_id)
            .await?;
        let judge_type = judge
            .judge_type
            .clone()
            .unwrap_or_else(|| "llm".to_string());
        let allowed_outcomes = judge.outcomes.clone();
        let judge_timeout_ms = node
            .node_timeout_ms
            .or(state_machine.defaults.node_timeout_ms)
            .unwrap_or(DEFAULT_JUDGE_TIMEOUT_MS)
            .max(1);
        info!(
            run_id = %run.run_id,
            node_id = %node_id,
            attempt = attempt,
            judge_type = %judge_type,
            allowed_outcomes = ?allowed_outcomes,
            timeout_ms = judge_timeout_ms,
            "state_machine: judge evaluation started"
        );
        let started_at = Instant::now();
        let decision = match tokio::time::timeout(
            Duration::from_millis(judge_timeout_ms),
            self.judge.judge(JudgeRequest {
                run_id: run.run_id.clone(),
                node_id: node_id.to_string(),
                attempt,
                judge_type: judge_type.clone(),
                criteria: judge.criteria.clone(),
                allowed_outcomes: allowed_outcomes.clone(),
                input: run.input.clone(),
                upstream_outputs,
                artifact_text: artifact_text.to_string(),
            }),
        )
        .await
        {
            Ok(Ok(decision)) => decision,
            Ok(Err(error)) => {
                let elapsed_ms = elapsed_ms(started_at);
                let provider_error = judge_service_error_message(&error);
                let failure =
                    format!("judge failed for node {node_id} attempt {attempt}: {provider_error}");
                warn!(
                    run_id = %run.run_id,
                    node_id = %node_id,
                    attempt = attempt,
                    judge_type = %judge_type,
                    elapsed_ms = elapsed_ms,
                    error = %provider_error,
                    "state_machine: judge evaluation failed"
                );
                let details = self.judge_failure_details(
                    run,
                    node_id,
                    attempt,
                    &judge_type,
                    &allowed_outcomes,
                    "judge_failed",
                    &provider_error,
                    None,
                    elapsed_ms,
                );
                return Ok(JudgeEvaluationResult::Failed(failure, details));
            }
            Err(_) => {
                let elapsed_ms = elapsed_ms(started_at);
                let failure = format!(
                    "judge timed out for node {node_id} attempt {attempt} after {judge_timeout_ms}ms"
                );
                warn!(
                    run_id = %run.run_id,
                    node_id = %node_id,
                    attempt = attempt,
                    judge_type = %judge_type,
                    timeout_ms = judge_timeout_ms,
                    elapsed_ms = elapsed_ms,
                    "state_machine: judge evaluation timed out"
                );
                let details = self.judge_failure_details(
                    run,
                    node_id,
                    attempt,
                    &judge_type,
                    &allowed_outcomes,
                    "judge_timeout",
                    &failure,
                    Some(judge_timeout_ms),
                    elapsed_ms,
                );
                return Ok(JudgeEvaluationResult::Failed(failure, details));
            }
        };
        let elapsed_ms = elapsed_ms(started_at);
        if !allowed_outcomes
            .iter()
            .any(|outcome| outcome == &decision.outcome)
        {
            let failure = format!(
                "judge outcome is not declared by node {node_id}: {}",
                decision.outcome
            );
            warn!(
                run_id = %run.run_id,
                node_id = %node_id,
                attempt = attempt,
                judge_type = %judge_type,
                outcome = %decision.outcome,
                elapsed_ms = elapsed_ms,
                "state_machine: judge evaluation returned invalid outcome"
            );
            let details = self.judge_failure_details(
                run,
                node_id,
                attempt,
                &judge_type,
                &allowed_outcomes,
                "judge_invalid_outcome",
                &failure,
                None,
                elapsed_ms,
            );
            return Ok(JudgeEvaluationResult::Failed(failure, details));
        }
        info!(
            run_id = %run.run_id,
            node_id = %node_id,
            attempt = attempt,
            judge_type = %judge_type,
            outcome = %decision.outcome,
            elapsed_ms = elapsed_ms,
            "state_machine: judge evaluation completed"
        );
        Ok(JudgeEvaluationResult::Outcome(decision.outcome.clone(), Some(decision)))
    }

    pub(super) fn judge_failure_details(
        &self,
        run: &StateMachineRun,
        node_id: &str,
        attempt: i32,
        judge_type: &str,
        allowed_outcomes: &[String],
        reason: &str,
        error: &str,
        timeout_ms: Option<u64>,
        elapsed_ms: u64,
    ) -> Value {
        serde_json::json!({
                    "run_id": run.run_id.clone(),
                    "node_id": node_id,
                    "attempt": attempt,
                    "reason": reason,
                    "error": error,
                    "judge_type": judge_type,
                    "allowed_outcomes": allowed_outcomes,
                    "timeout_ms": timeout_ms,
                    "elapsed_ms": elapsed_ms,
                })
    }

    pub(super) async fn judge_upstream_outputs(
        &self,
        compiled: &CompiledStateMachine,
        run_id: &str,
        node_id: &str,
    ) -> Result<Vec<JudgeArtifact>, CollaborationRuntimeError> {
        let upstreams = compiled
            .upstreams
            .get(node_id)
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        let mut artifacts = Vec::new();
        for upstream_id in upstreams {
            if let Some(node_run) = self.runs.get_node_run(run_id, upstream_id).await? {
                if !crate::loop_context::projects_upstream_artifact(compiled.execution_plan.as_ref(), node_id, &node_run) {
                    continue;
                }
                if let Some(text) = node_run.artifact_text {
                    artifacts.push(JudgeArtifact {
                        node_id: upstream_id.clone(),
                        text,
                    });
                }
            }
        }
        Ok(artifacts)
    }
}
