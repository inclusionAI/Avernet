//! A later turn of a long session: submit, read and subscribe must not depend
//! on the output earlier turns left in the shared `ev(sid)` stream.
use super::*;
use bcs_dist_store::task_feed::{StoreTaskFeed, TaskFeedStores};
use bcs_store_api::stream::{AppendId, StreamId, StreamStorePlugin};
use std::collections::BTreeMap;

fn feed_gateway(ports: &Ports) -> DistGateway {
    let feed = StoreTaskFeed::new(TaskFeedStores {
        documents: ports.model.clone(),
        streams: ports.stream.clone(),
        blobs: ports.blobs.clone(),
        results: ports.results.clone(),
    }, Arc::new(bcs_dist_projection::OutputProjectionService), common::layout(), Default::default()).unwrap();
    let core = DistGatewayCore::new(
        Arc::new(bcs_dist_worker::WorkerTaskAdmission::new(ports.inbox.clone(), Arc::new(|| TimestampMillis(common::NOW)))),
        Arc::new(bcs_dist_worker::WorkerOutputReader::new(
            Arc::new(feed), ports.blobs.clone(), Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
        )),
        ports.sessions.clone(),
    );
    DistGateway::new(Arc::new(core), Arc::new(Groups::default()), DistGatewayConfig::new(64)).unwrap()
}

/// What the Worker's stream append leaves behind; the task document is untouched.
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

fn turn(id: &str, sid: &Sid) -> SubmitInput {
    SubmitInput { session: Some(sid.clone()), ..message(id, "next") }
}

#[tokio::test]
async fn a_later_turn_is_readable_and_followable_after_320_events_of_earlier_turns() {
    const HISTORY: u64 = 320;
    let ports = ports();
    let gateway = feed_gateway(&ports);
    let first = gateway.submit(&me(), message("turn-1", "hello")).await.unwrap();
    let sid = first.sid.clone();
    append(&ports, &sid, status_event(&first.tid.0, eid(1, 1), TaskStatus::Working)).await;
    for commit in 2..=HISTORY {
        append(&ports, &sid, text_event(&first.tid.0, eid(commit, 1), "earlier")).await;
    }

    let second = gateway.submit(&me(), turn("turn-2", &sid)).await.unwrap();
    assert_eq!(second.sid, sid);
    assert_ne!(second.tid, first.tid);
    let view = gateway.get_task(&me(), &grp(), &second.tid).await.unwrap();
    assert_eq!(view.content.status, TaskStatus::Submitted);

    // Subscribe right after submit, before the Worker published anything.
    let mut stream = snapshot_stream(&gateway, &second.tid).await;
    let TaskStreamItem::Snapshot { view, cursor: Some(_) } = next(&mut stream).await else {
        panic!("expected a snapshot with a cursor");
    };
    assert_eq!(view.content.status, TaskStatus::Submitted);
    assert_eq!(view.covered_through, None);
    append(&ports, &sid, status_event(&second.tid.0, eid(HISTORY + 1, 1), TaskStatus::Working)).await;
    append(&ports, &sid, text_event(&second.tid.0, eid(HISTORY + 2, 1), "answer")).await;
    let mut delivered = Vec::new();
    while delivered.len() < 2 {
        let TaskStreamItem::Events { events, .. } = next(&mut stream).await else { panic!("expected events") };
        delivered.extend(events.into_iter().map(|event| event.id));
    }
    assert_eq!(delivered, [eid(HISTORY + 1, 1), eid(HISTORY + 2, 1)]);

    // PublishWorking appends before it updates the task document. A turn whose
    // first event is in the stream while its document is still Submitted must
    // show that event, not start after it.
    let third = gateway.submit(&me(), turn("turn-3", &sid)).await.unwrap();
    append(&ports, &sid, status_event(&third.tid.0, eid(HISTORY + 3, 1), TaskStatus::Working)).await;
    let mut stream = snapshot_stream(&gateway, &third.tid).await;
    let TaskStreamItem::Snapshot { view, cursor: Some(_) } = next(&mut stream).await else {
        panic!("expected a snapshot with a cursor");
    };
    assert_eq!(view.content.status, TaskStatus::Working);
    assert_eq!(view.covered_through, Some(eid(HISTORY + 3, 1)));
    append(&ports, &sid, text_event(&third.tid.0, eid(HISTORY + 4, 1), "answer")).await;
    let TaskStreamItem::Events { events, .. } = next(&mut stream).await else { panic!("expected events") };
    assert_eq!(events[0].id, eid(HISTORY + 4, 1));
}
