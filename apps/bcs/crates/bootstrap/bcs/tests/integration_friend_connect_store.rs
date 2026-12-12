//! Task 3 wiring proof: the legacy `/friends/*` routes must reach the
//! edge-permission `ConnectService` on the in-memory server path too.
//!
//! Before this wiring, the in-memory server answered the legacy routes from
//! a separate legacy friend store, so
//! `state.connect_service` saw nothing. The assertion below fails unless the
//! legacy route persists its pending request into the store the connect
//! service reads.
//!
//! The retirement task adds the same-source requirement on the retained
//! OpenAPI v1 surface: the in-memory composition root must hand the V1
//! invitation/friend-connection facade the SAME connect service, otherwise
//! `DELETE /friend-connections` revokes nothing while `GET /friend-connections`
//! still reports the edge.

mod helpers;

use std::net::SocketAddr;
use std::path::PathBuf;
use std::time::Duration;

use bcs_domain::edge_permission::{EdgeGrant, EdgeStatus, GrantKind, RequestKind, RequestStatus};
use bcs_service_api::{ActorListCommand, DmCreateCommand, GroupUseCaseError};
use serde_json::json;

const TEST_GATEWAY_PRINCIPAL_SIGNING_KEY: &[u8] = b"test-only-gateway-principal-signing-key";

/// Mint the real process verifier's Gateway-principal shape for a Human.
fn principal(user: &str) -> String {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .expect("clock is after the Unix epoch")
        .as_secs();
    let mut header = jsonwebtoken::Header::new(jsonwebtoken::Algorithm::HS256);
    header.typ = Some("JWT".to_string());
    header.kid = Some("bare".to_string());
    jsonwebtoken::encode(
        &header,
        &json!({
            "iss": "gateway",
            "aud": "bcs",
            "iat": now.saturating_sub(1),
            "exp": now + 120,
            "principals": [{
                "type": "user",
                "tenant": "tenant-a",
                "subject": {
                    "id": user,
                    "username": user,
                    "tenant_id": "tenant-a"
                }
            }]
        }),
        &jsonwebtoken::EncodingKey::from_secret(TEST_GATEWAY_PRINCIPAL_SIGNING_KEY),
    )
    .expect("test principal token signs")
}

/// Register a Bot owned by `owner` through the trusted v1 registration path,
/// so the authority chain carries an approved owner edge for that Human (and
/// the Bot is `protected`, i.e. a friend request targeting it stays pending).
async fn register_owned_bot(addr: SocketAddr, owner: &str, name: &str) -> (String, String) {
    let client = reqwest::Client::new();
    let token_response = client
        .get(format!(
            "http://{addr}/openapi/v1/collaboration/register/token"
        ))
        .header("x-avernet-principal", principal(owner))
        .send()
        .await
        .expect("register token request");
    let status = token_response.status();
    let token_body: serde_json::Value = token_response.json().await.expect("register token body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {token_body}");
    let register_token = token_body["data"]["token"]
        .as_str()
        .expect("register token")
        .to_string();

    let registration = client
        .post(format!("http://{addr}/openapi/v1/collaboration/register"))
        .query(&[("token", register_token.as_str()), ("bot-name", name)])
        .send()
        .await
        .expect("registration request");
    let status = registration.status();
    let body: serde_json::Value = registration.json().await.expect("registration body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");
    (
        body["data"]["bot_uuid"]
            .as_str()
            .expect("bot uuid")
            .to_string(),
        body["data"]["bot_token"]
            .as_str()
            .expect("bot token")
            .to_string(),
    )
}

#[tokio::test]
async fn edge_only_memory_admission_and_discovery_flip_on_revoke() {
    let temp_dir = helpers::create_temp_bots_dir();
    let (addr, _handle, state) =
        helpers::start_test_server_with_state(&temp_dir.path().to_path_buf()).await;
    let (caller, _) = register_owned_bot(addr, "edge-discovery-owner-a", "edge-caller").await;
    let (target, _) = register_owned_bot(addr, "edge-discovery-owner-b", "edge-target").await;
    let env = bcs_config::resolve_env_str();
    let actor_page = || ActorListCommand {
        name: Some("edge-target".to_string()),
        current_bot_uuid: caller.clone(),
        cooperatable_only: true,
        offset: 0,
        limit: 10,
    };
    let dm = |group_id: &str| DmCreateCommand {
        group_id: Some(group_id.to_string()),
        caller_actor_id: Some(caller.clone()),
        driver_bot: Some(caller.clone()),
        target_actor_id: target.clone(),
        label: None,
        topic: None,
        context: None,
        provisioning: false,
    };

    assert_eq!(
        state.services.actor_directory.list_actors(actor_page()).await.unwrap().total,
        0,
    );
    assert!(matches!(
        state.services.group_management.create_dm(dm("edge-before")).await,
        Err(GroupUseCaseError::Forbidden(_))
    ));

    let default_profile = state
        .permission_profiles
        .get_active_default(&target, &env)
        .await
        .expect("registered target default profile");
    let edge_id = state
        .edge_grants
        .insert_grant(EdgeGrant {
            edge_id: 0,
            env: env.clone(),
            from_id: caller.clone(),
            to_id: target.clone(),
            grant_kind: GrantKind::PermissionProfile,
            grant_ref_id: default_profile.permission_profile_id,
            rules: None,
            status: EdgeStatus::Approved,
            originator_policy_type: Default::default(),
            originator_policy_data: None,
        })
        .await
        .expect("insert live edge without any legacy mirror write");
    assert_eq!(state.services.actor_directory.list_actors(actor_page()).await.unwrap().total, 0);
    assert!(matches!(
        state.services.group_management.create_dm(dm("edge-one-way")).await,
        Err(GroupUseCaseError::Forbidden(_))
    ));
    bcs_test_support::friend_edges::seed_friend_grant(
        state.permission_profiles.as_ref(), state.edge_grants.as_ref(), &target, &caller, &env,
    ).await;
    let discovered = state
        .services
        .actor_directory
        .list_actors(actor_page())
        .await
        .expect("edge-only discovery");
    assert_eq!(discovered.total, 1);
    assert!(discovered.bots[0].is_friend);
    state
        .services
        .group_management
        .create_dm(dm("edge-live"))
        .await
        .expect("the reciprocal pair admits protected collaboration");

    state
        .edge_grants
        .revoke_grant(edge_id, &env)
        .await
        .expect("revoke the shared live edge");
    assert_eq!(
        state.services.actor_directory.list_actors(actor_page()).await.unwrap().total,
        0,
    );
    assert!(matches!(
        state.services.group_management.create_dm(dm("edge-revoked")).await,
        Err(GroupUseCaseError::Forbidden(_))
    ));
}

#[tokio::test]
async fn in_memory_connect_edges_reference_registration_default_profiles() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir = temp_dir.path().to_path_buf();
    let (addr, _handle, state) = helpers::start_test_server_with_state(&bots_dir).await;

    // Creation deliberately walks registrations in reverse order so
    // independently allocated profile IDs diverge.
    let (first, _) = register_owned_bot(addr, "shared-profile-owner", "profile-a").await;
    let (second, _) = register_owned_bot(addr, "shared-profile-owner", "profile-b").await;
    let (third, _) = register_owned_bot(addr, "shared-profile-owner", "profile-c").await;
    let mut created_pairs = Vec::new();
    for (from, to) in [(third.as_str(), first.as_str()), (second.as_str(), third.as_str())] {
        let result = state
            .connect_service
            .create_connect(from, to, None, None)
            .await
            .expect("create bot connect");
        if result.status == bcs_service_api::application::ConnectStatus::Pending {
            state
                .connect_service
                .approve(&result.request_ids[0], to, None)
                .await
                .expect("receiver approves connect");
        }
        created_pairs.push((from.to_string(), to.to_string()));
        created_pairs.push((to.to_string(), from.to_string()));
    }

    let env = bcs_config::resolve_env_str();
    for (from, to) in created_pairs {
        let expected = state
            .permission_profiles
            .get_active_default(&to, &env)
            .await
            .unwrap_or_else(|| panic!("registration default profile missing for {to}"))
            .permission_profile_id;
        let grants = state.edge_grants.list_active_grants(&from, &to, &env).await;
        let friend = grants.iter().find(|grant| {
            grant.grant_kind == GrantKind::PermissionProfile
        }).unwrap_or_else(|| panic!("Connect edge missing for {from} -> {to}"));
        assert_eq!(
            friend.grant_ref_id, expected,
            "Connect edge {from} -> {to} must reference the registration-side active default",
        );
    }
}

#[tokio::test]
async fn in_memory_server_friend_request_flow_reaches_connect_store() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir: PathBuf = temp_dir.path().to_path_buf();
    let (addr, _handle, state) = helpers::start_test_server_with_state(&bots_dir).await;
    tokio::time::sleep(Duration::from_millis(50)).await;

    let mut caller = helpers::MockBot::connect(addr).await;
    caller.register("connect-caller", &[], addr).await;
    let mut target = helpers::MockBot::connect(addr).await;
    target.register("connect-target", &[], addr).await;
    // A protected target takes the manual-approval branch, i.e. a persisted
    // pending connect request.
    target
        .http_client(addr)
        .set_visibility(&target.bot_id, "protected")
        .await
        .expect("set target visibility");

    let response = reqwest::Client::new()
        .post(format!("http://{addr}/friends/request"))
        .bearer_auth(&caller.token)
        .json(&json!({ "to_bot": target.bot_id }))
        .send()
        .await
        .expect("send friend request");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("json body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");

    let request_id = body["data"]["id"]
        .as_str()
        .expect("created request carries an id")
        .to_string();
    let request = state
        .connect_service
        .get_request(&request_id)
        .await
        .expect("legacy route must persist the connect request in the edge-permission store");
    assert_eq!(request.request_kind, RequestKind::Connect);
    assert_eq!(request.status, RequestStatus::Pending);
    assert_eq!(request.from_id, caller.bot_id);
    assert_eq!(request.to_id, target.bot_id);
}
/// The in-memory OpenAPI v1 friend-connection surface must run on the SAME
/// connect store as the legacy routes: an Owner-initiated
/// `DELETE /friend-connections` has to revoke the edge (and report it), and
/// the friend-connection listing has to agree.
#[tokio::test]
async fn in_memory_v1_owner_delete_revokes_the_connect_edge() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir: PathBuf = temp_dir.path().to_path_buf();
    let (addr, _handle, state) = helpers::start_test_server_with_state(&bots_dir).await;
    tokio::time::sleep(Duration::from_millis(50)).await;

    // Two DIFFERENT Human owners: a same-owner Bot↔Bot request auto-approves,
    // and this case needs a real pending request to accept.
    let (caller_uuid, caller_token) =
        register_owned_bot(addr, "owner-delete-a", "v1-delete-caller").await;
    let (target_uuid, target_token) =
        register_owned_bot(addr, "owner-delete-b", "v1-delete-target").await;

    // Establish the friendship through the legacy bot↔bot flow.
    let http = reqwest::Client::new();
    let created = http
        .post(format!("http://{addr}/friends/request"))
        .bearer_auth(&caller_token)
        .json(&json!({ "to_bot": target_uuid }))
        .send()
        .await
        .expect("send friend request");
    let status = created.status();
    let body: serde_json::Value = created.json().await.expect("friend request body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");
    let request_id = body["data"]["id"]
        .as_str()
        .expect("created request carries an id")
        .to_string();

    let accepted = http
        .post(format!("http://{addr}/friends/requests/{request_id}/accept"))
        .bearer_auth(&target_token)
        .send()
        .await
        .expect("accept friend request");
    assert_eq!(accepted.status(), reqwest::StatusCode::OK);

    // Pre-condition: the edge lives in the very store the v1 facade must read.
    let friends = state
        .connect_service
        .list_friends(&caller_uuid)
        .await
        .expect("read connect friends");
    assert!(
        friends.iter().any(|entry| entry.actor_id == target_uuid),
        "accepted request must create the connect edge: {friends:?}",
    );

    let list_url = format!(
        "http://{addr}/openapi/v1/collaboration/friend-connections?actor_type=bot&actor_id={caller_uuid}"
    );
    let listed: serde_json::Value = http
        .get(&list_url) // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway bot UUIDs
        .header("x-avernet-principal", principal("owner-delete-a"))
        .send()
        .await
        .expect("v1 list connections")
        .json()
        .await
        .expect("v1 list body");
    assert_eq!(listed["data"]["total"], 1, "body: {listed}");

    // Owner-initiated removal: the caller is the CURRENT owner of the actor
    // Bot, so the destructive direction is allowed.
    let deleted = http
        .delete(format!( // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway bot UUIDs
            "http://{addr}/openapi/v1/collaboration/friend-connections?actor_type=bot&actor_id={caller_uuid}&target_actor_type=bot&target_actor_id={target_uuid}"
        ))
        .header("x-avernet-principal", principal("owner-delete-a"))
        .send()
        .await
        .expect("v1 delete friendship");
    let status = deleted.status();
    let body: serde_json::Value = deleted.json().await.expect("v1 delete body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {body}");
    assert_eq!(body["code"], 20_000, "body: {body}");
    assert_eq!(
        body["data"],
        json!({ "deleted": true }),
        "the in-memory v1 state must revoke through the real connect service: {body}",
    );

    // The edge is gone from the connect store and from the v1 projection.
    let remaining = state
        .connect_service
        .list_friends(&caller_uuid)
        .await
        .expect("read connect friends after delete");
    assert!(
        !remaining.iter().any(|entry| entry.actor_id == target_uuid),
        "connect edge must be revoked: {remaining:?}",
    );
    let listed: serde_json::Value = http
        .get(&list_url) // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway bot UUIDs
        .header("x-avernet-principal", principal("owner-delete-a"))
        .send()
        .await
        .expect("v1 list connections after delete")
        .json()
        .await
        .expect("v1 list body after delete");
    assert_eq!(listed["data"]["total"], 0, "body: {listed}");
}

/// F9: the OpenAPI v1 create path reaches the same connect store as the legacy
/// route, and the created projection is the durable pending row.
#[tokio::test]
async fn v1_friend_connection_request_pending_reaches_connect_store() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir: PathBuf = temp_dir.path().to_path_buf();
    let (addr, _handle, state) = helpers::start_test_server_with_state(&bots_dir).await;
    tokio::time::sleep(Duration::from_millis(50)).await;

    // Different owners so the request stays pending (a same-owner Bot↔Bot
    // request auto-approves).
    let (caller_uuid, _caller_token) =
        register_owned_bot(addr, "owner-v1-pending-a", "v1-pending-caller").await;
    let (target_uuid, _target_token) =
        register_owned_bot(addr, "owner-v1-pending-b", "v1-pending-target").await;

    let response = reqwest::Client::new()
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests"
        ))
        .header("x-avernet-principal", principal("owner-v1-pending-a"))
        .json(&json!({
            "from_actor": {"type": "bot", "id": caller_uuid},
            "to_actor": {"type": "bot", "id": target_uuid}
        }))
        .send()
        .await
        .expect("v1 create friend connection");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("v1 create body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");
    assert_eq!(body["code"], 20_100, "body: {body}");
    assert_eq!(body["data"]["status"], "pending", "body: {body}");

    let request_id = body["data"]["request_ids"][0]
        .as_str()
        .expect("v1 created request carries an id")
        .to_string();
    let request = state
        .connect_service
        .get_request(&request_id)
        .await
        .expect("the v1 create path must persist the connect request");
    assert_eq!(request.request_kind, RequestKind::Connect);
    assert_eq!(request.status, RequestStatus::Pending);
    assert_eq!(request.from_id, caller_uuid);
    assert_eq!(request.to_id, target_uuid);
}

/// F9: accepting through the retained v1 operation answers with the decided
/// projection rebuilt from the connect store (F4), so the decision actor and
/// status are the durable row's.
#[tokio::test]
async fn v1_accept_returns_decided_request_projection() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir: PathBuf = temp_dir.path().to_path_buf();
    let (addr, _handle, state) = helpers::start_test_server_with_state(&bots_dir).await;
    tokio::time::sleep(Duration::from_millis(50)).await;

    let (caller_uuid, target_uuid, request_ids) =
        create_pending_friend_connection(addr, "owner-v1-accept-a", "owner-v1-accept-b").await;
    let request_id = request_ids[0].clone();

    let http = reqwest::Client::new();
    let accepted = http
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests/{request_id}/accept"
        ))
        .header("x-avernet-principal", principal("owner-v1-accept-b"))
        .send()
        .await
        .expect("v1 accept friend connection");
    let status = accepted.status();
    let body: serde_json::Value = accepted.json().await.expect("v1 accept body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {body}");
    assert_eq!(body["code"], 20_000, "body: {body}");
    assert_eq!(body["data"]["request_id"], request_id, "body: {body}");
    assert_eq!(body["data"]["status"], "approved", "body: {body}");
    assert_eq!(body["data"]["from_actor"]["id"], caller_uuid, "body: {body}");
    assert_eq!(body["data"]["to_actor"]["id"], target_uuid, "body: {body}");
    assert_eq!(body["data"]["decided_by"]["id"], target_uuid, "body: {body}");
    assert!(body["data"]["decided_at"].as_u64().expect("decided_at is a number") > 0);

    // The mutation is durable and reflected in the connect store.
    let request = state
        .connect_service
        .get_request(&request_id)
        .await
        .expect("the decided request stays readable");
    assert_eq!(request.status, RequestStatus::Approved);
}

/// 退役语义（retire-legacy-friendship spec §2.1）：保留的
/// `DELETE /friend-connections` 上，“能管理任一端”不再足够 —— 显式 Bot
/// `actor` 只允许该 Bot 的当前 Owner。仅 Manager 的调用方获 403 且关系不变。
#[tokio::test]
async fn retired_semantics_owner_delete_denies_a_manager_only_caller() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir: PathBuf = temp_dir.path().to_path_buf();
    let (addr, _handle, state) = helpers::start_test_server_with_state(&bots_dir).await;
    tokio::time::sleep(Duration::from_millis(50)).await;

    let (actor_uuid, actor_token) =
        register_owned_bot(addr, "owner-roster-a", "roster-actor").await;
    let (friend_uuid, friend_token) =
        register_owned_bot(addr, "owner-roster-b", "roster-friend").await;

    // Establish the Bot↔Bot friendship through the legacy flow.
    let http = reqwest::Client::new();
    let created = http
        .post(format!("http://{addr}/friends/request"))
        .bearer_auth(&actor_token)
        .json(&json!({ "to_bot": friend_uuid }))
        .send()
        .await
        .expect("send friend request");
    assert_eq!(created.status(), reqwest::StatusCode::CREATED);
    let body: serde_json::Value = created.json().await.expect("friend request body");
    let request_id = body["data"]["id"].as_str().expect("request id").to_string();
    let accepted = http
        .post(format!("http://{addr}/friends/requests/{request_id}/accept"))
        .bearer_auth(&friend_token)
        .send()
        .await
        .expect("accept friend request");
    assert_eq!(accepted.status(), reqwest::StatusCode::OK);

    // Grant a MANAGER (never owner) edge on the actor Bot; the authority
    // surface only grants edges to Humans the user directory already knows.
    let ensured = http
        .post(format!("http://{addr}/me/ensure-human"))
        .header("X-Mock-User-Id", "rostermanager")
        .json(&json!({}))
        .send()
        .await
        .expect("ensure manager human");
    assert_eq!(ensured.status(), reqwest::StatusCode::OK);
    let granted = http
        .put(format!( // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway bot UUIDs
            "http://{addr}/api/v1/collaboration/bots/{actor_uuid}/managers/rostermanager"
        ))
        .header("x-avernet-principal", principal("owner-roster-a"))
        .send()
        .await
        .expect("grant manager");
    let status = granted.status();
    let body: serde_json::Value = granted.json().await.expect("manager grant body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {body}");

    let delete_url = format!(
        "http://{addr}/openapi/v1/collaboration/friend-connections?actor_type=bot&actor_id={actor_uuid}&target_actor_type=bot&target_actor_id={friend_uuid}"
    );
    let still_friends = || async {
        state
            .connect_service
            .list_friends(&actor_uuid)
            .await
            .expect("read connect friends")
            .iter()
            .any(|entry| entry.actor_id == friend_uuid)
    };
    assert!(still_friends().await);

    // A Manager-only caller ("能管理任一端") is denied and the edge survives.
    let denied = http
        .delete(&delete_url) // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway bot UUIDs
        .header("x-avernet-principal", principal("rostermanager"))
        .send()
        .await
        .expect("manager delete attempt");
    let status = denied.status();
    let body: serde_json::Value = denied.json().await.expect("manager delete body");
    assert_eq!(status, reqwest::StatusCode::FORBIDDEN, "body: {body}");
    assert_eq!(body["data"]["error_code"], "forbidden", "body: {body}");
    assert!(
        still_friends().await,
        "a denied Owner-removal must leave the relationship unchanged"
    );

    // The CURRENT owner removes the Bot's friendship.
    let removed = http
        .delete(&delete_url) // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway bot UUIDs
        .header("x-avernet-principal", principal("owner-roster-a"))
        .send()
        .await
        .expect("owner delete");
    let status = removed.status();
    let body: serde_json::Value = removed.json().await.expect("owner delete body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {body}");
    assert_eq!(body["data"], json!({ "deleted": true }), "body: {body}");
    assert!(!still_friends().await, "the owner removal revokes the edge");
}

/// 退役语义（spec §2.1）：不传 `actor` 的 DELETE 是调用者自己的解除（self）。
#[tokio::test]
async fn retired_semantics_delete_without_actor_is_caller_self_removal() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir: PathBuf = temp_dir.path().to_path_buf();
    let (addr, _handle, state) = helpers::start_test_server_with_state(&bots_dir).await;
    tokio::time::sleep(Duration::from_millis(50)).await;

    let (owned_uuid, _owned_token) =
        register_owned_bot(addr, "owner-self-removal", "self-removal-target").await;
    let http = reqwest::Client::new();

    // The Human requests a friendship with their own Bot (no from_actor → the
    // caller's own Human actor).
    let created = http
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests"
        ))
        .header("x-avernet-principal", principal("owner-self-removal"))
        .json(&json!({ "to_actor": {"type": "bot", "id": owned_uuid} }))
        .send()
        .await
        .expect("create human friend connection");
    let status = created.status();
    let body: serde_json::Value = created.json().await.expect("create body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");
    if body["data"]["status"] == "pending" {
        let request_id = body["data"]["request_ids"][0].as_str().expect("request id");
        let accepted = http
            .post(format!(
                "http://{addr}/openapi/v1/collaboration/friend-connections/requests/{request_id}/accept"
            ))
            .header("x-avernet-principal", principal("owner-self-removal"))
            .send()
            .await
            .expect("accept own request");
        assert_eq!(accepted.status(), reqwest::StatusCode::OK);
    }
    let human_actor = format!("human_{}", "owner-self-removal");
    let friends = state
        .connect_service
        .list_friends(&human_actor)
        .await
        .expect("read human friends");
    assert!(
        friends.iter().any(|entry| entry.actor_id == owned_uuid),
        "the human→bot friendship exists: {friends:?}"
    );

    // No `actor` pair: the caller removes their own side of the relationship.
    let removed = http
        .delete(format!( // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway bot UUIDs
            "http://{addr}/openapi/v1/collaboration/friend-connections?target_actor_type=bot&target_actor_id={owned_uuid}"
        ))
        .header("x-avernet-principal", principal("owner-self-removal"))
        .send()
        .await
        .expect("self delete");
    let status = removed.status();
    let body: serde_json::Value = removed.json().await.expect("self delete body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {body}");
    assert_eq!(body["data"], json!({ "deleted": true }), "body: {body}");
    let friends = state
        .connect_service
        .list_friends(&human_actor)
        .await
        .expect("read human friends after self delete");
    assert!(
        !friends.iter().any(|entry| entry.actor_id == owned_uuid),
        "the self removal revokes the human→bot edge: {friends:?}"
    );
}

async fn create_pending_friend_connection(
    addr: SocketAddr,
    requester_owner: &str,
    target_owner: &str,
) -> (String, String, Vec<String>) {
    let (caller_uuid, _caller_token) =
        register_owned_bot(addr, requester_owner, "connection-caller").await;
    let (target_uuid, _target_token) =
        register_owned_bot(addr, target_owner, "connection-target").await;
    let response = reqwest::Client::new()
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests"
        ))
        .header("x-avernet-principal", principal(requester_owner))
        .json(&json!({
            "from_actor": {"type": "bot", "id": caller_uuid},
            "to_actor": {"type": "bot", "id": target_uuid}
        }))
        .send()
        .await
        .expect("create friend connection");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("create body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");
    assert_eq!(body["data"]["status"], "pending", "body: {body}");
    let request_ids = body["data"]["request_ids"]
        .as_array()
        .expect("request ids")
        .iter()
        .map(|id| id.as_str().expect("request id").to_string())
        .collect::<Vec<_>>();
    assert_eq!(request_ids.len(), 2, "Bot connect keeps two persisted rows: {body}");
    (caller_uuid, target_uuid, request_ids)
}

async fn list_friend_connection_request_ids(
    addr: SocketAddr,
    owner: &str,
    actor_id: &str,
    direction: &str,
) -> (Vec<String>, u64) {
    let response = reqwest::Client::new()
        .get(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests"
        ))
        .header("x-avernet-principal", principal(owner))
        .query(&[
            ("actor_type", "bot"),
            ("actor_id", actor_id),
            ("direction", direction),
        ])
        .send()
        .await
        .expect("list friend connections");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("list body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {body}");
    let ids = body["data"]["items"]
        .as_array()
        .expect("request items")
        .iter()
        .map(|item| item["request_id"].as_str().expect("request id").to_string())
        .collect();
    (ids, body["data"]["total"].as_u64().expect("request total"))
}

#[tokio::test]
async fn v1_friend_connection_list_hides_internal_reverse_request() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir: PathBuf = temp_dir.path().to_path_buf();
    let (addr, _handle, _state) = helpers::start_test_server_with_state(&bots_dir).await;
    tokio::time::sleep(Duration::from_millis(50)).await;
    let (caller, target, request_ids) = create_pending_friend_connection(
        addr,
        "owner-list-a",
        "owner-list-b",
    )
    .await;

    let (caller_sent, caller_sent_total) =
        list_friend_connection_request_ids(addr, "owner-list-a", &caller, "sent").await;
    assert_eq!(caller_sent, vec![request_ids[0].clone()]);
    assert_eq!(caller_sent_total, 1);

    let (caller_received, caller_received_total) =
        list_friend_connection_request_ids(addr, "owner-list-a", &caller, "received").await;
    assert!(caller_received.is_empty(), "the requester must not receive its own reverse mirror");
    assert_eq!(caller_received_total, 0, "filtered rows must not inflate pagination totals");

    let (target_received, target_received_total) =
        list_friend_connection_request_ids(addr, "owner-list-b", &target, "received").await;
    assert_eq!(target_received, vec![request_ids[0].clone()]);
    assert_eq!(target_received_total, 1);

    let (target_sent, target_sent_total) =
        list_friend_connection_request_ids(addr, "owner-list-b", &target, "sent").await;
    assert!(target_sent.is_empty(), "the target did not independently send a request");
    assert_eq!(target_sent_total, 0);
}

#[tokio::test]
async fn v1_friend_connection_reverse_create_returns_logical_forward_request() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir: PathBuf = temp_dir.path().to_path_buf();
    let (addr, _handle, state) = helpers::start_test_server_with_state(&bots_dir).await;
    tokio::time::sleep(Duration::from_millis(50)).await;
    let (caller, target, request_ids) = create_pending_friend_connection(
        addr,
        "owner-reverse-create-a",
        "owner-reverse-create-b",
    )
    .await;
    let forward_id = &request_ids[0];
    let reverse_id = &request_ids[1];

    let reverse_create = reqwest::Client::new()
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests"
        ))
        .header("x-avernet-principal", principal("owner-reverse-create-b"))
        .json(&json!({
            "from_actor": {"type": "bot", "id": target},
            "to_actor": {"type": "bot", "id": caller}
        }))
        .send()
        .await
        .expect("reverse create friend connection");
    let status = reverse_create.status();
    let body: serde_json::Value = reverse_create.json().await.expect("reverse create body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");
    assert_eq!(body["data"]["status"], "pending", "body: {body}");
    assert_eq!(
        body["data"]["request_ids"],
        json!([forward_id]),
        "an idempotent reverse create must return the actionable logical request",
    );

    let accepted = reqwest::Client::new()
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests/{forward_id}/accept"
        ))
        .header("x-avernet-principal", principal("owner-reverse-create-b"))
        .send()
        .await
        .expect("peer accepts returned forward request");
    let status = accepted.status();
    let body: serde_json::Value = accepted.json().await.expect("accept body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {body}");
    assert_eq!(
        state.connect_service.get_request(forward_id).await.expect("forward row").status,
        RequestStatus::Approved,
    );
    assert_eq!(
        state.connect_service.get_request(reverse_id).await.expect("reverse row").status,
        RequestStatus::Approved,
        "the receiver's decision still transitions the paired mirror",
    );
}

#[tokio::test]
async fn v1_friend_connection_decisions_require_the_receiver_even_on_retry() {
    let temp_dir = helpers::create_temp_bots_dir();
    let bots_dir: PathBuf = temp_dir.path().to_path_buf();
    let (addr, _handle, state) = helpers::start_test_server_with_state(&bots_dir).await;
    tokio::time::sleep(Duration::from_millis(50)).await;
    let http = reqwest::Client::new();

    for (action, requester_owner, target_owner, expected) in [
        ("accept", "owner-decision-accept-a", "owner-decision-accept-b", RequestStatus::Approved),
        ("reject", "owner-decision-reject-a", "owner-decision-reject-b", RequestStatus::Rejected),
    ] {
        let (caller, target, request_ids) =
            create_pending_friend_connection(addr, requester_owner, target_owner).await;
        let forward_id = &request_ids[0];
        let reverse_id = &request_ids[1];

        let requester_decision = http
            .post(format!(
                "http://{addr}/openapi/v1/collaboration/friend-connections/requests/{reverse_id}/{action}"
            ))
            .header("x-avernet-principal", principal(requester_owner))
            .send()
            .await
            .expect("requester attempts to decide reverse mirror");
        let status = requester_decision.status();
        let body: serde_json::Value = requester_decision.json().await.expect("decision body");
        assert_eq!(status, reqwest::StatusCode::FORBIDDEN, "requester {action} must be denied: {body}");
        assert_eq!(
            state.connect_service.get_request(forward_id).await.expect("forward row").status,
            RequestStatus::Pending,
            "a denied reverse {action} must not decide the forward request",
        );

        let forward_url = format!("http://{addr}/openapi/v1/collaboration/friend-connections/requests/{forward_id}/{action}");
        for attempt in 0..2 {
            // Neither the requester nor an unrelated principal can decide the forward row,
            // including after the receiver has already decided it.
            for user in [requester_owner, "decision-outsider"] {
                let denied = http.post(&forward_url).header("x-avernet-principal", principal(user))
                    .send().await.expect("forward decision from non-receiver");
                assert_eq!(denied.status(), reqwest::StatusCode::FORBIDDEN);
            }
            if attempt == 0 {
                for id in &request_ids {
                    assert_eq!(state.connect_service.get_request(id).await.unwrap().status, RequestStatus::Pending);
                }
                assert!(state.connect_service.list_friends(&caller).await.unwrap().is_empty());
            }
            let decision = http.post(&forward_url).header("x-avernet-principal", principal(target_owner))
                .send().await.expect("receiver decides or retries");
            assert_eq!(decision.status(), reqwest::StatusCode::OK);
            let body: serde_json::Value = decision.json().await.expect("receiver decision body");
            assert_eq!(body["data"]["status"], if action == "accept" { "approved" } else { "rejected" });
            assert_eq!(body["data"]["edge_id"].is_u64(), action == "accept");
        }
        for (from, to) in [(&caller, &target), (&target, &caller)] {
            let friends = state.connect_service.list_friends(from).await.unwrap();
            assert_eq!(friends.len(), usize::from(action == "accept"));
            if action == "accept" {
                assert_eq!(&friends[0].actor_id, to);
            }
        }
        assert_eq!(
            state.connect_service.get_request(forward_id).await.expect("forward row").status,
            expected,
        );
        assert_eq!(
            state.connect_service.get_request(reverse_id).await.expect("reverse row").status,
            expected,
            "the receiver's {action} must still transition the paired mirror",
        );

        let repeated_requester_decision = http
            .post(format!(
                "http://{addr}/openapi/v1/collaboration/friend-connections/requests/{reverse_id}/{action}"
            ))
            .header("x-avernet-principal", principal(requester_owner))
            .send()
            .await
            .expect("requester retries decided reverse mirror");
        let status = repeated_requester_decision.status();
        let body: serde_json::Value = repeated_requester_decision
            .json()
            .await
            .expect("repeated decision body");
        assert_eq!(
            status,
            reqwest::StatusCode::FORBIDDEN,
            "a generated mirror is never directly decidable, including after {action}: {body}",
        );
    }
}
