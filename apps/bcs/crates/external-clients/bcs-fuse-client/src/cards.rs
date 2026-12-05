//! Transport contract for the Fuse v2 Card catalog.

use std::collections::BTreeMap;

use bcs_network_tracing::RequestBuilderExt;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::{FuseClient, FuseClientError};

#[derive(Debug, Clone, Serialize)]
pub struct CardWriteRequest {
    pub resource_type: CardResourceType,
    pub labels: BTreeMap<String, Vec<String>>,
    pub card: Value,
}

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum CardResourceType {
    Agent,
    Group,
}

#[derive(Debug, Deserialize)]
pub struct CardWriteResponse {
    pub saved: bool,
    pub card_version: u64,
}

#[derive(Debug, Serialize)]
pub struct CardSearchRequest {
    pub query: String,
    pub limit: u32,
    pub filters: BTreeMap<String, Vec<String>>,
}

/// The operator source-card GET answer (`GET /api/v2/agent-cards/{id}`),
/// exactly the shape Fuse's read endpoint returns: the stored business
/// card, the complete label map, the resource type and the saved revision.
/// The card body is the writer's own card verbatim — Fuse deep-copies
/// `source_card` back — so a publisher compares it against its own
/// projection.
#[derive(Debug, Clone, Deserialize)]
pub struct CatalogSourceCard {
    pub resource_type: String,
    pub labels: BTreeMap<String, Vec<String>>,
    pub card: Value,
    pub card_version: u64,
}

#[derive(Debug, Deserialize)]
pub struct CardSearchItem {
    pub id: String,
    pub name: String,
    pub summary: String,
    pub score: f64,
    pub score_source: String,
}

#[derive(Debug, Deserialize)]
pub struct CardSearchResponse {
    pub items: Vec<CardSearchItem>,
    pub status: String,
    pub reasons: Vec<String>,
}

impl FuseClient {
    fn card_url(&self, id: &str) -> Result<reqwest::Url, FuseClientError> {
        if id.is_empty() || id.chars().count() > 128 || id.chars().any(char::is_whitespace) {
            return Err(FuseClientError::HttpError("invalid Card id".into()));
        }
        let mut url = reqwest::Url::parse(&format!(
            "{}/api/v2/agent-cards", self.base_url.trim_end_matches('/')
        )).map_err(|error| FuseClientError::HttpError(error.to_string()))?;
        url.path_segments_mut()
            .map_err(|_| FuseClientError::HttpError("invalid Fuse base URL".into()))?
            .push(id);
        Ok(url)
    }

    pub async fn put_card(
        &self, id: &str, request: &CardWriteRequest,
    ) -> Result<CardWriteResponse, FuseClientError> {
        let url = self.card_url(id)?;
        let mut observation = crate::card_observation::CardWriteObservation::start(id, "PUT", Some(request));
        let result: Result<CardWriteResponse, FuseClientError> = async {
            let response = self.sync_client.request(|http| http.put(url).json(request))
                .send_traced().await?;
            observation.status = Some(response.status().as_u16());
            observation.stage = "status";
            let response = response.error_for_status()?;
            observation.stage = "decode";
            let response = response.json::<CardWriteResponse>().await?;
            observation.stage = "ack";
            if !response.saved {
                return Err(FuseClientError::InvalidResponse("Card was not saved".into()));
            }
            Ok(response)
        }.await;
        match &result {
            Ok(response) => observation.succeeded(Some(response.card_version)),
            Err(error) => observation.failed(error),
        }
        result
    }

    pub async fn delete_card(&self, id: &str) -> Result<(), FuseClientError> {
        #[derive(Deserialize)]
        struct Deleted { deleted: bool }
        // Fuse returns 202 even for absent Cards; a route-level 404 is an error.
        let url = self.card_url(id)?;
        let mut observation = crate::card_observation::CardWriteObservation::start(id, "DELETE", None);
        let result: Result<(), FuseClientError> = async {
            let response = self.sync_client.request(|http| http.delete(url))
                .send_traced().await?;
            observation.status = Some(response.status().as_u16());
            observation.stage = "status";
            let response = response.error_for_status()?;
            observation.stage = "decode";
            let response = response.json::<Deleted>().await?;
            observation.stage = "ack";
            if !response.deleted {
                return Err(FuseClientError::InvalidResponse("Card was not deleted".into()));
            }
            Ok(())
        }.await;
        match &result {
            Ok(()) => observation.succeeded(None),
            Err(error) => observation.failed(error),
        }
        result
    }

    /// Read one source card from the catalog (operator read endpoint
    /// `GET /api/v2/agent-cards/{id}`). ONLY a resource-level 404 — HTTP 404
    /// with Fuse's known `{"detail":"Card not found"}` body — is `Ok(None)`:
    /// the verified target answered and the card is confirmed absent. A
    /// missing route, an authorization/permission failure, a transport fault
    /// or an undecodable body stays `Err`, because none of those proves a
    /// card is (still) absent.
    pub async fn get_card(
        &self,
        id: &str,
    ) -> Result<Option<CatalogSourceCard>, FuseClientError> {
        let url = self.card_url(id)?;
        let response = self.sync_client.request(|http| http.get(url))
            .send_traced().await?;
        let status = response.status();
        if status == reqwest::StatusCode::NOT_FOUND {
            let body = response.text().await?;
            let detail = serde_json::from_str::<Value>(&body)
                .ok()
                .and_then(|value| {
                    value.get("detail").and_then(Value::as_str).map(str::to_string)
                });
            if detail.as_deref() == Some("Card not found") {
                return Ok(None);
            }
            return Err(FuseClientError::HttpError(format!(
                "HTTP status 404; body: {body}"
            )));
        }
        let response = response.error_for_status()?;
        Ok(Some(response.json::<CatalogSourceCard>().await?))
    }

    pub async fn search_cards(
        &self, request: &CardSearchRequest,
    ) -> Result<CardSearchResponse, FuseClientError> {
        self.sync_client.request(|http| http.post(format!("{}/api/v2/search", self.base_url.trim_end_matches('/'))).json(request))
            .send_traced().await?.error_for_status()?
            .json().await.map_err(Into::into)
    }
}
