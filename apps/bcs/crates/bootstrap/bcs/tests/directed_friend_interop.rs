//! Cross-surface contract: directed HTTP writes and friend HTTP reads/deletes
//! share real application/Core/SQLite stores. Only principal ingress and unrelated
//! services are test fixtures; Provider-admin authentication is real in-memory auth.
#![allow(dead_code, clippy::unwrap_used, clippy::expect_used)]
use std::sync::Arc;
use axum::{Router, body::Body, http::Request};
use bcs_api_http::ApiState;
use bcs_app_directed_edge::DirectedEdgeManagement;
use bcs_app_invitation::{InvitationFriendshipServiceConfig, InvitationFriendshipServiceImpl};
use bcs_bot::core::{BotCore, ProviderCore};
use bcs_bot_store::{MemoryBotRepo, provider::MemoryProviderStore};
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_edge_permission::{DbConnectService, DirectedEdgeCore};
use bcs_edge_permission_store::DbDirectedEdgeStore;
use bcs_service_api::{BotCapabilities, BotRegistryCoreService, ProviderAuthMode, ProviderCoreService};
use bcs_service_api::application::v1::AuthenticatedBotIdentity;
use bcs_service_api::port::{NoopFriendAuthSyncPort, NoopFriendConnectNotificationPort};
use bcs_services_container::Services;
use serde_json::{Value, json};
use tower::ServiceExt;

#[path = "../../../adapters/http/bcs-api-http/tests/friendship_routes/fixtures.rs"]
mod http_fixture;
#[path = "../../../services/bcs-edge-permission/tests/support/friend_auth.rs"]
mod db_fixture;

const FRIENDS: &str = "/openapi/v1/collaboration/friend-connections";
const DIRECTED: &str = "/api/v1/collaboration/edges/directed";
struct Fixture {
    a: Router,
    b: Router,
    admin: String,
    db: Arc<LocalSqliteDbPlugin>,
    _directory: tempfile::TempDir,
}
impl Fixture {
    async fn new() -> Self {
        let (edges, profiles, requests, bots, db) = db_fixture::assemble().await;
        // Extend the shared test schema, not the production migration chain.
        for sql in [
            "ALTER TABLE bcs_bots ADD COLUMN provider_id TEXT",
            "ALTER TABLE bcs_bots ADD COLUMN provider_bot_ref TEXT",
            "CREATE TABLE bcs_provider_bot_bindings (bot_uuid TEXT, env TEXT, provider_id TEXT, provider_bot_ref TEXT, disabled INTEGER, UNIQUE(bot_uuid,env))",
            "CREATE UNIQUE INDEX uk_profile_bot_env_default ON permission_profiles(bot_id, env, name, status)",
        ] { db.execute(DbStatement::new(sql)).await.unwrap(); }
        let directory = tempfile::tempdir().unwrap();
        let providers = Arc::new(MemoryProviderStore::new());
        let registry = Arc::new(BotCore::with_provider_repos(
            Arc::new(MemoryBotRepo::with_base_dir(directory.path().to_path_buf())),
            providers.clone(), providers.clone(), providers.clone()));
        let provider_core = Arc::new(ProviderCore::new(providers.clone(), providers.clone(), providers, registry.clone()));
        let registered = provider_core.register_provider("interop".into(), Some("https://provider.example.com/test".into()),
            ProviderAuthMode::StaticBearer, "fixture-owner".into(), None, None).await.unwrap();
        for bot in ["A", "B", "C"] {
            db_fixture::seed_bot(&db, bot, "APPROVAL").await;
            db.execute(DbStatement::with_params(
                "UPDATE bcs_bots SET provider_id=?,provider_bot_ref=? WHERE bot_uuid=? AND env='dev'",
                vec![registered.provider.provider_id.clone().into(), bot.into(), bot.into()])).await.unwrap();
            registry.register(bot.into(), BotCapabilities { visibility: "protected".into(), ..Default::default() }).await.unwrap();
        }
        let connect = Arc::new(DbConnectService::new(edges, profiles, requests, bots, None,
            Arc::new(NoopFriendConnectNotificationPort), Arc::new(NoopFriendAuthSyncPort), "dev".into()));
        let directed = Arc::new(DirectedEdgeManagement::new(provider_core,
            Arc::new(DirectedEdgeCore::new(Arc::new(DbDirectedEdgeStore::new(db.clone(), DbSqlFlavor::Sqlite, "dev".into())))), "dev".into()));
        let services = Services::noop();
        let invite = Arc::new(bcs_group::application::invite::InviteServiceImpl {
            registry: registry.clone(), group: services.group.clone(), session: services.session_management.clone(),
            system_message: services.system_message.clone(), token_secret: Vec::new(), default_ttl_seconds: 60,
            base_url: None, group_link_url: None, session_link_url: None, bot_authority: None,
        });
        let friends = Arc::new(InvitationFriendshipServiceImpl::new(services.group.clone(), services.session_management.clone(), registry,
            invite, Vec::new(), InvitationFriendshipServiceConfig { default_ttl_seconds: 60 }).with_friend_connection_service(connect));
        let router = |actor: &str| {
            let mut caller = http_fixture::caller();
            caller.user = None;
            caller.bot = Some(AuthenticatedBotIdentity { bot_uuid: actor.into(), owner_id: "fixture-owner".into(), app_id: 1, agent_code: "interop".into() });
            let mut state = ApiState::new(Arc::new(http_fixture::NoopGroupService), Arc::new(http_fixture::NoopSessionService),
                Arc::new(http_fixture::NoopSessionMessageService), Arc::new(http_fixture::NoopInvitationService),
                Arc::new(http_fixture::NoopRegisterService), Arc::new(http_fixture::HeaderVerifier { caller }))
                .with_friend_connection_service(friends.clone());
            state.directed_edge_service = Some(directed.clone());
            bcs_api_http::router(state)
        };
        Self { a: router("A"), b: router("B"), admin: registered.provider_admin_token, db, _directory: directory }
    }
    async fn edge(&self, method: &str, from: &str, to: &str) -> Value {
        let suffix = if method == "POST" { "/revoke" } else { "" };
        let req = Request::builder().method(method).uri(format!("{DIRECTED}/{from}/{to}{suffix}"))
            .header("Authorization", format!("Bearer {}", self.admin)).body(Body::empty()).unwrap();
        response(self.a.clone().oneshot(req).await.unwrap(), 200).await
    }
    async fn effective(&self, ab: bool, ba: bool) {
        assert_eq!(self.edge("GET", "A", "B").await["effective"], ab);
        assert_eq!(self.edge("GET", "B", "A").await["effective"], ba);
    }
    async fn rosters(&self, friends: bool) {
        for (app, actor, peer) in [(&self.a, "A", "B"), (&self.b, "B", "A")] {
            let page = friend(app, "GET", &format!("?actor_type=bot&actor_id={actor}&target_type=bot"), None, 200).await;
            assert_eq!(page["total"], usize::from(friends), "{actor}: {page}");
            let items = page["items"].as_array().unwrap();
            assert_eq!(items.len(), usize::from(friends));
            if friends { assert_eq!(items[0]["actor"], json!({"type":"bot", "id":peer})); }
        }
    }
    async fn delete(&self, from: &str, to: &str, deleted: bool) {
        let app = if from == "A" { &self.a } else { &self.b };
        let result = friend(app, "DELETE", &format!("?target_actor_type=bot&target_actor_id={to}"), None, 200).await;
        assert_eq!(result["deleted"], deleted);
    }
    async fn request_count(&self) -> i64 {
        self.db.query(DbStatement::new("SELECT COUNT(*) AS n FROM permission_requests")).await.unwrap()[0]
            .get_i64("n").unwrap().unwrap()
    }
}
async fn response(response: axum::response::Response, expected: u16) -> Value {
    let status = response.status().as_u16();
    let body = http_fixture::response_json(response).await;
    assert_eq!(status, expected, "unexpected response: {body}");
    body["data"].clone()
}
async fn friend(app: &Router, method: &str, suffix: &str, body: Option<Value>, expected: u16) -> Value {
    let req = Request::builder().method(method).uri(format!("{FRIENDS}{suffix}"))
        .header("x-test-auth", "yes").header("content-type", "application/json")
        .body(body.map(|v| Body::from(v.to_string())).unwrap_or_else(Body::empty)).unwrap();
    response(app.clone().oneshot(req).await.unwrap(), expected).await
}

#[tokio::test]
async fn two_directed_http_grants_form_friendship_without_a_connect_request() {
    let fx = Fixture::new().await;
    fx.rosters(false).await;
    assert_eq!(fx.edge("PUT", "A", "B").await["outcome"], "created");
    fx.effective(true, false).await;
    fx.rosters(false).await;
    assert_eq!(fx.edge("PUT", "B", "A").await["outcome"], "created");
    fx.effective(true, true).await;
    fx.rosters(true).await;
    assert_eq!(fx.edge("PUT", "A", "B").await["outcome"], "unchanged");
    assert_eq!(fx.edge("PUT", "B", "A").await["outcome"], "unchanged");
    fx.rosters(true).await;
    assert_eq!(fx.request_count().await, 0, "derived friendship must not fabricate approval history");
    fx.delete("A", "B", true).await;
    fx.effective(false, false).await;
    fx.rosters(false).await;
    fx.delete("A", "B", false).await;
}

#[tokio::test]
async fn friend_delete_revokes_a_directed_only_edge_from_either_endpoint() {
    for (from, to) in [("A", "B"), ("B", "A")] {
        for (caller, peer) in [("A", "B"), ("B", "A")] {
            let fx = Fixture::new().await;
            fx.edge("PUT", "A", "C").await; // unrelated authorization must survive
            fx.edge("PUT", from, to).await;
            fx.effective(from == "A", from == "B").await;
            fx.rosters(false).await;
            fx.delete(caller, peer, true).await;
            fx.effective(false, false).await;
            fx.rosters(false).await;
            fx.delete(caller, peer, false).await;
            assert_eq!(fx.edge("GET", "A", "C").await["effective"], true);
            assert_eq!(fx.request_count().await, 0);
        }
    }
}

#[tokio::test]
async fn directed_revoke_removes_friendship_but_preserves_the_reverse_grant() {
    let fx = Fixture::new().await;
    fx.edge("PUT", "A", "B").await;
    fx.edge("PUT", "B", "A").await;
    fx.rosters(true).await;
    fx.edge("POST", "A", "B").await;
    fx.effective(false, true).await;
    fx.rosters(false).await;
    assert_eq!(fx.edge("PUT", "A", "B").await["outcome"], "reactivated");
    fx.effective(true, true).await;
    fx.rosters(true).await;
    assert_eq!(fx.request_count().await, 0);
}

#[tokio::test]
async fn directed_partial_pair_requires_new_connect_approval_and_replay_cannot_restore_it() {
    let fx = Fixture::new().await;
    fx.edge("PUT", "A", "B").await;
    let pending = friend(&fx.a, "POST", "/requests", Some(json!({"to_actor":{"type":"bot","id":"B"}})), 201).await;
    assert_eq!(pending["status"], "pending");
    let id = pending["request_ids"][0].as_str().unwrap();
    fx.effective(true, false).await;
    fx.rosters(false).await;
    friend(&fx.b, "POST", &format!("/requests/{id}/accept"), None, 200).await;
    fx.effective(true, true).await;
    fx.rosters(true).await;
    fx.edge("POST", "A", "B").await;
    friend(&fx.b, "POST", &format!("/requests/{id}/accept"), None, 200).await;
    fx.effective(false, true).await;
    fx.rosters(false).await;
    fx.delete("A", "B", true).await;
    fx.effective(false, false).await;
}

#[tokio::test]
async fn missing_and_foreign_endpoints_have_identical_http_errors() {
    let fx = Fixture::new().await;
    fx.db.execute(DbStatement::new("UPDATE bcs_bots SET provider_id='foreign' WHERE bot_uuid='C'")).await.unwrap();
    for method in ["GET", "PUT", "POST"] {
        let mut errors = Vec::new();
        let suffix = if method == "POST" { "/revoke" } else { "" };
        for (from, to) in [("A", "missing"), ("A", "C"), ("missing", "B"), ("C", "B")] {
            let req = Request::builder().method(method).uri(format!("{DIRECTED}/{from}/{to}{suffix}"))
                .header("Authorization", format!("Bearer {}", fx.admin))
                .header("x-request-id", "scope-check").body(Body::empty()).unwrap();
            let response = fx.a.clone().oneshot(req).await.unwrap();
            assert_eq!(response.status(), 403);
            errors.push(http_fixture::response_json(response).await);
        }
        assert!(errors.windows(2).all(|pair| pair[0] == pair[1]), "{errors:?}");
        assert_eq!(errors[0]["data"]["error_code"], "forbidden");
    }
    assert_eq!(fx.db.query(DbStatement::new("SELECT COUNT(*) AS n FROM edge_grants")).await.unwrap()[0].get_i64("n").unwrap(), Some(0));
}

#[tokio::test]
async fn a_flagged_reader_is_not_the_default_for_grants_or_friend_rosters() {
    let fx = Fixture::new().await;
    fx.edge("PUT", "A", "B").await;
    fx.edge("PUT", "B", "A").await;
    // Simulate a legacy template carrying the flag but not the canonical name.
    fx.db.execute(DbStatement::new(
        "UPDATE permission_profiles SET name='reader' WHERE bot_id='B' AND env='dev' AND name='default'",
    )).await.unwrap();
    fx.effective(false, true).await;
    fx.rosters(false).await;

    // The reader may coexist with a new default; its grant must remain untouched.
    assert_eq!(fx.edge("PUT", "A", "B").await["outcome"], "created");
    fx.rosters(true).await;
    fx.delete("A", "B", true).await;
    fx.rosters(false).await;
    let rows = fx.db.query(DbStatement::new(
        "SELECT g.status FROM edge_grants g JOIN permission_profiles p ON p.id=g.grant_ref_id \
         WHERE g.from_id='A' AND g.to_id='B' AND g.env='dev' AND p.name='reader'",
    )).await.unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].get_string("status").unwrap().as_deref(), Some("approved"));
}

#[tokio::test]
async fn deleted_history_is_excluded_by_both_directed_and_friend_interfaces() {
    let fx = Fixture::new().await;
    fx.edge("PUT", "A", "B").await;
    fx.edge("PUT", "B", "A").await;
    fx.rosters(true).await;
    fx.db.execute(DbStatement::new("UPDATE permission_profiles SET status='deleted' WHERE bot_id='B' AND env='dev'")).await.unwrap();
    let history_sql = "SELECT g.* FROM edge_grants g JOIN permission_profiles p ON p.id=g.grant_ref_id WHERE p.status='deleted' ORDER BY g.id";
    let history = format!("{:?}", fx.db.query(DbStatement::new(history_sql)).await.unwrap());
    fx.effective(false, true).await;
    fx.rosters(false).await;
    assert_eq!(fx.edge("POST", "A", "B").await["outcome"], "absent");
    // Normal directed PUT creates a current default, not a migrated old edge.
    assert_eq!(fx.edge("PUT", "A", "B").await["outcome"], "created");
    fx.effective(true, true).await;
    fx.rosters(true).await;
    fx.delete("A", "B", true).await;
    fx.effective(false, false).await;
    fx.rosters(false).await;
    assert_eq!(format!("{:?}", fx.db.query(DbStatement::new(history_sql)).await.unwrap()), history);
    assert_eq!(fx.request_count().await, 0);
}
