#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "inbox retention assertions"
)]
mod common;
use bcs_dist_model::*;
use bcs_dist_store::{inbox::*, layout::KeyLayout};
use bcs_service_api::port::repo::distributed::inbox::*;
use bcs_store_api::document::DocumentStorePlugin;
use common::*;
use std::sync::Arc;

fn layout() -> KeyLayout {
    KeyLayout::new("test", "retention").unwrap()
}
fn config() -> InboxProducerConfig {
    InboxProducerConfig::new(BackendId("model".into()))
}
fn provider(store: Arc<Recorder>, cfg: InboxProducerConfig) -> StoreInboxProducer {
    StoreInboxProducer::new(
        Arc::new(
            bcs_dist_store::budget::SharedScanBudget::new(
                bcs_dist_store::budget::ScanBudgetConfig::default(),
            )
            .unwrap(),
        ),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        store.clone(),
        store.clone(),
        store,
        layout(),
        Arc::new(FixedClock(100)),
        cfg,
    )
    .unwrap()
}
fn request(id: &str) -> AdmitRequest {
    AdmitRequest {
        scope: scope(),
        input: user_input(id, "hello"),
        create_session: Some(spec("g")),
        create_task: Some(task()),
    }
}

#[tokio::test]
async fn later_admissions_retain_the_original_admission_record() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone(), config());
    for id in ["first", "second", "third"] {
        p.admit(request(id)).await.unwrap();
    }
    assert!(store
        .model
        .read_document(&layout().admission(&scope(), &InputId("first".into())).unwrap())
        .await
        .unwrap()
        .is_some());
}

#[tokio::test]
async fn uncertain_create_is_retried_by_the_same_input_id() {
    let store = Arc::new(Recorder::default());
    let p = provider(store.clone(), config());
    store.lose_write(1);
    assert!(p.admit(request("retry")).await.is_err());

    let key = layout()
        .admission(&scope(), &InputId("retry".into()))
        .unwrap();
    assert!(store.model.read_document(&key).await.unwrap().is_some());
    let retry = p.admit(request("retry")).await.unwrap();
    assert!(matches!(retry, AdmitOutcome::Duplicate(_)));
    let admission = store.model.read_document(&key).await.unwrap().unwrap();
    assert!(admission.value.get("request").is_some());
    assert!(admission.value.get("intent").is_none());
    assert!(admission.value.get("sequence").is_none());
}
