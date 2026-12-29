//! Planned handoff cursor continuity, ownership/acceptance race safety,
//! bounded transient claim retries, and `recover_acquired` retries.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;

use async_trait::async_trait;
use bcs_dist_connector::ConnectorEngine;
use bcs_dist_model::*;
use bcs_service_api::port::dist_runtime::DistRuntimeControlPort;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::dispatch::{
    ClaimOutcome, CommandFeedPort, DispatchClaimRequest, DispatchQueuePort, ResumeOwnedDispatch,
};
use bcs_service_api::port::repo::distributed::ownership::{
    ClaimShard, HandoffOutcome, HandoffRequest, LeaseClaim, ShardClaim, ShardLeasePort, ShardRecord,
};
use bcs_service_api::types::dist_runtime::DrainOutcome;
use bcs_store_api::json::JsonStorePlugin;
use rig::*;
use std::num::NonZeroU32;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

fn members(rig: &mut Rig) -> Arc<Members> {
    let members = Arc::new(Members::default());
    rig.membership = members.clone();
    members
}

#[test]
fn handoff_request_wire_omits_none_resume_cursor_and_defaults_legacy_json() {
    let req = HandoffRequest {
        request_id: RequestId("h1".into()),
        from: partition_claim(0, "conn-a", 1),
        target: instance("conn-b"),
        grace: Duration::from_secs(5),
        resume_cursor: None,
    };
    let wire = serde_json::to_string(&req).unwrap();
    assert!(!wire.contains("resume_cursor"), "None must be omitted on the wire: {wire}");
    let decoded: HandoffRequest = serde_json::from_str(&wire).unwrap();
    assert_eq!(decoded, req);

    let with_cursor = HandoffRequest {
        resume_cursor: Some("1794370950123-4".into()),
        ..req
    };
    let wire_with = serde_json::to_string(&with_cursor).unwrap();
    assert!(wire_with.contains("\"resume_cursor\":\"1794370950123-4\""), "{wire_with}");
    assert_eq!(serde_json::from_str::<HandoffRequest>(&wire_with).unwrap(), with_cursor);
}

#[tokio::test]
async fn planned_handoff_passes_frozen_cursor_and_target_resumes_with_xread_only() {
    let mut rig = Rig::new().await;
    let _members = members(&mut rig);
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = Did("s0042.7f3a9c.b21e.n2.a1".into());
    rig.worker.create_spec(dispatch_spec(&d1)).await;
    rig.worker.create_spec(dispatch_spec(&d2)).await;
    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));
    let id1 = rig.worker.notify_did(&d1).await;

    let source = rig.start();
    until("d1 ended on source", || async {
        rig.store.model.get_json(&layout().disp(&d1).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"] == "ended"
    })
    .await;

    let target = rig.start_as("conn-07");
    until("target ready", || async { target.engine.snapshot().await.unwrap().ready }).await;
    rig.store.clear();

    // Drain source -> hands off partition 0 with resume_cursor = id1.
    let outcome = source.engine.drain(Duration::from_secs(3)).await.unwrap();
    assert_eq!(outcome, DrainOutcome::Drained);
    let sent = rig.peers.requests.lock().unwrap().clone();
    assert_eq!(sent.len(), 1);
    let expected_cursor = format!("{}-{}", id1.major, id1.minor);
    assert_eq!(sent[0].resume_cursor.as_deref(), Some(expected_cursor.as_str()));

    // Target must resume directly via XREAD without XREVRANGE, and process d2 without re-reading d1.
    let _stream2 = rig.agent.start_stream();
    rig.worker.notify_did(&d2).await;
    until("d2 accepted on target", || async {
        rig.store.model.get_json(&layout().disp(&d2).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"] == "accepted"
    })
    .await;
    assert_eq!(rig.store.count("stream.range"), 0, "seeded target skips XREVRANGE");
    assert_eq!(rig.store.count("stream.create_group"), 0);
    assert_eq!(rig.store.count("stream.read_group"), 0);
    assert_eq!(rig.store.count("stream.ack"), 0);
    assert_eq!(rig.store.count("stream.claim_idle"), 0);
    target.task.abort();
}

#[tokio::test]
async fn mid_batch_drain_freezes_handled_cursor_before_unhandled_buffered_entries() {
    let mut rig = Rig::new().await;
    let _members = members(&mut rig);
    rig.config.max_active_calls = 1;
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = Did("s0042.7f3a9c.b21e.n2.a1".into());
    let d3 = Did("s0042.7f3a9c.b21e.n3.a1".into());
    rig.worker.create_spec(dispatch_spec(&d1)).await;
    rig.worker.create_spec(dispatch_spec(&d2)).await;
    rig.worker.create_spec(dispatch_spec(&d3)).await;
    let stream1 = rig.agent.start_stream();
    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));
    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));
    let id1 = rig.worker.notify_did(&d1).await;
    let _id2 = rig.worker.notify_did(&d2).await;
    let _id3 = rig.worker.notify_did(&d3).await;

    // Source fetches all 3 entries on seed, delivers only d1 (max_active_calls = 1),
    // leaving d2 and d3 buffered inside the feed!
    let source = rig.start();
    until("d1 accepted on source", || async {
        rig.store.model.get_json(&layout().disp(&d1).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"] == "accepted"
    })
    .await;
    let target = rig.start_as("conn-07");
    until("target ready", || async { target.engine.snapshot().await.unwrap().ready }).await;

    // Complete d1 right as source drains so source hands off before touching d2/d3.
    let engine = source.engine.clone();
    let drain = tokio::spawn(async move { engine.drain(Duration::from_secs(3)).await });
    tokio::time::sleep(Duration::from_millis(20)).await;
    stream1.send(final_event()).unwrap();
    let outcome = drain.await.unwrap().unwrap();
    assert_eq!(outcome, DrainOutcome::Drained);

    // Cursor passed to target must be id1 (NOT id3), so target receives d2 and d3!
    let sent = rig.peers.requests.lock().unwrap().clone();
    assert_eq!(sent.len(), 1);
    assert_eq!(
        sent[0].resume_cursor.as_deref(),
        Some(format!("{}-{}", id1.major, id1.minor).as_str())
    );

    until("target processed buffered d2 and d3", || async {
        let p2 = rig.store.model.get_json(&layout().disp(&d2).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"].clone();
        let p3 = rig.store.model.get_json(&layout().disp(&d3).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"].clone();
        p2 == "ended" && p3 == "ended"
    })
    .await;
    target.task.abort();
}

#[tokio::test]
async fn duplicate_accept_and_draining_confirmation_never_rewind_or_install_seed() {
    let mut rig = Rig::new().await;
    let _members = members(&mut rig);
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = Did("s0042.7f3a9c.b21e.n2.a1".into());
    rig.worker.create_spec(dispatch_spec(&d1)).await;
    rig.worker.create_spec(dispatch_spec(&d2)).await;
    let id1 = rig.worker.notify_did(&d1).await;
    let id2 = rig.worker.notify_did(&d2).await;

    // Pretend conn-03 owns partition 0 at epoch 1 and hands off to conn-07 at id1.
    let from = rig.owners.set(0, &instance("conn-03"), 1);
    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));
    let target = rig.start_as("conn-07");
    until("target ready", || async { target.engine.snapshot().await.unwrap().ready }).await;

    let offer = HandoffRequest {
        request_id: RequestId("h-dup".into()),
        from,
        target: instance("conn-07"),
        grace: Duration::from_secs(5),
        resume_cursor: Some(format!("{}-{}", id1.major, id1.minor)),
    };
    assert!(matches!(
        target.engine.accept_handoff(offer.clone()).await.unwrap(),
        HandoffOutcome::Accepted(_)
    ));
    // Target processes d2 and advances its handled_cursor to id2.
    until("d2 ended on target", || async {
        rig.store.model.get_json(&layout().disp(&d2).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"] == "ended"
    })
    .await;

    // Duplicate accept with the older seed (id1) MUST NOT rewind target's cursor or re-run d2.
    assert!(matches!(
        target.engine.accept_handoff(offer.clone()).await.unwrap(),
        HandoffOutcome::Accepted(_)
    ));
    settle().await;
    assert_eq!(rig.agent.count("start"), 1, "duplicate accept must not rewind and replay d2");

    // Start a third peer so target can drain and we can verify target forwards id2 (not rewound id1).
    let peer_c = rig.start_as("conn-09");
    until("peer c ready", || async { peer_c.engine.snapshot().await.unwrap().ready }).await;
    let outcome = target.engine.drain(Duration::from_secs(3)).await.unwrap();
    assert_eq!(outcome, DrainOutcome::Drained);
    let forwarded = rig.peers.requests.lock().unwrap().clone();
    assert_eq!(forwarded.len(), 1);
    assert_eq!(
        forwarded[0].resume_cursor.as_deref(),
        Some(format!("{}-{}", id2.major, id2.minor).as_str()),
        "duplicate accept did not rewind handled_cursor"
    );

    // Draining/not-ready confirmation path: re-sending an offer while draining confirms without installing a seed.
    let late_offer = HandoffRequest {
        request_id: RequestId("h-late".into()),
        from: rig.owners.current(ShardId(0)).await.unwrap().unwrap().claim,
        target: instance("conn-07"),
        grace: Duration::from_secs(5),
        resume_cursor: Some("1-0".into()),
    };
    assert_eq!(
        target.engine.accept_handoff(late_offer).await.unwrap(),
        HandoffOutcome::Rejected
    );
    peer_c.task.abort();
}

/// Owner store whose first `current(0)` pauses until released, letting a
/// concurrent `accept_handoff` commit a newer epoch while `own_partition` is
/// still in flight with a stale read.
struct RacingOwners {
    inner: MemoryOwners,
    hold_first_current: AtomicBool,
    entered: tokio::sync::Notify,
    release: tokio::sync::Notify,
}

#[async_trait]
impl ShardLeasePort for RacingOwners {
    async fn claim(&self, req: ClaimShard) -> Result<LeaseClaim, StoreError> {
        self.inner.claim(req).await
    }
    async fn current(&self, shard: ShardId) -> Result<Option<ShardRecord>, StoreError> {
        let snapshot = self.inner.current(shard).await?;
        if shard.0 == 0 && self.hold_first_current.swap(false, Ordering::SeqCst) {
            self.entered.notify_one();
            self.release.notified().await;
            return Ok(snapshot);
        }
        Ok(snapshot)
    }
    async fn handoff(&self, req: HandoffRequest) -> Result<HandoffOutcome, StoreError> {
        self.inner.handoff(req).await
    }
    async fn source_done(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        self.inner.source_done(target, id).await
    }
    async fn clear_handoff(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        self.inner.clear_handoff(target, id).await
    }
}

#[tokio::test]
async fn stale_own_partition_read_cannot_overwrite_concurrent_accepted_handoff_seed() {
    let mut rig = Rig::new().await;
    let members = members(&mut rig);
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = Did("s0042.7f3a9c.b21e.n2.a1".into());
    rig.worker.create_spec(dispatch_spec(&d1)).await;
    rig.worker.create_spec(dispatch_spec(&d2)).await;
    let id1 = rig.worker.notify_did(&d1).await;
    let _id2 = rig.worker.notify_did(&d2).await;

    // conn-03 owns partition 0 at epoch 1 initially.
    let from = rig.owners.set(0, &instance("conn-03"), 1);
    use bcs_service_api::port::repo::distributed::ownership::{MembershipPort, RuntimeRole};
    members
        .register(instance("conn-03"), RuntimeRole::Connector, "http://conn-03.example.test:8080".into(), Duration::from_secs(3))
        .await
        .unwrap();

    let racing = Arc::new(RacingOwners {
        inner: rig.owners.clone(),
        hold_first_current: AtomicBool::new(true),
        entered: tokio::sync::Notify::new(),
        release: tokio::sync::Notify::new(),
    });
    let mut cfg = rig.config.clone();
    cfg.me = instance("conn-07");
    cfg.control_address = "http://conn-07.example.test:8080".into();
    let mut ports = rig.ports();
    ports.partitions = racing.clone();
    let engine = ConnectorEngine::new(cfg, ports).unwrap();
    let looped = engine.clone();
    let task = tokio::spawn(async move { looped.run().await });

    // Wait until conn-07's first `own_partition` has snapshotted the stale epoch-1 record.
    racing.entered.notified().await;
    until("conn-07 ready", || async { engine.snapshot().await.unwrap().ready }).await;

    // Commit a planned handoff to conn-07 (epoch 2) with seed = id1 WHILE stale current() is paused!
    let offer = HandoffRequest {
        request_id: RequestId("race-handoff".into()),
        from,
        target: instance("conn-07"),
        grace: Duration::from_secs(5),
        resume_cursor: Some(format!("{}-{}", id1.major, id1.minor)),
    };
    assert!(matches!(
        engine.accept_handoff(offer).await.unwrap(),
        HandoffOutcome::Accepted(_)
    ));

    // Now release the stale epoch-1 current() read: it MUST NOT drop epoch 2 or wipe out seed = id1!
    rig.store.clear();
    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));
    racing.release.notify_one();

    until("d2 processed via preserved seed", || async {
        rig.store.model.get_json(&layout().disp(&d2).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"] == "ended"
    })
    .await;
    // d1 was before seed id1, so it must NOT have been claimed or started!
    assert_eq!(
        rig.store.model.get_json(&layout().disp(&d1).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"],
        "created"
    );
    assert_eq!(rig.store.count("stream.range"), 0, "handoff seed was preserved across stale current()");
    task.abort();
}

/// Queue wrapper that fails `claim_with_start` a scripted number of times and
/// can also fail `held_in` once to verify recovery retries.
struct FlakyQueue {
    inner: Arc<dyn DispatchQueuePort>,
    fail_claims_left: AtomicUsize,
    claim_calls: AtomicUsize,
    fail_held_in_left: AtomicUsize,
    held_in_calls: Mutex<Vec<u32>>,
}

#[async_trait]
impl DispatchQueuePort for FlakyQueue {
    fn command_partitions(&self) -> u32 { self.inner.command_partitions() }
    fn partition_of(&self, did: &Did) -> u32 { self.inner.partition_of(did) }
    async fn claim(&self, request: DispatchClaimRequest) -> Result<ClaimOutcome, StoreError> {
        self.claim_calls.fetch_add(1, Ordering::SeqCst);
        if self.fail_claims_left.fetch_update(Ordering::SeqCst, Ordering::SeqCst, |n| n.checked_sub(1)).is_ok() {
            return Err(StoreError::NotApplied { code: "transient_blip".into() });
        }
        self.inner.claim(request).await
    }
    async fn resume_owned(&self, request: ResumeOwnedDispatch) -> Result<ClaimOutcome, StoreError> {
        self.inner.resume_owned(request).await
    }
    async fn notifications(&self, pool: PoolId, me: Instance) -> Result<Box<dyn CommandFeedPort>, StoreError> {
        self.inner.notifications(pool, me).await
    }
    async fn held_in(&self, pool: &PoolId, partition: u32, limit: NonZeroU32) -> Result<Vec<Did>, StoreError> {
        self.held_in_calls.lock().unwrap().push(partition);
        if self.fail_held_in_left.fetch_update(Ordering::SeqCst, Ordering::SeqCst, |n| n.checked_sub(1)).is_ok() {
            return Err(StoreError::NotApplied { code: "held_in_blip".into() });
        }
        self.inner.held_in(pool, partition, limit).await
    }
}

#[tokio::test]
async fn transient_claim_errors_retry_locally_and_sustained_error_holds_cursor() {
    let mut rig = Rig::new().await;
    let _members = members(&mut rig);
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = Did("s0042.7f3a9c.b21e.n2.a1".into());
    rig.worker.create_spec(dispatch_spec(&d1)).await;
    rig.worker.create_spec(dispatch_spec(&d2)).await;
    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));
    rig.worker.notify_did(&d1).await;

    let mut ports = rig.ports();
    let flaky = Arc::new(FlakyQueue {
        inner: ports.queue.clone(),
        fail_claims_left: AtomicUsize::new(2), // succeeds on 3rd attempt
        claim_calls: AtomicUsize::new(0),
        fail_held_in_left: AtomicUsize::new(0),
        held_in_calls: Mutex::new(Vec::new()),
    });
    ports.queue = flaky.clone();
    let engine = ConnectorEngine::new(rig.config.clone(), ports).unwrap();
    let looped = engine.clone();
    let task = tokio::spawn(async move { looped.run().await });

    until("d1 recovered on 3rd local attempt", || async {
        rig.store.model.get_json(&layout().disp(&d1).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"] == "ended"
    })
    .await;
    assert_eq!(flaky.claim_calls.load(Ordering::SeqCst), 3);

    // Now inject 5 failures (> bounded 3 attempts) for d2: must stop at 3 attempts and NOT advance cursor past d2.
    flaky.fail_claims_left.store(5, Ordering::SeqCst);
    let id1 = layout().command(&pool(), 0).unwrap();
    let last_entries = bcs_store_api::stream::StreamStorePlugin::range(
        &rig.store.model,
        &id1,
        std::ops::Bound::Unbounded,
        std::ops::Bound::Unbounded,
        NonZeroU32::MIN,
        true,
    )
    .await
    .unwrap();
    let id1_str = format!("{}-{}", last_entries.entries[0].id.major, last_entries.entries[0].id.minor);
    rig.worker.notify_did(&d2).await;
    until("bounded retries exhausted for d2", || async {
        flaky.claim_calls.load(Ordering::SeqCst) >= 6
    })
    .await;
    settle().await;
    assert_eq!(flaky.claim_calls.load(Ordering::SeqCst), 6, "bounded to 3 attempts per hint");

    let target = rig.start_as("conn-07");
    until("target ready", || async { target.engine.snapshot().await.unwrap().ready }).await;
    let outcome = engine.drain(Duration::from_secs(3)).await.unwrap();
    assert_eq!(outcome, DrainOutcome::Drained);
    let sent = rig.peers.requests.lock().unwrap().clone();
    assert_eq!(
        sent[0].resume_cursor.as_deref(),
        Some(id1_str.as_str()),
        "failed d2 must not advance handled_cursor"
    );
    task.abort();
    target.task.abort();
}

#[tokio::test]
async fn recover_acquired_retries_remaining_partitions_after_free_zero_and_held_in_error() {
    let mut rig = Rig::new().await;
    rig.partitions = 2;
    rig.config.max_active_calls = 1;
    let members = members(&mut rig);
    let streams = bcs_dist_store::command::CommandStreams::new(NonZeroU32::new(2).unwrap());
    rig.worker = WorkerFixture { store: rig.store.clone(), streams };

    let mut d0 = None;
    let mut d1 = None;
    for n in 0..30 {
        let candidate = Did(format!("s0042.7f3a9c.b21e.n{n}.a1"));
        match streams.partition_of(&candidate) {
            0 if d0.is_none() => d0 = Some(candidate),
            1 if d1.is_none() => d1 = Some(candidate),
            _ => {}
        }
    }
    let (d0, d1) = (d0.unwrap(), d1.unwrap());
    rig.worker.create_spec(dispatch_spec(&d0)).await;
    rig.worker.create_spec(dispatch_spec(&d1)).await;

    // Dead owner conn-07 held one call in partition 0 and one call in partition 1 (no stream hints posted!).
    let q = queue_owned(&rig.store, members.clone(), Arc::new(rig.owners.clone()), rig.board_config());
    for (p, d) in [(0, &d0), (1, &d1)] {
        let proof = rig.owners.set(p, &instance("conn-07"), 1);
        let outcome = q
            .claim(DispatchClaimRequest {
                did: d.clone(),
                me: instance("conn-07"),
                request_id: RequestId(format!("seed-{p}")),
                partition: Some(proof),
            })
            .await
            .unwrap();
        assert!(matches!(outcome, ClaimOutcome::Acquired(_)));
    }
    members.kill("conn-07");

    // Fail the very first held_in call once, AND constrain capacity to 1 so the
    // second partition hits `free == 0` and must retry once the first call ends!
    let mut ports = rig.ports();
    let flaky = Arc::new(FlakyQueue {
        inner: ports.queue.clone(),
        fail_claims_left: AtomicUsize::new(0),
        claim_calls: AtomicUsize::new(0),
        fail_held_in_left: AtomicUsize::new(1),
        held_in_calls: Mutex::new(Vec::new()),
    });
    ports.queue = flaky.clone();
    let first_stream = rig.agent.start_stream();
    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));
    let engine = ConnectorEngine::new(rig.config.clone(), ports).unwrap();
    let looped = engine.clone();
    let task = tokio::spawn(async move { looped.run().await });

    // One of the two calls is recovered first (filling max_active_calls = 1).
    until("first recovered call accepted", || async { rig.agent.count("start") == 1 }).await;
    // Complete the first call -> capacity frees up -> second partition's pending recovery retries automatically!
    first_stream.send(final_event()).unwrap();
    until("both partitions recovered and ended", || async {
        let p0 = rig.store.model.get_json(&layout().disp(&d0).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"].clone();
        let p1 = rig.store.model.get_json(&layout().disp(&d1).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"].clone();
        p0 == "ended" && p1 == "ended"
    })
    .await;
    assert_eq!(rig.agent.count("start"), 2);
    task.abort();
}

#[tokio::test]
async fn not_ready_confirmation_path_confirms_without_installing_seed_and_malformed_seed_is_ignored() {
    let mut rig = Rig::new().await;
    let _members = members(&mut rig);
    let d1 = did();
    rig.worker.create_spec(dispatch_spec(&d1)).await;
    let _id1 = rig.worker.notify_did(&d1).await;

    // Pre-commit handoff to conn-07 in the owner store before conn-07 is ready.
    let from = rig.owners.set(0, &instance("conn-03"), 1);
    let offer = HandoffRequest {
        request_id: RequestId("pre-committed".into()),
        from,
        target: instance("conn-07"),
        grace: Duration::from_secs(5),
        resume_cursor: Some("99999999999999-0".into()),
    };
    let HandoffOutcome::Accepted(committed) = rig.owners.handoff(offer.clone()).await.unwrap() else {
        panic!("pre-commit failed");
    };

    // Build conn-07 without starting `run()` (`ready == false`).
    let mut cfg = rig.config.clone();
    cfg.me = instance("conn-07");
    cfg.control_address = "http://conn-07.example.test:8080".into();
    let engine = ConnectorEngine::new(cfg, rig.ports()).unwrap();

    // Confirmation path returns Accepted(committed) without installing the bogus seed.
    assert_eq!(
        engine.accept_handoff(offer).await.unwrap(),
        HandoffOutcome::Accepted(committed)
    );
    assert_eq!(engine.capacity().owned_partitions, 0, "confirmation path must not install ownership/seed");

    // Also verify a malformed/implausibly-ahead cursor on a live accept commits ownership
    // and safely falls back to tail seeding so d1 is still processed.
    let from_2 = rig.owners.set(0, &instance("conn-03"), 5);
    let malformed_offer = HandoffRequest {
        request_id: RequestId("malformed-seed".into()),
        from: from_2,
        target: instance("conn-07"),
        grace: Duration::from_secs(5),
        resume_cursor: Some("not-a-valid-cursor".into()),
    };
    let looped = engine.clone();
    let task = tokio::spawn(async move { looped.run().await });
    until("conn-07 ready", || async { engine.snapshot().await.unwrap().ready }).await;
    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));
    assert!(matches!(
        engine.accept_handoff(malformed_offer).await.unwrap(),
        HandoffOutcome::Accepted(_)
    ));
    until("d1 processed via tail-seed fallback", || async {
        rig.store.model.get_json(&layout().disp(&d1).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"] == "ended"
    })
    .await;
    task.abort();
}

/// Owner store that commits `handoff()` to `inner` immediately, notifies
/// `committed`, and then pauses before returning the `Accepted` response so
/// `own_partition()` observes the newly committed target claim first.
struct DelayedHandoffReplyOwners {
    inner: MemoryOwners,
    hold_next_handoff: AtomicBool,
    committed: tokio::sync::Notify,
    release_reply: tokio::sync::Notify,
}

#[async_trait]
impl ShardLeasePort for DelayedHandoffReplyOwners {
    async fn claim(&self, req: ClaimShard) -> Result<LeaseClaim, StoreError> {
        self.inner.claim(req).await
    }
    async fn current(&self, shard: ShardId) -> Result<Option<ShardRecord>, StoreError> {
        self.inner.current(shard).await
    }
    async fn handoff(&self, req: HandoffRequest) -> Result<HandoffOutcome, StoreError> {
        let outcome = self.inner.handoff(req).await?;
        if self.hold_next_handoff.swap(false, Ordering::SeqCst) {
            self.committed.notify_one();
            self.release_reply.notified().await;
        }
        Ok(outcome)
    }
    async fn source_done(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        self.inner.source_done(target, id).await
    }
    async fn clear_handoff(&self, target: &ShardClaim, id: &RequestId) -> Result<bool, StoreError> {
        self.inner.clear_handoff(target, id).await
    }
}

#[tokio::test]
async fn ownership_discovery_before_handoff_reply_preserves_seed_without_rewinding() {
    let mut rig = Rig::new().await;
    let members = members(&mut rig);
    let d1 = Did("s0042.7f3a9c.b21e.n1.a1".into());
    let d2 = did(); // n2 — matches `disp_key()` used by `ScriptedAgent::log`
    let d3 = Did("s0042.7f3a9c.b21e.n3.a1".into());
    rig.worker.create_spec(dispatch_spec(&d1)).await;
    rig.worker.create_spec(dispatch_spec(&d2)).await;
    rig.worker.create_spec(dispatch_spec(&d3)).await;
    let id1 = rig.worker.notify_did(&d1).await;
    let _id2 = rig.worker.notify_did(&d2).await;

    // conn-03 owns partition 0 at epoch 1 initially.
    let from = rig.owners.set(0, &instance("conn-03"), 1);
    use bcs_service_api::port::repo::distributed::ownership::{MembershipPort, RuntimeRole};
    members
        .register(
            instance("conn-03"),
            RuntimeRole::Connector,
            "http://conn-03.example.test:8080".into(),
            Duration::from_secs(3),
        )
        .await
        .unwrap();

    let delayed = Arc::new(DelayedHandoffReplyOwners {
        inner: rig.owners.clone(),
        hold_next_handoff: AtomicBool::new(true),
        committed: tokio::sync::Notify::new(),
        release_reply: tokio::sync::Notify::new(),
    });
    // Use `initial_tail_replay = 0`: if `own_partition()` lost the seed and
    // installed `seed = None`, the feed would start at pure tail (`id2`) and
    // skip `d2` completely.
    let mut board = rig.board_config();
    board.initial_tail_replay = 0;
    let mut cfg = rig.config.clone();
    cfg.me = instance("conn-07");
    cfg.control_address = "http://conn-07.example.test:8080".into();
    cfg.peer_timeout = Duration::from_secs(1);
    let mut ports = rig.ports();
    ports.partitions = delayed.clone();
    ports.queue = Arc::new(queue_owned(
        &rig.store,
        members.clone(),
        delayed.clone(),
        board,
    ));
    let engine = ConnectorEngine::new(cfg, ports).unwrap();
    rig.peers.add(&engine, "conn-07");
    let looped = engine.clone();
    let task = tokio::spawn(async move { looped.run().await });
    until("conn-07 ready", || async { engine.snapshot().await.unwrap().ready }).await;
    rig.store.clear();

    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));
    rig.agent.on_start(Reply::Completed(Payload::Inline(serde_json::json!({"state": "completed"}))));

    let offer = HandoffRequest {
        request_id: RequestId("handoff-discovery-first".into()),
        from,
        target: instance("conn-07"),
        grace: Duration::from_secs(5),
        resume_cursor: Some(format!("{}-{}", id1.major, id1.minor)),
    };
    let acceptor = engine.clone();
    let accept_task = tokio::spawn(async move { acceptor.accept_handoff(offer).await });

    // Wait until the handoff is committed in the store while `receive_handoff`
    // is still blocked awaiting the store response.
    delayed.committed.notified().await;

    // `own_partition()` discovers epoch 2 first and must preserve `id1`, so
    // `d2` is delivered via XREAD without `XREVRANGE` and `d1` is not replayed.
    until("d2 processed before handoff reply returned", || async {
        rig.store.model.get_json(&layout().disp(&d2).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"] == "ended"
    })
    .await;
    assert_eq!(
        rig.store.model.get_json(&layout().disp(&d1).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"],
        "created",
        "entries at or before the handoff seed must not be replayed"
    );
    assert_eq!(
        rig.store.count("stream.range"),
        0,
        "staged handoff seed must avoid XREVRANGE tail fallback"
    );
    assert!(!accept_task.is_finished(), "receive_handoff is still awaiting reply");

    // Process one more hint (`d3`) so `handled_cursor` advances to `id3` before
    // the delayed handoff reply arrives.
    let id3 = rig.worker.notify_did(&d3).await;
    until("d3 processed before handoff reply returned", || async {
        rig.store.model.get_json(&layout().disp(&d3).unwrap()).await.unwrap().unwrap()
            .value["execution"]["phase"] == "ended"
    })
    .await;

    // Now release the delayed `partitions.handoff()` response: `receive_handoff`
    // finishes cleanly and must NOT rewind the active assignment back to `id1`.
    delayed.release_reply.notify_one();
    assert!(matches!(
        accept_task.await.unwrap().unwrap(),
        HandoffOutcome::Accepted(_)
    ));
    settle().await;
    assert_eq!(rig.agent.count("start"), 2, "late handoff reply must not rewind and replay d2/d3");

    // Retire conn-03, drain conn-07 to conn-09, and confirm it forwards `id3` (not rewound `id1`).
    members.kill("conn-03");
    let peer_c = rig.start_as("conn-09");
    until("peer c ready", || async { peer_c.engine.snapshot().await.unwrap().ready }).await;
    let outcome = engine.drain(Duration::from_secs(3)).await.unwrap();
    assert_eq!(outcome, DrainOutcome::Drained);
    let forwarded = rig.peers.requests.lock().unwrap().clone();
    assert_eq!(forwarded.len(), 1);
    assert_eq!(
        forwarded[0].resume_cursor.as_deref(),
        Some(format!("{}-{}", id3.major, id3.minor).as_str()),
        "handled_cursor must remain at id3 after delayed handoff reply"
    );
    task.abort();
    peer_c.task.abort();
}
