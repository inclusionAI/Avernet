#![allow(clippy::unwrap_used, reason = "real store Working replay tests")]
mod common;
mod task_feed_support;

use bcs_dist_model::*;
use bcs_dist_store::task_feed::{StoreTaskFeed, TaskFeedConfig};
use bcs_service_api::port::repo::distributed::{common::IdempotentWrite, session::*, task_feed::*};
use bcs_store_api::{document::DocumentStorePlugin, stream::*};
use common::*;
use std::{num::NonZeroU32, ops::Bound};
use task_feed_support::*;

fn reopen(f: &Fixture) -> StoreTaskFeed {
    f.with_config(TaskFeedConfig {
        stream_output: true,
        ..Default::default()
    })
}

async fn working(f: &Fixture) -> PublishCommittedWorkingV2 {
    let mut snapshot = task();
    snapshot.source_commit = CommitSeq(3);
    snapshot.content.status = TaskStatus::Working;
    let event = OutputEvent {
        tid: snapshot.tid.clone(),
        id: event_id(3, 1),
        body: OutputBody::Status {
            status: TaskStatus::Working,
            interactions: vec![],
        },
    };
    snapshot.snapshot_event_id = Some(event.id);
    let source = f
        .commit(
            3,
            vec![EffectKind::PublishWorkingV2 {
                previous: None,
                event: event.clone(),
                snapshot: snapshot.clone(),
            }],
        )
        .await
        .remove(0);
    PublishCommittedWorkingV2 {
        source,
        previous: None,
        event,
        snapshot,
    }
}

#[tokio::test]
async fn uses_admission_snapshot_and_exactly_three_writes_in_order() {
    let f = Fixture::new().await;
    let feed = reopen(&f);
    let r = working(&f).await;
    let task_key = f.layout.task(&r.snapshot.tid).unwrap();
    feed.load_snapshot(&scope(), &r.event.tid)
        .await
        .unwrap()
        .unwrap();
    f.storage.clear();
    assert_eq!(
        feed.publish_working_v2(r.clone()).await.unwrap(),
        IdempotentWrite::Applied
    );
    let calls = f.storage.calls();
    assert!(!calls.contains(&format!("document.read {task_key}")));
    assert!(
        !calls
            .iter()
            .any(|s| s.contains("output-head") || s.contains("effect-completion"))
    );
    let writes = calls
        .into_iter()
        .filter(|op| !op.starts_with("document.read "))
        .collect::<Vec<_>>();
    assert_eq!(
        writes,
        [
            format!("stream.append {}", f.layout.ev(&r.snapshot.sid).unwrap()),
            format!("document.replace {task_key}"),
        ]
    );
    assert_eq!(
        feed.load_snapshot(&scope(), &r.event.tid).await.unwrap(),
        Some(r.snapshot)
    );
}

#[tokio::test]
async fn cold_replay_repairs_partial_working_and_verifies_ambiguous_snapshot_cas() {
    for lose in [false, true] {
        for at in 1..=2 {
            let f = Fixture::new().await;
            let r = working(&f).await;
            if lose {
                f.storage.lose_write(at)
            } else {
                f.storage.fail_write(at)
            }
            let outcome = reopen(&f).publish_working_v2(r.clone()).await;
            if !lose {
                assert!(outcome.is_err());
                let row = f
                    .storage
                    .read_document(&f.layout.task(&r.event.tid).unwrap())
                    .await
                    .unwrap()
                    .unwrap();
                assert!(row.value.get("first_working_receipt").is_none());
            }
            assert_ne!(
                reopen(&f).publish_working_v2(r.clone()).await.unwrap(),
                IdempotentWrite::ContentConflict
            );
            assert_eq!(
                reopen(&f).publish_working_v2(r.clone()).await.unwrap(),
                IdempotentWrite::AlreadyApplied
            );
            let key = f.layout.ev(&r.snapshot.sid).unwrap();
            let page = f
                .storage
                .range(
                    &key,
                    Bound::Unbounded,
                    Bound::Unbounded,
                    NonZeroU32::new(2).unwrap(),
                    false,
                )
                .await
                .unwrap();
            assert_eq!(page.entries.len(), 1);
            assert_eq!(
                serde_json::from_slice::<OutputEvent>(&page.entries[0].fields["event"])
                    .unwrap(),
                r.event
            );
        }
    }
}

#[tokio::test]
async fn stale_cached_version_never_overwrites_another_write() {
    let f = Fixture::new().await;
    let feed = reopen(&f);
    let r = working(&f).await;
    feed.load_snapshot(&scope(), &r.event.tid).await.unwrap();
    let key = f.layout.task(&r.event.tid).unwrap();
    let row = f.storage.read_document(&key).await.unwrap().unwrap();
    // Bump the version without changing the admission decision.
    f.storage
        .replace_document(&key, row.version, &row.value)
        .await
        .unwrap();
    assert!(feed.publish_working_v2(r.clone()).await.is_err());
    assert_eq!(
        f.storage.read_document(&key).await.unwrap().unwrap().value,
        row.value
    );
    assert_eq!(
        reopen(&f).publish_working_v2(r).await.unwrap(),
        IdempotentWrite::Applied
    );
}

#[tokio::test]
async fn later_snapshot_and_trim_retain_exact_working_receipt() {
    let f = Fixture::new().await;
    let feed = reopen(&f);
    let r = working(&f).await;
    feed.publish_working_v2(r.clone()).await.unwrap();
    let next = f.append_request(4, Some(r.event.id), text_events(4)).await;
    assert_eq!(feed.append(next).await.unwrap(), AppendOutcome::Appended);
    let mut next_snapshot = r.snapshot.clone();
    next_snapshot.source_commit = CommitSeq(5);
    let source = f
        .commit(
            5,
            vec![EffectKind::PublishSnapshot {
                snapshot: next_snapshot.clone(),
            }],
        )
        .await
        .remove(0);
    assert_eq!(
        feed.publish(PublishCommittedSnapshot {
            source,
            snapshot: next_snapshot
        })
        .await
        .unwrap(),
        PublishOutcome::Published
    );
    assert_eq!(
        feed.trim(RetentionRequest {
            sid: r.snapshot.sid.clone(),
            keep_from: event_id(4, 1)
        })
        .await
        .unwrap(),
        TrimOutcome::Trimmed
    );
    assert_eq!(
        reopen(&f).publish_working_v2(r.clone()).await.unwrap(),
        IdempotentWrite::AlreadyApplied
    );
    let mut different = r;
    different.snapshot.updated_at = TimestampMillis(77);
    assert_eq!(
        reopen(&f).publish_working_v2(different).await.unwrap(),
        IdempotentWrite::ContentConflict
    );
}

async fn terminal_requests(
    f: &Fixture,
    r: &PublishCommittedWorkingV2,
) -> (AppendCommittedEvents, PublishCommittedSnapshot) {
    use bcs_service_api::port::repo::distributed::result::{ResultStorePort, SavedResult};
    let mut snapshot = r.snapshot.clone();
    let record = FinalTaskRecord {
        schema_version: 1,
        scope: snapshot.scope.clone(),
        sid: snapshot.sid.clone(),
        tid: snapshot.tid.clone(),
        status: TerminalStatus::Completed,
        snapshot: snapshot.content.snapshot.clone(),
        result: Payload::Inline(serde_json::json!({"done": true})),
        source_commit: CommitSeq(4),
        finalized_at: TimestampMillis(42),
    };
    let source = f
        .commit(
            4,
            vec![EffectKind::SaveResult {
                record: record.clone(),
            }],
        )
        .await
        .remove(0);
    let SavedResult::Saved(reference) = f.archive.save_final(source, record).await.unwrap() else {
        panic!("initial save")
    };
    let event = OutputEvent {
        id: event_id(5, 2),
        tid: snapshot.tid.clone(),
        body: OutputBody::Terminal {
            status: TerminalStatus::Completed,
            result_ref: reference.clone(),
        },
    };
    snapshot.content.status = TaskStatus::Completed;
    snapshot.content.result_ref = Some(reference);
    snapshot.source_commit = event.id.commit;
    snapshot.snapshot_event_id = Some(event.id);
    let previous = Some(r.event.id);
    let events = vec![
        OutputEvent {
            id: event_id(5, 1),
            tid: r.event.tid.clone(),
            body: r.event.body.clone(),
        },
        event,
    ];
    let sources = f
        .commit(
            5,
            vec![
                EffectKind::AppendEvents {
                    previous,
                    events: events.clone(),
                },
                EffectKind::PublishSnapshot {
                    snapshot: snapshot.clone(),
                },
            ],
        )
        .await;
    (
        AppendCommittedEvents {
            previous,
            events,
            source: sources[0].clone(),
        },
        PublishCommittedSnapshot {
            snapshot,
            source: sources[1].clone(),
        },
    )
}

#[tokio::test]
async fn terminal_snapshot_requires_its_own_terminal_event_to_be_durable() {
    let f = Fixture::new().await;
    let feed = reopen(&f);
    let r = working(&f).await;
    feed.publish_working_v2(r.clone()).await.unwrap();
    let (append, publication) = terminal_requests(&f, &r).await;
    // Even an authorized publication cannot outrun the terminal append.
    assert!(feed.publish(publication.clone()).await.is_err());
    feed.append(append).await.unwrap();
    for cut in [None, Some(event_id(5, 1))] {
        let mut snapshot = publication.snapshot.clone();
        snapshot.source_commit = CommitSeq(6);
        snapshot.snapshot_event_id = cut;
        let source = f
            .commit(
                6,
                vec![EffectKind::PublishSnapshot {
                    snapshot: snapshot.clone(),
                }],
            )
            .await
            .remove(0);
        assert!(
            reopen(&f)
                .publish(PublishCommittedSnapshot { snapshot, source })
                .await
                .is_err()
        );
        assert_eq!(
            feed.load_snapshot(&scope(), &r.event.tid)
                .await
                .unwrap()
                .unwrap(),
            r.snapshot
        );
    }
    let mut later = publication.snapshot;
    later.source_commit = CommitSeq(7);
    let source = f
        .commit(
            7,
            vec![EffectKind::PublishSnapshot {
                snapshot: later.clone(),
            }],
        )
        .await
        .remove(0);
    assert_eq!(
        reopen(&f)
            .publish(PublishCommittedSnapshot {
                snapshot: later,
                source
            })
            .await
            .unwrap(),
        PublishOutcome::Published
    );
}

#[tokio::test]
async fn paused_worker_cannot_republish_working_after_a_different_worker_finishes() {
    for trim in [false, true] {
        let f = Fixture::new().await;
        let slow = reopen(&f);
        let fast = reopen(&f);
        let r = working(&f).await;
        slow.load_snapshot(&scope(), &r.event.tid).await.unwrap();
        let main = f.layout.ev(&r.snapshot.sid).unwrap();
        let Some(RestoredTask::Live { cursor, .. }) = fast.restore(&scope(), &r.snapshot.tid).await.unwrap()
            else { panic!("expected live task") };
        // Restore can already see the status in the stream while the task CAS is pending.
        let paused = f.storage.pause_after("stream.append", &main, 1);
        let replay = r.clone();
        let writer = tokio::spawn(async move { slow.publish_working_v2(replay).await });
        paused.reached().await;
        let view = fast.get_view(&scope(), &r.snapshot.tid).await.unwrap().unwrap();
        assert_eq!(view.content.status, TaskStatus::Submitted);
        assert_eq!(view.covered_through, None);
        use futures::StreamExt;
        let Some(Ok(FollowItem::Events { items, .. })) = fast.follow(scope(), cursor).next().await
            else { panic!("expected first Working") };
        assert_eq!(items, vec![r.event.clone()]);
        assert!(
            matches!(fast.restore(&scope(), &r.snapshot.tid).await.unwrap(),
            Some(RestoredTask::Live { view, .. }) if view.content.status == TaskStatus::Working)
        );
        assert_eq!(
            fast.publish_working_v2(r.clone()).await.unwrap(),
            IdempotentWrite::Applied
        );
        let (append, publication) = terminal_requests(&f, &r).await;
        let terminal = publication.snapshot.snapshot_event_id.unwrap();
        fast.append(append).await.unwrap();
        fast.publish(publication).await.unwrap();
        if trim {
            assert_eq!(
                fast.trim(RetentionRequest {
                    sid: r.snapshot.sid.clone(),
                    keep_from: terminal
                })
                .await
                .unwrap(),
                TrimOutcome::Trimmed
            );
        }
        paused.resume();
        assert_eq!(
            writer.await.unwrap().unwrap(),
            IdempotentWrite::AlreadyApplied
        );
        f.storage.model.measure_io.store(true, std::sync::atomic::Ordering::Relaxed);
        f.storage.model.store_operations.lock().unwrap().clear();
        assert!(
            matches!(reopen(&f).restore(&scope(), &r.snapshot.tid).await.unwrap(),
            Some(RestoredTask::Final(view)) if view.content.status == TaskStatus::Completed)
        );
        assert!(f.storage.model.store_operations.lock().unwrap().iter().all(|op| !op.contains("|stream.range|")),
            "a published final task must not scan later session output");
        let page = f
            .storage
            .range(
                &main,
                Bound::Unbounded,
                Bound::Unbounded,
                NonZeroU32::new(4).unwrap(),
                false,
            )
            .await
            .unwrap();
        let ids: Vec<_> = page
            .entries
            .iter()
            .map(|entry| {
                serde_json::from_slice::<OutputEvent>(&entry.fields["event"])
                    .unwrap()
                    .id
            })
            .collect();
        let expected = if trim {
            vec![terminal]
        } else {
            vec![r.event.id, event_id(5, 1), terminal]
        };
        assert_eq!(ids, expected);
    }
}

#[tokio::test]
async fn writer_hint_requires_exact_publication_owner_and_preserves_current_read() {
    use bcs_service_api::port::repo::distributed::common::SessionOwnership;
    let f = Fixture::new().await;
    let writer = reopen(&f);
    let other = reopen(&f);
    let r = working(&f).await;
    let tid = &r.event.tid;
    let owner = SessionOwnership {
        sid: r.snapshot.sid.clone(),
        shard: ShardId(42),
        owner: r.source.commit.owner.clone(),
    };
    writer.publish_working_v2(r.clone()).await.unwrap();
    let commit = r.snapshot.source_commit;
    assert_eq!(writer.locally_published_snapshot(&scope(), tid, &owner, commit), Some(r.snapshot.clone()));
    assert!(other.locally_published_snapshot(&scope(), tid, &owner, commit).is_none());
    assert!(writer.locally_published_snapshot(&scope(), tid, &owner, CommitSeq(4)).is_none());
    let mut successor = owner.clone();
    successor.owner.epoch = WorkerEpoch(2);
    assert!(writer.locally_published_snapshot(&scope(), tid, &successor, commit).is_none());
    let mut foreign = scope();
    foreign.principal = PrincipalId("other".into());
    assert!(writer.locally_published_snapshot(&foreign, tid, &owner, commit).is_none());

    let mut latest = r.snapshot.clone();
    latest.source_commit = CommitSeq(4);
    let source = f.commit(4, vec![EffectKind::PublishSnapshot { snapshot: latest.clone() }])
        .await.remove(0);
    other.publish(PublishCommittedSnapshot { source, snapshot: latest.clone() }).await.unwrap();
    assert_eq!(writer.load_snapshot(&scope(), tid).await.unwrap(), Some(latest.clone()));
    assert!(writer.locally_published_snapshot(&scope(), tid, &owner, latest.source_commit).is_none());

    let mut next = latest.clone();
    next.source_commit = CommitSeq(5);
    let mut source = f.commit(5, vec![EffectKind::PublishSnapshot { snapshot: next.clone() }])
        .await.remove(0);
    source.control_revision = Some(0);
    let key = f.layout.task(tid).unwrap();
    f.storage.clear();
    assert_eq!(writer.publish(PublishCommittedSnapshot { source, snapshot: next.clone() }).await.unwrap(),
        PublishOutcome::Published);
    let task_operations: Vec<_> = f.storage.calls().into_iter().filter(|op| op.ends_with(&key)).collect();
    assert_eq!(task_operations, [format!("document.replace {key}"), format!("document.read {key}"),
        format!("document.replace {key}")]);
    assert_eq!(writer.locally_published_snapshot(&scope(), tid, &owner, next.source_commit), Some(next));
}

#[tokio::test]
async fn ambiguous_snapshot_cas_discards_local_hint_until_a_known_publication() {
    use bcs_service_api::port::repo::distributed::common::SessionOwnership;
    let f = Fixture::new().await;
    let writer = reopen(&f);
    let r = working(&f).await;
    writer.publish_working_v2(r.clone()).await.unwrap();
    let owner = SessionOwnership {
        sid: r.snapshot.sid.clone(),
        shard: ShardId(42),
        owner: r.source.commit.owner.clone(),
    };
    let mut next = r.snapshot.clone();
    next.source_commit = CommitSeq(4);
    let mut source = f.commit(4, vec![EffectKind::PublishSnapshot { snapshot: next.clone() }])
        .await.remove(0);
    source.control_revision = Some(0);
    let request = PublishCommittedSnapshot { source, snapshot: next.clone() };
    f.storage.lose_write(1);
    assert!(writer.publish(request.clone()).await.is_err());
    for seq in [r.snapshot.source_commit, next.source_commit] {
        assert!(writer.locally_published_snapshot(&scope(), &next.tid, &owner, seq).is_none());
    }
    assert_eq!(writer.publish(request).await.unwrap(), PublishOutcome::AlreadyApplied);
    assert_eq!(writer.load_snapshot(&scope(), &r.snapshot.tid).await.unwrap(), Some(next));
}
