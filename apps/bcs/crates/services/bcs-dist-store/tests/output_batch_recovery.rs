#![allow(clippy::unwrap_used, reason = "provider conformance assertions")]
mod common;
mod task_feed_support;

use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::task_feed::*;
use bcs_store_api::document::DocumentStorePlugin;
use common::*;
use task_feed_support::*;

#[tokio::test]
async fn stream_readers_can_resume_a_partial_batch_after_lost_completion() {
    let f = Fixture::new().await;
    let writer = f.reopen();
    let sid = Sid(SID.into());
    let tid = Tid(TID.into());
    let first = f.append_request(1, None, text_events(1)).await;
    let pause = f.storage.pause_after("stream.append", &f.layout.ev(&sid).unwrap(), 1);
    f.storage.clear();
    let request = first.clone();
    let pending = tokio::spawn(async move { writer.append(request).await });
    pause.reached().await;
    let Some(RestoredTask::Live { view, .. }) = f.reopen().restore(&scope(), &tid).await.unwrap() else {
        panic!("live task");
    };
    assert_eq!(display(&view).units[0].content, serde_json::json!("he"));
    assert_eq!(view.covered_through, Some(event_id(1, 1)));
    pause.resume();
    assert_eq!(pending.await.unwrap().unwrap(), AppendOutcome::Appended);
    let Some(RestoredTask::Live { view, .. }) = f.reopen().restore(&scope(), &tid).await.unwrap() else {
        panic!("live task");
    };
    assert_eq!(display(&view).units[0].content, serde_json::json!("hello"));

    let writer = f.reopen();
    let next = f.append_request(2, Some(event_id(1, 2)), text_events(2)).await;
    // Each row is appended once, followed by the shared completion.
    f.storage.clear();
    f.storage.lose_write(3);
    assert_eq!(writer.append(next.clone()).await.unwrap(), AppendOutcome::Appended);
    assert_eq!(f.reopen().append(next).await.unwrap(), AppendOutcome::AlreadyApplied);
    assert_eq!(
        f.reopen().append(first).await.unwrap(),
        AppendOutcome::AlreadyApplied,
    );
}

#[tokio::test]
async fn retry_after_partial_append_validates_the_batch_completion_digest() {
    let f = Fixture::new().await;
    let writer = f.reopen();
    let request = f.append_request(1, None, text_events(1)).await;
    f.storage.clear();
    f.storage.fail_write(3);
    assert!(writer.append(request.clone()).await.is_err());
    let reopened = f.reopen();
    assert_eq!(reopened.append(request.clone()).await.unwrap(), AppendOutcome::Appended);

    let key = f.layout.effect_completion(&request.source.effect_id).unwrap();
    let receipt = f.storage.read_document(&key).await.unwrap().unwrap();
    let mut forged = receipt.value.clone();
    forged["digest"] = serde_json::json!("different");
    f.storage.replace_document(&key, receipt.version, &forged).await.unwrap();
    assert_eq!(reopened.append(request).await.unwrap(), AppendOutcome::ContentConflict);
}
