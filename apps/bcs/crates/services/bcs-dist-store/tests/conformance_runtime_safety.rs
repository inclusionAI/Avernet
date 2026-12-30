#![allow(clippy::unwrap_used, reason = "real provider conformance assertions")]
mod common;
mod inbox_support;
use bcs_dist_model::*;
use bcs_dist_store::{budget::*, task_feed::StoreTaskFeed};
use bcs_test_support::contract::distributed::runtime_safety::*;
use inbox_support::Fixture;
#[tokio::test(start_paused = true)]
async fn conformance_shared_scan_budget() {
    scan_budget_port_contract_tests(&SharedScanBudget::new(Default::default()).unwrap());
}
#[tokio::test]
async fn conformance_terminal_task_evidence() {
    let f = Fixture::new().await;
    f.admit("contract-input").await;
    let feed: &StoreTaskFeed = f.feed.as_ref();
    terminal_task_evidence_port_contract_tests(
        feed,
        &common::scope(),
        &Tid(common::TID.into()),
        None,
    )
    .await
    .unwrap();
}
