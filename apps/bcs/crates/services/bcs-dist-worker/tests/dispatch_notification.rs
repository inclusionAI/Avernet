#![allow(clippy::unwrap_used, reason = "native dispatch notification regression")]
mod lifecycle_support;
mod processor_support;
mod support;
#[path = "supervisor_support/slow_documents.rs"]
mod slow_documents;

use bcs_dist_model::*;
use bcs_dist_store::dispatch::{DispatchConfig, DispatchStores, StoreDispatch};
use bcs_service_api::port::repo::distributed::dispatch::DispatchControlPort;
use bcs_store_api::stream::{ReadOptions, StreamRead, StreamStorePlugin};
use lifecycle_support::*;
use processor_support::Fixture;
use std::{num::NonZeroU32, sync::Arc, time::Duration};

#[tokio::test(start_paused = true)]
async fn committed_dispatch_notifies_connector_with_document_io_above_fifty_millis() {
    let runner = Runner::new(Mode::Interaction);
    let f = Fixture::new(runner.clone()).await;
    let config = DispatchConfig::default();
    let dispatch = Arc::new(StoreDispatch::new(
        DispatchStores {
            scan_budget: f.scan_budget.clone(),
            documents: Arc::new(slow_documents::SlowDocuments {
                inner: f.model.clone(),
                delay: Duration::from_millis(80),
            }),
            streams: f.model.clone(),
            index: f.model.clone(),
            membership: f.coordination.clone(),
        },
        f.layout.clone(),
        config.clone(),
    ).unwrap());
    let processor = processor_with_dispatch(
        &f, runner, f.publisher.clone(), f.archive.clone(), dispatch.clone(),
    );
    let tid = f.admit_for(session(), "slow-notification").await;
    f.warm().await;
    // No supervisor is running: this must be the immediate post-commit hint,
    // not a later full-topology recovery scan hiding a canceled notification.
    until_status(&f, &processor, &tid, TaskStatus::InputRequired).await;
    let did = dispatch_id(&tid);
    assert!(dispatch.get(&did).await.unwrap().is_some(), "durable dispatch missing");
    let key = f.layout.command(&PoolId("pool".into()), config.command_streams.partition_of(&did)).unwrap();
    let hints = f.model.read(
        &[StreamRead { key, after: None }],
        ReadOptions { max_entries: NonZeroU32::new(10).unwrap(), block: None },
    ).await.unwrap();
    assert!(hints.iter().flat_map(|b| &b.page.entries)
        .any(|e| e.fields.values().any(|value| value == did.0.as_bytes())),
        "committed dispatch never reached the Connector command stream");
}

mod notification_support;

#[tokio::test(start_paused = true)]
async fn notification_timeout_does_not_retry_committed_creation_or_block_following_effects() {
    use notification_support::DelayedNotification;
    use std::sync::atomic::{AtomicUsize, Ordering};
    let runner = Runner::new(Mode::Interaction);
    let f = Fixture::new(runner.clone()).await;
    let hints = Arc::new(StoreDispatch::new(
        DispatchStores {
            scan_budget: f.scan_budget.clone(),
            documents: Arc::new(slow_documents::SlowDocuments {
                inner: f.model.clone(),
                delay: Duration::from_secs(10),
            }),
            streams: f.model.clone(),
            index: f.model.clone(),
            membership: f.coordination.clone(),
        }, f.layout.clone(), DispatchConfig::default(),
    ).unwrap());
    let dispatch = Arc::new(DelayedNotification {
        inner: f.dispatch.clone(), hints, creates: AtomicUsize::new(0),
        creation_delay: Duration::from_millis(120),
    });
    use bcs_dist_worker::{ProcessorConfig, ProcessorPorts, WorkerProcessor};
    use bcs_dist_store::inbox::{Clock, StoreAdmissionControl};
    let processor = WorkerProcessor::new(f.runtime.clone(), ProcessorPorts {
        scan_budget: f.scan_budget.clone(), control: f.control.clone(),
        admission: Arc::new(StoreAdmissionControl::new((*f.inbox).clone(), f.feed.clone())),
        runner, projection: Arc::new(bcs_dist_projection::OutputProjectionService),
        tasks: f.feed.clone(), output: f.publisher.clone(), blobs: f.blobs.clone(),
        results: f.archive.clone(), dispatch: dispatch.clone(),
        now: { let clock = f.clock.clone(); Arc::new(move || clock.now()) },
    }, ProcessorConfig {
        request_timeout: Duration::from_millis(200), ..ProcessorConfig::default()
    }, PoolId("pool".into())).unwrap();
    let tid = f.admit_for(session(), "notification-timeout").await;
    f.warm().await;
    let mut longest = Duration::ZERO;
    for _ in 0..160 {
        let start = tokio::time::Instant::now();
        drive(&f, &processor, 1).await;
        longest = longest.max(start.elapsed());
        if f.snapshot(&tid).await.content.status == TaskStatus::InputRequired { break; }
    }
    assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::InputRequired);
    // Creation spends 120ms of the 200ms effect budget. Native notify's
    // 500ms timeout must not win, nor may notification restart a fresh 200ms.
    assert!(longest >= Duration::from_millis(200));
    assert!(longest < Duration::from_millis(250), "hint restarted or exceeded the shared deadline: {longest:?}");
    assert!(f.dispatch.get(&dispatch_id(&tid)).await.unwrap().is_some());
    drive(&f, &processor, 10).await;
    assert_eq!(dispatch.creates.load(Ordering::SeqCst), 1, "hint failure replayed confirmed creation");
}

#[tokio::test(start_paused = true)]
async fn durable_creation_seeds_the_slot_without_a_followup_runner_input() {
    let f = Fixture::new(Runner::new(Mode::Wait)).await;
    let tid = f.admit_for(session(), "seed-cache").await;
    f.warm().await;
    for _ in 0..80 {
        f.step().await.unwrap();
        let created = f.dispatch.get(&dispatch_id(&tid)).await.unwrap().is_some();
        let cached = f.processor.observations().await.unwrap().cached_dispatch_specs;
        if created {
            assert_eq!(cached, 1, "seed from confirmed creation, not the first later input");
            return;
        }
        assert_eq!(cached, 0, "speculative create must not seed the cache");
    }
    panic!("dispatch not created");
}
