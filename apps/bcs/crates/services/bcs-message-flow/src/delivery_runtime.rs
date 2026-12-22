//! Single scheduler with bounded preparation/send tasks and an independent,
//! small abort task set. Admission flags never filter already-persisted work.
use crate::group_flow::run_result;
use crate::message_delivery::MessageDeliveryCore;
use bcs_domain::{
    DeliveryType,
    message_delivery::{DeliveryWaitReason, MessageDeliveryStatus as Status, PersistedMessageDelivery},
};
use bcs_protocol::BcsFrame;
use bcs_service_api::core::message_delivery::{
    DeliveryLifecycleEvent as Event, DeliveryScheduleAction, DeliveryScheduleEntry,
    DeliveryScheduleSnapshot, MessageDeliverySchedulingCoreService,
};
use bcs_service_api::{BotAbortDeliveryResult, BotDeliveryPort, BotDeliveryResult, ServiceError, ServiceResult};
use bcs_service_api::{
    DeliveryTransitionCommand, ManagedDeliveryError, ManagedDeliveryPreparationService,
    ManagedMessageDeliveryService, PreparedManagedDelivery,
};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::task::JoinSet;
use bcs_service_api::port::repo::message_delivery::{DeliveryLookup, DeliveryWorkBatch};

#[derive(Clone)]
pub struct DeliveryRuntimePolicy {
    pub max_running: usize,
    pub min_send_interval_ms: u64,
}

#[derive(Clone)]
pub struct DeliveryRuntimeConfig {
    pub max_safe_retries: u32,
    pub pause_dispatch: bool,
    pub bots: BTreeMap<String, DeliveryRuntimePolicy>,
    pub tick: Duration,
    pub expiry_tick: Duration,
    pub io_timeout: Duration,
    pub run_timeout: Duration,
    pub cancel_timeout: Duration,
    /// Gives WebSocket Bots a short chance to reconnect after this scheduler
    /// process or master epoch starts. This is not an offline queue policy.
    pub startup_recovery_grace: Duration,
    pub max_tasks: usize,
    pub max_abort_tasks: usize,
}

#[derive(Clone)]
pub struct DeliveryRuntime {
    pub policy: Option<Arc<crate::delivery_policy::LiveDeliveryPolicy>>,
    pub service: Arc<dyn ManagedMessageDeliveryService>,
    pub preparation: Arc<dyn ManagedDeliveryPreparationService>,
    pub transport: Arc<dyn BotDeliveryPort>,
    pub config: DeliveryRuntimeConfig,
}

enum WorkResult {
    Prepared(
        PersistedMessageDelivery,
        ServiceResult<PreparedManagedDelivery>,
    ),
    Sent(String, String, Option<ServiceResult<BotDeliveryResult>>),
}

fn now_ms() -> i64 {
    chrono::Utc::now().timestamp_millis()
}

const TASK_ABORT_RESERVE: Duration = Duration::from_secs(5 * 60);

fn waiting_for_creator(row: &PersistedMessageDelivery, now: i64) -> bool {
    (row.attempt_no == 0 || run_result::reconnecting(row))
        && !row.state.may_have_been_sent
        && run_result::private(row)
        && now < run_result::reconnect_until(row)
}

fn not_sent(
    row: &PersistedMessageDelivery, retry: bool, error: Option<&ServiceError>,
) -> DeliveryTransitionCommand {
    let not_enqueued = matches!(error, Some(ServiceError::DeliveryNotSent {
        code: "state_machine_send_not_enqueued", retryable: true,
    }));
    if !run_result::pinned(row) {
        // A public result can have exactly the same wire actor id and name.
        // It keeps the original WS rejection even with generic retries enabled.
        return event(row, if not_enqueued { Event::TransportRejected } else { Event::DefinitelyNotSent { retry } });
    }
    let mut cmd = event(row, Event::DefinitelyNotSent { retry: false });
    if not_enqueued {
        if let Some(end) = run_result::retry_deadline(row).filter(|end| *end > cmd.now_ms) {
            cmd.event = Event::DefinitelyNotSent { retry: true };
            cmd.deadline_at_ms = Some(end);
        }
    }
    cmd
}

fn run_timeout_for(row: &PersistedMessageDelivery, provider_timeout: Duration) -> Duration {
    let is_worker_task = row.flow_kind == bcs_domain::message_delivery::DeliveryFlowKind::Task
        && matches!(crate::queued_task::intent(row), Ok(Some(task)) if task.leg == crate::queued_task::TaskLeg::Dispatch);
    if is_worker_task {
        provider_timeout.checked_sub(TASK_ABORT_RESERVE).filter(|time| !time.is_zero())
            .unwrap_or(provider_timeout / 2)
    } else {
        provider_timeout
    }
}

fn event(row: &PersistedMessageDelivery, kind: Event) -> DeliveryTransitionCommand {
    DeliveryTransitionCommand {
        delivery_id: row.delivery_id.clone(),
        expected_state_version: row.state.state_version,
        event: kind,
        now_ms: now_ms(),
        request_id: None,
        actor_id: None,
        reply: None,
        transport_context_json: None,
        deadline_at_ms: None,
    }
}

fn schedule_rows(rows: &[PersistedMessageDelivery], bot: &str) -> Vec<DeliveryScheduleEntry> {
    rows.iter()
        .filter(|d| d.target_bot_id == bot && d.state.kind == DeliveryType::Send)
        .map(|d| DeliveryScheduleEntry {
            delivery_id: d.delivery_id.clone(),
            session_id: d.session_id.clone(),
            source_session_seq: d.source_session_seq as u64,
            state: d.state,
            available_at_ms: d.available_at_ms,
            expire_at_ms: d.expire_at_ms,
        })
        .collect()
}

impl DeliveryRuntime {
    async fn policies(&self, bot_ids: &[String]) -> (BTreeMap<String, DeliveryRuntimePolicy>, bool, u32, Option<u64>) {
        if let Some(live) = &self.policy {
            let current = live.snapshot.read().await;
            let bots = bot_ids.iter().map(|bot| {
                let policy = current.policy.bot(bot);
                (bot.clone(), DeliveryRuntimePolicy { max_running: policy.max_running as usize, min_send_interval_ms: policy.min_send_interval_ms })
            }).collect();
            (bots, current.policy.pause_dispatch, current.policy.safe_retry.as_ref().map_or(0, |r| r.max_retries), Some(current.version))
        } else { (self.config.bots.clone(), self.config.pause_dispatch, self.config.max_safe_retries, None) }
    }
    async fn get(&self, id: &str) -> Result<Option<PersistedMessageDelivery>, ManagedDeliveryError> {
        Ok(self.service.lookup(DeliveryLookup::Id(id.into())).await?.into_iter().next())
    }
    async fn bot_available(&self, bot_id: &str) -> bool {
        tokio::time::timeout(
            self.config.io_timeout,
            self.preparation.is_available(bot_id),
        )
        .await
        .unwrap_or(false)
    }

    async fn transition(
        &self,
        command: DeliveryTransitionCommand,
    ) -> Result<Option<PersistedMessageDelivery>, ManagedDeliveryError> {
        match self.service.transition(command).await {
            Ok(row) => Ok(Some(row)),
            Err(ManagedDeliveryError::Conflict | ManagedDeliveryError::NotFound)
            | Err(ManagedDeliveryError::Repository(
                bcs_service_api::port::repo::message_delivery::MessageDeliveryRepoError::Conflict,
            ))
            | Err(ManagedDeliveryError::Lifecycle(
                bcs_service_api::core::message_delivery::DeliveryLifecycleError::StaleVersion {
                    ..
                },
            )) => Ok(None),
            Err(error) => Err(error),
        }
    }
    /// Deployment guarantees one scheduler per database. A
    /// shutdown aborts owned I/O futures and reconciles possible sends to Unknown.
    pub async fn run(
        self,
        mut shutdown: tokio::sync::watch::Receiver<bool>,
    ) -> Result<(), ManagedDeliveryError> {
        if self.config.tick.is_zero()
            || self.config.expiry_tick.is_zero()
            || self.config.io_timeout.is_zero()
            || self.config.run_timeout.is_zero()
            || self.config.cancel_timeout.is_zero()
            || self.config.max_tasks == 0
            || self.config.max_abort_tasks == 0
            || self.config.bots.values().any(|p| p.max_running == 0)
        {
            return Err(ManagedDeliveryError::Conflict);
        }
        macro_rules! storage {
            ($work:expr) => {
                crate::storage_retry::retry(Some(shutdown.clone()), "scheduler",
                    crate::storage_retry::managed_storage, || $work).await?
            };
        }
        storage!(self.service.recover(now_ms()));
        let epoch = Instant::now();
        // Never store old-policy future deadlines: new intervals apply to the
        // same last-start timestamp without resetting rate history.
        let mut last_send: BTreeMap<String, u64> = BTreeMap::new();
        let mut cursors: BTreeMap<String, String> = BTreeMap::new();
        let mut preparing = BTreeSet::new();
        let mut aborting = BTreeSet::new();
        let mut work = JoinSet::new();
        let mut abort_work: JoinSet<(
            String,
            String,
            Option<String>,
            Option<ServiceResult<BotAbortDeliveryResult>>,
        )> = JoinSet::new();
        let mut ticker = tokio::time::interval(self.config.tick);
        ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut expiry_ticker = tokio::time::interval(self.config.expiry_tick);
        expiry_ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut last_bot = String::new();
        let outcome = async {
        loop {
            if *shutdown.borrow() { break; }
            tokio::select! {
                _ = shutdown.changed() => { break; }
                _ = expiry_ticker.tick() => {
                    let expired = storage!(self.service.work_batch(DeliveryWorkBatch::Expired, now_ms(), "", 100));
                    for row in expired { storage!(self.transition(event(&row, Event::QueueExpired))); }
                }
                _ = ticker.tick() => {
                    let tick_started = Instant::now();
                    let rows = storage!(self.service.work_batch(DeliveryWorkBatch::Control, now_ms(), "", 32));
                    for row in &rows {
                        if row.state.status == Status::PendingContext && row.expire_at_ms.is_some_and(|t| t <= now_ms()) {
                            storage!(self.transition(event(row, Event::QueueExpired)));
                        } else if matches!(row.state.status, Status::Dispatching | Status::Running)
                            && row.run_deadline_at_ms.is_some_and(|t| t <= now_ms()) {
                            let mut command = event(row, Event::CancelRequested);
                            command.deadline_at_ms = Some(now_ms().saturating_add(self.config.cancel_timeout.as_millis() as i64));
                            if matches!(crate::queued_task::intent(row), Ok(Some(task))
                                if task.leg == crate::queued_task::TaskLeg::Dispatch) {
                                command.transport_context_json = Some(serde_json::json!({
                                    "cancel_reason": crate::task_failure::TASK_TIMEOUT_REASON,
                                    "task_timeout": true,
                                }));
                            }
                            storage!(self.transition(command.clone()));
                        } else if row.state.status == Status::Cancelling && !aborting.contains(&row.delivery_id) {
                            if row.cancel_deadline_at_ms.is_some_and(|t| t <= now_ms()) {
                                storage!(self.transition(event(row, Event::AbortUnconfirmed)));
                            } else if row.abort_request_id.is_none() && abort_work.len() < self.config.max_abort_tasks {
                                let mut cmd = match tokio::time::timeout(self.config.io_timeout, self.preparation.prepare_abort(row)).await {
                                    Ok(Ok(cmd)) => cmd,
                                    _ => { storage!(self.transition(event(row, Event::AbortUnconfirmed))); continue; }
                                };
                                let mut start = event(row, Event::StartAbort);
                                start.deadline_at_ms = Some(now_ms().saturating_add(self.config.cancel_timeout.as_millis() as i64));
                                let Some(started) = storage!(self.transition(start.clone())) else { continue; };
                                cmd.command_id = started.abort_request_id.clone().ok_or(ManagedDeliveryError::Conflict)?;
                                aborting.insert(row.delivery_id.clone());
                                let io = self.transport.clone();
                                let timeout = self.config.cancel_timeout;
                                let connection_id = started.transport_context_json.as_ref()
                                    .and_then(|v| v.get("connection_id")).and_then(|v| v.as_str()).map(str::to_owned);
                                let abort_request_id = cmd.command_id.clone();
                                // Provider aborts use a Bot/Session scope, so the wire run_id is None.
                                // Keep the validated run identity for checking the abort response.
                                let downstream_run_id = cmd.run_id.clone().or_else(|| started.transport_context_json.as_ref()
                                    .and_then(|context| context.get("downstream_run_id"))
                                    .and_then(|value| value.as_str()).map(str::to_owned))
                                    .or_else(|| started.run_id.clone());
                                abort_work.spawn(async move {
                                    let result = tokio::time::timeout(timeout, async {
                                        match connection_id {
                                            Some(id) => io.abort_on_connection(cmd, &id).await,
                                            None => io.abort(cmd).await,
                                        }
                                    }).await.ok();
                                    (started.delivery_id, abort_request_id, downstream_run_id, result)
                                });
                            }
                        }
                    }
                    let mut bots = storage!(self.service.queued_bots(&last_bot, 32));
                    if bots.is_empty() && !last_bot.is_empty() {
                        last_bot.clear();
                        // At most one wrap, sharing this tick's task/time budget.
                        bots = storage!(self.service.queued_bots("", 32));
                    }
                    let (policies, paused, _, _) = self.policies(&bots).await;
                    for bot in bots {
                        if work.len() >= self.config.max_tasks || tick_started.elapsed() >= Duration::from_millis(50) {
                            self.service.observe_operation("budget_exhausted", tick_started.elapsed().as_secs_f64(), work.len(), true); break;
                        }
                        last_bot = bot.clone();
                        let Some(policy) = policies.get(&bot) else { continue; };
                        let active = storage!(self.service.active_count(&bot)) as usize;
                        let after = cursors.get(&bot).map(String::as_str).unwrap_or("");
                        let mut entries = storage!(self.service.queued_heads(&bot, after, 8));
                        if entries.is_empty() && !after.is_empty() { entries = storage!(self.service.queued_heads(&bot, "", 8)); }
                        if let Some(last) = entries.last() { cursors.insert(bot.clone(), last.session_id.clone()); }
                        if entries.is_empty() { continue; }
                        let rate_ready = epoch.elapsed().as_millis() as u64 >= last_send.get(&bot).copied().unwrap_or(0).saturating_add(policy.min_send_interval_ms);
                        let transport_ready = !paused && active < policy.max_running && rate_ready;
                        let online = if transport_ready { self.bot_available(&bot).await } else { true };
                        // Storage retries can outlast a reconnect window. Judge this
                        // offline observation at its own timestamp, not after the lookup.
                        let checked_at = now_ms();
                        let selected = MessageDeliveryCore.select(DeliveryScheduleSnapshot {
                            entries: &entries, max_running: policy.max_running.saturating_sub(active).max(1), bot_online: online,
                            paused, now_ms: checked_at, monotonic_now_ms: epoch.elapsed().as_millis() as u64,
                            next_send_tick_ms: last_send.get(&bot).copied().unwrap_or(0).saturating_add(policy.min_send_interval_ms), after_session_id: None,
                            preparing_delivery_ids: &preparing,
                        })?;
                        if active >= policy.max_running {
                            storage!(self.service.update_wait_reasons(entries.iter().map(|d| (d.delivery_id.clone(), DeliveryWaitReason::BotCapacity)).collect(), now_ms()));
                            continue;
                        }
                        if selected.action.is_none()
                            && transport_ready
                            && !online
                            && epoch.elapsed() >= self.config.startup_recovery_grace
                        {
                            // One projection lookup for the page of at most eight heads.
                            let (offline, mut waiting): (Vec<_>, Vec<_>) = selected.waiting.into_iter()
                                .partition(|(_, reason)| *reason == DeliveryWaitReason::BotOffline);
                            let ids: Vec<_> = offline.into_iter().map(|(id, _)| id).collect();
                            let rows = storage!(self.service.lookup(DeliveryLookup::Ids(ids.clone())));
                            for row in rows {
                                if row.state.status != Status::Queued { continue; }
                                if waiting_for_creator(&row, checked_at) {
                                    if row.wait_reason != Some(DeliveryWaitReason::BotOffline) {
                                        waiting.push((row.delivery_id, DeliveryWaitReason::BotOffline));
                                    }
                                    continue;
                                }
                                tracing::warn!(
                                    delivery_id = %row.delivery_id,
                                    bot_id = %row.target_bot_id,
                                    startup_recovery_grace_ms = self.config.startup_recovery_grace.as_millis() as u64,
                                    "delivery target remained offline after startup recovery grace; marking failed"
                                );
                                storage!(self.transition(event(&row, Event::PreparationFailed)));
                            }
                            storage!(self.service.update_wait_reasons(waiting.clone(), now_ms()));
                            continue;
                        }
                        storage!(self.service.update_wait_reasons(selected.waiting.clone(), now_ms()));
                        match selected.action {
                            Some(DeliveryScheduleAction::Expire { delivery_id, .. }) => {
                                if let Some(row) = storage!(self.get(&delivery_id)) { storage!(self.transition(event(&row, Event::QueueExpired))); }
                            }
                            Some(DeliveryScheduleAction::Prepare { delivery_id, .. }) => {
                                let row = storage!(self.get(&delivery_id)).ok_or(ManagedDeliveryError::NotFound)?;
                                preparing.insert(delivery_id);
                                let preparation = self.preparation.clone();
                                let timeout = self.config.io_timeout;
                                work.spawn(async move {
                                    let result = tokio::time::timeout(timeout, preparation.prepare(&row)).await
                                        .unwrap_or_else(|_| Err(ServiceError::InternalError("delivery preparation timed out".into())));
                                    WorkResult::Prepared(row, result)
                                });
                            }
                            None => {}
                        }
                    }
                    self.service.observe_operation("tick", tick_started.elapsed().as_secs_f64(), work.len(), true);
                }
                Some(result) = work.join_next(), if !work.is_empty() => {
                    let result = result.map_err(|_| ManagedDeliveryError::Conflict)?;
                    match result {
                        WorkResult::Prepared(prepared_row, result) => {
                            preparing.remove(&prepared_row.delivery_id);
                            let checked_at = now_ms();
                            let Some(current) = storage!(self.get(&prepared_row.delivery_id)) else { continue; };
                            let row = &current;
                            if row.state.state_version != prepared_row.state.state_version || row.state.status != Status::Queued { continue; }
                            let mut prepared = match result {
                                Ok(prepared) => prepared,
                                Err(ServiceError::BotNotConnected(id))
                                    if id == row.target_bot_id && waiting_for_creator(row, checked_at) => continue,
                                Err(_) => { storage!(self.transition(event(row, Event::PreparationFailed))); continue; }
                            };
                            let bot = &row.target_bot_id;
                            let (policies, paused, retries, policy_version) = self.policies(&[bot.clone()]).await;
                            let Some(policy) = policies.get(bot) else { continue; };
                            if storage!(self.service.active_count(bot)) >= policy.max_running as u64 { continue; }
                            if storage!(self.service.lane_blocked(row)) { continue; }
                            let entries = schedule_rows(std::slice::from_ref(row), bot);
                            let excluded = entries.iter().filter(|e| e.delivery_id != row.delivery_id).map(|e| e.delivery_id.clone()).collect();
                            let rate_ready = epoch.elapsed().as_millis() as u64 >= last_send.get(bot).copied().unwrap_or(0).saturating_add(policy.min_send_interval_ms);
                            let transport_ready = !paused && rate_ready;
                            let online = if transport_ready { self.bot_available(bot).await } else { true };
                            let selected = MessageDeliveryCore.select(DeliveryScheduleSnapshot {
                                entries: &entries, max_running: policy.max_running, bot_online: online,
                                paused, now_ms: now_ms(), monotonic_now_ms: epoch.elapsed().as_millis() as u64,
                                next_send_tick_ms: last_send.get(bot).copied().unwrap_or(0).saturating_add(policy.min_send_interval_ms), after_session_id: None, preparing_delivery_ids: &excluded,
                            })?;
                            if matches!(selected.action, Some(DeliveryScheduleAction::Expire { .. })) {
                                storage!(self.transition(event(row, Event::QueueExpired)));
                                continue;
                            }
                            if selected.action.is_none()
                                && transport_ready
                                && !online
                                && epoch.elapsed() >= self.config.startup_recovery_grace
                                && !waiting_for_creator(row, now_ms())
                            {
                                tracing::warn!(
                                    delivery_id = %row.delivery_id,
                                    bot_id = %row.target_bot_id,
                                    startup_recovery_grace_ms = self.config.startup_recovery_grace.as_millis() as u64,
                                    "prepared delivery target disconnected after startup recovery grace; marking failed"
                                );
                                storage!(self.transition(event(row, Event::PreparationFailed)));
                                continue;
                            }
                            if !matches!(selected.action, Some(DeliveryScheduleAction::Prepare { ref delivery_id, .. }) if delivery_id == &row.delivery_id) { continue; }
                            if !tokio::time::timeout(self.config.io_timeout, self.preparation.still_valid(&prepared)).await.unwrap_or(false) { continue; }
                            if prepared.command.target_bot_id() != bot || prepared.command.run_id.as_str() != row.run_id.as_deref().unwrap_or("")
                                || prepared.transport_context_json.get("provider_route_headers").cloned().unwrap_or_else(|| serde_json::json!([]))
                                    != serde_json::json!(prepared.command.provider_bypass_headers) { return Err(ManagedDeliveryError::Conflict); }
                            let mut command = event(row, Event::StartSend);
                            if let Some(version) = policy_version { prepared.transport_context_json["policy_version"] = serde_json::json!(version); }
                            command.transport_context_json = Some(prepared.transport_context_json);
                            command.deadline_at_ms = Some(if row.flow_kind == bcs_domain::message_delivery::DeliveryFlowKind::DirectA2a {
                                row.semantic_projection_json.get("expires_at_ms").and_then(|v| v.as_i64()).ok_or(ManagedDeliveryError::Conflict)?
                            } else { now_ms().saturating_add(run_timeout_for(row, self.config.run_timeout).as_millis() as i64) });
                            let Some(started) = storage!(self.transition(command.clone())) else { continue; };
                            let request_id = started.request_id.clone().ok_or(ManagedDeliveryError::Conflict)?;
                            match &mut prepared.command.frame {
                                BcsFrame::Request(frame) if frame.method == "chat.send" => frame.id = request_id.clone(),
                                _ => return Err(ManagedDeliveryError::Conflict),
                            }
                            last_send.insert(bot.clone(), epoch.elapsed().as_millis() as u64);
                            cursors.insert(bot.clone(), row.session_id.clone());
                            // All subsequent failures are conservative possible sends.
                            // Registration failure is provably before transport I/O.
                            let registered = tokio::time::timeout(self.config.io_timeout, self.preparation.before_send(&started, &prepared.command)).await;
                            if !matches!(registered, Ok(Ok(()))) {
                                let Some(current) = storage!(self.get(&started.delivery_id)) else { continue; };
                                let retry = current.attempt_no <= retries;
                                let error = registered.ok().and_then(Result::err);
                                let mut failed = not_sent(&current, retry, error.as_ref());
                                failed.request_id = Some(request_id);
                                storage!(self.transition(failed.clone()));
                                continue;
                            }
                            let io = self.transport.clone();
                            let timeout = self.config.io_timeout;
                            let reconnect_until = if run_result::reconnecting(row) {
                                row.expire_at_ms
                            } else { None };
                            let connection_id = started.transport_context_json.as_ref()
                                .and_then(|v| v.get("connection_id")).and_then(|v| v.as_str()).map(str::to_owned);
                            work.spawn(async move {
                                // Registration and waiting for a writer can outlive
                                // the remaining reconnect window. Never start late.
                                let timeout = if let Some(end) = reconnect_until {
                                    let remaining = end.saturating_sub(now_ms());
                                    if remaining <= 0 {
                                        return WorkResult::Sent(started.delivery_id, request_id, Some(Err(
                                            ServiceError::DeliveryNotSent { code: "reconnect_expired", retryable: false }
                                        )));
                                    }
                                    timeout.min(Duration::from_millis(remaining as u64))
                                } else { timeout };
                                let result = tokio::time::timeout(timeout, async {
                                    match connection_id {
                                        Some(id) => io.deliver_on_connection(prepared.command, &id).await,
                                        None => io.deliver(prepared.command).await,
                                    }
                                }).await.ok();
                                WorkResult::Sent(started.delivery_id, request_id, result)
                            });
                        }
                        WorkResult::Sent(id, request_id, result) => {
                            if let Some(row) = storage!(self.get(&id)) {
                                // Submission is not ACK. A delivered=true result keeps
                                // dispatching until a trusted Bot event proves receipt.
                                {
                                    let mut command = match &result {
                                        Some(Ok(result)) if run_result::pinned(&row) && result.target_bot_id != row.target_bot_id => {
                                            event(&row, Event::TransportUnknown)
                                        }
                                        Some(Err(error @ ServiceError::DeliveryNotSent { code, retryable }))
                                        | Some(Ok(BotDeliveryResult {
                                            delivered: false,
                                            error: Some(error @ ServiceError::DeliveryNotSent { code, retryable }),
                                            ..
                                        })) => {
                                            tracing::warn!(delivery_id = %id, %request_id, code, retryable, "delivery failed before submission");
                                            let (_, _, retries, _) = self.policies(&[row.target_bot_id.clone()]).await;
                                            not_sent(&row, *retryable && row.attempt_no <= retries, Some(error))
                                        }
                                        Some(Ok(result)) if result.delivered => event(&row, Event::Submitted),
                                        Some(Ok(result)) => {
                                            tracing::warn!(
                                                delivery_id = %id,
                                                %request_id,
                                                error = ?result.error,
                                                "delivery explicitly rejected; marking terminal failed"
                                            );
                                            event(&row, Event::TransportRejected)
                                        }
                                        _ => {
                                            tracing::warn!(delivery_id = %id, %request_id, "delivery outcome unknown; no automatic resend");
                                            event(&row, Event::TransportUnknown)
                                        }
                                    };
                                    command.request_id = Some(request_id);
                                    storage!(self.transition(command.clone()));
                                }
                            }
                        }
                    }
                }
                Some(result) = abort_work.join_next(), if !abort_work.is_empty() => {
                    let (id, abort_request_id, downstream_run_id, result) = result.map_err(|_| ManagedDeliveryError::Conflict)?;
                    aborting.remove(&id);
                    if let Some(row) = storage!(self.get(&id)) {
                        if row.abort_request_id.as_ref() != Some(&abort_request_id) { continue; }
                        let acknowledged = matches!(result, Some(Ok(ref r)) if r.target_bot_id == row.target_bot_id
                            && downstream_run_id.as_ref().is_some_and(|id| r.aborted_run_ids.len() == 1 && r.aborted_run_ids.contains(id)));
                        storage!(self.transition(event(&row, if acknowledged { Event::Aborted } else { Event::AbortUnconfirmed })));
                    }
                }
            }
        }
        Ok::<(), ManagedDeliveryError>(())
        }.await;
        work.abort_all();
        abort_work.abort_all();
        while work.join_next().await.is_some() {}
        while abort_work.join_next().await.is_some() {}
        self.service.recover(now_ms()).await?;
        outcome
    }
}
