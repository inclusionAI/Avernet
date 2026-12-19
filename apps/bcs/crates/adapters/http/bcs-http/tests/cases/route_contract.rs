use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use bcs_auth_api::{AuthPluginChain, AuthPrincipal};
use bcs_auth_local::StaticAuthPlugin;
use bcs_bot::{
    ActorDirectory, Bot, BotCandidateSearchCore, BotOnboarding, BotCore,
    EmptyWorkerProfileCoreService, HumanActor,
};
use bcs_group::{GroupManagement, GroupStore};
use bcs_group_store::MemoryGroupRepo;
use bcs_session::SessionManagementServiceImpl;
use bcs_session_store::MemorySessionRepo;
use bcs_http::{
    router::build_router,
    state::{
        ChatRunCleanupPort, ChainUserIdentityPort, HttpAppState, VisibilitySyncPort,
        VisibilitySyncRequest,
    },
};
use bcs_service_api::{
    A2aChatCommand, A2aChatOutcome, A2aChatRunService, A2aChatService, A2aRunStatus,
    ActorDirectoryService, ActorStatus, AsyncA2aChatAccepted, AsyncA2aChatCommand,
    BotCapabilities, BotOnboardingService,
    BotRegistryCoreService, CallerContext, ChatRunCancelCommand, ChatRunQueryCommand,
    Group, GroupCoreService, GroupKind, GroupStatus,
    GroupStrategy, HumanActorService, Participant, ParticipantRole, RelationCoreService,
    ServiceResult, SessionRepoPort, Skill,
};
use bcs_services_container::{Services, ServicesBuilder};
use bcs_test_support::{NoopEdgeGrantRepo, NoopRelationCoreService};
use serde_json::Value;
use std::sync::Arc;
use tempfile::TempDir;
use tokio::sync::{Mutex, Notify};
use tower::ServiceExt;


fn static_auth_chain(staff_no: &str, nick_name: &str) -> Arc<AuthPluginChain> {
    let principal = AuthPrincipal {
        user_id: Some(staff_no.to_string()),
        user_name: Some(nick_name.to_string()),
        ..Default::default()
    };
    Arc::new(AuthPluginChain::new(vec![Box::new(StaticAuthPlugin::with_principal(principal))]))
}


#[derive(Default)]
struct StaticFriendEdges {
    friends: Vec<(String, String)>,
}

impl StaticFriendEdges {
    fn new(friends: Vec<(&str, &str)>) -> Self {
        Self {
            friends: friends
                .into_iter()
                .map(|(left, right)| (left.to_string(), right.to_string()))
                .collect(),
        }
    }

    fn friend_ids(&self, actor: &str) -> Vec<String> {
        self.friends.iter().filter_map(|(left, right)| {
            if left == actor { Some(right.clone()) }
            else if right == actor { Some(left.clone()) }
            else { None }
        }).collect()
    }
}

fn noop_relation() -> Arc<dyn RelationCoreService> {
    Arc::new(NoopRelationCoreService)
}



fn services_builder_with_bot_use_cases(registry: Arc<BotCore>) -> ServicesBuilder {
    services_builder_with_bot_use_cases_and_friend(registry, Arc::new(StaticFriendEdges::default()))
}

fn services_builder_with_bot_use_cases_and_friend(
    registry: Arc<BotCore>,
    friend: Arc<StaticFriendEdges>,
) -> ServicesBuilder {
    let registry_service: Arc<dyn BotRegistryCoreService> = registry;
    let bot_use_cases = Arc::new(
        Bot::new(registry_service.clone(), friend.clone())
            // 删除/配置/状态 consult the CURRENT
            // owner edges (shared_route_authority).
            .with_bot_authority(shared_route_authority()),
    );
    Services::builder()
        .registry(registry_service)
        .bot_query(bot_use_cases.clone())
        .bot_management(bot_use_cases.clone())
        .bot_discovery(bot_use_cases)
}

/// A process-wide LAZY authority chain for the
/// route-contract suites: `save_created_by` owner
/// facts are mirrored into it via
/// `grant_owner_by_registry`, and the control legs
/// read them live.
fn shared_route_authority(
) -> Arc<bcs_test_support::LazySeedAuthorityHook> {
    static AUTHORITY: std::sync::OnceLock<
        Arc<bcs_test_support::LazySeedAuthorityHook>,
    > = std::sync::OnceLock::new();
    AUTHORITY
        .get_or_init(|| {
            bcs_test_support::lazy_authority_chain().hook
        })
        .clone()
}



















#[async_trait::async_trait]
impl bcs_service_api::port::repo::EdgeGrantRepoPort for StaticFriendEdges {
    async fn list_active_grants(
        &self,
        _: &str,
        _: &str,
        _: &str,
    ) -> Vec<bcs_domain::edge_permission::EdgeGrant> {
        Vec::new()
    }

    async fn is_authorized(&self, _: &str, _: &str, _: &str) -> bool {
        false
    }

    async fn find_friend_peers(
        &self,
        actor: &str,
        _: &str,
        peer_ids: &[String],
    ) -> ServiceResult<std::collections::HashSet<String>> {
        let friends = self.friend_ids(actor);
        Ok(peer_ids
            .iter()
            .filter(|peer| friends.contains(peer))
            .cloned()
            .collect())
    }

    async fn list_friends(&self, actor: &str, _: &str) -> ServiceResult<Vec<String>> {
        Ok(self.friend_ids(actor))
    }

    async fn list_friends_paginated(
        &self,
        _: &str,
        _: &str,
        _: bcs_service_api::port::repo::edge_grant::FriendListQuery,
    ) -> ServiceResult<bcs_service_api::port::repo::edge_grant::FriendIdsPage> {
        unimplemented!()
    }

    async fn insert_grant(
        &self,
        _: bcs_domain::edge_permission::EdgeGrant,
    ) -> ServiceResult<u64> {
        Ok(1)
    }

    async fn revoke_grant(&self, _: u64, _: &str) -> ServiceResult<()> {
        Ok(())
    }

    async fn get_default_profile_id(&self, _: &str, _: &str) -> Option<u64> {
        None
    }
}

#[path = "route_contract/bots_success.rs"]
mod bots_success;
#[path = "route_contract/bots_failure.rs"]
mod bots_failure;
#[path = "route_contract/identity.rs"]
mod identity;
#[path = "route_contract/chat_runs.rs"]
mod chat_runs;
#[path = "route_contract/health.rs"]
mod health;
#[path = "route_contract/groups.rs"]
mod groups;

#[tokio::test]
async fn retired_chat_and_admin_run_routes_are_not_mounted() {
    let router = build_router(HttpAppState::new(Services::builder().build_for_test()));
    for (method, path) in [
        ("POST", "/a2a/providers/orders/bots/remote/chat-async"),
        ("POST", "/organizations/engineering/admin-runs"),
        ("GET", "/organizations/engineering/admin-runs/run-1"),
    ] {
        let request = Request::builder()
            .method(method)
            .uri(path)
            .body(Body::empty())
            .unwrap();
        let response = router.clone().oneshot(request).await.unwrap();
        assert_eq!(response.status(), StatusCode::NOT_FOUND, "{method} {path}");
    }
}
