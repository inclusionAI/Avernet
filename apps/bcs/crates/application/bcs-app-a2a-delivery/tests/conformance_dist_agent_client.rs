//! Conformance entry: `A2aDistAgentClient` against the shared port harness
//! (definite pre-send failure, ambiguous send, cancel without an answer).
use async_trait::async_trait;
use bcs_a2a_binding_api::{
    Events,
    delivery::{HttpCallTarget, HttpDeliveryPeer},
    dist::{DistAgentResolver, ResolvedAgent},
};
use bcs_a2a_client_support::HttpCallHeaders;
use bcs_app_a2a_delivery::dist_agent::A2aDistAgentClient;
use bcs_dist_model::*;
use bcs_service_api::ServiceResult;
use bcs_service_api::port::dist_agent::StableSendRequest;
use bcs_service_api::types::a2a::A2aUpdateMode;
use bcs_service_api::types::a2a_bot::{A2aBinding, A2aInterface};
use bcs_test_support::contract::distributed::services::dist_agent_client_port_contract_tests;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

/// The first resolution fails (nothing can be sent); later ones succeed.
struct FailsOnce {
    url: String,
    failed: AtomicBool,
}

#[async_trait]
impl DistAgentResolver for FailsOnce {
    async fn resolve(&self, _: &AgentId) -> Result<ResolvedAgent, String> {
        if !self.failed.swap(true, Ordering::SeqCst) {
            return Err("target_unresolved".into());
        }
        Ok(ResolvedAgent {
            required_extensions: vec![],
            interface: A2aInterface {
                url: self.url.clone(),
                tenant: None,
                protocol_version: "1.0".into(),
                binding: A2aBinding::JsonRpc,
                update_mode: A2aUpdateMode::Stream,
            },
            bearer: None,
            extensions: Vec::new(),
        })
    }
}

/// An in-memory peer that answers every request with 503: nothing can be concluded.
struct UnavailablePeer;

#[async_trait]
impl HttpDeliveryPeer for UnavailablePeer {
    fn validate_target(&self, target: &HttpCallTarget) -> ServiceResult<()> {
        target.validate_headers()
    }
    async fn send_message(&self, _: &HttpCallTarget, _: &a2a::SendMessageRequest) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        Err(a2a::A2AError::internal("A2A HTTP 503"))
    }
    async fn send_streaming_message(&self, _: &HttpCallTarget, _: &a2a::SendMessageRequest) -> Result<Events, a2a::A2AError> {
        Err(a2a::A2AError::internal("A2A HTTP 503"))
    }
    async fn get_task(&self, _: &HttpCallTarget, _: &a2a::GetTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        Err(a2a::A2AError::internal("A2A HTTP 503"))
    }
    async fn cancel_task(&self, _: &HttpCallTarget, _: &a2a::CancelTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        Err(a2a::A2AError::internal("A2A HTTP 503"))
    }
    async fn subscribe_to_task(&self, _: &HttpCallTarget, _: &a2a::SubscribeToTaskRequest) -> Result<Events, a2a::A2AError> {
        Err(a2a::A2AError::internal("A2A HTTP 503"))
    }
}

#[tokio::test]
async fn conformance_a2a_dist_agent_client() {
    let resolver = FailsOnce { url: "http://127.0.0.1:9000/rpc".into(), failed: AtomicBool::new(false) };
    let client = A2aDistAgentClient::new(Arc::new(resolver), Arc::new(UnavailablePeer));

    let target = AgentId("agent-analyst".into());
    let request = |id: &str| StableSendRequest {
        request_id: RequestId(id.into()),
        context_id: None,
        payload: Payload::Inline(serde_json::json!({"parts": [{"text": "hi"}]})),
    };
    let remote = RemoteTaskRef { hitl: false, task_id: "rt-1".into(), context_id: None };
    dist_agent_client_port_contract_tests(
        &client,
        &target,
        request("not-sent"),
        request("ambiguous"),
        &remote,
        RequestId("cancel-1".into()),
    )
    .await
    .unwrap();
}
