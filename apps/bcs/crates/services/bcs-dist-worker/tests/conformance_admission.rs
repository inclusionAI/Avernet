#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]
#[path = "../../bcs-dist-store/tests/common/mod.rs"]
mod common;
use bcs_dist_model::*;
use bcs_dist_worker::WorkerTaskAdmission;
use bcs_service_api::core::dist_admission::{TaskAdmissionCommand, TaskAdmissionCoreService};
use bcs_service_api::port::{
    dist_agent::FrozenSessionProposal,
    repo::distributed::{common::StoreError, inbox::*},
};
use common::*;
use std::sync::{
    Arc,
    atomic::{AtomicI64, Ordering},
};

fn command() -> TaskAdmissionCommand {
    let r = AdmitRequest {
        scope: scope(),
        input: user_input("same-input", "hello"),
        create_session: Some(spec("g")),
        create_task: Some(task()),
    };
    let s = r.create_session.unwrap();
    TaskAdmissionCommand {
        received_at: None,
        input: r.input,
        start_task: true,
        create_session: Some(FrozenSessionProposal {
            external_session: None,
            target: s.target,
            mode_envelope: s.mode_envelope,
            authorized_agents: s.authorized_agents,
            limits: s.limits,
        }),
    }
}

#[tokio::test]
async fn direct_ttl_setting_leaves_other_modes_permanent() {
    let store = Arc::new(Recorder::default());
    let inbox = Arc::new(producer(&store));
    let service = WorkerTaskAdmission::new(inbox.clone(), Arc::new(|| TimestampMillis(NOW)))
        .with_direct_a2a_session_ttl(1);
    let original = command();
    assert!(matches!(service.admit(&scope(), original.clone()).await.unwrap(), AdmitOutcome::Accepted(_)));
    let stored = inbox.lookup(&scope(), &original.input.input_id).await.unwrap().unwrap();
    assert_eq!(stored.create_session.unwrap().expires_at_ms, TimestampMillis(0));
    assert!(store.model.key_deadlines().values().all(Option::is_none));
}

#[tokio::test]
async fn retry_reuses_initial_request_after_time_and_definition_change() {
    let store = Arc::new(Recorder::default());
    let inbox = Arc::new(producer(&store));
    let now = Arc::new(AtomicI64::new(NOW));
    let clock = now.clone();
    let service = WorkerTaskAdmission::new(
        inbox.clone(),
        Arc::new(move || TimestampMillis(clock.load(Ordering::SeqCst))),
    );
    let original = command();
    let first = service.admit(&scope(), original.clone()).await.unwrap();
    let AdmitOutcome::Accepted(receipt) = first else {
        panic!("{first:?}")
    };
    now.fetch_add(10000, Ordering::SeqCst);
    let mut retry = original.clone();
    retry.create_session.as_mut().unwrap().mode_envelope.revision = "new-config".into();
    assert_eq!(
        service.admit(&scope(), retry).await.unwrap(),
        AdmitOutcome::Duplicate(receipt)
    );
    let mut changed = original;
    changed.input.body = InputBody::User {
        payload: Payload::Inline(serde_json::json!("changed")),
    };
    assert_eq!(
        service.admit(&scope(), changed).await.unwrap(),
        AdmitOutcome::ContentConflict
    );
    assert_eq!(inbox_len(&store).await, 1);
}

#[tokio::test]
async fn concurrent_first_admits_reuse_the_record_that_wins_create_cas() {
    let store = Arc::new(Recorder::default());
    let inbox = Arc::new(producer(&store));
    let losing = WorkerTaskAdmission::new(inbox.clone(), Arc::new(|| TimestampMillis(1)));
    let winning = WorkerTaskAdmission::new(inbox, Arc::new(|| TimestampMillis(2)));
    let pause = store.pause_after("before.document.create", ":admission:", 1);
    let losing = tokio::spawn(async move { losing.admit(&scope(), command()).await });
    pause.reached().await;
    let winner = winning.admit(&scope(), command()).await;
    pause.resume();
    let AdmitOutcome::Accepted(receipt) = winner.unwrap() else {
        panic!("the winning create must accept the request");
    };
    assert_eq!(losing.await.unwrap(), Ok(AdmitOutcome::Duplicate(receipt)));
    assert_eq!(inbox_len(&store).await, 1);
}

#[tokio::test]
async fn concurrent_admit_resumes_an_interrupted_creator_and_wakes_worker() {
    let store = Arc::new(Recorder::default());
    let inbox = Arc::new(producer(&store));
    let losing = WorkerTaskAdmission::new(inbox.clone(), Arc::new(|| TimestampMillis(NOW)));
    let winning = WorkerTaskAdmission::new(inbox.clone(), Arc::new(|| TimestampMillis(NOW)));
    let before_create = store.pause_after("before.document.create", ":admission:", 1);
    let losing = tokio::spawn(async move { losing.admit(&scope(), command()).await });
    before_create.reached().await;
    let after_create = store.pause_after("document.create", ":admission:", 1);
    let winning = tokio::spawn(async move { winning.admit(&scope(), command()).await });
    after_create.reached().await;
    winning.abort();
    assert!(winning.await.unwrap_err().is_cancelled());
    before_create.resume();
    let AdmitOutcome::Duplicate(receipt) = losing.await.unwrap().unwrap() else {
        panic!("the retry must finish the existing admission");
    };
    let pending = inbox.enumerate_pending(
        ShardId(42),
        bcs_service_api::port::repo::distributed::common::PageRequest {
            limit: std::num::NonZeroU32::new(1).unwrap(),
            after: None,
        },
    ).await.unwrap();
    assert_eq!(pending.items, vec![receipt.sid]);
    assert_eq!(inbox_len(&store).await, 1);
}

#[tokio::test]
async fn concurrent_changed_content_cannot_recover_as_a_duplicate() {
    let store = Arc::new(Recorder::default());
    let inbox = Arc::new(producer(&store));
    let raced = Arc::new(RacingInbox {
        inner: inbox.clone(),
        barrier: Arc::new(tokio::sync::Barrier::new(2)),
    });
    let one = WorkerTaskAdmission::new(raced.clone(), Arc::new(|| TimestampMillis(1)));
    let two = WorkerTaskAdmission::new(raced, Arc::new(|| TimestampMillis(2)));
    let original = command();
    let mut changed = command();
    changed.input.body = InputBody::User {
        payload: Payload::Inline(serde_json::json!("different competing request")),
    };
    let scope = scope();
    let (a, b) = tokio::join!(
        one.admit(&scope, original.clone()),
        two.admit(&scope, changed.clone()),
    );
    let outcomes = [a.unwrap(), b.unwrap()];
    assert_eq!(outcomes.iter().filter(|o| matches!(o, AdmitOutcome::Accepted(_))).count(), 1);
    assert_eq!(outcomes.iter().filter(|o| **o == AdmitOutcome::ContentConflict).count(), 1);
    let canonical = inbox.lookup(&scope, &original.input.input_id).await.unwrap().unwrap();
    let winning_body = if matches!(outcomes[0], AdmitOutcome::Accepted(_)) {
        original.input.body
    } else {
        changed.input.body
    };
    assert_eq!(canonical.input.body, winning_body);
    assert_eq!(inbox_len(&store).await, 1);
}

struct RacingInbox {
    inner: Arc<bcs_dist_store::inbox::StoreInboxProducer>,
    barrier: Arc<tokio::sync::Barrier>,
}
#[async_trait::async_trait]
impl InboxProducerPort for RacingInbox {
    async fn lookup(
        &self,
        s: &TaskScope,
        id: &InputId,
    ) -> Result<Option<AdmitRequest>, StoreError>
    {
        let r = self.inner.lookup(s, id).await?;
        if r.is_none() {
            self.barrier.wait().await;
        }
        Ok(r)
    }
    async fn admit(
        &self,
        r: AdmitRequest,
    ) -> Result<AdmitOutcome, StoreError> {
        self.inner.admit(r).await
    }
    async fn append_stream(
        &self,
        r: AppendAgentEvent,
    ) -> Result<InboxPos, StoreError> {
        self.inner.append_stream(r).await
    }
}

const NOW: i64 = 100;

#[tokio::test]
async fn stable_admission_conformance() {
    let store = Arc::new(Recorder::default());
    let service = WorkerTaskAdmission::new(
        Arc::new(producer(&store)),
        Arc::new(|| TimestampMillis(NOW)),
    );
    bcs_test_support::contract::distributed::admission::task_admission_core_service_contract_tests(
        &service,
        &scope(),
        command(),
        InputBody::User {
            payload: Payload::Inline(serde_json::json!("different")),
        },
    )
    .await
    .unwrap();
}

fn producer(store: &Arc<Recorder>) -> bcs_dist_store::inbox::StoreInboxProducer {
    use bcs_dist_store::{budget::*, inbox::*, layout::KeyLayout};
    StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(ScanBudgetConfig::default()).unwrap()),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        store.clone(),
        store.clone(),
        store.clone(),
        KeyLayout::new("c01", "main").unwrap(),
        Arc::new(FixedClock(NOW)),
        InboxProducerConfig::new(BackendId("tbase".into())),
    )
    .unwrap()
}
async fn inbox_len(store: &Recorder) -> usize {
    use bcs_store_api::stream::StreamStorePlugin;
    store
        .model
        .range(
            "bcn:v1:c01:main:s0042:inbox:s0042.7f3a9c",
            std::ops::Bound::Unbounded,
            std::ops::Bound::Unbounded,
            std::num::NonZeroU32::new(100).unwrap(),
            false,
        )
        .await
        .unwrap()
        .entries
        .len()
}

#[tokio::test]
async fn partial_admission_retries_preserve_repair_and_original_content() {
    for step in 1..=16 {
        let store = Arc::new(Recorder::default());
        let inbox = Arc::new(producer(&store));
        let now = Arc::new(AtomicI64::new(10));
        let clock = now.clone();
        let service = WorkerTaskAdmission::new(
            inbox.clone(),
            Arc::new(move || TimestampMillis(clock.load(Ordering::SeqCst))),
        );
        store.lose_write(step);
        let _first = service.admit(&scope(), command()).await;
        now.store(20, Ordering::SeqCst);
        let retry = service
            .admit(&scope(), command())
            .await
            .unwrap_or_else(|e| panic!("step {step}: {e:?}"));
        assert!(
            matches!(
                retry,
                AdmitOutcome::Accepted(_) | AdmitOutcome::Duplicate(_)
            ),
            "step {step}: {retry:?}"
        );
        let canonical = inbox
            .lookup(&scope(), &InputId("same-input".into()))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(canonical.input.body, command().input.body);
        let mut changed = command();
        changed.input.tid = Tid(format!("{}.other", changed.input.sid.0));
        assert_eq!(
            service.admit(&scope(), changed).await.unwrap(),
            AdmitOutcome::ContentConflict
        );
    }
}

#[tokio::test]
async fn create_session_rejects_a_sid_without_a_well_formed_shard_prefix() {
    let store = Arc::new(Recorder::default());
    let inbox = Arc::new(producer(&store));
    let service = WorkerTaskAdmission::new(inbox, Arc::new(|| TimestampMillis(NOW)));
    for bad in [
        "s+1.7f3a9c",
        "x0042.7f3a9c",
        "s.7f3a9c",
        "s0042",
        "s 1.7f3a9c",
        "s4294967296.a",
    ] {
        let mut cmd = command();
        cmd.input.sid = Sid(bad.into());
        assert_eq!(
            service.admit(&scope(), cmd).await,
            Err(StoreError::Invalid {
                code: "session_id_format".into()
            }),
            "{bad:?}"
        );
    }
    // An invariant, not the distinguishing check: the store also refused these
    // ids before the fix, but only after admission had accepted some of them
    // (s+1.7f3a9c) with the store's own code. The error-code assertions above
    // pin that the admission boundary rejects before any inbox write.
    assert_eq!(inbox_len(&store).await, 0);
}

#[tokio::test]
async fn admission_persists_the_gateway_receipt_budget_not_the_initializer_clock() {
    let store = Arc::new(Recorder::default());
    let inbox = Arc::new(producer(&store));
    let service = WorkerTaskAdmission::new(inbox.clone(), Arc::new(|| TimestampMillis(8000)));
    let mut first = command();
    first.received_at = Some(TimestampMillis(100));
    first
        .create_session
        .as_mut()
        .unwrap()
        .limits
        .task_timeout_millis = 5000;
    let AdmitOutcome::Accepted(receipt) = service.admit(&scope(), first.clone()).await.unwrap()
    else {
        panic!()
    };
    first.received_at = Some(TimestampMillis(9000));
    first
        .create_session
        .as_mut()
        .unwrap()
        .limits
        .task_timeout_millis = 90000;
    assert_eq!(
        service.admit(&scope(), first.clone()).await.unwrap(),
        AdmitOutcome::Duplicate(receipt)
    );
    let frozen = inbox
        .lookup(&scope(), &first.input.input_id)
        .await
        .unwrap()
        .unwrap()
        .create_task
        .unwrap();
    assert_eq!(frozen.created_at, TimestampMillis(100));
    assert_eq!(frozen.deadline, Some(TimestampMillis(5100)));
    first.create_session = None;
    first.input.input_id = InputId("second-input".into());
    first.input.tid = Tid(format!("{}.second", first.input.sid.0));
    assert!(matches!(
        service.admit(&scope(), first.clone()).await.unwrap(),
        AdmitOutcome::Accepted(_)
    ));
    let second = inbox
        .lookup(&scope(), &first.input.input_id)
        .await
        .unwrap()
        .unwrap()
        .create_task
        .unwrap();
    assert_eq!(second.deadline, Some(TimestampMillis(14000)));
}

#[tokio::test]
async fn concurrent_retry_that_would_overflow_recovers_first_receipt() {
    let store = Arc::new(Recorder::default());
    let inbox = Arc::new(producer(&store));
    let service = Arc::new(WorkerTaskAdmission::new(
        inbox.clone(),
        Arc::new(|| TimestampMillis(0)),
    ));
    let mut first = command();
    first.received_at = Some(TimestampMillis(100));
    first
        .create_session
        .as_mut()
        .unwrap()
        .limits
        .task_timeout_millis = (i64::MAX - 101) as u64;
    let mut late = first.clone();
    late.received_at = Some(TimestampMillis(102));
    // Let the retry observe a missing admission, then commit the original before
    // it validates the (now unrepresentable) deadline for its own timestamp.
    let missing = store.pause_after("document.read", ":admission:", 1);
    let retry = service.clone();
    let retry = tokio::spawn(async move { retry.admit(&scope(), late).await });
    missing.reached().await;
    let winner = service.admit(&scope(), first.clone()).await;
    missing.resume();
    let AdmitOutcome::Accepted(receipt) = winner.unwrap() else {
        panic!("first receipt")
    };
    assert_eq!(retry.await.unwrap(), Ok(AdmitOutcome::Duplicate(receipt)));
    let task = inbox
        .lookup(&scope(), &first.input.input_id)
        .await
        .unwrap()
        .unwrap()
        .create_task
        .unwrap();
    assert_eq!(
        (task.created_at, task.deadline),
        (TimestampMillis(100), Some(TimestampMillis(i64::MAX - 1)))
    );
    assert_eq!(inbox_len(&store).await, 1);
}
