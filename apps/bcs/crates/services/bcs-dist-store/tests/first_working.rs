#![allow(clippy::unwrap_used, reason = "real store replay and retention tests")]
mod common;
mod task_feed_support;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::IdempotentWrite, session::*, task_feed::*};
use bcs_store_api::{document::DocumentStorePlugin, stream::*};
use common::*;
use std::{collections::BTreeMap, num::NonZeroU32, ops::Bound};
use task_feed_support::*;

async fn working(f: &Fixture) -> PublishCommittedWorkingV2 {
    working_after(f, None).await
}

async fn working_after(f: &Fixture, previous: Option<EventId>) -> PublishCommittedWorkingV2 {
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
    let kind = EffectKind::PublishWorkingV2 {
        previous,
        event: event.clone(),
        snapshot: snapshot.clone(),
    };
    let source = f.commit(3, vec![kind]).await.remove(0);
    PublishCommittedWorkingV2 {
        source,
        previous,
        event,
        snapshot,
    }
}

#[tokio::test]
async fn every_interrupted_first_working_write_recovers_both_streams_and_the_snapshot() {
    for lost_reply in [false, true] {
        for write in 1..=6 {
            let f = Fixture::new().await;
            let r = working(&f).await;
            let head = f.layout.output_head(&r.snapshot.sid).unwrap();
            let proof = f.layout.effect_completion(&r.source.effect_id).unwrap();
            f.storage.clear();
            if lost_reply {
                f.storage.lose_write(write);
            } else {
                f.storage.fail_write(write);
            }
            let attempt = f.feed.publish_working_v2(r.clone()).await;
            if !lost_reply {
                assert!(attempt.is_err(), "missing failure at write {write}");
                assert!(
                    f.storage.read_document(&proof).await.unwrap().is_none(),
                    "premature proof at write {write}"
                );
            }
            assert_ne!(
                f.reopen().publish_working_v2(r.clone()).await.unwrap(),
                IdempotentWrite::ContentConflict
            );
            assert_eq!(
                f.feed
                    .load_snapshot(&scope(), &r.event.tid)
                    .await
                    .unwrap()
                    .unwrap(),
                r.snapshot
            );
            assert_eq!(
                f.storage.read_document(&head).await.unwrap().unwrap().value["completed_head"],
                serde_json::to_value(r.event.id).unwrap()
            );
            for key in [
                f.layout.ev(&r.snapshot.sid).unwrap(),
                f.layout.task_display_ev(&r.event.tid).unwrap(),
            ] {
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
                    serde_json::from_slice::<EffectId>(&page.entries[0].fields["effect"]).unwrap(),
                    r.source.effect_id
                );
            }
            let next = f.append_request(4, Some(r.event.id), text_events(4)).await;
            assert_eq!(f.feed.append(next).await.unwrap(), AppendOutcome::Appended);
            assert_eq!(
                f.feed
                    .trim(RetentionRequest {
                        sid: r.snapshot.sid.clone(),
                        keep_from: event_id(4, 1)
                    })
                    .await
                    .unwrap(),
                TrimOutcome::Trimmed
            );
            assert_eq!(
                f.reopen().publish_working_v2(r.clone()).await.unwrap(),
                IdempotentWrite::AlreadyApplied
            );
            let mut changed = r;
            changed.snapshot.updated_at = TimestampMillis(77);
            assert_ne!(
                f.feed.publish_working_v2(changed).await.ok(),
                Some(IdempotentWrite::AlreadyApplied)
            );
        }
    }
}

#[tokio::test]
async fn missing_head_is_not_proof_of_empty_streams_and_empty_looking_head_is_not_absent() {
    for orphan in ["main", "display", "head"] {
        let f = Fixture::new().await;
        let r = working(&f).await;
        if orphan == "head" {
            f.storage.create_document(&f.layout.output_head(&r.snapshot.sid).unwrap(), &serde_json::json!({
                "schema_version":1,"pending":null,"completed_head":null,"keep_from":null,"removed_through":null
            })).await.unwrap();
        } else {
            let key = if orphan == "main" {
                f.layout.ev(&r.snapshot.sid)
            } else {
                f.layout.task_display_ev(&r.event.tid)
            }
            .unwrap();
            f.storage
                .append(
                    &key,
                    AppendId::Explicit(StreamId { major: 1, minor: 1 }),
                    &BTreeMap::from([("old".into(), vec![1])]),
                )
                .await
                .unwrap();
        }
        assert!(!matches!(
            f.feed.publish_working_v2(r.clone()).await,
            Ok(IdempotentWrite::Applied | IdempotentWrite::AlreadyApplied)
        ));
        assert!(
            f.storage
                .read_document(&f.layout.effect_completion(&r.source.effect_id).unwrap())
                .await
                .unwrap()
                .is_none()
        );
        assert_eq!(
            f.feed
                .load_snapshot(&scope(), &r.event.tid)
                .await
                .unwrap()
                .unwrap()
                .content
                .status,
            TaskStatus::Submitted
        );
    }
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
        let kind = EffectKind::PublishWorkingV2 {
            previous: None,
            event: r.event.clone(),
            snapshot: r.snapshot.clone(),
        };
        r.source = f.commit(3, vec![kind]).await.remove(0);
        assert!(
            f.feed.publish_working_v2(r.clone()).await.is_err(),
            "{mismatch}"
        );
        for key in [
            f.layout.output_head(&r.snapshot.sid).unwrap(),
            f.layout.effect_completion(&r.source.effect_id).unwrap(),
        ] {
            assert!(f.storage.read_document(&key).await.unwrap().is_none());
        }
    }
}

#[tokio::test]
async fn working_after_a_deferred_predecessor_recovers_every_interrupted_write() {
    for fail_at in 1..=6 {
        let f = Fixture::new().await;
        let feed = f.with_config(bcs_dist_store::task_feed::TaskFeedConfig {
            defer_append_head_update: true,
            ..Default::default()
        });
        let previous = OutputEvent {
            tid: task().tid,
            id: event_id(2, 1),
            body: OutputBody::Status { status: TaskStatus::Submitted, interactions: vec![] },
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
        assert!(feed.publish_working_v2(working.clone()).await.is_err());
        assert!(matches!(f.reopen().publish_working_v2(working.clone()).await.unwrap(),
            IdempotentWrite::Applied | IdempotentWrite::AlreadyApplied));
        assert_eq!(f.feed.load_snapshot(&scope(), &working.event.tid).await.unwrap().unwrap(), working.snapshot);
        let events = f.storage.range(
            &f.layout.ev(&working.snapshot.sid).unwrap(),
            Bound::Unbounded, Bound::Unbounded, NonZeroU32::new(3).unwrap(), false,
        ).await.unwrap();
        assert_eq!(events.entries.len(), 2);
    }
}
