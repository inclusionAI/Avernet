//! Holder-fenced group calls. The Direct client is not reachable from this driver.
use crate::{
    call::{Call, Flow, Stop, held_write},
    group_result::{ResultSource, completed_result},
    node_history::pinned_history,
    report::Admitted,
};
use bcs_dist_encoding::digest_fields;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::dispatch::HolderError;
use bcs_service_api::port::{
    dist_agent::*,
    dist_group_agent::*,
    repo::distributed::{
        dispatch::{AcceptanceEvidence, SendOperation},
        group_round::RoundBudgetProfile,
        node_history::NodeHistoryRepoPort,
    },
};
use std::sync::{Arc, atomic::Ordering};

#[derive(Clone)]
pub struct GroupDelivery {
    pub client: Arc<dyn DistGroupAgentClientPort>,
    pub history: Arc<dyn NodeHistoryRepoPort>,
}

impl Call {
    pub(super) async fn drive_group(&mut self) -> Flow {
        let Some(driver) = self.group.clone() else {
            tracing::error!(did=%self.did().0, "group delivery authority not configured");
            return Err(Stop::Invalid);
        };
        let spec = self.spec().clone();
        let binding = spec.node_history.clone().ok_or(Stop::Invalid)?;
        if CreationSource::of_sid(&spec.sid) != Some(CreationSource::GroupA2a)
            || binding.round.sid != spec.sid
            || binding.round.tid != spec.tid
            || binding.source != spec.source
            || binding.agent != spec.agent
            || !binding.isolated_memory
            || binding.binding_version.0.is_empty()
            || spec.downstream_context.is_some()
            || spec.attempt == 0
            || spec.pool != self.config.pool
            || spec.did.0
                != format!(
                    "{}.fsm:{}:{}:{}",
                    spec.tid.0, binding.round.generation, spec.source.0, spec.attempt
                )
        {
            return Err(Stop::Invalid);
        }
        let authority = GroupCallAuthority {
            dispatch: spec.did.clone(),
            attempt: spec.attempt,
            binding,
        };
        let request_id = self.ports.rules.start_request_id(&spec.did);
        let mut not_sent = 0;
        let interval = self.config.poll_interval_of(&spec.did);
        let mut wait = interval;
        loop {
            if self.yielding.load(Ordering::SeqCst) {
                return Err(Stop::Yielded);
            }
            let view = held_write!(self, "dispatch read", self.held.refresh());
            // A committed response is sufficient to complete an interrupted report;
            // never repeat a call to find a replacement for that response.
            if view.execution.phase == DispatchPhase::Ended {
                return Ok(());
            }
            if view
                .execution
                .node_responses
                .iter()
                .any(|r| r.kind == AgentEventKind::Final)
            {
                return self.replay_recorded_node_final().await;
            }
            let verifying = view.execution.verification.as_ref();
            if verifying.is_some_and(|h| {
                h.attempt != spec.attempt
                    || h.claim.as_ref().is_none_or(|c| {
                        c.instance != self.config.me || c.epoch != self.held.holder().epoch
                    })
            }) || (verifying.is_none() && view.execution.quarantined.is_some())
            {
                return Err(Stop::Invalid);
            }
            let recovering = self.held.group_product_deadline_elapsed();
            if recovering == Some(true) { return self.incomplete_group_result().await; }
            // Includes a takeover between persisting Completed and handing off.
            if recovering.is_some() && verifying.is_none() { return self.handoff_group().await; }
            match view.execution.phase {
                DispatchPhase::Claimed if verifying.is_none() => {
                    if view.control.cancel.is_some() {
                        return self.end_canceled_unsent().await;
                    }
                    let history = match pinned_history(
                        &spec,
                        driver.history.as_ref(),
                        self.ports.blobs.as_ref(),
                    )
                    .await
                    {
                        Ok(h) => h,
                        Err(e) if crate::call::permanent(&e) => {
                            return self
                                .end_with_error(
                                    "failed",
                                    "node_history_unavailable",
                                    FinalDispatchOutcome::Failed,
                                    "node_history_unavailable",
                                )
                                .await;
                        }
                        Err(_) => {
                            self.group_wait(wait).await;
                            wait = wait.saturating_mul(2).min(self.config.backoff_max);
                            continue;
                        }
                    };
                    let Some(payload) = self.load(&spec.request).await? else {
                        return self
                            .end_with_error(
                                "failed",
                                "request_unavailable",
                                FinalDispatchOutcome::Failed,
                                "request_unavailable",
                            )
                            .await;
                    };
                    let context = format!("fsm-node:{}", request_id.0);
                    let body = serde_json::to_vec(&(&payload, &context, &history))
                        .map_err(|_| Stop::Invalid)?;
                    if body.len() > RoundBudgetProfile::v1().inbound_bytes {
                        return self
                            .end_with_error(
                                "failed",
                                "node_history_input_budget",
                                FinalDispatchOutcome::Failed,
                                "node_history_input_budget",
                            )
                            .await;
                    }
                    let proof = SendProof {
                        dedupe_domain: String::new(),
                        guarantee_deadline: TimestampMillis(0),
                        operation: ProofOperation::Start {
                            request_id: request_id.clone(),
                        },
                        body_digest: digest_fields(&[
                            b"fsm-start:v1",
                            request_id.0.as_bytes(),
                            &body,
                        ]),
                        config_digest: digest_fields(&[
                            b"fsm-binding:v1",
                            spec.pool.0.as_bytes(),
                            spec.agent.0.as_bytes(),
                            authority.binding.binding_version.0.as_bytes(),
                            authority.binding.workflow.digest.0.as_bytes(),
                        ]),
                    };
                    // Uncertain CAS means do not call. Re-read on the next pass;
                    // Sending is observe-only even if this process wrote the intent.
                    match self.held.begin_group_start(proof).await {
                        Ok(_) => {}
                        Err(HolderError::Lost) => return Err(Stop::Lost),
                        Err(HolderError::InvalidTransition { code })
                            if code != "group_start_not_fresh" =>
                        {
                            return Err(Stop::Invalid);
                        }
                        Err(HolderError::Store(e)) if crate::call::permanent(&e) => {
                            return Err(Stop::Invalid);
                        }
                        Err(_) => {
                            self.group_wait(wait).await;
                            wait = wait.saturating_mul(2).min(self.config.backoff_max);
                            continue;
                        }
                    }
                    let send = StableSendRequest {
                        request_id: request_id.clone(),
                        context_id: Some(context),
                        payload,
                    };
                    match driver.client.start(&authority, send, history).await {
                        SendOutcome::Completed { result } => {
                            return self.group_sync_result(&result).await;
                        }
                        SendOutcome::Accepted { remote, events } => {
                            use futures::{FutureExt, StreamExt};
                            if let Some(mut events) = events
                                && let Some(Some(Ok(event))) = events.next().now_or_never()
                                && !remote.task_id.is_empty() && event.remote == remote
                                && event.kind == AgentEventKind::Final
                                && let Ok(product) = completed_result(&event.payload, ResultSource::TaskQuery)
                            {
                                // The peer need not retain this product for GetTask. Persist the
                                // evidence before the acceptance write can divert takeover to query.
                                let product = self.remember_node_response(&AgentEventKind::Final, product).await?;
                                self.group_accept(&request_id, remote).await?;
                                return self.report_group_final(product).await;
                            }
                            self.group_accept(&request_id, remote).await?;
                            continue;
                        }
                        SendOutcome::NotSent { .. } => {
                            let retry = not_sent < self.config.not_sent_retries;
                            held_write!(
                                self,
                                "node not sent",
                                self.held
                                    .record_node_start(DeliveryState::Undelivered, retry)
                            );
                            if !retry {
                                return self
                                    .end_with_error(
                                        "failed",
                                        "node_start_not_sent",
                                        FinalDispatchOutcome::Failed,
                                        "node_start_not_sent",
                                    )
                                    .await;
                            }
                            not_sent += 1;
                        }
                        SendOutcome::Rejected { .. } => {
                            held_write!(
                                self,
                                "node rejected",
                                self.held
                                    .record_node_start(DeliveryState::Undelivered, false)
                            );
                            return self
                                .end_with_error(
                                    "rejected",
                                    "node_start_rejected",
                                    FinalDispatchOutcome::Failed,
                                    "node_start_rejected",
                                )
                                .await;
                        }
                        SendOutcome::OutcomeUnknown { .. } => {}
                    }
                }
                DispatchPhase::Sending | DispatchPhase::Accepted => {
                    if view.execution.node_input_delivery == Some(DeliveryState::Undelivered) {
                        return self
                            .end_with_error(
                                "failed",
                                "node_start_not_sent",
                                FinalDispatchOutcome::Failed,
                                "node_start_not_sent",
                            )
                            .await;
                    }
                    // A possibly-sent unaccepted start must leave the normal
                    // actor pool. Never spend a second Start to resolve it.
                    if verifying.is_none() && view.execution.phase == DispatchPhase::Sending {
                        return self.handoff_group().await;
                    }
                    if recovering.is_none() && let (Some(intent), Some(remote)) =
                        (&view.control.cancel, &view.execution.remote)
                    {
                        match view.execution.cancellation {
                            CancelObservation::ConfirmedCanceled => {
                                return self
                                    .end_with_error(
                                        "canceled",
                                        "agent_canceled",
                                        FinalDispatchOutcome::Canceled,
                                        "cancel_confirmed",
                                    )
                                    .await;
                            }
                            CancelObservation::NotSent
                            | CancelObservation::Sending
                            | CancelObservation::OutcomeUnknown => {
                                held_write!(
                                    self,
                                    "cancel intent",
                                    self.held.record_cancel(CancelObservation::Sending)
                                );
                                let obs = match driver
                                    .client
                                    .cancel(&authority, remote, intent.request_id.clone())
                                    .await
                                {
                                    CancelOutcome::ConfirmedCanceled => {
                                        CancelObservation::ConfirmedCanceled
                                    }
                                    CancelOutcome::AlreadyFinished(outcome) => {
                                        CancelObservation::AlreadyFinished { outcome }
                                    }
                                    CancelOutcome::RequestAccepted => {
                                        CancelObservation::RequestAccepted
                                    }
                                    CancelOutcome::Rejected { .. } => CancelObservation::Rejected {
                                        code: "node_cancel_rejected".into(),
                                    },
                                    CancelOutcome::OutcomeUnknown { .. } => {
                                        CancelObservation::OutcomeUnknown
                                    }
                                };
                                held_write!(
                                    self,
                                    "cancel observation",
                                    self.held.record_cancel(obs.clone())
                                );
                                if obs == CancelObservation::OutcomeUnknown && verifying.is_none() {
                                    return self.handoff_group().await;
                                }
                                if obs == CancelObservation::ConfirmedCanceled {
                                    continue;
                                }
                            }
                            _ => {}
                        }
                    }
                    let query = if let Some(handoff) = verifying {
                        match (&handoff.method, &handoff.key) {
                            (VerificationMethod::Query, VerificationKey::ByTask { remote })
                                if authority.binding.query_by_task
                                    && view.execution.remote.as_ref() == Some(remote) =>
                            {
                                RemoteQuery::ByTask(remote.clone())
                            }
                            (
                                VerificationMethod::Query,
                                VerificationKey::ByRequest { request_id: key },
                            ) if authority.binding.query_by_request && key == &request_id => {
                                RemoteQuery::ByRequest(key.clone())
                            }
                            (VerificationMethod::CancelOnly | VerificationMethod::Retain, _) => {
                                return Ok(());
                            }
                            _ => return Err(Stop::Invalid),
                        }
                    } else if let Some(remote) = &view.execution.remote
                        && authority.binding.query_by_task
                    {
                        RemoteQuery::ByTask(remote.clone())
                    } else if authority.binding.query_by_request {
                        RemoteQuery::ByRequest(request_id.clone())
                    } else {
                        return self.handoff_group().await;
                    };
                    let observation = driver.client.query(&authority, query).await;
                    if verifying.is_none() && !matches!(&observation, QueryOutcome::Found { .. }) {
                        return self.handoff_group().await;
                    }
                    if let QueryOutcome::Found {
                        remote,
                        status,
                        snapshot,
                    } = observation
                    {
                        if view.execution.remote.as_ref().is_some_and(|r| r != &remote) {
                            return Err(Stop::Invalid);
                        }
                        if view.execution.remote.is_none() {
                            self.group_accept(&request_id, remote.clone()).await?;
                        }
                        if recovering.is_some() && status != TaskStatus::Completed { return Ok(()); }
                        match status {
                            TaskStatus::Completed => {
                                if let Ok(result) = completed_result(&snapshot, ResultSource::TaskQuery) {
                                    return self.group_final(result).await;
                                }
                                if recovering.is_none() {
                                    held_write!(self, "completed task without product", self.held.record_missing_group_product(&remote));
                                }
                                if self.held.group_product_deadline_elapsed() == Some(true) { return self.incomplete_group_result().await; }
                                if verifying.is_none() { return self.handoff_group().await; }
                            }
                            TaskStatus::Failed | TaskStatus::Rejected | TaskStatus::Canceled => {
                                self.remember_node_response(&AgentEventKind::Error, snapshot)
                                    .await?;
                                let (state, outcome) = if status == TaskStatus::Canceled {
                                    ("canceled", FinalDispatchOutcome::Canceled)
                                } else {
                                    ("failed", FinalDispatchOutcome::Failed)
                                };
                                return self
                                    .end_with_error(state, "node_stopped", outcome, "node_stopped")
                                    .await;
                            }
                            TaskStatus::InputRequired | TaskStatus::AuthRequired => {
                                let kind = if status == TaskStatus::InputRequired {
                                    AgentEventKind::InputRequired {
                                        interaction: InteractionId(request_id.0.clone()),
                                    }
                                } else {
                                    AgentEventKind::AuthRequired {
                                        interaction: InteractionId(request_id.0.clone()),
                                    }
                                };
                                let payload = self.remember_node_response(&kind, snapshot).await?;
                                self.report(kind, None, payload).await?;
                            }
                            _ => {}
                        }
                    }
                }
                _ => return Err(Stop::Invalid),
            }
            if verifying.is_some() {
                return Ok(());
            } // one due visit, release its reserved slot
            self.status.pending_effect.store(true, Ordering::SeqCst);
            self.group_wait(wait).await;
            wait = wait.saturating_mul(2).min(self.config.backoff_max);
        }
    }
    async fn handoff_group(&mut self) -> Flow {
        let delay = self.config.backoff_min;
        held_write!(
            self,
            "group verification handoff",
            self.held.hand_off_verification(delay)
        );
        Ok(())
    }
    async fn group_wait(&mut self, delay: std::time::Duration) {
        tokio::select! {_ = self.poke.notified()=>{}, _ = tokio::time::sleep(delay)=>{}}
    }
    async fn group_accept(&mut self, id: &RequestId, remote: RemoteTaskRef) -> Flow {
        let evidence = AcceptanceEvidence {
            operation: SendOperation::Start {
                request_id: id.clone(),
            },
            remote,
        };
        held_write!(
            self,
            "node acceptance",
            self.held.record_acceptance(evidence.clone())
        );
        Ok(())
    }
    async fn incomplete_group_result(&mut self) -> Flow {
        self.end_with_error("failed", "node_result_incomplete", FinalDispatchOutcome::Failed, "completed_without_product").await
    }
    async fn group_sync_result(&mut self, result: &Payload) -> Flow {
        match completed_result(result, ResultSource::DirectAnswer) {
            Ok(result) => self.group_final(result).await,
            Err(code) => {
                held_write!(
                    self,
                    "node delivery",
                    self.held.record_node_start(DeliveryState::Delivered, false)
                );
                let payload = Payload::Inline(serde_json::json!({
                    "state": "failed", "code": "node_result_incomplete", "reason": code,
                }));
                if self.report(AgentEventKind::Error, None, payload).await? == Admitted::Yes {
                    self.finish(FinalDispatchOutcome::Failed, "node_result_invalid").await?;
                }
                Ok(())
            }
        }
    }
    async fn group_final(&mut self, result: Payload) -> Flow {
        let result = self
            .remember_node_response(&AgentEventKind::Final, result)
            .await?;
        self.report_group_final(result).await
    }
    async fn report_group_final(&mut self, result: Payload) -> Flow {
        if self.report(AgentEventKind::Final, None, result).await? == Admitted::Yes {
            self.finish(FinalDispatchOutcome::Completed, "sync_result")
                .await?;
            Ok(())
        } else {
            Err(Stop::Invalid)
        }
    }
}
