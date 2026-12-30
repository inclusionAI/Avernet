#![allow(
    clippy::unwrap_used,
    reason = "runtime drain conformance"
)]
mod processor_support;
mod support;
use processor_support::*;
use std::sync::Arc;
#[tokio::test]
async fn conformance_idle_runtime_drain() {
    let f = Fixture::new(Arc::new(FinishingRunner::default())).await;
    let runtime: &bcs_dist_worker::WorkerRuntime = f.runtime.as_ref();
    bcs_test_support::contract::distributed::services::dist_runtime_control_port_contract_tests(
        runtime,
    )
    .await
    .unwrap();
}
