#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "terminal evidence provider tests"
)]
mod common;
mod task_feed_support;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{admission::*, result::*, session::*, task_feed::*};
use bcs_store_api::document::DocumentStorePlugin;
use common::*;
use task_feed_support::*;

async fn terminal(f: &Fixture) -> (AppendCommittedEvents, PublishCommittedSnapshot) {
    let record = FinalTaskRecord {
        schema_version: 1,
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
        panic!()
    };
    let event = OutputEvent {
        id: event_id(2, 1),
        tid: Tid(TID.into()),
        body: OutputBody::Terminal {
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
    (
        AppendCommittedEvents {
            source: sources[0].clone(),
            previous: None,
            events: vec![event],
        },
        PublishCommittedSnapshot {
            source: sources[1].clone(),
            snapshot,
        },
    )
}
#[tokio::test]
async fn closure_requires_both_terminal_publication_and_real_retained_completion() {
    let f = Fixture::new().await;
    let tid = Tid(TID.into());
    assert!(
        f.feed
            .terminal_evidence(&scope(), &tid)
            .await
            .unwrap()
            .is_none()
    );
    let (append, publish) = terminal(&f).await;
    f.feed.append(append).await.unwrap();
    assert!(
        f.feed
            .terminal_evidence(&scope(), &tid)
            .await
            .unwrap()
            .is_none()
    );
    f.feed.publish(publish).await.unwrap();
    let proof = f
        .feed
        .terminal_evidence(&scope(), &tid)
        .await
        .unwrap()
        .unwrap();
    bcs_test_support::contract::distributed::runtime_safety::terminal_task_evidence_port_contract_tests(&f.feed,&scope(),&tid,Some(proof.clone())).await.unwrap();
    assert_eq!(proof.terminal_event, event_id(2, 1));
    assert_eq!(proof.source_commit, CommitSeq(2));
    let key = f.layout.task_terminal_publish(&tid).unwrap();
    let mut marker = f.storage.read_document(&key).await.unwrap().unwrap();
    marker.value["completion"]["digest"] = serde_json::json!("forged");
    f.storage
        .replace_document(&key, marker.version, &marker.value)
        .await
        .unwrap();
    assert!(f.feed.terminal_evidence(&scope(), &tid).await.is_err());
}
#[tokio::test]
async fn lost_terminal_marker_reply_is_repaired_and_proof_survives_trim() {
    let f = Fixture::new().await;
    let tid = Tid(TID.into());
    let (append, publish) = terminal(&f).await;
    f.feed.append(append.clone()).await.unwrap();
    // Publish writes task, completion, then marker. Lost marker reply is resolved
    // by the provider's exact immutable content read, or the identical replay.
    f.storage.lose_write(3);
    let _ = f.feed.publish(publish.clone()).await;
    f.feed.publish(publish).await.unwrap();
    let before = f
        .feed
        .terminal_evidence(&scope(), &tid)
        .await
        .unwrap()
        .unwrap();
    f.feed
        .trim(RetentionRequest {
            sid: Sid(SID.into()),
            keep_from: event_id(3, 1),
        })
        .await
        .unwrap();
    assert_eq!(
        f.reopen()
            .terminal_evidence(&scope(), &tid)
            .await
            .unwrap()
            .unwrap(),
        before
    );
    f.feed.append(append).await.unwrap();
    assert_eq!(
        f.feed
            .terminal_evidence(&scope(), &tid)
            .await
            .unwrap()
            .unwrap(),
        before
    );
}

#[tokio::test]
async fn a_newer_nonterminal_snapshot_does_not_prove_owed_terminal_publication() {
    let f = Fixture::new().await;
    let (append, publish) = terminal(&f).await;
    f.feed.append(append).await.unwrap();
    let key = f.layout.task(&publish.snapshot.tid).unwrap();
    let mut stored = f.storage.read_document(&key).await.unwrap().unwrap();
    stored.value["source_commit"] = serde_json::json!(3);
    f.storage.replace_document(&key, stored.version, &stored.value).await.unwrap();
    assert_eq!(f.feed.publish(publish.clone()).await.unwrap(), PublishOutcome::ContentConflict);
    let proof = f.layout.effect_completion(&publish.source.effect_id).unwrap();
    assert!(f.storage.read_document(&proof).await.unwrap().is_none());
}

#[tokio::test]
async fn replay_does_not_repair_a_terminal_marker_against_a_different_task_snapshot() {
    let f = Fixture::new().await;
    let (append, publish) = terminal(&f).await;
    f.feed.append(append).await.unwrap();
    // Lose the marker write, but leave the old, real completion in place.
    f.storage.fail_write(3);
    assert!(f.feed.publish(publish.clone()).await.is_err());
    let key = f.layout.task(&publish.snapshot.tid).unwrap();
    let mut stored = f.storage.read_document(&key).await.unwrap().unwrap();
    stored.value["source_commit"] = serde_json::json!(3);
    f.storage.replace_document(&key, stored.version, &stored.value).await.unwrap();
    assert_eq!(f.reopen().publish(publish.clone()).await.unwrap(), PublishOutcome::ContentConflict);
    assert!(f.storage.read_document(&f.layout.task_terminal_publish(&publish.snapshot.tid).unwrap()).await.unwrap().is_none());
}

#[tokio::test]
async fn compact_publication_retries_both_writes_without_a_second_receipt() {
    use bcs_dist_store::task_feed::TaskFeedConfig;

    for (write, lose_reply) in [(1, true), (2, true), (2, false)] {
        let f = Fixture::new().await;
        let (append, publish) = terminal(&f).await;
        let writer = f.with_config(TaskFeedConfig {
            compact_terminal_publication: true,
            ..Default::default()
        });
        let receipt_key = f.layout.effect_completion(&publish.source.effect_id).unwrap();
        let marker_key = f.layout.task_terminal_publish(&publish.snapshot.tid).unwrap();
        writer.append(append).await.unwrap();
        f.storage.clear();
        if lose_reply {
            f.storage.lose_write(write);
        } else {
            f.storage.fail_write(write);
        }
        let _ = writer.publish(publish.clone()).await;
        if !lose_reply {
            // Task CAS succeeded, yet the failed proof cannot authorize closure.
            assert!(f.feed.terminal_evidence(&scope(), &publish.snapshot.tid).await.unwrap().is_none());
        }
        writer.publish(publish.clone()).await.unwrap();
        assert!(f.storage.read_document(&receipt_key).await.unwrap().is_none());
        let marker = f.storage.read_document(&marker_key).await.unwrap().unwrap();
        assert_eq!(marker.value["publication_is_completion"], true);

        f.commit(3, vec![]).await;
        assert_eq!(f.reopen().publish(publish.clone()).await.unwrap(), PublishOutcome::AlreadyApplied);
        let proof = f.reopen().terminal_evidence(&scope(), &publish.snapshot.tid).await.unwrap().unwrap();
        assert_eq!(proof.terminal_event, event_id(2, 1));
        f.feed.trim(RetentionRequest {
            sid: Sid(SID.into()),
            keep_from: event_id(3, 1),
        }).await.unwrap();
        assert_eq!(
            f.reopen().terminal_evidence(&scope(), &publish.snapshot.tid).await.unwrap(),
            Some(proof),
        );
        let mut changed = publish;
        changed.snapshot.updated_at = TimestampMillis(91);
        assert_eq!(f.reopen().publish(changed).await.unwrap(), PublishOutcome::ContentConflict);
    }
}

#[tokio::test]
async fn stream_output_terminal_restore_and_evidence_survive_reopen() {
    use bcs_dist_store::task_feed::TaskFeedConfig;

    let f = Fixture::new().await;
    let config = TaskFeedConfig {
        stream_output: true,
        compact_terminal_publication: true,
        ..TaskFeedConfig::default()
    };
    let tid = Tid(TID.into());
    let (append, publish) = terminal(&f).await;
    let writer = f.with_config(config.clone());
    writer.append(append).await.unwrap();
    let reopened = f.with_config(config);
    assert!(reopened.terminal_evidence(&scope(), &tid).await.unwrap().is_none());
    writer.publish(publish).await.unwrap();
    let proof = reopened.terminal_evidence(&scope(), &tid).await.unwrap().unwrap();
    assert_eq!(proof.terminal_event, event_id(2, 1));
    let RestoredTask::Final(view) = reopened.restore(&scope(), &tid).await.unwrap().unwrap() else {
        panic!("terminal task");
    };
    assert_eq!(view.content.result_ref.as_ref(), Some(&proof.result_ref));
    assert!(f.storage.calls().iter().all(|op| !op.contains("output-head")));
}

fn stream_feed(f: &Fixture) -> bcs_dist_store::task_feed::StoreTaskFeed {
    f.with_config(bcs_dist_store::task_feed::TaskFeedConfig {
        stream_output: true,
        compact_terminal_publication: true,
        ..Default::default()
    })
}

#[tokio::test]
async fn terminal_receipts_share_the_marker_and_task_after_restart_and_trim() {
    let f = Fixture::new().await;
    let (append, publish) = terminal(&f).await;
    let tid = publish.snapshot.tid.clone();
    let sid = publish.snapshot.sid.clone();
    let terminal = append.events[0].id;
    let writer = stream_feed(&f);
    writer.append(append.clone()).await.unwrap();
    writer.publish(publish.clone()).await.unwrap();
    let marker_key = f.layout.task_terminal_append(&tid).unwrap();
    let marker = f.storage.read_document(&marker_key).await.unwrap().unwrap();
    assert_eq!(marker.value["append_is_completion"], true);
    for key in [
        f.layout.effect_completion(&append.source.effect_id).unwrap(),
        f.layout.effect_completion(&publish.source.effect_id).unwrap(),
        f.layout.task_terminal_publish(&tid).unwrap(),
    ] {
        assert!(f.storage.read_document(&key).await.unwrap().is_none(), "{key}");
    }
    let task_key = f.layout.task(&tid).unwrap();
    let task = f.storage.read_document(&task_key).await.unwrap().unwrap();
    assert_eq!(task.value["terminal_publication"]["effect"], serde_json::to_value(&publish.source.effect_id).unwrap());
    let reader = stream_feed(&f);
    let before = reader.terminal_evidence(&scope(), &tid).await.unwrap().unwrap();
    let mut second = text_events(3).remove(0);
    let other_tid = Tid(format!("{SID}.next"));
    let mut other_task = common::task();
    other_task.tid = other_tid.clone();
    f.storage.create_document(&f.layout.task(&other_tid).unwrap(), &serde_json::to_value(&other_task).unwrap()).await.unwrap();
    second.tid = other_tid;
    let cut = second.id;
    let next = f.append_request(3, Some(terminal), vec![second]).await;
    // A reopened writer must verify the old terminal predecessor before append.
    assert_eq!(reader.append(next).await.unwrap(), AppendOutcome::Appended);
    assert_eq!(reader.trim(RetentionRequest { sid: sid.clone(), keep_from: cut }).await.unwrap(), TrimOutcome::Trimmed);
    let cold = stream_feed(&f);
    let AppendOutcome::Compacted(proof) = cold.append(append.clone()).await.unwrap() else {
        panic!("expected a compacted append");
    };
    assert_eq!(proof.proof, marker_key);
    assert_eq!(proof.sid, sid);
    assert_eq!(cold.publish(publish.clone()).await.unwrap(), PublishOutcome::AlreadyApplied);
    assert_eq!(cold.terminal_evidence(&scope(), &tid).await.unwrap(), Some(before));
    let mut changed = publish.clone();
    changed.snapshot.updated_at = TimestampMillis(99);
    assert_eq!(cold.publish(changed).await.unwrap(), PublishOutcome::ContentConflict);
    let mut changed = append.clone();
    changed.previous = Some(event_id(1, 1));
    assert_eq!(cold.append(changed).await.unwrap(), AppendOutcome::ContentConflict);

    // After trimming, a request that replaces the only locator cannot prove
    // this terminal effect. Reject it before modifying any task or stream.
    let mut wrong_task = append.clone();
    wrong_task.events[0].tid = Tid(format!("{SID}.another"));
    wrong_task.source.content_digest = kind_digest(&EffectKind::AppendEvents {
        previous: wrong_task.previous, events: wrong_task.events.clone(),
    });
    f.storage.clear();
    assert!(cold.append(wrong_task).await.is_err());
    assert!(f.storage.calls().iter().all(|op| op.starts_with("document.read ")));

    // The original singleton terminal receipt is stored by task. A retry can
    // change the shape, including adding a row for a second task first.
    let mut changed = append;
    changed.events[0].body = OutputBody::Status { status: TaskStatus::Working, interactions: vec![] };
    assert_eq!(cold.append(changed.clone()).await.unwrap(), AppendOutcome::ContentConflict);
    let mut first = changed.events[0].clone();
    first.tid = Tid(format!("{SID}.next"));
    changed.events[0].id = event_id(2, 2);
    changed.events.insert(0, first);
    changed.source.content_digest = bcs_dist_store::identity::digest_json(&serde_json::to_value(
        EffectKind::AppendEvents { previous: changed.previous, events: changed.events.clone() }
    ).unwrap());
    assert_eq!(cold.append(changed).await.unwrap(), AppendOutcome::ContentConflict);

    let mut damaged = task.value;
    damaged["terminal_publication"]["completion"]["digest"] = serde_json::json!("invalid");
    f.storage.replace_document(&task_key, task.version, &damaged).await.unwrap();
    assert!(cold.terminal_evidence(&scope(), &tid).await.is_err());
    assert!(cold.publish(publish).await.is_err());
}

#[tokio::test]
async fn cold_replay_recovers_each_single_stream_terminal_write() {
    for lose_reply in [false, true] {
        for boundary in 1..=3 {
            let f = Fixture::new().await;
            let (append, publish) = terminal(&f).await;
            let tid = publish.snapshot.tid.clone();
            let feed = stream_feed(&f);
            if lose_reply { f.storage.lose_write(boundary); } else { f.storage.fail_write(boundary); }
            if feed.append(append.clone()).await.is_ok() {
                let _ = feed.publish(publish.clone()).await;
            }
            let cold = stream_feed(&f);
            if !lose_reply {
                assert!(cold.terminal_evidence(&scope(), &tid).await.unwrap().is_none());
            }
            assert!(matches!(cold.append(append.clone()).await.unwrap(), AppendOutcome::Appended | AppendOutcome::AlreadyApplied));
            assert!(matches!(cold.publish(publish.clone()).await.unwrap(), PublishOutcome::Published | PublishOutcome::AlreadyApplied));
            assert!(cold.terminal_evidence(&scope(), &tid).await.unwrap().is_some());
        }
    }
}

#[tokio::test]
async fn stream_reader_preserves_existing_terminal_proofs_after_outbox_advances() {
    use bcs_dist_store::task_feed::TaskFeedConfig;
    for compact_terminal_publication in [false, true] {
        let f = Fixture::new().await;
        let (append, publish) = terminal(&f).await;
        // Produce the earlier separate completion/marker documents.
        let old = f.with_config(TaskFeedConfig { compact_terminal_publication, ..Default::default() });
        let tid = publish.snapshot.tid.clone();
        old.append(append.clone()).await.unwrap();
        old.publish(publish.clone()).await.unwrap();
        let before = old.terminal_evidence(&scope(), &tid).await.unwrap().unwrap();
        f.commit(3, vec![]).await;
        let cold = stream_feed(&f);
        assert_eq!(cold.append(append).await.unwrap(), AppendOutcome::AlreadyApplied);
        assert_eq!(cold.publish(publish).await.unwrap(), PublishOutcome::AlreadyApplied);
        assert_eq!(cold.terminal_evidence(&scope(), &tid).await.unwrap(), Some(before));
    }
}

#[tokio::test]
async fn final_body_moves_from_the_exact_stream_row_to_the_terminal_marker_before_trim() {
    let f = Fixture::new().await;
    let tid = Tid(TID.into());
    let mut body = text_events(7).remove(0);
    let OutputBody::Artifact { update, .. } = &mut body.body else { unreachable!() };
    *update = ArtifactUpdate::Upsert { content: Payload::Inline(serde_json::json!("hello")) };
    let mut snapshot = hello_snapshot(8, event_id(8, 1));
    let record = FinalTaskRecord {
        schema_version: 1, scope: scope(), sid: snapshot.sid.clone(), tid: tid.clone(),
        status: TerminalStatus::Completed, snapshot: snapshot.content.snapshot.clone(),
        result: Payload::Inline(serde_json::json!("hello")), source_commit: CommitSeq(7),
        finalized_at: TimestampMillis(42),
    };
    let sources = f.commit(7, vec![
        EffectKind::AppendEvents { previous: None, events: vec![body.clone()] },
        EffectKind::SaveResult { record: record.clone() },
    ]).await;
    let answer = AppendCommittedEvents { source: sources[0].clone(), previous: None, events: vec![body.clone()] };
    let generic = f.layout.effect_completion(&answer.source.effect_id).unwrap();
    f.storage.lose_write(1);
    assert_eq!(stream_feed(&f).append(answer.clone()).await.unwrap(), AppendOutcome::Appended);
    assert!(f.storage.read_document(&generic).await.unwrap().is_none());
    let SavedResult::Saved(reference) = f.archive.save_final(sources[1].clone(), record).await.unwrap() else { panic!("archive") };
    snapshot.content.status = TaskStatus::Completed;
    snapshot.content.result_ref = Some(reference.clone());
    let terminal = OutputEvent { id: event_id(8, 1), tid: tid.clone(),
        body: OutputBody::Terminal { status: TerminalStatus::Completed, result_ref: reference } };
    let previous = Some(body.id);
    let sources = f.commit(8, vec![
        EffectKind::AppendEvents { previous, events: vec![terminal.clone()] },
        EffectKind::PublishSnapshot { snapshot: snapshot.clone() },
    ]).await;
    // The answer's checkpoint is already gone, and the marker does not exist yet.
    let mut changed = answer.clone();
    changed.events[0] = text_events(7).remove(0);
    assert_eq!(stream_feed(&f).append(answer.clone()).await.unwrap(), AppendOutcome::AlreadyApplied);
    assert_eq!(stream_feed(&f).append(changed.clone()).await.unwrap(), AppendOutcome::ContentConflict);
    let finish = AppendCommittedEvents { source: sources[0].clone(), previous, events: vec![terminal.clone()] };
    f.storage.fail_write(2);
    assert!(stream_feed(&f).append(finish.clone()).await.is_err());
    let cut = RetentionRequest { sid: snapshot.sid.clone(), keep_from: terminal.id };
    assert_eq!(stream_feed(&f).trim(cut.clone()).await.unwrap(), TrimOutcome::NotCovered);
    assert_eq!(stream_feed(&f).append(finish).await.unwrap(), AppendOutcome::Appended);
    assert_eq!(stream_feed(&f).publish(PublishCommittedSnapshot { source: sources[1].clone(), snapshot })
        .await.unwrap(), PublishOutcome::Published);
    let key = f.layout.task_terminal_append(&tid).unwrap();
    let marker = f.storage.read_document(&key).await.unwrap().unwrap();
    assert_eq!(marker.value["final_body"]["effect"], serde_json::to_value(&answer.source.effect_id).unwrap());
    let mut incomplete = marker.value.clone();
    incomplete.as_object_mut().unwrap().remove("final_body");
    f.storage.replace_document(&key, marker.version, &incomplete).await.unwrap();
    assert_eq!(stream_feed(&f).trim(cut.clone()).await.unwrap(), TrimOutcome::NotCovered);
    let incomplete = f.storage.read_document(&key).await.unwrap().unwrap();
    f.storage.replace_document(&key, incomplete.version, &marker.value).await.unwrap();
    assert_eq!(stream_feed(&f).trim(cut).await.unwrap(), TrimOutcome::Trimmed);
    let AppendOutcome::Compacted(certificate) = stream_feed(&f).append(answer).await.unwrap() else { panic!("missing proof") };
    assert_eq!(certificate.proof, key);
    let mut changed_shape = changed.clone();
    changed_shape.events[0].body = OutputBody::Status { status: TaskStatus::Working, interactions: vec![] };
    assert_eq!(stream_feed(&f).append(changed_shape).await.unwrap(), AppendOutcome::ContentConflict);
    assert_eq!(stream_feed(&f).append(changed).await.unwrap(), AppendOutcome::ContentConflict);
    assert!(f.storage.read_document(&generic).await.unwrap().is_none());
}

#[tokio::test]
async fn an_existing_final_body_without_a_stamp_finishes_with_its_original_receipt() {
    use bcs_store_api::stream::{AppendId, StreamId, StreamStorePlugin};
    let f = Fixture::new().await;
    let event = text_events(1).remove(0);
    let kind = EffectKind::AppendEvents { previous: None, events: vec![event.clone()] };
    let record = FinalTaskRecord {
        schema_version: 1, scope: scope(), sid: Sid(SID.into()), tid: event.tid.clone(),
        status: TerminalStatus::Completed, snapshot: task().content.snapshot,
        result: Payload::Inline(serde_json::json!("he")), source_commit: CommitSeq(1), finalized_at: TimestampMillis(42),
    };
    let sources = f.commit(1, vec![kind, EffectKind::SaveResult { record }]).await;
    let source = sources[0].clone();
    let fields = std::collections::BTreeMap::from([
        ("event".into(), serde_json::to_vec(&event).unwrap()),
        ("effect".into(), serde_json::to_vec(&source.effect_id).unwrap()),
    ]);
    f.storage.append(&f.layout.ev(&source.commit.sid).unwrap(),
        AppendId::Explicit(StreamId { major: 1, minor: 1 }), &fields).await.unwrap();
    let key = f.layout.effect_completion(&source.effect_id).unwrap();
    let request = AppendCommittedEvents { source, previous: None, events: vec![event] };
    assert_eq!(stream_feed(&f).append(request.clone()).await.unwrap(), AppendOutcome::Appended);
    assert!(f.storage.read_document(&key).await.unwrap().is_some());
    assert_eq!(stream_feed(&f).append(request).await.unwrap(), AppendOutcome::AlreadyApplied);
}
