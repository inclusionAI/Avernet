//! Test-only loopback HTTP/JSON-RPC A2A peer for E2E companion binaries.
//! Compiled only under E2E/test features; never linked into production `bcs`.
#![allow(dead_code)]

use std::sync::Arc;
use std::time::Duration;

use a2a_e2e_sdk as a2a;
use async_trait::async_trait;
use bcs_a2a_binding_api::{
    Client, Events,
    delivery::{ADDRESS_REJECTED, HttpCallTarget, HttpDeliveryPeer, not_sent},
};
use bcs_a2a_client_support::HttpCallHeaders;
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::ServiceResult;
use bcs_service_api::types::a2a_bot::A2aBinding;
use futures::{StreamExt, stream};
use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::{Value, json};

pub struct LoopbackHttpPeer(pub OutboundUrlGuard);

impl LoopbackHttpPeer {
    async fn client_and_headers(
        &self,
        target: &HttpCallTarget,
    ) -> Result<(reqwest_e2e::Client, reqwest_e2e::header::HeaderMap), a2a::A2AError> {
        let url = &target.interface.url;
        if !bcs_service_api::types::a2a_bot::http_interface_address_allowed(url) {
            return Err(a2a::A2AError::internal(ADDRESS_REJECTED));
        }
        let checked = self
            .0
            .resolve_request_http_url(url)
            .await
            .map_err(|_| a2a::A2AError::internal(ADDRESS_REJECTED))?;
        let parsed = url::Url::parse(url).map_err(|_| not_sent())?;
        // Preserve sensitive flags from the actual request, including the per-call identity.
        let mut headers = target.request_headers(&parsed)?;
        headers.insert(
            reqwest_e2e::header::HeaderName::from_static("a2a-version"),
            reqwest_e2e::header::HeaderValue::from_static("1.0"),
        );
        let mut builder = reqwest_e2e::Client::builder()
            .no_proxy()
            .redirect(reqwest_e2e::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(5));
        if let Some((host, addrs)) = checked.dns_override() {
            builder = builder.resolve_to_addrs(host, addrs);
        }
        let client = builder.build().map_err(|_| not_sent())?;
        Ok((client, headers))
    }
}

fn map_send_err(error: reqwest_e2e::Error) -> a2a::A2AError {
    if error.is_connect() {
        not_sent()
    } else {
        a2a::A2AError::internal("A2A transport error")
    }
}

fn encode_segment(id: &str) -> String {
    id.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                (b as char).to_string()
            }
            _ => format!("%{b:02X}"),
        })
        .collect()
}

fn rest_url(base: &str, tenant: Option<&str>, suffix: &str) -> String {
    let base = base.trim_end_matches('/');
    match tenant.filter(|t| !t.is_empty()) {
        Some(t) => format!("{base}/{}{suffix}", encode_segment(t)),
        None => format!("{base}{suffix}"),
    }
}

async fn decode_rest_json<R: DeserializeOwned>(
    response: reqwest_e2e::Response,
) -> Result<R, a2a::A2AError> {
    let status = response.status();
    let bytes = response
        .bytes()
        .await
        .map_err(|_| a2a::A2AError::internal("A2A error response incomplete"))?;
    if !status.is_success() {
        return Err(a2a::A2AError::internal(format!("A2A HTTP {}", status.as_u16())));
    }
    serde_json::from_slice(&bytes)
        .map_err(|_| a2a::A2AError::new(a2a::error_code::INVALID_AGENT_RESPONSE, "invalid JSON"))
}

fn decode_rpc_value<R: DeserializeOwned>(body: Value) -> Result<R, a2a::A2AError> {
    if let Some(error) = body.get("error") {
        let code = error
            .get("code")
            .and_then(Value::as_i64)
            .and_then(|c| i32::try_from(c).ok())
            .unwrap_or(a2a::error_code::INTERNAL_ERROR);
        return Err(a2a::A2AError::new(code, "A2A JSON-RPC failure"));
    }
    let result = body
        .get("result")
        .cloned()
        .ok_or_else(|| a2a::A2AError::new(a2a::error_code::INVALID_AGENT_RESPONSE, "missing result"))?;
    serde_json::from_value(result)
        .map_err(|_| a2a::A2AError::new(a2a::error_code::INVALID_AGENT_RESPONSE, "invalid result"))
}

async fn rpc_unary<T: Serialize, R: DeserializeOwned>(
    client: &reqwest_e2e::Client,
    headers: reqwest_e2e::header::HeaderMap,
    url: &str,
    method: &str,
    params: &T,
) -> Result<R, a2a::A2AError> {
    let body = json!({
        "jsonrpc": "2.0",
        "id": uuid::Uuid::new_v4().to_string(),
        "method": method,
        "params": params,
    });
    let response = client
        .post(url)
        .headers(headers)
        .json(&body)
        .send()
        .await
        .map_err(map_send_err)?;
    let status = response.status();
    let bytes = response
        .bytes()
        .await
        .map_err(|_| a2a::A2AError::internal("RPC error response incomplete"))?;
    if let Ok(value) = serde_json::from_slice::<Value>(&bytes) {
        if value.get("error").is_some() || status.is_success() {
            return decode_rpc_value(value);
        }
    }
    Err(a2a::A2AError::new(
        a2a::error_code::INVALID_AGENT_RESPONSE,
        format!("A2A HTTP {}", status.as_u16()),
    ))
}

fn sse_events(response: reqwest_e2e::Response, unwrap_rpc: bool) -> Result<Events, a2a::A2AError> {
    let status = response.status();
    if !status.is_success() {
        return Err(a2a::A2AError::internal(format!("A2A HTTP {}", status.as_u16())));
    }
    let chunks = response.bytes_stream().boxed();
    Ok(stream::try_unfold(
        (chunks, Vec::<u8>::new()),
        move |(mut chunks, mut buffer)| async move {
            loop {
                if let Some((pos, sep_len)) = find_sse_boundary(&buffer) {
                    let frame: Vec<u8> = buffer.drain(..pos + sep_len).collect();
                    let text = std::str::from_utf8(&frame)
                        .map_err(|_| a2a::A2AError::new(a2a::error_code::PARSE_ERROR, "invalid UTF-8"))?;
                    let data = text
                        .lines()
                        .filter_map(|line| {
                            line.strip_prefix("data:")
                                .map(|rest| rest.strip_prefix(' ').unwrap_or(rest))
                        })
                        .collect::<Vec<_>>()
                        .join("\n");
                    if data.trim().is_empty() {
                        continue;
                    }
                    let event: a2a::StreamResponse = if unwrap_rpc {
                        let envelope: Value = serde_json::from_str(&data)
                            .map_err(|_| a2a::A2AError::new(a2a::error_code::PARSE_ERROR, "invalid JSON"))?;
                        decode_rpc_value(envelope)?
                    } else {
                        serde_json::from_str(&data)
                            .map_err(|_| a2a::A2AError::new(a2a::error_code::PARSE_ERROR, "invalid JSON"))?
                    };
                    return Ok(Some((event, (chunks, buffer))));
                }
                match chunks.next().await {
                    Some(Ok(bytes)) => buffer.extend_from_slice(&bytes),
                    Some(Err(_)) => {
                        return Err(a2a::A2AError::internal("A2A subscription interrupted"));
                    }
                    None if buffer.iter().all(u8::is_ascii_whitespace) => return Ok(None),
                    None => {
                        return Err(a2a::A2AError::internal("A2A subscription ended mid-event"));
                    }
                }
            }
        },
    )
    .boxed())
}

fn find_sse_boundary(buf: &[u8]) -> Option<(usize, usize)> {
    for i in 0..buf.len() {
        if i + 1 < buf.len() && buf[i] == b'\n' && buf[i + 1] == b'\n' {
            return Some((i, 2));
        }
        if i + 3 < buf.len() && &buf[i..i + 4] == b"\r\n\r\n" {
            return Some((i, 4));
        }
    }
    None
}

#[async_trait]
impl HttpDeliveryPeer for LoopbackHttpPeer {
    fn validate_target(&self, target: &HttpCallTarget) -> ServiceResult<()> {
        target.validate_headers()
    }

    async fn send_message(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SendMessageRequest,
    ) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        let (client, headers) = self.client_and_headers(target).await?;
        let mut req = request.clone();
        if let Some(tenant) = &target.interface.tenant {
            req.tenant = Some(tenant.clone());
        }
        match target.interface.binding {
            A2aBinding::JsonRpc => {
                rpc_unary(&client, headers, &target.interface.url, "SendMessage", &req).await
            }
            A2aBinding::HttpJson => {
                let url = rest_url(&target.interface.url, target.interface.tenant.as_deref(), "/message:send");
                let resp = client.post(url).headers(headers).json(&req).send().await.map_err(map_send_err)?;
                decode_rest_json(resp).await
            }
            _ => Err(a2a::A2AError::invalid_params("expected HTTP target")),
        }
    }

    async fn send_streaming_message(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SendMessageRequest,
    ) -> Result<Events, a2a::A2AError> {
        let (client, headers) = self.client_and_headers(target).await?;
        let mut req = request.clone();
        if let Some(tenant) = &target.interface.tenant {
            req.tenant = Some(tenant.clone());
        }
        match target.interface.binding {
            A2aBinding::JsonRpc => {
                let body = json!({
                    "jsonrpc": "2.0",
                    "id": uuid::Uuid::new_v4().to_string(),
                    "method": "SendStreamingMessage",
                    "params": req,
                });
                let resp = client.post(&target.interface.url).headers(headers).json(&body).send().await.map_err(map_send_err)?;
                sse_events(resp, true)
            }
            A2aBinding::HttpJson => {
                let url = rest_url(&target.interface.url, target.interface.tenant.as_deref(), "/message:stream");
                let resp = client.post(url).headers(headers).json(&req).send().await.map_err(map_send_err)?;
                sse_events(resp, false)
            }
            _ => Err(a2a::A2AError::invalid_params("expected HTTP target")),
        }
    }

    async fn get_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::GetTaskRequest,
    ) -> Result<a2a::Task, a2a::A2AError> {
        let (client, headers) = self.client_and_headers(target).await?;
        let mut req = request.clone();
        if let Some(tenant) = &target.interface.tenant {
            req.tenant = Some(tenant.clone());
        }
        match target.interface.binding {
            A2aBinding::JsonRpc => {
                rpc_unary(&client, headers, &target.interface.url, "GetTask", &req).await
            }
            A2aBinding::HttpJson => {
                let suffix = format!("/tasks/{}", encode_segment(&req.id));
                let url = rest_url(&target.interface.url, target.interface.tenant.as_deref(), &suffix);
                let resp = client.get(url).headers(headers).send().await.map_err(map_send_err)?;
                decode_rest_json(resp).await
            }
            _ => Err(a2a::A2AError::invalid_params("expected HTTP target")),
        }
    }

    async fn cancel_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::CancelTaskRequest,
    ) -> Result<a2a::Task, a2a::A2AError> {
        let (client, headers) = self.client_and_headers(target).await?;
        let mut req = request.clone();
        if let Some(tenant) = &target.interface.tenant {
            req.tenant = Some(tenant.clone());
        }
        match target.interface.binding {
            A2aBinding::JsonRpc => {
                rpc_unary(&client, headers, &target.interface.url, "CancelTask", &req).await
            }
            A2aBinding::HttpJson => {
                let suffix = format!("/tasks/{}:cancel", encode_segment(&req.id));
                let url = rest_url(&target.interface.url, target.interface.tenant.as_deref(), &suffix);
                let resp = client.post(url).headers(headers).json(&req).send().await.map_err(map_send_err)?;
                decode_rest_json(resp).await
            }
            _ => Err(a2a::A2AError::invalid_params("expected HTTP target")),
        }
    }

    async fn subscribe_to_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SubscribeToTaskRequest,
    ) -> Result<Events, a2a::A2AError> {
        let (client, headers) = self.client_and_headers(target).await?;
        let mut req = request.clone();
        if let Some(tenant) = &target.interface.tenant {
            req.tenant = Some(tenant.clone());
        }
        match target.interface.binding {
            A2aBinding::JsonRpc => {
                let body = json!({
                    "jsonrpc": "2.0",
                    "id": uuid::Uuid::new_v4().to_string(),
                    "method": "SubscribeToTask",
                    "params": req,
                });
                let resp = client.post(&target.interface.url).headers(headers).json(&body).send().await.map_err(map_send_err)?;
                sse_events(resp, true)
            }
            A2aBinding::HttpJson => {
                let suffix = format!("/tasks/{}:subscribe", encode_segment(&req.id));
                let url = rest_url(&target.interface.url, target.interface.tenant.as_deref(), &suffix);
                let resp = client.post(url).headers(headers).send().await.map_err(map_send_err)?;
                sse_events(resp, false)
            }
            _ => Err(a2a::A2AError::invalid_params("expected HTTP target")),
        }
    }
}

/// Minimal REST binding client used only by `bcs-caller-e2e`'s `LOCAL_EXAMPLE` custom binding.
pub struct LoopbackRestClient {
    http: reqwest_e2e::Client,
    base_url: String,
    tenant: Option<String>,
}

impl LoopbackRestClient {
    pub fn new(http: reqwest_e2e::Client, base_url: String, tenant: Option<String>) -> Arc<dyn Client> {
        Arc::new(Self { http, base_url, tenant })
    }
}

#[async_trait]
impl Client for LoopbackRestClient {
    async fn send_message(&self, r: &a2a::SendMessageRequest) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        let url = rest_url(&self.base_url, self.tenant.as_deref(), "/message:send");
        let resp = self.http.post(url).header("a2a-version", "1.0").json(r).send().await.map_err(map_send_err)?;
        decode_rest_json(resp).await
    }
    async fn send_streaming_message(&self, r: &a2a::SendMessageRequest) -> Result<Events, a2a::A2AError> {
        let url = rest_url(&self.base_url, self.tenant.as_deref(), "/message:stream");
        let resp = self.http.post(url).header("a2a-version", "1.0").json(r).send().await.map_err(map_send_err)?;
        sse_events(resp, false)
    }
    async fn get_task(&self, r: &a2a::GetTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        let suffix = format!("/tasks/{}", encode_segment(&r.id));
        let url = rest_url(&self.base_url, self.tenant.as_deref(), &suffix);
        let resp = self.http.get(url).header("a2a-version", "1.0").send().await.map_err(map_send_err)?;
        decode_rest_json(resp).await
    }
    async fn cancel_task(&self, r: &a2a::CancelTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        let suffix = format!("/tasks/{}:cancel", encode_segment(&r.id));
        let url = rest_url(&self.base_url, self.tenant.as_deref(), &suffix);
        let resp = self.http.post(url).header("a2a-version", "1.0").json(r).send().await.map_err(map_send_err)?;
        decode_rest_json(resp).await
    }
    async fn subscribe_to_task(&self, r: &a2a::SubscribeToTaskRequest) -> Result<Events, a2a::A2AError> {
        let suffix = format!("/tasks/{}:subscribe", encode_segment(&r.id));
        let url = rest_url(&self.base_url, self.tenant.as_deref(), &suffix);
        let resp = self.http.post(url).header("a2a-version", "1.0").send().await.map_err(map_send_err)?;
        sse_events(resp, false)
    }
}
