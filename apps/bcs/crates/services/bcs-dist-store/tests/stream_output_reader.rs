#![allow(clippy::unwrap_used, reason = "provider conformance assertions")]
mod common;
mod task_feed_support;

use bcs_dist_model::*;
use bcs_dist_store::task_feed::TaskFeedConfig;
use bcs_service_api::port::repo::distributed::{session::EffectKind, task_feed::*};
use bcs_store_api::document::DocumentStorePlugin;
use common::*;
use futures::StreamExt;
use task_feed_support::*;

fn config() -> TaskFeedConfig {
    TaskFeedConfig {
        page_entries: 1,
        ..TaskFeedConfig::default()
    }
}

#[tokio::test]
async fn every_delivered_event_can_resume_inside_one_fetched_page() {
    let f = Fixture::new().await;
    let RestoredTask::Live { cursor, .. } = f
        .feed
        .restore(&scope(), &Tid(TID.into()))
        .await
        .unwrap()
        .unwrap()
    else {
        panic!("live")
    };
    let events = text_events(1);
    let request = f.append_request(1, None, events.clone()).await;
    f.feed.append(request).await.unwrap();
    let mut follow = f.feed.follow(scope(), cursor);
    let FollowItem::Events { items, next: first, read_at_ms: first_read, replay_through: first_boundary } = follow.next().await.unwrap().unwrap() else {
        panic!("first event")
    };
    assert_eq!(
        items,
        events[..1],
        "the first frame needs its own safe resume position"
    );
    let fetched = f.storage.calls().len();
    let FollowItem::Events {
        items,
        next: second,
        read_at_ms: second_read,
        replay_through: second_boundary,
    } = follow.next().await.unwrap().unwrap()
    else {
        panic!("second event")
    };
    assert_eq!(items, events[1..]);
    assert_eq!(
        f.storage.calls().len(),
        fetched,
        "do not reread storage per event"
    );
    assert_ne!(first, second);
    assert!(first_read.is_some());
    assert_eq!((first_read, first_boundary), (second_read, second_boundary));
    drop(follow);
    assert_eq!(
        f.feed.validate_resume(&scope(), &first).await.unwrap(),
        ResumeCheck::Valid
    );
    let FollowItem::Events { items, next, .. } =
        f.feed.follow(scope(), first).next().await.unwrap().unwrap()
    else {
        panic!("resume")
    };
    assert_eq!(items, events[1..]);
    assert_eq!(next, second);
}

#[tokio::test]
async fn snapshot_hands_off_trailing_thinking_and_foreign_rows_in_the_session_stream() {
    let f = Fixture::new().await;
    let tid = Tid(TID.into());
    let mut foreign = task();
    foreign.tid = Tid(format!("{SID}.other"));
    f.storage
        .create_document(
            &f.layout.task(&foreign.tid).unwrap(),
            &serde_json::to_value(&foreign).unwrap(),
        )
        .await
        .unwrap();
    let output = text_events(1);
    let mut thinking = output[0].clone();
    thinking.id = event_id(1, 2);
    let OutputBody::Artifact { class, .. } = &mut thinking.body else {
        panic!("artifact")
    };
    *class = OutputClass::Thinking;
    let mut other = output[0].clone();
    other.tid = foreign.tid;
    other.id = event_id(1, 3);
    let mut next_answer = output[1].clone();
    next_answer.id = event_id(1, 4);
    let events = vec![
        output[0].clone(),
        thinking.clone(),
        other,
        next_answer.clone(),
    ];
    let request = f.append_request(1, None, events).await;
    let writer = f.with_config(config());
    let reader = f.with_config(config());
    let pause = f
        .storage
        .pause_after("stream.append", &f.layout.ev(&Sid(SID.into())).unwrap(), 3);
    let append = tokio::spawn(async move { writer.append(request).await });
    pause.reached().await;
    let RestoredTask::Live { view, cursor } =
        reader.restore(&scope(), &tid).await.unwrap().unwrap()
    else {
        panic!("live")
    };
    assert_eq!(view.covered_through, Some(event_id(1, 1)));
    assert_eq!(display(&view).units[0].content, "he");
    let mut future = cursor.clone();
    let mut token: serde_json::Value = serde_json::from_str(&future.token.value).unwrap();
    token["after"] = serde_json::to_value(event_id(1, 5)).unwrap();
    future.token.value = token.to_string();
    assert!(reader.validate_resume(&scope(), &future).await.is_err());
    assert!(
        reader
            .follow(scope(), future)
            .next()
            .await
            .unwrap()
            .is_err()
    );
    let mut follow = reader.follow(scope(), cursor);
    for expected in [vec![thinking], vec![], vec![next_answer]] {
        if !expected.is_empty() && expected[0].id == event_id(1, 4) {
            pause.resume();
        }
        let FollowItem::Events { items, next, .. } = follow.next().await.unwrap().unwrap() else {
            panic!("events")
        };
        assert_eq!(items, expected);
        assert_eq!(
            reader.validate_resume(&scope(), &next).await.unwrap(),
            ResumeCheck::Valid
        );
    }
    assert_eq!(append.await.unwrap().unwrap(), AppendOutcome::Appended);
    assert!(
        f.storage
            .calls()
            .iter()
            .all(|op| !op.contains("output-head"))
    );
}

#[tokio::test]
async fn resume_rejects_foreign_scope_session_and_namespace_before_streaming() {
    use bcs_service_api::port::repo::distributed::common::StoreError;

    let fixture = Fixture::new().await;
    let feed = &fixture.feed;
    let Some(RestoredTask::Live { cursor, .. }) = feed.restore(&scope(), &Tid(TID.into())).await.unwrap()
        else { panic!("expected live task") };
    let mut foreign = scope();
    foreign.principal = PrincipalId("other".into());
    assert!(matches!(feed.validate_resume(&foreign, &cursor).await,
        Err(StoreError::Invalid { code }) if code == "task_scope"));
    let mut other_session = cursor.clone();
    other_session.sid = Sid("s0042.other".into());
    assert_eq!(feed.validate_resume(&scope(), &other_session).await.unwrap(), ResumeCheck::InvalidScope);
    let mut other_namespace = cursor.clone();
    other_namespace.token.generation = LogGeneration("other".into());
    assert!(matches!(feed.validate_resume(&scope(), &other_namespace).await,
        Err(StoreError::Invalid { code }) if code == "output_cursor"));
    for (actor, invalid_cursor) in [(foreign, cursor), (scope(), other_session), (scope(), other_namespace)] {
        let mut follow = feed.follow(actor, invalid_cursor);
        let first = tokio::time::timeout(std::time::Duration::from_secs(1), follow.next()).await.unwrap();
        assert!(matches!(first, Some(Err(StoreError::Invalid { .. }))));
    }
    assert!(fixture.storage.output_reads.lock().unwrap().is_empty());
}

#[tokio::test]
async fn old_cursor_replays_all_events_after_snapshot_and_restart() {
    let f = Fixture::new().await;
    let feed = f.with_config(config());
    let tid = Tid(TID.into());
    let RestoredTask::Live { cursor, .. } = feed.restore(&scope(), &tid).await.unwrap().unwrap()
    else {
        panic!("live")
    };
    let events = text_events(1);
    let snapshot = hello_snapshot(1, event_id(1, 2));
    let sources = f
        .commit(
            1,
            vec![
                EffectKind::AppendEvents {
                    previous: None,
                    events: events.clone(),
                },
                EffectKind::PublishSnapshot {
                    snapshot: snapshot.clone(),
                },
            ],
        )
        .await;
    feed.append(AppendCommittedEvents {
        source: sources[0].clone(),
        previous: None,
        events,
    })
    .await
    .unwrap();
    feed.publish(PublishCommittedSnapshot {
        source: sources[1].clone(),
        snapshot,
    })
    .await
    .unwrap();
    assert!(f.storage.calls().iter().all(|call| !call.starts_with("stream.trim ")));
    let reader = f.with_config(config());
    f.storage.clear();
    assert_eq!(
        reader.validate_resume(&scope(), &cursor).await.unwrap(),
        ResumeCheck::Valid
    );
    let task_read = format!("document.read {}", f.layout.task(&tid).unwrap());
    assert_eq!(f.storage.calls(), std::slice::from_ref(&task_read));
    let mut position = cursor;
    for event in text_events(1) {
        let mut follow = reader.follow(scope(), position);
        let Some(Ok(FollowItem::Events { items, next, .. })) =
            tokio::time::timeout(std::time::Duration::from_secs(1), follow.next()).await.unwrap()
        else { panic!("expected retained event") };
        assert_eq!(items, [event]);
        position = next;
    }
    f.storage.clear();
    let RestoredTask::Live { view, cursor } =
        reader.restore(&scope(), &tid).await.unwrap().unwrap()
    else {
        panic!("live")
    };
    assert_eq!(f.storage.calls(), [task_read]);
    assert_eq!(position, cursor);
    assert_eq!(display(&view).units[0].content, "hello");
    assert_eq!(
        reader.validate_resume(&scope(), &cursor).await.unwrap(),
        ResumeCheck::Valid
    );
    assert!(
        f.storage
            .calls()
            .iter()
            .all(|op| !op.contains("output-head"))
    );
}

#[tokio::test]
async fn restore_keeps_its_fixed_tail_and_follow_delivers_concurrent_output() {
    let f = Fixture::new().await;
    let mut queued = task();
    queued.tid = Tid(format!("{SID}.queued"));
    f.storage
        .create_document(&f.layout.task(&queued.tid).unwrap(), &serde_json::to_value(&queued).unwrap())
        .await
        .unwrap();

    let events = text_events(1);
    let tail = events.last().unwrap().id;
    let snapshot = hello_snapshot(1, tail);
    let sources = f.commit(1, vec![
        EffectKind::AppendEvents { previous: None, events: events.clone() },
        EffectKind::PublishSnapshot { snapshot: snapshot.clone() },
    ]).await;
    f.feed.append(AppendCommittedEvents { source: sources[0].clone(), previous: None, events })
        .await.unwrap();
    f.feed.publish(PublishCommittedSnapshot { source: sources[1].clone(), snapshot })
        .await.unwrap();

    // Restore observes the previous task's tail before the queued task starts.
    let pause = f.storage.pause_after("stream.range", &f.layout.ev(&queued.sid).unwrap(), 1);
    let reader = f.with_config(config());
    let tid = queued.tid.clone();
    let reading = tokio::spawn(async move { reader.restore(&scope(), &tid).await });
    pause.reached().await;
    let working = OutputEvent {
        hop: Default::default(),
        id: event_id(2, 1),
        tid: queued.tid.clone(),
        body: OutputBody::Status { status: TaskStatus::Working, detail: Default::default() },
    };
    let request = f.append_request(2, Some(tail), vec![working.clone()]).await;
    assert_eq!(f.feed.append(request).await.unwrap(), AppendOutcome::Appended);
    pause.resume();

    let RestoredTask::Live { view, cursor } = reading.await.unwrap().unwrap().unwrap() else {
        panic!("live")
    };
    assert_eq!(view.content.status, TaskStatus::Submitted);
    assert_eq!(view.covered_through, None);
    assert_eq!(f.feed.validate_resume(&scope(), &cursor).await.unwrap(), ResumeCheck::Valid);

    let answer = OutputEvent { tid: queued.tid, ..text_events(3).remove(0) };
    let request = f.append_request(3, Some(working.id), vec![answer.clone()]).await;
    f.feed.append(request).await.unwrap();
    let mut follow = f.feed.follow(scope(), cursor);
    for expected in [working, answer] {
        let Some(Ok(FollowItem::Events { items, .. })) =
            tokio::time::timeout(std::time::Duration::from_secs(1), follow.next()).await.unwrap()
        else { panic!("expected concurrent event") };
        assert_eq!(items, [expected]);
    }
}

#[tokio::test]
async fn queued_get_ignores_a_busy_sessions_history_and_subscribe_keeps_its_cursor_contract() {
    let f = Fixture::new().await;
    let mut waiting = task();
    waiting.tid = Tid(format!("{SID}.queued"));
    f.storage.create_document(&f.layout.task(&waiting.tid).unwrap(),
        &serde_json::to_value(&waiting).unwrap()).await.unwrap();
    let feed = f.reopen();
    let template = text_events(1).remove(0);
    let mut previous = None;
    for commit in 1..=7 {
        let events: Vec<_> = (1..=32).map(|index| OutputEvent {
            id: event_id(commit, index), ..template.clone()
        }).collect();
        let last = events.last().unwrap().id;
        let request = f.append_request(commit, previous, events).await;
        assert_eq!(feed.append(request).await.unwrap(), AppendOutcome::Appended);
        previous = Some(last);
    }
    let Some(RestoredTask::Live { view, .. }) = feed.restore(&scope(), &waiting.tid).await.unwrap()
        else { panic!("expected queued task") };
    assert_eq!(view.content.status, TaskStatus::Submitted);
    assert!(display(&view).units.is_empty());
    let next = OutputEvent { id: event_id(8, 1), ..template };
    let request = f.append_request(8, previous, vec![next]).await;
    assert_eq!(feed.append(request).await.unwrap(), AppendOutcome::Appended);
    let model = &f.storage.model;
    model.measure_io.store(true, std::sync::atomic::Ordering::Relaxed);
    model.store_operations.lock().unwrap().clear();
    let view = feed.get_view(&scope(), &waiting.tid).await.unwrap().unwrap();
    assert_eq!(view.content.status, TaskStatus::Submitted);
    assert_eq!(view.covered_through, None);
    assert!(display(&view).units.is_empty());
    let ops = model.store_operations.lock().unwrap().clone();
    assert!(ops.iter().all(|op| !op.contains("|stream.")), "{ops:?}");
    assert!(matches!(feed.restore(&scope(), &waiting.tid).await,
        Err(bcs_service_api::port::repo::distributed::common::StoreError::NotApplied { code })
            if code == "restore_page_budget"));
}
