//! Task 4 fixture generator (retire-legacy-friendship plan, spec §5.1).
//!
//! Boots a persistent SQLite BCS at the PRE-RETIREMENT baseline and drives the
//! baseline old V1 friendship POST twice (two distinct actor pairs, one forward
//! pending request each), then plants a third legacy-table-only pending row by
//! direct SQL. The DB, the returned request ids and the row dumps are parked
//! under `<repo>/apps/bcs/specs/2026-12-07-retire-legacy-friendship/fixtures/
//! legacy-friendship-upgrade/` for the Task 6 upgrade-consumption test.
//!
//! Run ONLY on a tree that still mounts the retired routes (they 404 after
//! Task 4). From the repo root:
//!
//! ```text
//! BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked \
//!   -p bcs --test zz_task4_fixture_generator -- --nocapture --test-threads=1
//! ```

mod helpers;

use std::net::SocketAddr;
use std::path::{Path, PathBuf};

use serde_json::json;

const TEST_GATEWAY_PRINCIPAL_SIGNING_KEY: &[u8] = b"test-only-gateway-principal-signing-key";

fn fixture_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../specs/2026-12-07-retire-legacy-friendship/fixtures/legacy-friendship-upgrade")
}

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

/// Baseline retired surface: `POST /bots/{bot_uuid}/friend-requests`.
async fn create_v1_friend_request(addr: SocketAddr, owner: &str, from: &str, to: &str) -> String {
    let response = reqwest::Client::new()
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/bots/{from}/friend-requests"
        ))
        .header("x-avernet-principal", principal(owner))
        .json(&json!({ "to_bot_uuid": to }))
        .send()
        .await
        .expect("v1 create friend request");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("v1 create body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");
    assert_eq!(body["code"], 20_100, "body: {body}");
    assert_eq!(body["data"]["status"], "pending", "body: {body}");
    assert_eq!(body["data"]["from_bot_uuid"], from, "body: {body}");
    assert_eq!(body["data"]["to_bot_uuid"], to, "body: {body}");
    body["data"]["request_id"]
        .as_str()
        .expect("v1 created request carries an id")
        .to_string()
}

fn sqlite(db: &Path, sql: &str) -> String {
    let mut stderr = String::new();
    for _ in 0..20 {
        let output = std::process::Command::new("sqlite3")
            .arg(db)
            .arg(sql)
            .output()
            .expect("sqlite3 invocation");
        if output.status.success() {
            return String::from_utf8(output.stdout).expect("sqlite3 utf8");
        }
        stderr = String::from_utf8_lossy(&output.stderr).into_owned();
        // The just-aborted server may still hold the WAL lock briefly.
        std::thread::sleep(std::time::Duration::from_millis(250));
    }
    panic!("sqlite3 failed after retries: {stderr}");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn generate_upgrade_fixture() {
    let dir = fixture_dir();
    std::fs::create_dir_all(&dir).expect("fixture dir");
    let db = dir.join("legacy_friendship_upgrade.db");
    for suffix in ["", "-wal", "-shm"] {
        let path = PathBuf::from(format!("{}{suffix}", db.display()));
        if path.exists() {
            std::fs::remove_file(&path).expect("remove stale fixture db");
        }
    }

    let temp_dir = helpers::create_temp_bots_dir();
    let mut config = helpers::create_test_config(&temp_dir.path().to_path_buf());
    static INIT_SECRETS: std::sync::Once = std::sync::Once::new();
    INIT_SECRETS.call_once(|| {
        // SAFETY: runs once before the persistent server resolves secrets.
        unsafe {
            std::env::set_var(
                "BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY",
                "test-only-gateway-principal-signing-key",
            );
            std::env::set_var(
                "BCS_SECRET_LOOP_LIVE",
                "test-only-gateway-principal-signing-key",
            );
        }
    });
    config.database.sqlite.path = db.to_string_lossy().into_owned();
    config.secret.provider = "env".to_string();
    config.gateway_principal.signing_key_secret = Some("loop-live".to_string());
    config.group_session_ws.signing_key_secret = "loop-live".to_string();
    let (addr, handle) = helpers::start_persistent_test_server_with_config(config).await;

    // Pair 1 (owner fixture-owner-a1 / fixture-owner-a2) and pair 2
    // (fixture-owner-b1 / fixture-owner-b2): distinct owners keep each
    // Bot↔Bot request pending (same-owner requests auto-approve).
    let (a1, _a1_token) = register_owned_bot(addr, "fixture-owner-a1", "fixture-a1").await;
    let (a2, _a2_token) = register_owned_bot(addr, "fixture-owner-a2", "fixture-a2").await;
    let (b1, _b1_token) = register_owned_bot(addr, "fixture-owner-b1", "fixture-b1").await;
    let (b2, _b2_token) = register_owned_bot(addr, "fixture-owner-b2", "fixture-b2").await;
    // Pair 3 gets only the legacy-table row below, never an HTTP request.
    let (c1, _c1_token) = register_owned_bot(addr, "fixture-owner-c1", "fixture-c1").await;
    let (c2, _c2_token) = register_owned_bot(addr, "fixture-owner-c2", "fixture-c2").await;

    let request_a = create_v1_friend_request(addr, "fixture-owner-a1", &a1, &a2).await;
    let request_b = create_v1_friend_request(addr, "fixture-owner-b1", &b1, &b2).await;
    handle.abort();

    // The legacy-table-only pending row for pair 3. Column shape mirrors the
    // rows the baseline POST writes (see the cross-check dump printed below).
    let request_c = "fixture-legacy-only-request-c1-c2";
    sqlite(
        &db,
        &format!(
            "INSERT INTO bcs_friend_requests (request_id, from_bot, to_bot, status, env) \
             VALUES ('{request_c}', '{c1}', '{c2}', 'pending', 'dev');"
        ),
    );

    // Cross-checks right after generation: the two HTTP-created pending
    // requests live in `permission_requests` (the converged Connect store —
    // the baseline does NOT mirror pending REQUESTS into the legacy table);
    // the planted id lives ONLY in `bcs_friend_requests`. No friendships are
    // approved, so `bcs_friendships` stays empty. Printed for the README.
    let legacy_rows = sqlite(
        &db,
        "SELECT request_id, from_bot, to_bot, status, env FROM bcs_friend_requests ORDER BY id;",
    );
    let connect_rows = sqlite(
        &db,
        "SELECT request_id, from_id, to_id, request_kind, status, env FROM permission_requests ORDER BY id;",
    );
    let schema_rows = sqlite(
        &db,
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name;",
    );
    let version_rows = sqlite(
        &db,
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%migration%';",
    );

    assert!(
        !legacy_rows.contains(&request_a) && !legacy_rows.contains(&request_b),
        "baseline pending requests must not mirror into the legacy table: {legacy_rows}"
    );
    assert!(
        connect_rows.contains(&request_a) && connect_rows.contains(&request_b),
        "connect rows missing: {connect_rows}"
    );
    let friendships_rows = sqlite(&db, "SELECT left_bot, right_bot FROM bcs_friendships;");
    assert!(
        friendships_rows.trim().is_empty(),
        "every generated request stays pending; no approved edge: {friendships_rows}"
    );
    assert!(
        legacy_rows.contains(request_c) && !connect_rows.contains(request_c),
        "the planted row must be legacy-table-only\nlegacy: {legacy_rows}\nconnect: {connect_rows}"
    );

    println!("=== bcs_friend_requests ===\n{legacy_rows}");
    println!("=== permission_requests ===\n{connect_rows}");
    println!("=== bcs_friendships ===\n{friendships_rows}");
    println!("=== tables ===\n{schema_rows}");
    println!("=== migration tables ===\n{version_rows}");

    let metadata = json!({
        "generated_at": "2026-12-08",
        "baseline_branch": "cleanup/bcs-retire-legacy-friendship (pre-Task-4 deletions)",
        "database": "legacy_friendship_upgrade.db",
        "env": "dev",
        "pairs": {
            "a": {
                "from_bot": a1,
                "to_bot": a2,
                "from_owner": "fixture-owner-a1",
                "to_owner": "fixture-owner-a2",
                "forward_pending_request_id": request_a,
            },
            "b": {
                "from_bot": b1,
                "to_bot": b2,
                "from_owner": "fixture-owner-b1",
                "to_owner": "fixture-owner-b2",
                "forward_pending_request_id": request_b,
            },
            "c": {
                "from_bot": c1,
                "to_bot": c2,
                "from_owner": "fixture-owner-c1",
                "to_owner": "fixture-owner-c2",
                "legacy_only_pending_request_id": request_c,
            },
        },
        "row_dumps": {
            "bcs_friend_requests": legacy_rows,
            "permission_requests": connect_rows,
        },
    });
    std::fs::write(
        dir.join("metadata.json"),
        serde_json::to_string_pretty(&metadata).expect("metadata json") + "\n",
    )
    .expect("write metadata.json");
}
