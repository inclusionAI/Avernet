//! `/auth/user` integration tests.
//!
//! Covers the chain-backed identity resolution for `GET /auth/user`:
//!
//! - **Local / no-OAuth** (`[auth]` with `chain = ["local"]`): `/auth/user` is
//!   mounted (identity-only router) and returns the mock principal from config
//!   or `X-Mock-*` headers. Before the refactor this returned 404 because the
//!   `/auth/*` router required a full OAuth config + provider to mount.
//! - **OAuth cookie**: with a bound `bcs_session` cookie, `/auth/user` returns
//!   the user_id/name/avatar carried from the identity row through
//!   `verify_oauth_session` (proving `AuthPrincipal.avatar` propagation).
//! - **Anonymous**: when no plugin yields a principal, 401 is returned.
//! - **Protocol routes stay absent without OAuth**: `/auth/url` is 404 in the
//!   local-only config (identity-only mounts just `/auth/user`).

use std::net::SocketAddr;
use std::path::PathBuf;
use std::time::Duration;

use serde_json::{json, Value};

use bcs::{BcsConfig, BcsError, BcsServer};

/// Build a minimal in-memory BCS config. `auth` is spliced in verbatim.
fn config_with_auth(bots_dir: &PathBuf, auth: Value) -> BcsConfig {
    let config_json = json!({
        "bind": "127.0.0.1",
        "port": 0,
        "bots_base_dir": bots_dir,
        "max_history_per_session": 100,
        "store_messages": true,
        "max_groups_as_driver": 3,
        "group_chat_delay_min_ms": 0,
        "group_chat_delay_max_ms": 0,
        "max_group_members": 5,
        "max_groups_as_member": 10,
        "max_group_messages": 100,
        "onboard_binding_enabled": false,
        "strict_container_validation": false,
        "bcs_endpoint": null,
        "default_visibility": null,
        "api": {
            "auth": {
                "chain": ["gateway"],
                "gateway": { "signing_key_secret": "bcs-api-principal-signing-key" }
            }
        },
        "auth": auth,
        "logging": {
            "default_level": "info",
            "console": true,
            "modules": {},
            "tags": {},
            "outputs": []
        }
    });
    serde_json::from_value(config_json).expect("Failed to parse BcsConfig")
}

async fn start(
    config: BcsConfig,
) -> (SocketAddr, tokio::task::JoinHandle<Result<(), BcsError>>) {
    BcsServer::new_allowing_private_outbound_for_tests(config)
        .run_on_random_port()
        .await
        .expect("Failed to start server")
}

const TEST_JWT_SECRET: &str = "test-secret-key-at-least-32-bytes!!";

// ---------------------------------------------------------------------------
// Local / no-OAuth config
// ---------------------------------------------------------------------------

/// With `chain = ["local"]` and a mock user_id, but NO `[auth.oauth]`, the
/// identity-only router mounts `GET /auth/user` and resolves the local mock
/// principal from config.
#[tokio::test]
async fn auth_user_returns_local_mock_when_no_oauth() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_auth(
        &tmp.path().to_path_buf(),
        json!({
            "chain": ["local"],
            "mock_user_id": "000000",
            "mock_user_name": "guest",
            "allow_mock_headers": true,
        }),
    );
    let (addr, handle) = start(config).await;

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/user"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/user");
    assert_eq!(resp.status(), 200, "/auth/user must be mounted for local-only config");

    let body: Value = resp.json().await.expect("json body");
    assert_eq!(body["user_id"], "000000", "config mock_user_id");
    assert_eq!(body["name"], "guest", "config mock_user_name");
    assert_eq!(body["provider"], "Local", "local source name");
    assert_eq!(body["avatar"], Value::Null, "mock principal has no avatar");

    handle.abort();
}

/// `X-Mock-*` headers override the config defaults when `allow_mock_headers`
/// is enabled.
#[tokio::test]
async fn auth_user_local_headers_override_config() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_auth(
        &tmp.path().to_path_buf(),
        json!({
            "chain": ["local"],
            "mock_user_id": "000000",
            "mock_user_name": "guest",
            "allow_mock_headers": true,
        }),
    );
    let (addr, handle) = start(config).await;

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/user"))
        .header("X-Mock-User-Id", "999")
        .header("X-Mock-Nick-Name", "Alice")
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/user");
    assert_eq!(resp.status(), 200);

    let body: Value = resp.json().await.expect("json body");
    assert_eq!(body["user_id"], "999", "header overrides user_id");
    assert_eq!(body["name"], "Alice", "header overrides name");
    assert_eq!(body["provider"], "Local");

    handle.abort();
}

/// When the local plugin yields no principal (no mock_user_id, no headers,
/// `allow_mock_headers = false`), `/auth/user` returns 401.
#[tokio::test]
async fn auth_user_unauthorized_when_anonymous() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_auth(
        &tmp.path().to_path_buf(),
        json!({
            "chain": ["local"],
            "allow_mock_headers": false,
        }),
    );
    let (addr, handle) = start(config).await;

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/user"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/user");
    assert_eq!(resp.status(), 401, "anonymous must be unauthorized");

    handle.abort();
}

/// In the local-only config, the OAuth protocol routes (`/auth/url`) must NOT
/// be mounted — only `/auth/user` is.
#[tokio::test]
async fn auth_url_absent_in_local_only_config() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_auth(
        &tmp.path().to_path_buf(),
        json!({
            "chain": ["local"],
            "mock_user_id": "000000",
            "mock_user_name": "guest",
        }),
    );
    let (addr, handle) = start(config).await;

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/url"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/url");
    assert_eq!(
        resp.status(),
        404,
        "/auth/url must be absent when no OAuth provider is configured"
    );

    handle.abort();
}

#[tokio::test]
async fn retired_group_workspace_write_returns_not_found_without_credentials() {
    let tmp = tempfile::tempdir().unwrap();
    let config = config_with_auth(&tmp.path().to_owned(), json!({ "chain": ["session"] }));
    let (addr, handle) = start(config).await;

    let response = reqwest::Client::new()
        .put(format!("http://{addr}/groups/test-group/workspace"))
        .json(&json!({ "decisions": [], "notes": [], "tasks": [], "audit_log": [] }))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), reqwest::StatusCode::NOT_FOUND);

    handle.abort();
}

// ---------------------------------------------------------------------------
// OAuth cookie config — proved Avatar propagation
// ---------------------------------------------------------------------------

/// With `[auth.oauth]` configured and a bound `bcs_session` cookie,
/// `/auth/user` returns user_id/name/avatar carried from the identity row
/// through `verify_oauth_session`. This exercises the `AuthPrincipal.avatar`
/// propagation end-to-end.
#[tokio::test]
async fn auth_user_returns_oauth_name_and_avatar_from_cookie() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_auth(
        &tmp.path().to_path_buf(),
        json!({
            // OAuth-only chain: we want the cookie path to resolve, not the
            // local mock (which, when `mock_user_id` is set, would short-circuit
            // first and mask the cookie). The mixed-chain precedence behavior is
            // exercised conceptually by the local-only tests above.
            "chain": ["oauth_session"],
            "allow_mock_headers": false,
            "oauth": {
                "jwt_secret": TEST_JWT_SECRET,
                "base_url": "https://bcs.example.com",
                "idle_timeout_minutes": 30,
                "cookie_secure": false,
                "providers": {
                    "google": {
                        "client_id": "test-client-id.apps.googleusercontent.com",
                        "client_secret": "test-client-secret",
                    }
                }
            }
        }),
    );

    // Need the in-process state to seed the identity row + bind the JWT hash.
    let (addr, handle, state) = BcsServer::new_allowing_private_outbound_for_tests(config)
        .run_on_random_port_with_state()
        .await
        .expect("start server with state");

    let user_port = state
        .user_identity_port
        .clone()
        .expect("user_identity_port wired");

    // Seed an identity row with name + avatar (as the OAuth callback would).
    let user_id = user_port
        .ensure_identity(
            "google",
            "ext-123",
            Some("Alice OAuth"),
            Some("https://example.com/a.png"),
            &state.auth_config.oauth.as_ref().expect("oauth config").env,
        )
        .await
        .expect("ensure_identity");

    // Seed a STRICT session through the safe install path (the same
    // lifecycle the shared login entrys use; the old unconditional
    // `update_token` backdoor is gone).
    let env = state
        .auth_config
        .oauth
        .as_ref()
        .expect("oauth config")
        .env
        .clone();
    let identities = state
        .auth_session_identity
        .clone()
        .expect("strict session identity port wired");
    let engine = bcs_auth_oauth::OAuthSessionEngine::new(
        bcs_jwt::OAuthSessionJwt::new(TEST_JWT_SECRET),
        identities,
        env.clone(),
        1800,
    );
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs();
    let jwt = engine
        .install(
            bcs_auth_api::session::SessionScope {
                user_id: user_id.clone(),
                provider: "google".to_string(),
                env,
            },
            Some("Alice OAuth".to_string()),
            now,
        )
        .await
        .expect("strict session install")
        .token;

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/user"))
        .header("cookie", format!("bcs_session={jwt}"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/user");

    assert_eq!(resp.status(), 200, "bound cookie should authenticate");
    let body: Value = resp.json().await.expect("json body");
    assert_eq!(body["user_id"], user_id, "internal user_id from ensure_identity");
    assert_eq!(body["name"], "Alice OAuth", "name carried from identity row");
    assert_eq!(
        body["avatar"],
        "https://example.com/a.png",
        "avatar carried from identity row via AuthPrincipal.avatar"
    );
    assert_eq!(body["provider"], "google", "oauth source from claims.src");

    let response = reqwest::Client::new().get(format!("http://{addr}/collaboration/user/me"))
        .header("cookie", format!("bcs_session={jwt}")).send().await.unwrap();
    assert_eq!(response.status(), 200);
    assert_eq!(response.headers()["cache-control"], "no-store");
    let browser: Value = response.json().await.unwrap();
    assert_eq!(browser["data"]["user_id"], user_id);
    assert_eq!(browser["data"]["display_name"], "Alice OAuth");

    handle.abort();
}

/// Native browser and Gateway callers use different trusted boundaries but
/// the same V1 application. There is no fallback from rejected credentials.
#[tokio::test]
async fn browser_launch_uses_configured_human_and_rejects_identity_confusion() {
    let tmp = tempfile::TempDir::new().unwrap();
    let config = config_with_auth(&tmp.path().to_path_buf(), json!({
        "chain": ["local"], "mock_user_id": "001", "mock_user_name": "Alice", "allow_mock_headers": false,
    }));
    let (addr, handle) = start(config).await;
    let client = reqwest::Client::new();
    let base = format!("http://{addr}/collaboration/user");
    let response = client.get(format!("{base}/me")).send().await.unwrap();
    assert_eq!(response.status(), 200);
    let body: Value = response.json().await.unwrap();
    assert_eq!(body["data"]["user_id"], "001");
    let response = client.get(format!("{base}/bots/mine?kind=bot&limit=20"))
        .header("x-bcs-expected-user", "001").send().await.unwrap();
    assert_eq!(response.status(), 200);
    for (header, value) in [("authorization", "Bearer bot-credential"), ("actor", "bot-id"),
        ("x-avernet-principal", "invalid-gateway") ] {
        assert_eq!(client.get(format!("{base}/me")).header(header, value).send().await.unwrap().status(), 401);
    }
    let changed = client.post(format!("{base}/groups")).header("x-bcs-expected-user", "other")
        .json(&json!({})).send().await.unwrap();
    assert_eq!(changed.status(), 403);
    let changed: Value = changed.json().await.unwrap();
    assert_eq!(changed["data"]["error_code"], "user_context_changed");
    assert_eq!(client.post(format!("{base}/groups")).json(&json!({})).send().await.unwrap().status(), 403);
    assert_eq!(client.post(format!("{base}/groups")).header("x-bcs-expected-user", "001")
        .header("sec-fetch-site", "cross-site").json(&json!({})).send().await.unwrap().status(), 403);
    // Correct context reaches the existing V1 DTO, which rejects an empty group.
    assert_eq!(client.post(format!("{base}/groups")).header("x-bcs-expected-user", "001")
        .json(&json!({})).send().await.unwrap().status(), 400);
    assert_eq!(client.get(format!("http://{addr}/openapi/v1/collaboration/me"))
        .send().await.unwrap().status(), 401, "native login never replaces Gateway authentication");
    handle.abort();
}

#[tokio::test]
async fn browser_launch_without_authenticated_human_fails_closed() {
    let tmp = tempfile::TempDir::new().unwrap();
    let config = config_with_auth(&tmp.path().to_path_buf(), json!({"chain": ["local"], "allow_mock_headers": false}));
    let (addr, handle) = start(config).await;
    assert_eq!(reqwest::Client::new().get(format!("http://{addr}/collaboration/user/me"))
        .header("x-mock-user-id", "001").send().await.unwrap().status(), 401);
    handle.abort();
}

/// Sanity: when the local plugin is in the chain but `allow_mock_headers` is
/// off and the cookie is unbound, OAuth still does not authenticate and the
/// local plugin yields no principal → 401 (not the mock fallback, because mock
/// identity is unset).
#[tokio::test]
async fn auth_user_rejects_unbound_cookie_without_mock_identity() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_auth(
        &tmp.path().to_path_buf(),
        json!({
            "chain": ["local", "oauth_session"],
            "allow_mock_headers": false,
            "oauth": {
                "jwt_secret": TEST_JWT_SECRET,
                "base_url": "https://bcs.example.com",
                "cookie_secure": false,
                "providers": {
                    "google": {
                        "client_id": "test-client-id.apps.googleusercontent.com",
                        "client_secret": "test-client-secret",
                    }
                }
            }
        }),
    );
    let (addr, handle) = start(config).await;

    // A well-signed but never-bound JWT: oauth_session rejects it, local has no
    // mock identity → 401.
    let jwt_svc = bcs_jwt::JwtService::new(TEST_JWT_SECRET);
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs();
    let claims = bcs_jwt::Claims {
        sub: "nonexistent".to_string(),
        src: "google".to_string(),
        iat: now,
        exp: now + 1800,
        name: None,
    };
    let jwt = jwt_svc.sign(&claims).expect("sign jwt");

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/user"))
        .header("cookie", format!("bcs_session={jwt}"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/user");
    assert_eq!(
        resp.status(),
        401,
        "unbound cookie with no mock identity must not authenticate"
    );

    handle.abort();
}

#[tokio::test]
async fn native_browser_responses_match_exported_traces_including_early_rejections() {
    use opentelemetry::trace::TracerProvider;
    use opentelemetry_sdk::trace::{InMemorySpanExporterBuilder, Sampler, SdkTracerProvider};

    // An embedding host can supply only its tracer, without initializing global propagation.
    let tmp = tempfile::tempdir().unwrap();
    let config = config_with_auth(&tmp.path().to_owned(), json!({
        "chain": ["local"], "mock_user_id": "001", "allow_mock_headers": false,
    }));
    let exporter = InMemorySpanExporterBuilder::new().build();
    let provider = SdkTracerProvider::builder()
        .with_sampler(Sampler::ParentBased(Box::new(Sampler::AlwaysOn)))
        .with_simple_exporter(exporter.clone()).build();
    let (addr, handle) = BcsServer::new_allowing_private_outbound_for_tests(config)
        .with_v1_tracer(provider.tracer("browser-test"))
        .run_on_random_port().await.unwrap();
    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    for (status, header) in [
        (200, None), (401, Some(("authorization", "Bearer rejected"))),
        (403, Some(("sec-fetch-site", "cross-site"))),
    ] {
        let mut request = client.get(format!("http://{addr}/collaboration/user/me"));
        if let Some((name, value)) = header {
            request = request.header(name, value);
        } else {
            request = request.header("traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01");
        }
        let response = request.send().await.unwrap();
        assert_eq!(response.status(), status);
        assert_eq!(response.headers()["cache-control"], "no-store");
        let request_id = response.headers()["x-request-id"].to_str().unwrap().to_owned();
        let body: Value = response.json().await.unwrap();
        assert_eq!(body["request_id"], request_id);
        let spans = exporter.get_finished_spans().unwrap();
        let span = spans.last().unwrap();
        if status == 200 {
            assert_eq!(body["traceId"], "4bf92f3577b34da6a3ce929d0e0e4736");
            assert_eq!(span.parent_span_id.to_string(), "00f067aa0ba902b7");
        }
        assert_eq!(span.name, "GET /collaboration/user/me");
        assert_eq!(body["traceId"], span.span_context.trace_id().to_string());
    }
    let response = client.get(format!("http://{addr}/collaboration/user/me"))
        .header("traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-00")
        .send().await.unwrap();
    assert_eq!(response.status(), 200);
    assert!(response.json::<Value>().await.unwrap().get("traceId").is_none());
    assert_eq!(exporter.get_finished_spans().unwrap().len(), 3);
    handle.abort();
}

#[tokio::test]
async fn v1_spans_use_a_single_scheme_from_a_trusted_socket_peer() {
    use opentelemetry::{KeyValue, trace::TracerProvider};
    use opentelemetry_sdk::trace::{InMemorySpanExporterBuilder, Sampler, SdkTracerProvider};

    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    // An IPv4 client reaching an IPv6 loopback listener appears as an IPv4-mapped peer.
    for (bind, trusted_ip, expected_scheme) in [
        ("127.0.0.1", None, "http"),
        ("127.0.0.1", Some("127.0.0.1"), "https"),
        ("[::ffff:127.0.0.1]", Some("127.0.0.1"), "https"),
        ("127.0.0.1", Some("::ffff:127.0.0.1"), "https"),
        ("[::ffff:127.0.0.1]", Some("127.0.0.2"), "http"),
    ] {
        let tmp = tempfile::tempdir().unwrap();
        let mut config = config_with_auth(&tmp.path().to_owned(), json!({"chain": ["local"]}));
        config.bind = bind.to_owned();
        if let Some(ip) = trusted_ip {
            config.telemetry = toml::from_str(&format!(r#"trusted_proxy_ips = ["{ip}"]"#)).unwrap();
        }
        let exporter = InMemorySpanExporterBuilder::new().build();
        let provider = SdkTracerProvider::builder()
            .with_sampler(Sampler::AlwaysOn)
            .with_simple_exporter(exporter.clone()).build();
        let (addr, handle) = BcsServer::new_allowing_private_outbound_for_tests(config)
            .with_v1_tracer(provider.tracer("proxy-test"))
            .run_on_random_port().await.unwrap();
        let url = format!("http://127.0.0.1:{}/openapi/v1/collaboration/me", addr.port());
        for (headers, expected) in [
            (&[][..], "http"),
            (&["https"][..], expected_scheme),
            (&["ftp"][..], "http"),
            (&["https, http"][..], "http"),
            (&["https", "http"][..], "http"),
        ] {
            let mut request = client.get(&url);
            for value in headers {
                request = request.header("x-forwarded-proto", *value);
            }
            let response = request.send().await.unwrap();
            assert_eq!(response.status(), 401);
            let spans = exporter.get_finished_spans().unwrap();
            assert_eq!(spans.len(), 1);
            assert!(spans[0].attributes.contains(&KeyValue::new("url.scheme", expected)),
                "expected the server span to record scheme {expected}");
            exporter.reset();
        }
        handle.abort();
    }
}
