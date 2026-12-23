//! Deterministic workloads supplied to the real processor by the test host.
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::session::Checkpoint;
use bcs_service_api::{core::dist_runner::*, port::dist_agent::*};
use std::sync::atomic::{AtomicUsize, Ordering};
pub struct Directory;
#[async_trait]
impl DistSessionDirectoryPort for Directory {
    async fn authorize(&self, _: &TaskScope, _: &SessionTarget) -> Result<(), DirectoryError> {
        Ok(())
    }
    async fn resolve(
        &self,
        _: &TaskScope,
        _: &SessionTarget,
    ) -> Result<FrozenSessionProposal, DirectoryError> {
        Err(DirectoryError::NotFound)
    }

}
#[derive(Default)]
pub struct Runner {
    pub calls: AtomicUsize,
}
#[async_trait::async_trait]
impl DistRunnerCoreService for Runner {
    fn validate_session(
        &self, _: &SessionSpec, _: &serde_json::Value,
    ) -> Result<std::sync::Arc<dyn std::any::Any + Send + Sync>, RunnerError> {
        Ok(std::sync::Arc::new(()))
    }
    async fn init(&self, _: &EvaluationContext<'_>) -> Result<RunnerState, RunnerError> {
        Ok(RunnerState {
            format_version: 1,
            value: serde_json::Value::Null,
        })
    }
    async fn reduce(
        &self,
        context: &EvaluationContext<'_>,
        state: &RunnerState,
        inputs: &[RunnerInput],
    ) -> Result<Decision, RunnerError> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        let mut actions = vec![];
        let mut next_state = state.clone();
        for input in inputs {
            if let RunnerInput::Start {
                tid,
                payload: Payload::Inline(value),
                ..
            } = input
            {
                // The Gateway story supplies its deterministic workload as an A2A DataPart.
                let value = value.get("parts").and_then(|parts| parts.as_array()).and_then(|parts| parts.first()).and_then(|part| part.get("data")).unwrap_or(value);
                let mode = value["mode"].as_str().unwrap_or("finish");
                next_state.value = serde_json::json!({"mode": mode});
                match mode {
                    "interaction" | "stream" | "dispatch" => {
                        actions.push(ActionIntent::StartDispatch(dispatch_request(context, tid)));
                        if mode == "interaction" {
                            actions.push(ActionIntent::SetStatus {
                                tid: tid.clone(),
                                status: TaskStatus::InputRequired,
                                interactions: vec![Interaction {
                                    id: InteractionId("confirm".into()),
                                    origin: InteractionOrigin::Dispatch { did: dispatch_id(tid) },
                                    prompt: None,
                                    kind: InteractionKind::HumanInput,
                                }],
                            });
                        } else if mode == "stream" {
                            actions.push(show(tid, Payload::Inline(serde_json::json!("seed"))));
                        }
                    }
                    "invalid-decision" => actions.push(ActionIntent::FinishTask {
                        tid: Tid("not-the-running-task".into()),
                        status: TerminalStatus::Completed,
                        result: Payload::Inline(serde_json::Value::Null),
                    }),
                    "fail" => actions.push(ActionIntent::FinishTask {
                        tid: tid.clone(),
                        status: TerminalStatus::Failed,
                        result: Payload::Inline(value["result"].clone()),
                    }),
                    "unsupported-format" => return Err(RunnerError::UnsupportedFormat { format: 99 }),
                    "hold" => actions.push(ActionIntent::SetStatus {
                        tid: tid.clone(),
                        status: TaskStatus::Working,
                        interactions: vec![],
                    }),
                    _ => {
                        let size = value["bytes"].as_u64().unwrap_or(12).min(1_048_576) as usize;
                        let payload = Payload::Inline(serde_json::json!("x".repeat(size)));
                        actions.push(ActionIntent::Show {
                            tid: tid.clone(),
                            source: CorrelationKey("answer".into()),
                            artifact_id: ArtifactId("answer".into()),
                            class: OutputClass::Output,
                            completion: ArtifactCompletion::Completed,
                            update: if mode == "append" {
                                ArtifactUpdate::AppendText { delta: payload }
                            } else {
                                ArtifactUpdate::Upsert { content: payload }
                            },
                        });
                        actions.push(ActionIntent::FinishTask {
                            tid: tid.clone(),
                            status: TerminalStatus::Completed,
                            result: Payload::Inline(serde_json::json!({"finished":true})),
                        });
                    }
                }
            } else if let RunnerInput::HumanReply { tid, payload, .. } = input {
                actions.push(ActionIntent::ContinueDispatch {
                    did: dispatch_id(tid),
                    input: PendingInput {
                        seq: InputSeq(1),
                        input_id: InputId(format!("{}.reply", tid.0)),
                        business_digest: Digest("fixture-reply".into()),
                        payload: payload.clone(),
                    },
                });
                actions.push(show(tid, payload.clone()));
                actions.push(ActionIntent::SetStatus {
                    tid: tid.clone(),
                    status: TaskStatus::Working,
                    interactions: vec![],
                });
            } else if let RunnerInput::Agent { tid, event } = input
                && next_state.value["mode"] == "stream"
            {
                actions.push(show(tid, event.payload.clone()));
            }
        }
        Ok(Decision {
            next_state,
            actions,
            next_deadlines: vec![],
        })
    }
}
pub fn dispatch_id(tid: &Tid) -> Did {
    Did(format!("{}.dispatch", tid.0))
}
pub fn participant() -> AuthorizedAgent {
    AuthorizedAgent {
        agent: AgentId("fixture-agent".into()),
    }
}
fn dispatch_request(c: &EvaluationContext<'_>, tid: &Tid) -> DispatchRequest {
    let p = &c.spec.authorized_agents[0];
    DispatchRequest {
        schema_version: 1,
        sid: c.spec.sid.clone(),
        tid: tid.clone(),
        did: dispatch_id(tid),
        source: CorrelationKey("answer".into()),
        attempt: 1,
        agent: p.agent.clone(),
        downstream_context: None,
        request: Payload::Inline(serde_json::json!("fixture request")),
        deadline: TimestampMillis(c.now.0 + 60_000),
    }
}
fn show(tid: &Tid, delta: Payload) -> ActionIntent {
    ActionIntent::Show {
        tid: tid.clone(),
        source: CorrelationKey("answer".into()),
        artifact_id: ArtifactId("answer".into()),
        class: OutputClass::Output,
        completion: ArtifactCompletion::InProgress,
        update: ArtifactUpdate::AppendText { delta },
    }
}
pub fn initial() -> Checkpoint {
    Checkpoint {
        format_version: 1,
        commit_seq: CommitSeq(0),
        consumed: None,
        tasks: Default::default(),
        downstream_contexts: Default::default(),
        pending_cancel_did: None,
        runner_state: None,
        dispatch_seq: Default::default(),
        deadlines: vec![],
        deadline_history: Default::default(),
        view_drafts: Default::default(),
        last_event_id: None,
        outbox: None,
    }
}
pub fn scope() -> TaskScope {
    TaskScope {
        tenant: TenantId("singlebox".into()),
        principal: PrincipalId("worker-story".into()),
    }
}
pub fn specification(sid: Sid) -> SessionSpec {
    SessionSpec {
        context_mode: ContextMode::DownstreamAssigned, external_context_id: None,
        expires_at_ms: TimestampMillis(0),
        schema_version: 1,
        sid,
        shard: ShardId(1),
        scope: scope(),
        target: SessionTarget::Group { group: GroupId("fixture".into()) },
        mode_envelope: ModeConfigEnvelope {
            mode: CollaborationMode::StateMachine,
            mode_version: 1,
            revision: "1".into(),
            digest: Digest("fixture".into()),
            payload: Payload::Inline(serde_json::json!({})),
        },
        authorized_agents: vec![participant()],
        limits: SessionLimits {
            max_queued_tasks: 32,
            task_timeout_millis: 60_000,
            max_inline_bytes: 65_536,
        },
        digest: Digest("fixture".into()),
        created_at: TimestampMillis(0),
    }
}
pub fn metadata(spec: &SessionSpec, tid: Tid) -> TaskSnapshot {
    TaskSnapshot {
        deadline: None,
        schema_version: 2,
        scope: spec.scope.clone(),
        sid: spec.sid.clone(),
        tid,
        content: TaskContent {
            detail: Default::default(),
            status: TaskStatus::Submitted,
            interactions: vec![],
            snapshot: Payload::Inline(serde_json::json!({"format_version":1,"units":[]})),
            result_ref: None,
        },
        output_limits: PHASE_ONE_OUTPUT_LIMITS,
        output_usage: OutputUsage::default(),
        snapshot_event_id: None,
        source_commit: CommitSeq(0),
        created_at: TimestampMillis(0),
        updated_at: TimestampMillis(0),
    }
}
