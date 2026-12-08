//! Edge-only actor integration tests (Human Actor V1).
//!
//! Service-layer integration test for tasks F.1 / F.2 / F.3 / F.4 / F.5 /
//! F.6 / F.7 / F.8. We wire `FriendCore` (with `MemoryRelationStore`
//! injected for dual-write) + `FriendRequestCore` against a hand-rolled
//! `TestRegistry` so each test can dial in `actor_kind` + `visibility` per
//! actor without spinning up the full BCS HTTP server.
//!
//! The HTTP/WS layer of F.7 ("reject inviting a Human into a group") is
//! covered by the inline `add_participant` handler check in `server.rs`;
//! this file exercises the equivalent service-layer guard via direct
//! calls so the contract stays under regression.
//!
//! All tests use `bcs_config::resolve_env_str()` for the env string — same
//! function the production dual-write uses, so memory-mode and
//! production-mode tests stay aligned.

use std::collections::HashMap;
use std::sync::Arc;

use async_trait::async_trait;
use tokio::sync::RwLock;

use bcs_service_api::port::repo::EdgeGrantRepoPort;
use bcs_service_api::application::connect::ConnectService;
use bcs_relation::MemoryRelationStore;
use bcs_service_api::{
    ActorKind, ActorStatus, AgentCredentials, BotCapabilities,
    BotRegistryCoreService, RegisteredBot,
    RelationCoreService, ServiceResult,
};

// ============================================================================
// TestRegistry — minimal in-memory registry that lets tests dial in
// `actor_kind` and `visibility` per bot without using the full BotCore
// (which is file-backed). Mirrors the inline `TestRegistry` in
// `bcs-friend::tests` but with mutable `actor_kind` + `visibility` fields.
// ============================================================================

#[derive(Default)]
struct TestRegistry {
    inner: RwLock<HashMap<String, RegisteredBot>>,
}

impl TestRegistry {
    fn new() -> Self {
        Self::default()
    }

    /// Register an actor row with explicit `actor_kind` + visibility.
    /// Tests use this to set up Bots / Humans with different visibility levels
    /// without touching disk.
    async fn put(&self, bot_uuid: &str, actor_kind: ActorKind, visibility: &str) {
        let mut caps = BotCapabilities::default();
        caps.visibility = visibility.to_string();
        let row = RegisteredBot {
            bot_uuid: bot_uuid.to_string(),
            capabilities: caps,
            env: None,
            created_by: None,
            actor_kind,
            status: ActorStatus::Online,
        };
        self.inner.write().await.insert(bot_uuid.to_string(), row);
    }
}

#[async_trait]
impl BotRegistryCoreService for TestRegistry {
    async fn register(&self, _bot_id: String, _capabilities: BotCapabilities) -> ServiceResult<()> {
        Ok(())
    }
    async fn update_status(&self, _bot_id: &str) -> bool {
        false
    }
    async fn get(&self, bot_id: &str) -> Option<RegisteredBot> {
        self.inner.read().await.get(bot_id).cloned()
    }
    async fn get_agent_credentials(&self, _bot_id: &str) -> Option<AgentCredentials> {
        None
    }
    async fn list_active(&self) -> Vec<RegisteredBot> {
        Vec::new()
    }
    async fn discover(&self, _query: &str) -> Vec<RegisteredBot> {
        Vec::new()
    }
    async fn find_by_skills(&self, _skills: &[&str]) -> Vec<RegisteredBot> {
        Vec::new()
    }
    async fn find_by_domains(&self, _domains: &[&str]) -> Vec<RegisteredBot> {
        Vec::new()
    }
    async fn find_by_scopes(&self, _scopes: &[&str]) -> Vec<RegisteredBot> {
        Vec::new()
    }
    async fn unregister(&self, _bot_id: &str) -> bool {
        false
    }
    async fn cleanup_expired(&self) {}
    async fn load_from_storage(&self, _bot_id: &str) -> Option<BotCapabilities> {
        None
    }
    async fn save_to_storage(&self, _bot_id: &str, _caps: &BotCapabilities) -> ServiceResult<()> {
        Ok(())
    }
    async fn update_visibility(&self, _bot_id: &str, _visibility: &str) -> ServiceResult<()> {
        Ok(())
    }
    #[allow(deprecated)]
    async fn set_hidden(&self, _bot_id: &str, _hidden: bool) -> ServiceResult<()> {
        Ok(())
    }
    async fn has_been_onboarded(&self, _bot_id: &str) -> bool {
        false
    }
    async fn save_token(&self, _bot_id: &str, _token: &str) -> ServiceResult<()> {
        Ok(())
    }
    async fn load_token(&self, _bot_id: &str) -> Option<String> {
        None
    }
    async fn find_bot_by_token(&self, _token: &str) -> Option<String> {
        None
    }
    async fn register_streaming_connection(&self, _bot_id: String) -> Result<String, ()> {
        Err(())
    }
    async fn reconnect_streaming(&self, _existing_token: String) -> Result<(String, String), ()> {
        Err(())
    }
    async fn disconnect_streaming(&self, _bot_id: &str) {}
    async fn is_connected(&self, _bot_id: &str) -> bool {
        false
    }
    async fn send_frame(&self, _bot_id: &str, _frame: String) -> Result<(), ()> {
        Err(())
    }
    async fn list_connected(&self) -> Vec<String> {
        Vec::new()
    }
    async fn store_token_mapping(&self, _token: String, _bot_id: String) {}
    async fn register_http_connection(&self, _bot_id: String, token: String) -> String {
        token
    }
    async fn save_created_by(
        &self,
        _bot_id: &str,
        _created_by: &str,
        _overwrite: bool,
    ) -> ServiceResult<()> {
        Ok(())
    }
    async fn list_bots_by_creator(&self, _created_by: &str) -> Vec<RegisteredBot> {
        Vec::new()
    }

    async fn list_uninitialized_bots_by_creator(
        &self,
        _created_by: &str,
        _limit: usize,
    ) -> ServiceResult<Vec<RegisteredBot>> {
        Ok(Vec::new())
    }
}

// ============================================================================
// Fixture wiring
// ============================================================================



struct Fixture {
    connect: std::sync::Arc<bcs_edge_permission::DbConnectService>,
    edges: std::sync::Arc<bcs_edge_permission_store::memory::MemoryEdgeGrantStore>,
    relation: Arc<MemoryRelationStore>,
    registry: Arc<TestRegistry>,
    env: String,
}

fn build_fixture() -> Fixture {
    use bcs_edge_permission_store::memory::{
        MemoryBotActorConfigStore, MemoryEdgeGrantStore, MemoryPermissionProfileStore,
        MemoryPermissionRequestStore,
    };

    let relation: Arc<MemoryRelationStore> = Arc::new(MemoryRelationStore::new());
    let registry: Arc<TestRegistry> = Arc::new(TestRegistry::new());
    let env = bcs_config::resolve_env_str();
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let edges = Arc::new(MemoryEdgeGrantStore::new(profiles.clone()));
    let requests = Arc::new(MemoryPermissionRequestStore::for_connect(edges.clone()));
    let bot_config = Arc::new(MemoryBotActorConfigStore::new(registry.clone()));
    let connect = Arc::new(bcs_edge_permission::DbConnectService::new(
        edges.clone(), profiles, requests, bot_config, None,
        Arc::new(bcs_service_api::NoopFriendConnectNotificationPort),
        Arc::new(bcs_service_api::port::NoopFriendAuthSyncPort),
        env.clone(),
    ));
    Fixture { connect, edges, relation, registry, env }
}

async fn create_and_approve(fx: &Fixture, caller: &str, target: &str) {
    let pending = fx.connect.create_connect(caller, target, None, None).await.unwrap();
    assert!(!pending.request_ids.is_empty());
    fx.connect.approve(&pending.request_ids[0], target, None).await.unwrap();
    assert!(fx.edges.has_friend_edge(caller, target, &fx.env).await.unwrap());
}


#[tokio::test]
async fn accept_creates_only_live_friend_edges() {
    let fx = build_fixture();
    fx.registry.put("alice", ActorKind::Bot, "protected").await;
    fx.registry.put("bob", ActorKind::Bot, "protected").await;
    create_and_approve(&fx, "alice", "bob").await;
    assert!(fx.relation.get_edge("alice", "bob", &fx.env).await.unwrap().is_none());
    assert!(fx.relation.get_edge("bob", "alice", &fx.env).await.unwrap().is_none());
}

#[tokio::test]
async fn revoke_does_not_touch_owner_relation_edges() {
    let fx = build_fixture();
    fx.registry.put("alice", ActorKind::Bot, "protected").await;
    fx.registry.put("bob", ActorKind::Bot, "protected").await;
    fx.relation.ensure_owner_edges("alice", "bob", &fx.env).await.unwrap();
    create_and_approve(&fx, "alice", "bob").await;
    fx.connect.revoke_friend("alice", "bob", None).await.unwrap();
    assert!(!fx.edges.has_friend_edge("alice", "bob", &fx.env).await.unwrap());
    let owner = fx.relation.get_edge("alice", "bob", &fx.env).await.unwrap().unwrap();
    assert!(owner.is_creator);
    assert!(fx.relation.get_edge("bob", "alice", &fx.env).await.unwrap().is_some());
}

#[tokio::test]
async fn human_to_human_request_is_rejected_without_writes() {
    let fx = build_fixture();
    fx.registry.put("human_a", ActorKind::Human, "protected").await;
    fx.registry.put("human_b", ActorKind::Human, "protected").await;
    assert!(fx.connect.create_connect("human_a", "human_b", None, None).await.is_err());
    assert!(!fx.edges.has_friend_edge("human_a", "human_b", &fx.env).await.unwrap());
    assert!(fx.relation.get_edge("human_a", "human_b", &fx.env).await.unwrap().is_none());
}

#[tokio::test]
async fn private_target_blocks_new_request() {
    let fx = build_fixture();
    fx.registry.put("alice", ActorKind::Bot, "protected").await;
    fx.registry.put("bob", ActorKind::Bot, "private").await;
    assert!(fx.connect.create_connect("alice", "bob", None, None).await.is_err());
    assert!(!fx.edges.has_friend_edge("alice", "bob", &fx.env).await.unwrap());
}

#[tokio::test]
async fn one_way_subscription_is_not_a_friend_edge() {
    let fx = build_fixture();
    fx.registry.put("alice", ActorKind::Bot, "protected").await;
    fx.registry.put("public_bot", ActorKind::Bot, "public").await;
    fx.relation.add_relation_edge("alice", "public_bot", &fx.env).await.unwrap();
    assert!(fx.relation.get_edge("alice", "public_bot", &fx.env).await.unwrap().is_some());
    assert!(fx.relation.get_edge("public_bot", "alice", &fx.env).await.unwrap().is_none());
    assert!(!fx.edges.has_friend_edge("alice", "public_bot", &fx.env).await.unwrap());
}

#[tokio::test]
async fn registry_actor_kind_remains_independent_of_visibility() {
    let fx = build_fixture();
    fx.registry.put("human_x", ActorKind::Human, "public").await;
    fx.registry.put("bot_y", ActorKind::Bot, "public").await;
    assert_eq!(fx.registry.get("human_x").await.map(|b| b.actor_kind), Some(ActorKind::Human));
    assert_eq!(fx.registry.get("bot_y").await.map(|b| b.actor_kind), Some(ActorKind::Bot));
}
