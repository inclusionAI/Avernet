#![allow(clippy::unwrap_used, reason = "provider recovery assertions")]
mod common;
mod task_feed_support;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::task_feed::*;
use common::*;
use task_feed_support::*;

#[tokio::test]
async fn cold_replay_finishes_each_partial_append_exactly_once() {
    for lose_reply in [false, true] {
        for boundary in 1..=3 {
            let f = Fixture::new().await;
            let request = f.append_request(1, None, text_events(1)).await;
            f.storage.clear();
            if lose_reply { f.storage.lose_write(boundary) } else { f.storage.fail_write(boundary) };
            let _ = f.reopen().append(request.clone()).await;
            let reopened = f.reopen();
            assert!(matches!(reopened.append(request).await.unwrap(),
                AppendOutcome::Appended | AppendOutcome::AlreadyApplied));
            let RestoredTask::Live { view, .. } = reopened.restore(&scope(), &Tid(TID.into())).await.unwrap().unwrap()
                else { panic!("expected live task") };
            assert_eq!(display(&view).units[0].content, "hello");
            assert_eq!(view.covered_through, Some(event_id(1, 2)));
            assert!(f.storage.calls().iter().all(|op| !op.contains(":output-head:")));
        }
    }
}

#[tokio::test]
async fn a_cold_successor_requires_its_predecessor_to_have_finished() {
    let f = Fixture::new().await;
    let first = f.append_request(1, None, text_events(1)).await;
    // The session stream contains both entries. The completion write fails.
    f.storage.fail_write(3);
    assert!(f.reopen().append(first).await.is_err());
    let next = f.append_request(2, Some(event_id(1, 2)), text_events(2)).await;
    assert_eq!(f.reopen().append(next).await.unwrap(), AppendOutcome::OutOfOrder);
}

#[tokio::test]
async fn a_later_stream_id_and_checkpoint_cannot_prove_a_missing_text_event() {
    use bcs_service_api::port::repo::distributed::common::StoreError;

    let fixture = Fixture::new().await;
    let missing = fixture.append_request(1, None, vec![text_events(1).remove(0)]).await;
    let later = fixture.append_request(3, None, vec![text_events(3).remove(0)]).await;
    assert_eq!(fixture.feed.append(later).await.unwrap(), AppendOutcome::Appended);
    fixture.storage.clear();
    assert!(matches!(fixture.reopen().append(missing).await,
        Err(StoreError::Invalid { code }) if code == "unproven_effect"));
    assert!(fixture.storage.calls().iter().all(|call| call.starts_with("document.read ")));
}

#[tokio::test]
async fn individual_text_deltas_replay_from_the_stream_without_completion_documents() {
    use bcs_store_api::document::DocumentStorePlugin;

    let f = Fixture::new().await;
    let first = f.append_request(1, None, vec![text_events(1).remove(0)]).await;
    f.storage.lose_write(1);
    assert_eq!(f.reopen().append(first.clone()).await.unwrap(), AppendOutcome::Appended);
    let next = f.append_request(2, Some(first.events[0].id), vec![text_events(2).remove(1)]).await;
    assert_eq!(f.reopen().append(next.clone()).await.unwrap(), AppendOutcome::Appended);
    f.commit(3, vec![]).await;

    let cold = f.reopen();
    for request in [&first, &next] {
        let key = f.layout.effect_completion(&request.source.effect_id).unwrap();
        assert!(f.storage.read_document(&key).await.unwrap().is_none(), "unexpected Delta receipt {key}");
        assert_eq!(cold.append(request.clone()).await.unwrap(), AppendOutcome::AlreadyApplied);
    }
    let mut changed = next.clone();
    changed.previous = None;
    assert_eq!(cold.append(changed).await.unwrap(), AppendOutcome::ContentConflict);
    let mut changed_text = next.clone();
    if let OutputBody::Artifact { update: ArtifactUpdate::AppendText { delta }, .. } = &mut changed_text.events[0].body {
        *delta = Payload::Inline(serde_json::json!("different"));
    }
    assert_eq!(cold.append(changed_text).await.unwrap(), AppendOutcome::ContentConflict);
    let RestoredTask::Live { view, .. } = cold.restore(&scope(), &Tid(TID.into())).await.unwrap().unwrap()
        else { panic!("expected live task") };
    assert_eq!(display(&view).units[0].content, "hello");
    assert_eq!(view.covered_through, Some(next.events[0].id));
}

#[tokio::test]
async fn a_cold_delta_publisher_checks_the_checkpoint_and_rejects_a_stale_owner() {
    let f = Fixture::new().await;
    let mut delta = f.append_request(1, None, vec![text_events(1).remove(0)]).await;
    let checkpoint_read = format!("document.read {}", f.layout.ckpt(&delta.source.commit.sid).unwrap());
    delta.source.require_current_owner = true;
    let owner = delta.source.commit.owner.clone();
    delta.source.commit.owner.epoch.0 += 1;
    f.storage.clear();
    assert!(matches!(f.reopen().append_delta(delta.clone()).await,
        Err(bcs_service_api::port::repo::distributed::common::StoreError::NotApplied { code })
            if code == "effect_owner_changed"));
    assert!(f.storage.calls().iter().any(|op| op == &checkpoint_read));
    assert!(f.storage.calls().iter().all(|op| !op.starts_with("stream.append ")));

    delta.source.commit.owner = owner;
    f.storage.clear();
    assert_eq!(f.reopen().append_delta(delta).await.unwrap(), AppendOutcome::Appended);
    assert!(f.storage.calls().iter().any(|op| op == &checkpoint_read));
}
