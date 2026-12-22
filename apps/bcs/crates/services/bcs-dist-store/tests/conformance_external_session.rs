use bcs_dist_store::external_session::StoreExternalSessionDirectory;
use bcs_test_support::contract::distributed::{
    ContractResult, external_session::external_session_directory_port_contract_tests,
};
use bcs_test_support::store_model::Model;
use std::sync::Arc;

#[tokio::test]
async fn conformance_shared_external_session_directory() -> ContractResult {
    let store = StoreExternalSessionDirectory::new("contract", Arc::new(Model::default()))?;
    external_session_directory_port_contract_tests(&store).await
}
