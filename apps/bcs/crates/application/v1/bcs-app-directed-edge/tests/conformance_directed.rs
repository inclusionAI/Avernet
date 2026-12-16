#![allow(clippy::unwrap_used, clippy::expect_used)]
use std::sync::{Arc, Mutex};
use async_trait::async_trait;
use bcs_bot::core::{BotCore, ProviderCore};
use bcs_bot_store::{MemoryBotRepo, provider::MemoryProviderStore};
use bcs_edge_permission::DirectedEdgeCore;
use bcs_app_directed_edge::DirectedEdgeManagement;
use bcs_edge_log_context::*;
use bcs_service_api::{ProviderAuthMode, ProviderCoreService, ServiceError, ServiceResult};
use bcs_service_api::application::v1::{ApplicationError, directed_edge::{DirectedEdgeRequest, DirectedEdgeService}};
use bcs_service_api::port::repo::directed_edge::DirectedEdgeRepoPort;
use bcs_service_api::types::directed_edge::*;

#[derive(Default)]
struct RecordingRepo(Mutex<Vec<DirectedEdgeCommand>>, Mutex<Vec<EdgeLogContext>>);
#[async_trait]
impl DirectedEdgeRepoPort for RecordingRepo {
    async fn execute(&self, c: &DirectedEdgeCommand, action: DirectedEdgeAction) -> ServiceResult<DirectedEdgeResult> {
        self.0.lock().unwrap().push(c.clone());
        self.1.lock().unwrap().push(current_edge_log_context());
        if c.to_bot_id == "broken" { return Err(ServiceError::InternalError("private-storage-detail".into())); }
        if c.to_bot_id == "forbidden" { return Err(ServiceError::Forbidden("private-forbidden-detail".into())); }
        Ok(DirectedEdgeResult { env: "server-env".into(), state: DirectedEdgeState::Approved,
            outcome: match action { DirectedEdgeAction::Get => None, DirectedEdgeAction::Grant => Some(DirectedEdgeOutcome::Created), DirectedEdgeAction::Revoke => Some(DirectedEdgeOutcome::Revoked) } })
    }
}
fn request(token: &str, from: &str, to: &str) -> DirectedEdgeRequest {
    DirectedEdgeRequest { provider_admin_token: token.into(), from_bot_id: from.into(), to_bot_id: to.into() }
}

#[tokio::test]
async fn authenticates_real_provider_credentials_before_the_repo_and_preserves_context() {
    let dir = tempfile::tempdir().unwrap();
    let providers = Arc::new(MemoryProviderStore::new());
    let bots = Arc::new(MemoryBotRepo::with_base_dir(dir.path().to_path_buf()));
    let registry = Arc::new(BotCore::with_provider_repos(bots, providers.clone(), providers.clone(), providers.clone()));
    let provider_core = Arc::new(ProviderCore::new(providers.clone(), providers.clone(), providers, registry));
    let registered = provider_core.register_provider("fixture".into(), Some("https://provider.example.com/test".into()),
        ProviderAuthMode::StaticBearer, "test-owner".into(), None, None).await.unwrap();
    let contract_repo = Arc::new(RecordingRepo::default());
    let contract_service = DirectedEdgeManagement::new(provider_core.clone(), Arc::new(DirectedEdgeCore::new(contract_repo.clone())), "server-env".into());
    bcs_test_support::contract::directed_edge::directed_edge_service_contract_tests(
        &contract_service, &registered.provider_admin_token, "A", "B",
    ).await;
    assert_eq!(contract_repo.0.lock().unwrap().len(), 1, "only valid authenticated GET reaches the repo");
    assert_eq!(contract_repo.1.lock().unwrap()[0].request_id(), "missing");
    let (_, logs) = bcs_test_support::capture_request_logs("test-request", with_edge_log_context(EdgeLogContext {
        request_id: Some("test-request".into()), trace_id: Some("test-trace".into()),
        subject: Some(EdgeLogSubject::Provider("untrusted-ambient".into())),
    }, async {
        let repo = Arc::new(RecordingRepo::default());
        let service = DirectedEdgeManagement::new(provider_core.clone(), Arc::new(DirectedEdgeCore::new(repo.clone())), "server-env".into());
        assert!(matches!(service.execute(request("invalid", "A", "B"), DirectedEdgeAction::Grant).await, Err(ApplicationError::Unauthenticated)));
        assert!(repo.0.lock().unwrap().is_empty());
        let admin = &registered.provider_admin_token;
        for (from, to) in [("A", "A"), ("human_42", "B"), ("A", " B"), ("", "B"), ("A\nforged-log", "B")] {
            assert!(matches!(service.execute(request(admin, from, to), DirectedEdgeAction::Grant).await, Err(ApplicationError::InvalidInput {..})));
        }
        assert!(repo.0.lock().unwrap().is_empty());
        let result = service.execute(request(admin, "A", "B"), DirectedEdgeAction::Get).await.unwrap();
        assert_eq!(result.env, "server-env");
        let command = repo.0.lock().unwrap()[0].clone();
        assert_eq!(command.provider_id, registered.provider.provider_id);
        let context = repo.1.lock().unwrap()[0].clone();
        assert_eq!(context.trace_id.as_deref(), Some("test-trace"));
        assert_eq!(context.request_id(), "test-request");
        assert_eq!(context.provider_id(), registered.provider.provider_id);
        assert!(matches!(service.execute(request("invalid", "A", "B"), DirectedEdgeAction::Get).await, Err(ApplicationError::Unauthenticated)));
        assert!(matches!(service.execute(request(admin, "A", "A"), DirectedEdgeAction::Get).await, Err(ApplicationError::InvalidInput {..})));
        assert!(service.execute(request(admin, "A", "broken"), DirectedEdgeAction::Get).await.is_err());
        for action in [DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
            service.execute(request(admin, "A", "B"), action).await.unwrap();
        }
        let error = service.execute(request(admin, "A", "broken"), DirectedEdgeAction::Grant).await.unwrap_err();
        assert!(!error.to_string().contains("private-storage-detail"));
        let error = service.execute(request(admin, "A", "forbidden"), DirectedEdgeAction::Grant).await.unwrap_err();
        assert!(matches!(error, ApplicationError::Forbidden(_)));
        let count = repo.0.lock().unwrap().len();
        provider_core.set_provider_disabled(&registered.provider.provider_id, admin, "test-owner", true).await.unwrap();
        assert!(matches!(service.execute(request(admin, "A", "B"), DirectedEdgeAction::Revoke).await, Err(ApplicationError::Unauthenticated)));
        assert_eq!(repo.0.lock().unwrap().len(), count);
    })).await;
    assert_eq!(current_edge_log_context(), EdgeLogContext::default());
    let events: Vec<_> = logs.iter().filter(|e| e["target"] == "bcs_directed_edges").collect();
    assert_eq!(events.len(), 2);
    assert!(events.iter().all(|e| e["fields"]["operation"] != "get"));
    assert!(events.iter().all(|e| e["fields"]["result"] == "success"));
    assert!(events.iter().all(|e| e["fields"].get("error_kind").is_none()));
    for event in events {
        let fields = &event["fields"];
        assert_eq!(fields["request_id"], "test-request");
        assert_eq!(fields["traceId"], "test-trace");
        assert!(fields.get("provider_id").is_none());
        assert_eq!(fields["caller_type"], "provider");
        assert_eq!(fields["actor_id"], registered.provider.provider_id);
        assert_eq!(fields["providerId"], registered.provider.provider_id);
        let text = event.to_string();
        assert!(!text.contains(&registered.provider_admin_token));
        assert!(!text.contains("Authorization"));
        assert!(!text.contains("private-storage-detail"));
        assert!(!text.contains("private-forbidden-detail"));
    }
    let warnings: Vec<_> = logs.iter().filter(|e| e["target"] == "bcs_business_warning").collect();
    assert_eq!(warnings.len(), 12);
    for event in &warnings {
        let fields = &event["fields"];
        assert_eq!(fields["request_id"], "test-request");
        assert_eq!(fields["traceId"], "test-trace");
        assert_eq!(fields["result"], "failed");
        assert!(matches!(fields["operation"].as_str(), Some("get") | Some("grant") | Some("revoke")));
        if fields["error_kind"] == "unauthenticated" {
            assert_eq!(fields["caller_type"], "missing");
            assert_eq!(fields["actor_id"], "missing");
            assert_eq!(fields["providerId"], "missing");
        } else {
            assert_eq!(fields["caller_type"], "provider");
            assert_eq!(fields["actor_id"], registered.provider.provider_id);
            assert_eq!(fields["providerId"], registered.provider.provider_id);
        }
        let text = event.to_string();
        assert!(!text.contains(&registered.provider_admin_token));
        assert!(!text.contains("Authorization"));
        assert!(!text.contains("private-storage-detail"));
        assert!(!text.contains("private-forbidden-detail"));
    }
    for kind in ["unauthenticated", "invalid_request", "forbidden", "internal"] {
        assert!(warnings.iter().any(|e| e["fields"]["error_kind"] == kind), "missing warning kind {kind}");
    }
}
