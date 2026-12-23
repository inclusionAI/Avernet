//! Starting a call, resolving a start whose outcome is unknown, and
//! (re-)attaching to the remote task.
//!
//! SENT policy: a start that may have reached the agent is never repeated
//! blindly. It is resent only when the agent declares the start idempotent,
//! asked for by request id when the agent supports that, and otherwise left
//! unresolved. A start that definitely did not leave the process is retried a
//! bounded number of times.
//!
//! Glossary:
//! - **send intent**: `begin_send(Start)` moves the phase `claimed →
//!   sending` before the network call (B3). A new holder that finds
//!   `sending` cannot know whether the start reached the agent and must
//!   **resolve the start** (`start(true)`) with the SENT policy (B15).
//! - **acceptance**: `record_acceptance` stores the agent's task reference
//!   and moves the phase to `accepted` before any event is reported (B4).
//! - **re-attach**: follow an accepted task again (after a takeover, a
//!   resume, or a broken stream) by the mode the capabilities allow.
//!
//! Re-attaching can repeat intermediate events: the read-first query returns
//! a snapshot, and a re-subscribe has no replay position, so content the
//! former holder already reported may come again. Intermediate events get new
//! `(did, holder_epoch, seq)` ids under the new epoch, so both copies are kept
//! (best effort, ordered per epoch); key events are deduplicated by their
//! stable id.

use crate::call::{Call, Flow, UnresolvedKind, held_write};
use crate::report::Admitted;
use bcs_dist_model::*;
use bcs_service_api::core::dist_connector::{Reattach, START_DEADLINE_EXPIRED, UncertainSend};
use bcs_service_api::port::dist_agent::{
    QueryOutcome, RemoteEventStream, RemoteQuery, SendOutcome, StableSendRequest,
};
use bcs_service_api::port::repo::distributed::dispatch::{AcceptanceEvidence, HolderError, SendOperation};
use sha2::{Digest as _, Sha256};

impl Call {
    /// Sends the call's request. `possibly_sent` = the dispatch was found in
    /// the sending phase, so an earlier holder may already have sent it.
    ///
    /// One loop, one attempt per pass:
    /// - While nothing may have reached the agent (`uncertain == false`), each
    ///   pass re-reads `disp` (fenced) and ends the call as canceled if a
    ///   cancel is there.
    /// - Once the start may have reached the agent (found in `sending`, or an
    ///   `OutcomeUnknown` answer), each pass first applies the SENT policy:
    ///   resend (bounded), ask the agent by request id, or unresolved.
    /// - Definite "not sent" is retried with a sleeping backoff up to
    ///   `not_sent_retries` times (B16), then unresolved.
    ///
    /// Returns `Ok` also when it leaves the call unresolved; `follow` then
    /// only watches for a cancel.
    pub async fn start(&mut self, possibly_sent: bool) -> Flow {
        let did = self.did().clone();
        let target = self.spec().agent.clone();
        let request = self.spec().request.clone();
        let request_id = self.ports.rules.start_request_id(&did);
        let operation = SendOperation::Start {
            request_id: request_id.clone(),
        };
        let first = self.held.take_first_start();
        if let Some(permit) = &first
            && (!possibly_sent || permit.did != did || &permit.holder != self.held.holder() || permit.operation != operation)
        {
            return Err(crate::call::Stop::Invalid);
        }
        let mut fresh = first.is_some();
        let possibly_sent = possibly_sent && !fresh;
        let retries = self.config.not_sent_retries;
        let mut capability_retries = 0;
        let (mut uncertain, mut not_sent, mut resends) = (possibly_sent, 0u32, 0u32);
        let mut backoff = self.backoff();
        loop {
            if self.start_expired() {
                return self.resolve_expired_start(operation, request_id).await;
            }
            if uncertain {
                // A previous capability observation (or the store's Sending phase)
                // cannot authorize this retry. Check the original target and ID.
                let Ok(mut capabilities) = self.ports.agent.capabilities(&target).await else {
                    if capability_retries >= retries {
                        return self.leave_start_unresolved("agent_capabilities_unavailable").await;
                    }
                    capability_retries += 1;
                    backoff.wait().await;
                    self.still_holder().await?;
                    continue;
                };
                capabilities.idempotent_start &= crate::identity::dedup_covers(&request_id);
                match self.ports.rules.uncertain_start(&capabilities) {
                    UncertainSend::Resend if resends < retries => resends += 1,
                    UncertainSend::Resend => {
                        return self.leave_start_unresolved("resend_exhausted").await;
                    }
                    UncertainSend::AskAgent => {
                        if !possibly_sent {
                            // Give the agent a moment to register the request.
                            backoff.wait().await;
                        }
                        if self.held.view().execution.phase == DispatchPhase::Claimed {
                            // A recovered Claimed dispatch has no local send
                            // intent, which is required to persist acceptance.
                            let permit = held_write!(self, "recovered start intent", async {
                                match self.held.begin_send(operation.clone()).await {
                                    Err(HolderError::InvalidTransition { code }) if code == START_DEADLINE_EXPIRED => Ok(None),
                                    result => result.map(Some),
                                }
                            });
                            if permit.is_none() {
                                return self.leave_start_unresolved(START_DEADLINE_EXPIRED).await;
                            }
                        }
                        return self.ask_agent(operation, request_id).await;
                    }
                    UncertainSend::Unresolved => {
                        return self.leave_start_unresolved("start_outcome_unknown").await;
                    }
                }
            } else if !fresh {
                // Nothing has left the process yet: a cancel ends the call here.
                let view = held_write!(self, "dispatch read", self.held.refresh());
                if view.control.cancel.is_some() {
                    return self.end_canceled_unsent().await;
                }
            }
            // The request is loaded first: a request that is gone fails the
            // call cleanly from "claimed", and a later holder that finds the
            // same call again reports the same error and finishes it.
            let Some(payload) = self.load(&request).await? else {
                if uncertain {
                    // It may have been sent earlier and cannot be sent again.
                    return self.leave_start_unresolved("request_unavailable").await;
                }
                return self
                    .end_with_error("failed", "request_unavailable", FinalDispatchOutcome::Failed, "request_unavailable")
                    .await;
            };
            // Send intent is durable before the network call (B3). On a later
            // pass the phase is already `sending`: the permit comes from a
            // fenced read, with no write.
            if !std::mem::take(&mut fresh) {
                let permit = held_write!(self, "send intent", async {
                    if self.start_expired() {
                        return Ok(None);
                    }
                    match self.held.begin_send(operation.clone()).await {
                        Err(HolderError::InvalidTransition { code }) if code == START_DEADLINE_EXPIRED => Ok(None),
                        result => result.map(Some),
                    }
                });
                if permit.is_none() {
                    return self.resolve_expired_start(operation, request_id).await;
                }
            }
            let send = StableSendRequest {
                request_id: request_id.clone(),
                context_id: self.spec().downstream_context.clone(),
                payload,
            };
            // The intent round trip can finish after expiry; a durable permit
            // is not an extension of the deadline.
            if self.start_expired() {
                return self.resolve_expired_start(operation, request_id).await;
            }
            crate::observer::calling();
            match self.ports.agent.start(&target, send).await {
                SendOutcome::Accepted { remote, events } => {
                    return self.accepted(operation, remote, events).await;
                }
                SendOutcome::Completed { context_id, result } =>
                    return self.complete_message(operation, context_id, result).await,
                // Only the resend was refused (an expired credential, say):
                // that proves nothing about the earlier send, whose task may
                // be running.
                SendOutcome::Rejected { code } if uncertain => {
                    return self.leave_start_unresolved(&code).await;
                }
                SendOutcome::Rejected { code } => {
                    let evidence = format!("rejected:{code}");
                    return self
                        .end_with_error("rejected", &code, FinalDispatchOutcome::Failed, &evidence)
                        .await;
                }
                SendOutcome::NotSent { code } => {
                    not_sent += 1;
                    if not_sent > retries {
                        if uncertain {
                            return self.leave_start_unresolved(&code).await;
                        }
                        self.mark_unresolved(UnresolvedKind::NotSent, &code).await;
                        return Ok(());
                    }
                    backoff.wait().await;
                }
                SendOutcome::OutcomeUnknown { code } => {
                    tracing::warn!(did = %did.0, request_id = %request_id.0, code, "start outcome unknown");
                    self.start_cause = Some(code);
                    if !uncertain {
                        uncertain = true;
                    } else {
                        backoff.wait().await;
                    }
                }
            }
        }
    }

    async fn leave_start_unresolved(&mut self, cause: &str) -> Flow {
        let Some(reason) = self.conservative_recovery_reason() else {
            self.mark_unresolved(UnresolvedKind::Uncertain, cause).await;
            return Ok(());
        };
        tracing::warn!(did = %self.did().0, cause, "failed to resolve recovered start");
        let payload = Payload::Inline(serde_json::json!({
            "state": "failed",
            "code": "start_outcome_unknown",
            "message": reason,
        }));
        if self.report(AgentEventKind::Error, None, payload).await? == Admitted::Yes {
            self.finish(FinalDispatchOutcome::Failed, "start_outcome_unknown").await?;
        }
        Ok(())
    }

    fn start_expired(&self) -> bool {
        (self.ports.now)() >= self.spec().deadline
    }

    /// Re-read on expiry only: a lost intent-write reply may already have
    /// moved `claimed` to `sending`. Never turn uncertainty into a failure.
    async fn resolve_expired_start(&mut self, operation: SendOperation, request_id: RequestId) -> Flow {
        let view = held_write!(self, "expired start read", self.held.refresh());
        match view.execution.phase {
            DispatchPhase::Claimed if self.conservative_recovery_reason().is_some() => {
                self.leave_start_unresolved(START_DEADLINE_EXPIRED).await
            }
            DispatchPhase::Claimed if view.control.cancel.is_some() => self.end_canceled_unsent().await,
            DispatchPhase::Claimed => self.end_with_error(
                "failed", START_DEADLINE_EXPIRED, FinalDispatchOutcome::Failed, START_DEADLINE_EXPIRED,
            ).await,
            DispatchPhase::Sending => {
                if self.capabilities().await.is_some_and(|caps| caps.query_by_request) {
                    return self.ask_agent(operation, request_id).await;
                }
                self.leave_start_unresolved(START_DEADLINE_EXPIRED).await
            }
            _ => Err(crate::call::Stop::Invalid),
        }
    }

    /// Asks the agent whether it knows the request (no resend). Found =
    /// the start did reach it: record the acceptance and go on as if the
    /// start had just been accepted.
    async fn ask_agent(&mut self, operation: SendOperation, request_id: RequestId) -> Flow {
        let target = self.spec().agent.clone();
        let mut backoff = self.backoff();
        let mut tries = 0u32;
        loop {
            crate::observer::calling();
            match self.ports.agent.query(&target, RemoteQuery::ByRequest(request_id.clone())).await {
                // The answer may already carry the task's state, even its
                // result: record the acceptance, then report that state
                // before deciding whether the task must be followed at all.
                QueryOutcome::Found { remote, status, tool_observations, snapshot } => {
                    if let Some(code) = self.remote_error(&remote) {
                        return self.fail_identity(code).await;
                    }
                    let cancel = self.record_start_acceptance(operation, remote, "query", false).await?;
                    self.start_cause = None;
                    if self.reconcile_input(status, &snapshot).await? {
                        self.report_task_state(status, snapshot, tool_observations).await?;
                    }
                    if !self.ended && !self.awaiting_input {
                        self.reattach().await?;
                    }
                    if cancel.is_some() && !self.ended {
                        let view = self.held.view().clone();
                        self.carry_out_cancel(&view).await?;
                    }
                    return Ok(());
                }
                QueryOutcome::Unsupported => {
                    return self.leave_start_unresolved("query_by_request_unsupported").await;
                }
                // "Not found" may only mean "not registered yet": ask a few
                // times, and even then it is no proof, so the call is left
                // unresolved rather than sent again.
                outcome @ (QueryOutcome::NotFound | QueryOutcome::Unavailable { .. }) => {
                    tries += 1;
                    if tries > self.config.not_sent_retries {
                        let code = match outcome {
                            QueryOutcome::Unavailable { code } => code,
                            _ => "not_found_by_request".to_owned(),
                        };
                        return self.leave_start_unresolved(&code).await;
                    }
                    backoff.wait().await;
                }
            }
        }
    }

    /// The agent returned its task: make that durable before any event is
    /// reported, and act at once on a cancel that arrived meanwhile.
    ///
    /// `record_acceptance` returns the Worker's cancel as read in the same
    /// store round: a cancel written while the start was in flight. It is
    /// carried out at once instead of waiting for the next tick. Without a
    /// stream from the start, the actor re-attaches right away.
    async fn accepted(
        &mut self,
        operation: SendOperation,
        remote: RemoteTaskRef,
        events: Option<RemoteEventStream>,
    ) -> Flow {
        if let Some(code) = self.remote_error(&remote) {
            return self.fail_identity(code).await;
        }
        let cancel = self.record_start_acceptance(operation, remote, "send", events.is_some()).await?;
        self.start_cause = None;
        match events {
            Some(stream) => self.events = Some(stream),
            None => self.reattach().await?,
        }
        if cancel.is_some() && !self.ended {
            let view = self.held.view().clone();
            self.carry_out_cancel(&view).await?;
        }
        Ok(())
    }

    async fn record_start_acceptance(
        &mut self,
        operation: SendOperation,
        remote: RemoteTaskRef,
        via: &'static str,
        has_stream: bool,
    ) -> Flow<Option<CancelIntent>> {
        let evidence = AcceptanceEvidence { operation, remote };
        let cancel = held_write!(self, "acceptance", self.held.record_acceptance(evidence.clone()));
        let spec = self.spec();
        tracing::info!(did = %spec.did.0, pool = %spec.pool.0, tid = %spec.tid.0, sid = %spec.sid.0,
            holder_epoch = self.held.holder().epoch.0, via, has_stream,
            remote_task_sha256 = %hex::encode(Sha256::digest(evidence.remote.task_id.as_bytes())),
            "Connector downstream acceptance recorded");
        self.report_context().await?;
        Ok(cancel)
    }

    /// Follows an accepted remote task again: after a takeover, a resume, or
    /// a stream that broke. The declared capabilities decide how.
    ///
    /// The mode comes from `rules::reattach` over the agent's registered capabilities:
    /// - subscribe: open a new event stream (after one task read when the
    ///   agent can be queried by task); a failed subscribe is tried again on
    ///   the next tick, unless the agent said the task does not exist: that
    ///   ends the call ([`Call::end_remote_task_gone`]);
    /// - poll: set `polling`, every tick then reads the task;
    /// - neither: the actor goes blind.
    ///
    /// With no stored remote task id there is nothing to follow: the call is
    /// marked unresolved.
    pub async fn reattach(&mut self) -> Flow {
        self.reattach_due = false;
        let target = self.spec().agent.clone();
        if self.held.view().execution.remote.is_none() {
            self.mark_unresolved(UnresolvedKind::Uncertain, "no_remote_task").await;
            return Ok(());
        }
        let Some(capabilities) = self.capabilities().await else {
            self.reattach_due = true;
            return Ok(());
        };
        match self.ports.rules.reattach(&capabilities) {
            Reattach::Subscribe { query_first } => {
                if query_first {
                    // The current state first: it covers what the former
                    // holder may not have reported, under the same identities.
                    self.poll_remote().await?;
                    if self.ended || self.conflicted || self.awaiting_input {
                        return Ok(());
                    }
                }
                let remote = self.held.view().execution.remote.clone().ok_or(crate::call::Stop::Invalid)?;
                crate::observer::calling();
                match self.ports.agent.subscribe(&target, &remote, None).await {
                    Ok(stream) => self.events = Some(stream),
                    // The agent's own "no such task": trying again cannot help.
                    Err(error) if error.is_task_not_found() => self.end_remote_task_gone().await?,
                    // Anything else proves nothing about the task.
                    Err(error) => {
                        tracing::warn!(did = %self.did().0, code = error.code, "subscribe failed; next tick");
                        self.reattach_due = true;
                    }
                }
            }
            Reattach::Poll => self.polling = true,
            Reattach::Unresolved => self.mark_blind("cannot_observe_remote_task").await,
        }
        Ok(())
    }

    /// Reports the state of the remote task as read by a query, unless it is
    /// the state that was reported last (`last_polled`).
    ///
    /// The task status becomes an event kind: submitted/working → snapshot
    /// (intermediate); input/auth-required → a question (key); completed →
    /// final; failed/canceled/rejected → error (B10). Terminal events then
    /// end the call through `on_event`.
    pub async fn report_task_state(&mut self, status: TaskStatus, mut snapshot: Payload, tools: Vec<Payload>) -> Flow {
        if status == TaskStatus::InputRequired {
            let digest = crate::identity::wait_digest(&snapshot);
            let execution = &self.held.view().execution;
            if let Some((seq, previous)) = &execution.rejected_input
                && execution.settled_input_through() == Some(*seq) && digest.as_ref() == Some(previous)
                && let Payload::Inline(value) = &mut snapshot {
                value["retryRefused"] = serde_json::Value::Bool(true);
            }
        }
        if self.last_polled.as_ref().is_some_and(|(last, value, records)| {
            *last == status && value == &snapshot && records == &tools
        }) {
            return Ok(());
        }
        self.last_polled = Some((status, snapshot.clone(), tools.clone()));
        for payload in tools {
            self.report(AgentEventKind::Tool, None, payload).await?;
        }
        // The rules bind these placeholders to the Inbox input key.
        let placeholder = || InputId(String::new());
        let kind = match status {
            TaskStatus::Submitted | TaskStatus::Working => AgentEventKind::Snapshot,
            TaskStatus::InputRequired => AgentEventKind::InputRequired {
                interaction: placeholder(),
            },
            TaskStatus::AuthRequired => AgentEventKind::AuthRequired {
                interaction: placeholder(),
            },
            TaskStatus::Completed => AgentEventKind::Final,
            TaskStatus::Failed | TaskStatus::Canceled | TaskStatus::Rejected => AgentEventKind::Error,
        };
        // The state word the rules read comes from the status, not from
        // whatever shape the snapshot has.
        let snapshot = with_state(snapshot, status);
        self.on_event(kind, None, snapshot).await
    }

    /// Reads the remote task once (query by task id) and reports its state
    /// when it changed. Used by polling, by the read-first re-attach, and
    /// while waiting for a reply. A task the agent no longer has ends the
    /// call; a read that is unsupported or unavailable changes nothing.
    pub async fn poll_remote(&mut self) -> Flow {
        if self.read_remote().await? == RemoteRead::Gone {
            self.end_remote_task_gone().await?;
        }
        Ok(())
    }

    /// The agent accepted the task and now says definitely that it does not
    /// exist (it kept the task in memory and restarted, or dropped it): no
    /// read or subscribe can ever give its result, so the call ends as
    /// failed and the Worker is told, instead of being followed forever.
    ///
    /// Only the agent's own answer counts: `QueryOutcome::NotFound` or a
    /// read error that `is_task_not_found`. An unavailable agent, a
    /// transport-level "not found" and an unsupported read prove nothing.
    ///
    /// A cancel result that is already recorded (confirmed canceled, already
    /// finished) says more about how the task ended than its absence does:
    /// the call then ends on that result.
    pub async fn end_remote_task_gone(&mut self) -> Flow {
        const CODE: &str = "remote_task_not_found";
        let view = self.held.view().clone();
        if view.control.cancel.is_some()
            && matches!(
                view.execution.cancellation,
                CancelObservation::ConfirmedCanceled | CancelObservation::AlreadyFinished { .. }
            )
        {
            return self.carry_out_cancel(&view).await;
        }
        tracing::warn!(did = %self.did().0, "the agent no longer has the remote task; the call fails");
        self.end_with_error("failed", CODE, FinalDispatchOutcome::Failed, CODE).await
    }

    /// `poll_remote`, telling the caller what the read answered. A query
    /// that is unsupported while polling makes the actor blind; an
    /// unavailable agent is not an agent result and is simply asked again
    /// later.
    pub async fn read_remote(&mut self) -> Flow<RemoteRead> {
        let target = self.spec().agent.clone();
        let Some(remote) = self.held.view().execution.remote.clone() else {
            return Ok(RemoteRead::Unreadable);
        };
        crate::observer::calling();
        match self.ports.agent.query(&target, RemoteQuery::ByTask(remote)).await {
            QueryOutcome::Found { remote, status, snapshot, tool_observations } => {
                if self.observe_remote(remote).await? {
                    if self.reconcile_input(status, &snapshot).await? {
                        self.report_task_state(status, snapshot, tool_observations).await?;
                    }
                }
                Ok(RemoteRead::Found)
            }
            QueryOutcome::Unsupported if self.polling => {
                self.mark_blind("query_unsupported").await;
                Ok(RemoteRead::Unreadable)
            }
            // No task read is not "no task": a subscribe may still work.
            QueryOutcome::Unsupported => {
                tracing::warn!(did = %self.did().0, "remote task not readable");
                Ok(RemoteRead::Unreadable)
            }
            QueryOutcome::NotFound => {
                tracing::warn!(did = %self.did().0, "remote task not found");
                Ok(RemoteRead::Gone)
            }
            // Not an agent result: ask again on the next tick.
            QueryOutcome::Unavailable { code } => {
                tracing::debug!(did = %self.did().0, code, "remote task query unavailable");
                Ok(RemoteRead::Unavailable)
            }
        }
    }
}

/// What one read of the remote task answered.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum RemoteRead {
    /// The task was read; its state was reported unless it was a repeat.
    Found,
    /// The agent said definitely that the task does not exist: asking again
    /// cannot help, and nothing else can follow the task either.
    Gone,
    /// There is no task read (unsupported, or no task id is stored): asking
    /// again cannot help, but the task may still exist.
    Unreadable,
    /// The read failed this time.
    Unavailable,
}

/// Ensures a terminal or question payload carries the state word of `status`.
///
/// The rules read the `state` field to build the key event's digest and to
/// tell canceled from failed. Examples:
///
/// ```text
/// Canceled, {"id": "t1"}         → {"id": "t1", "state": "canceled"}
/// Failed,   "oops"               → {"state": "failed", "task": "oops"}
/// Completed, Ref(blob)           → {"state": "completed", "task_ref": <blob>}
/// Working,  anything             → unchanged (intermediate snapshot)
/// ```
fn with_state(snapshot: Payload, status: TaskStatus) -> Payload {
    let word = match status {
        TaskStatus::Submitted | TaskStatus::Working => return snapshot,
        TaskStatus::InputRequired => "input_required",
        TaskStatus::AuthRequired => "auth_required",
        TaskStatus::Completed => "completed",
        TaskStatus::Failed => "failed",
        TaskStatus::Canceled => "canceled",
        TaskStatus::Rejected => "rejected",
    };
    match snapshot {
        Payload::Inline(serde_json::Value::Object(mut object)) => {
            object.insert("state".to_owned(), serde_json::Value::String(word.to_owned()));
            Payload::Inline(serde_json::Value::Object(object))
        }
        Payload::Inline(other) => Payload::Inline(serde_json::json!({ "state": word, "task": other })),
        // A snapshot stored by reference carries no state word: wrap it, so
        // the event itself says how the call ended.
        Payload::Ref(reference) => Payload::Inline(serde_json::json!({ "state": word, "task_ref": reference })),
    }
}
