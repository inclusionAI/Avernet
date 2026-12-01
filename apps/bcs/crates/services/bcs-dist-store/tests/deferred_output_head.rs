#![allow(clippy::unwrap_used, reason = "provider conformance assertions")]
mod common;
mod task_feed_support;

use bcs_dist_model::*;
use bcs_dist_store::task_feed::TaskFeedConfig;
use bcs_service_api::port::repo::distributed::task_feed::*;
use bcs_store_api::document::DocumentStorePlugin;
use common::*;
use task_feed_support::*;

#[tokio::test]
async fn one_head_write_keeps_partial_batches_invisible_and_reopens_after_lost_completion() {
    let f = Fixture::new().await;
    let writer = f.with_config(TaskFeedConfig {
        defer_append_head_update: true,
        ..Default::default()
    });
    let sid = Sid(SID.into());
    let tid = Tid(TID.into());
    let head = f.layout.output_head(&sid).unwrap();
    let first = f.append_request(1, None, text_events(1)).await;
    let pause = f.storage.pause_after("stream.append", &f.layout.ev(&sid).unwrap(), 1);
    f.storage.clear();
    let request = first.clone();
    let pending = tokio::spawn(async move { writer.append(request).await });
    pause.reached().await;
    let Some(RestoredTask::Live { view, .. }) = f.reopen().restore(&scope(), &tid).await.unwrap() else {
        panic!("live task");
    };
    assert!(display(&view).units.is_empty());
    pause.resume();
    assert_eq!(pending.await.unwrap().unwrap(), AppendOutcome::Appended);
    assert_eq!(f.storage.calls().iter().filter(|call|
        (call.starts_with("document.create ") || call.starts_with("document.replace "))
            && call.ends_with(&head)).count(), 1);
    let raw = f.storage.read_document(&head).await.unwrap().unwrap();
    assert!(raw.value["completed_head"].is_null());
    assert_eq!(raw.value["pending"]["visible_on_completion"], true);
    let Some(RestoredTask::Live { view, .. }) = f.reopen().restore(&scope(), &tid).await.unwrap() else {
        panic!("live task");
    };
    assert_eq!(display(&view).units[0].content, serde_json::json!("hello"));

    let writer = f.with_config(TaskFeedConfig { defer_append_head_update: true, ..Default::default() });
    let next = f.append_request(2, Some(event_id(1, 2)), text_events(2)).await;
    // A two-event batch writes its reservation, both streams for each event,
    // then the completion. Its lost reply cannot trigger another head write.
    f.storage.clear();
    f.storage.lose_write(6);
    assert_eq!(writer.append(next.clone()).await.unwrap(), AppendOutcome::Appended);
    let raw = f.storage.read_document(&head).await.unwrap().unwrap();
    assert_eq!(raw.value["completed_head"], serde_json::to_value(event_id(1, 2)).unwrap());
    assert_eq!(f.reopen().append(next).await.unwrap(), AppendOutcome::AlreadyApplied);
    assert_eq!(
        f.reopen().append(first).await.unwrap(),
        AppendOutcome::AlreadyApplied,
    );
    assert_eq!(f.storage.calls().iter().filter(|call|
        call.starts_with("document.replace ") && call.ends_with(&head)).count(), 1);
}

#[tokio::test]
async fn retry_after_partial_append_can_reopen_with_default_writer_settings() {
    let f = Fixture::new().await;
    let writer = f.with_config(TaskFeedConfig {
        defer_append_head_update: true,
        ..Default::default()
    });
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
    assert!(reopened.restore(&scope(), &Tid(TID.into())).await.is_err());
}
