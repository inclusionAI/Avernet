//! Legacy `/auth/*` login-family routes (V1 API auth plan, Task 5).
//!
//! These instances keep the legacy `[auth.oauth]` configuration and mount a
//! legal gateway-only `[api.auth]` chain so server startup is explicit. Only
//! the legacy routes are asserted here; the V1 login family's own behavior is
//! covered by `explicit_origins.rs` and the parent module.
use super::*;

/// When `[auth.oauth.google]` is configured, `GET /auth/url` returns the
/// google provider's login URL built from the configured client_id/base_url,
/// plus the browser-bound challenge cookie required by the callback.
#[tokio::test]
async fn auth_url_returns_google_login_url_when_configured() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_oauth(
        &tmp.path().to_path_buf(),
        json!({
            "jwt_secret": TEST_JWT_SECRET,
            "base_url": "https://bcs.example.com",
            "providers": {
                "google": {
                    "client_id": "test-client-id.apps.googleusercontent.com",
                    "client_secret": "test-client-secret",
                }
            }
        }),
    );
    let (addr, handle) = start(config).await;

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/url"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/url");
    assert_eq!(resp.status(), 200, "/auth/url should be mounted");

    let challenge = challenge_cookie_from(&resp).expect("legacy entry also issues the challenge");
    assert!(challenge.starts_with("__Host-bcs_oauth_login="), "https base_url: {challenge}");
    assert!(challenge.contains("Max-Age=300"));

    let body: Value = resp.json().await.expect("json body");
    let providers = body["providers"].as_array().expect("providers array");
    assert_eq!(providers.len(), 1, "exactly one provider configured");
    assert_eq!(providers[0]["name"], "google");
    let url = providers[0]["url"].as_str().expect("provider url");
    assert!(
        url.starts_with("https://accounts.google.com/o/oauth2/v2/auth"),
        "google auth endpoint, got: {url}"
    );
    assert!(
        url.contains("client_id=test-client-id.apps.googleusercontent.com"),
        "carries configured client_id, got: {url}"
    );
    assert!(
        url.contains("redirect_uri=https%3A%2F%2Fbcs.example.com%2Fauth%2Fcallback%2Fgoogle"),
        "redirect_uri built from base_url, got: {url}"
    );

    handle.abort();
}

/// A plain-HTTP (local development) base URL must use the separate
/// non-`__Host` challenge cookie name — production never downgrades.
#[tokio::test]
async fn local_http_base_url_uses_the_non_host_challenge_name() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_oauth(
        &tmp.path().to_path_buf(),
        json!({
            "jwt_secret": TEST_JWT_SECRET,
            "base_url": "http://127.0.0.1:21000",
            "cookie_secure": false,
            "providers": {
                "github": {
                    "client_id": "gh-client-id",
                    "client_secret": "gh-secret",
                }
            }
        }),
    );
    let (addr, handle) = start(config).await;

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/url"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/url");
    assert_eq!(resp.status(), 200);
    let challenge = challenge_cookie_from(&resp).expect("challenge set-cookie");
    assert!(
        challenge.starts_with("bcs_oauth_login="),
        "local HTTP uses the separate name: {challenge}"
    );
    assert!(!challenge.contains("__Host-"));
    assert!(!challenge.contains("Secure"));

    handle.abort();
}

/// When OAuth is not configured, `/auth/url` is not mounted → 404.
#[tokio::test]
async fn auth_url_not_mounted_when_oauth_absent() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_oauth(&tmp.path().to_path_buf(), Value::Null);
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
        "/auth/url must be absent when OAuth is not configured"
    );

    handle.abort();
}

/// An empty `jwt_secret` is a misconfiguration: OAuth routes must NOT mount,
/// so an attacker cannot get sessions signed with a guessable/empty key.
#[tokio::test]
async fn auth_url_not_mounted_when_jwt_secret_empty() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_oauth(
        &tmp.path().to_path_buf(),
        json!({
            "jwt_secret": "",
            "base_url": "https://bcs.example.com",
            "providers": {
                "google": {
                    "client_id": "id.apps.googleusercontent.com",
                    "client_secret": "secret",
                }
            }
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
        "empty jwt_secret must keep /auth/* unmounted"
    );

    handle.abort();
}

/// A `base_url` that is not an http(s) URL cannot build valid redirect URIs;
/// OAuth routes must NOT mount rather than emit broken redirects.
#[tokio::test]
async fn auth_url_not_mounted_when_base_url_invalid() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_oauth(
        &tmp.path().to_path_buf(),
        json!({
            "jwt_secret": TEST_JWT_SECRET,
            "base_url": "bcs.example.com",
            "providers": {
                "google": {
                    "client_id": "id.apps.googleusercontent.com",
                    "client_secret": "secret",
                }
            }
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
        "non-http(s) base_url must keep /auth/* unmounted"
    );

    handle.abort();
}

/// Provider `kind` defaults to the instance (map) name, so the common 1:1 case
/// needs no explicit `kind`. A `github`-named instance with no `kind` builds the
/// GitHub provider.
#[tokio::test]
async fn provider_kind_defaults_to_instance_name() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_oauth(
        &tmp.path().to_path_buf(),
        json!({
            "jwt_secret": TEST_JWT_SECRET,
            "base_url": "https://bcs.example.com",
            "providers": {
                "github": {
                    "client_id": "gh-client-id",
                    "client_secret": "gh-secret",
                }
            }
        }),
    );
    let (addr, handle) = start(config).await;

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/url"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/url");
    assert_eq!(resp.status(), 200, "/auth/url should be mounted");

    let body: Value = resp.json().await.expect("json body");
    let providers = body["providers"].as_array().expect("providers array");
    assert_eq!(providers.len(), 1);
    assert_eq!(providers[0]["name"], "github");
    let url = providers[0]["url"].as_str().expect("provider url");
    assert!(
        url.starts_with("https://github.com/login/oauth/authorize"),
        "github auth endpoint, got: {url}"
    );

    handle.abort();
}

/// Multiple instances of the same `kind` register under distinct names — the
/// capability the old named-field schema could not express.
#[tokio::test]
async fn multiple_instances_of_same_kind() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_oauth(
        &tmp.path().to_path_buf(),
        json!({
            "jwt_secret": TEST_JWT_SECRET,
            "base_url": "https://bcs.example.com",
            "providers": {
                "github-internal": {
                    "kind": "github",
                    "client_id": "internal-id",
                    "client_secret": "internal-secret",
                },
                "github-partner": {
                    "kind": "github",
                    "client_id": "partner-id",
                    "client_secret": "partner-secret",
                }
            }
        }),
    );
    let (addr, handle) = start(config).await;

    let resp = reqwest::Client::new()
        .get(format!("http://{addr}/auth/url"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/url");
    assert_eq!(resp.status(), 200);

    let body: Value = resp.json().await.expect("json body");
    let providers = body["providers"].as_array().expect("providers array");
    assert_eq!(providers.len(), 2, "both instances registered");
    // /auth/url sorts by name.
    assert_eq!(providers[0]["name"], "github-internal");
    assert_eq!(providers[1]["name"], "github-partner");
    // Each carries its own client_id.
    assert!(providers[0]["url"].as_str().unwrap().contains("internal-id"));
    assert!(providers[1]["url"].as_str().unwrap().contains("partner-id"));

    handle.abort();
}
