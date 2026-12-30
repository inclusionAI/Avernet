#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "provider contract tests"
)]
mod common;
mod task_feed_support;
#[path = "task_feed/blocking.rs"]
mod blocking;
use bcs_dist_model::*;
use bcs_dist_store::task_feed::TaskFeedConfig;
use bcs_service_api::port::repo::distributed::{session::*, task_feed::*};
use bcs_store_api::{document::DocumentStorePlugin, stream::StreamStorePlugin};
use common::*;
use futures::StreamExt;
use std::{num::NonZeroU32, ops::Bound};
use task_feed_support::*;

#[tokio::test]
async fn initial_empty_snapshot_and_append_restore_share_pure_projection() {
    let f = Fixture::new().await;
    let RestoredTask::Live { view, .. } = f
        .feed
        .restore(&scope(), &Tid(TID.into()))
        .await
        .unwrap()
        .unwrap()
    else {
        panic!("live")
    };
    assert_eq!(display(&view).units.len(), 0);
    assert_eq!(view.covered_through, None);
    let stored = f
        .feed
        .load_snapshot(&scope(), &Tid(TID.into()))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(stored.output_limits, PHASE_ONE_OUTPUT_LIMITS);
    assert_eq!(stored.snapshot_event_id, None);
    let mut foreign = scope();
    foreign.principal = PrincipalId("foreign".into());
    assert!(
        f.feed
            .load_snapshot(&foreign, &Tid(TID.into()))
            .await
            .is_err()
    );
    let request = f.append_request(1, None, text_events(1)).await;
    assert_eq!(
        f.feed.append(request.clone()).await.unwrap(),
        AppendOutcome::Appended
    );
    assert_eq!(
        f.feed.append(request).await.unwrap(),
        AppendOutcome::AlreadyApplied
    );
    let RestoredTask::Live { view, .. } = f
        .reopen()
        .restore(&scope(), &Tid(TID.into()))
        .await
        .unwrap()
        .unwrap()
    else {
        panic!("live")
    };
    assert_eq!(display(&view).units[0].content, serde_json::json!("hello"));
    assert_eq!(view.covered_through, Some(event_id(1, 2)));
}

#[tokio::test]
async fn restore_exposes_each_appended_session_event() {
    let f = Fixture::new().await;
    let request = f.append_request(1, None, text_events(1)).await;
    let pause = f
        .storage
        .pause_after("stream.append", &f.layout.ev(&Sid(SID.into())).unwrap(), 1);
    let writer = f.reopen();
    let pending = tokio::spawn(async move { writer.append(request).await });
    pause.reached().await;
    let RestoredTask::Live { view, .. } = f
        .feed
        .restore(&scope(), &Tid(TID.into()))
        .await
        .unwrap()
        .unwrap()
    else {
        panic!("live")
    };
    assert_eq!(display(&view).units[0].content, "he");
    assert_eq!(view.covered_through, Some(event_id(1, 1)));
    pause.resume();
    assert_eq!(pending.await.unwrap().unwrap(), AppendOutcome::Appended);
}

#[tokio::test]
async fn append_unknown_at_each_write_resumes_same_ids_without_double_delta() {
    // Two stream entries and the multi-event completion.
    for lost in 1..=3 {
        let f = Fixture::new().await;
        let mut request = f.append_request(1, None, text_events(1)).await;
        let expected = request.events.clone();
        request.events[0].hop = HopMetadata::new(9000, None);
        f.storage.lose_write(lost);
        let _ = f.feed.append(request.clone()).await;
        request.events[0].hop = HopMetadata::new(10000, Some("retry".into()));
        let outcome = f.reopen().append(request).await.unwrap();
        let rows = StreamStorePlugin::range(f.storage.as_ref(), &f.layout.ev(&Sid(SID.into())).unwrap(), Bound::Unbounded,
            Bound::Unbounded, NonZeroU32::new(3).unwrap(), false).await.unwrap().entries;
        let stored: Vec<OutputEvent> = rows.iter().map(|row| serde_json::from_slice(&row.fields["event"]).unwrap()).collect();
        assert_eq!(stored, expected);
        assert!(matches!(
            outcome,
            AppendOutcome::Appended | AppendOutcome::AlreadyApplied
        ));
        let RestoredTask::Live { view, .. } = f
            .feed
            .restore(&scope(), &Tid(TID.into()))
            .await
            .unwrap()
            .unwrap()
        else {
            panic!("live")
        };
        assert_eq!(
            display(&view).units[0].content,
            serde_json::json!("hello"),
            "lost write {lost}"
        );
    }
}

#[tokio::test]
async fn completed_effect_rejects_a_stale_live_owner() {
    use bcs_service_api::port::repo::distributed::common::StoreError;
    use bcs_store_api::document::DocumentStorePlugin;

    let f = Fixture::new().await;
    let mut request = f.append_request(1, None, text_events(1)).await;
    request.source.require_current_owner = true;
    assert_eq!(f.feed.append(request.clone()).await.unwrap(), AppendOutcome::Appended);
    let key = f.layout.ckpt(&request.source.commit.sid).unwrap();
    let row = f.storage.read_document(&key).await.unwrap().unwrap();
    let mut value = row.value;
    value["owner"]["epoch"] = serde_json::json!(2);
    f.storage.replace_document(&key, row.version, &value).await.unwrap();
    let before = f.storage.calls().len();
    assert!(matches!(f.feed.append(request.clone()).await,
        Err(StoreError::NotApplied { code }) if code == "effect_owner_changed"));
    assert_eq!(&f.storage.calls()[before..], &[format!("document.read {key}")]);
    // A replay without a live owner check uses retained completion evidence.
    request.source.require_current_owner = false;
    assert_eq!(f.feed.append(request).await.unwrap(), AppendOutcome::AlreadyApplied);
}

#[tokio::test]
async fn completed_effect_replay_survives_advanced_outbox_and_rejects_changed_body() {
    let f = Fixture::new().await;
    let request = f.append_request(1, None, text_events(1)).await;
    f.feed.append(request.clone()).await.unwrap();
    f.commit(2, vec![]).await;
    assert_eq!(
        f.reopen().append(request.clone()).await.unwrap(),
        AppendOutcome::AlreadyApplied
    );
    let mut changed = request;
    changed.events[0].hop = HopMetadata::new(9000, None);
    assert_eq!(f.reopen().append(changed.clone()).await.unwrap(), AppendOutcome::AlreadyApplied);
    changed.events[0].body = OutputBody::Status {
        status: TaskStatus::Failed,
        detail: Default::default(),
    };
    changed.source.content_digest = kind_digest(&EffectKind::AppendEvents {
        previous: changed.previous,
        events: changed.events.clone(),
    });
    assert_eq!(
        f.feed.append(changed).await.unwrap(),
        AppendOutcome::ContentConflict
    );
}

async fn append_and_publish(f: &Fixture) -> (AppendCommittedEvents, PublishCommittedSnapshot) {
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
    let append = AppendCommittedEvents {
        source: sources[0].clone(),
        previous: None,
        events,
    };
    let publish = PublishCommittedSnapshot {
        source: sources[1].clone(),
        snapshot,
    };
    f.feed.append(append.clone()).await.unwrap();
    f.feed.publish(publish.clone()).await.unwrap();
    (append, publish)
}

#[tokio::test]
async fn snapshot_waits_for_complete_append_and_cannot_change_frozen_limits() {
    let f = Fixture::new().await;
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
    let publish = PublishCommittedSnapshot {
        source: sources[1].clone(),
        snapshot,
    };
    assert!(f.feed.publish(publish.clone()).await.is_err());
    f.feed
        .append(AppendCommittedEvents {
            source: sources[0].clone(),
            previous: None,
            events,
        })
        .await
        .unwrap();
    assert_eq!(
        f.feed.publish(publish.clone()).await.unwrap(),
        PublishOutcome::Published
    );
    assert_eq!(
        f.feed.publish(publish.clone()).await.unwrap(),
        PublishOutcome::AlreadyApplied
    );
    let mut changed = publish.snapshot;
    changed.source_commit = CommitSeq(2);
    changed.output_limits.inline_threshold_bytes /= 2;
    let sources = f
        .commit(
            2,
            vec![EffectKind::PublishSnapshot {
                snapshot: changed.clone(),
            }],
        )
        .await;
    assert!(
        f.feed
            .publish(PublishCommittedSnapshot {
                source: sources[0].clone(),
                snapshot: changed
            })
            .await
            .is_err()
    );
}

#[tokio::test]
async fn publishing_a_snapshot_keeps_start_and_intermediate_cursors_valid() {
    let f = Fixture::new().await;
    let RestoredTask::Live { cursor: start, .. } = f
        .feed
        .restore(&scope(), &Tid(TID.into()))
        .await
        .unwrap()
        .unwrap()
    else {
        panic!("live")
    };
    let (append, _) = append_and_publish(&f).await;
    let one = f.with_config(TaskFeedConfig {
        page_entries: 1,
        ..TaskFeedConfig::default()
    });
    let mut follow = one.follow(scope(), start.clone());
    let FollowItem::Events {
        next: after_first, ..
    } = follow.next().await.unwrap().unwrap()
    else {
        panic!("events")
    };
    drop(follow);
    let reader = f.reopen();
    let native = StreamStorePlugin::range(
        &f.storage.model,
        &f.layout.ev(&Sid(SID.into())).unwrap(),
        Bound::Unbounded,
        Bound::Unbounded,
        NonZeroU32::new(8).unwrap(),
        false,
    )
    .await
    .unwrap();
    assert_eq!(native.entries.len(), 2);
    assert_eq!(
        reader.validate_resume(&scope(), &start).await.unwrap(),
        ResumeCheck::Valid
    );
    assert_eq!(
        reader
            .validate_resume(&scope(), &after_first)
            .await
            .unwrap(),
        ResumeCheck::Valid
    );
    let FollowItem::Events { items, .. } = reader.follow(scope(), after_first).next().await.unwrap().unwrap()
        else { panic!("expected the second event") };
    assert_eq!(items, append.events[1..]);
    assert_eq!(
        f.feed.append(append).await.unwrap(),
        AppendOutcome::AlreadyApplied
    );
    let RestoredTask::Live { view, .. } = f
        .feed
        .restore(&scope(), &Tid(TID.into()))
        .await
        .unwrap()
        .unwrap()
    else {
        panic!("live")
    };
    assert_eq!(display(&view).units[0].content, serde_json::json!("hello"));
}

#[tokio::test]
async fn follow_delivers_a_buffered_page_while_the_session_advances() {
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
    let (append, _) = append_and_publish(&f).await;
    let pause = f
        .storage
        .pause_after("stream.read", &f.layout.ev(&Sid(SID.into())).unwrap(), 1);
    let mut follow = f.feed.follow(scope(), cursor);
    let delivery = tokio::spawn(async move {
        let mut received = Vec::new();
        for _ in 0..4 {
            let Some(Ok(FollowItem::Events { items, .. })) = follow.next().await else { panic!("missing event") };
            received.extend(items);
        }
        received
    });
    pause.reached().await;
    let later = f.append_request(4, Some(event_id(1, 2)), text_events(4)).await;
    f.feed.append(later.clone()).await.unwrap();
    pause.resume();
    let actual = tokio::time::timeout(std::time::Duration::from_secs(2), delivery).await.unwrap().unwrap();
    assert_eq!(actual, [append.events, later.events].concat());
    assert_eq!(f.storage.output_reads.lock().unwrap().len(), 2);
}

#[tokio::test]
async fn new_empty_task_is_restorable_with_other_task_history() {
    let f = Fixture::new().await;
    append_and_publish(&f).await;
    let mut next = task();
    next.tid = Tid(format!("{SID}.next"));
    f.storage
        .create_document(
            &f.layout.task(&next.tid).unwrap(),
            &serde_json::to_value(&next).unwrap(),
        )
        .await
        .unwrap();
    let RestoredTask::Live { view, .. } =
        f.feed.restore(&scope(), &next.tid).await.unwrap().unwrap()
    else {
        panic!("live")
    };
    assert!(display(&view).units.is_empty());
}

#[tokio::test]
async fn archive_success_alone_does_not_expose_a_terminal_task() {
    use bcs_service_api::port::repo::distributed::result::ResultStorePort;
    let f = Fixture::new().await;
    let record = FinalTaskRecord {
        detail: Default::default(),
        schema_version: 2,
        scope: scope(),
        sid: Sid(SID.into()),
        tid: Tid(TID.into()),
        status: TerminalStatus::Completed,
        snapshot: task().content.snapshot,
        result: Payload::Inline(serde_json::json!({"done":true})),
        source_commit: CommitSeq(1),
        finalized_at: TimestampMillis(42),
    };
    let sources = f
        .commit(
            1,
            vec![EffectKind::SaveResult {
                record: record.clone(),
            }],
        )
        .await;
    f.archive
        .save_final(sources[0].clone(), record)
        .await
        .unwrap();
    assert!(matches!(
        f.feed.restore(&scope(), &Tid(TID.into())).await.unwrap(),
        Some(RestoredTask::Live { .. })
    ));
}

async fn append_referenced(f: &Fixture, count: usize, length: usize) -> TaskCursor {
    use bcs_service_api::port::repo::distributed::result::BlobStorePort;
    let RestoredTask::Live { cursor, .. } = f
        .feed
        .restore(&scope(), &Tid(TID.into()))
        .await
        .unwrap()
        .unwrap()
    else {
        panic!("live")
    };
    let mut events = Vec::new();
    for index in 0..count {
        let bytes = serde_json::to_vec(&"x".repeat(length)).unwrap();
        let reference = bcs_dist_store::archive::blob_reference(&format!("large-{index}"), &bytes);
        f.archive
            .put_immutable(reference.clone(), bytes)
            .await
            .unwrap();
        events.push(OutputEvent {
            hop: Default::default(),
            id: event_id(1, index as u32 + 1),
            tid: Tid(TID.into()),
            body: OutputBody::Artifact {
                source: CorrelationKey("source".into()),
                artifact_id: ArtifactId(format!("artifact-{index}")),
                class: OutputClass::Output,
                completion: ArtifactCompletion::InProgress,
                update: ArtifactUpdate::Upsert {
                    content: Payload::Ref(reference),
                },
            },
        });
    }
    let request = f.append_request(1, None, events).await;
    f.feed.append(request).await.unwrap();
    cursor
}

#[tokio::test]
async fn follow_resolves_references_and_does_not_skip_events_at_resolved_byte_limit() {
    let f = Fixture::new().await;
    let cursor = append_referenced(&f, 2, 900_000).await;
    let mut follow = f.feed.follow(scope(), cursor);
    for expected in 1..=2 {
        let FollowItem::Events { items, .. } = follow.next().await.unwrap().unwrap() else {
            panic!("events")
        };
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].id, event_id(1, expected));
        let OutputBody::Artifact {
            update:
                ArtifactUpdate::Upsert {
                    content: Payload::Inline(value),
                },
            ..
        } = &items[0].body
        else {
            panic!("resolved output")
        };
        assert_eq!(value.as_str().unwrap().len(), 900_000);
    }
}

#[tokio::test]
async fn follow_rejects_missing_and_corrupt_blob_before_delivery() {
    use bcs_db_api::{DbPlugin, DbStatement};
    for corrupt in [false, true] {
        let f = Fixture::new().await;
        let cursor = append_referenced(&f, 1, 5).await;
        let sql = if corrupt {
            "UPDATE bcs_dist_immutable_objects SET content_bytes = X'626164' WHERE object_key = 'large-0'"
        } else {
            "DELETE FROM bcs_dist_immutable_objects WHERE object_key = 'large-0'"
        };
        f.db.execute(DbStatement::new(sql)).await.unwrap();
        let mut follow = f.feed.follow(scope(), cursor);
        assert!(follow.next().await.unwrap().is_err());
        assert!(follow.next().await.is_none());
    }
}

#[tokio::test]
async fn publish_unknown_writes_recover_from_durable_progress() {
    for lost in 1..=2 {
        let f = Fixture::new().await;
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
        f.feed
            .append(AppendCommittedEvents {
                source: sources[0].clone(),
                previous: None,
                events,
            })
            .await
            .unwrap();
        let publish = PublishCommittedSnapshot {
            source: sources[1].clone(),
            snapshot,
        };
        f.storage.lose_write(lost);
        let _ = f.feed.publish(publish.clone()).await;
        assert!(matches!(
            f.reopen().publish(publish).await.unwrap(),
            PublishOutcome::Published | PublishOutcome::AlreadyApplied
        ));
        let RestoredTask::Live { view, .. } = f
            .feed
            .restore(&scope(), &Tid(TID.into()))
            .await
            .unwrap()
            .unwrap()
        else {
            panic!("live")
        };
        assert_eq!(display(&view).units[0].content, serde_json::json!("hello"));
    }
}

#[tokio::test]
async fn terminal_visibility_follows_archival_and_second_commit_output() {
    use bcs_service_api::port::repo::distributed::result::{ResultStorePort, SavedResult};
    let f = Fixture::new().await;
    let budget = bcs_dist_store::task_feed::FollowBudget::new(1).unwrap();
    let reader = blocking::reader(&f, &budget);
    let mut follow = reader.follow(scope(), blocking::start(&f).await);
    assert!(futures::poll!(follow.next()).is_pending());
    let record = FinalTaskRecord {
        detail: Default::default(),
        schema_version: 2,
        scope: scope(),
        sid: Sid(SID.into()),
        tid: Tid(TID.into()),
        status: TerminalStatus::Completed,
        snapshot: task().content.snapshot,
        result: Payload::Inline(serde_json::json!({"done":true})),
        source_commit: CommitSeq(1),
        finalized_at: TimestampMillis(42),
    };
    let sources = f
        .commit(
            1,
            vec![EffectKind::SaveResult {
                record: record.clone(),
            }],
        )
        .await;
    let SavedResult::Saved(reference) = f
        .archive
        .save_final(sources[0].clone(), record)
        .await
        .unwrap()
    else {
        panic!("saved")
    };
    let event = OutputEvent {
        hop: Default::default(),
        id: event_id(2, 1),
        tid: Tid(TID.into()),
        body: OutputBody::Terminal {
            detail: Default::default(),
            status: TerminalStatus::Completed,
            result_ref: reference.clone(),
        },
    };
    let mut snapshot = task();
    snapshot.source_commit = CommitSeq(2);
    snapshot.snapshot_event_id = Some(event.id);
    snapshot.content.status = TaskStatus::Completed;
    snapshot.content.result_ref = Some(reference);
    let sources = f
        .commit(
            2,
            vec![
                EffectKind::AppendEvents {
                    previous: None,
                    events: vec![event.clone()],
                },
                EffectKind::PublishSnapshot {
                    snapshot: snapshot.clone(),
                },
            ],
        )
        .await;
    f.feed
        .append(AppendCommittedEvents {
            source: sources[0].clone(),
            previous: None,
            events: vec![event],
        })
        .await
        .unwrap();
    let FollowItem::Events { items, .. } = follow.next().await.unwrap().unwrap() else { panic!() };
    assert!(matches!(items[0].body, OutputBody::Terminal { .. }));
    assert_eq!(budget.take_stats().active, 0);
    assert!(follow.next().await.is_none());
    assert!(matches!(
        f.feed.restore(&scope(), &Tid(TID.into())).await.unwrap(),
        Some(RestoredTask::Final(_))
    ));
    f.feed
        .publish(PublishCommittedSnapshot {
            source: sources[1].clone(),
            snapshot,
        })
        .await
        .unwrap();
    assert!(matches!(
        f.reopen()
            .restore(&scope(), &Tid(TID.into()))
            .await
            .unwrap(),
        Some(RestoredTask::Final(_))
    ));
}

#[tokio::test]
async fn follow_delivers_a_unit_at_the_exact_one_mib_json_boundary() {
    let f = Fixture::new().await;
    let cursor = append_referenced(&f, 1, 1024 * 1024 - 2).await;
    let mut follow = f.feed.follow(scope(), cursor);
    let FollowItem::Events { items, .. } = follow.next().await.unwrap().unwrap() else {
        panic!("events")
    };
    let OutputBody::Artifact {
        update: ArtifactUpdate::Upsert {
            content: Payload::Inline(value),
        },
        ..
    } = &items[0].body
    else {
        panic!("resolved")
    };
    assert_eq!(serde_json::to_vec(value).unwrap().len(), 1024 * 1024);
}

#[tokio::test]
async fn checkpoint_evidence_read_obeys_the_configured_io_timeout() {
    use std::time::{Duration, Instant};
    let f = Fixture::new().await;
    let request = f.append_request(1, None, text_events(1)).await;
    let _pause = f.storage.pause_after(
        "document.read",
        &f.layout.ckpt(&Sid(SID.into())).unwrap(),
        1,
    );
    let reader = f.with_config(TaskFeedConfig {
        io_timeout: Duration::from_millis(30),
        follow_block: Duration::from_millis(15),
        ..TaskFeedConfig::default()
    });
    let started = Instant::now();
    assert!(matches!(
        reader.append(request.clone()).await,
        Err(bcs_service_api::port::repo::distributed::common::StoreError::NotApplied { .. })
    ));
    assert!(started.elapsed() < Duration::from_millis(300));
    assert_eq!(
        f.reopen().append(request).await.unwrap(),
        AppendOutcome::Appended
    );
}

#[tokio::test]
async fn cas_episode_bounds_slow_io_before_the_first_write() {
    use std::time::{Duration, Instant};
    let f = Fixture::new().await;
    let snapshot = hello_snapshot(2, event_id(1, 2));
    f.feed.append(f.append_request(1, None, text_events(1)).await).await.unwrap();
    let source = f.commit(2, vec![EffectKind::PublishSnapshot { snapshot: snapshot.clone() }]).await.remove(0);
    let _pause = f.storage.pause_after(
        "document.read",
        &f.layout.task(&snapshot.tid).unwrap(),
        1,
    );
    let request = PublishCommittedSnapshot { source, snapshot };
    let started = Instant::now();
    assert!(matches!(
        f.feed.publish(request.clone()).await,
        Err(bcs_service_api::port::repo::distributed::common::StoreError::OutcomeUnknown { .. })
    ));
    assert!(started.elapsed() < Duration::from_millis(800));
    assert_eq!(f.reopen().publish(request).await.unwrap(), PublishOutcome::Published);
}

#[tokio::test]
async fn restore_enforces_the_whole_read_deadline() {
    use std::time::{Duration, Instant};
    let f = Fixture::new().await;
    let reader = f.with_config(TaskFeedConfig {
        scan_duration: Duration::from_millis(30),
        ..TaskFeedConfig::default()
    });
    let tid = Tid(TID.into());
    let _pause = f.storage.pause_after("document.read", &f.layout.task(&tid).unwrap(), 1);
    let started = Instant::now();
    let result = reader.restore(&scope(), &tid).await;
    assert!(matches!(
        result,
        Err(bcs_service_api::port::repo::distributed::common::StoreError::NotApplied { .. })
    ));
    assert!(started.elapsed() < Duration::from_millis(300));
}

#[tokio::test]
async fn definite_later_write_failures_preserve_the_partial_effect_as_unknown() {
    use bcs_service_api::port::repo::distributed::common::StoreError;
    for failed in 2..=3 {
        let f = Fixture::new().await;
        let request = f.append_request(1, None, text_events(1)).await;
        f.storage.fail_write(failed);
        assert!(
            matches!(
                f.feed.append(request.clone()).await,
                Err(StoreError::OutcomeUnknown { .. })
            ),
            "append write {failed}"
        );
        assert!(matches!(
            f.reopen().append(request).await.unwrap(),
            AppendOutcome::Appended | AppendOutcome::AlreadyApplied
        ));
    }
    let f = Fixture::new().await;
    let request = f.append_request(1, None, text_events(1)).await;
    f.feed.append(request).await.unwrap();
    let mut snapshot = hello_snapshot(2, event_id(1, 2));
    snapshot.updated_at = TimestampMillis(2);
    let sources = f
        .commit(
            2,
            vec![EffectKind::PublishSnapshot {
                snapshot: snapshot.clone(),
            }],
        )
        .await;
    let request = PublishCommittedSnapshot {
        source: sources[0].clone(),
        snapshot,
    };
    f.storage.fail_write(2); // Task publication succeeds; its completion row fails.
    assert!(matches!(
        f.feed.publish(request.clone()).await,
        Err(StoreError::OutcomeUnknown { .. })
    ));
    assert_eq!(
        f.reopen().publish(request).await.unwrap(),
        PublishOutcome::AlreadyApplied
    );
}

#[tokio::test]
async fn missing_predecessor_cannot_authorize_a_new_batch() {
    let fixture = Fixture::new().await;
    let request = fixture.append_request(4, Some(event_id(1, 2)), text_events(4)).await;
    assert_eq!(fixture.reopen().append(request).await.unwrap(), AppendOutcome::OutOfOrder);
    assert!(fixture.storage.calls().iter().all(|call| !call.starts_with("stream.append ")));
}

#[tokio::test]
async fn referenced_json_can_expand_beyond_the_former_unit_byte_quota() {
    use bcs_service_api::port::repo::distributed::result::BlobStorePort;
    let f = Fixture::new().await;
    // The parser expands these short numbers in the public compact encoding.
    let bytes = format!("[{}]", vec!["1e9"; 81_000].join(",")).into_bytes();
    let value: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
    assert!(bytes.len() < 1024 * 1024);
    assert!(serde_json::to_vec(&value).unwrap().len() > 1024 * 1024);
    let reference = bcs_dist_store::archive::blob_reference("numbers", &bytes);
    f.archive
        .put_immutable(reference.clone(), bytes)
        .await
        .unwrap();
    let mut event = text_events(1).remove(0);
    if let OutputBody::Artifact { update, .. } = &mut event.body {
        *update = ArtifactUpdate::Upsert {
            content: Payload::Ref(reference),
        };
    }
    let request = f.append_request(1, None, vec![event]).await;
    assert_eq!(f.feed.append(request).await.unwrap(), AppendOutcome::Appended);
    let Some(RestoredTask::Live { view, .. }) = f.feed.restore(&scope(), &Tid(TID.into())).await.unwrap() else {
        panic!("live")
    };
    assert_eq!(display(&view).units[0].content, value);
}

#[tokio::test]
async fn follow_and_restore_deliver_a_unit_larger_than_the_former_output_quotas() {
    let f = Fixture::new().await;
    let length = 9 * 1024 * 1024;
    let cursor = append_referenced(&f, 1, length).await;
    let mut follow = f.feed.follow(scope(), cursor);
    let FollowItem::Events { items, next, .. } = follow.next().await.unwrap().unwrap() else {
        panic!("events")
    };
    assert_eq!(items.len(), 1);
    assert_eq!(items[0].id, event_id(1, 1));
    let OutputBody::Artifact { update: ArtifactUpdate::Upsert { content: Payload::Inline(value) }, .. } = &items[0].body else {
        panic!("resolved output")
    };
    assert_eq!(value.as_str().unwrap().len(), length);
    assert_eq!(f.feed.validate_resume(&scope(), &next).await.unwrap(), ResumeCheck::Valid);
    let Some(RestoredTask::Live { view, .. }) = f.feed.restore(&scope(), &Tid(TID.into())).await.unwrap() else {
        panic!("live")
    };
    assert_eq!(display(&view).units[0].content.as_str().unwrap().len(), length);
}

#[tokio::test]
async fn initial_delivery_includes_observations_while_reconnect_follows_only_new_events() {
    let f = Fixture::new().await;
    let tid = Tid(TID.into());
    let observation = |commit| OutputEvent {
        hop: HopMetadata::new(4000, Some("trace-a".into())), id: event_id(commit, 1), tid: tid.clone(),
        body: OutputBody::Observation { content: Payload::Inline(serde_json::json!({"marker":commit})) },
    };
    let old = f.append_request(1, None, vec![observation(1)]).await;
    f.feed.append(old).await.unwrap();
    let RestoredTask::Live { view, cursor } = f.feed.restore_at_start(&scope(), &tid).await.unwrap().unwrap() else { panic!() };
    assert_eq!(view.content.status, TaskStatus::Submitted);
    let FollowItem::Events { items, .. } = f.feed.follow(scope(), cursor).next().await.unwrap().unwrap() else { panic!() };
    assert_eq!(items, vec![observation(1)]);
    let RestoredTask::Live { view, cursor } = f.feed.restore_at_stream_tail(&scope(), &tid).await.unwrap().unwrap() else { panic!() };
    assert!(display(&view).units.is_empty());
    let new = f.append_request(2, Some(event_id(1, 1)), vec![observation(2)]).await;
    f.feed.append(new).await.unwrap();
    let FollowItem::Events { items, .. } = f.feed.follow(scope(), cursor).next().await.unwrap().unwrap() else { panic!() };
    assert_eq!(items, vec![observation(2)]);
}
