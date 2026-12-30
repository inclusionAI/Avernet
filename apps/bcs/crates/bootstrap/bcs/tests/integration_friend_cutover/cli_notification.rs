#![allow(clippy::unwrap_used, clippy::expect_used, reason = "fixture and assertion failures must fail the test")]

use super::*;
use axum::{Json, Router, extract::State, http::HeaderMap, routing::post};
use bcs_api_http::v1::gateway_principal::{GatewayPrincipalTokenVerifier, GatewayPrincipalTrust};
use serde_json::Value;
use tokio::sync::mpsc;

const WORK_ORDER_TEST_KEY: &[u8] = b"test-only-friend-cutover-signing-key";
const PRINCIPAL_HEADER: &str = "x-avernet-principal";

fn work_order_user(headers: &HeaderMap) -> Option<String> {
    let trust = GatewayPrincipalTrust::new(vec!["bcs".into()], "backend", "bare").unwrap();
    let verifier = GatewayPrincipalTokenVerifier::new(WORK_ORDER_TEST_KEY, trust).unwrap();
    let token = headers.get(PRINCIPAL_HEADER)?.to_str().ok()?;
    verifier.verify(token).ok()?.user.map(|user| user.id)
}

async fn record_work_order(
    State(tx): State<mpsc::UnboundedSender<(HeaderMap, Value)>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> reqwest::StatusCode {
    let status = if work_order_user(&headers).is_some() {
        reqwest::StatusCode::CREATED
    } else {
        reqwest::StatusCode::UNAUTHORIZED
    };
    tx.send((headers, body)).expect("record work-order delivery");
    status
}

#[tokio::test]
async fn legacy_bot_request_delivers_work_order_as_authority_owner() {
    check_legacy_bot_work_order(OwnerState::Initialized, true, false, Some("caller-owner")).await;
}

#[tokio::test]
async fn legacy_bot_request_delivers_work_order_with_created_by_fallback() {
    check_legacy_bot_work_order(OwnerState::Uninitialized, true, true, Some("legacy-creator")).await;
}

#[tokio::test]
async fn legacy_bot_request_without_compatibility_owner_keeps_pending() {
    check_legacy_bot_work_order(OwnerState::Uninitialized, true, false, None).await;
}

#[tokio::test]
async fn legacy_bot_request_with_corrupt_authority_does_not_use_creator() {
    check_legacy_bot_work_order(OwnerState::Corrupt, true, true, None).await;
}

#[tokio::test]
async fn legacy_bot_request_without_work_order_config_keeps_pending() {
    check_legacy_bot_work_order(OwnerState::Initialized, false, false, None).await;
}

#[derive(Clone, Copy)]
enum OwnerState { Initialized, Uninitialized, Corrupt }

async fn check_legacy_bot_work_order(
    owner_state: OwnerState,
    configured: bool,
    legacy_fallback: bool,
    expected_user: Option<&str>,
) {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("cli-friend.sqlite");
    let mut config = test_config(&db_path, dir.path());
    config.bot_authority.legacy_created_by_fallback = legacy_fallback;

    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let backend = listener.local_addr().unwrap();
    let (tx, mut events) = mpsc::unbounded_channel();
    let peer = tokio::spawn(async move {
        axum::serve(listener, Router::new()
            .route("/api/v1/work-orders/events", post(record_work_order))
            .with_state(tx)).await.unwrap();
    });
    let _peer = Stop(peer.abort_handle());
    config.friend_work_order_base_url = configured.then(|| format!("http://{backend}"));
    let (addr, task) = boot(config).await;
    let _server = Stop(task.abort_handle());

    let (caller, token) = register_owned_bot_with_token(addr, "caller-owner", "cli-caller").await;
    let target = register_owned_bot(addr, "target-owner", "cli-target").await;
    let db = LocalSqliteDbPlugin::new_file(db_path.to_str().unwrap()).unwrap();
    if matches!(owner_state, OwnerState::Uninitialized | OwnerState::Corrupt) {
        db.execute(DbStatement::with_params(
            "UPDATE bcs_bots SET ownership_version = ?, created_by = 'legacy-creator' WHERE bot_uuid = ?",
            vec![DbValue::from(if matches!(owner_state, OwnerState::Uninitialized) { 0_i64 } else { 2_i64 }), DbValue::from(caller.as_str())],
        )).await.expect("seed uninitialized legacy ownership");
        db.execute(DbStatement::with_params(
            "DELETE FROM edge_grants WHERE to_id = ? AND grant_kind = 'owner'",
            vec![DbValue::from(caller.as_str())],
        )).await.expect("remove initialized Owner edge");
    } else {
        db.execute(DbStatement::with_params(
            "UPDATE bcs_bots SET created_by = 'historical-creator' WHERE bot_uuid = ?",
            vec![DbValue::from(caller.as_str())],
        )).await.expect("seed a historical creator distinct from the current Owner");
    }

    let http = reqwest::Client::builder().no_proxy()
        .timeout(std::time::Duration::from_secs(10)).build().unwrap();
    let send = || http.post(format!("http://{addr}/friends/request"))
        .bearer_auth(&token)
        .header("x-request-id", "cli-friend-request")
        .json(&json!({"to_bot": target}))
        .send();
    let response = send().await.expect("send a CLI-shaped request");
    let status = response.status();
    let body: Value = response.json().await.expect("friend request response");
    assert_eq!(status, reqwest::StatusCode::CREATED, "{body}");
    assert_eq!(body["data"]["status"], "pending", "{body}");
    let request_id = body["data"]["id"].as_str().unwrap();
    assert_eq!(request_status(&db, request_id).await.as_deref(), Some("pending"));

    if let Some(expected_user) = expected_user {
        let (headers, event) = events.try_recv().expect("work order was posted before the CLI response");
        assert_eq!(work_order_user(&headers).as_deref(), Some(expected_user));
        assert!(headers.get("authorization").is_none(), "Bot credential stays at BCS");
        assert_eq!(headers["x-request-id"], "cli-friend-request");
        assert_eq!(event["event_type"], "BOT2BOT_FRIEND_APPLIED");
        assert_eq!(event["event_category"], "APPROVAL");
        assert_eq!(event["biz_id"], request_id);
        assert_eq!(event["biz_data"]["applicant_actor_id"], caller);
        assert_eq!(event["biz_data"]["target_bot_id"], target);
        assert_eq!(event["approver_user_ids"], json!(["target-owner"]));
        assert!(event.get("applicant_user_id").is_none(), "Backend derives it from the principal");
    } else {
        assert!(events.try_recv().is_err(), "no configured delivery or resolvable applicant Owner");
    }

    let duplicate = send().await.expect("repeat the same pending request");
    assert_eq!(duplicate.status(), reqwest::StatusCode::OK);
    assert_eq!(duplicate.json::<Value>().await.unwrap()["data"]["id"], request_id);
    assert!(events.try_recv().is_err(), "duplicate pending does not send another work order");
}
