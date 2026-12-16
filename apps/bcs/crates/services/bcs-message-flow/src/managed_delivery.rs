//! One-process orchestration of durable state and causal context changes.
//! No network operation is issued while holding Bot mutation guards.
use crate::message_delivery::MessageDeliveryCore;
use async_trait::async_trait;
use bcs_domain::DeliveryType;
use bcs_domain::message_delivery::{MessageDeliveryStatus as Status, PersistedMessageDelivery};
use bcs_service_api::core::message_delivery::{
    DeliveryContextAction, DeliveryLifecycleEvent as Event, MessageDeliveryCoreService,
};
use bcs_service_api::port::repo::message_delivery::*;
use bcs_service_api::{
    AdmissionLifecycle, AdmissionPhase, DeliveryTransitionCommand, ManagedDeliveryError,
    ManagedMessageDeliveryService,
};
use std::collections::BTreeMap;
use std::sync::{Arc, Weak};
use tracing::Instrument;

/// Fail-safe queue TTL when an admission carries NO expiry of its own and
/// the live delivery policy configures NO `queue_ttl_ms` (the fresh-deploy
/// default). Before §15.98 the policy overwrite turned that combination into
/// a NULL expire — silent immortal queued rows for BOTH owner and caller
/// flows; the floor bounds the damage until someone configures a real TTL.
const QUEUE_TTL_FALLBACK_MS: i64 = 24 * 60 * 60 * 1000;

/// Warn about the config gap once per process, not per admission.
static QUEUE_TTL_FALLBACK_WARNED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

pub(crate) const BOT_TERMINAL_ERROR_CODE: &str = "bot_terminal_error";

/// Scheduler row isolation: a never-sent Queued row whose processing keeps
/// failing deterministically is settled by `PreparationFailed` carrying this
/// marker. The settle skips task-intent parsing and notice construction, the
/// very steps that may be the deterministic fault.
pub(crate) const SCHEDULER_QUARANTINED: &str = "scheduler_quarantined";

/// Session deletion cancels the Session's lane rows before the Session row is
/// removed. Their task notices would be enqueued into a Session that is about
/// to disappear, so the cancel carries this marker and builds no notice.
pub(crate) const SESSION_DELETING: &str = "session_deleting";

fn is_session_deleting(command: &DeliveryTransitionCommand) -> bool {
    command.event == Event::CancelRequested
        && command.transport_context_json.as_ref()
            .and_then(|v| v.get(SESSION_DELETING)).and_then(|v| v.as_bool()) == Some(true)
}

pub(crate) fn is_quarantine(command: &DeliveryTransitionCommand) -> bool {
    command.event == Event::PreparationFailed
        && command.transport_context_json.as_ref()
            .and_then(|v| v.get(SCHEDULER_QUARANTINED)).and_then(|v| v.as_bool()) == Some(true)
}

// Once persistence starts, cancellation of the caller must not release the Bot
// guard while an async DB driver is still committing. Return guards on success
// so the caller also retains its existing notification ordering.
async fn persist_with_guards<T: Send + 'static>(
    guards: Vec<tokio::sync::OwnedMutexGuard<()>>,
    work: impl Future<Output = Result<T, MessageDeliveryRepoError>> + Send + 'static,
) -> Result<(T, Vec<tokio::sync::OwnedMutexGuard<()>>), ManagedDeliveryError> {
    persist_retaining_guards(guards, work, None).await.map_err(|(error, _)| error.into())
}

/// Retention variant of [`persist_with_guards`] for admission cycles whose
/// Bot mutation guards must stay held across the bounded retries (§9.1 lane
/// ordering, review R1): the guards are handed back on BOTH outcomes so the
/// next attempt reuses the very same guards instead of re-acquiring, which
/// would open a window where a same-lane Send commits between a rolled-back
/// predecessor's attempts. The detached task keeps the commit-vs-rollback
/// property of [`persist_with_guards`]: a dropped caller never cancels a
/// driver mid-commit, and guards only release when the attempt settles.
/// When `phase` is supplied, the attempt's outcome is published from the
/// detached task (review R5) so a caller dropped mid-admission can still
/// distinguish a settled rollback (safe to release Run identities) from an
/// ambiguous or committed outcome (identities retained).
async fn persist_retaining_guards<T: Send + 'static>(
    guards: Vec<tokio::sync::OwnedMutexGuard<()>>,
    work: impl Future<Output = Result<T, MessageDeliveryRepoError>> + Send + 'static,
    phase: Option<Arc<AdmissionPhase>>,
) -> Result<(T, Vec<tokio::sync::OwnedMutexGuard<()>>), (MessageDeliveryRepoError, Vec<tokio::sync::OwnedMutexGuard<()>>)> {
    if let Some(phase) = &phase {
        phase.store(AdmissionLifecycle::WriteInFlight);
    }
    let joined = tokio::spawn(async move {
        let result = work.await;
        if let Some(phase) = &phase {
            let settled = match &result {
                Ok(_) => AdmissionLifecycle::Committed,
                Err(MessageDeliveryRepoError::Storage(_)) => AdmissionLifecycle::Ambiguous,
                Err(_) => AdmissionLifecycle::DefinitelyRolledBack,
            };
            phase.store(settled);
        }
        (result, guards)
    }.in_current_span()).await;
    match joined {
        Ok((result, guards)) => match result {
            Ok(value) => Ok((value, guards)),
            Err(error) => Err((error, guards)),
        },
        Err(join_error) => {
            // The detached task is gone; its guards were dropped inside it.
            let error = if join_error.is_panic() {
                // A panic repeats on every attempt; never classify it as retryable.
                MessageDeliveryRepoError::Invalid("delivery persistence task panicked".into())
            } else {
                MessageDeliveryRepoError::Storage(format!("delivery persistence task: {join_error}"))
            };
            Err((error, Vec::new()))
        }
    }
}

/// One live lock per Bot. The directory mutex is never held across lock waits
/// or repository I/O. Weak entries are swept in batches to bound idle metadata.
#[derive(Default)]
struct BotMutationLocks {
    directory: tokio::sync::Mutex<(BTreeMap<String, Weak<tokio::sync::Mutex<()>>>, usize)>,
}

#[cfg(test)]
#[path = "managed_delivery_lock_tests.rs"]
mod lock_tests;
impl BotMutationLocks {
    async fn acquire(&self, bots: impl IntoIterator<Item = String>) -> Vec<tokio::sync::OwnedMutexGuard<()>> {
        let bots: std::collections::BTreeSet<_> = bots.into_iter().collect();
        let locks = {
            let mut directory = self.directory.lock().await;
            directory.1 += 1;
            if directory.1 >= 128 {
                directory.0.retain(|_, lock| lock.strong_count() > 0);
                directory.1 = 0;
            }
            bots.into_iter().map(|bot| {
                let lock = directory.0.get(&bot).and_then(Weak::upgrade)
                    .unwrap_or_else(|| Arc::new(tokio::sync::Mutex::new(())));
                directory.0.insert(bot, Arc::downgrade(&lock));
                lock
            }).collect::<Vec<_>>()
        };
        let mut guards = Vec::with_capacity(locks.len());
        // Global lexical ordering prevents A→B and B→A reply deadlocks.
        for lock in locks { guards.push(lock.lock_owned().await); }
        guards
    }
}

pub struct ManagedMessageDelivery {
    repo: Arc<dyn MessageDeliveryRepoPort>,
    mutations: BotMutationLocks,
    admission_available: std::sync::atomic::AtomicBool,
    changes: tokio::sync::broadcast::Sender<Vec<PersistedMessageDelivery>>,
    admission_slots: tokio::sync::Semaphore,
    retry_backoff_ms: i64,
    policy: Option<Arc<crate::delivery_policy::LiveDeliveryPolicy>>,
    instrumentation: Option<Arc<dyn bcs_service_api::application::message_delivery::DeliveryInstrumentation>>,
    output_cleanup: std::sync::OnceLock<Weak<crate::BcsMessageFlow>>,
}

impl ManagedMessageDelivery {
    pub fn new(repo: Arc<dyn MessageDeliveryRepoPort>) -> Self {
        Self {
            repo,
            mutations: Default::default(),
            admission_available: std::sync::atomic::AtomicBool::new(true),
            changes: tokio::sync::broadcast::channel(256).0,
            admission_slots: tokio::sync::Semaphore::new(64),
            retry_backoff_ms: 1000,
            policy: None,
            instrumentation: None,
            output_cleanup: std::sync::OnceLock::new(),
        }
    }

    pub fn with_retry_backoff(mut self, backoff_ms: i64) -> Self {
        assert!(backoff_ms > 0);
        self.retry_backoff_ms = backoff_ms;
        self
    }
    pub fn with_policy(mut self, policy: Arc<crate::delivery_policy::LiveDeliveryPolicy>) -> Self {
        self.policy = Some(policy);
        self
    }
    pub fn with_instrumentation(mut self, hook: Arc<dyn bcs_service_api::application::message_delivery::DeliveryInstrumentation>) -> Self {
        self.instrumentation = Some(hook); self
    }

    /// Composition-bound local lifecycle cleanup, independent of the lossy
    /// status notification channel. The weak reference avoids a service cycle.
    pub fn bind_output_cleanup(&self, flow: Weak<crate::BcsMessageFlow>) -> bcs_service_api::ServiceResult<()> {
        self.output_cleanup.set(flow).map_err(|_| bcs_service_api::ServiceError::InternalError(
            "delivery output cleanup already bound".into()))
    }

    pub fn set_admission_available(&self, available: bool) {
        self.admission_available
            .store(available, std::sync::atomic::Ordering::SeqCst);
    }

    /// Best-effort, post-commit notifications. Subscription does not replay
    /// recovery history and a slow consumer cannot block the transaction.
    pub fn subscribe(&self) -> tokio::sync::broadcast::Receiver<Vec<PersistedMessageDelivery>> {
        self.changes.subscribe()
    }

    async fn apply(
        &self,
        mut command: DeliveryTransitionCommand,
    ) -> Result<PersistedMessageDelivery, ManagedDeliveryError> {
        // Only discover immutable ownership before locking. State is reloaded
        // and validated below after all source/reply-target locks are held.
        let quarantine = is_quarantine(&command);
        let suppress_notice = quarantine || is_session_deleting(&command);
        let initial = self.repo.get_delivery(&command.delivery_id).await?.ok_or(ManagedDeliveryError::NotFound)?;
        let owner = initial.target_bot_id.clone();
        let mut bots = vec![owner.clone()];
        if let Some(reply) = &command.reply { bots.extend(reply.targets.iter().map(|t| t.target_bot_id.clone())); }
        if command.reply.is_none() && !suppress_notice && matches!(command.event, Event::Failed | Event::Aborted | Event::AbortUnconfirmed | Event::CancelRequested
            | Event::PreparationFailed | Event::TransportRejected | Event::ResolveStopped | Event::ResolveNotSent
            | Event::DefinitelyNotSent { .. } | Event::TransportUnknown | Event::Recover) {
            if let Some(task) = crate::queued_task::intent(&initial).map_err(|e| MessageDeliveryRepoError::Invalid(format!("task intent: {e}")))? {
                if task.leg == crate::queued_task::TaskLeg::Dispatch { bots.push(task.manager); }
            }
        }
        let waiting = crate::reply_timing::Timer::new("delivery.mutation_lock_wait");
        let _guards = self.mutations.acquire(bots).await;
        drop(waiting);
        let _held = crate::reply_timing::Timer::new("delivery.mutation_lock_held");
        let policy = match &self.policy { Some(live) => Some(live.snapshot.read().await), None => None };
        if command.event == Event::StartSend {
            if let Some(policy) = &policy {
                let version = command.transport_context_json.as_mut().and_then(|v| v.as_object_mut()).and_then(|v| v.remove("policy_version")).and_then(|v| v.as_u64());
                if version != Some(policy.version) || policy.policy.pause_dispatch { return Err(ManagedDeliveryError::Conflict); }
            }
        }
        if let (Some(policy), Some(reply)) = (&policy, command.reply.as_mut()) {
            for target in &mut reply.targets { target.max_queued = policy.policy.bot(&target.target_bot_id).max_queued; }
            reply.expire_at_ms = policy.policy.queue_ttl_ms.map(|ttl| reply.now_ms.saturating_add(ttl as i64));
        }
        let primary = self.repo.get_delivery(&command.delivery_id).await?.ok_or(ManagedDeliveryError::NotFound)?;
        if primary.target_bot_id != owner { return Err(ManagedDeliveryError::Conflict); }
        let mut rows = vec![primary.clone()];
        if primary.state.kind == DeliveryType::Send && matches!(command.event, Event::CancelRequested | Event::Completed | Event::Failed | Event::TransportRejected | Event::Aborted | Event::PreparationFailed | Event::QueueExpired | Event::DefinitelyNotSent { .. } | Event::ResolveNotSent | Event::ResolveStopped) {
            rows.extend(self.repo.lookup(DeliveryLookup::Bound(primary.delivery_id.clone())).await?);
            if !primary.state.may_have_been_sent || matches!(command.event, Event::DefinitelyNotSent { .. } | Event::ResolveNotSent) {
                rows.extend(self.repo.lookup(DeliveryLookup::Successor { bot: primary.target_bot_id.clone(), session: primary.session_id.clone(), after_seq: primary.source_session_seq, exclude: primary.delivery_id.clone(), now_ms: command.now_ms }).await?);
            }
        }
        if primary.state.kind == DeliveryType::Inject && primary.state.status == Status::Bound {
            if let Some(id) = &primary.bound_to_delivery_id {
                if !rows.iter().any(|d| &d.delivery_id == id) {
                    if let Some(carrier) = self.repo.get_delivery(id).await? { rows.push(carrier); }
                }
            }
        }
        if command.event == Event::StartSend {
            if primary.expire_at_ms.is_some_and(|t| t <= command.now_ms) || primary.available_at_ms > command.now_ms || self.repo.lane_blocked(&primary).await? { return Err(ManagedDeliveryError::Conflict); }
            if let Some(policy) = &policy { if self.repo.active_count(&primary.target_bot_id).await? >= u64::from(policy.policy.bot(&primary.target_bot_id).max_running) { return Err(ManagedDeliveryError::Conflict); } }
            if let Some(value) = command.transport_context_json.as_ref().and_then(|v| v.get("context_selection")) {
                let selection: bcs_domain::message_delivery::DeliveryContextSelection = serde_json::from_value(value.clone()).map_err(|_| ManagedDeliveryError::Conflict)?;
                let contexts = self.repo.bounded_contexts(&primary.delivery_id, selection.max_messages as usize + 1).await?;
                let required = |d: &PersistedMessageDelivery| d.semantic_projection_json.get("required_context").and_then(|v| v.as_bool()) == Some(true);
                let selected_rows: Vec<_> = contexts.rows.iter().filter(|d| selection.selected.iter().any(|s| s.delivery_id == d.delivery_id)).collect();
                if selection.version != 1 || !(1..=1024).contains(&selection.max_messages) || !(512..=16_777_216).contains(&selection.max_bytes)
                    || selection.bound_count != contexts.total || selected_rows.iter().filter(|d| !required(d)).count() > selection.max_messages as usize
                    || selection.selected.len() != selected_rows.len() || selection.history_bytes > selection.max_bytes
                    || selection.selected.iter().zip(&selected_rows).any(|(s,d)| d.delivery_id != s.delivery_id || d.state.state_version != s.state_version || (required(d) && s.body_start != 0))
                    || contexts.rows.iter().filter(|d| required(d)).any(|d| !selection.selected.iter().any(|s| s.delivery_id == d.delivery_id))
                    || selection.selected.iter().skip(1).any(|s| s.body_start != 0)
                    || (selection.selected.len() > 1 && selection.selected[0].body_start != 0)
                { return Err(ManagedDeliveryError::Conflict); }
                if primary.context_selection_json.as_ref().is_some_and(|old| old != value) { return Err(ManagedDeliveryError::Conflict); }
                if primary.context_selection_json.is_none() {
                    if let Some(policy) = &policy { if selection.max_messages != policy.policy.max_context_messages || selection.max_bytes != policy.policy.max_context_bytes { return Err(ManagedDeliveryError::Conflict); } }
                }
            }
        }
        if rows.iter().any(|row| row.target_bot_id != owner) { return Err(ManagedDeliveryError::Conflict); }
        let original = rows
            .iter()
            .find(|d| d.delivery_id == command.delivery_id)
            .ok_or(ManagedDeliveryError::NotFound)?;
        if command.reply.is_some()
            && !matches!(
                command.event,
                Event::Completed | Event::Failed | Event::Aborted | Event::AbortUnconfirmed
            )
        {
            return Err(ManagedDeliveryError::Conflict);
        }
        if matches!(command.event, Event::DefinitelyNotSent { .. }) && command.request_id.is_none()
        {
            return Err(ManagedDeliveryError::Conflict);
        }
        if command
            .request_id
            .as_ref()
            .is_some_and(|id| original.request_id.as_ref() != Some(id))
        {
            return Err(ManagedDeliveryError::Conflict);
        }
        if command.event == Event::RunDeadlineAdjusted {
            if command.deadline_at_ms.is_none_or(|deadline| deadline <= command.now_ms)
                || original.run_deadline_at_ms.is_none_or(|deadline| deadline <= command.now_ms)
                || command.request_id.is_none() || command.reply.is_some()
                || command.transport_context_json.is_some() {
                return Err(ManagedDeliveryError::Conflict);
            }
            if original.run_deadline_at_ms == command.deadline_at_ms {
                // Only live execution states may take the idempotent shortcut.
                if !matches!(original.state.status, Status::Dispatching | Status::Running) {
                    return Err(ManagedDeliveryError::Conflict);
                }
                MessageDeliveryCore.transition(original.state, command.expected_state_version, command.event)?;
                return Ok(original.clone());
            }
        }
        let mut event = command.event;
        let manual = matches!(event, Event::ResolveNotSent | Event::ResolveStopped);
        if manual && (!matches!(original.state.status, Status::Unknown | Status::CancelUnknown)
            || command.actor_id.as_ref().is_none_or(|id| id.trim().is_empty())
            || command.transport_context_json.as_ref().and_then(|v| v.get("reason")).and_then(|v| v.as_str())
                .is_none_or(|reason| reason.trim().is_empty() || reason.len() > 1024)) {
            return Err(ManagedDeliveryError::Conflict);
        }
        if matches!(event, Event::DefinitelyNotSent { retry: true }) {
            if let Some(policy) = &policy {
                event = Event::DefinitelyNotSent { retry: original.attempt_no <= policy.policy.safe_retry.as_ref().map_or(0, |retry| retry.max_retries) };
            }
        }
        // Spec §6.8 execution-ready barrier (review-V P1-3): a barrier-parked
        // Dispatching row is NOT restart uncertainty — its protected send was
        // refused BEFORE acceptance (retryable HISTORY_NOT_READY), so the
        // startup recovery sweep must leave it parked with its committed
        // digest/attempt for the same-dispatch redrive. The run-deadline
        // control remains its convergence bound.
        if event == Event::Recover
            && original.state.status == Status::Dispatching
            && original.wait_reason
                == Some(bcs_domain::message_delivery::DeliveryWaitReason::HistoryBarrier)
        {
            return Ok(original.clone());
        }
        let mut changed = BTreeMap::new();
        if event == Event::CancelRequested
            && original.state.kind == DeliveryType::Inject
            && original.state.status == Status::Bound
        {
            let carrier = rows
                .iter()
                .find(|d| Some(&d.delivery_id) == original.bound_to_delivery_id.as_ref())
                .ok_or(ManagedDeliveryError::Conflict)?;
            if carrier.state.status != Status::Queued || carrier.state.may_have_been_sent || carrier.context_selection_json.is_some() {
                return Err(ManagedDeliveryError::Conflict);
            }
            changed.insert(carrier.delivery_id.clone(), carrier.clone());
            event = Event::WithdrawBoundContext;
        }
        let outcome = MessageDeliveryCore.transition(
            original.state,
            command.expected_state_version,
            event,
        )?;
        let start_abort = matches!(event, Event::StartAbort | Event::ScopeAbortRequested)
            && outcome.request_abort;
        let submitted = event == Event::Submitted
            && matches!(
                original.state.status,
                Status::Dispatching
                    | Status::Running
                    | Status::Unknown
                    | Status::Cancelling
                    | Status::CancelUnknown
            )
            && original.submitted_at_ms.is_none();
        if !outcome.changed && !start_abort && !submitted {
            if let Some(flow) = self.output_cleanup.get().and_then(Weak::upgrade) {
                flow.release_unsent_output(original).await;
            }
            return Ok(original.clone());
        }
        // Protected result park carried to the post-commit publish below:
        // (parked identity, result message id, Manager target).
        let mut pending_result_park: Option<(crate::queued_task_terminal::ResultLegIdentity, String, String)> = None;
        if command.reply.is_none() && outcome.changed && !suppress_notice {
            // Protected result routing (caller-enabled Manager): the §15.4
            // gate refuses ordinary content dispatch, so the failure notice
            // must carry its own protected material and park the session
            // identity BEFORE the queue commit — the same decision and the
            // same park queued_task_terminal::commit performs for worker
            // terminal callbacks. Parked material is published against the
            // committed rows after the transaction lands below.
            let mut protected_text: Option<String> = None;
            if let Some(flow) = self.output_cleanup.get().and_then(Weak::upgrade) {
                let task = crate::queued_task::intent(original).ok().flatten()
                    .filter(|task| task.leg == crate::queued_task::TaskLeg::Dispatch);
                let failure = crate::task_failure::failure_reason(original, outcome.state,
                    command.actor_id.as_deref(), command.transport_context_json.as_ref());
                if let (Some(task), Some((cancelled, reason))) = (task, failure) {
                    let text = crate::task_failure::failure_body(cancelled, &reason, false);
                    let park = crate::queued_task_terminal::protect_result_leg(
                        &flow, &task, &original.session_id, &original.group_id, &text, command.now_ms,
                    ).await.map_err(|e| MessageDeliveryRepoError::Storage(e.to_string()))?;
                    if let Some(park) = park {
                        pending_result_park = Some((park,
                            crate::queued_task_terminal::result_message_id(&task.task_id), task.manager.clone()));
                        protected_text = Some(text);
                    }
                }
            }
            command.reply = match crate::task_failure::fallback(original, outcome.state, command.now_ms,
                command.actor_id.as_deref(), command.transport_context_json.as_ref(), protected_text.as_deref()) {
                Ok(reply) => reply,
                Err(error) => {
                    if let Some((parked, ..)) = pending_result_park.take() {
                        if let Some(flow) = self.output_cleanup.get().and_then(Weak::upgrade) {
                            crate::queued_task_terminal::release_result_leg_identity(&flow, Some(&parked)).await;
                        }
                    }
                    return Err(ManagedDeliveryError::Repository(MessageDeliveryRepoError::Invalid(format!("task notice: {error}"))));
                },
            };
            if let (Some(policy), Some(reply)) = (&policy, command.reply.as_mut()) {
                for target in &mut reply.targets { target.max_queued = policy.policy.bot(&target.target_bot_id).max_queued; }
                reply.expire_at_ms = policy.policy.queue_ttl_ms.map(|ttl| reply.now_ms.saturating_add(ttl as i64));
            }
            if command.reply.is_none() {
                // No notice was built (not a task leg / already notified):
                // the reservation never meets a marked row.
                if let Some((parked, ..)) = pending_result_park.take() {
                    if let Some(flow) = self.output_cleanup.get().and_then(Weak::upgrade) {
                        crate::queued_task_terminal::release_result_leg_identity(&flow, Some(&parked)).await;
                    }
                }
            }
        }
        if start_abort
            && original.abort_request_id.is_some()
            && !(event == Event::ScopeAbortRequested
                && original.state.status == Status::CancelUnknown)
        {
            if let Some((parked, ..)) = pending_result_park.take() {
                if let Some(flow) = self.output_cleanup.get().and_then(Weak::upgrade) {
                    crate::queued_task_terminal::release_result_leg_identity(&flow, Some(&parked)).await;
                }
            }
            return Err(ManagedDeliveryError::Conflict);
        }
        let mut primary = original.clone();
        primary.state = outcome.state;
        if primary.state.status != original.state.status
            && matches!(primary.state.status, Status::Unknown | Status::CancelUnknown)
            // Caller rows never re-arm the queue TTL: uncertainty resolves
            // only on stop/terminal evidence, never on TTL expiry.
            && primary.semantic_projection_json.get("caller_required").is_none()
        {
            primary.expire_at_ms = policy
                .as_ref()
                .and_then(|snapshot| snapshot.policy.queue_ttl_ms)
                .map(|ttl| command.now_ms.saturating_add(ttl as i64));
        }
        if event == Event::QueueExpired
            && matches!(original.state.status, Status::Unknown | Status::CancelUnknown)
        {
            primary.last_error_code = Some("unknown_ttl_expired".into());
        }
        if event == Event::AbortUnconfirmed && command.transport_context_json.as_ref().and_then(|v| v.get("task_cancel_rejected")).and_then(|v| v.as_bool()) == Some(true) {
            primary.last_error_code = Some("task_cancel_rejected".into());
        }
        if event == Event::Failed {
            primary.last_error_code = Some(BOT_TERMINAL_ERROR_CODE.into());
        }
        if quarantine {
            primary.last_error_code = Some(SCHEDULER_QUARANTINED.into());
        }
        if let Some(reply) = &command.reply {
            let marker = if reply.message_id.starts_with("task-unknown:") { Some("task_uncertainty_notified") }
                else if reply.message_id.starts_with("task-timeout-unknown:") { Some("task_timeout_notified") } else { None };
            if let Some(marker) = marker {
                primary.transport_context_json.get_or_insert_with(|| serde_json::json!({}))[marker] = serde_json::json!(true);
            }
        }
        if manual {
            let metadata = primary.transport_context_json.get_or_insert_with(|| serde_json::json!({}));
            let metadata = metadata.as_object_mut().ok_or(ManagedDeliveryError::Conflict)?;
            let resolution = if event == Event::ResolveNotSent { "confirmed_not_sent" } else { "confirmed_stopped" };
            metadata.insert("manual_resolution".into(), serde_json::json!({
                "resolution": resolution,
                "actor_id": command.actor_id,
                "reason": command.transport_context_json.as_ref().and_then(|v| v.get("reason")),
                "resolved_at_ms": command.now_ms,
                "previous_state_version": original.state.state_version,
            }));
            primary.last_error_code = Some(format!("manually_{resolution}"));
        }
        if event == (Event::DefinitelyNotSent { retry: true })
            && primary.state.status == Status::Queued
        {
            let backoff = policy.as_ref().map_or(self.retry_backoff_ms, |p| p.policy.safe_retry.as_ref().map_or(1000, |r| r.backoff_ms as i64));
            primary.available_at_ms = command.now_ms.saturating_add(backoff);
            primary.wait_reason =
                Some(bcs_domain::message_delivery::DeliveryWaitReason::RetryBackoff);
            primary.transport_context_json = None;
            primary.run_deadline_at_ms = None;
        }
        if submitted {
            primary.submitted_at_ms = Some(command.now_ms);
        }
        if start_abort {
            primary.abort_request_id = Some(uuid::Uuid::new_v4().to_string());
            primary.abort_started_at_ms = Some(command.now_ms);
            primary.cancel_deadline_at_ms = command.deadline_at_ms;
        }
        // Queue expiry is never a stop substitute for a maybe-sent caller
        // dispatch: the batch loop converts TTL lapse into a cancel intent
        // and any other caller of this CAS must not bypass the arbitration
        // (spec 队列 TTL 与执行期限). A queued caller row that never started
        // may still expire normally.
        if matches!(command.event, Event::QueueExpired)
            && primary.semantic_projection_json.get("caller_required").is_some()
            && primary.state.may_have_been_sent
        {
            return Err(ManagedDeliveryError::Conflict);
        }
        let cancel_reason = command.transport_context_json.as_ref().and_then(|v| v.get("cancel_reason")).and_then(|v| v.as_str()).map(str::to_owned);
        let task_timeout = command.transport_context_json.as_ref().and_then(|v| v.get("task_timeout")).and_then(|v| v.as_bool()) == Some(true);
        if event == Event::StartSend {
            primary.wait_reason = None;
            if primary.run_id.is_none() || primary.idempotency_key.is_none() {
                return Err(ManagedDeliveryError::Conflict);
            }
            primary.attempt_no = primary
                .attempt_no
                .checked_add(1)
                .ok_or(ManagedDeliveryError::Conflict)?;
            primary.request_id = Some(uuid::Uuid::new_v4().to_string());
            primary.send_started_at_ms = Some(command.now_ms);
            if let Some(selection) = command.transport_context_json.as_mut().and_then(|v| v.as_object_mut()).and_then(|v| v.remove("context_selection")) {
                primary.context_selection_json = Some(selection);
            }
            primary.transport_context_json = command.transport_context_json;
            primary.run_deadline_at_ms = command.deadline_at_ms;
            // Caller rows clear the queue TTL in the same CAS once the
            // attempt authorizes: from here on the row keeps only the run
            // deadline, and an uncertain attempt must not expire into a
            // "stopped" lane release (spec 队列 TTL 与执行期限).
            if primary.semantic_projection_json.get("caller_required").is_some() {
                primary.expire_at_ms = None;
            }
        }
        if event == Event::RunDeadlineAdjusted {
            primary.run_deadline_at_ms = command.deadline_at_ms;
        }
        if event == Event::Accepted {
            primary.accepted_at_ms = Some(command.now_ms);
        }
        if event == Event::CommitCallerDispatch {
            // Typed caller dispatch commit (§7.5.1/wire contract): merge the
            // canonical digest/deadline/revision into the caller row's semantic
            // projection. Never stamps submitted/accepted; never carries body,
            // identity or binding material.
            let Some(commit) = command.caller_dispatch_commit.clone() else {
                return Err(ManagedDeliveryError::Conflict);
            };
            if commit.request_digest.len() != 71 || commit.not_after_ms <= command.now_ms {
                return Err(ManagedDeliveryError::Conflict);
            }
            let deadline_ok = primary
                .run_deadline_at_ms
                .map(|run_deadline| commit.not_after_ms <= run_deadline)
                .unwrap_or(true);
            if !deadline_ok {
                return Err(ManagedDeliveryError::Conflict);
            }
            if primary.semantic_projection_json.is_null() {
                primary.semantic_projection_json = serde_json::json!({});
            }
            let object = match primary.semantic_projection_json.as_object_mut() {
                Some(object) => object,
                None => return Err(ManagedDeliveryError::Conflict),
            };
            // Idempotent at the same state version: identical payload = no
            // conflict; a different payload at the same version conflicts.
            if let Some(existing) = object.get("caller_dispatch") {
                let identical = existing.get("version").and_then(|v| v.as_i64()) == Some(1)
                    && existing.get("caller_request_digest").and_then(|v| v.as_str()) == Some(commit.request_digest.as_str())
                    && existing.get("caller_not_after_ms").and_then(|v| v.as_i64()) == Some(commit.not_after_ms)
                    && existing.get("caller_control_revision").and_then(|v| v.as_u64()) == Some(commit.control_revision);
                if !identical {
                    return Err(ManagedDeliveryError::Conflict);
                }
            } else {
                object.insert(
                    "caller_dispatch".to_string(),
                    serde_json::json!({
                        "version": 1i64,
                        "caller_request_digest": commit.request_digest,
                        "caller_not_after_ms": commit.not_after_ms,
                        "caller_control_revision": commit.control_revision,
                    }),
                );
            }
        }
        if command.caller_terminal.is_some() {
            // Typed Provider terminal observation (spec "终态仲裁"): the
            // outcome/event_seq/control_revision evidence becomes durable in
            // the SAME CAS as the ordinary terminal transition. An already
            // committed terminal is immutable — only the method-level
            // duplicate pre-check may pass; in-place mutation refuses.
            // Never a result body, identity or credential.
            let Some(terminal) = command.caller_terminal.clone() else {
                return Err(ManagedDeliveryError::Conflict);
            };
            if primary.semantic_projection_json.is_null() {
                primary.semantic_projection_json = serde_json::json!({});
            }
            let object = match primary.semantic_projection_json.as_object_mut() {
                Some(object) => object,
                None => return Err(ManagedDeliveryError::Conflict),
            };
            if object.get("caller_terminal").is_some() {
                return Err(ManagedDeliveryError::Conflict);
            }
            object.insert(
                "caller_terminal".to_string(),
                serde_json::json!({
                    "version": 1i64,
                    "outcome": terminal.outcome.as_str(),
                    "event_seq": terminal.event_seq,
                    "caller_control_revision": terminal.control_revision,
                }),
            );
        }
        if event == Event::CancelCallerDispatch {
            // Typed caller cancel intent (spec §"取消意图与回执"): the stable
            // cancel_request_id / frozen revision / reason / original not_after
            // become durable in the SAME CAS that moves the row to Cancelling.
            // A committed intent is never overwritten here — replay is
            // pre-checked by `cancel_caller_dispatch`; the apply arm refuses
            // any in-place mutation of an existing intent. Never identity
            // material; the lane stays held until fenced/stopped evidence.
            let Some(cancel) = command.caller_cancel.clone() else {
                return Err(ManagedDeliveryError::Conflict);
            };
            if cancel.cancel_request_id.trim().is_empty() {
                return Err(ManagedDeliveryError::Conflict);
            }
            if primary.semantic_projection_json.is_null() {
                primary.semantic_projection_json = serde_json::json!({});
            }
            let object = match primary.semantic_projection_json.as_object_mut() {
                Some(object) => object,
                None => return Err(ManagedDeliveryError::Conflict),
            };
            if object.get("caller_cancel").is_some() {
                return Err(ManagedDeliveryError::Conflict);
            }
            object.insert(
                "caller_cancel".to_string(),
                serde_json::json!({
                    "version": 1i64,
                    "cancel_request_id": cancel.cancel_request_id,
                    "caller_control_revision": cancel.control_revision,
                    "reason": cancel.reason.as_str(),
                    "not_after_ms": cancel.not_after_ms,
                    "cancel_state": "requested",
                }),
            );
            primary.cancel_requested_at_ms = Some(command.now_ms);
            primary.cancel_deadline_at_ms = Some(cancel.not_after_ms);
        }
        if matches!(
            event,
            Event::CancelRequested | Event::WithdrawBoundContext | Event::ScopeAbortRequested
        ) {
            primary.cancel_reason = cancel_reason.clone().or(primary.cancel_reason);
            if let Some(reason) = cancel_reason {
                primary.transport_context_json.get_or_insert_with(|| serde_json::json!({}))["cancel_reason"] = serde_json::json!(reason);
            }
            if task_timeout {
                primary.transport_context_json.get_or_insert_with(|| serde_json::json!({}))["task_timeout"] = serde_json::json!(true);
            }
            primary.cancel_requested_at_ms = Some(command.now_ms);
            primary.cancel_requested_by = command.actor_id;
            primary.cancel_deadline_at_ms = command.deadline_at_ms;
        }
        if matches!(
            primary.state.status,
            Status::Completed | Status::Failed | Status::Cancelled | Status::Expired
        ) {
            primary.terminal_at_ms = Some(command.now_ms);
        }
        if event == Event::WithdrawBoundContext {
            primary.bound_to_delivery_id = None;
        }
        changed.insert(primary.delivery_id.clone(), primary.clone());
        if original.state.kind == DeliveryType::Send
            && outcome.context_action != DeliveryContextAction::Keep
        {
            let consumed_selection: Option<bcs_domain::message_delivery::DeliveryContextSelection> = if outcome.context_action == DeliveryContextAction::Consume {
                original.context_selection_json.clone().map(serde_json::from_value).transpose().map_err(|_| ManagedDeliveryError::Conflict)?
            } else { None };
            for context in rows.iter().filter(|d| {
                d.state.kind == DeliveryType::Inject
                    && d.state.status == Status::Bound
                    && d.bound_to_delivery_id.as_deref() == Some(original.delivery_id.as_str())
            }) {
                let mut next = context.clone();
                match outcome.context_action {
                    DeliveryContextAction::Consume => {
                        if consumed_selection.as_ref().is_some_and(|s| !s.selected.iter().any(|s| s.delivery_id == next.delivery_id)) {
                            if next.semantic_projection_json.get("required_context").and_then(|v| v.as_bool()) == Some(true) { return Err(ManagedDeliveryError::Conflict); }
                            next.state.status = Status::DiscardedContext;
                            next.last_error_code = Some("context_limit".into());
                        } else { next.state.status = Status::Consumed; }
                        next.terminal_at_ms = Some(command.now_ms);
                    }
                    DeliveryContextAction::Release => {
                        next.bound_to_delivery_id = None;
                        next.state.status =
                            if next.expire_at_ms.is_some_and(|t| t <= command.now_ms) {
                                Status::Expired
                            } else {
                                Status::PendingContext
                            };
                        if next.state.status == Status::PendingContext {
                            if let Some(carrier) = rows
                                .iter()
                                .filter(|d| {
                                    d.delivery_id != original.delivery_id
                                        && d.target_bot_id == context.target_bot_id
                                        && d.session_id == context.session_id
                                        && d.state.kind == DeliveryType::Send
                                        && d.state.status == Status::Queued
                                        && !d.state.may_have_been_sent
                                        && d.source_session_seq > context.source_session_seq
                                        && d.expire_at_ms.is_none_or(|t| t > command.now_ms)
                                })
                                .min_by_key(|d| d.source_session_seq)
                            {
                                next.state.status = Status::Bound;
                                next.bound_to_delivery_id = Some(carrier.delivery_id.clone());
                                // Invalidate a prepared payload once, even if several
                                // contexts are rebound to the same queued successor.
                                changed
                                    .entry(carrier.delivery_id.clone())
                                    .or_insert_with(|| carrier.clone());
                            }
                        }
                    }
                    DeliveryContextAction::Keep => {}
                }
                changed.insert(next.delivery_id.clone(), next);
            }
        }
        let mut updates = Vec::new();
        for (id, mut next) in changed {
            let old = rows
                .iter()
                .find(|d| d.delivery_id == id)
                .ok_or(ManagedDeliveryError::NotFound)?;
            next.state.state_version = old
                .state
                .state_version
                .checked_add(1)
                .ok_or(ManagedDeliveryError::Conflict)?;
            next.updated_at_ms = command.now_ms;
            // Fresh queued successors have no committed selection. Never
            // replace a saved attempt's history under the same idempotency key.
            if next.delivery_id != primary.delivery_id && next.state.kind == DeliveryType::Send && next.context_selection_json.is_some() { return Err(ManagedDeliveryError::Conflict); }
            if next.delivery_id == primary.delivery_id {
                primary = next.clone();
            }
            updates.push(DeliveryCompareAndSet {
                expected_state_version: old.state.state_version,
                delivery: next,
            });
        }
        let mut notifications: Vec<_> = updates
            .iter()
            .map(|update| update.delivery.clone())
            .collect();
        let commit_outcome = {
            let _timing = crate::reply_timing::Timer::new("delivery.commit_repository");
            let repo = self.repo.clone();
            let cleanup = self.output_cleanup.get().cloned();
            let terminal = primary.clone();
            persist_with_guards(_guards, async move {
                let result = match repo.commit_transition(updates.clone(), command.reply).await {
                    // The Session was deleted while this row was pending. Its
                    // reply/notice has no audience any more, but the row must
                    // still converge or every later scan selects it again.
                    Err(error) if error.is_session_missing() => {
                        tracing::warn!(delivery_id = %terminal.delivery_id, session_id = %terminal.session_id,
                            status = ?terminal.state.status, "session deleted; committing delivery transition without its reply");
                        repo.commit_transition(updates, None).await?
                    }
                    other => other?,
                };
                // Persistence has committed and its transaction is closed. Do
                // local cleanup inside the cancellation-retained task, so an
                // aborted caller or a lagged notification receiver cannot leak.
                if let Some(flow) = cleanup.and_then(|weak| weak.upgrade()) {
                    flow.release_unsent_output(&terminal).await;
                }
                Ok(result)
            }).await
        };
        let (committed_reply, _guards) = match commit_outcome {
            Ok(committed) => committed,
            Err(error) => {
                // The admission never landed; the reserved result identity
                // never meets a marked row.
                if let Some((parked, ..)) = pending_result_park.take() {
                    if let Some(flow) = self.output_cleanup.get().and_then(Weak::upgrade) {
                        crate::queued_task_terminal::release_result_leg_identity(&flow, Some(&parked)).await;
                    }
                }
                return Err(error);
            }
        };
        if let Some(reply) = committed_reply {
            if !reply.duplicate {
                if let Some((parked, message_id, manager)) = pending_result_park.take() {
                    if let Some(flow) = self.output_cleanup.get().and_then(Weak::upgrade) {
                        crate::queued_task_terminal::publish_result_leg_identity(
                            &flow, &parked, &reply.deliveries, &message_id, &manager, command.now_ms,
                        ).await;
                    }
                }
                if let Some(hook) = &self.instrumentation { for row in &reply.deliveries { hook.event("admitted", row); } }
                notifications.extend(reply.deliveries);
            }
        }
        // A duplicate admission leaves the identity's publish to the ORIGINAL
        // admission — this surplus reservation never meets its marked row.
        if let Some((parked, ..)) = pending_result_park.take() {
            if let Some(flow) = self.output_cleanup.get().and_then(Weak::upgrade) {
                crate::queued_task_terminal::release_result_leg_identity(&flow, Some(&parked)).await;
            }
        }
        let _ = self.changes.send(notifications);
        if let Some(hook) = &self.instrumentation {
            if event == Event::StartSend { hook.event("started", &primary); }
            if primary.state.status != original.state.status && matches!(primary.state.status, Status::Completed | Status::Failed | Status::Cancelled | Status::Expired | Status::RejectedCapacity) { hook.event("terminal", &primary); }
        }
        tracing::debug!(message_id = %primary.source_message_id, delivery_id = %primary.delivery_id,
            bot_id = %primary.target_bot_id, session_id = %primary.session_id, flow_kind = ?primary.flow_kind,
            status = ?primary.state.status, state_version = primary.state.state_version,
            run_id = ?primary.run_id, request_id = ?primary.request_id, attempt_no = primary.attempt_no,
            abort_request_id = ?primary.abort_request_id, "managed delivery state committed");
        if primary.state.status != original.state.status
            && matches!(primary.state.status, Status::Unknown | Status::CancelUnknown)
        {
            tracing::warn!(delivery_id = %primary.delivery_id, bot_id = %primary.target_bot_id,
                session_id = %primary.session_id, run_id = ?primary.run_id,
                request_id = ?primary.request_id, status = ?primary.state.status,
                "managed delivery uncertain; lane remains paused");
        }
        if primary.state.kind == DeliveryType::Send
            && primary.state.status != original.state.status
            && primary.terminal_at_ms.is_some()
        {
            tracing::info!(message_id = %primary.source_message_id,
                delivery_id = %primary.delivery_id, bot_id = %primary.target_bot_id,
                session_id = %primary.session_id, run_id = ?primary.run_id,
                flow_kind = ?primary.flow_kind, status = ?primary.state.status,
                queued_ms = ?primary.send_started_at_ms.map(|started| started.saturating_sub(primary.created_at_ms)),
                run_ms = ?primary.send_started_at_ms.zip(primary.terminal_at_ms).map(|(started, terminal)| terminal.saturating_sub(started)),
                "managed delivery run settled");
        }
        Ok(primary)
    }
}

mod service;
