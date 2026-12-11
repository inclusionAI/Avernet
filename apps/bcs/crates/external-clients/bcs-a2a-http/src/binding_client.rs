//! Both bindings feed the same Task driver, projection and interruption lifecycle.
#[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
use crate::client::RestClient;
use crate::grpc_client::GrpcClient;
use a2a::A2AError;
use futures::stream::BoxStream;

pub(super) enum BindingClient {
    Hosted(
        std::sync::Arc<dyn crate::delivery_http::HttpDeliveryPeer>,
        std::sync::Arc<crate::delivery_http::HttpCallTarget>,
    ),
    Custom(std::sync::Arc<dyn bcs_a2a_binding_api::Client>),
    #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
    Rest(RestClient),
    #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
    JsonRpc(crate::jsonrpc::JsonRpcClient),
    Grpc(GrpcClient),
}
impl BindingClient {
    pub async fn send_message(
        &self,
        request: &a2a::SendMessageRequest,
    ) -> Result<a2a::SendMessageResponse, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.send_message(target, request).await,
            Self::Custom(client) => client.send_message(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::Rest(client) => client.send_message(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::JsonRpc(client) => client.send_message(request).await,
            Self::Grpc(client) => client.send_message(request).await,
        }
    }
    pub async fn send_streaming_message(
        &self,
        request: &a2a::SendMessageRequest,
    ) -> Result<BoxStream<'static, Result<a2a::StreamResponse, A2AError>>, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.send_streaming_message(target, request).await,
            Self::Custom(client) => client.send_streaming_message(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::Rest(client) => client.send_streaming_message(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::JsonRpc(client) => client.send_streaming_message(request).await,
            Self::Grpc(client) => client.send_streaming_message(request).await,
        }
    }
    pub async fn get_task(&self, request: &a2a::GetTaskRequest) -> Result<a2a::Task, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.get_task(target, request).await,
            Self::Custom(client) => client.get_task(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::Rest(client) => client.get_task(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::JsonRpc(client) => client.get_task(request).await,
            Self::Grpc(client) => client.get_task(request).await,
        }
    }
    pub async fn cancel_task(
        &self,
        request: &a2a::CancelTaskRequest,
    ) -> Result<a2a::Task, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.cancel_task(target, request).await,
            Self::Custom(client) => client.cancel_task(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::Rest(client) => client.cancel_task(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::JsonRpc(client) => client.cancel_task(request).await,
            Self::Grpc(client) => client.cancel_task(request).await,
        }
    }
    pub async fn subscribe_to_task(
        &self,
        request: &a2a::SubscribeToTaskRequest,
    ) -> Result<BoxStream<'static, Result<a2a::StreamResponse, A2AError>>, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.subscribe_to_task(target, request).await,
            Self::Custom(client) => client.subscribe_to_task(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::Rest(client) => client.subscribe_to_task(request).await,
            #[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
            Self::JsonRpc(client) => client.subscribe_to_task(request).await,
            Self::Grpc(client) => client.subscribe_to_task(request).await,
        }
    }
}
