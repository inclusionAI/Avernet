//! HTTP client for bcsfuse API.

use bcs_network_tracing::{ClientWithDefaults, RequestBuilderExt};
use std::time::Duration;

use crate::FuseClientError;
use crate::types::*;
use bcs_config_api::BcsFuseConfig;
use reqwest::header::{AUTHORIZATION, HeaderMap, HeaderValue};

/// HTTP client for bcsfuse service.
///
/// Uses two `reqwest::Client` instances with different timeouts:
/// - `fusion_client`: longer timeout for LLM-backed fusion calls
/// - `sync_client`: shorter timeout for worker CRUD operations
pub struct FuseClient {
    pub(crate) base_url: String,
    /// Longer timeout for LLM-backed fusion (default: 120s).
    fusion_client: ClientWithDefaults<reqwest::Client>,
    /// Shorter timeout for sync/offline CRUD (default: 10s).
    pub(crate) sync_client: ClientWithDefaults<reqwest::Client>,
}

impl std::fmt::Debug for FuseClient {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("FuseClient")
            .field("base_url", &self.base_url)
            .finish()
    }
}

impl FuseClient {
    /// Create a new FuseClient from config.
    pub fn new(config: &BcsFuseConfig) -> Result<Self, FuseClientError> {
        config
            .validate()
            .map_err(FuseClientError::InvalidConfig)?;
        let mut headers = HeaderMap::new();
        if let Some(token) = config.auth_token() {
            let mut value = HeaderValue::from_str(&format!("Bearer {token}"))
                .map_err(|_| FuseClientError::InvalidAuthToken)?;
            value.set_sensitive(true);
            headers.insert(AUTHORIZATION, value);
        }
        let fusion_client = reqwest::Client::builder()
            .timeout(Duration::from_millis(config.fusion_timeout_ms))
            .build()
            .map_err(FuseClientError::HttpClient)?;
        let sync_client = reqwest::Client::builder()
            .timeout(Duration::from_millis(config.sync_timeout_ms))
            .build()
            .map_err(FuseClientError::HttpClient)?;

        Ok(Self {
            base_url: config.url.clone(),
            fusion_client: ClientWithDefaults::new(fusion_client, headers.clone()),
            sync_client: ClientWithDefaults::new(sync_client, headers),
        })
    }

    fn worker_not_found_response(status: reqwest::StatusCode, body: &str) -> bool {
        if status != reqwest::StatusCode::NOT_FOUND {
            return false;
        }
        serde_json::from_str::<serde_json::Value>(body)
            .ok()
            .is_some_and(|value| {
                value
                    .pointer("/detail/code")
                    .or_else(|| value.pointer("/code"))
                    .or_else(|| value.pointer("/error_code"))
                    .and_then(serde_json::Value::as_str)
                    .is_some_and(|code| {
                        code == "WORKER_NOT_FOUND"
                            || code == "BCSFUSE-DOM-WORKER-NOT-FOUND"
                    })
            })
    }

    async fn require_worker_operation_success(
        response: reqwest::Response,
        worker_id: &str,
    ) -> Result<(), FuseClientError> {
        let status = response.status();
        let body = response.text().await?;
        if Self::worker_not_found_response(status, &body) {
            return Err(FuseClientError::WorkerNotFound(worker_id.to_string()));
        }
        if !status.is_success() {
            return Err(FuseClientError::HttpError(format!(
                "HTTP status {status}; body: {body}"
            )));
        }
        Ok(())
    }

    /// Create a client for tests and conformance checks without external IO.
    pub fn for_test_with_url(url: impl Into<String>) -> Result<Self, FuseClientError> {
        let config = BcsFuseConfig {
            url: url.into(),
            ..BcsFuseConfig::default()
        };
        Self::new(&config)
    }

    /// Atomic sync: create/update worker + set online + upsert profile.
    ///
    /// Calls `POST /v1/workers/{id}/sync` — the atomic endpoint in bcsfuse.
    /// Returns `SyncWorkerResponse` with `profile_activated` status.
    pub async fn sync_worker(
        &self,
        worker_id: &str,
        request: SyncWorkerRequest,
    ) -> Result<SyncWorkerResponse, FuseClientError> {
        bcs_observability::observe_result("fuse.sync_worker", async {
        let url = format!("{}/v1/workers/{}/sync", self.base_url, worker_id);

        let response = self
            .sync_client
            .request(|http| http.post(&url).json(&request))
            .send_traced()
            .await?
            .error_for_status()?
            .json::<SyncWorkerResponse>()
            .await?;

        Ok(response)
            }).await
    }

    /// Set worker offline (best-effort, fire-and-forget).
    pub async fn set_worker_offline(&self, worker_id: &str) -> Result<(), FuseClientError> {
        bcs_observability::observe_result("fuse.set_worker_offline", async {
        let url = format!("{}/v1/workers/{}/offline", self.base_url, worker_id);

        self.sync_client
            .request(|http| http.put(&url))
            .send_traced()
            .await?
            .error_for_status()?;

        Ok(())
            }).await
    }

    /// Update only the catalog availability for an existing worker.
    pub async fn set_worker_availability(
        &self,
        worker_id: &str,
        availability: &str,
    ) -> Result<(), FuseClientError> {
        bcs_observability::observe_result("fuse.set_worker_availability", async {
            let url = format!(
                "{}/v1/workers/{}/availability",
                self.base_url, worker_id
            );
            let response = self
                .sync_client
                .request(|http| http.put(&url).json(&serde_json::json!({"availability": availability})))
                .send_traced()
                .await?;
            Self::require_worker_operation_success(response, worker_id).await
        })
        .await
    }

    /// Delete a worker. Missing workers are treated as an idempotent success.
    pub async fn delete_worker(&self, worker_id: &str) -> Result<(), FuseClientError> {
        bcs_observability::observe_result("fuse.delete_worker", async {
            let url = format!("{}/v1/workers/{}", self.base_url, worker_id);
            let response = self.sync_client.request(|http| http.delete(&url)).send_traced().await?;
            match Self::require_worker_operation_success(response, worker_id).await {
                Err(FuseClientError::WorkerNotFound(_)) => Ok(()),
                result => result,
            }
        })
        .await
    }

    /// Call the fusion API (uses longer timeout — LLM-backed).
    pub async fn fuse(
        &self,
        group_id: &str,
        request: FuseRequest,
    ) -> Result<FuseResponse, FuseClientError> {
        bcs_observability::observe_key_result("fuse.fuse", async {
        let url = format!("{}/api/v1/groups/{}/fuse", self.base_url, group_id);

        let resp = self
            .fusion_client
            .request(|http| http.post(&url).json(&request))
            .send_traced()
            .await?
            .error_for_status()?;

        let status = resp.status();
        let raw_body = resp.text().await?;
        let response = serde_json::from_str::<FuseResponse>(&raw_body)
            .map_err(|e| {
                tracing::warn!(
                    url = %url,
                    status = %status,
                    raw_body = %raw_body,
                    error = %e,
                    "fuse: failed to deserialize bcsfuse response"
                );
                FuseClientError::InvalidResponse(format!("{e}, body={raw_body}"))
            })?;

        Ok(response)
            }).await
    }

    /// Recommend/discover workers by question.
    pub async fn recommend_workers(
        &self,
        request: RecommendWorkersRequest,
    ) -> Result<(RecommendWorkersResponse, serde_json::Value), FuseClientError> {
        bcs_observability::observe_key_result("fuse.recommend_workers", async {
        let url = format!("{}/api/v1/recommend", self.base_url);

        tracing::info!(
            url = %url,
            request_body = %serde_json::to_string(&request).unwrap_or_default(),
            "recommend_workers: sending request"
        );

        let resp = self.sync_client.request(|http| http.post(&url).json(&request)).send_traced().await?;

        let status = resp.status();
        let raw_body = resp.text().await?;

        tracing::debug!(
            url = %url,
            status = %status,
            raw_body = %raw_body,
            "recommend_workers: received response"
        );

        if !status.is_success() {
            return Err(FuseClientError::HttpError(format!(
                "HTTP {} — {}",
                status, raw_body
            )));
        }

        let response: RecommendWorkersResponse = serde_json::from_str(&raw_body).map_err(|e| {
            FuseClientError::InvalidResponse(format!(
                "Failed to parse recommend response: {} — body: {}",
                e, raw_body
            ))
        })?;

        let raw_value: serde_json::Value =
            serde_json::from_str(&raw_body).unwrap_or(serde_json::Value::Null);

        Ok((response, raw_value))
            }).await
    }

    /// Batch query workers by IDs.
    ///
    /// Calls `POST /v1/workers/batch` — returns worker info including `profile_tag_list`.
    pub async fn batch_query_workers(
        &self,
        worker_ids: &[String],
    ) -> Result<BatchWorkersResponse, FuseClientError> {
        bcs_observability::observe_key_result("fuse.batch_query_workers", async {
        let url = format!("{}/v1/workers/batch", self.base_url);

        let request = BatchWorkersRequest {
            worker_ids: worker_ids.to_vec(),
        };

        let resp = self.sync_client.request(|http| http.post(&url).json(&request)).send_traced().await?;

        let status = resp.status();
        let raw_body = resp.text().await?;

        if !status.is_success() {
            return Err(FuseClientError::HttpError(format!(
                "HTTP {} — {}",
                status, raw_body
            )));
        }

        let response: BatchWorkersResponse = serde_json::from_str(&raw_body).map_err(|e| {
            FuseClientError::InvalidResponse(format!(
                "Failed to parse batch workers response: {} — body: {}",
                e, raw_body
            ))
        })?;

        Ok(response)
            }).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::sync::oneshot;

    async fn mock_server_capture_once(
        status: &str,
        response_body: &str,
    ) -> Result<(String, oneshot::Receiver<String>), Box<dyn std::error::Error>> {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
        let port = listener.local_addr()?.port();
        let status = status.to_string();
        let response_body = response_body.to_string();
        let (request_tx, request_rx) = oneshot::channel();

        tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.expect("accept request");
            use tokio::io::{AsyncReadExt, AsyncWriteExt};
            let mut buf = [0u8; 2048];
            let read = socket.read(&mut buf).await.expect("read request");
            let _ = request_tx.send(String::from_utf8_lossy(&buf[..read]).into_owned());
            let response = format!(
                "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{response_body}",
                response_body.len()
            );
            socket
                .write_all(response.as_bytes())
                .await
                .expect("write response");
        });

        Ok((format!("http://127.0.0.1:{port}"), request_rx))
    }

    /// Spawn a one-shot HTTP/1.1 server that accepts one request and returns
    /// the given body with HTTP 200. Returns the base URL of the mock server.
    async fn mock_server_once(response_body: String) -> Result<String, Box<dyn std::error::Error>> {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
        let port = listener.local_addr()?.port();

        tokio::spawn(async move {
            let (mut socket, _) = match listener.accept().await {
                Ok(conn) => conn,
                Err(e) => {
                    eprintln!("mock server accept failed: {e}");
                    return;
                }
            };
            let mut buf = [0u8; 2048];
            use tokio::io::{AsyncReadExt, AsyncWriteExt};
            if let Err(e) = socket.read(&mut buf).await {
                eprintln!("mock server read failed: {e}");
                return;
            }
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                response_body.len(),
                response_body
            );
            if let Err(e) = socket.write_all(response.as_bytes()).await {
                eprintln!("mock server write failed: {e}");
            }
            let _ = socket.shutdown().await;
        });

        Ok(format!("http://127.0.0.1:{}", port))
    }

    #[tokio::test]
    async fn fuse_deserializes_valid_response() -> Result<(), Box<dyn std::error::Error>> {
        let body = r#"{"group_id":"g1","fusion_mode":"agent","perspectives":[],"alignment_points":[],"conflicts":[],"key_insights":[],"critical_issues":[],"recommendations":[],"go_live_conditions":[]}"#;
        let url = mock_server_once(body.to_string()).await?;
        let client = FuseClient::for_test_with_url(url)?;

        let resp = client
            .fuse(
                "g1",
                FuseRequest {
                    question: "q".to_string(),
                    participants: vec![],
                    driver_bot_id: None,
                    fusion_mode: None,
                },
            )
            .await?;

        assert_eq!(resp.group_id, "g1");
        assert_eq!(resp.fusion_mode, "agent");
        Ok(())
    }

    #[tokio::test]
    async fn fuse_reports_deserialization_error_with_body() -> Result<(), Box<dyn std::error::Error>> {
        let url = mock_server_once("not-json".to_string()).await?;
        let client = FuseClient::for_test_with_url(url)?;

        let err = match client
            .fuse(
                "g1",
                FuseRequest {
                    question: "q".to_string(),
                    participants: vec![],
                    driver_bot_id: None,
                    fusion_mode: None,
                },
            )
            .await
        {
            Ok(_) => panic!("fuse should have failed"),
            Err(e) => e,
        };

        let msg = format!("{err}");
        assert!(msg.contains("not-json"), "error message should include raw body: {msg}");
        Ok(())
    }

    #[tokio::test]
    async fn set_worker_availability_uses_lightweight_endpoint()
    -> Result<(), Box<dyn std::error::Error>> {
        let (url, request_rx) = mock_server_capture_once("200 OK", "{}").await?;
        let mut config = BcsFuseConfig {
            url,
            ..BcsFuseConfig::default()
        };
        config.set_resolved_authorization("test-token".to_string());
        let client = FuseClient::new(&config)?;
        client
            .set_worker_availability("bot:owner", "protected")
            .await?;
        let request = request_rx.await?;
        assert!(request.starts_with("PUT /v1/workers/bot:owner/availability HTTP/1.1"));
        assert!(request.contains("authorization: Bearer test-token"));
        assert!(request.contains(r#"{"availability":"protected"}"#));
        Ok(())
    }

    #[tokio::test]
    async fn set_worker_availability_reports_missing_worker()
    -> Result<(), Box<dyn std::error::Error>> {
        let body = r#"{"detail":{"code":"WORKER_NOT_FOUND","message":"missing"}}"#;
        let (url, _) = mock_server_capture_once("404 Not Found", body).await?;
        let client = FuseClient::for_test_with_url(url)?;
        let error = client
            .set_worker_availability("missing", "public")
            .await
            .expect_err("missing worker must be distinguishable");
        assert!(
            matches!(error, FuseClientError::WorkerNotFound(worker_id) if worker_id == "missing")
        );
        Ok(())
    }

    #[tokio::test]
    async fn set_worker_availability_recognizes_internal_missing_worker_code()
    -> Result<(), Box<dyn std::error::Error>> {
        let body = r#"{"error_code":"BCSFUSE-DOM-WORKER-NOT-FOUND","message":"missing"}"#;
        let (url, _) = mock_server_capture_once("404 Not Found", body).await?;
        let client = FuseClient::for_test_with_url(url)?;
        let error = client
            .set_worker_availability("missing", "public")
            .await
            .expect_err("the internal missing-worker response must be distinguishable");
        assert!(
            matches!(error, FuseClientError::WorkerNotFound(worker_id) if worker_id == "missing")
        );
        Ok(())
    }

    #[tokio::test]
    async fn delete_worker_is_idempotent_for_missing_worker()
    -> Result<(), Box<dyn std::error::Error>> {
        let body = r#"{"detail":{"code":"WORKER_NOT_FOUND","message":"missing"}}"#;
        let (url, request_rx) = mock_server_capture_once("404 Not Found", body).await?;
        let client = FuseClient::for_test_with_url(url)?;
        client.delete_worker("bot:owner").await?;
        let request = request_rx.await?;
        assert!(request.starts_with("DELETE /v1/workers/bot:owner HTTP/1.1"));
        Ok(())
    }

    #[tokio::test]
    async fn delete_worker_rejects_an_unstructured_route_404()
    -> Result<(), Box<dyn std::error::Error>> {
        let (url, _) =
            mock_server_capture_once("404 Not Found", r#"{"detail":"Not Found"}"#).await?;
        let client = FuseClient::for_test_with_url(url)?;

        let error = client
            .delete_worker("bot:owner")
            .await
            .expect_err("a missing endpoint must not look like an idempotent delete");

        assert!(matches!(error, FuseClientError::HttpError(_)));
        Ok(())
    }
}
