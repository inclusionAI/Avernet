//! Initialize task state once, retaining the canonical request selected by Inbox.
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::{
    core::dist_admission::*,
    port::repo::distributed::{common::StoreError, inbox::*},
};
use std::sync::Arc;

pub struct WorkerTaskAdmission {
    inbox: Arc<dyn InboxProducerPort>,
    now: Arc<dyn Fn() -> TimestampMillis + Send + Sync>,
    direct_a2a_session_ttl_secs: u32,
}
impl WorkerTaskAdmission {
    pub fn new(
        inbox: Arc<dyn InboxProducerPort>,
        now: Arc<dyn Fn() -> TimestampMillis + Send + Sync>,
    ) -> Self {
        Self { inbox, now, direct_a2a_session_ttl_secs: 0 }
    }

    pub fn with_direct_a2a_session_ttl(mut self, seconds: u32) -> Self {
        self.direct_a2a_session_ttl_secs = seconds;
        self
    }

    fn initialize(
        &self,
        scope: &TaskScope,
        command: &TaskAdmissionCommand,
        now: TimestampMillis,
    ) -> Result<AdmitRequest, StoreError> {
        let input = command.input.clone();
        let create_session = command
            .create_session
            .as_ref()
            .map(|definition| {
                let shard = input
                    .sid
                    .shard()
                    .map_err(|_| invalid("session_id_format"))?;
                let (context_mode, external_context_id, created_at) = match &definition.external_session {
                    Some(binding) if binding.sid == input.sid && binding.scope == *scope
                        && binding.target == definition.target
                        && definition.mode_envelope.mode == CollaborationMode::DirectA2a
                        && matches!(binding.target, SessionTarget::DirectAgent { .. })
                        && valid_context_id(&binding.external_context_id) => (
                            ContextMode::CallerProvided, Some(binding.external_context_id.clone()), binding.created_at,
                        ),
                    Some(_) => return Err(invalid("external_session_mismatch")),
                    None => (ContextMode::DownstreamAssigned, None, now),
                };
                let digest = bcs_dist_encoding::digest_json(&serde_json::json!({
                    "context_mode": context_mode, "external_context_id": external_context_id,
                    "target": definition.target, "mode": definition.mode_envelope,
                    "authorized_agents": definition.authorized_agents, "limits": definition.limits,
                }));
                let expires_at_ms = if let Some(binding) = &definition.external_session {
                    binding.expires_at_ms
                } else if self.direct_a2a_session_ttl_secs > 0
                    && definition.mode_envelope.mode == CollaborationMode::DirectA2a
                {
                    TimestampMillis(now.0.checked_add(i64::from(self.direct_a2a_session_ttl_secs) * 1000)
                        .ok_or_else(|| invalid("session_deadline_range"))?)
                } else {
                    TimestampMillis(0)
                };
                Ok(SessionSpec {
                    context_mode,
                    external_context_id,
                    expires_at_ms,
                    schema_version: SESSION_SCHEMA_VERSION,
                    sid: input.sid.clone(),
                    shard,
                    scope: scope.clone(),
                    target: definition.target.clone(),
                    mode_envelope: definition.mode_envelope.clone(),
                    authorized_agents: definition.authorized_agents.clone(),
                    limits: definition.limits.clone(),
                    digest,
                    created_at,
                })
            })
            .transpose()?;
        let create_task = command.start_task.then(|| TaskSnapshot {
            deadline: None,
            schema_version: TASK_CONTENT_SCHEMA_VERSION,
            scope: scope.clone(),
            sid: input.sid.clone(),
            tid: input.tid.clone(),
            content: TaskContent {
                detail: Default::default(),
                status: TaskStatus::Submitted,
                interactions: vec![],
                snapshot: Payload::Inline(
                    serde_json::json!({"format_version":DISPLAY_FORMAT_VERSION,"units":[]}),
                ),
                result_ref: None,
            },
            output_limits: PHASE_ONE_OUTPUT_LIMITS,
            output_usage: OutputUsage::default(),
            snapshot_event_id: None,
            source_commit: CommitSeq(0),
            created_at: now,
            updated_at: now,
        });
        Ok(AdmitRequest {
            scope: scope.clone(),
            input,
            create_session,
            create_task,
        })
    }

    async fn recover(
        &self,
        scope: &TaskScope,
        command: &TaskAdmissionCommand,
        original: AdmitRequest,
    ) -> Result<AdmitOutcome, StoreError> {
        // Caller intent and initialized request integrity are distinct checks.
        // Never compare a newly generated timestamp/config with the original.
        let same = original.scope == *scope
            && original.input.schema_version == command.input.schema_version
            && original.input.input_id == command.input.input_id
            && original.input.sid == command.input.sid
            && original.input.tid == command.input.tid
            && original.input.body == command.input.body
            && original.create_task.is_some() == command.start_task
            && command.create_session.as_ref().is_none_or(|proposed| {
                original
                    .create_session
                    .as_ref()
                    .is_some_and(|frozen| frozen.target == proposed.target
                        && match &proposed.external_session {
                            Some(binding) => frozen.context_mode == ContextMode::CallerProvided
                                && binding.scope == frozen.scope && binding.sid == frozen.sid
                                && binding.target == frozen.target
                                && frozen.external_context_id.as_ref() == Some(&binding.external_context_id)
                                && frozen.created_at == binding.created_at
                                && frozen.expires_at_ms == binding.expires_at_ms,
                            None => frozen.context_mode == ContextMode::DownstreamAssigned,
                        })
            });
        if !same {
            return Ok(AdmitOutcome::ContentConflict);
        }
        self.inbox.admit(original).await
    }
}
fn invalid(code: &str) -> StoreError {
    StoreError::Invalid { code: code.into() }
}
#[async_trait]
impl TaskAdmissionCoreService for WorkerTaskAdmission {
    async fn admit(
        &self,
        scope: &TaskScope,
        command: TaskAdmissionCommand,
    ) -> Result<AdmitOutcome, StoreError> {
        let received_at = command.received_at.unwrap_or_else(|| (self.now)());
        if command.start_task != matches!(command.input.body, InputBody::User { .. })
            || (!command.start_task && command.create_session.is_some())
        {
            return Err(invalid("invalid_task_creation"));
        }
        if let Some(original) = self.inbox.lookup(scope, &command.input.input_id).await? {
            return self.recover(scope, &command, original).await;
        }
        let request = self.initialize(scope, &command, received_at)?;
        let outcome = self.inbox.admit(request).await;
        if matches!(outcome, Ok(AdmitOutcome::ContentConflict))
            || matches!(&outcome, Err(StoreError::Invalid { code }) if code == "task_deadline_range")
        {
            // The initial miss is not a reservation: another gateway may have
            // won with a valid earlier timestamp, even if our budget overflows.
            if let Some(original) = self.inbox.lookup(scope, &command.input.input_id).await? {
                return self.recover(scope, &command, original).await;
            }
        }
        outcome
    }
}
