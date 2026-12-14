use a2a::A2AError;
use bcs_a2a_binding_api::{
    Client, Events,
    delivery::{HttpCallTarget, HttpDeliveryPeer},
};
use std::sync::Arc;

pub(super) enum BindingClient {
    Hosted(Arc<dyn HttpDeliveryPeer>, Arc<HttpCallTarget>),
    Binding(Arc<dyn Client>),
}

impl BindingClient {
    pub async fn send_message(
        &self,
        request: &a2a::SendMessageRequest,
    ) -> Result<a2a::SendMessageResponse, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.send_message(target, request).await,
            Self::Binding(client) => client.send_message(request).await,
        }
    }
    pub async fn send_streaming_message(
        &self,
        request: &a2a::SendMessageRequest,
    ) -> Result<Events, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.send_streaming_message(target, request).await,
            Self::Binding(client) => client.send_streaming_message(request).await,
        }
    }
    pub async fn get_task(&self, request: &a2a::GetTaskRequest) -> Result<a2a::Task, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.get_task(target, request).await,
            Self::Binding(client) => client.get_task(request).await,
        }
    }
    pub async fn cancel_task(
        &self,
        request: &a2a::CancelTaskRequest,
    ) -> Result<a2a::Task, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.cancel_task(target, request).await,
            Self::Binding(client) => client.cancel_task(request).await,
        }
    }
    pub async fn subscribe_to_task(
        &self,
        request: &a2a::SubscribeToTaskRequest,
    ) -> Result<Events, A2AError> {
        match self {
            Self::Hosted(peer, target) => peer.subscribe_to_task(target, request).await,
            Self::Binding(client) => client.subscribe_to_task(request).await,
        }
    }
}
