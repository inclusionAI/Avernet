use std::sync::{Arc, Mutex};
use async_trait::async_trait;
use bcs_edge_permission::DirectedEdgeCore;
use bcs_service_api::{ServiceResult, port::repo::directed_edge::DirectedEdgeRepoPort, types::directed_edge::*};

#[derive(Default)]
struct RecordingRepo(Mutex<Vec<DirectedEdgeCommand>>);
#[async_trait]
impl DirectedEdgeRepoPort for RecordingRepo {
    async fn execute(&self, command: &DirectedEdgeCommand, action: DirectedEdgeAction) -> ServiceResult<DirectedEdgeResult> {
        assert_eq!(action, DirectedEdgeAction::Get, "invalid grants must not reach the repo");
        self.0.lock().expect("record").push(command.clone());
        Ok(DirectedEdgeResult { env: "test".into(), state: DirectedEdgeState::Absent, outcome: None })
    }
}
#[tokio::test]
async fn conformance_directed_core_validates_before_repository_delegation() {
    let repo = Arc::new(RecordingRepo::default());
    let core = DirectedEdgeCore::new(repo.clone());
    let command = DirectedEdgeCommand { from_bot_id: "A".into(), to_bot_id: "B".into(), provider_id: "P".into() };
    bcs_test_support::contract::directed_edge::directed_edge_core_service_contract_tests(&core, &command).await;
    let calls = repo.0.lock().expect("record");
    assert_eq!(calls.len(), 1);
    assert_eq!(calls[0].provider_id, "P");
    assert_eq!(calls[0].from_bot_id, "A");
    assert_eq!(calls[0].to_bot_id, "B");
}
