//! Instance-bound peer control client, shared by Workers and Connectors.
//! Composition supplies the headers used to bind this exact registration
//! lifetime at a trusted receiver. [`HttpPeer`] offers a shard or partition
//! to a peer of the given role; [`HttpWorkerPeer`] adds the Worker's
//! `source_done` step.
use async_trait::async_trait;
use bcs_dist_model::{Instance, RequestId};
use bcs_service_api::{
    port::{
        dist_runtime::{DistPeerPort, DistWorkerPeerPort},
        repo::distributed::ownership::*,
    },
    types::dist_runtime::RuntimeError,
};
use reqwest::{Client, Url, header::HeaderMap};
use serde::{Serialize, de::DeserializeOwned};
use std::time::Duration;

const WORKER_ROUTES: &str = "/internal/bcn/worker";
const CONNECTOR_ROUTES: &str = "/internal/bcn/connector";

pub struct HttpPeer {
    instance: Instance,
    client: Client,
    headers: HeaderMap,
    /// Route prefix of the receiving role: `/internal/bcn/worker` or
    /// `/internal/bcn/connector`.
    routes: &'static str,
}
#[derive(Serialize)]
struct DoneRequest {
    source: Instance,
    target: ShardClaim,
    request_id: RequestId,
}
fn error(code: &str) -> RuntimeError {
    RuntimeError { code: code.into() }
}
/// Resolve a role route below the advertised control address, including any mount path.
fn peer_url(address: &str, route: &str) -> Result<Url, RuntimeError> {
    let mut address =
        Url::parse(address).map_err(|_| error("peer_address"))?;
    if !matches!(address.scheme(), "http" | "https")
        || address.host_str().is_none()
        || !address.username().is_empty()
        || address.password().is_some()
        || address.fragment().is_some()
        || address.query().is_some()
    {
        return Err(error("peer_address"));
    }
    let path = format!("{}{}", address.path().trim_end_matches('/'), route);
    address.set_path(&path);
    Ok(address)
}
impl HttpPeer {
    /// A client of the Worker peer routes (`worker_router`). Use
    /// [`HttpWorkerPeer`] when the Worker's `source_done` step is needed.
    pub fn worker(
        instance: Instance,
        headers: HeaderMap,
        timeout: Duration,
    ) -> Result<Self, RuntimeError> {
        Self::with_routes(instance, headers, timeout, WORKER_ROUTES)
    }
    /// A client of the Connector peer route (`connector_router`): a draining
    /// Connector offers its partitions with `handoff`.
    pub fn connector(
        instance: Instance,
        headers: HeaderMap,
        timeout: Duration,
    ) -> Result<Self, RuntimeError> {
        Self::with_routes(instance, headers, timeout, CONNECTOR_ROUTES)
    }
    fn with_routes(
        instance: Instance,
        headers: HeaderMap,
        timeout: Duration,
        routes: &'static str,
    ) -> Result<Self, RuntimeError> {
        if headers.is_empty() || timeout.is_zero() {
            return Err(error("peer_configuration"));
        }
        let client = Client::builder()
            .no_proxy()
            .timeout(timeout)
            .redirect(reqwest::redirect::Policy::none())
            .build()
            .map_err(|_| error("peer_configuration"))?;
        Ok(Self {
            instance,
            client,
            headers,
            routes,
        })
    }
    async fn send<T: Serialize + Sync, R: DeserializeOwned>(
        &self,
        target: &MemberRecord,
        path: &str,
        body: &T,
    ) -> Result<R, RuntimeError> {
        let url = peer_url(&target.control_address, path)?;
        let mut response = self
            .client
            .post(url)
            .headers(self.headers.clone())
            .json(body)
            .send()
            .await
            .map_err(|_| error("peer_outcome_unknown"))?;
        if !response.status().is_success() {
            return Err(error("peer_outcome_unknown"));
        }
        let mut bytes = Vec::new();
        while let Some(part) = response
            .chunk()
            .await
            .map_err(|_| error("peer_outcome_unknown"))?
        {
            if bytes.len().saturating_add(part.len()) > 16_384 {
                return Err(error("peer_outcome_unknown"));
            }
            bytes.extend_from_slice(&part);
        }
        serde_json::from_slice(&bytes).map_err(|_| error("peer_outcome_unknown"))
    }
}
#[async_trait]
impl DistPeerPort for HttpPeer {
    async fn handoff(
        &self,
        target: &MemberRecord,
        request: HandoffRequest,
    ) -> Result<HandoffOutcome, RuntimeError> {
        if request.from.owner.instance != self.instance || request.target != target.instance {
            return Err(error("peer_identity"));
        }
        let response = self
            .send(target, &format!("{}/handoff", self.routes), &request)
            .await?;
        if let HandoffOutcome::Accepted(record) = &response
            && (record.claim.owner.instance != target.instance
                || record.claim.shard != request.from.shard
                || Some(record.claim.owner.epoch.0) != request.from.owner.epoch.0.checked_add(1))
        {
            return Err(error("peer_outcome_unknown"));
        }
        Ok(response)
    }
}

/// The Worker's peer client: [`HttpPeer::worker`] plus `source_done`.
pub struct HttpWorkerPeer {
    peer: HttpPeer,
}
impl HttpWorkerPeer {
    pub fn new(
        instance: Instance,
        headers: HeaderMap,
        timeout: Duration,
    ) -> Result<Self, RuntimeError> {
        HttpPeer::worker(instance, headers, timeout).map(|peer| Self { peer })
    }
}
#[async_trait]
impl DistPeerPort for HttpWorkerPeer {
    async fn handoff(
        &self,
        target: &MemberRecord,
        request: HandoffRequest,
    ) -> Result<HandoffOutcome, RuntimeError> {
        self.peer.handoff(target, request).await
    }
}
#[async_trait]
impl DistWorkerPeerPort for HttpWorkerPeer {
    async fn source_done(
        &self,
        target: &MemberRecord,
        source: Instance,
        claim: ShardClaim,
        id: RequestId,
    ) -> Result<bool, RuntimeError> {
        if source != self.peer.instance || claim.owner.instance != target.instance {
            return Err(error("peer_identity"));
        }
        self.peer
            .send(
                target,
                &format!("{}/source-done", self.peer.routes),
                &DoneRequest {
                    source,
                    target: claim,
                    request_id: id,
                },
            )
            .await
    }
}

#[cfg(test)]
mod tests {
    use super::peer_url;

    #[test]
    #[allow(clippy::unwrap_used, reason = "valid test addresses")]
    fn peer_routes_preserve_the_advertised_base_path() {
        for (address, expected) in [
            ("http://example.test", "http://example.test/internal/bcn/worker/handoff"),
            ("http://example.test/runtime/one", "http://example.test/runtime/one/internal/bcn/worker/handoff"),
            ("http://example.test/runtime/one/", "http://example.test/runtime/one/internal/bcn/worker/handoff"),
            ("http://example.test/runtime/one%2Ftwo", "http://example.test/runtime/one%2Ftwo/internal/bcn/worker/handoff"),
        ] {
            assert_eq!(peer_url(address, "/internal/bcn/worker/handoff").unwrap().as_str(), expected);
        }
    }
}
