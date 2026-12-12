//! Only the public REST conformance fixtures install this peer.
use crate::{
    binding_client::BindingClient,
    http_client::HttpClient,
};
use async_trait::async_trait;
use bcs_a2a_binding_api::{delivery::{HttpCallTarget, HttpDeliveryPeer}, Events};
use bcs_a2a_client_support::HttpCallHeaders;
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::types::a2a_bot::A2aBinding;

pub struct ReferenceHttp(pub OutboundUrlGuard);
impl ReferenceHttp {
    async fn client(&self, target: &HttpCallTarget) -> Result<BindingClient, a2a::A2AError> {
        let url = target.interface.url.clone();
        let tenant = target.interface.tenant.clone();
        let client =
            crate::card_fetch::guarded_client_with_headers(&self.0, &url, target.base_headers()?)
                .await
                .map_err(|_| a2a::A2AError::internal(bcs_a2a_binding_api::delivery::ADDRESS_REJECTED))?;
        let mut http = HttpClient::new(client);
        if let Some(identity) = &target.identity {
            http = http.with_identity(identity.clone(), target.context.provider_id.clone());
        }
        if target.test_user.is_some() {
            http = http.require_identity();
        }
        Ok(match target.interface.binding {
            A2aBinding::JsonRpc => BindingClient::JsonRpc(
                crate::jsonrpc::JsonRpcClient::with_http(http, url, tenant)
                    .with_call_context(target.context.clone()),
            ),
            A2aBinding::HttpJson => BindingClient::Rest(
                crate::client::rest_client(http, url, tenant)
                    .with_call_context(target.context.clone()),
            ),
            _ => {
                return Err(a2a::A2AError::invalid_params(
                    "expected HTTP fixture target",
                ));
            }
        })
    }
}
#[async_trait]
impl HttpDeliveryPeer for ReferenceHttp {
    fn validate_target(&self, target: &HttpCallTarget) -> bcs_service_api::ServiceResult<()> {
        target.validate_headers()
    }

    async fn send_message(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SendMessageRequest,
    ) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        self.client(target).await?.send_message(request).await
    }
    async fn send_streaming_message(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SendMessageRequest,
    ) -> Result<Events, a2a::A2AError> {
        self.client(target)
            .await?
            .send_streaming_message(request)
            .await
    }
    async fn get_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::GetTaskRequest,
    ) -> Result<a2a::Task, a2a::A2AError> {
        self.client(target).await?.get_task(request).await
    }
    async fn cancel_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::CancelTaskRequest,
    ) -> Result<a2a::Task, a2a::A2AError> {
        self.client(target).await?.cancel_task(request).await
    }
    async fn subscribe_to_task(
        &self,
        target: &HttpCallTarget,
        request: &a2a::SubscribeToTaskRequest,
    ) -> Result<Events, a2a::A2AError> {
        self.client(target).await?.subscribe_to_task(request).await
    }
}
