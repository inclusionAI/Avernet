//! Remote context evidence belongs to the held dispatch. Report a new binding
//! only after that evidence is durable and before forwarding associated output.
use crate::call::{Call, Flow, Stop, held_write};
use crate::report::Admitted;
use bcs_dist_model::*;
use bcs_service_api::port::dist_agent::RemoteEvent;
use bcs_service_api::port::repo::distributed::dispatch::SendOperation;

impl Call {
    fn stored_context(&self) -> Option<&str> {
        let execution = &self.held.view().execution;
        execution.remote.as_ref().and_then(|task| task.context_id.as_deref())
            .or_else(|| execution.direct_message.as_ref().and_then(|m| m.context_id.as_deref()))
    }

    fn context_error(&self, observed: Option<&str>) -> Option<&'static str> {
        let id = observed?;
        if !valid_context_id(id) {
            return Some("downstream_context_invalid");
        }
        let expected = self.spec().downstream_context.as_deref().or_else(|| self.stored_context());
        expected.is_some_and(|known| known != id).then_some("downstream_context_mismatch")
    }

    pub(super) fn remote_error(&self, remote: &RemoteTaskRef) -> Option<&'static str> {
        if let Some(known) = &self.held.view().execution.remote
            && !remote.task_id.is_empty() && remote.task_id != known.task_id
        {
            return Some("downstream_task_mismatch");
        }
        self.context_error(remote.context_id.as_deref())
    }

    pub(super) async fn fail_identity(&mut self, code: &'static str) -> Flow {
        crate::observer::identity_rejected();
        tracing::warn!(did = %self.did().0, trace_id = self.spec().hop.trace_id.as_deref(),
            holder_epoch = self.held.holder().epoch.0, code, "Connector rejected downstream identity");
        self.events = None;
        self.end_with_error(TerminalStatus::Failed, code, code).await
    }

    /// No dedup state crosses a claim. Inbox retains the first admission under
    /// the dispatch ID, even if its holder died before observing the receipt.
    pub(super) async fn report_context(&mut self) -> Flow {
        if self.reported_context || self.spec().downstream_context.is_some() {
            return Ok(());
        }
        let Some(context_id) = self.stored_context().map(str::to_owned) else {
            return Ok(());
        };
        let kind = AgentEventKind::ContextBound { context_id };
        if self.report(kind, None, Payload::Inline(serde_json::Value::Null)).await? == Admitted::Conflict {
            // Never release output under a different binding.
            return Err(Stop::Invalid);
        }
        self.reported_context = true;
        Ok(())
    }

    /// A later frame or query may be the first to carry the context.
    pub(super) async fn observe_remote(&mut self, remote: RemoteTaskRef) -> Flow<bool> {
        if let Some(code) = self.remote_error(&remote) {
            self.fail_identity(code).await?;
            return Ok(false);
        }
        if remote.context_id.is_some() && self.stored_context().is_none() {
            let mut task = self.held.view().execution.remote.clone().ok_or(Stop::Invalid)?;
            task.context_id = remote.context_id;
            held_write!(self, "context binding", self.held.bind_context(task.clone()));
            self.report_context().await?;
        }
        Ok(true)
    }

    pub(super) async fn on_remote_event(&mut self, event: RemoteEvent) -> Flow {
        if !self.observe_remote(event.remote).await? {
            return Ok(());
        }
        // A status with no content may only announce a context. The Inbox
        // event above always uses the persisted reference.
        if matches!(event.kind, AgentEventKind::ContextBound { .. }) {
            return Ok(());
        }
        self.on_event(event.kind, event.event_id, event.payload).await
    }

    pub(super) async fn complete_message(
        &mut self,
        operation: SendOperation,
        context_id: Option<String>,
        result: Payload,
    ) -> Flow {
        if let Some(code) = self.context_error(context_id.as_deref()) {
            return self.fail_identity(code).await;
        }
        let limit = self.config.max_inline_bytes.min(PHASE_ONE_OUTPUT_LIMITS.inline_threshold_bytes as usize);
        let result = self.offload_at(result, limit).await?;
        let message = DirectMessage { context_id, result };
        held_write!(self, "direct reply", self.held.record_direct_message(operation.clone(), message.clone()));
        self.events = None;
        self.report_context().await?;
        self.replay_direct_message().await
    }

    pub(super) async fn replay_direct_message(&mut self) -> Flow {
        let message = self.held.view().execution.direct_message.as_ref().ok_or(Stop::Invalid)?;
        if self.report(AgentEventKind::Terminal { status: TerminalStatus::Completed }, None, message.result.clone()).await? == Admitted::Yes {
            self.finish(FinalDispatchOutcome::Completed, "sync_result").await?;
        }
        Ok(())
    }
}
