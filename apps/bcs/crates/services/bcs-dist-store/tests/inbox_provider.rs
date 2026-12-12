#![allow(clippy::unwrap_used, reason = "Inbox provider contract assertions")]
mod common;
use bcs_dist_model::*;
use bcs_dist_store::{budget::*, inbox::*, layout::KeyLayout};
use bcs_service_api::port::repo::distributed::{common::StoreError, inbox::*};
use bcs_store_api::StoreCapability;
use common::*;
use std::sync::Arc;

fn provider(
    store: Arc<Recorder>,
    config: InboxProducerConfig,
) -> Result<StoreInboxProducer, StoreError> {
    StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(ScanBudgetConfig::default()).unwrap()),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        store.clone(),
        store.clone(),
        store,
        KeyLayout::new("test", "provider").unwrap(),
        Arc::new(FixedClock(100)),
        config,
    )
}

#[tokio::test]
async fn provider_without_kv_or_pool_observation_accepts_and_replays_input() {
    let store = Arc::new(Recorder::without_capability(StoreCapability::Kv));
    store.observe_pool(None);
    let p = provider(store.clone(), InboxProducerConfig::new(BackendId("model".into()))).unwrap();
    assert!(store.calls().is_empty(), "startup must not perform IO");

    let request = AdmitRequest {
        scope: scope(),
        input: user_input("first-start", "hello"),
        create_session: Some(spec("g")),
        create_task: Some(task()),
    };
    let first = p.admit(request.clone()).await.unwrap();
    assert!(matches!(first, AdmitOutcome::Accepted(_)));
    assert!(matches!(p.admit(request).await.unwrap(), AdmitOutcome::Duplicate(_)));
    assert!(store.calls().iter().all(|call| !call.starts_with("kv.")));
}

#[test]
fn startup_still_rejects_incompatible_shared_scan_budget() {
    let store = Arc::new(Recorder::without_capability(StoreCapability::Kv));
    store.observe_pool(None);
    let mut config = InboxProducerConfig::new(BackendId("model".into()));
    // The default shared budget advertises eight permits for a pool of 32.
    // The same budget would exceed one quarter of a pool of 16.
    config.connection_pool_size = 16;
    assert!(matches!(
        provider(store.clone(), config),
        Err(StoreError::Invalid { code }) if code == "shared_scan_budget_profile"
    ));
    assert!(store.calls().is_empty());
}
