#[allow(dead_code)]
mod directed_support;
use bcs_edge_permission_store::DbDirectedEdgeStore;

#[tokio::test]
async fn conformance_directed_sqlite_repository() {
    let (_, store): (_, DbDirectedEdgeStore) = directed_support::fixture().await;
    bcs_test_support::contract::directed_edge::directed_edge_repo_port_contract_tests(
        &store, &directed_support::command("A", "B"),
    ).await;
}
