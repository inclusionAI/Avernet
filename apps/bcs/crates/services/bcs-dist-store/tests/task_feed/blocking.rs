use super::*;
use bcs_dist_store::task_feed::{FollowBudget, MAX_FOLLOWERS, StoreTaskFeed};
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_store_api::stream::{StreamBatch, StreamId, StreamPage};
use std::time::Duration;
use tokio::time::timeout;

const BLOCK: Duration = Duration::from_millis(25);

pub(super) fn reader(fixture: &Fixture, budget: &FollowBudget) -> StoreTaskFeed {
    fixture.with_config(TaskFeedConfig {
        follow_block: BLOCK,
        ..Default::default()
    }).with_follow_budget(budget.clone()).unwrap()
}

pub(super) async fn start(fixture: &Fixture) -> TaskCursor {
    let Some(RestoredTask::Live { cursor, .. }) =
        fixture.feed.restore(&scope(), &Tid(TID.into())).await.unwrap() else { panic!() };
    cursor
}

#[tokio::test]
async fn independent_follow_budget_does_not_extend_snapshot_io() {
    let fixture = Fixture::new().await;
    let config = TaskFeedConfig {
        follow_block: Duration::from_secs(120), follow_timeout: Some(Duration::from_secs(127)),
        io_timeout: Duration::from_millis(40), ..Default::default()
    };
    for deadline in [Duration::ZERO, config.follow_block, Duration::MAX] {
        assert!(fixture.try_with_config(TaskFeedConfig {
            follow_timeout: Some(deadline), ..config.clone()
        }).is_err());
    }
    let feed = fixture.with_config(config);
    let cursor = start(&fixture).await;
    let pause = fixture.storage.pause_after("before.stream.read", ":ev:", 1);
    let mut live = feed.follow(scope(), cursor);
    assert!(timeout(Duration::from_millis(80), live.next()).await.is_err());
    let (append, _) = append_and_publish(&fixture).await;
    pause.resume();
    let FollowItem::Events { items, .. } = live.next().await.unwrap().unwrap() else { panic!() };
    assert_eq!(items, append.events[..1]);
    let _pause = fixture.storage.pause_after("document.read", ":task:", 1);
    let result = timeout(Duration::from_millis(500), feed.restore(&scope(), &Tid(TID.into()))).await.unwrap();
    assert!(matches!(result, Err(StoreError::NotApplied { code }) if code == "task_feed_read_timeout"));
}

#[tokio::test(start_paused = true)]
async fn early_empty_follow_retries_after_a_short_delay_and_is_cancellable() {
    let fixture = Fixture::new().await;
    let cursor = start(&fixture).await;
    let budget = FollowBudget::new(1).unwrap();
    let feed = fixture.with_config(TaskFeedConfig {
        follow_block: Duration::from_secs(120), follow_timeout: Some(Duration::from_secs(127)),
        ..Default::default()
    }).with_follow_budget(budget.clone()).unwrap();
    let key = fixture.layout.ev(&cursor.sid).unwrap();
    *fixture.storage.output_reply.lock().unwrap() = Some(Ok(vec![StreamBatch {
        key, page: StreamPage { entries: vec![], recovery: None },
    }]));
    let mut follow = feed.follow(scope(), cursor.clone());
    let _pause = fixture.storage.pause_after("before.stream.read", ":ev:", 1);
    assert!(timeout(Duration::from_millis(90), follow.next()).await.is_err());
    assert_eq!(fixture.storage.output_reads.lock().unwrap().len(), 1);
    assert!(timeout(Duration::from_millis(30), follow.next()).await.is_err());
    assert_eq!(fixture.storage.output_reads.lock().unwrap().len(), 2);
    drop(follow);
    let stats = budget.take_stats();
    assert_eq!((stats.active, stats.cancelled, stats.empty), (0, 1, 1));
    let _pause = fixture.storage.pause_after("before.stream.read", ":ev:", 1);
    let mut stalled = feed.follow(scope(), cursor);
    let started = tokio::time::Instant::now();
    assert!(matches!(stalled.next().await, Some(Err(StoreError::NotApplied { code })) if code == "task_feed_read_timeout"));
    assert_eq!(started.elapsed(), Duration::from_secs(127));
}

#[tokio::test]
async fn multiple_readers_resume_independently_after_an_empty_timeout() {
    let fixture = Fixture::new().await;
    let cursor = start(&fixture).await;
    let budget = FollowBudget::new(2).unwrap();
    let first = reader(&fixture, &budget);
    let second = reader(&fixture, &budget);
    let mut fast = first.follow(scope(), cursor.clone());
    let mut slow = second.follow(scope(), cursor.clone());
    let pause = fixture.storage.pause_after("before.stream.read", ":ev:", 2);
    let fast_task = tokio::spawn(async move { fast.next().await.unwrap().unwrap() });
    timeout(Duration::from_secs(2), pause.reached()).await.unwrap();
    assert_eq!(budget.take_stats().empty, 1);
    assert!(futures::poll!(slow.next()).is_pending());
    let mut over = first.follow(scope(), cursor.clone());
    assert!(matches!(over.next().await, Some(Err(StoreError::NotApplied { code })) if code == "follow_capacity"));
    let stats = budget.take_stats();
    assert_eq!((stats.active, stats.rejected), (2, 1));
    let events = text_events(1);
    fixture.feed.append(fixture.append_request(1, None, events.clone()).await).await.unwrap();
    pause.resume();
    let FollowItem::Events { items, next, .. } =
        timeout(Duration::from_secs(2), fast_task).await.unwrap().unwrap() else { panic!() };
    assert_eq!(items, events[..1]);
    let FollowItem::Events { items, next: same, .. } = slow.next().await.unwrap().unwrap() else { panic!() };
    assert_eq!((items, same), (events[..1].to_vec(), next.clone()));
    let mut resumed = second.follow(scope(), next);
    let FollowItem::Events { items, next: last, .. } = resumed.next().await.unwrap().unwrap() else { panic!() };
    assert_eq!(items, events[1..]);
    let FollowItem::Events { next, .. } = slow.next().await.unwrap().unwrap() else { panic!() };
    assert_eq!(last, next);
    let reads = fixture.storage.output_reads.lock().unwrap();
    assert_eq!(reads.len(), 4);
    for (stream, options) in reads.iter() {
        assert_eq!(stream.key, fixture.layout.ev(&cursor.sid).unwrap());
        assert_eq!(options.block, Some(BLOCK));
        assert_eq!(options.max_entries.get(), 7);
    }
    assert!(reads[..3].iter().all(|(stream, _)| stream.after.is_none()));
    assert_eq!(reads[3].0.after, Some(StreamId { major: 1, minor: 1 }));
}

#[tokio::test]
async fn backlog_is_demand_driven_and_can_resume_with_the_default_block() {
    let fixture = Fixture::new().await;
    let cursor = start(&fixture).await;
    let budget = FollowBudget::new(1).unwrap();
    let feed = reader(&fixture, &budget);
    let template = text_events(1).remove(0);
    let events: Vec<_> = (1..=16).map(|index| OutputEvent {
        id: event_id(1, index), ..template.clone()
    }).collect();
    let request = fixture.append_request(1, None, events.clone()).await;
    fixture.feed.append(request).await.unwrap();
    let mut future = cursor.clone();
    future.token.value = serde_json::json!({"tid": future.tid, "after": event_id(2, 1)}).to_string();
    assert!(matches!(feed.follow(scope(), future).next().await,
        Some(Err(StoreError::Invalid { code })) if code == "output_cursor_future"));
    assert!(fixture.storage.output_reads.lock().unwrap().is_empty());
    let mut follow = feed.follow(scope(), cursor);
    for (index, expected) in events.iter().enumerate() {
        let FollowItem::Events { items, next, .. } =
            timeout(Duration::from_secs(1), follow.next()).await.unwrap().unwrap().unwrap() else { panic!() };
        assert_eq!(items.as_slice(), std::slice::from_ref(expected));
        let expected_reads = index / 7 + 1 + usize::from(index > 0);
        assert_eq!(fixture.storage.output_reads.lock().unwrap().len(), expected_reads);
        if index == 0 {
            tokio::time::sleep(BLOCK * 2).await;
            assert_eq!(fixture.storage.output_reads.lock().unwrap().len(), 1);
            let mut resumed = fixture.feed.follow(scope(), next);
            let FollowItem::Events { items, .. } = resumed.next().await.unwrap().unwrap() else { panic!() };
            assert_eq!(items, events[1..2]);
        }
    }
    drop(follow);
    let stats = budget.take_stats();
    assert_eq!((stats.active, stats.pages, stats.entries), (0, 3, 16));
    let reads = fixture.storage.output_reads.lock().unwrap();
    assert_eq!(reads.len(), 4);
    assert_eq!(reads[1].1.block, Some(Duration::from_secs(1)));
}

#[tokio::test]
async fn nonempty_pages_require_one_stream_read_each_after_task_lookup() {
    let fixture = Fixture::new().await;
    let cursor = start(&fixture).await;
    let budget = FollowBudget::new(1).unwrap();
    let mut follow = reader(&fixture, &budget).follow(scope(), cursor);
    let template = text_events(1).remove(0);
    let events: Vec<_> = (1..=15).map(|index| OutputEvent {
        id: event_id(1, index), ..template.clone()
    }).collect();
    fixture.feed.append(fixture.append_request(1, None, events.clone()).await).await.unwrap();
    let model = &fixture.storage.model;
    model.measure_io.store(true, std::sync::atomic::Ordering::Relaxed);
    fixture.storage.clear();
    for expected in events {
        let Some(Ok(FollowItem::Events { items, .. })) = timeout(Duration::from_secs(1), follow.next()).await.unwrap()
            else { panic!("expected retained event") };
        assert_eq!(items, [expected]);
    }
    drop(follow);
    let stats = budget.take_stats();
    assert_eq!((stats.active, stats.pages, stats.entries, stats.gaps), (0, 3, 15, 0));
    assert_eq!(fixture.storage.calls(), [format!("document.read {}", fixture.layout.task(&Tid(TID.into())).unwrap())]);
    let operations = model.store_operations.lock().unwrap();
    assert_eq!(operations.len(), 4, "{operations:?}");
    assert!(operations[1..].iter().all(|op| op.contains("|stream.read|")), "{operations:?}");
}

#[tokio::test]
async fn empty_timeout_reissues_only_the_blocking_read() {
    let fixture = Fixture::new().await;
    let cursor = start(&fixture).await;
    let budget = FollowBudget::new(1).unwrap();
    let mut follow = reader(&fixture, &budget).follow(scope(), cursor);
    let pause = fixture.storage.pause_after("before.stream.read", ":ev:", 2);
    fixture.storage.clear();
    let delivery = tokio::spawn(async move { follow.next().await.unwrap().unwrap() });
    timeout(Duration::from_secs(2), pause.reached()).await.unwrap();
    assert_eq!(fixture.storage.calls(), [format!("document.read {}", fixture.layout.task(&Tid(TID.into())).unwrap())]);
    let (append, _) = append_and_publish(&fixture).await;
    fixture.storage.clear();
    pause.resume();
    let FollowItem::Events { items, .. } = delivery.await.unwrap() else { panic!("expected events") };
    assert_eq!(items, append.events[..1]);
    assert!(fixture.storage.calls().is_empty());
    let stats = budget.take_stats();
    assert_eq!((stats.empty, stats.pages, stats.gaps), (1, 1, 0));
    assert_eq!(fixture.storage.output_reads.lock().unwrap().len(), 2);
}

#[tokio::test]
async fn cancellation_failure_and_malformed_batches_release_capacity_without_consuming_input() {
    let fixture = Fixture::new().await;
    let cursor = start(&fixture).await;
    let budget = FollowBudget::new(1).unwrap();
    let feed = reader(&fixture, &budget);
    let mut waiting = feed.follow(scope(), cursor.clone());
    assert!(futures::poll!(waiting.next()).is_pending());
    drop(waiting);
    let stats = budget.take_stats();
    assert_eq!((stats.active, stats.cancelled), (0, 1));
    for reply in [
        Err(bcs_store_api::StoreError::NotApplied("disconnected".into())),
        Ok(vec![]),
        Ok(vec![StreamBatch {
            key: "unrelated".into(), page: StreamPage { entries: vec![], recovery: None },
        }]),
    ] {
        *fixture.storage.output_reply.lock().unwrap() = Some(reply);
        let mut failed = feed.follow(scope(), cursor.clone());
        assert!(failed.next().await.unwrap().is_err());
        assert!(failed.next().await.is_none());
        let stats = budget.take_stats();
        assert_eq!((stats.active, stats.failures), (0, 1));
    }
    append_and_publish(&fixture).await;
    let mut restored = fixture.feed.follow(scope(), cursor);
    let FollowItem::Events { items, .. } = restored.next().await.unwrap().unwrap() else { panic!() };
    assert_eq!(items, text_events(1)[..1]);
    assert_eq!(fixture.storage.output_reads.lock().unwrap().len(), 5);
}

#[tokio::test]
async fn budgets_and_stalled_reads_are_bounded() {
    let fixture = Fixture::new().await;
    assert!(FollowBudget::new(0).is_err());
    assert!(FollowBudget::new(MAX_FOLLOWERS + 1).is_err());
    assert!(fixture.reopen().with_follow_budget(FollowBudget::new(129).unwrap()).is_err());
    let budget = FollowBudget::new(1500).unwrap();
    let config = TaskFeedConfig {
        max_followers: 1500, io_timeout: Duration::from_millis(60), follow_block: BLOCK, ..Default::default()
    };
    for follow_block in [Duration::ZERO, Duration::from_millis(31)] {
        assert!(fixture.try_with_config(TaskFeedConfig { follow_block, ..config.clone() }).is_err());
    }
    let feed = fixture.with_config(config).with_follow_budget(budget.clone()).unwrap();
    let _pause = fixture.storage.pause_after("before.stream.read", ":ev:", 1);
    let mut stalled = feed.follow(scope(), start(&fixture).await);
    assert!(matches!(stalled.next().await, Some(Err(StoreError::NotApplied { code })) if code == "task_feed_read_timeout"));
    let stats = budget.take_stats();
    assert_eq!((stats.active, stats.failures, stats.cancelled), (0, 1, 0));
}
