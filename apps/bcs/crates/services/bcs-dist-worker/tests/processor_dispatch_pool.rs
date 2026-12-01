#![allow(clippy::unwrap_used, reason = "dispatch routing assertions")]
mod lifecycle_support;
mod processor_support;
mod support;
use bcs_dist_model::*;
use async_trait::async_trait;
use bcs_service_api::port::repo::distributed::{common::*, dispatch::*, session::EffectKind};
use lifecycle_support::*;
use processor_support::Fixture;

/// Delegates to the real Dispatch store but refuses `create` while `fail_create` is set,
/// leaving a committed outbox whose CreateDispatch effect has not been applied.
struct FailingCreate {
    inner: std::sync::Arc<bcs_dist_store::dispatch::StoreDispatch>,
    fail_create: std::sync::atomic::AtomicBool,
}
#[async_trait]
impl DispatchControlPort for FailingCreate {
    fn scan_budget_profile(&self) -> Option<bcs_service_api::port::repo::distributed::budget::ScanBudgetProfile> {
        self.inner.scan_budget_profile()
    }
    async fn create(&self, request: CreateCommittedDispatch) -> Result<IdempotentWrite, StoreError> {
        if self.fail_create.load(std::sync::atomic::Ordering::SeqCst) {
            return Err(StoreError::NotApplied { code: "injected_create_failure".into() });
        }
        self.inner.create(request).await
    }
    async fn request_cancel(&self, request: CommittedCancelIntent) -> Result<ControlOutcome, StoreError> {
        self.inner.request_cancel(request).await
    }
    async fn push_input(&self, request: CommittedDispatchInput) -> Result<ControlOutcome, StoreError> {
        self.inner.push_input(request).await
    }
    async fn notify(&self, pool: &PoolId, did: &Did) -> Result<(), StoreError> {
        self.inner.notify(pool, did).await
    }
    async fn get(&self, did: &Did) -> Result<Option<DispatchRecord>, StoreError> {
        self.inner.get(did).await
    }
    async fn scan_due(&self, shard: ShardId, now: TimestampMillis, page: PageRequest) -> Result<Page<Did>, StoreError> {
        self.inner.scan_due(shard, now, page).await
    }
    async fn reschedule(&self, did: &Did, expected: Revision, at: TimestampMillis) -> Result<RecheckOutcome, StoreError> {
        self.inner.reschedule(did, expected, at).await
    }
}

async fn pool_of(f: &Fixture, did: &Did) -> PoolId {
    f.dispatch.get(did).await.unwrap().unwrap().view.spec.pool
}

#[tokio::test(start_paused = true)]
async fn a_created_dispatch_keeps_its_pool_when_a_worker_with_another_pool_takes_over() {
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::new(runner.clone()).await;
    let first = f.admit_for(session(), "first").await;
    f.warm().await;
    until_status(&f, &f.processor, &first, TaskStatus::Working).await;
    drive(&f, &f.processor, 20).await;
    assert_eq!(pool_of(&f, &dispatch_id(&first)).await, PoolId("pool".into()));

    // The Worker restarts with a different dispatch pool configuration.
    f.model.advance(std::time::Duration::from_secs(10));
    let (runtime, replacement) = f.replacement_in_pool(runner.clone(), PoolId("pool-2".into())).await;
    // Another session on the same shard (the shard is the sid's `s<digits>` prefix).
    let mut other = session();
    other.sid = Sid("s0001.other".into());
    let second = f.admit_for(other, "second").await;
    for _ in 0..200 {
        tokio::time::sleep(std::time::Duration::from_millis(50)).await;
        runtime.tick().await.unwrap();
        replacement.tick().await.unwrap();
        if f.dispatch.get(&dispatch_id(&second)).await.unwrap().is_some() {
            break;
        }
    }
    assert_eq!(pool_of(&f, &dispatch_id(&second)).await, PoolId("pool-2".into()));
    assert_eq!(
        pool_of(&f, &dispatch_id(&first)).await,
        PoolId("pool".into()),
        "a committed Dispatch is never re-routed by a later pool configuration"
    );
}

#[tokio::test(start_paused = true)]
async fn a_committed_outbox_is_replayed_into_its_recorded_pool_by_a_worker_configured_for_another() {
    replay_unmaterialized_dispatch(false).await;
}

#[tokio::test(start_paused = true)]
async fn blocked_session_still_replays_a_proven_dispatch_after_takeover() {
    replay_unmaterialized_dispatch(true).await;
}

async fn replay_unmaterialized_dispatch(blocked: bool) {
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::new(runner.clone()).await;
    let port = std::sync::Arc::new(FailingCreate {
        inner: f.dispatch.clone(),
        fail_create: std::sync::atomic::AtomicBool::new(true),
    });
    let old = processor_with_dispatch(&f, runner.clone(), f.publisher.clone(), f.archive.clone(), port.clone());
    let tid = f.admit_for(session(), "first").await;
    f.warm().await;
    for _ in 0..60 {
        f.runtime.tick().await.unwrap();
        let _ = old.tick().await;
        tokio::time::sleep(std::time::Duration::from_millis(5)).await;
    }
    let outbox = f.checkpoint().await.outbox.expect("the Start decision committed its outbox");
    assert!(
        outbox.effects.iter().any(|e| matches!(&e.kind,
            EffectKind::CreateDispatch { spec } if spec.pool == PoolId("pool".into()))),
        "the committed effect records the first Worker's pool"
    );
    assert!(f.dispatch.get(&dispatch_id(&tid)).await.unwrap().is_none(), "create has not been applied yet");

    if blocked {
        use bcs_service_api::port::repo::distributed::control::*;
        let control = f.coordination.load_control(&session().sid).await.unwrap().unwrap();
        let blocked = f.coordination.isolate(
            ControlGuard {
                owner: control.owner,
                expected_head: control.head,
                expected_revision: control.control.revision,
            },
            AttemptIdentity {
                id: RequestId("block-before-disp".into()),
                head: control.head,
                state_digest: control.checkpoint_digest,
                input_digest: Digest("input".into()),
                context_digest: Digest("context".into()),
                frozen_now: TimestampMillis(1000),
            },
            AttemptOutcome::Uninterpretable {
                code: "injected_isolation".into(),
                isolation_id: RequestId("block-after-start-commit".into()),
            },
        ).await.unwrap();
        assert!(matches!(blocked, ControlOutcome::Applied(snapshot)
            if matches!(snapshot.control.mode, ControlMode::Blocked { .. })));
    }

    // The first Worker is gone; a Worker configured for another pool takes over and replays.
    port.fail_create.store(false, std::sync::atomic::Ordering::SeqCst);
    f.model.advance(std::time::Duration::from_secs(10));
    let (runtime, replacement) = f.replacement_in_pool(runner.clone(), PoolId("pool-2".into())).await;
    for _ in 0..200 {
        tokio::time::sleep(std::time::Duration::from_millis(50)).await;
        runtime.tick().await.unwrap();
        replacement.tick().await.unwrap();
        if f.dispatch.get(&dispatch_id(&tid)).await.unwrap().is_some() {
            break;
        }
    }
    let record = f.dispatch.get(&dispatch_id(&tid)).await.unwrap()
        .expect("takeover should create the previously committed dispatch");
    assert_eq!(record.view.spec.pool, PoolId("pool".into()));
    if blocked {
        use bcs_service_api::port::repo::distributed::control::{ControlMode, SessionControlPort};
        let control = f.coordination.load_control(&session().sid).await.unwrap().unwrap();
        assert!(matches!(control.control.mode, ControlMode::Blocked { isolation }
            if isolation.closure.is_some()));
        assert_eq!(control.head, outbox.source_commit);
        assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Submitted);
    }
}
