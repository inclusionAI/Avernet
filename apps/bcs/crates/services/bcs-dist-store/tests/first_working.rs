#![allow(clippy::unwrap_used, reason = "real store replay and retention tests")]
mod common;
mod task_feed_support;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::IdempotentWrite, session::*, task_feed::*};
use bcs_store_api::{document::DocumentStorePlugin, stream::*};
use common::*;
use std::{collections::BTreeMap, num::NonZeroU32, ops::Bound};
use task_feed_support::*;

async fn working(f: &Fixture) -> PublishCommittedWorking {
    working_after(f, None).await
}

async fn working_after(f: &Fixture, previous: Option<EventId>) -> PublishCommittedWorking {
    let mut snapshot = task();
    snapshot.source_commit = CommitSeq(3);
    snapshot.content.status = TaskStatus::Working;
    let event = OutputEvent {
        hop: HopMetadata::new(1100, Some("trace-a".into())),
        tid: snapshot.tid.clone(),
        id: event_id(3, 1),
        body: OutputBody::Status {
            status: TaskStatus::Working,
            detail: Default::default(),
        },
    };
    snapshot.snapshot_event_id = Some(event.id);
    let kind = EffectKind::PublishWorking {
        previous,
        event: event.clone(),
        snapshot: snapshot.clone(),
    };
    let source = f.commit(3, vec![kind]).await.remove(0);
    PublishCommittedWorking {
        source,
        previous,
        event,
        snapshot,
    }
}

#[tokio::test]
async fn an_existing_session_event_prevents_an_unrelated_first_working_append() {
    let f = Fixture::new().await;
    let r = working(&f).await;
    let key = f.layout.ev(&r.snapshot.sid).unwrap();
    f.storage.append(&key, AppendId::Explicit(StreamId { major: 1, minor: 1 }),
        &BTreeMap::from([("old".into(), vec![1])])).await.unwrap();
    assert!(f.feed.publish_working(r.clone()).await.is_err());
    assert_eq!(f.feed.load_snapshot(&scope(), &r.event.tid).await.unwrap().unwrap().content.status,
        TaskStatus::Submitted);
}

#[tokio::test]
async fn a_committed_but_uncovered_or_identity_changing_snapshot_cannot_start_output() {
    for mismatch in ["cursor", "deadline", "display"] {
        let f = Fixture::new().await;
        let mut r = working(&f).await;
        match mismatch {
            "cursor" => r.snapshot.snapshot_event_id = None,
            "deadline" => r.snapshot.deadline = Some(TimestampMillis(99)),
            _ => r.snapshot.content.snapshot = hello_snapshot(3, r.event.id).content.snapshot,
        }
        let kind = EffectKind::PublishWorking {
            previous: None,
            event: r.event.clone(),
            snapshot: r.snapshot.clone(),
        };
        r.source = f.commit(3, vec![kind]).await.remove(0);
        assert!(
            f.feed.publish_working(r.clone()).await.is_err(),
            "{mismatch}"
        );
        let key = f.layout.task(&r.snapshot.tid).unwrap();
        let stored = f.storage.read_document(&key).await.unwrap().unwrap();
        assert!(stored.value.get("first_working_receipt").is_none());
        let stream = f.storage.range(&f.layout.ev(&r.snapshot.sid).unwrap(), Bound::Unbounded,
            Bound::Unbounded, NonZeroU32::MIN, false).await.unwrap();
        assert!(stream.entries.is_empty());
    }
}

#[tokio::test]
async fn working_after_a_committed_predecessor_recovers_every_interrupted_write() {
    for fail_at in 1..=2 {
        let f = Fixture::new().await;
        let feed = &f.feed;
        let previous = OutputEvent {
            hop: Default::default(),
            tid: task().tid,
            id: event_id(2, 1),
            body: OutputBody::Status { status: TaskStatus::Submitted, detail: Default::default() },
        };
        let source = f.commit(2, vec![EffectKind::AppendEvents {
            previous: None,
            events: vec![previous.clone()],
        }]).await.remove(0);
        assert_eq!(feed.append(AppendCommittedEvents {
            source,
            previous: None,
            events: vec![previous.clone()],
        }).await.unwrap(), AppendOutcome::Appended);
        let working = working_after(&f, Some(previous.id)).await;
        f.storage.clear();
        f.storage.fail_write(fail_at);
        assert!(feed.publish_working(working.clone()).await.is_err());
        let mut replay = working.clone();
        replay.event.hop = HopMetadata::new(9000, Some("retry".into()));
        assert!(matches!(f.reopen().publish_working(replay).await.unwrap(),
            IdempotentWrite::Applied | IdempotentWrite::AlreadyApplied));
        assert_eq!(f.feed.load_snapshot(&scope(), &working.event.tid).await.unwrap().unwrap(), working.snapshot);
        let events = f.storage.range(
            &f.layout.ev(&working.snapshot.sid).unwrap(),
            Bound::Unbounded, Bound::Unbounded, NonZeroU32::new(3).unwrap(), false,
        ).await.unwrap();
        assert_eq!(events.entries.len(), 2);
        let stored: OutputEvent = serde_json::from_slice(&events.entries[1].fields["event"]).unwrap();
        assert_eq!(stored, working.event);
    }
}
