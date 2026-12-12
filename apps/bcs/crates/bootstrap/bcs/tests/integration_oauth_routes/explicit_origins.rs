//! Explicit-cutover route coverage: a legal gateway-only `[api.auth]` chain
//! does NOT enable OAuth login, so the V1 login family fails closed while the
//! legacy `/auth/*` family keeps its own configuration (V1 API auth plan,
//! Task 5.2).
use super::*;

/// Gateway-only means "the V1 surface is configured, but no OAuth source is":
/// the login family answers `auth_not_configured` instead of 404 from an
/// unmounted router. Legacy `/auth/*` stays absent because its own `[auth]`
/// has no OAuth provider.
#[tokio::test]
async fn gateway_only_answers_the_v1_login_family_with_auth_not_configured() {
    let tmp = tempfile::TempDir::new().expect("temp dir");
    let config = config_with_oauth(&tmp.path().to_path_buf(), Value::Null);
    let (addr, handle) = start(config).await;
    let client = reqwest::Client::new();

    for (method, path) in [
        ("GET", "/openapi/v1/auth/url"),
        ("GET", "/openapi/v1/auth/callback/google?code=x&state=x"),
        ("POST", "/openapi/v1/auth/refresh"),
        ("POST", "/openapi/v1/auth/logout"),
    ] {
        let request = match method {
            "GET" => client.get(format!("http://{addr}{path}")),
            _ => client.post(format!("http://{addr}{path}")),
        };
        let response = request
            .timeout(Duration::from_secs(5))
            .send()
            .await
            .unwrap_or_else(|error| panic!("{method} {path}: {error}"));
        assert_eq!(response.status(), 404, "{method} {path}");
        let body: Value = response.json().await.expect("v1 error envelope");
        assert_eq!(body["code"], 40_400, "{method} {path}");
        assert_eq!(
            body["data"]["error_code"], "auth_not_configured",
            "{method} {path}"
        );
    }

    // The legacy family was never configured here, so it is not mounted.
    let legacy = client
        .get(format!("http://{addr}/auth/url"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/url");
    assert_eq!(legacy.status(), 404);

    handle.abort();
}

/// A legacy-configured instance keeps `/auth/url` served even though its V1
/// chain is gateway-only. This is the "V1 closed does not mean legacy closed"
/// counterpart to the matrix above.
#[tokio::test]
async fn gateway_only_v1_does_not_close_a_legacy_login_instance() {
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
    assert!(config.api.auth.is_some(), "V1 chain is explicitly configured");
    let (addr, handle) = start(config).await;
    let client = reqwest::Client::new();

    let legacy = client
        .get(format!("http://{addr}/auth/url"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /auth/url");
    assert_eq!(legacy.status(), 200, "legacy login stays configured");

    let v1 = client
        .get(format!("http://{addr}/openapi/v1/auth/url"))
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .expect("request /openapi/v1/auth/url");
    assert_eq!(v1.status(), 404, "gateway-only V1 has no login facade");
    let body: Value = v1.json().await.expect("v1 error envelope");
    assert_eq!(body["data"]["error_code"], "auth_not_configured");

    handle.abort();
}
