//! One distributed task drives one downstream A2A call. The Worker owns
//! durability, dispatch supervision, cancellation fencing and ephemeral thinking.
mod output;

use async_trait::async_trait;
use bcs_dist_encoding::{connector::input_request_id, digest_json};
use bcs_dist_model::*;
use bcs_service_api::core::dist_runner::*;
use output::Artifacts;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;

#[derive(Debug, Default)]
pub struct DirectA2aRunner;

#[derive(Debug, Default, Clone, Serialize, Deserialize)]
pub struct DirectA2aState {
    deadline: Option<TimestampMillis>,
    replies: u64,
    #[serde(default)]
    has_description: bool,
    batch: Option<Digest>,
    waiting_message: Option<Digest>,
    waiting_message_id: Option<String>,
    awaiting: Option<WaitingState>,
    #[serde(default)]
    seen: std::collections::BTreeSet<Digest>,
    artifacts: Artifacts,
}

fn invalid(code: &str) -> RunnerError {
    RunnerError::InvalidWorkflow { code: code.to_owned() }
}

fn corrupt(code: &str) -> RunnerError {
    RunnerError::CorruptState { code: code.to_owned() }
}

fn content(payload: &Payload) -> Result<&Value, RunnerError> {
    match payload {
        Payload::Inline(value) => Ok(value),
        Payload::Ref(_) => Err(corrupt("unresolved_direct_input")),
    }
}

#[async_trait]
impl CollaborationModeRunnerService for DirectA2aRunner {
    type Config = AuthorizedAgent;
    type State = DirectA2aState;

    fn mode(&self) -> CollaborationMode {
        CollaborationMode::DirectA2a
    }

    fn shares_session_downstream_context(&self) -> bool {
        true
    }

    fn parse_and_validate_config(
        &self,
        raw: &Value,
        agents: &[AuthorizedAgent],
        _: &SessionLimits,
    ) -> Result<Self::Config, RunnerError> {
        let [binding] = agents else {
            return Err(invalid("expected_one_direct_agent"));
        };
        if binding.agent.0.is_empty()
            || raw.get("agent").and_then(Value::as_str) != Some(binding.agent.0.as_str())
        {
            return Err(invalid("direct_agent_config_mismatch"));
        }
        Ok(binding.clone())
    }

    async fn init_task(
        &self,
        spec: &SessionSpec,
        config: &Self::Config,
        _: &Tid,
        _: &BTreeMap<AgentId, String>,
        _: TimestampMillis,
    ) -> Result<Self::State, RunnerError> {
        if !matches!(&spec.target, SessionTarget::DirectAgent { agent } if agent == &config.agent) {
            return Err(invalid("direct_agent_target_mismatch"));
        }
        Ok(DirectA2aState::default())
    }

    async fn reduce_task(
        &self,
        spec: &SessionSpec,
        config: &Self::Config,
        tid: &Tid,
        downstream_contexts: &BTreeMap<AgentId, String>,
        state: &Self::State,
        inputs: &[RunnerInput],
        _now: TimestampMillis,
    ) -> Result<TypedDecision<Self::State>, RunnerError> {
        let did = Did(format!("{}.agent.1", tid.0));
        let mut state = state.clone();
        let mut actions = Vec::new();
        for input in inputs {
            match input {
                RunnerInput::Start { tid: task, payload, deadline }
                    if task == tid && state.deadline.is_none() =>
                {
                    let deadline = *deadline;
                    state.deadline = Some(deadline);
                    actions.push(ActionIntent::StartDispatch(DispatchRequest {
                        schema_version: DISPATCH_SCHEMA_VERSION,
                        sid: spec.sid.clone(),
                        tid: tid.clone(),
                        did: did.clone(),
                        source: CorrelationKey("agent".into()),
                        attempt: 1,
                        agent: config.agent.clone(),
                        downstream_context: match spec.context_mode {
                            ContextMode::DownstreamAssigned => downstream_contexts.get(&config.agent).cloned(),
                            ContextMode::CallerProvided => Some(spec.external_context_id.clone()
                                .filter(|id| valid_context_id(id))
                                .ok_or_else(|| invalid("invalid_external_context_id"))?),
                        },
                        request: payload.clone(),
                        deadline,
                    }));
                }
                RunnerInput::HumanReply { tid: task, waiting_input_id, payload, input_id, .. } if task == tid => {
                    if state.awaiting.as_ref().is_none_or(|wait| &wait.input_id != waiting_input_id) {
                        continue;
                    }
                    let message = content(payload)?;
                    let structured = message["extensions"].as_array().is_some_and(|a| a.iter().any(|v| v == HITL_V1));
                    if structured != state.batch.is_some() || (structured && batch_digest(message, "resolve")? != state.batch) {
                        return Err(invalid("stale_hitl_reply"));
                    }
                    let mut delivery = message.clone();
                    if structured {
                        delivery["waitingDigest"] = json!(state.waiting_message);
                        delivery["waitingMessageId"] = json!(state.waiting_message_id.take());
                    }
                    state.batch = None;
                    state.awaiting = None;
                    state.replies = state
                        .replies
                        .checked_add(1)
                        .ok_or_else(|| corrupt("direct_input_sequence_overflow"))?;
                    let seq = InputSeq(state.replies);
                    actions.push(ActionIntent::ContinueDispatch {
                        did: did.clone(),
                        input: PendingInput {
                            seq,
                            input_id: InputId(input_request_id(&did, seq).0),
                            business_digest: digest_json(&delivery),
                            payload: Payload::Inline(delivery),
                        },
                    });
                    report(&mut actions, tid, TaskStatus::Working, StatusDetail {
                        reply: Some(input_id.clone()), ..Default::default()
                    });
                }
                RunnerInput::Agent { tid: task, event, input_id } if task == tid && event.did == did => {
                    let value = content(&event.payload)?;
                    if matches!(event.kind, AgentEventKind::ContextBound { .. }) { continue; }
                    if !bcs_dist_encoding::connector::matches_frame(&event.kind, value) {
                        return Err(invalid("direct_frame_kind"));
                    }
                    if event.kind == AgentEventKind::ArtifactDelta {
                        state.artifacts.delta(tid, event.holder_epoch, &value["artifactUpdate"], &mut actions)?;
                        continue;
                    }
                    let snapshot = value.get("task");
                    let status = snapshot.or_else(|| value.get("statusUpdate")).map(|u| &u["status"]);
                    let mut detail = detail_of(value, status);
                    let observed = state.observation(tid, &mut detail, &mut actions)?;
                    match &event.kind {
                        AgentEventKind::Stream => {
                            if let Some(task) = snapshot { state.artifacts.baseline(tid, &task["artifacts"], &mut actions); }
                            let next = match status.and_then(|s| s["state"].as_str()) {
                                Some("TASK_STATE_SUBMITTED") => TaskStatus::Submitted,
                                Some("TASK_STATE_WORKING") => TaskStatus::Working,
                                _ => continue,
                            };
                            if state.awaiting.is_some() && next != TaskStatus::Working { continue; }
                            // Observations never overwrite progress. A Working Task can
                            // still confirm that an external authorization completed.
                            if observed && (snapshot.is_none() || state.awaiting.is_none()) {
                                if let Some(metadata) = detail.task_metadata {
                                    actions.push(ActionIntent::SetTaskMetadata { tid: tid.clone(), metadata });
                                }
                                continue;
                            }
                            if snapshot.is_some() && state.awaiting.is_none() && !state.has_description
                                && detail.is_empty() && next == TaskStatus::Working { continue; }
                            state.has_description = detail.update.is_some() || next == TaskStatus::Submitted;
                            state.awaiting = None;
                            state.batch = None;
                            report(&mut actions, tid, next, detail);
                        }
                        AgentEventKind::Waiting { status: waiting } => {
                            let auth = *waiting == TaskStatus::AuthRequired;
                            let status = status.ok_or_else(|| invalid("missing_wait_status"))?;
                            detail.waiting = Some(state.suspend(status, input_id, auth, event.retry_refused)?);
                            if let Some(task) = snapshot { state.artifacts.snapshot(tid, &task["artifacts"], &mut actions); }
                            report(&mut actions, tid, *waiting, detail);
                        }
                        AgentEventKind::Terminal { status: terminal } => {
                            if *terminal == TerminalStatus::Completed {
                                state.artifacts.final_output(tid, value, &mut actions);
                            } else if let Some(task) = snapshot {
                                state.artifacts.snapshot(tid, &task["artifacts"], &mut actions);
                            }
                            if !detail.is_empty() { report(&mut actions, tid, (*terminal).into(), detail); }
                            actions.push(ActionIntent::FinishTask {
                                tid: tid.clone(), status: *terminal, result: event.payload.clone(),
                            });
                            state.deadline = None;
                            break;
                        }
                        AgentEventKind::ArtifactDelta | AgentEventKind::ContextBound { .. } => {}
                    }
                }
                RunnerInput::Timeout(Deadline {
                    kind: DeadlineKind::Dispatch { tid: task, did: dispatch },
                    ..
                }) if task == tid && dispatch == &did => {
                    actions.push(ActionIntent::CancelDispatch {
                        did: did.clone(),
                        intent: CancelIntent {
                            request_id: RequestId(format!("{}:timeout", did.0)),
                            reason: Some("DispatchDeadlineExceeded".into()),
                        },
                    });
                    actions.push(ActionIntent::FinishTask {
                        tid: tid.clone(),
                        status: TerminalStatus::Failed,
                        result: Payload::Inline(json!({"code": "DispatchDeadlineExceeded"})),
                    });
                    state.deadline = None;
                    break;
                }
                _ => return Err(corrupt("unexpected_direct_input")),
            }
        }
        // Worker replaces the runner's deadline set after each committed reduction.
        let next_deadlines = state
            .deadline
            .map(|at| Deadline {
                id: DeadlineId(format!("{}.deadline", did.0)),
                at,
                kind: DeadlineKind::Dispatch { tid: tid.clone(), did },
            })
            .into_iter()
            .collect();
        Ok(TypedDecision { next_state: state, actions, next_deadlines })
    }
}

fn report(actions: &mut Vec<ActionIntent>, tid: &Tid, status: TaskStatus, detail: StatusDetail) {
    actions.retain(|a| !matches!(a, ActionIntent::ReportStatus { .. }));
    actions.push(ActionIntent::ReportStatus { tid: tid.clone(), status, detail });
}

fn detail_of(frame: &Value, status: Option<&Value>) -> StatusDetail {
    let mut update = json!({});
    if frame["state"] == "rejected" && frame["code"] == "EXTENSION_SUPPORT_REQUIRED" {
        update["extensionRequired"] = json!(true);
    }
    if let Some(status) = status {
        for key in ["message", "timestamp"] {
            if let Some(v) = status.get(key).filter(|v| !v.is_null()) { update[key] = v.clone(); }
        }
        if let Some(metadata) = frame.pointer("/statusUpdate/metadata") { update["metadata"] = metadata.clone(); }
    }
    StatusDetail {
        update: (update != json!({})).then_some(Payload::Inline(update)),
        task_metadata: frame.pointer("/task/metadata").cloned().map(Payload::Inline),
        ..Default::default()
    }
}

impl DirectA2aState {
    fn observation(&mut self, tid: &Tid, detail: &mut StatusDetail, actions: &mut Vec<ActionIntent>) -> Result<bool, RunnerError> {
        let Some(Payload::Inline(update)) = &detail.update else { return Ok(false) };
        let Some(uris) = update["message"]["extensions"].as_array() else { return Ok(false) };
        if uris.iter().any(|uri| uri == THINKING_V1) {
            actions.push(ActionIntent::Observe { tid: tid.clone(), content: Payload::Inline(update.clone()) });
        } else if uris.iter().any(|uri| uri == TOOLS_V2) {
            self.artifacts.tools(tid, update, actions)?;
        } else { return Ok(false); }
        // The remaining status can independently carry a wait, a terminal
        // timestamp or an external transition. Never store the observation in it.
        if let Some(Payload::Inline(Value::Object(fields))) = &mut detail.update {
            fields.remove("message");
            if fields.is_empty() { detail.update = None; }
        }
        Ok(true)
    }

    fn suspend(&mut self, value: &Value, key: &InputId, auth: bool, retry_refused: bool) -> Result<WaitingState, RunnerError> {
        let msg = &value["message"];
        let mut wait = WaitingState {
            input_id: key.clone(),
            mode: if auth { WaitingMode::Authorization } else { WaitingMode::PlainText },
            expires_at_ms: None,
        };
        if msg["extensions"].as_array().is_some_and(|a| a.iter().any(|v| v == HITL_V1)) {
            if auth { return Err(invalid("hitl_auth")); }
            if msg["messageId"].as_str().is_none_or(|id| id.trim().is_empty()) { return Err(invalid("hitl_message_id")); }
            self.waiting_message_id = msg["messageId"].as_str().map(str::to_owned);
            let fingerprint = bcs_dist_encoding::connector::message_digest(msg);
            let reopened = retry_refused && self.waiting_message.as_ref() == Some(&fingerprint);
            self.waiting_message = Some(fingerprint);
            self.batch = batch_digest(msg, "requested")?;
            wait.mode = WaitingMode::StructuredHitl;
            let mut count = 0;
            for part in msg["parts"].as_array().ok_or_else(|| invalid("hitl_parts"))? {
                let Some(item) = part.get("data") else { continue };
                if item["phase"] != "requested" || item["interactionId"].as_str().is_none_or(str::is_empty)
                    || (!reopened && !self.seen.insert(digest_json(&item["interactionId"]))) {
                    return Err(invalid("hitl_identity"));
                }
                count += 1;
                if let Some(at) = item["expiresAtMs"].as_i64().or_else(|| item["expiresAtMs"].as_f64().map(|n| n as i64)) {
                    wait.expires_at_ms = Some(wait.expires_at_ms.map_or(at, |t| t.min(at)));
                }
            }
            if !(1..=16).contains(&count) { return Err(invalid("hitl_count")); }
        }
        self.awaiting = Some(wait.clone());
        Ok(wait)
    }
}

fn batch_digest(message: &Value, phase: &str) -> Result<Option<Digest>, RunnerError> {
    let batch = hitl_batch(message, phase).ok_or_else(|| invalid("invalid_hitl_batch"))?;
    Ok(Some(digest_json(&json!(batch))))
}
