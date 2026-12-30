//! Control the Worker writes into the dispatch: human replies and cancels.
//!
//! A reply continues the same call on the same remote task. It is confirmed
//! only when the agent definitely accepted it, and only as a gap-free prefix;
//! removing delivered inputs is the Worker's job. The Connector never cancels
//! on its own: it carries out the cancel it finds, and keeps "request
//! accepted", "confirmed canceled" and "unknown" apart.
//!
//! Where the Worker's control lives in `disp`:
//! - `/control/pending_input`: human replies, each with a `seq` (1, 2, …).
//!   "Pending" means "in the Worker's queue", not "unconfirmed": only the
//!   Worker removes entries, so a reply the agent took stays listed until the
//!   Worker cleans up. The holder sends the entry with `seq =
//!   confirmed_input_through + 1` (see `rules::next_input`) to the stored
//!   remote task (B12).
//! - `/execution/confirmed_input_through`: written by the holder when the
//!   agent definitely accepted a reply (`confirm_input`).
//! - `/connector/input_sending`: the holder's durable intent for a reply
//!   (`begin_send(Input)`), written before the network call (B3).
//! - `/control/cancel` (Worker) and `/execution/cancellation` (holder, the
//!   cancel observation): `NotSent` → `Sending` → `RequestAccepted` |
//!   `ConfirmedCanceled` | `AlreadyFinished` | `Rejected` | `OutcomeUnknown`.
//!
//! A failed reply blocks later replies (`input_blocked`) but the call is
//! still followed and can still be canceled. That differs from an unresolved
//! START (`Call::unresolved`), where only a cancel is acted on.

use crate::call::{Call, Flow, Stop, UnresolvedKind, held_write};
use crate::report::Admitted;
use crate::send::RemoteRead;
use bcs_dist_model::*;
use bcs_service_api::core::dist_connector::{INPUT_MAYBE_SENT, UncertainSend};
use bcs_service_api::port::dist_agent::{CancelOutcome, SendOutcome, StableSendRequest};
use bcs_service_api::port::repo::distributed::dispatch::{
    AcceptanceEvidence, HolderError, SendOperation,
};

impl Call {
    /// Forwards the next pending input to the remote task.
    ///
    /// Steps: record the send intent; load the payload (it may be a blob);
    /// send with request id `<did>:in:<seq>` on the stored remote task and
    /// context; on a definite acceptance confirm the input. Called from the
    /// tick, at most once per tick, so a retry waits for the next tick.
    /// Returns without sending when no remote task id is stored yet.
    pub async fn send_input(&mut self, input: PendingInput) -> Flow {
        let did = self.did().clone();
        let target = self.spec().agent.clone();
        let Some(capabilities) = self.capabilities().await else { return Ok(()) };
        let Some(remote) = self.held.view().execution.remote.clone() else {
            return Ok(());
        };
        let request_id = self.ports.rules.input_request_id(&did, input.seq);
        let operation = SendOperation::Input {
            seq: input.seq,
            request_id: request_id.clone(),
        };
        let resend_allowed = self.ports.rules.uncertain_input(&capabilities) == UncertainSend::Resend;
        // A resend after an unknown outcome waits out its backoff.
        if self.input_resends > 0 && self.backing_off() {
            return Ok(());
        }
        match self.held.begin_send(operation.clone()).await {
            Ok(_) => {}
            Err(HolderError::Lost) => return Err(Stop::Lost),
            // A former holder recorded intent for this input and it is not
            // confirmed: it may already be with the agent. Intent is durable;
            // only an idempotent agent gets it again (then the code falls
            // through and resends it).
            Err(HolderError::InvalidTransition { code }) if code == INPUT_MAYBE_SENT => {
                if !resend_allowed {
                    return self.block_input(UnresolvedKind::Uncertain, "input_maybe_sent").await;
                }
            }
            // A temporary store error or another refusal: nothing was sent,
            // try again on the next tick.
            Err(error) => {
                tracing::warn!(did = %did.0, ?error, "input send intent not recorded; next tick");
                return Ok(());
            }
        }
        let Some(payload) = self.load(&input.payload).await? else {
            return self.block_input(UnresolvedKind::NotSent, "input_unavailable").await;
        };
        let waiting_message = match &payload {
            Payload::Inline(value) => value["waitingDigest"].as_str().map(|s| Digest(s.to_owned())),
            Payload::Ref(_) => None,
        };
        let send = StableSendRequest {
            request_id,
            context_id: remote.context_id.clone(),
            payload,
        };
        crate::observer::calling();
        match self.ports.agent.send_input(&target, &remote, send).await {
            SendOutcome::Accepted { remote, events } => {
                if let Some(code) = self.remote_error(&remote) {
                    return self.fail_identity(code).await;
                }
                self.confirm(input.seq, operation, remote).await?;
                self.report_context().await?;
                match events {
                    Some(stream) => self.events = Some(stream),
                    None => self.reattach_due = true,
                }
                Ok(())
            }
            SendOutcome::Completed { context_id, result } =>
                self.complete_message(operation, context_id, result).await,
            // The agent definitely did not take it: not confirmed.
            SendOutcome::Rejected { .. } if waiting_message.is_some() => {
                let digest = waiting_message.ok_or(Stop::Invalid)?;
                held_write!(self, "input refusal", self.held.reject_input(input.seq, digest.clone()));
                self.last_polled = None;
                self.events = None;
                self.awaiting_input = true;
                self.poll_remote().await
            }
            SendOutcome::Rejected { code } => self.block_input(UnresolvedKind::NotSent, &code).await,
            SendOutcome::NotSent { code } => {
                self.input_not_sent += 1;
                if self.input_not_sent > self.config.not_sent_retries {
                    return self.block_input(UnresolvedKind::NotSent, &code).await;
                }
                Ok(()) // retried on the next tick
            }
            SendOutcome::OutcomeUnknown { code } => {
                if !resend_allowed {
                    return self.block_input(UnresolvedKind::Uncertain, &code).await;
                }
                // An idempotent input is sent again, with backoff and a bound
                // like the start's resend.
                self.input_resends += 1;
                if self.input_resends > self.config.not_sent_retries {
                    return self.block_input(UnresolvedKind::Uncertain, "resend_exhausted").await;
                }
                tracing::warn!(did = %did.0, code, "input outcome unknown; resending after a backoff");
                self.back_off();
                Ok(())
            }
        }
    }

    /// Records that the agent definitely accepted input `seq`
    /// (`confirmed_input_through = seq`, a gap-free prefix) and resets the
    /// per-input counters and the tick backoff. The entry stays in
    /// `/control/pending_input` until the Worker removes it.
    pub(super) async fn confirm(&mut self, seq: InputSeq, operation: SendOperation, remote: RemoteTaskRef) -> Flow {
        let evidence = AcceptanceEvidence { operation, remote };
        held_write!(self, "input confirmation", self.held.confirm_input(seq, evidence.clone()));
        self.awaiting_input = false;
        self.input_not_sent = 0;
        self.input_resends = 0;
        self.reset_backoff();
        // The polled state is deliberately kept: until a poll observes
        // something else, an identical read is the question just answered
        // (the agent has not processed the reply yet), not a new one. A
        // question the agent really asks again differs, because the adapter
        // passes the agent's message on whole, with its message id.
        Ok(())
    }

    /// The input stays pending and unconfirmed; later inputs wait behind it.
    /// It is logged; the Worker is not told. Unlike `mark_unresolved` the
    /// call keeps being followed and canceled, and `Call::unresolved` is not
    /// set.
    async fn block_input(&mut self, kind: UnresolvedKind, code: &str) -> Flow {
        self.input_blocked = true;
        if kind == UnresolvedKind::Uncertain && self.held.view().execution.remote.as_ref().is_some_and(|r| r.hitl) {
            self.last_polled = None;
            self.polling = true;
        }
        self.log_unresolved(kind, code);
        Ok(())
    }

    /// Carries out a cancel the Worker wrote, once per observation state.
    ///
    /// The stored observation decides: open states (`NotSent`, `Sending`,
    /// `OutcomeUnknown`) send the cancel; a definite result a former holder
    /// recorded but did not finish on is finished now; `RequestAccepted` and
    /// `Rejected` are never sent again. An agent without cancel support gets
    /// `Rejected { cancel_unsupported }` recorded and no request. Each attempt
    /// writes `Sending` before
    /// the request and the answer after it. An `OutcomeUnknown` answer is
    /// retried on a later tick, spaced by the tick backoff (`retry_after`), so
    /// the actor does not sleep and keeps serving the call meanwhile.
    pub async fn carry_out_cancel(&mut self, view: &DispatchView) -> Flow {
        let Some(intent) = view.control.cancel.clone() else {
            return Ok(());
        };
        match &view.execution.cancellation {
            CancelObservation::NotSent | CancelObservation::Sending | CancelObservation::OutcomeUnknown => {}
            // A definite result is recorded but the call is not ended: the
            // holder that observed it died before reporting. Finish its work.
            CancelObservation::ConfirmedCanceled => {
                return self
                    .end_with_error(TerminalStatus::Canceled, "agent_canceled", "cancel_confirmed")
                    .await;
            }
            CancelObservation::AlreadyFinished { outcome } => return self.end_already_finished(*outcome).await,
            // Accepted (wait for the agent) or refused: no second attempt.
            CancelObservation::RequestAccepted | CancelObservation::Rejected { .. } => return Ok(()),
        }
        let Some(remote) = view.execution.remote.clone() else {
            return Ok(());
        };
        // A cancel whose outcome stayed unknown is tried again, but not on
        // every tick: each attempt costs two dispatch writes and one request
        // to an agent that is already failing.
        if view.execution.cancellation != CancelObservation::NotSent && self.backing_off() {
            return Ok(());
        }
        let target = view.spec.agent.clone();
        let Some(caps) = self.capabilities().await else { return Ok(()) };
        if !caps.cancel {
            let refused = CancelObservation::Rejected {
                code: "cancel_unsupported".into(),
            };
            held_write!(self, "cancel observation", self.held.record_cancel(refused.clone()));
            return Ok(());
        }
        held_write!(self, "cancel intent", self.held.record_cancel(CancelObservation::Sending));
        crate::observer::calling();
        let outcome = self.ports.agent.cancel(&target, &remote, intent.request_id.clone()).await;
        let (observed, returned) = match outcome {
            CancelOutcome::RequestAccepted { remote } => (CancelObservation::RequestAccepted, Some(remote)),
            CancelOutcome::ConfirmedCanceled { remote } => (CancelObservation::ConfirmedCanceled, Some(remote)),
            CancelOutcome::AlreadyFinished { remote, outcome } =>
                (CancelObservation::AlreadyFinished { outcome }, Some(remote)),
            CancelOutcome::Rejected { code, remote } => (CancelObservation::Rejected { code }, remote),
            CancelOutcome::OutcomeUnknown { .. } => (CancelObservation::OutcomeUnknown, None),
        };
        if let Some(task) = &returned {
            let error = if task.task_id.is_empty() {
                Some("downstream_task_mismatch")
            } else {
                self.remote_error(task)
            };
            if let Some(code) = error {
                held_write!(self, "cancel observation", self.held.record_cancel(CancelObservation::OutcomeUnknown));
                return self.fail_identity(code).await;
            }
        }
        held_write!(self, "cancel observation", self.held.record_cancel_response(observed.clone(), returned.clone()));
        self.report_context().await?;
        if observed == CancelObservation::OutcomeUnknown {
            self.back_off();
        } else {
            self.reset_backoff();
        }
        match observed {
            CancelObservation::ConfirmedCanceled => {
                self.end_with_error(TerminalStatus::Canceled, "agent_canceled", "cancel_confirmed")
                    .await
            }
            CancelObservation::AlreadyFinished { outcome } => self.end_already_finished(outcome).await,
            // Accepted is not canceled: keep following until the agent ends.
            // Unknown is tried again on a later tick; a refusal is final.
            _ => Ok(()),
        }
    }

    /// The agent had already finished: report its own terminal state.
    ///
    /// When the task can be queried, it is read first (at most
    /// `not_sent_retries` + 1 times, spaced by the tick backoff), so the
    /// real result is reported rather than an empty one. If the read ends
    /// the call, done. Otherwise the outcome from the cancel answer is
    /// reported: `completed` as a final event, `failed` / `canceled` as an
    /// error event. `finished_reads = u32::MAX` marks the reads as used up.
    async fn end_already_finished(&mut self, finished: FinalDispatchOutcome) -> Flow {
        if self.finished_reads <= self.config.not_sent_retries && self.capabilities().await.is_some_and(|caps| caps.query_by_task) {
            // The task's real result (message, artifacts) is preferred over
            // an empty one under the same identity, so the task is read: a
            // bounded number of times, spaced by the per-call backoff.
            if self.backing_off() {
                return Ok(());
            }
            // A terminal state reported earlier is reported again (same
            // identity); a non-terminal one is not repeated on every read.
            if self.last_polled.as_ref().is_some_and(|(status, ..)| {
                !matches!(status, TaskStatus::Submitted | TaskStatus::Working)
            }) {
                self.last_polled = None;
            }
            let read = self.read_remote().await?;
            if self.ended || self.conflicted {
                return Ok(());
            }
            // Read but not terminal yet (the read lags the cancel answer), or
            // not readable this time: try again later, up to the bound. A
            // definite "no such task" or "no task read" is not asked again.
            if matches!(read, RemoteRead::Found | RemoteRead::Unavailable) {
                self.finished_reads += 1;
                if self.finished_reads <= self.config.not_sent_retries {
                    self.back_off();
                    return Ok(());
                }
            }
            self.finished_reads = u32::MAX;
            self.reset_backoff();
        }
        // No task read, or it did not give the result: the cancel answer
        // said definitely how the call ended, so report that.
        match finished {
            FinalDispatchOutcome::Completed => {
                let payload = Payload::Inline(serde_json::json!({ "state": "completed" }));
                if self.report(AgentEventKind::Terminal { status: TerminalStatus::Completed }, None, payload).await? == Admitted::Yes {
                    self.finish(finished, "already_finished").await?;
                }
                Ok(())
            }
            FinalDispatchOutcome::Failed => {
                self.end_with_error(TerminalStatus::Failed, "agent_failed", "already_finished").await
            }
            FinalDispatchOutcome::Canceled => {
                self.end_with_error(TerminalStatus::Canceled, "agent_canceled", "already_finished").await
            }
        }
    }
}

impl Call {
    /// A new disjoint batch or a distinct plain question proves that the
    /// previous wait ended. A downgraded copy of that wait proves nothing.
    pub(super) async fn reconcile_input(&mut self, status: TaskStatus, snapshot: &Payload) -> Flow<bool> {
        let Some(input) = self.ports.rules.next_input(self.held.view()).cloned() else { return Ok(true) };
        if !self.held.view().execution.remote.as_ref().is_some_and(|r| r.hitl) { return Ok(true); }
        let Some(Payload::Inline(reply)) = self.load(&input.payload).await? else { return Ok(false) };
        let Some(previous) = hitl_batch(&reply, "resolve") else { return Ok(true) };
        if status == TaskStatus::InputRequired {
            let Payload::Inline(v) = snapshot else { return Ok(false) };
            let message = crate::identity::status_message(v).unwrap_or(&serde_json::Value::Null);
            if let Some(next) = hitl_batch(message, "requested") {
                if next.keys().any(|id| previous.contains_key(id)) {
                    if crate::identity::wait_digest(snapshot).as_ref().map(|d| d.0.as_str()) != reply["waitingDigest"].as_str() {
                        self.conflicted = true;
                    }
                    return Ok(false);
                }
            } else {
                // A peer may project the same HITL question to plain text if
                // the recovery RPC did not negotiate HITL. Its ID is stable.
                let distinct = matches!((message["messageId"].as_str(), reply["waitingMessageId"].as_str()),
                    (Some(next), Some(old)) if !next.trim().is_empty() && next != old);
                if !distinct || message["role"] != "ROLE_AGENT"
                    || message["extensions"].as_array().is_some_and(|uris| uris.iter().any(|u| u == HITL_V1))
                    || !message["parts"].as_array().is_some_and(|parts| !parts.is_empty() && parts.iter().all(|p| p["text"].is_string()))
                {
                    return Ok(false);
                }
            }
        }
        if !self.input_blocked {
            // On takeover, begin_send first checks the previous owner's durable intent.
            return Ok(matches!(status, TaskStatus::Completed | TaskStatus::Failed | TaskStatus::Canceled | TaskStatus::Rejected));
        }
        if status == TaskStatus::Submitted { return Ok(false); }
        let remote = self.held.view().execution.remote.clone().ok_or(Stop::Invalid)?;
        let operation = SendOperation::Input { seq: input.seq, request_id: self.ports.rules.input_request_id(self.did(), input.seq) };
        self.confirm(input.seq, operation, remote).await?;
        self.input_blocked = false;
        Ok(true)
    }
}
