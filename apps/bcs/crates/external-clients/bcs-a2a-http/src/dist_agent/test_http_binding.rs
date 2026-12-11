//! Test-only JSON-RPC HTTP binding exercising `HttpTarget` / `HttpCall`.
//! Gated behind the `test-http-binding` feature and never enabled in production builds.
use std::sync::{
    Arc,
    atomic::{AtomicU64, Ordering},
};
use std::time::Duration;

use a2a::{
    A2AError, CancelTaskRequest, GetTaskRequest, SendMessageRequest, SendMessageResponse,
    StreamResponse, SubscribeToTaskRequest, Task,
};
use async_trait::async_trait;
use bcs_a2a_binding_api::{Client, Events};
use bcs_service_api::types::a2a_bot::A2aBinding;
use futures::{StreamExt, stream};
use serde::{Serialize, de::DeserializeOwned};
use serde_json::{Value, json};

use super::http::{HttpCall, HttpOperation, HttpTarget, http_failure};

static REQUEST_ID: AtomicU64 = AtomicU64::new(1);
const TEST_HTTP_TIMEOUT: Duration = Duration::from_secs(15);

pub fn bind(target: HttpTarget) -> Result<Arc<dyn Client>, String> {
    if target.interface().binding != A2aBinding::JsonRpc {
        return Err("test_http_binding_supports_jsonrpc_only".into());
    }
    Ok(Arc::new(TestJsonRpcClient { target }))
}

struct TestJsonRpcClient {
    target: HttpTarget,
}

impl TestJsonRpcClient {
    fn envelope<T: Serialize>(&self, method: &str, params: &T) -> Result<(String, Value), A2AError> {
        let id = REQUEST_ID.fetch_add(1, Ordering::Relaxed).to_string();
        let mut params = serde_json::to_value(params)
            .map_err(|_| A2AError::invalid_params("invalid parameters"))?;
        if let Some(tenant) = &self.target.interface().tenant {
            params["tenant"] = json!(tenant);
        }
        Ok((
            id.clone(),
            json!({ "jsonrpc": "2.0", "id": id, "method": method, "params": params }),
        ))
    }

    fn build_request(&self, body: &Value) -> Result<reqwest::Request, A2AError> {
        reqwest::Client::new()
            .post(self.target.url().clone())
            .header("A2A-Version", "1.0")
            .json(body)
            .build()
            .map_err(|_| A2AError::internal("test request build failed"))
    }

    async fn unary<T: Serialize, R: DeserializeOwned>(
        &self,
        op: HttpOperation,
        method: &'static str,
        params: &T,
    ) -> Result<R, A2AError> {
        let call = self.target.begin(op);
        let result = tokio::time::timeout(TEST_HTTP_TIMEOUT, async {
            let (id, body) = self.envelope(method, params)?;
            let req = self.build_request(&body)?;
            let mut resp = call.execute(req).await?;
            let status = resp.status();
            let mut bytes = Vec::new();
            let resp_bytes = call.response_bytes();
            while let Some(chunk) = resp
                .chunk()
                .await
                .map_err(|_| A2AError::internal("A2A JSON-RPC response incomplete"))?
            {
                resp_bytes.fetch_add(chunk.len(), Ordering::Relaxed);
                bytes.extend_from_slice(&chunk);
            }
            let envelope: Value = serde_json::from_slice(&bytes)
                .map_err(|_| A2AError::invalid_agent_response())?;
            if envelope.get("jsonrpc").and_then(Value::as_str) != Some("2.0")
                || envelope.get("id").and_then(Value::as_str) != Some(id.as_str())
                || envelope.get("result").is_some() == envelope.get("error").is_some()
            {
                return Err(A2AError::invalid_agent_response());
            }
            if envelope.get("error").is_some() {
                return Err(http_failure(status.as_u16(), &bytes, Some(&id)));
            }
            if !status.is_success() {
                return Err(http_failure(status.as_u16(), &bytes, Some(&id)));
            }
            serde_json::from_value(envelope["result"].clone())
                .map_err(|_| A2AError::invalid_agent_response())
        })
        .await
        .map_err(|_| A2AError::internal("A2A JSON-RPC request timed out"))
        .and_then(|res| res);
        call.finish(result)
    }

    async fn stream<T: Serialize>(
        &self,
        op: HttpOperation,
        method: &'static str,
        params: &T,
    ) -> Result<Events, A2AError> {
        let call = Arc::new(self.target.begin(op));
        let opened = tokio::time::timeout(TEST_HTTP_TIMEOUT, async {
            let (id, body) = self.envelope(method, params)?;
            let req = self.build_request(&body)?;
            let mut resp = call.execute(req).await?;
            let status = resp.status();
            let is_sse = resp
                .headers()
                .get(reqwest::header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok())
                .is_some_and(|v| v.to_ascii_lowercase().starts_with("text/event-stream"));
            if !status.is_success() || !is_sse {
                let mut bytes = Vec::new();
                let resp_bytes = call.response_bytes();
                while let Some(chunk) = resp
                    .chunk()
                    .await
                    .map_err(|_| A2AError::internal("A2A stream error body incomplete"))?
                {
                    resp_bytes.fetch_add(chunk.len(), Ordering::Relaxed);
                    bytes.extend_from_slice(&chunk);
                }
                return Err(http_failure(status.as_u16(), &bytes, Some(&id)));
            }
            Ok((id, resp))
        })
        .await
        .map_err(|_| A2AError::internal("A2A JSON-RPC stream timed out"))
        .and_then(|res| res);
        let (id, resp) = match opened {
            Ok(pair) => pair,
            Err(error) => return call.finish(Err(error)),
        };

        let raw_events = sse_stream(resp, id, call.clone());
        Ok(call.stream(raw_events))
    }
}

fn decode_result<R: DeserializeOwned>(bytes: &[u8], id: &str) -> Result<R, A2AError> {
    let envelope: Value =
        serde_json::from_slice(bytes).map_err(|_| A2AError::invalid_agent_response())?;
    if envelope.get("jsonrpc").and_then(Value::as_str) != Some("2.0")
        || envelope.get("id").and_then(Value::as_str) != Some(id)
        || envelope.get("result").is_some() == envelope.get("error").is_some()
    {
        return Err(A2AError::invalid_agent_response());
    }
    if envelope.get("error").is_some() {
        return Err(http_failure(200, bytes, Some(id)));
    }
    serde_json::from_value(envelope["result"].clone())
        .map_err(|_| A2AError::invalid_agent_response())
}

fn sse_stream(resp: reqwest::Response, rpc_id: String, call: Arc<HttpCall>) -> Events {
    let resp_bytes = call.response_bytes();
    let chunks = resp.bytes_stream();
    stream::unfold(
        (chunks, String::new(), std::collections::VecDeque::<Result<StreamResponse, A2AError>>::new(), rpc_id, resp_bytes, false),
        |(mut chunks, mut buf, mut pending, rpc_id, resp_bytes, mut done)| async move {
            loop {
                if let Some(item) = pending.pop_front() {
                    return Some((item, (chunks, buf, pending, rpc_id, resp_bytes, done)));
                }
                if done {
                    return None;
                }
                match chunks.next().await {
                    Some(Ok(chunk)) => {
                        resp_bytes.fetch_add(chunk.len(), Ordering::Relaxed);
                        let Ok(text) = std::str::from_utf8(&chunk) else {
                            done = true;
                            return Some((
                                Err(A2AError::invalid_agent_response()),
                                (chunks, buf, pending, rpc_id, resp_bytes, done),
                            ));
                        };
                        buf.push_str(&text.replace("\r\n", "\n"));
                        while let Some(pos) = buf.find("\n\n") {
                            let block = buf[..pos].to_string();
                            buf.drain(..pos + 2);
                            let data: Vec<&str> = block
                                .lines()
                                .filter_map(|line| line.strip_prefix("data:"))
                                .map(|line| line.strip_prefix(' ').unwrap_or(line))
                                .collect();
                            if !data.is_empty() {
                                let payload = data.join("\n");
                                pending.push_back(decode_result(payload.as_bytes(), &rpc_id));
                            }
                        }
                    }
                    Some(Err(_)) => {
                        done = true;
                        return Some((
                            Err(A2AError::internal("A2A stream interrupted")),
                            (chunks, buf, pending, rpc_id, resp_bytes, done),
                        ));
                    }
                    None => {
                        done = true;
                        let tail = buf.trim();
                        if !tail.is_empty() {
                            let data: Vec<&str> = tail
                                .lines()
                                .filter_map(|line| line.strip_prefix("data:"))
                                .map(|line| line.strip_prefix(' ').unwrap_or(line))
                                .collect();
                            if !data.is_empty() {
                                let payload = data.join("\n");
                                pending.push_back(decode_result(payload.as_bytes(), &rpc_id));
                            }
                        }
                    }
                }
            }
        },
    )
    .boxed()
}

#[async_trait]
impl Client for TestJsonRpcClient {
    async fn send_message(
        &self,
        request: &SendMessageRequest,
    ) -> Result<SendMessageResponse, A2AError> {
        self.unary(HttpOperation::SendMessage, "SendMessage", request)
            .await
    }

    async fn send_streaming_message(&self, request: &SendMessageRequest) -> Result<Events, A2AError> {
        self.stream(
            HttpOperation::SendStreamingMessage,
            "SendStreamingMessage",
            request,
        )
        .await
    }

    async fn get_task(&self, request: &GetTaskRequest) -> Result<Task, A2AError> {
        self.unary(HttpOperation::GetTask, "GetTask", request).await
    }

    async fn cancel_task(&self, request: &CancelTaskRequest) -> Result<Task, A2AError> {
        self.unary(HttpOperation::CancelTask, "CancelTask", request)
            .await
    }

    async fn subscribe_to_task(&self, request: &SubscribeToTaskRequest) -> Result<Events, A2AError> {
        self.stream(HttpOperation::SubscribeToTask, "SubscribeToTask", request)
            .await
    }
}
