//! Commit the first abnormal terminal transition. Raw Run errors stay in the
//! Run record. Only fixed categories and structural identifiers cross out of it.
use super::*;
use bcs_service_api::application::ActiveCreatorNode;
use bcs_service_api::types::GroupAuthorizationSnapshot;
use bcs_service_api::{FailStateMachineStartup, RunResultCommand, RunResultSummary};
use bcs_service_api::port::repo::TerminateStateMachineRun;
use serde_json::json;

#[derive(Clone, Copy)]
pub(super) enum Termination<'a> {
    Startup,
    Publication { delivery_unknown: bool },
    Node { id: &'a str, attempt: i32, human_timeout: bool },
    UserAborted,
    SessionClosed,
}

impl Termination<'_> {
    pub(super) fn reason(self) -> &'static str {
        match self {
            Self::Node { human_timeout: true, .. } => "human_timeout",
            Self::Node { .. } => "node_failed",
            Self::Startup => "startup_failed",
            Self::Publication { .. } => "publication_failed",
            Self::UserAborted => "user_aborted",
            Self::SessionClosed => "session_closed",
        }
    }

    fn terminal(self) -> (StateMachineRunStatus, &'static str) {
        match self {
            Self::UserAborted | Self::SessionClosed => (StateMachineRunStatus::Aborted, "aborted"),
            _ => (StateMachineRunStatus::Failed, "failed"),
        }
    }

    fn node(self) -> Option<(String, i32)> {
        match self {
            Self::Node { id, attempt, .. } => Some((label(id), attempt)),
            _ => None,
        }
    }
}

fn label(s: &str) -> String {
    s.chars().filter(|c| !c.is_control() && !matches!(c, '\u{2028}' | '\u{2029}')).take(128).collect()
}

const HEADER: &str = "[State Machine Run Result]\n";
const MAX_RESULT_BYTES: usize = 4096;

fn render(run_id: &str, workflow: &str, cause: Termination<'_>, ids: &[String]) -> String {
    let (node_id, attempt) = cause.node().unzip();
    let mut body = json!({
        "run_id": label(run_id), "workflow": label(workflow), "status": cause.terminal().1,
        "node_id": node_id, "attempt": attempt, "reason": cause.reason(), "completed_nodes": [],
    });
    // Count the actual escaped byte length, including separators and space for
    // the truncation flag. Never slice UTF-8 or serialize a partial identifier.
    let mut size = HEADER.len() + body.to_string().len() + r#","truncated":true"#.len();
    let mut completed = Vec::new();
    for id in ids.iter().take(200) {
        let safe = label(id);
        if &safe != id { break; }
        size += json!(id).to_string().len() + usize::from(!completed.is_empty());
        if size > MAX_RESULT_BYTES { break; }
        completed.push(id);
    }
    if completed.len() != ids.len() { body["truncated"] = json!(true); }
    body["completed_nodes"] = json!(completed);
    format!("{HEADER}{body}")
}

// A stored notice is not a general-purpose JSON response. Check the same
// identifiers, sizes and structural categories that the writer can emit.
fn decode_summary(content: &str, run_id: &str, status: StateMachineRunStatus) -> Option<RunResultSummary> {
    if content.len() > MAX_RESULT_BYTES { return None; }
    let summary: RunResultSummary = serde_json::from_str(content.strip_prefix(HEADER)?).ok()?;
    let node_failure = match (status, summary.reason.as_str()) {
        (StateMachineRunStatus::Failed, "node_failed" | "human_timeout") => true,
        (StateMachineRunStatus::Failed, "startup_failed" | "publication_failed")
        | (StateMachineRunStatus::Aborted, "user_aborted") => false,
        _ => return None,
    };
    let valid_node = match (&summary.node_id, summary.attempt) {
        (Some(id), Some(attempt)) => node_failure && *id == label(id) && attempt >= 0,
        (None, None) => !node_failure,
        _ => false,
    };
    (summary.run_id == run_id && summary.status == status && valid_node
        && summary.workflow == label(&summary.workflow)
        && summary.completed_nodes.len() <= 200
        && summary.completed_nodes.iter().all(|id| *id == label(id))
        && summary.truncated != Some(false)).then_some(summary)
}

impl CollaborationRuntime {
    async fn current_chat_creator(&self, run: &StateMachineRun)
        -> Result<Option<(String, GroupAuthorizationSnapshot)>, CollaborationRuntimeError> {
        if run.session_activation_count.is_some() {
            return Ok(None);
        }
        let Some(creator) = run.created_by.as_ref().filter(|s| !s.trim().is_empty()) else { return Ok(None); };
        let Some(session) = self.sessions.get(&run.session_id).await
            .map_err(|e| ServiceError::InternalError(e.to_string()))? else { return Ok(None); };
        if session.id != run.session_id || session.group_id != run.group_id || session.status != SessionStatus::Running
            || session.session_kind != SessionKind::Chat || !session.participants.iter().any(|p|
                p.is_bot() && p.bot_uuid == *creator && p.effective_mode() == ParticipantMode::Auto) {
            return Ok(None);
        }
        let group = self.groups.read_authorization_snapshot(&run.group_id).await?;
        Ok(group.filter(|g| g.live && g.id == run.group_id && g.status == GroupStatus::Active
            && g.group_kind == GroupKind::Normal && matches!(g.group_strategy, GroupStrategy::Chat | GroupStrategy::ManagerWorker)
            && g.participants.iter().any(|p| p.actor_kind == bcs_domain::ActorKind::Bot
                && p.actor_id == *creator && p.effective_mode == ParticipantMode::Auto))
            .map(|group| (creator.clone(), group)))
    }

    async fn authorize_creator(&self, access: &CreatorRunAccess)
        -> Result<(StateMachineRun, String), CollaborationRuntimeError> {
        let denied = || CollaborationRuntimeError::Forbidden("current Chat creator required".into());
        let run = self.runs.get_run(&access.run_id).await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(access.run_id.clone()))?;
        let caller = access.caller_bot_id.as_str();
        if run.run_id != access.run_id || run.created_by.as_deref() != Some(caller) {
            return Err(denied());
        }
        let (_, group) = self.current_chat_creator(&run).await?.ok_or_else(denied)?;
        if let Some(registry) = &self.bot_registry {
            let actor = registry.try_get(caller).await?.ok_or_else(denied)?;
            if actor.bot_uuid != caller || actor.actor_kind != bcs_domain::ActorKind::Bot
                || actor.status == bcs_domain::ActorStatus::Hidden || actor.env.as_deref() != Some(group.env.as_str()) {
                return Err(denied());
            }
        }
        Ok((run, group.driver_actor_id))
    }

    pub(super) async fn active_creator_node_for_permission(
        &self,
        permission: &SessionStateMachinePermissionView,
    ) -> Result<Option<ActiveCreatorNode>, CollaborationRuntimeError> {
        let Some(run_id) = permission.active_run_id.as_ref()
            .filter(|_| permission.reason_code == "state_machine_run_active") else {
            return Ok(None);
        };
        let access = CreatorRunAccess {
            run_id: run_id.clone(),
            caller_bot_id: permission.caller_bot_id.clone(),
        };
        match self.authorize_creator(&access).await {
            // The launch permission view can use a cached Group. Check the
            // owner in the live authorization snapshot before exposing a node.
            Ok((run, owner)) if owner == permission.caller_bot_id
                && run.session_id == permission.session_id && run.group_id == permission.group_id => {}
            Ok(_) | Err(CollaborationRuntimeError::Forbidden(_) | CollaborationRuntimeError::RunNotFound(_)) => {
                return Ok(None);
            }
            Err(error) => return Err(error),
        }
        // Recheck Run and node together after authorization. Node failure can
        // precede the Run's terminal transaction and its private notification.
        Ok(self.runs.active_creator_node(run_id, &permission.caller_bot_id).await?
            .map(|(node_id, attempt)| ActiveCreatorNode { node_id, attempt }))
    }

    pub(super) async fn creator_submission(&self, access: CreatorRunAccess, submission_id: &str)
        -> Result<CreatorSubmission, CollaborationRuntimeError> {
        if !matches!(submission_id.len(), 32 | 36)
            || !Uuid::parse_str(submission_id).is_ok_and(|id|
                id.get_version_num() == 4 && id.get_variant() == uuid::Variant::RFC4122) {
            return Err(CollaborationRuntimeError::InvalidRequest("submission_id must be a UUIDv4".into()));
        }
        let (run, _) = self.authorize_creator(&access).await?;
        // A rerun may copy its parent's input. It is never the original receipt.
        if run.rerun_of.is_some() || run.input.get("submission_id").and_then(Value::as_str) != Some(submission_id) {
            return Err(CollaborationRuntimeError::RunNotFound(access.run_id));
        }
        Ok(CreatorSubmission { run_id: run.run_id, group_id: run.group_id,
            session_id: run.session_id, created_by: access.caller_bot_id,
            completed: run.status == StateMachineRunStatus::Completed })
    }

    pub(super) async fn creator_result(&self, access: CreatorRunAccess)
        -> Result<CreatorRunResult, CollaborationRuntimeError> {
        let (run, _) = self.authorize_creator(&access).await?;
        let unavailable = || CollaborationRuntimeError::RunNotFound(access.run_id.clone());
        if !matches!(run.status, StateMachineRunStatus::Failed | StateMachineRunStatus::Aborted) {
            return Err(unavailable());
        }
        let store = self.runs.run_results()
            .ok_or_else(|| ServiceError::InternalError("Run result store unavailable".into()))?;
        let saved = store.get_result(&run.run_id).await?.ok_or_else(unavailable)?.command;
        let invalid = || ServiceError::InternalError("invalid private Run result".into());
        if saved.creator_bot_id != access.caller_bot_id || saved.session_id != run.session_id
            || saved.group_id != run.group_id || saved.run_id != run.run_id {
            return Err(invalid().into());
        }
        let summary = decode_summary(&saved.content, &run.run_id, run.status).ok_or_else(invalid)?;
        Ok(CreatorRunResult { group_id: run.group_id, session_id: run.session_id,
            creator_bot_id: access.caller_bot_id, summary })
    }

    pub(super) async fn terminate_run(&self, run: &StateMachineRun, cause: Termination<'_>,
        error: Option<String>, startup: Option<FailStateMachineStartup>) -> Result<bool, CollaborationRuntimeError> {
        if !matches!(run.status, StateMachineRunStatus::Pending | StateMachineRunStatus::Running) {
            return Ok(false);
        }
        let now = startup.as_ref().map_or_else(bcs_protocol::now_ms, |s| s.failed_at_ms);
        let (status, slug) = cause.terminal();
        let mut data = BTreeMap::from([
            ("status".into(), json!(slug)),
            ("reason".into(), json!(cause.reason())),
            ("completed_at".into(), json!(event_timestamp(now)?)),
        ]);
        if let Some((id, attempt)) = cause.node() {
            data.insert("node_id".into(), json!(id));
            data.insert("attempt".into(), json!(attempt));
        }
        let event = self.prepare_public_event(&format!("state_machine.run.{slug}"), run,
            "state_machine.run", &run.run_id, slug, Some("bcs-runtime"), Some(EventActorType::System), now, data)?;
        // A success publisher may have sent before losing its acknowledgement.
        // Preserve the failure event but never wake the same Bot twice.
        let creator = match cause {
            Termination::SessionClosed | Termination::Publication { delivery_unknown: true } => None,
            _ => self.current_chat_creator(run).await?.map(|(creator, _)| creator),
        };
        let mut ids = Vec::new();
        let mut workflow = String::new();
        if creator.is_some() {
            workflow = self.definitions.get_run_snapshot(&run.run_id).await?
                .map(|snapshot| snapshot.definition.name).unwrap_or_else(|| "unknown".into());
            ids = self.runs.completed_node_ids(&run.run_id).await?;
        }
        for _ in 0..4 {
            let result = creator.as_ref().map(|bot| (RunResultCommand {
                run_id: run.run_id.clone(), group_id: run.group_id.clone(), session_id: run.session_id.clone(),
                creator_bot_id: bot.clone(), created_at_ms: now, content: render(&run.run_id, &workflow, cause, &ids),
            }, ids.clone()));
            let transition = TerminateStateMachineRun {
                run_id: run.run_id.clone(), status, completed_at_ms: now, error: error.clone(),
                explicit_cancel: matches!(cause, Termination::UserAborted),
                startup: startup.clone(), event: event.clone(), result,
            };
            if self.runs.commit_eventful_transition(StateMachineEventfulTransition::TerminateRun(transition)).await? {
                self.pinned_dispatches.retire_run(&run.run_id);
                info!(run_id = %run.run_id, session_id = %run.session_id, status = slug,
                    reason = cause.reason(), notify = creator.is_some(), "state_machine: terminal Run committed");
                if creator.is_some() && self.result_publisher.is_some() {
                    self.resume_run_result(&run.run_id).await?;
                }
                return Ok(true);
            }
            // No writes on a lost CAS. Only a raced Node completion justifies
            // rebuilding the summary; a changed startup predicate must win.
            if creator.is_none() || !self.runs.get_run(&run.run_id).await?.is_some_and(|r|
                matches!(r.status, StateMachineRunStatus::Pending | StateMachineRunStatus::Running)) {
                return Ok(false);
            }
            let fresh = self.runs.completed_node_ids(&run.run_id).await?;
            if fresh == ids { return Ok(false); }
            ids = fresh;
        }
        Err(CollaborationRuntimeError::Conflict("Run summary changed during termination".into()))
    }
}

impl CollaborationRuntime {
    pub(super) async fn abort_run(
        &self,
        cmd: CancelStateMachineRunCommand,
        cause: Termination<'_>,
    ) -> Result<StateMachineRunView, CollaborationRuntimeError> {
        let run = self
            .runs
            .get_run(&cmd.run_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(cmd.run_id.clone()))?;
        if !self.terminate_run(&run, cause, cmd.reason, None).await? {
            let view = self.run_view(&cmd.run_id).await?
                .ok_or_else(|| CollaborationRuntimeError::RunNotFound(cmd.run_id))?;
            if matches!(cause, Termination::UserAborted)
                && matches!(view.run.status, StateMachineRunStatus::Running | StateMachineRunStatus::Pending) {
                return Err(CollaborationRuntimeError::Conflict("Run result publication already started".into()));
            }
            return Ok(view);
        }
        self.runs.supersede_inactive_node_dispatches(&run.run_id).await?;
        let is_chat_session = self.is_chat_session(&run.session_id).await?;
        let (completed_session, session_missing) = if is_chat_session {
            (None, false)
        } else {
            match self
                .complete_service_session_for_run(&run, None, Some("aborted".to_string()))
                .await
            {
                Ok(completed_session) => (completed_session, false),
                Err(SessionUseCaseError::NotFound(_)) => (None, true),
                Err(error) => {
                    return Err(CollaborationRuntimeError::InvalidRequest(error.to_string()));
                }
            }
        };
        let session_complete_result = if is_chat_session {
            "chat_preserved"
        } else if session_missing {
            "missing"
        } else if completed_session.is_some() {
            "completed"
        } else {
            "not_running"
        };
        info!(
            run_id = %cmd.run_id,
            group_id = %run.group_id,
            session_id = %run.session_id,
            definition_id = %run.definition_id,
            definition_version = run.definition_version,
            reason = cause.reason(),
            session_complete_result = %session_complete_result,
            "state_machine: run aborted"
        );
        self.run_view(&cmd.run_id)
            .await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(cmd.run_id))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn creator_result_rejects_inconsistent_or_expanded_checkpoints() {
        let text = render("run", "trial", Termination::Node {
            id: "vote", attempt: 1, human_timeout: true,
        }, &[]);
        let failed = StateMachineRunStatus::Failed;
        assert!(decode_summary(&text, "run", failed).is_some());
        assert!(decode_summary(&text, "other", failed).is_none());
        assert!(decode_summary(&text, "run", StateMachineRunStatus::Aborted).is_none());
        let original: Value = serde_json::from_str(text.strip_prefix(HEADER).unwrap()).unwrap();
        for (key, value) in [
            ("error", json!("error-sentinel")), ("reason", json!("unrecognized")),
            ("reason", json!("startup_failed")), ("workflow", json!("title\nspoof")),
            ("node_id", Value::Null), ("attempt", json!(-1)), ("truncated", json!(false)),
            ("completed_nodes", json!(["n".repeat(129)])),
        ] {
            let mut changed = original.clone();
            changed[key] = value;
            assert!(decode_summary(&format!("{HEADER}{changed}"), "run", failed).is_none(), "{key}");
        }
    }

    #[test]
    fn private_summary_preserves_full_utf8_ids_and_reports_truncation() {
        let ids = (0..201).map(|i| format!("{i:03}{}", "座位".repeat(50))).collect::<Vec<_>>();
        let text = render("sm-id", &"中\n文".repeat(100), Termination::Node {
            id: "speak_3", attempt: 2, human_timeout: false,
        }, &ids);
        assert!(text.len() <= MAX_RESULT_BYTES);
        assert_eq!(text.lines().count(), 2);
        let value: Value = serde_json::from_str(text.strip_prefix(HEADER).unwrap()).unwrap();
        assert_eq!(value["reason"], "node_failed");
        assert_eq!(value["truncated"], true);
        let n = value["completed_nodes"].as_array().unwrap().len();
        assert!(n > 0 && n < 200);
        assert_eq!(value["completed_nodes"], json!(&ids[..n]));
    }
}
