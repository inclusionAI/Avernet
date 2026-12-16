//! Bounded admission-retry regressions for the session_chat Contention cycle
//! (PR review round 6, R1–R5). Every test here drives the REAL
//! `ManagedMessageDelivery` over a fault-injecting decorator of the REAL
//! `MemoryMessageRepo`, so the retry loop, the policy gate, the lane
//! binding and the output-permit lifecycle all run production code — only
//! the repository is made to fail or stall exactly once, at a chosen point.
#![allow(clippy::expect_used, clippy::unwrap_used)]

use std::future::Future;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

use bcs_config_api::message_delivery::{BotDeliveryMode, BotDeliveryOverride, DeliveryPolicyRecord};
use bcs_domain::message_delivery::{MessageDeliveryStatus as RowStatus, PersistedMessageDelivery};
use bcs_domain::{DeliveryType, NewMessage, SenderType, message_delivery::DeliveryFlowKind};
use bcs_message_flow::delivery_policy::LiveDeliveryPolicy;
use bcs_message_flow::managed_delivery::ManagedMessageDelivery;
use bcs_message_store::MemoryMessageRepo;
use bcs_service_api::port::repo::message_delivery::*;
use bcs_service_api::{AdmissionLifecycle, AdmissionPhase, ManagedDeliveryError, ManagedMessageDeliveryService};
use serde_json::{json, Value};

/// Real-repo decorator: injects exactly one Contention (or one gated,
/// ambiguous Storage) failure at a chosen admission, records real-commit
/// order, and hands everything else straight to the memory repository.
struct FaultRepo {
    inner: Arc<dyn MessageDeliveryRepoPort>,
    contention_budget: AtomicUsize,
    fault_message: std::sync::Mutex<Option<String>>,
    failed: tokio::sync::Notify,
    inflight_armed: AtomicBool,
    inflight_message: std::sync::Mutex<Option<String>>,
    inflight_started: tokio::sync::Notify,
    inflight_release: tokio::sync::Notify,
    inflight_done: AtomicBool,
    admitted: std::sync::Mutex<Vec<String>>,
}

impl FaultRepo {
    fn new(inner: Arc<dyn MessageDeliveryRepoPort>) -> Arc<Self> {
        Arc::new(Self {
            inner,
            contention_budget: AtomicUsize::new(0),
            fault_message: std::sync::Mutex::new(None),
            failed: tokio::sync::Notify::new(),
            inflight_armed: AtomicBool::new(false),
            inflight_message: std::sync::Mutex::new(None),
            inflight_started: tokio::sync::Notify::new(),
            inflight_release: tokio::sync::Notify::new(),
            inflight_done: AtomicBool::new(false),
            admitted: std::sync::Mutex::new(Vec::new()),
        })
    }
    fn arm_contention(self: &Arc<Self>, budget: usize, message: Option<&str>) {
        self.contention_budget.store(budget, Ordering::SeqCst);
        *self.fault_message.lock().unwrap() = message.map(str::to_string);
    }
    fn arm_inflight_stall(self: &Arc<Self>, message: Option<&str>) {
        self.inflight_armed.store(true, Ordering::SeqCst);
        *self.inflight_message.lock().unwrap() = message.map(str::to_string);
    }
    fn committed_order(&self) -> Vec<String> {
        self.admitted.lock().unwrap().clone()
    }
}

#[async_trait::async_trait]
impl MessageDeliveryRepoPort for FaultRepo {
    async fn admit_batch(
        &self,
        commands: Vec<AdmitMessageDeliveries>,
    ) -> Result<Vec<DeliveryAdmissionResult>, MessageDeliveryRepoError> {
        let first = commands.first().map(|command| command.message_id.clone());
        let fault_all = self.fault_message.lock().unwrap().is_none();
        let contention_target = fault_all
            || self
                .fault_message
                .lock()
                .unwrap()
                .as_ref()
                .is_some_and(|target| first.as_deref() == Some(target.as_str()));
        if contention_target
            && self
                .contention_budget
                .fetch_update(Ordering::SeqCst, Ordering::SeqCst, |budget| budget.checked_sub(1))
                .is_ok()
        {
            self.failed.notify_one();
            return Err(MessageDeliveryRepoError::Contention);
        }
        let stall_armed = self.inflight_armed.load(Ordering::SeqCst);
        if stall_armed
            && (self.inflight_message.lock().unwrap().is_none()
                || self
                    .inflight_message
                    .lock()
                    .unwrap()
                    .as_ref()
                    .is_some_and(|target| first.as_deref() == Some(target.as_str())))
        {
            // Freezes INSIDE the persistence task: drives the R5 cancel
            // cases at the exact "write in flight, outcome unknown" point.
            self.inflight_started.notify_one();
            self.inflight_release.notified().await;
            self.inflight_done.store(true, Ordering::SeqCst);
            return Err(MessageDeliveryRepoError::Storage(
                "injected ambiguous commit outcome".into(),
            ));
        }
        let committed: Vec<String> = commands.iter().map(|command| command.message_id.clone()).collect();
        let results = self.inner.admit_batch(commands).await?;
        self.admitted.lock().unwrap().extend(committed);
        Ok(results)
    }
    async fn admit(&self, command: AdmitMessageDeliveries) -> Result<DeliveryAdmissionResult, MessageDeliveryRepoError> {
        self.inner.admit(command).await
    }
    async fn bounded_contexts(&self, carrier: &str, limit: usize) -> Result<BoundDeliveryContexts, MessageDeliveryRepoError> {
        self.inner.bounded_contexts(carrier, limit).await
    }
    async fn lookup(&self, scope: DeliveryLookup) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError> {
        self.inner.lookup(scope).await
    }
    async fn queued_bots(&self, after: &str, limit: usize) -> Result<Vec<String>, MessageDeliveryRepoError> {
        self.inner.queued_bots(after, limit).await
    }
    async fn active_count(&self, bot: &str) -> Result<u64, MessageDeliveryRepoError> {
        self.inner.active_count(bot).await
    }
    async fn lane_blocked(&self, row: &PersistedMessageDelivery) -> Result<bool, MessageDeliveryRepoError> {
        self.inner.lane_blocked(row).await
    }
    async fn queued_heads(&self, bot: &str, after_session: &str, limit: usize) -> Result<Vec<bcs_service_api::core::message_delivery::DeliveryScheduleEntry>, MessageDeliveryRepoError> {
        self.inner.queued_heads(bot, after_session, limit).await
    }
    async fn work_batch(&self, kind: DeliveryWorkBatch, now_ms: i64, after: &str, limit: usize) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError> {
        self.inner.work_batch(kind, now_ms, after, limit).await
    }
    async fn queue_statistics(&self) -> Result<Vec<DeliveryQueueStatistic>, MessageDeliveryRepoError> {
        self.inner.queue_statistics().await
    }
    async fn list_deliveries(
        &self,
        session_id: Option<&str>,
    ) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError> {
        self.inner.list_deliveries(session_id).await
    }
    async fn commit_transition(
        &self,
        changes: Vec<DeliveryCompareAndSet>,
        reply: Option<AdmitMessageDeliveries>,
    ) -> Result<Option<DeliveryAdmissionResult>, MessageDeliveryRepoError> {
        self.inner.commit_transition(changes, reply).await
    }
}

fn group_command(
    message_id: &str,
    bot: &str,
    kind: DeliveryType,
    session: &str,
    projection: Value,
    now_ms: i64,
    expire_at_ms: Option<i64>,
) -> AdmitMessageDeliveries {
    AdmitMessageDeliveries {
        display_message: None,
        message_id: message_id.into(),
        message: NewMessage {
            visibility_domain: bcs_domain::MessageVisibilityDomain::Chat,
            audience: None,
            group_id: "group-1".into(),
            session_id: session.into(),
            sender_id: "human_1".into(),
            sender_type: SenderType::Human,
            message_type: "chat".into(),
            content: json!({"text": message_id}),
            client_msg_id: Some(message_id.into()),
            owner_bot_id: None,
            created_at: now_ms.max(0) as u64,
            run_id: String::new(),
        },
        flow_kind: DeliveryFlowKind::Group,
        targets: vec![DeliveryAdmissionTarget {
            rejection: None,
            target_bot_id: bot.into(),
            kind,
            max_queued: 100,
            semantic_projection_json: projection,
            run_id: None,
        }],
        now_ms,
        expire_at_ms,
        event: None,
    }
}

fn enforced_policy(bot: &str, max_queued: u32, group_enabled: bool) -> DeliveryPolicyRecord {
    let mut record = DeliveryPolicyRecord::default();
    record.version = 1;
    record.policy.flow_enabled.group = group_enabled;
    record.policy.bots.insert(
        bot.into(),
        BotDeliveryOverride {
            mode: Some(BotDeliveryMode::Enforce),
            max_queued: Some(max_queued),
            ..Default::default()
        },
    );
    record
}

// ---------------------------------------------------------------------------
// R1 — §9.1 lane ordering: a rolled-back init Inject's bounded retry must
// not let a same-lane Send commit between its attempts. The guards stay
// held for the cycle, so the Send admits only AFTER the retried Inject,
// and the Send's own planning binds the context — the first downlink
// carries the initialization payload.
// ---------------------------------------------------------------------------
#[tokio::test(start_paused = true)]
async fn contention_retry_keeps_the_overtaking_send_behind_the_rolled_back_init() {
    let repo = FaultRepo::new(Arc::new(MemoryMessageRepo::new()));
    repo.arm_contention(1, Some("init-inject"));
    let service = Arc::new(ManagedMessageDelivery::new(repo.clone()));
    let inject = group_command(
        "init-inject", "bot-x", DeliveryType::Inject, "s-overtake",
        json!({"required_context": true}), 1, None,
    );
    let send = group_command(
        "user-send", "bot-x", DeliveryType::Send, "s-overtake",
        json!({"version": 1}), 2, None,
    );
    let sender = service.clone();
    let init = tokio::spawn(async move { sender.admit(inject).await });
    repo.failed.notified().await;
    tokio::task::yield_now().await;
    // The Send arrives while the init's retry cycle is still backing off.
    let sender = service.clone();
    let send_task = tokio::spawn(async move { sender.admit(send).await });
    let init = init.await.unwrap().unwrap();
    let send_result = send_task.await.unwrap().unwrap();
    assert_eq!(repo.committed_order(), vec!["init-inject", "user-send"],
        "the retried init commits strictly BEFORE the same-lane send");
    let rows = service.snapshot(None).await.unwrap();
    let inject_row = rows.iter().find(|r| r.source_message_id == "init-inject").unwrap();
    let send_row = rows.iter().find(|r| r.source_message_id == "user-send").unwrap();
    assert_eq!(inject_row.state.status, RowStatus::Bound,
        "the init context is bound to the first same-lane send");
    assert_eq!(inject_row.bound_to_delivery_id.as_deref(), Some(send_row.delivery_id.as_str()));
    assert!(send_row.source_session_seq > inject_row.source_session_seq);
    let _ = (init, send_result);
    let _ = init;
}

// ---------------------------------------------------------------------------
// R2 — a policy edit landing inside a backoff window must govern the
// retry: the attempt re-reads the live policy, so the lowered per-bot
// capacity turns the retried admission into RejectedCapacity instead of
// enqueueing it under the stale limit.
// ---------------------------------------------------------------------------
#[tokio::test(start_paused = true)]
async fn contention_retry_adopts_the_policy_edited_during_backoff() {
    let repo = FaultRepo::new(Arc::new(MemoryMessageRepo::new()));
    let live = Arc::new(LiveDeliveryPolicy::new(
        repo.inner.clone(),
        enforced_policy("bot-x", 2, true),
    ));
    let service = Arc::new(ManagedMessageDelivery::new(repo.clone()).with_policy(live.clone()));
    // Occupies the single queue slot granted by the NEW policy (max 1).
    service
        .admit(group_command("first-send", "bot-x", DeliveryType::Send, "s-capacity", json!({"version": 1}), 1, None))
        .await
        .unwrap();
    repo.arm_contention(1, Some("second-send"));
    let sender = service.clone();
    let second = group_command("second-send", "bot-x", DeliveryType::Send, "s-capacity", json!({"version": 1}), 2, None);
    let retry = tokio::spawn(async move { sender.admit(second).await });
    repo.failed.notified().await;
    {
        let mut record = live.snapshot.read().await.clone();
        record.version += 1;
        record.policy.bots.get_mut("bot-x").unwrap().max_queued = Some(1);
        *live.snapshot.write().await = record;
    }
    let retried = retry.await.unwrap().unwrap();
    let row = retried.deliveries.iter().find(|d| d.source_message_id == "second-send").unwrap();
    assert_eq!(row.state.status, RowStatus::RejectedCapacity,
        "the retry plans against the capacity in force at ITS attempt, not the first one's");
}

// ---------------------------------------------------------------------------
// R3 — the drain-context waiver re-verifies the lane: once the only
// pending context is bound (out-of-band, as another instance/process
// would commit), a retrying drain Send must lose the waiver and be
// rejected like any other send against a closed queue.
// ---------------------------------------------------------------------------
#[tokio::test]
async fn contention_retry_rechecks_the_drain_context_carrier_before_waiving_a_closed_queue() {
    let repo = FaultRepo::new(Arc::new(MemoryMessageRepo::new()));
    let live = Arc::new(LiveDeliveryPolicy::new(
        repo.inner.clone(),
        enforced_policy("bot-x", 5, true),
    ));
    let service = Arc::new(ManagedMessageDelivery::new(repo.clone()).with_policy(live.clone()));
    // A queued carrier plus one unbound pending context.
    service
        .admit(group_command("carrier", "bot-x", DeliveryType::Send, "s-drain", json!({"version": 1}), 1, None))
        .await
        .unwrap();
    service
        .admit(group_command("stale-init", "bot-x", DeliveryType::Inject, "s-drain", json!({"required_context": true}), 2, None))
        .await
        .unwrap();
    // Close the queue mid-test: only a drain-context send may pass now.
    {
        let mut record = live.snapshot.read().await.clone();
        record.policy.flow_enabled.group = false;
        *live.snapshot.write().await = record;
    }
    let version = live.snapshot.read().await.version;
    repo.arm_contention(1, Some("drain-a"));
    let sender = service.clone();
    let drain_a = group_command(
        "drain-a", "bot-x", DeliveryType::Send, "s-drain",
        json!({"drain_context": true, "policy_version": version}), 3, None,
    );
    let retry = tokio::spawn(async move { sender.admit(drain_a).await });
    repo.failed.notified().await;
    // Out-of-band bind of the only context (what a competing admission in
    // the same lane commits while this retry backs off).
    let carrier = service.snapshot(None).await.unwrap()
        .into_iter().find(|r| r.source_message_id == "carrier").unwrap();
    let context = service.snapshot(None).await.unwrap()
        .into_iter().find(|r| r.source_message_id == "stale-init").unwrap();
    let mut bound = context.clone();
    bound.state.status = RowStatus::Bound;
    bound.state.state_version += 1;
    bound.bound_to_delivery_id = Some(carrier.delivery_id.clone());
    repo.commit_transition(
        vec![DeliveryCompareAndSet { expected_state_version: context.state.state_version, delivery: bound }],
        None,
    ).await.unwrap();
    let outcome = retry.await.unwrap();
    assert!(
        matches!(outcome, Err(ManagedDeliveryError::Conflict)),
        "the retry re-derives the drain waiver from the CURRENT lane: {outcome:?}"
    );
}

// ---------------------------------------------------------------------------
// R4 — the retry re-plans with the CURRENT server clock, so a context that
// expired during the backoff window is not bound by the stale
// first-attempt timestamp.
// ---------------------------------------------------------------------------
#[tokio::test]
async fn contention_retry_does_not_bind_a_context_that_expired_during_backoff() {
    let repo = FaultRepo::new(Arc::new(MemoryMessageRepo::new()));
    let service = Arc::new(ManagedMessageDelivery::new(repo.clone()));
    let now = bcs_protocol::now_ms() as i64;
    service
        .admit(group_command(
            "half-life-init", "bot-x", DeliveryType::Inject, "s-stale",
            json!({"context": true}), now, Some(now + 50),
        ))
        .await
        .unwrap(); // PendingContext, expires 50ms after the first attempt.
    repo.arm_contention(1, Some("late-send"));
    let outcome = service
        .admit(group_command("late-send", "bot-x", DeliveryType::Send, "s-stale", json!({"version": 1}), now, None))
        .await
        .unwrap();
    let context = service.snapshot(None).await.unwrap()
        .into_iter().find(|r| r.source_message_id == "half-life-init").unwrap();
    assert_eq!(context.state.status, RowStatus::PendingContext,
        "an expired context must stay unbound: the retry checks validity at its own clock");
    assert!(context.bound_to_delivery_id.is_none());
    let send = outcome.deliveries.iter().find(|d| d.source_message_id == "late-send").unwrap();
    assert_eq!(send.state.status, RowStatus::Queued);
}

// ---------------------------------------------------------------------------
// R5 — cancellation during the admission cycle must not leak the runs the
// request registered before its durable commit:
//  a) dropped in the backoff of a definite rollback → the runs are
//     released exactly like the explicit Contention branch does;
//  b) dropped while the write is in flight and settles AMBIGUOUS (lost
//     COMMIT acknowledgement) → every pre-registered identity is RETAINED
//     for recovery / the queue worker.
// ---------------------------------------------------------------------------
#[path = "../support/operation_output.rs"]
mod operation_output;

use crate::flow_support as support;
use bcs_service_api::MessageFlowService;
use operation_output::{RecordingOutputAdmission, managed_output_flow, web_send};

async fn registered_set(admission: &RecordingOutputAdmission) -> Vec<(String, Vec<String>)> {
    admission.registered_runs.lock().unwrap().clone()
}
async fn released_set(admission: &RecordingOutputAdmission) -> Vec<(String, Vec<String>)> {
    admission.released_runs.lock().unwrap().clone()
}
async fn until<F, Fut>(mut probe: F)
where
    F: FnMut() -> Fut,
    Fut: Future<Output = bool>,
{
    for remaining in 0..200 {
        if probe().await {
            return;
        }
        tokio::time::timeout(std::time::Duration::from_millis(25), tokio::time::sleep(std::time::Duration::from_millis(25)))
            .await
            .unwrap();
        let _ = remaining;
    }
}

#[tokio::test(start_paused = true)]
async fn dropped_backoff_admission_releases_preregistered_runs() {
    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let real_repo = Arc::new(MemoryMessageRepo::new());
    let fault = FaultRepo::new(real_repo.clone());
    fault.arm_contention(usize::MAX, None);
    let managed = Arc::new(ManagedMessageDelivery::new(fault.clone()));
    let admission = Arc::new(RecordingOutputAdmission::default());
    let flow = Arc::new(managed_output_flow(&support, real_repo, managed, admission.clone(), 10).await);
    let sender = flow.clone();
    let request = tokio::spawn(async move {
        sender
            .handle_web_send(web_send("group-1", "human_1", Some("group-1:ffffffff"), &["bot-driver"]))
            .await
    });
    fault.failed.notified().await;
    tokio::task::yield_now().await;
    // Drop the request strictly inside the retry backoff (definite rollback,
    // no write in flight): the explicit error release is now unreachable.
    request.abort();
    let _ = request.await;
    let registered = registered_set(&admission).await;
    assert_eq!(registered.len(), 1, "the operation registered its run set before the commit");
    until(|| async {
        let released = released_set(&admission).await;
        released.len() == registered.len()
            && released.iter().all(|(op, runs)| registered.iter().any(|(rop, rruns)| rop == op && rruns == runs))
    })
    .await;
    let released = released_set(&admission).await;
    assert_eq!(
        released, registered,
        "the cancel guard releases exactly the registered set once the cycle settles rolled back"
    );
}

#[tokio::test(start_paused = true)]
async fn dropped_inflight_admission_retains_preregistered_runs() {
    let support = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let real_repo = Arc::new(MemoryMessageRepo::new());
    let fault = FaultRepo::new(real_repo.clone());
    fault.arm_inflight_stall(None);
    let managed = Arc::new(ManagedMessageDelivery::new(fault.clone()));
    let admission = Arc::new(RecordingOutputAdmission::default());
    let flow = Arc::new(managed_output_flow(&support, real_repo, managed, admission.clone(), 10).await);
    let sender = flow.clone();
    let request = tokio::spawn(async move {
        sender
            .handle_web_send(web_send("group-1", "human_1", Some("group-1:ffffffff"), &["bot-driver"]))
            .await
    });
    fault.inflight_started.notified().await;
    // Drop the request while the ONLY write is in flight.
    request.abort();
    let _ = request.await;
    let registered = registered_set(&admission).await;
    assert_eq!(registered.len(), 1);
    // Even before the write settles, no release may have happened.
    let released = released_set(&admission).await;
    assert!(released.is_empty(), "no identity may be released while the commit outcome is unknown");
    // Resolve the stalled write AMBIGUOUSLY (lost COMMIT acknowledgement).
    fault.inflight_release.notify_one();
    for _ in 0..200 {
        if fault.inflight_done.load(Ordering::SeqCst) {
            break;
        }
        tokio::time::timeout(std::time::Duration::from_millis(25), tokio::time::sleep(std::time::Duration::from_millis(25)))
            .await
            .unwrap();
    }
    assert!(fault.inflight_done.load(Ordering::SeqCst), "the detached persistence task settles on its own");
    tokio::time::timeout(std::time::Duration::from_millis(250), tokio::time::sleep(std::time::Duration::from_millis(250)))
        .await
        .unwrap();
    assert!(
        released_set(&admission).await.is_empty(),
        "an ambiguous outcome retains every pre-registered identity for recovery"
    );
}

// ---------------------------------------------------------------------------
// AdmissionPhase unit-level contract: sequential publication, decidable
// states, and the wait side waking on each store.
// ---------------------------------------------------------------------------
#[tokio::test(start_paused = true)]
async fn admission_phase_publishes_a_decisional_terminal_and_waits_wake_on_store() {
    let phase = Arc::new(AdmissionPhase::new());
    assert_eq!(phase.current(), AdmissionLifecycle::Idle);
    assert!(AdmissionLifecycle::Idle.is_settled());
    assert!(!AdmissionLifecycle::WriteInFlight.is_settled());
    let watcher = phase.clone();
    let wait = tokio::spawn(async move {
        watcher.wait_settled(std::time::Duration::from_secs(30)).await
    });
    phase.store(AdmissionLifecycle::WriteInFlight);
    tokio::task::yield_now().await;
    assert!(!wait.is_finished(), "an in-flight write keeps the watcher waiting");
    phase.store(AdmissionLifecycle::Ambiguous);
    let settled = tokio::time::timeout(std::time::Duration::from_secs(5), wait).await.unwrap().unwrap();
    assert_eq!(settled, AdmissionLifecycle::Ambiguous);
    assert_eq!(phase.current(), AdmissionLifecycle::Ambiguous);
}
