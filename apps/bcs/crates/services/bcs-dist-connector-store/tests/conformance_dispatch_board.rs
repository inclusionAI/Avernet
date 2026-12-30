//! Conformance entries: the dispatch-board providers (`StoreDispatchQueue`,
//! `StoreHeldDispatch`, `StoreCommandFeed`) against the shared port harnesses.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod common;

use bcs_dist_model::*;
use bcs_test_support::contract::distributed::dispatch::{
    command_feed_port_contract_tests, dispatch_queue_port_contract_tests, held_dispatch_port_contract_tests,
};
use common::*;
use bcs_service_api::port::repo::distributed::dispatch::DispatchQueuePort;
use std::sync::Arc;

#[tokio::test]
async fn conformance_store_dispatch_queue() {
    let store = Arc::new(Recorder::default());
    WorkerFixture::new(&store).create().await;
    dispatch_queue_port_contract_tests(&queue(&store), claim_request(&instance("conn-03")))
        .await
        .unwrap();
}

#[tokio::test]
async fn conformance_store_command_feed() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    worker.notify().await;
    let mut feed = queue(&store).notifications(pool(), instance("conn-03")).await.unwrap();
    feed.assign(&[assignment(0, "conn-03", 1, None)]);
    command_feed_port_contract_tests(feed.as_mut(), &did()).await.unwrap();
}

#[tokio::test]
async fn conformance_store_held_dispatch() {
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    worker.create().await;
    let mut held = acquire(&queue(&store), &instance("conn-03")).await;
    held.begin_send(start_op()).await.unwrap();
    held.record_acceptance(accepted(start_op())).await.unwrap();
    // The Connector persists the send before observing remote acceptance.
    worker.push(pending(1)).await;
    held.begin_send(input_op(1)).await.unwrap();
    held_dispatch_port_contract_tests(held.as_mut(), &worker, committed_input(1), accepted(input_op(1)))
        .await
        .unwrap();
    assert_eq!(held.view().execution.confirmed_input_through, Some(InputSeq(1)));
}

#[tokio::test]
async fn conformance_fenced_direct_message_recovery() {
    use bcs_service_api::port::repo::distributed::{dispatch::HolderError, ownership::Liveness};
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    let mut spec = dispatch_spec(&did());
    spec.downstream_context = None;
    worker.create_spec(spec).await;
    let mut held = acquire(&queue(&store), &instance("conn-03")).await;
    let message = DirectMessage {
        context_id: Some("assigned".into()),
        result: Payload::Inline(serde_json::json!({"state":"completed", "extra":null})),
    };
    assert!(held.record_direct_message(start_op(), message.clone()).await.is_err());
    held.begin_send(start_op()).await.unwrap();
    store.clear();
    store.lose_write(1);
    held.record_direct_message(start_op(), message.clone()).await.unwrap();
    held.record_direct_message(start_op(), message.clone()).await.unwrap();
    assert_eq!(store.count("json.mutate"), 1, "lost write reply does not duplicate acceptance");
    assert_eq!(held.view().execution.direct_message.as_ref(), Some(&message));
    assert_eq!(held.view().execution.phase, DispatchPhase::Accepted);
    assert!(held.begin_send(start_op()).await.is_err());
    assert!(held.record_acceptance(accepted(start_op())).await.is_err());
    let changed = DirectMessage { result: Payload::Inline(serde_json::json!({})), ..message.clone() };
    assert!(held.record_direct_message(start_op(), changed).await.is_err());
    let board = queue_with(&store, Arc::new(FixedLiveness(Liveness::Dead)), config(1));
    let replacement = acquire(&board, &instance("conn-04")).await;
    assert_eq!(replacement.view().execution.direct_message.as_ref(), Some(&message));
    assert_eq!(held.record_direct_message(start_op(), message).await, Err(HolderError::Lost));
}

#[tokio::test]
async fn conformance_direct_message_slot_holds_the_inline_limit_and_bounded_context() {
    let store = Arc::new(Recorder::default());
    let mut spec = dispatch_spec(&did());
    spec.downstream_context = None;
    WorkerFixture::new(&store).create_spec(spec).await;
    let mut held = acquire(&queue(&store), &instance("conn-03")).await;
    held.begin_send(start_op()).await.unwrap();
    let limit = PHASE_ONE_OUTPUT_LIMITS.inline_threshold_bytes as usize;
    let reply = |size| DirectMessage {
        context_id: Some("c".repeat(254)),
        result: Payload::Inline(serde_json::Value::String("x".repeat(size - 2))),
    };
    assert!(held.record_direct_message(start_op(), reply(limit + 1024)).await.is_err());
    held.record_direct_message(start_op(), reply(limit)).await.unwrap();
    assert_eq!(held.refresh().await.unwrap().execution.direct_message, Some(reply(limit)));
}

#[tokio::test]
async fn conformance_late_binding_is_once_per_task_and_fenced() {
    use bcs_service_api::port::repo::distributed::{dispatch::HolderError, ownership::Liveness};
    let store = Arc::new(Recorder::default());
    let worker = WorkerFixture::new(&store);
    let mut spec = dispatch_spec(&did());
    spec.downstream_context = None;
    worker.create_spec(spec).await;
    let mut held = acquire(&queue(&store), &instance("conn-03")).await;
    held.begin_send(start_op()).await.unwrap();
    let mut first = accepted(start_op());
    first.remote.context_id = None;
    held.record_acceptance(first).await.unwrap();
    store.clear();
    let other_task = RemoteTaskRef { task_id: "wrong".into(), ..remote() };
    assert!(held.bind_context(other_task).await.is_err());
    let invalid = RemoteTaskRef { context_id: Some("bad\n".into()), ..remote() };
    assert!(held.bind_context(invalid).await.is_err());
    store.lose_write(1);
    held.bind_context(remote()).await.unwrap();
    held.bind_context(remote()).await.unwrap();
    let other_context = RemoteTaskRef { context_id: Some("other".into()), ..remote() };
    assert!(held.bind_context(other_context).await.is_err());
    assert_eq!(store.count("json.mutate"), 1);
    let board = queue_with(&store, Arc::new(FixedLiveness(Liveness::Dead)), config(1));
    let replacement = acquire(&board, &instance("conn-04")).await;
    assert_eq!(replacement.view().execution.remote, Some(remote()));
    assert_eq!(held.bind_context(remote()).await, Err(HolderError::Lost));
}
