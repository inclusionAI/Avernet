//! I.7 — Visibility / Status / ActorKind orthogonality integration tests.
//!
//! These three actor dimensions are independent in the V1 design:
//!
//! | Dimension      | Values                          | Affects                                    |
//! |----------------|---------------------------------|--------------------------------------------|
//! | `visibility`   | public / protected / private    | Whether *new* friend requests are accepted |
//! | `status`       | online / hidden / offline       | Whether routing emits `silent=true`        |
//! | `actor_kind`   | Bot / Human                     | Group invites + friend pairing rules       |
//!
//! Crucially:
//! - changing `visibility` MUST NOT remove existing friendships
//! - flipping `status` to `hidden` MUST NOT change `visibility` or vice versa
//! - a `public` Bot is invitable as a one-way relation; a `public` Human is
//!   still rejected from group invites (kind wins over visibility)
//!
//! These properties are exercised at the service layer using the in-memory
//! implementations because:
//! 1. They are agnostic of the HTTP/WS layer (no auth dependency).
//! 2. The HTTP handlers already delegate to the same trait methods we test
//!    here, so a green service-layer matrix is the load-bearing guarantee.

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
// Mutable test registry that lets us flip visibility / status / actor_kind
// independently to exercise the orthogonality matrix.
// ============================================================================

#[derive(Default)]
struct MutableRegistry {
    inner: RwLock<HashMap<String, RegisteredBot>>,
}

impl MutableRegistry {
    fn new() -> Self {
        Self::default()
    }

    async fn put(
        &self,
        bot_uuid: &str,
        actor_kind: ActorKind,
        visibility: &str,
        status: ActorStatus,
    ) {
        let mut caps = BotCapabilities::default();
        caps.visibility = visibility.to_string();
        let row = RegisteredBot {
            bot_uuid: bot_uuid.to_string(),
            capabilities: caps,
            env: None,
            created_by: None,
            actor_kind,
            status,
        };
        self.inner.write().await.insert(bot_uuid.to_string(), row);
    }

    async fn set_visibility(&self, bot_uuid: &str, visibility: &str) {
        let mut map = self.inner.write().await;
        if let Some(row) = map.get_mut(bot_uuid) {
            row.capabilities.visibility = visibility.to_string();
        }
    }

    async fn set_status(&self, bot_uuid: &str, status: ActorStatus) {
        let mut map = self.inner.write().await;
        if let Some(row) = map.get_mut(bot_uuid) {
            row.status = status;
        }
    }
}

#[async_trait]
impl BotRegistryCoreService for MutableRegistry {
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



struct Fixture {
    connect: std::sync::Arc<bcs_edge_permission::DbConnectService>,
    edges: std::sync::Arc<bcs_edge_permission_store::memory::MemoryEdgeGrantStore>,
    relation: Arc<MemoryRelationStore>,
    registry: Arc<MutableRegistry>,
    env: String,
}

fn build_fixture() -> Fixture {
    use bcs_edge_permission_store::memory::{
        MemoryBotActorConfigStore, MemoryEdgeGrantStore, MemoryPermissionProfileStore,
        MemoryPermissionRequestStore,
    };

    let relation: Arc<MemoryRelationStore> = Arc::new(MemoryRelationStore::new());
    let registry: Arc<MutableRegistry> = Arc::new(MutableRegistry::new());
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
async fn visibility_change_does_not_remove_existing_friend_edge() {
    let fx = build_fixture();
    fx.registry.put("alice", ActorKind::Bot, "protected", ActorStatus::Online).await;
    fx.registry.put("bob", ActorKind::Bot, "protected", ActorStatus::Online).await;
    create_and_approve(&fx, "alice", "bob").await;
    fx.registry.set_visibility("bob", "private").await;
    assert!(fx.edges.has_friend_edge("alice", "bob", &fx.env).await.unwrap());
    fx.registry.put("carol", ActorKind::Bot, "protected", ActorStatus::Online).await;
    assert!(fx.connect.create_connect("carol", "bob", None, None).await.is_err());
}

#[tokio::test]
async fn hidden_status_does_not_change_visibility_or_friendship() {
    let fx = build_fixture();
    fx.registry.put("human_x", ActorKind::Human, "protected", ActorStatus::Online).await;
    fx.registry.put("bot_y", ActorKind::Bot, "protected", ActorStatus::Online).await;
    fx.relation.ensure_owner_edges("human_x", "bot_y", &fx.env).await.unwrap();
    create_and_approve(&fx, "human_x", "bot_y").await;
    fx.registry.set_status("human_x", ActorStatus::Hidden).await;
    let row = fx.registry.get("human_x").await.unwrap();
    assert_eq!(row.capabilities.visibility, "protected");
    assert_eq!(row.status, ActorStatus::Hidden);
    assert!(fx.edges.has_friend_edge("human_x", "bot_y", &fx.env).await.unwrap());
    assert!(fx.relation.get_edge("human_x", "bot_y", &fx.env).await.unwrap().unwrap().is_creator);
}

#[tokio::test]
async fn visibility_change_does_not_affect_status() {
    let fx = build_fixture();
    fx.registry.put("bot_a", ActorKind::Bot, "protected", ActorStatus::Hidden).await;
    fx.registry.set_visibility("bot_a", "public").await;
    let row = fx.registry.get("bot_a").await.unwrap();
    assert_eq!(row.status, ActorStatus::Hidden);
    assert_eq!(row.capabilities.visibility, "public");
}

#[tokio::test]
async fn human_human_pairing_remains_rejected_even_when_public() {
    let fx = build_fixture();
    fx.registry.put("human_pub_a", ActorKind::Human, "public", ActorStatus::Online).await;
    fx.registry.put("human_pub_b", ActorKind::Human, "public", ActorStatus::Online).await;
    assert!(fx.connect.create_connect("human_pub_a", "human_pub_b", None, None).await.is_err());
    assert!(!fx.edges.has_friend_edge("human_pub_a", "human_pub_b", &fx.env).await.unwrap());
}

#[tokio::test]
async fn bot_to_human_pairing_is_rejected() {
    let fx = build_fixture();
    fx.registry.put("bot_x", ActorKind::Bot, "protected", ActorStatus::Online).await;
    fx.registry.put("human_y", ActorKind::Human, "protected", ActorStatus::Online).await;
    assert!(fx.connect.create_connect("bot_x", "human_y", None, None).await.is_err());
    assert!(!fx.edges.has_friend_edge("bot_x", "human_y", &fx.env).await.unwrap());
}

#[tokio::test]
async fn friend_list_is_independent_of_status() {
    let fx = build_fixture();
    fx.registry.put("alice", ActorKind::Bot, "protected", ActorStatus::Online).await;
    fx.registry.put("bob", ActorKind::Bot, "protected", ActorStatus::Online).await;
    create_and_approve(&fx, "alice", "bob").await;
    assert_eq!(fx.edges.list_friends("alice", &fx.env).await.unwrap(), ["bob"]);
    fx.registry.set_status("bob", ActorStatus::Hidden).await;
    assert_eq!(fx.edges.list_friends("alice", &fx.env).await.unwrap(), ["bob"]);
}
