//! Standard A2A gRPC binding. Composition supplies the policy-checked channel,
//! including MOSN routing; this binding never discovers or dials a peer itself.
use a2a::{A2AError, TypedDetail};
use a2a_pb::{pbconv, proto::a2a_service_client::A2aServiceClient};
use futures::{stream::BoxStream, StreamExt};
use prost::Message;
use tonic::{metadata::MetadataMap, transport::Channel, Request, Status};

#[derive(Clone)]
pub struct GrpcClient {
    sdk: A2aServiceClient<Channel>,
    headers: MetadataMap,
    tenant: Option<String>,
    timeout: std::time::Duration,
}

impl GrpcClient {
    /// No endpoint fallback or automatic retry. Task lifecycle owns retry policy.
    /// Every request carries a `grpc-timeout` deadline of 120 s unless
    /// `with_timeout` changes it.
    pub fn new(channel: Channel, headers: MetadataMap, tenant: Option<String>) -> Self {
        Self { sdk: A2aServiceClient::new(channel)
            .max_decoding_message_size(8 * 1024 * 1024)
            .max_encoding_message_size(8 * 1024 * 1024), headers, tenant, timeout:std::time::Duration::from_secs(120) }
    }

    pub fn with_timeout(mut self, timeout: std::time::Duration) -> Self {self.timeout=timeout;self}

    fn request<T>(&self, body: T, method: &'static str) -> Request<T> {
        let mut request = Request::new(body);
        *request.metadata_mut() = self.headers.clone();
        request.metadata_mut().insert("a2a-version", tonic::metadata::MetadataValue::from_static("1.0"));
        request.metadata_mut().insert("sofa_head_method_name", tonic::metadata::MetadataValue::from_static(method));
        request.set_timeout(self.timeout);
        request
    }

    async fn invoke<T, R, F, Fut>(&self, body: T, method: &'static str, server_streaming: bool, invoke: F)
        -> Result<(tonic::Response<R>, Option<bcs_tracing_api::Call>), Status>
    where
        F: FnOnce(A2aServiceClient<Channel>, Request<T>) -> Fut,
        Fut: Future<Output = Result<tonic::Response<R>, Status>>,
    {
        use bcs_tracing_api::{Call, Kind, Outcome, RequestInfo};
        let mut request = self.request(body, method);
        let target = self.headers.get("sofa_head_target_app").and_then(|v| v.to_str().ok()).unwrap_or("");
        let service = self.headers.get("sofa_head_target_service").and_then(|v| v.to_str().ok()).unwrap_or("lf.a2a.v1.A2AService");
        let incoming = request.metadata().iter().filter_map(|entry| match entry {
            tonic::metadata::KeyAndValueRef::Ascii(key, value) => value.to_str().ok().map(|value| (key.to_string(), value.to_owned())),
            tonic::metadata::KeyAndValueRef::Binary(_, _) => None,
        }).collect();
        let call = Call::start(&RequestInfo { kind: Kind::GrpcClient { server_streaming }, method, endpoint: service, route: None, target_app: target, request_size: None }, &incoming);
        for name in call.remove_headers() {
            if let Ok(name) = tonic::metadata::MetadataKey::<tonic::metadata::Ascii>::from_bytes(name.as_bytes()) {
                request.metadata_mut().remove(name);
            }
        }
        for (name, value) in call.headers() {
            if let (Ok(name), Ok(value)) = (tonic::metadata::MetadataKey::<tonic::metadata::Ascii>::from_bytes(name.as_bytes()), tonic::metadata::MetadataValue::try_from(value.as_str())) {
                request.metadata_mut().insert(name, value);
            }
        }
        let result = call.scope().scope(invoke(self.sdk.clone(), request)).await;
        match result {
            Ok(response) if server_streaming => Ok((response, Some(call))),
            Ok(response) => { call.finish(Outcome::Rpc(0), None); Ok((response, None)) }
            Err(error) => { call.finish(Outcome::Rpc(error.code() as u32), None); Err(error) }
        }
    }

    /// Unary send: one answer (a task or a direct message). The distributed
    /// Connector uses it for agents that declare no streaming.
    pub async fn send_message(&self, request: &a2a::SendMessageRequest)
        -> Result<a2a::SendMessageResponse, A2AError> {
        let mut body = pbconv::to_proto_send_message_request(request);
        if let Some(tenant) = &self.tenant { body.tenant = tenant.clone(); }
        let response = self.invoke(body, "SendMessage", false, |mut sdk, request| async move { sdk.send_message(request).await }).await.map_err(grpc_error)?.0.into_inner();
        pbconv::from_proto_send_message_response(&response)
            .ok_or_else(|| A2AError::parse_error("empty A2A gRPC submission response"))
    }

    /// Streaming send: the error, if any, is the initial answer's; later
    /// failures arrive as stream items.
    pub async fn send_streaming_message(&self, request: &a2a::SendMessageRequest)
        -> Result<BoxStream<'static, Result<a2a::StreamResponse, A2AError>>, A2AError> {
        let mut body = pbconv::to_proto_send_message_request(request);
        if let Some(tenant) = &self.tenant { body.tenant = tenant.clone(); }
        let response = self.invoke(body, "SendStreamingMessage", true, |mut sdk, request| async move { sdk.send_streaming_message(request).await }).await.map_err(grpc_error)?;
        Ok(events(response.0.into_inner(), response.1))
    }

    pub async fn get_task(&self, request: &a2a::GetTaskRequest) -> Result<a2a::Task, A2AError> {
        let mut body = pbconv::to_proto_get_task_request(request);
        if let Some(tenant) = &self.tenant { body.tenant = tenant.clone(); }
        let response = self.invoke(body, "GetTask", false, |mut sdk, request| async move { sdk.get_task(request).await }).await.map_err(grpc_error)?.0.into_inner();
        Ok(pbconv::from_proto_task(&response))
    }

    pub async fn cancel_task(&self, request: &a2a::CancelTaskRequest) -> Result<a2a::Task, A2AError> {
        let mut body = pbconv::to_proto_cancel_task_request(request);
        if let Some(tenant) = &self.tenant { body.tenant = tenant.clone(); }
        let response = self.invoke(body, "CancelTask", false, |mut sdk, request| async move { sdk.cancel_task(request).await }).await.map_err(grpc_error)?.0.into_inner();
        Ok(pbconv::from_proto_task(&response))
    }

    pub async fn subscribe_to_task(&self, request: &a2a::SubscribeToTaskRequest)
        -> Result<BoxStream<'static, Result<a2a::StreamResponse, A2AError>>, A2AError> {
        let mut body = pbconv::to_proto_subscribe_to_task_request(request);
        if let Some(tenant) = &self.tenant { body.tenant = tenant.clone(); }
        let response = self.invoke(body, "SubscribeToTask", true, |mut sdk, request| async move { sdk.subscribe_to_task(request).await }).await.map_err(grpc_error)?;
        Ok(events(response.0.into_inner(), response.1))
    }
}

#[async_trait::async_trait]
impl bcs_a2a_binding_api::Client for GrpcClient {
    async fn send_message(&self, request: &a2a::SendMessageRequest) -> Result<a2a::SendMessageResponse, A2AError> {
        self.send_message(request).await
    }
    async fn send_streaming_message(&self, request: &a2a::SendMessageRequest) -> Result<bcs_a2a_binding_api::Events, A2AError> {
        self.send_streaming_message(request).await
    }
    async fn get_task(&self, request: &a2a::GetTaskRequest) -> Result<a2a::Task, A2AError> {
        self.get_task(request).await
    }
    async fn cancel_task(&self, request: &a2a::CancelTaskRequest) -> Result<a2a::Task, A2AError> {
        self.cancel_task(request).await
    }
    async fn subscribe_to_task(&self, request: &a2a::SubscribeToTaskRequest) -> Result<bcs_a2a_binding_api::Events, A2AError> {
        self.subscribe_to_task(request).await
    }
}

fn events(stream: tonic::Streaming<a2a_pb::proto::StreamResponse>, call: Option<bcs_tracing_api::Call>)
    -> BoxStream<'static, Result<a2a::StreamResponse, A2AError>> {
    let scope = call.as_ref().map(bcs_tracing_api::Call::scope)
        .unwrap_or_else(bcs_tracing_api::CapturedContext::capture);
    ObservedEvents { stream, call, scope }.boxed()
}

struct ObservedEvents {
    stream: tonic::Streaming<a2a_pb::proto::StreamResponse>,
    call: Option<bcs_tracing_api::Call>,
    scope: bcs_tracing_api::CapturedContext,
}

impl futures::Stream for ObservedEvents {
    type Item = Result<a2a::StreamResponse, A2AError>;
    fn poll_next(self: std::pin::Pin<&mut Self>, cx: &mut std::task::Context<'_>) -> std::task::Poll<Option<Self::Item>> {
        use std::{pin::Pin, task::Poll};
        let this = self.get_mut();
        let polled = this.scope.scope_sync(|| Pin::new(&mut this.stream).poll_next(cx));
        match polled {
            Poll::Ready(None) => {
                if let Some(call) = this.call.take() { call.finish(bcs_tracing_api::Outcome::Rpc(0), None); }
                Poll::Ready(None)
            }
            Poll::Ready(Some(Err(status))) => {
                if let Some(call) = this.call.take() { call.finish(bcs_tracing_api::Outcome::Rpc(status.code() as u32), None); }
                Poll::Ready(Some(Err(grpc_error(status))))
            }
            Poll::Ready(Some(Ok(event))) => Poll::Ready(Some(pbconv::from_proto_stream_response(&event)
                .ok_or_else(|| A2AError::parse_error("empty A2A gRPC stream event")))),
            Poll::Pending => Poll::Pending,
        }
    }
}

// Wire-compatible google.rpc.Status/ErrorInfo subset. Do not forward peer
// messages, domains or metadata, which may contain credentials or business data.
#[derive(Clone, PartialEq, Message)]
struct RpcStatus {
    #[prost(int32, tag="1")] code: i32,
    #[prost(string, tag="2")] message: String,
    #[prost(message, repeated, tag="3")] details: Vec<prost_types::Any>,
}
#[derive(Clone, PartialEq, Message)]
struct ErrorInfo {
    #[prost(string, tag="1")] reason: String,
}

/// A gRPC status as an A2A error. A refused connection to the sidecar
/// becomes `NOT_CONNECTED` (certainly not sent, see `transport_error`); every
/// other status becomes `A2A gRPC <code>`, a marker callers classify by code.
fn grpc_error(status: Status) -> A2AError {
    if crate::transport_error::grpc_not_connected(&status) {
        return A2AError::internal(crate::transport_error::NOT_CONNECTED);
    }
    let details: Vec<TypedDetail> = if status.details().len() <= 64 * 1024 {
        RpcStatus::decode(status.details()).ok().into_iter().flat_map(|status| status.details)
            .filter(|detail| detail.type_url == "type.googleapis.com/google.rpc.ErrorInfo")
            .filter_map(|detail| ErrorInfo::decode(detail.value.as_slice()).ok())
            .filter_map(|info| a2a::reason_to_error_code(&info.reason))
            .take(16).map(|code| TypedDetail::error_info(a2a::error_reason(code),
                a2a::errordetails::PROTOCOL_DOMAIN, None)).collect()
    } else { Vec::new() };
    let code = details.first().and_then(|detail| detail.value.get("reason"))
        .and_then(serde_json::Value::as_str).and_then(a2a::reason_to_error_code)
        .unwrap_or(a2a::error_code::INTERNAL_ERROR);
    A2AError::new(code, format!("A2A gRPC {}", status.code() as i32)).with_details(details)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn typed_reason_survives_without_peer_diagnostics() {
        let detail = ErrorInfo { reason: "TASK_NOT_CANCELABLE".into() };
        let wire = RpcStatus { code: 9, message: "private diagnostic".into(),
            details: vec![prost_types::Any {
                type_url: "type.googleapis.com/google.rpc.ErrorInfo".into(),
                value: detail.encode_to_vec(),
            }] }.encode_to_vec();
        let error = grpc_error(Status::with_details(tonic::Code::FailedPrecondition,
            "private diagnostic", wire.into()));
        assert_eq!(error.code, a2a::error_code::TASK_NOT_CANCELABLE);
        assert_eq!(error.message, "A2A gRPC 9");
        assert!(!serde_json::to_string(&error.details).unwrap().contains("private diagnostic"));
    }

    #[test]
    fn status_alone_does_not_invent_task_not_found() {
        let error = grpc_error(Status::not_found("private task identifier"));
        assert_eq!(error.code, a2a::error_code::INTERNAL_ERROR);
        assert_eq!(error.message, "A2A gRPC 5");
    }

    #[test]
    fn oversized_or_malformed_details_are_not_forwarded() {
        for bytes in [vec![255], vec![0; 65537]] {
            let error = grpc_error(Status::with_details(tonic::Code::Unavailable,
                "private diagnostic", bytes.into()));
            assert_eq!(error.code, a2a::error_code::INTERNAL_ERROR);
            assert!(error.details.unwrap().is_empty());
        }
    }

    #[tokio::test]
    async fn requests_keep_auth_metadata_and_pin_wire_version() {
        let channel = tonic::transport::Endpoint::from_static("http://127.0.0.1:1").connect_lazy();
        let mut headers = MetadataMap::new();
        headers.insert("a2a-version", "0.3".parse().unwrap());
        headers.insert("authorization", "Bearer test-fixture".parse().unwrap());
        let client = GrpcClient::new(channel, headers, Some("bot".into()));
        let request = client.request((),"GetTask");
        assert_eq!(request.metadata().get("a2a-version").unwrap(), "1.0");
        assert_eq!(request.metadata().get("authorization").unwrap(), "Bearer test-fixture");
        assert_eq!(request.metadata().get("sofa_head_method_name").unwrap(), "GetTask");
        assert!(request.metadata().get("grpc-timeout").is_some());
    }
}
