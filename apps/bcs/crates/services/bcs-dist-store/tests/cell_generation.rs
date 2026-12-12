#![allow(clippy::unwrap_used, reason = "test assertions")]

mod common;

use bcs_dist_store::{cell_generation::ensure_cell_generation, layout::KeyLayout};
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_store_api::{Version, document::DocumentStorePlugin};
use common::Recorder;
use serde_json::json;
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};

const KEY: &str = "bcn:v1:cell-a:test:cell-gen";

fn layout() -> KeyLayout {
    KeyLayout::new("cell-a", "test").unwrap()
}

fn fenced() -> StoreError {
    StoreError::NotApplied {
        code: "cell_write_fenced".into(),
    }
}

#[tokio::test]
async fn concurrent_acquisition_and_a_lost_ack_advance_each_grant_once() {
    let store = Arc::new(Recorder::default());
    let layout = layout();
    let first = ensure_cell_generation(store.as_ref(), &layout, "a", 0, 0, || true)
        .await
        .unwrap();
    assert_eq!(first.get(), 1);

    let stale_read = store.pause_after("document.read", KEY, 1);
    let delayed = tokio::spawn({
        let store = store.clone();
        let layout = layout.clone();
        async move { ensure_cell_generation(store.as_ref(), &layout, "b", 2, 0, || true).await }
    });
    stale_read.reached().await;
    store.model.lose_next_response();
    let winner = ensure_cell_generation(store.as_ref(), &layout, "b", 2, 0, || true)
        .await
        .unwrap();
    stale_read.resume();

    assert_eq!(winner.get(), 2);
    assert_eq!(delayed.await.unwrap().unwrap(), winner);
    assert_eq!(
        ensure_cell_generation(store.as_ref(), &layout, "b", 2, 2, || true)
            .await
            .unwrap(),
        winner,
    );
    let persisted = store.model.read_document(KEY).await.unwrap().unwrap();
    assert_eq!(persisted.version, Version(2));
    assert_eq!(
        persisted.value,
        json!({"gen": 2, "owner": "b", "revision": 2, "min_gen": 2})
    );
}

#[tokio::test]
async fn a_generation_floor_bridges_replication_lag_and_rejects_stale_grants() {
    let old_replica = Recorder::default();
    let layout = layout();
    let first = ensure_cell_generation(&old_replica, &layout, "a", 0, 0, || true)
        .await
        .unwrap();
    assert_eq!(first.get(), 1);

    // The C-side replica has seen A's grant but hasn't observed generation 9
    // assigned at B. The authoritative C grant supplies a higher floor.
    let taken = ensure_cell_generation(&old_replica, &layout, "c", 5, 10, || true)
        .await
        .unwrap();
    assert_eq!(taken.get(), 10);
    assert_eq!(
        ensure_cell_generation(&old_replica, &layout, "b", 2, 9, || true).await,
        Err(fenced()),
    );
    assert_eq!(
        ensure_cell_generation(&old_replica, &layout, "b", 5, 10, || true).await,
        Err(fenced()),
    );
    assert_eq!(
        ensure_cell_generation(&old_replica, &layout, "c", 5, 11, || true).await,
        Err(fenced()),
    );
    assert_eq!(
        ensure_cell_generation(&old_replica, &layout, "c", 5, 9, || true).await,
        Err(fenced()),
    );
    assert_eq!(
        old_replica
            .model
            .read_document(KEY)
            .await
            .unwrap()
            .unwrap()
            .version,
        Version(2),
    );
}

#[tokio::test]
async fn revocation_after_the_read_prevents_a_delayed_grant_write() {
    let store = Recorder::default();
    let layout = layout();
    let permitted = AtomicBool::new(true);
    let pause = store.pause_after("document.read", KEY, 1);
    let acquire = ensure_cell_generation(&store, &layout, "b", 2, 0, || {
        permitted.load(Ordering::SeqCst)
    });
    let revoke = async {
        pause.reached().await;
        permitted.store(false, Ordering::SeqCst);
        pause.resume();
    };
    let (result, ()) = tokio::join!(acquire, revoke);
    assert_eq!(result, Err(fenced()));
    assert!(store.model.read_document(KEY).await.unwrap().is_none());

    store.clear();
    assert_eq!(
        ensure_cell_generation(&store, &layout, "b", 2, 0, || false).await,
        Err(fenced()),
    );
    assert!(store.calls().is_empty());
}
