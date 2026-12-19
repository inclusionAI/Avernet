use super::*;
use bcs_dist_store::task_feed::{StoreTaskFeed, TaskFeedStores};
use bcs_store_api::stream::{AppendId, StreamId, StreamStorePlugin};
use std::collections::BTreeMap;

pub(super) async fn admitted(ports: &Ports, receipt: &AdmissionReceipt) -> HopMetadata {
    let scope = TaskScope { tenant: me().tenant, principal: PrincipalId("bot:pa-001".into()) };
    let stored = ports.inbox.lookup(&scope, &receipt.input_id).await.unwrap().unwrap();
    assert!(stored.input.hop.enqueued_at_ms > 0);
    stored.input.hop
}

async fn append(ports: &Ports, sid: &Sid, event: OutputEvent) {
    let key = common::layout().ev(sid).unwrap();
    let effect = EffectId { sid: sid.clone(), commit: event.id.commit, index: event.id.index };
    let fields = BTreeMap::from([
        ("event".into(), serde_json::to_vec(&event).unwrap()),
        ("effect".into(), serde_json::to_vec(&effect).unwrap()),
    ]);
    let id = StreamId { major: event.id.commit.0, minor: u64::from(event.id.index.get()) };
    ports.model.append(&key, AppendId::Explicit(id), &fields).await.unwrap();
}

async fn mixed_page_events(stream: &mut TaskSubscription) -> Vec<FormattedOutputEvent> {
    let expected = [eid(2, 1), eid(3, 1), eid(4, 1)];
    let mut collected = Vec::new();
    // A single storage read can be delivered across several subscription items.
    for _ in &expected {
        let TaskStreamItem::Events { events, .. } = next(stream).await else { panic!("expected events") };
        collected.extend(events);
        if collected.len() >= expected.len() {
            break;
        }
    }
    assert_eq!(collected.iter().map(|event| event.id).collect::<Vec<_>>(), expected);
    collected
}

#[tokio::test]
async fn a_mixed_page_times_only_live_rows_at_the_same_read_boundary() {
    for block in [None, Some(Duration::from_secs(1))] {
        mixed_page_timing(block).await;
    }
}

async fn mixed_page_timing(block: Option<Duration>) {
    let ports = ports();
    let feed = StoreTaskFeed::new(TaskFeedStores {
        documents: ports.model.clone(),
        streams: ports.stream.clone(),
        blobs: ports.blobs.clone(),
        results: ports.results.clone(),
    }, Arc::new(bcs_dist_projection::OutputProjectionService), common::layout(), Default::default()).unwrap();
    let feed = feed.with_follow_budget(bcs_dist_store::task_feed::FollowBudget::new(2).unwrap(), block).unwrap();
    let core = DistGatewayCore::new(
        Arc::new(bcs_dist_worker::WorkerTaskAdmission::new(ports.inbox.clone(), Arc::new(|| TimestampMillis(common::NOW)))),
        Arc::new(bcs_dist_worker::WorkerOutputReader::new(
            Arc::new(feed), ports.blobs.clone(), Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
        )),
        ports.sessions.clone(),
    );
    let gateway = DistGateway::new(Arc::new(core), Arc::new(Groups::default()), DistGatewayConfig::new(64)).unwrap();
    let receipt = gateway.submit(&me(), message("live", "hello")).await.unwrap();
    let tid = &receipt.tid;
    append(&ports, &receipt.sid, status_event(&tid.0, eid(1, 1), TaskStatus::Working)).await;
    let mut thinking = text_event(&tid.0, eid(2, 1), "prior");
    let OutputBody::Artifact { class, .. } = &mut thinking.body else { panic!() };
    *class = OutputClass::Thinking;
    append(&ports, &receipt.sid, thinking).await;
    let mut stream = snapshot_stream(&gateway, tid).await;
    let TaskStreamItem::Snapshot { cursor: Some(cursor), .. } = next(&mut stream).await else { panic!() };
    let hop = HopMetadata::new(4000, Some("worker".into()));
    for sequence in [3, 4] {
        let mut event = text_event(&tid.0, eid(sequence, 1), "live");
        event.hop = hop.clone();
        append(&ports, &receipt.sid, event).await;
    }
    let events = mixed_page_events(&mut stream).await;
    assert_eq!(events[0].read_at_ms, None);
    assert_eq!(events[1].hop, hop);
    assert_eq!(events[2].hop, hop);
    assert!(events[1].read_at_ms.is_some());
    assert_eq!(events[1].read_at_ms, events[2].read_at_ms);
    let mut replay = gateway.subscribe(&me(), SubscribeTask {
        target: grp(), tid: tid.clone(), mode: SubscribeMode::Resume(cursor),
    }).await.unwrap();
    assert!(matches!(next(&mut replay).await, TaskStreamItem::ResumeAccepted { .. }));
    let events = mixed_page_events(&mut replay).await;
    assert!(events.iter().all(|event| event.read_at_ms.is_none()));
}
