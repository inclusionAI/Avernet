//! Existing V2 HTTP implementation of the neutral Fuse Card write port.

use std::sync::Arc;

use async_trait::async_trait;
use bcs_fuse_client::{CardResourceType, CardWriteRequest, FuseClient, FuseClientError};
use bcs_service_api::port::fuse_card_catalog_write::{
    FuseCardCatalogWriteAck, FuseCardCatalogWriteError, FuseCardCatalogWritePort,
    FuseCardCatalogWriteRequest, FuseCardResourceType,
};

pub struct HttpFuseCardCatalogWritePort {
    client: Arc<FuseClient>,
}

impl HttpFuseCardCatalogWritePort {
    pub fn new(client: Arc<FuseClient>) -> Self {
        Self { client }
    }
}

fn http_resource_type(
    resource_type: FuseCardResourceType,
) -> CardResourceType {
    match resource_type {
        FuseCardResourceType::Agent => CardResourceType::Agent,
        FuseCardResourceType::Group => CardResourceType::Group,
    }
}

fn http_write_request(
    request: FuseCardCatalogWriteRequest,
) -> CardWriteRequest {
    CardWriteRequest {
        resource_type: http_resource_type(request.resource_type),
        labels: request.labels,
        card: request.card,
    }
}

fn http_error(error: FuseClientError) -> FuseCardCatalogWriteError {
    FuseCardCatalogWriteError::Transport(error.to_string())
}

#[async_trait]
impl FuseCardCatalogWritePort for HttpFuseCardCatalogWritePort {
    async fn upsert(
        &self,
        card_id: &str,
        request: FuseCardCatalogWriteRequest,
    ) -> Result<FuseCardCatalogWriteAck, FuseCardCatalogWriteError> {
        let response = self
            .client
            .put_card(card_id, &http_write_request(request))
            .await
            .map_err(http_error)?;
        if !response.saved {
            return Err(FuseCardCatalogWriteError::InvalidAck("Card was not saved".to_owned()));
        }
        Ok(FuseCardCatalogWriteAck::saved(
            response.card_version,
            response.warnings_json.unwrap_or_else(|| serde_json::Value::Null),
        ))
    }

    async fn delete(
        &self,
        card_id: &str,
    ) -> Result<FuseCardCatalogWriteAck, FuseCardCatalogWriteError> {
        self.client.delete_card(card_id).await.map_err(http_error)?;
        Ok(FuseCardCatalogWriteAck::deleted())
    }
}
