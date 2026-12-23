use super::{StoreInboxProducer, storage::*};
use crate::{codec::encode_json, identity::digest_json, layout::KeyLayout};
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::inbox::ConnectorEventIdentity;
use bcs_service_api::port::repo::distributed::{common::StoreError, inbox::AdmitRequest};

impl StoreInboxProducer {
    pub(super) async fn prepare(
        &self,
        r: &mut AdmitRequest,
        connector: Option<&ConnectorEventIdentity>,
    ) -> Result<TimestampMillis, StoreError> {
        encoded_size(r, self.inner.config.max_input_bytes)
            .map_err(|_| invalid("input_byte_budget"))?;
        let i = &r.input;
        if i.schema_version != 1 {
            return Err(StoreError::UnsupportedFormat {
                format: i.schema_version,
            });
        }
        self.inner.layout.inbox(&i.sid)?;
        self.inner.layout.task(&i.tid)?;
        self.inner
            .layout
            .admission(&r.scope, &i.input_id)?;
        if !i.tid.0.starts_with(&format!("{}.", i.sid.0)) {
            return Err(invalid("tid_not_in_session"));
        }
        let start = matches!(i.body, InputBody::User { .. });
        if start != r.create_task.is_some() {
            return Err(invalid("start_requires_initial_task"));
        }
        if !start && r.create_session.is_some() {
            return Err(invalid("control_cannot_create_session"));
        }
        if let InputBody::Agent { event } = &i.body {
            if !critical(&event.kind) {
                return Err(invalid("intermediate_requires_append_stream"));
            }
            if !event.did.0.starts_with(&format!("{}.", i.tid.0)) {
                return Err(invalid("dispatch_task_mismatch"));
            }
            if connector.is_none() {
                if matches!(event.kind, AgentEventKind::ContextBound { .. }) {
                    return Err(invalid("context_requires_connector_admission"));
                }
                let remote = event
                    .remote_event_id
                    .as_ref()
                    .filter(|id| !id.is_empty() && id.len() <= 256)
                    .ok_or_else(|| invalid("critical_event_identity"))?;
                if i.input_id != crate::identity::critical_agent_input_id(&event.did, remote) {
                    return Err(invalid("critical_input_id_mismatch"));
                }
            }
        }
        if let Some(s) = &r.create_session
            && (s.sid != i.sid || s.shard != KeyLayout::shard_of(&i.sid)? || s.scope != r.scope)
        {
            return Err(invalid("spec_scope_or_identity"));
        }

        if let Some(t) = &r.create_task {
            self.inner
                .projection
                .validate_task_limits(t, &t.output_limits)
                .map_err(|_| invalid("initial_task_output_limits"))?;
            encode_json(t)?;
            if t.scope != r.scope {
                return Err(invalid("task_scope_mismatch"));
            }
            if t.sid != i.sid || t.tid != i.tid {
                return Err(invalid("task_identity_mismatch"));
            }
        }
        if let Some(spec) = &r.create_session {
            encode_json(spec)?;
        }
        let stored = self.frozen_spec(&i.sid).await?;
        let spec = stored
            .as_deref()
            .or(r.create_session.as_ref())
            .ok_or_else(|| StoreError::NotApplied {
                code: "session_not_found".into(),
            })?;
        if spec.scope != r.scope || !spec.valid_binding() {
            return Err(invalid("frozen_spec_conflict"));
        }
        if spec.expires_at_ms.0 != 0 {
            if spec.mode_envelope.mode != CollaborationMode::DirectA2a || spec.expires_at_ms <= spec.created_at {
                return Err(invalid("session_expiry"));
            }
            if crate::expiry::elapsed(spec.expires_at_ms, self.inner.clock.now()) {
                return Err(StoreError::NotApplied { code: "session_not_found".into() });
            }
            if self.inner.documents.fixed_expiry().is_none() || self.inner.stream.fixed_expiry().is_none() {
                return Err(invalid("fixed_expiry_required"));
            }
        }
        let expires_at_ms = spec.expires_at_ms;
        if let (Some(stored), Some(proposed)) = (&stored, &r.create_session)
            && !stored.same_binding(proposed)
        {
            return Err(invalid("frozen_spec_conflict"));
        }
        if let Some((_, stored_task)) = self
            .load::<TaskSnapshot>(&self.inner.layout.task(&i.tid)?)
            .await?
        {
            if stored_task.scope != r.scope || stored_task.sid != i.sid {
                return Err(invalid("frozen_task_conflict"));
            }
        } else if !start {
            return Err(invalid("control_task_missing"));
        }
        if let Some(t) = &r.create_task {
            self.inner
                .projection
                .validate_session_limits(spec, &t.output_limits)
                .map_err(|_| invalid("session_capacity_profile"))?;
            if t.sid != i.sid || t.tid != i.tid || t.scope != r.scope {
                return Err(invalid("task_identity_mismatch"));
            }
            if t.content.status != TaskStatus::Submitted
                || t.source_commit != CommitSeq(0)
                || !t.content.interactions.is_empty()
                || t.content.result_ref.is_some()
                || t.output_usage != OutputUsage::default()
                || t.snapshot_event_id.is_some()
            {
                return Err(invalid("initial_task_state"));
            }
            let empty = serde_json::to_value(DisplaySnapshot {
                format_version: 1,
                units: vec![],
            })
            .map_err(|_| invalid("empty_snapshot_encoding"))?;
            if t.content.snapshot != Payload::Inline(empty) {
                return Err(invalid("initial_snapshot_not_empty"));
            }
        }
        if let Some(task) = &mut r.create_task {
            let at = i64::try_from(spec.limits.task_timeout_millis).ok()
                .and_then(|ms| task.created_at.0.checked_add(ms)).map(TimestampMillis)
                .ok_or_else(|| invalid("task_deadline_range"))?;
            if task.deadline.is_some_and(|deadline| deadline != at) {
                return Err(invalid("task_deadline_conflict"));
            }
            task.deadline = Some(at);
        }
        r.input.business_digest = request_digest(r, connector)?;
        let mut fields = crate::codec::encode_inbox_entry(&r.input)?;
        fields.insert(
            "admission".into(),
            self.inner
                .layout
                .admission(&r.scope, &r.input.input_id)?
                .into_bytes(),
        );
        if fields.iter().map(|(k, v)| k.len() + v.len()).sum::<usize>() + 512
            > self.inner.config.max_input_bytes
        {
            return Err(invalid("input_byte_budget"));
        }
        encoded_size(r, self.inner.config.max_input_bytes)
            .map_err(|_| invalid("input_byte_budget"))?;
        Ok(expires_at_ms)
    }
}
pub(super) fn critical(kind: &AgentEventKind) -> bool {
    matches!(
        kind,
        AgentEventKind::InputRequired { .. }
            | AgentEventKind::ContextBound { .. }
            | AgentEventKind::AuthRequired { .. }
            | AgentEventKind::Final
            | AgentEventKind::Error
    )
}

pub(super) fn request_digest(
    r: &AdmitRequest,
    connector: Option<&ConnectorEventIdentity>,
) -> Result<Digest, StoreError> {
    if let Some(id) = connector {
        use bcs_dist_encoding::connector::{self, KeyEvent};
        let InputBody::Agent { event } = &r.input.body else {
            return Err(invalid("connector_input_body"));
        };
        let key = match (&event.kind, id.round) {
            (AgentEventKind::ContextBound { context_id }, None)
                if valid_context_id(context_id)
                    && id.state.is_empty()
                    && event.remote_event_id.is_none()
                    && event.holder_epoch.0 > 0
                    && event.seq.0 > 0
                    && matches!(event.payload, Payload::Inline(serde_json::Value::Null)) =>
            {
                KeyEvent::ContextBound
            }
            (AgentEventKind::Final, None) => KeyEvent::Final,
            (AgentEventKind::Error, None) => KeyEvent::Error,
            (AgentEventKind::InputRequired { interaction }, Some(n))
                if n > 0
                    && interaction.0 == connector::key_input_id(&event.did, KeyEvent::InputRequired(n)).0 =>
            {
                KeyEvent::InputRequired(n)
            }
            (AgentEventKind::AuthRequired { interaction }, Some(n))
                if n > 0
                    && interaction.0 == connector::key_input_id(&event.did, KeyEvent::AuthRequired(n)).0 =>
            {
                KeyEvent::AuthRequired(n)
            }
            _ => return Err(invalid("connector_event_identity")),
        };
        if r.input.input_id != connector::key_input_id(&event.did, key) || id.state.len() > 256 {
            return Err(invalid("connector_input_identity"));
        }
        if let Payload::Inline(value) = &event.payload
            && value.get("state").and_then(|v| v.as_str()).unwrap_or("") != id.state
        {
            return Err(invalid("connector_event_state"));
        }
        let value = match &event.kind {
            AgentEventKind::ContextBound { context_id } => context_id,
            _ => &id.state,
        };
        if matches!(event.payload, Payload::Inline(_))
            && key.round().and_then(|_| connector::wait_digest(&event.payload)) != id.waiting_message {
            return Err(invalid("connector_wait_digest"));
        }
        return Ok(connector::report_digest(&event.did, key, value, id.waiting_message.as_ref()));
    }
    let mut identity = encode_json(r)?;
    // Derived exclusively from the frozen receipt and immutable Session limits.
    // Preserve v1 retry digests (including in-progress legacy admissions).
    if let Some(task) = identity.get_mut("create_task").and_then(|v| v.as_object_mut()) {
        task.remove("deadline");
    }
    let input = identity["input"]
        .as_object_mut()
        .ok_or_else(|| invalid("request_encoding"))?;
    input.remove("business_digest");
    input.remove("hop");
    if let InputBody::Agent { .. } = r.input.body {
        let event = identity["input"]["body"]["event"]
            .as_object_mut()
            .ok_or_else(|| invalid("agent_encoding"))?;
        event.remove("holder_epoch");
        event.remove("seq");
    }
    Ok(digest_json(&identity))
}
