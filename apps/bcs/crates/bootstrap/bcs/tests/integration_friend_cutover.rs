//! Durable cutover and schema retirement: fresh and restarted bootstraps
//! never create the retired legacy friendship tables, a pre-cutover upgrade
//! drops them, and the running write path needs only edge-permission tables.
mod helpers;

use std::net::SocketAddr;
use std::path::Path;

use bcs_db_api::{DbPlugin, DbStatement, DbValue};
use bcs_db_local::LocalSqliteDbPlugin;
use serde_json::json;

const TEST_SIGNING_KEY_NAME: &str = "friend-cutover-test";

/// The brief's sqlite_master query: normal start and restart must leave it
/// empty for both legacy tables AND their indexes.
const LEGACY_ABSENCE_SQL: &str = "SELECT name FROM sqlite_master \
     WHERE (type = 'table' AND name IN ('bcs_friendships', 'bcs_friend_requests')) \
        OR (type = 'index' AND tbl_name IN ('bcs_friendships', 'bcs_friend_requests')) \
     ORDER BY name";

fn ensure_test_secrets() {
    static INIT: std::sync::Once = std::sync::Once::new();
    INIT.call_once(|| {
        // SAFETY: runs exactly once before any server resolves its secrets.
        unsafe {
            std::env::set_var("BCS_SECRET_FRIEND_CUTOVER_TEST", "test-only-friend-cutover-signing-key");
            std::env::set_var(
                "BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY",
                "test-only-gateway-principal-signing-key",
            );
        }
    });
}

fn test_config(db_path: &Path, bots_dir: &Path) -> bcs::BcsConfig {
    let mut config = helpers::create_test_config(&bots_dir.to_path_buf());
    config.database.sqlite.path = db_path.to_str().expect("db path utf8").into();
    config.auth.allow_mock_headers = true;
    config.secret.provider = "env".into();
    config.gateway_principal.signing_key_secret = Some(TEST_SIGNING_KEY_NAME.into());
    config.group_session_ws.signing_key_secret = TEST_SIGNING_KEY_NAME.into();
    config.session_files.backend.insert(
        "data_dir".into(),
        toml::Value::String(bots_dir.join("files").to_str().expect("files path utf8").into()),
    );
    config
}

async fn boot(config: bcs::BcsConfig) -> (SocketAddr, tokio::task::JoinHandle<Result<(), bcs::BcsError>>) {
    let server = bcs::BcsServer::new_with_storage(config)
        .await
        .expect("server boots with the current schema");
    let (addr, task, _state) = server.run_on_random_port_with_state().await.expect("server run");
    (addr, task)
}

async fn assert_no_legacy_objects(db: &LocalSqliteDbPlugin, context: &str) {
    let rows = db
        .query(DbStatement::new(LEGACY_ABSENCE_SQL))
        .await
        .expect("sqlite_master query");
    assert!(
        rows.is_empty(),
        "{context}: retired friendship tables and indexes must be absent, found: {rows:?}"
    );
}

async fn request_status(db: &LocalSqliteDbPlugin, request_id: &str) -> Option<String> {
    let rows = db
        .query(DbStatement::with_params(
            "SELECT status FROM permission_requests WHERE request_id = ?",
            vec![DbValue::from(request_id)],
        ))
        .await
        .expect("request status query");
    rows.first()
        .map(|row| row.get_string("status").expect("status column"))
        .flatten()
}

async fn approved_edge_count(db: &LocalSqliteDbPlugin, from: &str, to: &str) -> i64 {
    let rows = db
        .query(DbStatement::with_params(
            "SELECT COUNT(*) AS edges FROM edge_grants \
             WHERE from_id = ? AND to_id = ? AND grant_kind = 'permission_profile' AND status = 'approved'",
            vec![DbValue::from(from), DbValue::from(to)],
        ))
        .await
        .expect("approved edge count");
    rows[0].get_i64("edges").expect("edges column").expect("count")
}

struct Stop(tokio::task::AbortHandle);
impl Drop for Stop {
    fn drop(&mut self) {
        self.0.abort();
    }
}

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
        &jsonwebtoken::EncodingKey::from_secret(b"test-only-gateway-principal-signing-key"),
    )
    .expect("test principal token signs")
}

async fn register_owned_bot(addr: SocketAddr, owner: &str, name: &str) -> String {
    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    let token_response = client
        .get(format!("http://{addr}/openapi/v1/collaboration/register/token"))
        .header("x-avernet-principal", principal(owner))
        .send()
        .await
        .expect("register token request");
    let token_body: serde_json::Value = token_response.json().await.expect("register token body");
    let register_token = token_body["data"]["token"].as_str().expect("register token");
    let registration = client
        .post(format!("http://{addr}/openapi/v1/collaboration/register"))
        .query(&[("token", register_token), ("bot-name", name)])
        .send()
        .await
        .expect("registration request");
    let status = registration.status();
    let body: serde_json::Value = registration.json().await.expect("registration body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");
    body["data"]["bot_uuid"].as_str().expect("bot uuid").to_string()
}

/// Fresh boot from an empty file: neither the first start nor a restart ever
/// creates the retired tables or indexes, and the whole Human friend
/// lifecycle runs edge-only.
#[tokio::test]
async fn fresh_and_restarted_bootstrap_never_create_legacy_tables_and_human_flow_stays_edge_only() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("friend-cutover.sqlite");
    let db = LocalSqliteDbPlugin::new_file(db_path.to_str().unwrap()).unwrap();
    bcs::migrations::run_sqlite_migrations(&db).await.unwrap();
    assert_no_legacy_objects(&db, "fresh bootstrap").await;

    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let stop = Stop(task.abort_handle());

    let target = register_owned_bot(addr, "cutover-owner", "edge-only-target").await;
    let http = reqwest::Client::builder().no_proxy()
        .timeout(std::time::Duration::from_secs(10)).build().unwrap();
    let created = http
        .post(format!("http://{addr}/openapi/v1/collaboration/friend-connections/requests"))
        .header("x-avernet-principal", principal("cutover-human"))
        .json(&json!({"to_actor": {"type": "bot", "id": target}}))
        .send()
        .await
        .expect("create Human connect");
    let status = created.status();
    let created_body: serde_json::Value = created.json().await.expect("create body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {created_body}");
    assert_eq!(created_body["data"]["status"], "pending", "body: {created_body}");
    let request_id = created_body["data"]["request_ids"][0]
        .as_str()
        .expect("request id")
        .to_string();

    // The shared permission ledger contains other workflows, including private
    // revoke deliveries. Neither their IDs nor their history are a friend API.
    db.execute(DbStatement::with_params(
        "INSERT INTO permission_requests (request_id, env, from_id, to_id, request_kind, status, created_by) \
         SELECT 'not-a-connect', env, from_id, to_id, 'revoke', 'pending', created_by FROM permission_requests WHERE request_id = ?",
        vec![request_id.as_str().into()],
    )).await.unwrap();
    let requests_url = format!("http://{addr}/openapi/v1/collaboration/friend-connections/requests");
    let sent = http.get(&requests_url).query(&[("direction", "sent"), ("page_size", "1")])
        .header("x-avernet-principal", principal("cutover-human")).send().await.unwrap();
    assert_eq!(sent.status(), reqwest::StatusCode::OK);
    let sent: serde_json::Value = sent.json().await.unwrap();
    assert_eq!(sent["data"]["total"], 1);
    assert_eq!(sent["data"]["items"][0]["request_id"], request_id);
    for (action, actor) in [("accept", "cutover-owner"), ("reject", "cutover-owner"), ("cancel", "cutover-human")] {
        let response = http.post(format!("{requests_url}/not-a-connect/{action}"))
            .header("x-avernet-principal", principal(actor)).send().await.unwrap();
        assert_eq!(response.status(), reqwest::StatusCode::NOT_FOUND, "{action}");
    }
    assert_eq!(request_status(&db, "not-a-connect").await.as_deref(), Some("pending"));

    let accepted = http
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests/{request_id}/accept"
        ))
        .header("x-avernet-principal", principal("cutover-owner"))
        .send()
        .await
        .expect("approve Human connect");
    let status = accepted.status();
    let accepted_body: serde_json::Value = accepted.json().await.expect("accept body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {accepted_body}");

    let list_url = format!(
        "http://{addr}/openapi/v1/collaboration/friend-connections?actor_type=human&actor_id=cutover-human"
    );
    let listed = http
        .get(&list_url)
        .header("x-avernet-principal", principal("cutover-human"))
        .send()
        .await
        .expect("list Human friends");
    let list_body: serde_json::Value = listed.json().await.expect("list body");
    assert_eq!(list_body["data"]["total"], 1, "body: {list_body}");
    assert_eq!(list_body["data"]["items"][0]["actor"]["id"], target);

    let removed = http
        .delete(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections?target_actor_type=bot&target_actor_id={target}"
        ))
        .header("x-avernet-principal", principal("cutover-human"))
        .send()
        .await
        .expect("revoke Human friend");
    let status = removed.status();
    let removed_body: serde_json::Value = removed.json().await.expect("delete body");
    assert_eq!(status, reqwest::StatusCode::OK, "body: {removed_body}");
    assert_eq!(removed_body["data"]["deleted"], true);

    let replay = http
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests/{request_id}/accept"
        ))
        .header("x-avernet-principal", principal("cutover-owner"))
        .send()
        .await
        .expect("replay approved request");
    assert_eq!(replay.status(), reqwest::StatusCode::OK);
    let relisted = http
        .get(&list_url)
        .header("x-avernet-principal", principal("cutover-human"))
        .send()
        .await
        .expect("relist after approved replay");
    let relisted_body: serde_json::Value = relisted.json().await.expect("relist body");
    assert_eq!(relisted_body["data"]["total"], 0, "body: {relisted_body}");

    assert_no_legacy_objects(&db, "after the full friend lifecycle on the first server").await;

    // Restart on the same file: the runner must not rebuild anything retired.
    drop(stop);
    task.abort();
    let _ = task.await;
    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let stop = Stop(task.abort_handle());
    assert_no_legacy_objects(&db, "after restart").await;

    // A real relation exists again, then a strict read failure must cross the
    // HTTP boundary as non-2xx without revoking either side state.
    let renewed = http
        .post(format!("http://{addr}/openapi/v1/collaboration/friend-connections/requests"))
        .header("x-avernet-principal", principal("cutover-human"))
        .json(&json!({"to_actor": {"type": "bot", "id": target}}))
        .send()
        .await
        .expect("new request after revoke");
    let renewed_body: serde_json::Value = renewed.json().await.expect("new request body");
    let renewed_id = renewed_body["data"]["request_ids"][0].as_str().expect("new request id");
    assert_ne!(renewed_id, request_id);
    let accepted = http
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests/{renewed_id}/accept"
        ))
        .header("x-avernet-principal", principal("cutover-owner"))
        .send()
        .await
        .expect("approve renewed request");
    assert_eq!(accepted.status(), reqwest::StatusCode::OK);
    db.execute(DbStatement::new("DROP TABLE permission_profiles"))
        .await
        .unwrap();
    let failed = http
        .delete(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections?target_actor_type=bot&target_actor_id={target}"
        ))
        .header("x-avernet-principal", principal("cutover-human"))
        .send()
        .await
        .expect("failed revoke response");
    assert_ne!(failed.status().is_success(), true, "a strict candidate-read failure must not return 2xx");
    let statuses = db.query(DbStatement::new("SELECT status FROM edge_grants WHERE grant_kind = 'permission_profile' AND from_id = 'human_cutover-human'")).await.unwrap();
    assert_eq!(statuses.len(), 1);
    assert_eq!(statuses[0].get_string("status").unwrap().as_deref(), Some("approved"));
    assert_no_legacy_objects(&db, "after the strict-failure path").await;
    drop(stop);
}

/// Upgrade path: a pre-cutover database (Task-4 fixture, schema at version 47
/// with both legacy tables) goes through the retirement migration, the legacy
/// tables are dropped, and pending request ids issued through the retired V1
/// surface stay decidable through the retained friend-connections operations.
/// Data construction here is deliberately separate from the fresh-boot case.
#[tokio::test]
async fn upgraded_database_settles_pre_cutover_request_ids_and_drops_legacy_tables() {
    ensure_test_secrets();
    let fixture_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../specs/2026-12-07-retire-legacy-friendship/fixtures/legacy-friendship-upgrade");
    let metadata: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(fixture_dir.join("metadata.json")).expect("fixture metadata"),
    )
    .expect("fixture metadata parses");
    let pair = |name: &str| metadata["pairs"][name].clone();
    let (pair_a, pair_b, pair_c) = (pair("a"), pair("b"), pair("c"));
    let request_a = pair_a["forward_pending_request_id"].as_str().expect("pair a request id");
    let request_b = pair_b["forward_pending_request_id"].as_str().expect("pair b request id");
    let legacy_c = pair_c["legacy_only_pending_request_id"].as_str().expect("pair c legacy id");

    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("upgraded.sqlite");
    std::fs::copy(fixture_dir.join("legacy_friendship_upgrade.db"), &db_path)
        .expect("copy fixture db");
    let db = LocalSqliteDbPlugin::new_file(db_path.to_str().unwrap()).unwrap();

    // Fixture guard: the pre-upgrade database really carries the legacy tables
    // and the pre-retirement history.
    let before_legacy = db
        .query(DbStatement::new(LEGACY_ABSENCE_SQL))
        .await
        .expect("pre-upgrade sqlite_master query");
    assert!(!before_legacy.is_empty(), "the fixture must contain the legacy objects");
    // Overlay a stale approved legacy friendship on the *copy*, retaining
    // the byte-identical baseline fixture and its original three request cases.
    // These two protected Bots have different owners and no permission edges.
    let stale_from = pair_c["from_bot"].as_str().unwrap();
    let stale_to = pair_a["to_bot"].as_str().unwrap();
    let (left, right) = if stale_from < stale_to { (stale_from, stale_to) } else { (stale_to, stale_from) };
    let inserted = db.execute(DbStatement::with_params(
        "INSERT INTO bcs_friendships (left_bot,right_bot,env) VALUES (?,?,'dev')",
        vec![left.into(), right.into()],
    )).await.expect("seed approved legacy-only pair");
    assert_eq!(inserted.affected_rows, 1);
    assert_eq!(approved_edge_count(&db, stale_from, stale_to).await, 0);
    assert_eq!(approved_edge_count(&db, stale_to, stale_from).await, 0);
    let history_before = db
        .query(DbStatement::new(
            "SELECT version, name, dialect, checksum FROM bcs_schema_migrations WHERE version <= 47 ORDER BY version",
        ))
        .await
        .expect("pre-upgrade history");
    assert_eq!(history_before.len(), 47, "fixture history is the pre-retirement chain");

    bcs::migrations::run_sqlite_migrations(&db)
        .await
        .expect("retirement migration applies on the fixture database");
    assert_no_legacy_objects(&db, "after the retirement migration").await;
    let history_after = db
        .query(DbStatement::new(
            "SELECT version, name, dialect, checksum FROM bcs_schema_migrations WHERE version <= 47 ORDER BY version",
        ))
        .await
        .expect("post-upgrade history");
    assert_eq!(history_after, history_before, "pre-retirement history is unchanged");
    let retirement = db
        .query(DbStatement::new(
            "SELECT name, dialect FROM bcs_schema_migrations WHERE version = 48",
        ))
        .await
        .expect("retirement record");
    assert_eq!(retirement.len(), 1);
    assert_eq!(
        retirement[0].get_string("name").unwrap().as_deref(),
        Some("retire_legacy_friendship")
    );

    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let stop = Stop(task.abort_handle());
    assert_no_legacy_objects(&db, "after the upgraded service boots").await;
    let http = reqwest::Client::builder().no_proxy()
        .timeout(std::time::Duration::from_secs(10)).build().unwrap();
    let base = format!("http://{addr}/openapi/v1/collaboration");
    let decide = |request_id: &str, action: &str, decider: &str| {
        let http = http.clone();
        let base = base.clone();
        let request_id = request_id.to_string();
        let action = action.to_string();
        let decider = decider.to_string();
        async move {
            let response = http
                .post(format!("{base}/friend-connections/requests/{request_id}/{action}"))
                .header("x-avernet-principal", principal(&decider))
                .send()
                .await
                .expect("decide request");
            let status = response.status();
            let body: serde_json::Value = response.json().await.expect("decide body");
            (status, body)
        }
    };

    let listed = http.get(format!("{base}/friend-connections"))
        .query(&[("actor_type", "bot"), ("actor_id", stale_from)])
        .header("x-avernet-principal", principal(pair_c["from_owner"].as_str().unwrap()))
        .send().await.unwrap().error_for_status().unwrap().json::<serde_json::Value>().await.unwrap();
    assert_eq!(listed["data"]["total"], 0, "{listed}");
    assert_eq!(listed["data"]["items"], json!([]));
    let token = db.query(DbStatement::with_params(
        "SELECT session_token FROM bcs_bots WHERE bot_uuid=? AND env='dev'", vec![stale_from.into()],
    )).await.unwrap()[0].get_string("session_token").unwrap().unwrap();
    assert!(addr.ip().is_loopback(), "fixture credentials are loopback-only");
    let groups_url = format!("http://127.0.0.1:{}/groups", addr.port());
    for command in [
        json!({"driver_bot": stale_from, "label": "legacy-only", "participants": [{"bot_uuid": stale_to}]}),
        json!({"driver_bot": stale_from, "group_kind": "dm", "target_actor_id": stale_to, "participants": []}),
    ] {
        let denied = http.post(&groups_url).bearer_auth(&token).json(&command).send().await.unwrap();
        let status = denied.status();
        let body = denied.text().await.unwrap();
        assert_eq!(status, reqwest::StatusCode::FORBIDDEN, "{body}");
        assert!(body.contains("not friends"), "expected friendship denial, not an unrelated 403: {body}");
    }

    // Pair A: only the receiver side may decide; the requester's owner is
    // refused and leaves the request pending for the real receiver.
    let a_from = pair_a["from_bot"].as_str().expect("pair a from bot");
    let a_to = pair_a["to_bot"].as_str().expect("pair a to bot");
    let (status, body) = decide(request_a, "accept", pair_a["from_owner"].as_str().unwrap()).await;
    assert_eq!(status, reqwest::StatusCode::FORBIDDEN, "non-receiver accept must be refused: {body}");
    assert_eq!(request_status(&db, request_a).await.as_deref(), Some("pending"));
    let (status, body) = decide(request_a, "accept", pair_a["to_owner"].as_str().unwrap()).await;
    assert_eq!(status, reqwest::StatusCode::OK, "receiver accepts the original id: {body}");
    assert_eq!(request_status(&db, request_a).await.as_deref(), Some("approved"));
    assert_eq!(approved_edge_count(&db, a_from, a_to).await, 1);
    assert_eq!(approved_edge_count(&db, a_to, a_from).await, 1);
    let listed = http
        .get(format!("{base}/friend-connections?actor_type=bot&actor_id={a_from}"))
        .header("x-avernet-principal", principal(pair_a["from_owner"].as_str().unwrap()))
        .send()
        .await
        .expect("list pair a friends");
    let list_body: serde_json::Value = listed.json().await.expect("list pair a body");
    assert_eq!(list_body["data"]["total"], 1, "body: {list_body}");
    assert_eq!(list_body["data"]["items"][0]["actor"]["id"], a_to);

    // Pair B: the receiver rejects through the retained operation.
    let b_from = pair_b["from_bot"].as_str().expect("pair b from bot");
    let b_to = pair_b["to_bot"].as_str().expect("pair b to bot");
    let (status, body) = decide(request_b, "reject", pair_b["from_owner"].as_str().unwrap()).await;
    assert_eq!(status, reqwest::StatusCode::FORBIDDEN, "non-receiver reject must be refused: {body}");
    let (status, body) = decide(request_b, "reject", pair_b["to_owner"].as_str().unwrap()).await;
    assert_eq!(status, reqwest::StatusCode::OK, "receiver rejects the original id: {body}");
    assert_eq!(request_status(&db, request_b).await.as_deref(), Some("rejected"));
    assert_eq!(approved_edge_count(&db, b_from, b_to).await, 0);
    assert_eq!(approved_edge_count(&db, b_to, b_from).await, 0);

    // A legacy-table-only id answers friend_request_not_found on both
    // decisions and never blocks a fresh request for the same actor pair.
    let (status, body) = decide(legacy_c, "accept", pair_c["to_owner"].as_str().unwrap()).await;
    assert_eq!(status, reqwest::StatusCode::NOT_FOUND, "legacy-only id: {body}");
    assert_eq!(body["data"]["error_code"], "friend_request_not_found", "body: {body}");
    let (status, body) = decide(legacy_c, "reject", pair_c["to_owner"].as_str().unwrap()).await;
    assert_eq!(status, reqwest::StatusCode::NOT_FOUND, "legacy-only id: {body}");
    assert_eq!(body["data"]["error_code"], "friend_request_not_found", "body: {body}");

    let c_from = pair_c["from_bot"].as_str().expect("pair c from bot");
    let c_to = pair_c["to_bot"].as_str().expect("pair c to bot");
    let created = http
        .post(format!("{base}/friend-connections/requests"))
        .header("x-avernet-principal", principal(pair_c["from_owner"].as_str().unwrap()))
        .json(&json!({
            "from_actor": {"type": "bot", "id": c_from},
            "to_actor": {"type": "bot", "id": c_to},
        }))
        .send()
        .await
        .expect("fresh request for the legacy-only pair");
    let status = created.status();
    let created_body: serde_json::Value = created.json().await.expect("fresh create body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {created_body}");
    assert_eq!(created_body["data"]["status"], "pending", "body: {created_body}");
    let fresh_id = created_body["data"]["request_ids"][0]
        .as_str()
        .expect("fresh request id");
    assert_ne!(fresh_id, legacy_c);

    assert_no_legacy_objects(&db, "after every upgraded-surface decision").await;
    drop(stop);
}
